"""Overload replay through both native muxes and the HTTP client."""

from unittest.mock import AsyncMock, Mock

import pytest

from brain_db_sdk.aio.mux import AsyncMuxConnection
from brain_db_sdk.errors import ServerError
from brain_db_sdk.http import BrainHttpClient, BrainHttpError, HttpRetryPolicy
from brain_db_sdk.mux import MuxConnection
from brain_db_sdk.retry import RetryPolicy
from brain_db_sdk.wire.envelope import CallOptions, decode_request, encode_request
from brain_db_sdk.wire.frame import FLAG_EOS, Frame
from brain_db_sdk.wire.opcode import Opcode
from brain_db_sdk.wire.types import ErrorCategory, ErrorCode, ErrorResponse

CASES = [
    pytest.param(True, 1, 10.0, 2, id="success"),
    pytest.param(True, 3, 10.0, 3, id="attempt-limit"),
    pytest.param(True, 3, 1.5, 2, id="wait-limit"),
    pytest.param(False, 1, 10.0, 1, id="keyless"),
]


@pytest.mark.parametrize("asynchronous", [False, True], ids=["sync", "async"])
@pytest.mark.parametrize(("keyed", "refusals", "budget", "attempts"), CASES)
async def test_native_overload(monkeypatch, asynchronous, keyed, refusals, budget, attempts):
    mux = object.__new__(AsyncMuxConnection if asynchronous else MuxConnection)
    mux._retry = RetryPolicy(max_attempts=3, max_delay=0.01, max_total_wait=budget)
    error = ServerError(
        ErrorResponse(
            code=ErrorCode.OVERLOADED,
            category=ErrorCategory.UNAVAILABLE,
            message="busy",
            details=None,
            retry_after_ms=1000,
        )
    )
    frame = Frame(int(Opcode.ENCODE_RESP), FLAG_EOS, 3, b"")
    calls = []
    sleeps = []

    def attempt(_opcode, payload, _timeout):
        calls.append(decode_request(payload)[0].idempotency_key)
        if len(calls) <= refusals:
            raise error
        return [frame]

    if asynchronous:
        mux._request_attempt = AsyncMock(side_effect=attempt)

        async def sleep(delay):
            sleeps.append(delay)

        monkeypatch.setattr("brain_db_sdk.aio.retry.asyncio.sleep", sleep)
    else:
        mux._request_attempt = Mock(side_effect=attempt)
        monkeypatch.setattr("brain_db_sdk.retry.time.sleep", sleeps.append)

    opcode = Opcode.ENCODE_REQ
    payload = encode_request(opcode, b"\xa0", CallOptions()) if keyed else b"\xa0\xa0"

    async def request():
        if asynchronous:
            return await mux.request(opcode, payload)
        return mux.request(opcode, payload)

    if attempts > refusals:
        assert await request() == [frame]
    else:
        with pytest.raises(ServerError) as caught:
            await request()
        assert caught.value is error
    assert len(calls) == attempts
    assert (calls[0] is not None) is keyed
    assert calls == [calls[0]] * attempts
    assert len(sleeps) == attempts - 1
    assert all(1.0 <= delay <= 1.2 for delay in sleeps)


@pytest.mark.parametrize("status", [503, 429])
@pytest.mark.parametrize(("keyed", "refusals", "budget", "attempts"), CASES)
def test_http_overload(monkeypatch, keyed, refusals, budget, attempts, status):
    client = BrainHttpClient(
        "brain_test",
        "http://127.0.0.1:8080",
        retry=HttpRetryPolicy(max_attempts=3, max_delay=0.01, max_total_wait=budget),
    )
    if not keyed:
        client._idempotency_key = ""
    error = (
        BrainHttpError(429, "rate_limited", "busy")
        if status == 429
        else BrainHttpError(503, "engine.unavailable", "busy", engine_code="overloaded")
    )
    error.retry_after = 1.0
    calls = []
    sleeps = []

    def attempt(*_, idempotency_key, **_kwargs):
        calls.append(idempotency_key)
        if len(calls) <= refusals:
            raise error
        return {"entity_id": "42"}

    monkeypatch.setattr(client, "_request_once", attempt)
    monkeypatch.setattr("brain_db_sdk.http.client.time.sleep", sleeps.append)
    if attempts > refusals:
        assert client.create_entity(1, "fact").entity_id == "42"
    else:
        with pytest.raises(BrainHttpError) as caught:
            client.create_entity(1, "fact")
        assert caught.value is error
    assert len(calls) == attempts
    assert bool(calls[0]) is keyed
    assert calls == [calls[0]] * attempts
    assert len(sleeps) == attempts - 1
    assert all(1.0 <= delay <= 1.2 for delay in sleeps)
