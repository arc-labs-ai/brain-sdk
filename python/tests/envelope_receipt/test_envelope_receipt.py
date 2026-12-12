import asyncio
import json
from http.client import HTTPMessage
from io import BytesIO
from types import SimpleNamespace
from urllib.error import HTTPError

import pytest
from aio_harness import MockBrain, mock_encode_response, serve_handshake_then

from brain_db_sdk import otel
from brain_db_sdk.aio import AsyncBrainClient
from brain_db_sdk.client import Auth, BrainClient
from brain_db_sdk.errors import ServerError
from brain_db_sdk.http import BrainHttpClient, BrainHttpError, HttpReceipt, HttpReceiptOutcome
from brain_db_sdk.http.retry import HttpRetryPolicy
from brain_db_sdk.verbs import EncodeBuilder
from brain_db_sdk.wire.envelope import CallOptions, Receipt, ReceiptOutcome
from brain_db_sdk.wire.opcode import Opcode

KEY = b"k" * 16
TRACEPARENT = "00-11111111111111111111111111111111-2222222222222222-01"


@pytest.mark.parametrize("asynchronous", [False, True])
@pytest.mark.parametrize("active_span", [False, True])
async def test_envelope_receipt(monkeypatch, asynchronous, active_span):
    span = SimpleNamespace(
        is_valid=True,
        trace_id=int("11" * 16, 16),
        span_id=int("22" * 8, 16),
        trace_flags=1,
        trace_state=SimpleNamespace(to_header=lambda: "vendor=sample"),
    )

    def import_trace(name):
        assert name == "opentelemetry.trace"
        if not active_span:
            raise ModuleNotFoundError(name, name=name)
        return SimpleNamespace(
            get_current_span=lambda: SimpleNamespace(get_span_context=lambda: span)
        )

    monkeypatch.setattr(otel, "import_module", import_trace)
    seen = []

    async def respond(peer, frame):
        seen.append((frame.opcode, frame.stream_id, peer.frames.options[frame.stream_id]))
        if len(seen) == 1:
            await peer.write(Opcode.ENCODE_RESP, frame.stream_id, mock_encode_response(42))
        else:
            await peer.error(frame.stream_id)

    async def serve(peer):
        await serve_handshake_then(peer, respond)

    auth = Auth.token(b"brain_test")
    request = EncodeBuilder("example").build()
    options = CallOptions(idempotency_key=KEY)

    def sync_calls(host, port):
        with BrainClient.connect(host, port, auth) as client:
            result = client.encode(request, options)
            with pytest.raises(ServerError) as refusal:
                client.encode(request, options)
            return result, refusal.value

    async with MockBrain(serve) as peer:
        if asynchronous:
            async with await AsyncBrainClient.connect(peer.host, peer.port, auth) as client:
                result = await client.encode(request, options)
                with pytest.raises(ServerError) as refusal:
                    await client.encode(request, options)
                error = refusal.value
        else:
            result, error = await asyncio.to_thread(sync_calls, peer.host, peer.port)

    assert len(seen) == 2
    expected_trace = otel.TraceContext(TRACEPARENT, "vendor=sample") if active_span else None
    for opcode, _, sent in seen:
        assert opcode == Opcode.ENCODE_REQ
        assert sent.idempotency_key == KEY
        assert sent.trace_context == expected_trace

    success_id, error_id = seen[0][1], seen[1][1]
    assert result.value.memory_id == 42
    assert result.server_request_id == success_id
    assert result.receipt == Receipt(
        Opcode.ENCODE_REQ, success_id, False, {}, 1, ReceiptOutcome("ok")
    )
    assert error.server_request_id == error_id
    assert error.receipt == Receipt(
        Opcode.ENCODE_REQ, error_id, False, {}, 1, ReceiptOutcome("refused", 1)
    )


def test_http_envelope_receipt(monkeypatch):
    request_id = "5eed000100030000000000000000002a"
    receipt = {
        "op": "entity_create",
        "server_request_id": request_id,
        "replayed": False,
        "stages_us": {"apply": 3},
        "total_us": 7,
        "outcome": {"kind": "ok"},
    }
    replies = iter(
        [
            (200, {"entity_id": "42", "receipt": receipt}),
            (
                403,
                {"receipt": {**receipt, "outcome": {"kind": "refused", "code": "space_not_found"}}},
            ),
            (503, {"detail": "gateway unavailable"}),
        ]
    )
    trace = otel.TraceContext(TRACEPARENT, "vendor=sample")
    monkeypatch.setattr("brain_db_sdk.http.client.current_context", lambda: trace)

    def open_request(request, *, timeout):
        assert timeout == 30.0
        assert request.get_header("Traceparent") == TRACEPARENT
        assert request.get_header("Tracestate") == "vendor=sample"
        status, payload = next(replies)
        headers = HTTPMessage()
        if status != 503:
            headers["brain-server-request-id"] = request_id
        body = BytesIO(json.dumps(payload).encode())
        if status >= 400:
            raise HTTPError(request.full_url, status, "scripted error", headers, body)
        body.headers = headers
        return body

    client = BrainHttpClient("brain_test", "https://edge.example", retry=HttpRetryPolicy.none())
    monkeypatch.setattr(client._opener, "open", open_request)
    result = client.create_entity(1, "example")
    expected_id = int(request_id, 16)
    assert result.server_request_id == expected_id
    assert result.receipt == HttpReceipt(
        op="entity_create",
        server_request_id=request_id,
        replayed=False,
        stages_us={"apply": 3},
        total_us=7,
        outcome=HttpReceiptOutcome("ok"),
    )
    with pytest.raises(BrainHttpError) as refusal:
        client.create_entity(1, "example")
    assert refusal.value.status == 403
    assert refusal.value.server_request_id == expected_id
    assert refusal.value.receipt == HttpReceipt(
        op="entity_create",
        server_request_id=request_id,
        replayed=False,
        stages_us={"apply": 3},
        total_us=7,
        outcome=HttpReceiptOutcome("refused", "space_not_found"),
    )
    with pytest.raises(BrainHttpError) as gateway_error:
        client.create_entity(1, "example")
    assert gateway_error.value.status == 503
    assert gateway_error.value.server_request_id is None
    assert gateway_error.value.receipt is None
