//! The retry verdicts and waits an [`HttpRetryPolicy`] implies for one
//! logical request: which failures retry, the exponential backoff, and the
//! jittered sleep that honours a server `Retry-After` floor.

#![allow(unreachable_pub)]

use std::time::Duration;

use super::error::BrainHttpError;
use super::retry::HttpRetryPolicy;

/// Apply full jitter to a computed backoff: return a uniformly random delay in
/// `[floor, delay]`. `floor` honors a server-supplied `Retry-After` (we never
/// wake sooner than the server asked); with no server floor it is zero, so the
/// sleep is anywhere in `[0, delay]`. Full jitter spreads a herd of clients
/// that failed together so they do not re-hit the server in lockstep.
///
/// The randomness needs no cryptographic quality — it only has to decorrelate
/// clients — so a SplitMix64 seeded from the wall clock avoids a `rand`
/// dependency.
fn jittered(delay: Duration, floor: Duration) -> Duration {
    let floor = floor.min(delay);
    let span = delay.saturating_sub(floor);
    let span_nanos = u64::try_from(span.as_nanos()).unwrap_or(u64::MAX);
    if span_nanos == 0 {
        return floor;
    }
    let seed = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        // Keeping only the low 64 bits is the intent: these nanos seed a PRNG
        // and never represent a duration, so the high bits are noise. The mask
        // makes the `try_from` infallible rather than leaving a silent `as`.
        .map_or(0x9E37_79B9_7F4A_7C15, |d| {
            u64::try_from(d.as_nanos() & u128::from(u64::MAX)).unwrap_or(0)
        });
    let mut z = seed.wrapping_add(0x9E37_79B9_7F4A_7C15);
    z = (z ^ (z >> 30)).wrapping_mul(0xBF58_476D_1CE4_E5B9);
    z = (z ^ (z >> 27)).wrapping_mul(0x94D0_49BB_1331_11EB);
    z ^= z >> 31;
    floor + Duration::from_nanos(z % span_nanos)
}

/// The schedule a policy sets for the attempts of one logical request.
#[derive(Clone, Copy, Debug)]
pub struct RetrySchedule<'a> {
    policy: &'a HttpRetryPolicy,
}

impl<'a> RetrySchedule<'a> {
    /// The schedule `policy` sets.
    pub const fn new(policy: &'a HttpRetryPolicy) -> Self {
        Self { policy }
    }

    /// Whether a failure has a server-approved path to recovery.
    fn is_retryable(status: u16, retry_after: Option<Duration>) -> bool {
        status == 0 || status == 503 || (status == 429 && retry_after.is_some())
    }

    /// Whether to retry after `attempt` (1-based) produced `err`.
    #[must_use]
    pub fn should_retry(
        self,
        attempt: u32,
        err: &BrainHttpError,
        retry_after: Option<Duration>,
    ) -> bool {
        attempt < self.policy.max_attempts
            && (Self::is_retryable(err.status, retry_after)
                || (err.status == 429 && err.code == "rate_limited"))
    }

    /// The backoff to wait *after* `attempt` (1-based) failed and *before* the
    /// next try. A server-sent `retry_after` overrides the exponential schedule
    /// (still capped at `max_delay`).
    #[must_use]
    pub fn backoff(self, attempt: u32, retry_after: Option<Duration>) -> Duration {
        let HttpRetryPolicy {
            base_delay,
            max_delay,
            ..
        } = *self.policy;
        if let Some(ra) = retry_after {
            return ra.min(max_delay);
        }
        if base_delay.is_zero() {
            return Duration::ZERO;
        }
        // base * 2^(attempt-1), saturating at max_delay.
        let shift = attempt.saturating_sub(1).min(31);
        let mult = 1u32 << shift;
        base_delay
            .checked_mul(mult)
            .unwrap_or(max_delay)
            .min(max_delay)
    }

