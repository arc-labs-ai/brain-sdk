"""Provider-key requests are gated by the established wire peer or HTTP base URL."""

import asyncio
import json
import socket
import ssl
import urllib.request
from io import BytesIO
from unittest.mock import AsyncMock, MagicMock, Mock

import pytest

from brain_db_sdk import (
    AsyncBrainClient,
    AsyncMuxConnection,
    Auth,
    BrainClient,
    ClientConfig,
    InsecureTransport,
    MuxConnection,
    is_retryable,
)
from brain_db_sdk.http import BrainHttpClient, BrainHttpError, HttpRetryPolicy
from brain_db_sdk.http import InsecureTransport as HttpInsecureTransport
from brain_db_sdk.wire.frame import decode_frame
from brain_db_sdk.wire.opcode import Opcode
from brain_db_sdk.wire.types import (
    EmbedCredentialPutRequest,
    LlmCredentialPutRequest,
    decode_payload,
)

PROVIDER_KEY = "provider-key-that-must-stay-private"
REFUSAL = (
    "refusing to send a provider key over a plaintext connection to a non-loopback host; "
    "connect with TLS"
)


class _FrameWritten(Exception):
    """Stop at the mock transport write so no response fixture is needed."""


@pytest.fixture(params=["put_llm_credential", "put_embed_credential"])
def wire_call(request):
    if request.param == "put_llm_credential":
        payload = LlmCredentialPutRequest(
            "openai", "acme", "https://api.openai.com/v1", "gpt-4o", PROVIDER_KEY, b"\x00" * 16
        )
        return request.param, payload, Opcode.LLM_CREDENTIAL_PUT_REQ
    payload = EmbedCredentialPutRequest("openai", PROVIDER_KEY, b"\x00" * 16)
    return request.param, payload, Opcode.EMBED_CREDENTIAL_PUT_REQ


@pytest.fixture(
    params=[
        pytest.param(("localhost", ("192.0.2.1", 18080), False, False), id="remote-plaintext"),
        pytest.param(("remote.example", ("127.25.0.2", 18080), False, True), id="ipv4-loopback"),
        pytest.param(("remote.example", ("::1", 18080, 0, 0), False, True), id="ipv6-loopback"),
        pytest.param(
            ("remote.example", ("::ffff:127.25.0.2", 18080, 0, 0), False, True),
            id="mapped-loopback",
        ),
        pytest.param(
            ("localhost", ("::ffff:192.0.2.1", 18080, 0, 0), False, False), id="mapped-remote"
        ),
        pytest.param(("remote.example", ("192.0.2.1", 18080), True, True), id="remote-tls"),
    ]
)
def wire_transport(request):
    return request.param


def _assert_wire_refusal(error):
    assert type(error) is InsecureTransport
    assert str(error) == REFUSAL
    assert PROVIDER_KEY not in repr(error)
    assert not is_retryable(error)


def _assert_wire_write(write, opcode, payload):
    write.assert_called_once()
    frame, rest = decode_frame(write.call_args.args[0])
    assert not rest
    assert frame.opcode == opcode
    assert decode_payload(type(payload), frame.payload).api_key == PROVIDER_KEY


def test_sync_wire_credential_transport(monkeypatch, wire_call, wire_transport):
    method, payload, opcode = wire_call
    host, peer, tls, allowed = wire_transport
    raw_socket = Mock(spec=socket.socket)
    connected_socket = raw_socket
    if tls:
        connected_socket = Mock(spec=ssl.SSLSocket)
        connected_socket.version.return_value = "TLSv1.3"
        monkeypatch.setattr(ssl.SSLContext, "wrap_socket", Mock(return_value=connected_socket))
    connected_socket.getpeername.return_value = peer
    connected_socket.sendall.side_effect = _FrameWritten
    monkeypatch.setattr(socket, "create_connection", Mock(return_value=raw_socket))
    monkeypatch.setattr(MuxConnection, "handshake", Mock(return_value=MagicMock()))
    monkeypatch.setattr(MuxConnection, "_reader_loop", Mock())
    monkeypatch.setattr(MuxConnection, "_watchdog_loop", Mock())

    client = BrainClient.connect_with(host, 18080, ClientConfig(auth=Auth.token(b"token"), tls=tls))
    # Only the original connected peer should count.
    connected_socket.getpeername.return_value = ("192.0.2.2" if allowed else "127.0.0.1", 18080)
    if allowed:
        with pytest.raises(_FrameWritten):
            getattr(client, method)(payload)
        _assert_wire_write(connected_socket.sendall, opcode, payload)
    else:
        with pytest.raises(InsecureTransport) as caught:
            getattr(client, method)(payload)
        _assert_wire_refusal(caught.value)
        connected_socket.sendall.assert_not_called()


