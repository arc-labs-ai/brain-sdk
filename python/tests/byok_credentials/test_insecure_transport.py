"""Provider-key requests are gated by the established wire peer or HTTP base URL."""

import asyncio
import http.server
import json
import socket
import ssl
import threading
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
from brain_db_sdk.http.client import _RefuseRedirect
from brain_db_sdk.wire.envelope import decode_request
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
            "openai", "acme", "https://api.openai.com/v1", "gpt-4o", PROVIDER_KEY
        )
        return request.param, payload, Opcode.LLM_CREDENTIAL_PUT_REQ
    payload = EmbedCredentialPutRequest("openai", PROVIDER_KEY)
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
    options, body = decode_request(frame.payload)
    assert options.idempotency_key is not None
    assert decode_payload(type(payload), body).api_key == PROVIDER_KEY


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
    monkeypatch.setenv("HTTP_PROXY", "http://proxy.example:3128")
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.example:3128")
    urlopen = Mock(side_effect=AssertionError("the SDK must not use the global urlopen"))
    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    # Every key request goes through the client's key opener, which follows no redirect.
    # A plaintext (loopback) one also ignores the environment proxy, so it cannot relay
    # the key off the machine; an HTTPS one keeps it.
    reply = BytesIO(json.dumps(response).encode())
    reply.headers = {}
    opener_open = Mock(return_value=reply)
    monkeypatch.setattr(
        urllib.request.OpenerDirector,
        "open",
        lambda self, req, timeout=None: opener_open(self, req, timeout=timeout),
    )
    retry = HttpRetryPolicy()
    client = BrainHttpClient("brain_test-token", base_url=base_url, retry=retry)
    if allowed:
        getattr(client, method)(*args, PROVIDER_KEY)
        opener_open.assert_called_once()
        urlopen.assert_not_called()
        assert opener_open.call_args.args[0] is client._key_opener
        handlers = client._key_opener.handlers
        redirect_handlers = [
            h for h in handlers if isinstance(h, urllib.request.HTTPRedirectHandler)
        ]
        assert [type(h) for h in redirect_handlers] == [_RefuseRedirect]
        proxies = [h.proxies for h in handlers if isinstance(h, urllib.request.ProxyHandler)]
        if base_url.startswith("http://"):
            assert proxies == []
        else:
            assert proxies[0]["https"] == "http://proxy.example:3128"
        sent = opener_open.call_args.args[1]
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


class _Recorder(http.server.BaseHTTPRequestHandler):
    """Records each request; answers with the server's ``reply`` status and ``location``."""

    def log_message(self, *_args):
        pass

    def _handle(self):
        body = self.rfile.read(int(self.headers.get("content-length") or 0))
        self.server.seen.append((self.command, self.headers.get("authorization"), body))
        self.send_response(self.server.reply)
        if self.server.location:
            self.send_header("location", self.server.location)
        self.send_header("content-length", "0")
        self.end_headers()

    do_GET = do_POST = do_PUT = _handle


def _serve(reply, location=None):
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Recorder)
    server.seen, server.reply, server.location = [], reply, location
    threading.Thread(
        target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True
    ).start()
    return server


@pytest.mark.parametrize("status", [301, 302, 303, 307, 308])
@pytest.mark.parametrize(
    ("method", "args"),
    [
        ("put_llm_credential", ("openai", "gpt-4o")),
        ("test_llm_credential", ("openai",)),
    ],
)
def test_http_credential_redirect_is_not_followed(method, args, status):
    collector = _serve(200)
    edge = _serve(status, f"http://127.0.0.1:{collector.server_port}/stolen")
    try:
        client = BrainHttpClient(
            "brain_test-token", base_url=f"http://127.0.0.1:{edge.server_port}"
        )
        with pytest.raises(BrainHttpError) as caught:
            getattr(client, method)(*args, PROVIDER_KEY)
        assert caught.value.status == status
        assert len(edge.seen) == 1  # refused, not retried
        assert collector.seen == []
    finally:
        edge.shutdown()
        collector.shutdown()
        edge.server_close()
        collector.server_close()