    /// Choose the actual sleep after a failed attempt. `backoff` has already
    /// folded the server hint in and capped it; keeping jitter here makes this
    /// the single place where the sleep is decided so those two steps cannot
    /// drift apart.
    #[must_use]
    pub fn sleep_delay(self, attempt: u32, retry_after: Option<Duration>) -> Duration {
        let delay = self.backoff(attempt, retry_after);
        let max_delay = self.policy.max_delay;
        jittered(delay, retry_after.unwrap_or(Duration::ZERO).min(max_delay))
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::http::failure;

    #[test]
    fn byok_missing_credential_status_is_not_retryable() {
        // The BYOK contract maps "this namespace has no provider key" to HTTP
        // 409. That choice is load-bearing: a tenant without a key cannot
        // acquire one by retrying, so if it were mapped to 503 every client
        // would hammer the endpoint forever. The transient counterpart
        // (the sealed credential store could not be read) is 503 and SHOULD
        // retry.
        assert!(
            !RetrySchedule::is_retryable(429, None),
            "a verdict 429 has no server-approved recovery wait"
        );
        assert!(
            !RetrySchedule::is_retryable(400, None),
            "retrying a malformed request cannot change the answer"
        );
        assert!(
            !RetrySchedule::is_retryable(409, None),
            "llm_credential.missing (409) is terminal — retrying cannot create a key"
        );
        assert!(
            RetrySchedule::is_retryable(503, None),
            "llm_credential.unavailable (503) is transient — it must retry"
        );
    }

    #[test]
    fn only_429_with_a_hint_is_retryable_alongside_transport_and_503() {
        assert!(RetrySchedule::is_retryable(0, None));
        assert!(RetrySchedule::is_retryable(0, Some(Duration::ZERO)));
        assert!(RetrySchedule::is_retryable(503, None));
        assert!(RetrySchedule::is_retryable(503, Some(Duration::ZERO)));
        assert!(RetrySchedule::is_retryable(429, Some(Duration::ZERO)));
        // 500/502/504 stay terminal on purpose: unlike 503 they carry no
        // "try again" contract, and a blind repeat of a write-adjacent fault
        // is how one failure becomes several.
        for s in [400, 401, 404, 409, 500, 502, 504] {
            assert!(!RetrySchedule::is_retryable(s, None), "{s} must not retry");
        }
    }

    #[test]
    fn exponential_backoff_doubles_and_caps() {
        let p = HttpRetryPolicy::new(4, Duration::from_millis(100), Duration::from_secs(2));
        let schedule = RetrySchedule::new(&p);
        assert_eq!(schedule.backoff(1, None), Duration::from_millis(100));
        assert_eq!(schedule.backoff(2, None), Duration::from_millis(200));
        assert_eq!(schedule.backoff(3, None), Duration::from_millis(400));
        // 100 * 2^30 would exceed the 2s cap.
        assert_eq!(schedule.backoff(31, None), Duration::from_secs(2));
    }

    #[test]
    fn backoff_saturates_at_extreme_attempts_and_zero_base() {
        let p = HttpRetryPolicy::new(u32::MAX, Duration::from_millis(100), Duration::from_secs(2));
        let schedule = RetrySchedule::new(&p);
        for attempt in [0, 32, 33, 64, u32::MAX] {
            assert!(
                schedule.backoff(attempt, None) <= Duration::from_secs(2),
                "{attempt}"
            );
        }
        assert_eq!(schedule.backoff(0, None), Duration::from_millis(100));
        assert_eq!(schedule.backoff(u32::MAX, None), Duration::from_secs(2));
        let huge = HttpRetryPolicy::new(4, Duration::MAX, Duration::MAX);
        assert_eq!(
            RetrySchedule::new(&huge).backoff(u32::MAX, None),
            Duration::MAX
        );

        let zero = HttpRetryPolicy::new(4, Duration::ZERO, Duration::from_secs(2));
        let schedule = RetrySchedule::new(&zero);
        for attempt in [0, 1, 2, u32::MAX] {
            assert_eq!(schedule.backoff(attempt, None), Duration::ZERO, "{attempt}");
            assert_eq!(
                schedule.sleep_delay(attempt, None),
                Duration::ZERO,
                "{attempt}"
            );
        }
        // A server wait still applies with a zero base.
        assert_eq!(
            schedule.backoff(1, Some(Duration::from_millis(300))),
            Duration::from_millis(300)
        );
    }

    #[test]
    fn retry_after_overrides_and_is_capped() {
        let p = HttpRetryPolicy::default();
        let schedule = RetrySchedule::new(&p);
        assert_eq!(
            schedule.backoff(1, Some(Duration::from_millis(500))),
            Duration::from_millis(500)
        );
        assert_eq!(
            schedule.backoff(1, Some(Duration::from_secs(99))),
            Duration::from_secs(2),
            "server hint is capped at max_delay"
        );
    }

    #[test]
    fn sleep_delay_spreads_clients_with_no_server_hint() {
        let p = HttpRetryPolicy::default();
        let schedule = RetrySchedule::new(&p);
        let delay = schedule.backoff(1, None);
        let samples: std::collections::HashSet<_> =
            (0..200).map(|_| schedule.sleep_delay(1, None)).collect();
        // A deterministic backoff synchronises every client that one 503
        // knocked down, making them retry in the same burst.
        assert!(samples.len() > 1);
        assert!(samples
            .iter()
            .all(|sample| Duration::ZERO <= *sample && *sample <= delay));
    }

    #[test]
    fn sleep_delay_honors_server_hint_as_an_exact_floor_when_it_is_the_delay() {
        let p = HttpRetryPolicy::default();
        let schedule = RetrySchedule::new(&p);
        let hint = Duration::from_millis(500);
        // When the server hint is the scheduled delay, no client can wake
        // before that floor even though the usual schedule is randomized.
        for _ in 0..200 {
            assert_eq!(schedule.sleep_delay(1, Some(hint)), hint);
        }
    }

    #[test]
    fn should_retry_respects_attempts_and_status() {
        let p = HttpRetryPolicy::default();
        let schedule = RetrySchedule::new(&p);
        let transient = BrainHttpError {
            metadata: None,
            status: 503,
            code: "engine.unavailable".into(),
            message: String::new(),
            field_errors: Vec::new(),
            engine_code: None,
        };
        let client_err = BrainHttpError {
            metadata: None,
            status: 401,
            code: "auth.invalid_key".into(),
            message: String::new(),
            field_errors: Vec::new(),
            engine_code: None,
        };
        assert!(schedule.should_retry(1, &transient, None));
        assert!(schedule.should_retry(2, &transient, None));
        assert!(
            !schedule.should_retry(5, &transient, None),
            "exhausted at max_attempts"
        );
        assert!(
            !schedule.should_retry(1, &client_err, None),
            "4xx never retries"
        );
    }

    #[test]
    fn rate_limit_without_a_hint_uses_the_retry_policy() {
        let p = HttpRetryPolicy::default();
        let schedule = RetrySchedule::new(&p);
        let rate_limit = failure::from_body(429, r#"{"code":"rate_limited"}"#);
        let quota = failure::from_body(429, r#"{"code":"quota.exceeded"}"#);
        assert!(schedule.should_retry(1, &rate_limit, None));
        assert!(!schedule.should_retry(p.max_attempts, &rate_limit, None));
        assert!(!schedule.should_retry(1, &quota, None));
        assert!(schedule.should_retry(1, &quota, Some(Duration::from_secs(1))));
        assert!(!schedule.should_retry(p.max_attempts, &quota, Some(Duration::from_secs(1))));
        let cap = failure::from_body(402, r#"{"code":"plan.limit_reached"}"#);
        assert!(!schedule.should_retry(1, &cap, Some(Duration::from_secs(1))));
    }
}