async def test_async_wire_credential_transport(monkeypatch, wire_call, wire_transport):
    method, payload, opcode = wire_call
    host, peer, tls, allowed = wire_transport
    writer = Mock(spec=asyncio.StreamWriter)
    extra = {"peername": peer, "ssl_object": Mock(spec=ssl.SSLObject) if tls else None}
    writer.get_extra_info.side_effect = extra.get
    writer.write.side_effect = _FrameWritten
    monkeypatch.setattr(
        asyncio, "open_connection", AsyncMock(return_value=(asyncio.StreamReader(), writer))
    )
    monkeypatch.setattr(AsyncMuxConnection, "handshake", AsyncMock(return_value=MagicMock()))

    client = await AsyncBrainClient.connect_with(
        host, 18080, ClientConfig(auth=Auth.token(b"token"), tls=tls)
    )
    try:
        extra["peername"] = ("192.0.2.2" if allowed else "127.0.0.1", 18080)
        if allowed:
            with pytest.raises(_FrameWritten):
                await getattr(client, method)(payload)
            _assert_wire_write(writer.write, opcode, payload)
        else:
            with pytest.raises(InsecureTransport) as caught:
                await getattr(client, method)(payload)
            _assert_wire_refusal(caught.value)
            writer.write.assert_not_called()
    finally:
        await client._conn.aclose()


@pytest.mark.parametrize(
    ("method", "args", "http_method", "path"),
    [
        ("put_llm_credential", ("openai", "gpt-4o"), "PUT", "/v1/llm-credential"),
        ("test_llm_credential", ("openai",), "POST", "/v1/llm-credential/test"),
    ],
)
@pytest.mark.parametrize(
    ("base_url", "allowed"),
    [
        ("http://edge.example", False),
        ("http://localhost@edge.example", False),
        ("http://localhost", True),
        ("http://127.25.0.2", True),
        ("http://[::1]", True),
        ("https://edge.example", True),
    ],
)
def test_http_credential_transport(monkeypatch, method, args, http_method, path, base_url, allowed):
    response = {
        "provider": "openai",
        "model": "gpt-4o",
        "base_url": "https://api.openai.com/v1",
        "fingerprint": "…vate",
        "created_at_unix_secs": 1,
        "status": "valid",
        "valid": True,
    }
    urlopen = Mock(return_value=BytesIO(json.dumps(response).encode()))
    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    # A plaintext (loopback) key request goes through a proxy-free opener, so an
    # HTTP_PROXY in the environment cannot relay the key off the machine.
    opener_open = Mock(return_value=BytesIO(json.dumps(response).encode()))
    monkeypatch.setattr(
        urllib.request.OpenerDirector,
        "open",
        lambda _self, req, timeout=None: opener_open(req, timeout=timeout),
    )
    retry = HttpRetryPolicy()
    client = BrainHttpClient("brain_test-token", base_url=base_url, retry=retry)
    if allowed:
        getattr(client, method)(*args, PROVIDER_KEY)
        plaintext = base_url.startswith("http://")
        used, unused = (opener_open, urlopen) if plaintext else (urlopen, opener_open)
        used.assert_called_once()
        unused.assert_not_called()
        if plaintext:
            assert not any(
                isinstance(h, urllib.request.ProxyHandler) and h.proxies
                for h in client._key_opener.handlers
            )
        sent = used.call_args.args[0]
        assert sent.full_url == base_url + path
        assert sent.get_method() == http_method
        assert json.loads(sent.data)["api_key"] == PROVIDER_KEY
    else:
        with pytest.raises(HttpInsecureTransport) as caught:
            getattr(client, method)(*args, PROVIDER_KEY)
        error = caught.value
        assert isinstance(error, BrainHttpError)
        assert isinstance(error, InsecureTransport)
        assert str(error) == REFUSAL
        assert PROVIDER_KEY not in repr(error)
        assert not retry.should_retry(1, error)
        urlopen.assert_not_called()
        opener_open.assert_not_called()
