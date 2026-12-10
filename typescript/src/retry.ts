import { overloadDelayMs } from "./retry-delay.js";
import { currentContext } from "./otel.js";
import type { CallOptions } from "./wire/envelope.js";
/**
 * Retry policy and a helper that applies it to any async client operation.
 *
 * Native connections retry overload refusals. To opt into retrying other
 * transient failures, wrap a
 * call in `withRetry` and it re-runs the operation while the error is retryable
 * (`isRetryable`) and attempts remain, sleeping a backoff between tries. The
 * backoff honors a server-supplied `retryAfterMs` when present, else grows
 * exponentially from `baseDelayMs`, capped at `maxDelayMs`; the actual sleep
 * then gets full jitter (a random point in `[floor, delay]`, with the server
 * hint as the floor) so clients that failed together don't retry in lockstep.
 *
 * Each attempt receives the same metadata for one logical call. A server `ResourceExhausted` /
 * `Unavailable` verdict arrives as a normal ERROR frame, leaving the connection
 * usable — so those retry in place. A transport drop is reported retryable too,
 * but this SDK does not transparently reconnect a dropped socket: a retry over
 * a dead connection re-fails fast, so recover by opening a fresh connection.
 */

import { ServerError, isRetryable } from "./errors.js";
import { WireErrorCode } from "./wire/types.js";

/** How many times to retry and how long to wait between tries (milliseconds). */
export interface RetryPolicy {
  /** Total attempts including the first. `1` disables retry. */
  maxAttempts: number;
  /** First backoff; doubles each subsequent attempt. */
  baseDelayMs: number;
  /** Upper bound on any single backoff (also caps a server `retryAfter`). */
  maxDelayMs: number;
  /** Maximum cumulative backoff per logical request (default 10,000ms). */
  maxTotalWaitMs?: number;
}

/** The default policy: 5 attempts, 100ms base backoff, 5s cap. */
export const DEFAULT_RETRY_POLICY: RetryPolicy = {
  maxAttempts: 5,
  maxTotalWaitMs: 10_000,
  baseDelayMs: 100,
  maxDelayMs: 5000,
};

/** No retry: a single attempt. */
export const NO_RETRY: RetryPolicy = {
  maxAttempts: 1,
  baseDelayMs: 0,
  maxDelayMs: 0,
};

/**
 * Milliseconds to wait after `attempt` (1-based) failed and before the next
 * try, or `null` when no wait is needed. A server-sent `serverRetryAfterMs`
 * overrides the exponential schedule (still capped at `maxDelayMs`).
 */
export function backoffMs(
  policy: RetryPolicy,
  attempt: number,
  serverHintMs: number | null,
): number | null {
  if (serverHintMs !== null) {
    return Math.min(serverHintMs, policy.maxDelayMs);
  }
  if (policy.baseDelayMs <= 0) return null;
  const delay = policy.baseDelayMs * 2 ** Math.max(0, attempt - 1);
  return Math.min(delay, policy.maxDelayMs);
}

function serverRetryAfterMs(err: unknown): number | null {
  if (err instanceof ServerError && err.retryAfterMs !== null) {
    return err.retryAfterMs;
  }
  return null;
}

/**
 * Apply full jitter to a computed backoff: a uniformly random delay in
 * `[floor, delay]`. `floor` honors a server-supplied `retryAfter` (we never
 * wake sooner than the server asked); with no server floor it is zero, so the
 * sleep is anywhere in `[0, delay]`. Spreads a herd of clients that failed
 * together so they don't re-hit the server in lockstep.
 */
function jittered(delayMs: number, floorMs: number): number {
  const floor = Math.min(floorMs, delayMs);
  if (delayMs <= floor) return floor;
  return floor + Math.random() * (delayMs - floor);
}

function sleep(ms: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

function isOverloaded(err: unknown): err is ServerError {
  return err instanceof ServerError && err.code === Number(WireErrorCode.Overloaded);
}

export function overloadRetryDelay(
  policy: RetryPolicy,
  eligible: () => boolean,
): (attempt: number, err: unknown, remaining: number) => number | null {
  return (attempt, err, remaining) => {
    if (!(attempt < policy.maxAttempts) || !isOverloaded(err) || (attempt === 1 && !eligible())) {
      return null;
    }
    const floor = err.retryAfterMs ?? backoffMs(policy, attempt, null) ?? 0;
    return overloadDelayMs(floor, remaining);
  };
}

export async function runRetry<T>(
  op: () => Promise<T>,
  policy: RetryPolicy,
  nextDelay: (attempt: number, err: unknown, remaining: number) => number | null,
): Promise<T> {
  let remaining = policy.maxTotalWaitMs ?? 10_000;
  let attempt = 1;
  for (;;) {
    try {
      return await op();
    } catch (err) {
      const delay = nextDelay(attempt, err, remaining);
      if (delay === null) throw err;
      if (delay > 0) await sleep(delay);
      remaining -= delay;
      attempt += 1;
    }
  }
}

/**
 * Run `op`, retrying per `policy` while the error is retryable and attempts
 * remain. Forward the supplied options to the same verb on each attempt.
 */
export async function withRetry<T>(
  op: (options: CallOptions) => Promise<T>,
  policy: RetryPolicy = DEFAULT_RETRY_POLICY,
): Promise<T> {
  const traceContext = currentContext();
  const options: CallOptions = {
    idempotencyKey: crypto.getRandomValues(new Uint8Array(16)),
    ...(traceContext === undefined ? {} : { traceContext }),
  };
  return runRetry(
    () => op(options),
    policy,
    (attempt, err, remaining) => {
      if (!(attempt < policy.maxAttempts) || isOverloaded(err) || !isRetryable(err)) return null;
      const hint = serverRetryAfterMs(err);
      const backoff = backoffMs(policy, attempt, hint) ?? 0;
      const delay = jittered(backoff, hint ?? 0);
      return delay <= remaining ? delay : null;
    },
  );
}
