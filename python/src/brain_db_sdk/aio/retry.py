"""Retry for coroutine operations.

The asyncio twin of :mod:`brain_db_sdk.retry`, and deliberately thin: the
policy type and the whole backoff decision are imported from there, so the two
tiers cannot drift into different curves. All that differs is ``await
asyncio.sleep`` instead of ``time.sleep`` — which is the point, because a
blocking sleep inside a coroutine stalls every other task on the loop, not just
the one retrying.

Each attempt receives the same metadata for one logical call.
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import Awaitable, Callable
from typing import Optional, TypeVar

from brain_db_sdk.errors import is_retryable
from brain_db_sdk.otel import current_context
from brain_db_sdk.retry import RetryPolicy, sleep_before_retry
from brain_db_sdk.wire.envelope import CallOptions

T = TypeVar("T")


async def with_retry(
    op: Callable[[CallOptions], Awaitable[T]],
    policy: Optional[RetryPolicy] = None,
) -> T:
    """Retry one logical call with the same options on every attempt.

    Forward the options to the same native verb and request on every attempt.
    """
    policy = policy or RetryPolicy()
    options = CallOptions(idempotency_key=os.urandom(16), trace_context=current_context())
    attempt = 1
    while True:
        try:
            return await op(options)
        except Exception as exc:
            if attempt < policy.max_attempts and is_retryable(exc):
                delay = sleep_before_retry(policy, attempt, exc)
                if delay:
                    await asyncio.sleep(delay)
                attempt += 1
                continue
            raise


__all__ = ["RetryPolicy", "with_retry"]
