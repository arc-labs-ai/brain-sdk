//! Retry policy for the HTTP tier.
//!
//! HTTP 503 with engine code `overloaded` can be replayed with a stable
//! write key. The following verbs retry only overload and rate-limit refusals:
//!
//! `link`, `create_entity`, `resolve_entity`, `create_statement`,
//! `create_relation`, `supersede_statement`, `supersede_relation`,
//! `merge_entities`, `unmerge_entity`, `upload_schema`, `replace_schema`,
//! `drop_schema`, `put_llm_credential`.
//!
//! `subscribe` opens a stream and never enters the retry path at all: only the
//! caller knows where to resume it.
//!
//! Everything else is retried: every read whatever its method (`recall`,
//! `plan`, `reason`, `traverse_relations`, `validate_schema`, `query_explain`,
//! `query_trace`, `verify_llm_credential`, every GET),
//! every delete and tombstone (`forget`, `unlink`, `delete_space`,
//! `delete_session`, `delete_llm_credential`, `tombstone_entity`,
//! `tombstone_statement`, `tombstone_relation`, `retract_statement`),
//! `update_entity` and `rename_entity`, `create_space` and `create_session`,
//! `materialize_procedural`, and `encode`, which Brain dedupes on
//! `(space, session, BLAKE3(text))` so a repeat returns the first memory's id
//! with `was_deduplicated` set. `encode_vector` is retried on the same
//! grounds: it dedupes on the same key by default, so a repeated attempt
//! converges on the first memory unless the caller cleared `deduplicate` to
//! ask for two.
//!
//! Idempotent calls also retry transport/timeout errors and other HTTP 503s.
//! HTTP 429 is retryable with a valid integer-seconds `Retry-After` or the
//! `rate_limited` code. These 429s and engine overloads use the server hint
//! as the minimum wait, or exponential backoff when no hint is available.
//! Retries stop when the next wait or attempt would exceed the budget.

use std::time::Duration;

use super::retry_schedule::RetrySchedule;

/// How many times to retry and how long to wait between tries.
#[derive(Clone, Debug)]
pub struct HttpRetryPolicy {
    /// Total attempts including the first. `1` disables retry.
    pub max_attempts: u32,
    /// First backoff; doubles each subsequent attempt.
    pub base_delay: Duration,
    /// Upper bound on any single backoff (also caps a server `Retry-After`).
    pub max_delay: Duration,
    /// Maximum cumulative backoff per logical request.
    pub max_total_wait: Duration,
}

impl Default for HttpRetryPolicy {
    /// 5 attempts, 100ms base backoff, 2s cap.
    fn default() -> Self {
        Self {
            max_attempts: 5,
            base_delay: Duration::from_millis(100),
            max_total_wait: Duration::from_secs(10),
            max_delay: Duration::from_secs(2),
        }
    }
}

impl HttpRetryPolicy {
    /// No retry: a single attempt.
    #[must_use]
    pub fn none() -> Self {
        Self {
            max_attempts: 1,
            base_delay: Duration::ZERO,
            max_delay: Duration::ZERO,
            max_total_wait: Duration::ZERO,
        }
    }

    /// An explicit policy. `max_attempts` is floored at `1`.
    #[must_use]
    pub fn new(max_attempts: u32, base_delay: Duration, max_delay: Duration) -> Self {
        Self {
            max_attempts: max_attempts.max(1),
            base_delay,
            max_delay,
            max_total_wait: Duration::from_secs(10),
        }
    }

    /// Wait for the overload hint or the exponential schedule, within budget.
    #[must_use]
    pub fn overload_delay(
        &self,
        attempt: u32,
        hint: Option<Duration>,
        remaining: Duration,
    ) -> Option<Duration> {
        crate::retry::overload_delay(
            hint.unwrap_or_else(|| RetrySchedule::new(self).backoff(attempt, None)),
            remaining,
        )
    }
}
