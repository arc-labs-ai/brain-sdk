"""Retry policy and a helper that applies it to any client operation.

Native connections retry overload refusals. To opt into retrying other
transient failures, wrap a
call in :func:`with_retry` and it re-runs the operation while the error is
retryable (:func:`brain_db_sdk.errors.is_retryable`) and attempts remain,
sleeping a backoff between tries. The backoff honors a server-supplied
``retry_after_ms`` when present, else grows exponentially from ``base_delay``,
capped at ``max_delay``; the actual sleep then gets full jitter (a random point
in ``[floor, delay]``, with the server hint as the floor) so clients that failed
together don't retry in lockstep.

Each attempt receives the same metadata for one logical call. A server ``ResourceExhausted`` /
``Unavailable`` verdict arrives as a normal ERROR frame, leaving the connection
usable — so those retry in place. A transport drop is reported retryable too,
but on a single non-reconnecting connection it re-fails fast; transparent
reconnect is a later phase.
"""

from __future__ import annotations

import os
import random
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Optional, TypeVar

from .errors import ServerError, is_retryable
from .otel import current_context
from .wire.envelope import CallOptions
from .wire.types import ErrorCode

T = TypeVar("T")


def _jittered(delay: float, floor: float) -> float:
    """Apply full jitter to a computed backoff: a uniformly random delay in
    ``[floor, delay]``. ``floor`` honors a server-supplied ``retry_after`` (we
    never wake sooner than the server asked); with no server floor it is zero,
    so the sleep is anywhere in ``[0, delay]``. Spreads a herd of clients that
    failed together so they don't re-hit the server in lockstep."""
    floor = min(floor, delay)
    if delay <= floor:
        return floor
    # Retry jitter is scheduling, not a secret; `random` is the right tool.
    return random.uniform(floor, delay)  # noqa: S311


@dataclass
class RetryPolicy:
    """How many times to retry and how long to wait between tries.

    ``max_attempts`` is the total attempts including the first (1 disables
    retry). ``base_delay`` is the first backoff and doubles each subsequent
    attempt; ``max_delay`` caps any single backoff (and a server
    ``retry_after``). Delays are in seconds.
    """

    max_attempts: int = 5
    base_delay: float = 0.1
    max_delay: float = 5.0
    max_total_wait: float = 10.0

    @staticmethod
    def none() -> RetryPolicy:
        """No retry: a single attempt."""
        return RetryPolicy(max_attempts=1, base_delay=0.0, max_delay=0.0)

    def backoff(self, attempt: int, server_retry_after: Optional[float]) -> Optional[float]:
        """Seconds to wait after ``attempt`` (1-based) failed and before the
        next try, or ``None`` when no wait is needed. A server-sent
        ``retry_after`` overrides the exponential schedule (still capped)."""
        if server_retry_after is not None:
            return min(server_retry_after, self.max_delay)
        if self.base_delay <= 0.0:
            return None
        delay = self.base_delay * (2 ** max(0, attempt - 1))
        return min(delay, self.max_delay)


def _server_retry_after_seconds(exc: BaseException) -> Optional[float]:
    if isinstance(exc, ServerError) and exc.retry_after_ms is not None:
        return exc.retry_after_ms / 1000.0
    return None


def sleep_before_retry(policy: RetryPolicy, attempt: int, exc: BaseException) -> Optional[float]:
    """How long to wait after ``attempt`` (1-based) failed with ``exc``, or
    ``None`` when the next try should go straight out.

    The whole decision — the server's ``retry_after`` hint, the exponential
    schedule, the cap, and the jitter that keeps a herd from retrying in
    lockstep — lives here so the synchronous :func:`with_retry` and the
    asyncio one cannot drift into two different backoff curves. They differ
    only in how they wait out the number this returns.
    """
    server_floor = _server_retry_after_seconds(exc)
    delay = policy.backoff(attempt, server_floor)
    if not delay:
        return None
    # The server hint is the floor; jitter spreads the actual sleep across
    # [floor, delay]. `backoff` already capped the hint at max_delay.
    floor = min(server_floor, policy.max_delay) if server_floor is not None else 0.0
    return _jittered(delay, floor)


def is_overloaded(exc: BaseException) -> bool:
    return isinstance(exc, ServerError) and exc.code == ErrorCode.OVERLOADED


def overload_delay(floor: float, remaining: float) -> float | None:
    """Apply positive jitter within the remaining wait budget."""
    if not 0.0 <= floor <= remaining:
        return None
    return _jittered(min(floor * 1.2, remaining), floor)


def overload_retry_delay(
    policy: RetryPolicy, eligible: Callable[[], bool]
) -> Callable[[int, Exception, float], float | None]:
    def next_delay(attempt: int, exc: Exception, remaining: float) -> float | None:
        if not (
            attempt < policy.max_attempts
            and is_overloaded(exc)
            and (attempt > 1 or eligible())
        ):
            return None
        hint = _server_retry_after_seconds(exc)
        floor = hint if hint is not None else policy.backoff(attempt, None)
        return overload_delay(floor or 0.0, remaining)

    return next_delay


def explicit_retry_delay(
    policy: RetryPolicy,
) -> Callable[[int, Exception, float], float | None]:
    def next_delay(attempt: int, exc: Exception, remaining: float) -> float | None:
        if attempt >= policy.max_attempts or is_overloaded(exc) or not is_retryable(exc):
            return None
        delay = sleep_before_retry(policy, attempt, exc) or 0.0
        return delay if delay <= remaining else None

    return next_delay


def run_retry(
    op: Callable[[], T],
    budget: float,
    next_delay: Callable[[int, Exception, float], float | None],
) -> T:
    attempt = 1
    while True:
        try:
            return op()
        except Exception as exc:
            delay = next_delay(attempt, exc, budget)
            if delay is None:
                raise
            if delay:
                time.sleep(delay)
            budget -= delay
            attempt += 1


def with_retry(op: Callable[[CallOptions], T], policy: Optional[RetryPolicy] = None) -> T:
    """Retry one logical call with the same options on every attempt.

    Forward the options to the same native verb and request on every attempt.
    """
    policy = policy or RetryPolicy()
    options = CallOptions(idempotency_key=os.urandom(16), trace_context=current_context())
    return run_retry(lambda: op(options), policy.max_total_wait, explicit_retry_delay(policy))


__all__ = ["RetryPolicy", "sleep_before_retry", "with_retry"]
