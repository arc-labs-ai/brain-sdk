"""Multiplexed connection: many requests in flight at once over one socket.

A :class:`MuxConnection` is the SDK's one connection type. It runs a background
**reader thread** that demultiplexes every inbound frame to the waiting request
by its ``stream_id``, so callers issue requests concurrently
from many threads over one shared connection. Each request registers a
thread-safe queue under a fresh ``stream_id``, writes its frame (writes are
serialized by a lock so frames never interleave), and drains frames from its
queue until the EOS frame — so streaming verbs (RECALL / QUERY) and single-shot
verbs share one path. When the reader thread dies (a transport drop or a fatal
frame-codec error) it fails every outstanding request.

``stream_id`` 0 is the handshake stream; the handshake registers a queue on it
and completes before request streams (numbered from 1) are issued.
"""

from __future__ import annotations

import contextlib
import queue
import socket
import ssl
import threading
import time
import weakref
from collections.abc import Callable
from dataclasses import dataclass
from typing import TypeVar, Union

from .errors import BrainTimeout, ConnectionClosed, ProtocolError, ServerError
from .retry import RetryPolicy, overload_retry_delay, run_retry
from .transport import check_provider_key_transport, is_loopback_peer, read_frame, write_frame
from .wire.envelope import (
    DEFAULT_CALL_OPTIONS,
    Answered,
    CallOptions,
    ResponseEnvelope,
    can_retry_overload,
    decode_response,
    encode_request,
)
from .wire.frame import FLAG_EOS, MAX_PAYLOAD_BYTES, Frame
from .wire.opcode import Opcode
from .wire.types import (
    AuthOkPayload,
    AuthPayload,
    ByeRequest,
    ClientPongRequest,
    ErrorResponse,
    HelloPayload,
    ServerPingResponse,
    SubscribeRequest,
    SubscriptionCursor,
    SubscriptionEvent,
    UnsubscribeRequest,
    UnsubscribeResponse,
    WelcomePayload,
    _WirePayload,
    decode_payload,
    encode_payload,
)

_T = TypeVar("_T")

HANDSHAKE_STREAM_ID = 0


# How long a push-stream wait blocks before looping round. A subscription has no
# deadline, but a `queue.Queue.get()` with no timeout cannot be interrupted, so
# a script sitting in `for event in sub:` would swallow Ctrl-C. Waking once a
# second and going straight back to waiting costs nothing and keeps the
# interpreter's signal handling alive.
_PUSH_WAIT_POLL_SECONDS = 1.0


@dataclass(frozen=True)
class HandshakeOutcome:
    """What the server told us during the handshake."""

    welcome: WelcomePayload
    auth_ok: AuthOkPayload


# Sentinel a per-stream queue receives when the connection fails, so a blocked
# request wakes and re-raises rather than hanging.
class _Closed:
    def __init__(self, error: Exception) -> None:
        self.error = error


# What a per-stream route queue carries: response frames, or the `_Closed`
# sentinel once the reader thread has failed the connection. Naming the union
# is what lets a type checker see through `_register` / `_next` instead of
# treating every frame they hand back as unknown. `queue.Queue` has supported
# subscripting at runtime since 3.9, which is this package's floor.
_RouteQueue = queue.Queue[Union[Frame, "_Closed"]]


class MuxConnection:
    """A connection that serves many concurrent requests over one socket."""

    def __init__(
        self,
        sock: socket.socket,
        request_timeout: float | None = None,
        retry: RetryPolicy | None = None,
    ) -> None:
        self._sock = sock
        self._allows_provider_keys = isinstance(sock, ssl.SSLSocket) and sock.version() is not None
        if not self._allows_provider_keys:
            with contextlib.suppress(OSError):
                self._allows_provider_keys = is_loopback_peer(sock.getpeername())
        self._request_timeout = request_timeout
        self._retry = retry if retry is not None else RetryPolicy()
        # The server's WELCOME `max_payload_size`, enforced before every write.
        # A *policy* limit, not the frame format's structural 24-bit ceiling: a
        # server may advertise less than 16 MiB, and nothing checked it — all
        # three SDKs decoded this field and discarded it, so an oversize request
        # went out and came back as a server error, or killed the connection,
        # instead of failing locally with the number the server just supplied.
        # Set at the end of `handshake`; until then only handshake frames are
        # written and those are small.
        self._max_payload_size = MAX_PAYLOAD_BYTES
        self._routes: dict[int, _RouteQueue] = {}
        self._routes_lock = threading.Lock()
        self._write_lock = threading.Lock()
        self._next_stream_id = 1
        self._id_lock = threading.Lock()
        self._closed_error: Exception | None = None
        self._last_received = time.monotonic()
        self._idle_watchdog_seconds: float | None = None
        self._watchdog_stop = threading.Event()
        self._reader = threading.Thread(target=self._reader_loop, daemon=True)
        self._watchdog = threading.Thread(target=self._watchdog_loop, daemon=True)
        self._reader.start()
        self._watchdog.start()

    @classmethod
    def connect(
        cls,
        host: str,
        port: int,
        hello: HelloPayload,
        auth: AuthPayload,
        connect_timeout: float | None = 10.0,
        request_timeout: float | None = 30.0,
        retry: RetryPolicy | None = None,
        ssl_context: ssl.SSLContext | None = None,
        server_name: str | None = None,
    ) -> tuple[MuxConnection, HandshakeOutcome]:
        """Connect to ``host:port``, run the handshake, and return the live
        connection plus the negotiated outcome.

        A failure anywhere after the socket opens — a timeout, a rejected
        credential — closes that socket before propagating,
        so a caller that retries in a loop does not accumulate half-open
        connections and reader threads.
        """
        sock = socket.create_connection((host, port), timeout=connect_timeout)
        if ssl_context is not None:
            sock = ssl_context.wrap_socket(sock, server_hostname=server_name or host)
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        sock.settimeout(None)  # the reader thread blocks; per-request waits use the queue
        conn = cls(sock, request_timeout=request_timeout, retry=retry)
        try:
            outcome = conn.handshake(hello, auth)
        except BaseException:
            conn.close()
            raise
        return conn, outcome

    def handshake(self, hello: HelloPayload, auth: AuthPayload) -> HandshakeOutcome:
        """Run the client side of the handshake on stream 0."""
        q = self._register(HANDSHAKE_STREAM_ID)
        try:
            self._write(Opcode.HELLO, HANDSHAKE_STREAM_ID, encode_payload(hello))
            welcome_frame = self._expect(q, Opcode.WELCOME)
            welcome = decode_payload(WelcomePayload, welcome_frame.payload)
            idle_timeout = welcome.server_features.idle_timeout_seconds
            if idle_timeout > 0:
                self._last_received = time.monotonic()
                self._idle_watchdog_seconds = 2 * idle_timeout

            self._write(Opcode.AUTH, HANDSHAKE_STREAM_ID, encode_payload(auth))
            auth_ok_frame = self._expect(q, Opcode.AUTH_OK)
            auth_ok = decode_payload(AuthOkPayload, auth_ok_frame.payload)
            # A server that leaves this field at its default advertises 0.
            # Zero is not a meaningful payload cap -- read literally it refuses
            # every request -- so it means "unset", and the structural 24-bit
            # ceiling stands in. Reading it literally bricked the client
            # against any such server.
            self._max_payload_size = welcome.server_features.max_payload_size or MAX_PAYLOAD_BYTES
            return HandshakeOutcome(welcome=welcome, auth_ok=auth_ok)
        finally:
            self._deregister(HANDSHAKE_STREAM_ID)

    def request(self, opcode: Opcode, payload: bytes, timeout: float | None = None) -> list[Frame]:
        """Collect a response, retrying overload refusals on replayable requests."""
        return run_retry(
            lambda: self._request_attempt(opcode, payload, timeout),
            self._retry.max_total_wait,
            overload_retry_delay(
                self._retry,
                lambda: opcode != Opcode.CANCEL_STREAM and can_retry_overload(opcode, payload),
            ),
        )

    def _request_attempt(
        self, opcode: Opcode, payload: bytes, timeout: float | None = None
    ) -> list[Frame]:
        """Send one request and collect its response frames up to and including
        the EOS frame. Safe to call from many threads; responses route back by
        ``stream_id``.

        ``timeout`` raises the per-frame deadline for this one request. The mux
        cannot tell which verb it is carrying, let alone that an ENCODE asked
        to block on derivation; the client can, so the policy lives there and
        the mechanism lives here.
        """
        stream_id = self._take_stream_id()
        q = self._register(stream_id)
        try:
            self._write(opcode, stream_id, payload)
            frames: list[Frame] = []
            while True:
                frame = self._next(q, timeout)
                if frame.opcode == Opcode.ERROR:
                    raise (
                        _operation_error(frame.payload)
                        if opcode != Opcode.CANCEL_STREAM
                        else ServerError.from_response(decode_payload(ErrorResponse, frame.payload))
                    )
                frames.append(frame)
                if frame.flags & FLAG_EOS:
                    return frames
        finally:
            self._deregister(stream_id)

    def poll_space_status(self, payload: bytes, remaining: Callable[[], float]) -> Frame:
        """Read one unary status frame within the caller's receive budget."""
        remaining()
        stream_id = self._take_stream_id()
        queue_ = self._register(stream_id)
        try:
            self._write(Opcode.SPACE_STATUS_REQ, stream_id, payload)
            frame = self._next(queue_, remaining())
            if frame.opcode == Opcode.ERROR:
                raise _operation_error(frame.payload)
            if frame.opcode != Opcode.SPACE_STATUS_RESP or not frame.flags & FLAG_EOS:
                raise ProtocolError("expected a single SPACE_STATUS_RESP frame")
            return frame
        finally:
            self._deregister(stream_id)

    def request_on_connection(self, opcode: Opcode, payload: bytes) -> list[Frame]:
        """Send a CONNECTION-LEVEL request and collect its response frames.

        PING/PONG, like HELLO and BYE, are connection-level opcodes: the server
        refuses them on any stream but 0 with ``connection-level opcode
        requires stream_id = 0``. They therefore cannot go through
        :meth:`request`, which allocates an odd op-stream id — a ``ping()``
        built on that path never completed a round trip.

        Stream 0 is also the handshake stream, but it is free by the time any
        request runs: HELLO/AUTH complete before this is reachable, and the
        server's own SERVER_PING keepalive is intercepted by the reader before
        routing, so it never lands in the table.
        """
        stream_id = HANDSHAKE_STREAM_ID
        q = self._register(stream_id)
        try:
            self._write(opcode, stream_id, payload)
            frames: list[Frame] = []
            while True:
                frame = self._next(q)
                if frame.opcode == Opcode.ERROR:
                    raise ServerError.from_response(decode_payload(ErrorResponse, frame.payload))
                frames.append(frame)
                if frame.flags & FLAG_EOS:
                    return frames
        finally:
            self._deregister(stream_id)

    def request_one(self, opcode: Opcode, payload: bytes, timeout: float | None = None) -> Frame:
        """Send one request and require exactly one EOS response frame.
        ``timeout`` overrides the per-frame deadline as in :meth:`request`."""
        frames = self.request(opcode, payload, timeout)
        if len(frames) != 1:
            raise ProtocolError(f"expected a single response frame, got {len(frames)}")
        return frames[0]

    def request_unary(
        self,
        req_opcode: Opcode,
        resp_opcode: Opcode,
        resp_type: type[_T],
        request: _WirePayload,
        options: CallOptions,
        timeout: float | None = None,
    ) -> Answered[_T]:
        """Send a typed unary request and validate its single response opcode.

        Uses the authenticated connection's framing, deadlines and error mapping.
        """
        frame = self.request_one(
            req_opcode, encode_request(req_opcode, encode_payload(request), options), timeout
        )
        if frame.opcode != int(resp_opcode):
            raise ProtocolError(
                f"expected {resp_opcode.name} ({int(resp_opcode):#06x}), got {frame.opcode:#06x}"
            )
        envelope, body = decode_response(frame.payload)
        return envelope.answer(decode_payload(resp_type, body))

    def request_control(
        self, req_opcode: Opcode, resp_opcode: Opcode, resp_type: type[_T], request: _WirePayload
    ) -> _T:
        """Send a control request, which carries no metadata envelope."""
        frame = self.request_one(req_opcode, encode_payload(request))
        if frame.opcode != int(resp_opcode):
            raise ProtocolError(f"expected {resp_opcode.name}, got {frame.opcode:#06x}")
        return decode_payload(resp_type, frame.payload)

    def subscribe(self, request: SubscribeRequest, options: CallOptions) -> Answered[Subscription]:
        """Open a long-lived subscription. Allocates a stream id, registers its
        route, sends the SUBSCRIBE frame as one EOS frame, and returns a
        :class:`Subscription` the caller drains with ``next()``. Unlike
        :meth:`request`, this does NOT collect to EOS — the server pushes events
        until the client unsubscribes."""
        stream_id = self._take_stream_id()
        q = self._register(stream_id)
        try:
            self._write(
                Opcode.SUBSCRIBE_REQ,
                stream_id,
                encode_request(Opcode.SUBSCRIBE_REQ, encode_payload(request), options),
            )
            opening = self._next(q)
            envelope = subscription_opening(opening)
        except Exception:
            self._deregister(stream_id)
            raise
        return envelope.answer(Subscription(self, stream_id, q, request.from_cursor))

    def route_count(self) -> int:
        """Number of live routes in the table. Test/diagnostics hook: a clean
        subscription teardown must leave no leaked route behind."""
        with self._routes_lock:
            return len(self._routes)

    def is_closed(self) -> bool:
        """Whether the reader has stopped or the peer has failed."""
        with self._routes_lock:
            return self._closed_error is not None or not self._reader.is_alive()

    def send_bye(self) -> None:
        """Send BYE to end the session cleanly."""
        # A CBOR map, not an empty payload: the server decodes this as a
        # ByeRequest, and zero bytes is not valid CBOR.
        self._write(Opcode.BYE, HANDSHAKE_STREAM_ID, encode_payload(ByeRequest()))

    def close(self) -> None:
        """Close the socket; the reader thread exits and fails any waiters."""
        try:
            self._sock.close()
        finally:
            pass

    # ---- internals ----

    def _watchdog_loop(self) -> None:
        while not self._watchdog_stop.wait(0.1):
            interval = self._idle_watchdog_seconds
            if interval is not None and time.monotonic() - self._last_received >= interval:
                self._fail_all(ConnectionClosed("connection idle timeout"))
                self._sock.close()
                return

    def _reader_loop(self) -> None:
        buf = bytearray()
        while True:
            try:
                frame = read_frame(self._sock, buf)
            except Exception as exc:  # noqa: BLE001 — transport/codec failure ends the loop
                self._fail_all(exc)
                return
            self._last_received = time.monotonic()
            if frame.opcode == int(Opcode.SERVER_PING):
                # Idle-timer heartbeat: answer with CLIENT_PONG on stream 0 so
                # the server doesn't reap an otherwise-idle connection. The
                # reply echoes the server timestamp (0 if the payload can't be
                # decoded — the server only needs a frame to reset its timer).
                # Best-effort: a write failure surfaces as the next read error.
                try:
                    server_ts = decode_payload(
                        ServerPingResponse, frame.payload
                    ).server_timestamp_unix_nanos
                except Exception:  # noqa: BLE001 — tolerate a malformed heartbeat
                    server_ts = 0
                pong = ClientPongRequest(
                    server_timestamp_unix_nanos=server_ts,
                    client_timestamp_unix_nanos=time.time_ns(),
                )
                # A closed socket ends the loop on the next read; a failed
                # heartbeat is not separately actionable.
                with contextlib.suppress(Exception):
                    self._write(Opcode.CLIENT_PONG, HANDSHAKE_STREAM_ID, encode_payload(pong))
                continue
            with self._routes_lock:
                q = self._routes.get(frame.stream_id)
            # An unknown stream_id is a late frame for a cancelled/timed-out
            # request; drop it.
            if q is not None:
                q.put(frame)

    def _register(self, stream_id: int) -> _RouteQueue:
        q: _RouteQueue = queue.Queue()
        with self._routes_lock:
            if self._closed_error is not None:
                raise self._closed_error
            self._routes[stream_id] = q
        return q

    def _deregister(self, stream_id: int) -> None:
        with self._routes_lock:
            self._routes.pop(stream_id, None)

    def _fail_all(self, exc: Exception) -> None:
        error = exc if isinstance(exc, (ConnectionClosed, OSError)) else ConnectionClosed(str(exc))
        with self._routes_lock:
            if self._closed_error is None:
                self._closed_error = error
            for q in self._routes.values():
                q.put(_Closed(error))
            self._routes.clear()
        self._watchdog_stop.set()

    def _next(self, q: _RouteQueue, timeout: float | None = None) -> Frame:
        # ``None`` means "the deadline this connection was configured with",
        # not "wait forever": an override exists to *raise* the limit for one
        # request, and a caller that wants an unbounded wait sets
        # ``request_timeout=None`` on the config.
        deadline = self._request_timeout if timeout is None else timeout
        try:
            item = q.get(timeout=deadline)
        except queue.Empty:
            # `from None`: the empty queue is how a timeout is detected, not a
            # cause worth showing a caller.
            raise BrainTimeout(deadline) from None
        if isinstance(item, _Closed):
            raise item.error
        return item

    def _next_pushed(self, q: _RouteQueue) -> Frame:
        """Block until the next frame routed to ``q`` arrives.

        No deadline: a change feed is quiet by design and may publish nothing
        for hours, so silence is not a fault — unlike a request, where silence
        past ``request_timeout`` means the server is not answering. Liveness
        rides on the server's ``SERVER_PING``. The connection watchdog closes
        a connection that receives no frame for twice the advertised idle
        interval, so a silent dead peer wakes this wait as a transport failure.

        Connection death still wakes this: the reader thread puts a ``_Closed``
        sentinel on every live route before clearing the table.
        """
        while True:
            try:
                item = q.get(timeout=_PUSH_WAIT_POLL_SECONDS)
            except queue.Empty:
                continue
            if isinstance(item, _Closed):
                raise item.error
            return item

    def _expect(self, q: _RouteQueue, expected: Opcode) -> Frame:
        frame = self._next(q)
        if frame.opcode == Opcode.ERROR:
            raise ServerError.from_response(decode_payload(ErrorResponse, frame.payload))
        if frame.opcode != int(expected):
            raise ProtocolError(
                f"expected {expected.name} ({int(expected):#06x}), got {frame.opcode:#06x}"
            )
        return frame

    def _write(self, opcode: Opcode, stream_id: int, payload: bytes) -> None:
        check_provider_key_transport(opcode, self._allows_provider_keys)
        if len(payload) > self._max_payload_size:
            raise ProtocolError(
                f"payload is {len(payload)} bytes, over the "
                f"{self._max_payload_size} the server advertised at WELCOME"
            )
        frame = Frame(opcode=int(opcode), flags=FLAG_EOS, stream_id=stream_id, payload=payload)
        with self._write_lock:
            write_frame(self._sock, frame)

    def _take_stream_id(self) -> int:
        # Client-initiated op streams MUST be non-zero and ODD (stream 0 is the
        # connection/handshake stream; the server rejects even/zero client
        # streams as BadFrame). Start at 1 and step by 2 so every request on a
        # reused connection (pool, any reuse) stays odd, wrapping back to 1.
        with self._id_lock:
            stream_id = self._next_stream_id
            self._next_stream_id = (
                self._next_stream_id + 2 if self._next_stream_id + 2 <= 0xFFFF_FFFF else 1
            )
            return stream_id


# Stands in for `typing.Self`, which is 3.11+; requires-python here is >=3.9.
_SelfSub = TypeVar("_SelfSub", bound="Subscription")


class Subscription:
    """A live server-push subscription stream. Drain events with :meth:`next`
    (or iterate the object directly); call :meth:`unsubscribe` for a clean
    teardown — the server then EOS-closes the event stream, which :meth:`next`
    observes as end-of-stream.

    A handle that goes out of scope without being closed still drops its route;
    what it cannot do is tell the server to stop, so prefer
    :meth:`unsubscribe` first.
    """

    def __init__(
        self,
        conn: MuxConnection,
        stream_id: int,
        q: _RouteQueue,
        cursor: SubscriptionCursor | None = None,
    ) -> None:
        self._conn = conn
        self._stream_id = stream_id
        self._q = q
        # Set once an EOS frame has been observed: the next next() returns None
        # without touching the (already-removed) route.
        self._ended = False
        self._last_cursor = cursor
        # A handle that simply goes out of scope is the common accident. On a
        # connection meant to stay up for days, each leaked route keeps the
        # reader appending frames into a queue nobody drains, so losing the
        # handle must drop the route even when the caller never calls `close`.
        self._finalizer = weakref.finalize(self, conn._deregister, stream_id)  # noqa: SLF001

    @property
    def stream_id(self) -> int:
        """The stream id the server pushes events on."""
        return self._stream_id

    @property
    def last_cursor(self) -> SubscriptionCursor | None:
        """The latest delivered journal cursor, or the request's resume cursor."""
        return self._last_cursor

    def next(self) -> SubscriptionEvent | None:
        """Return the next subscription event, or ``None`` once the stream has
        completed or the handle has been closed locally.

        Each pushed ``SUBSCRIBE_EVENT`` yields one event. A server ``ERROR``
        raises :class:`ServerError`; a connection drop before the stream closes
        raises :class:`ConnectionClosed`, because a severed feed is a failure,
        not an ending. An EOS-flagged frame carrying an event yields that event;
        the following call returns ``None``. An EOS frame with an empty payload
        ends the stream immediately.
        """
        if self._ended:
            return None
        try:
            frame = self._conn._next_pushed(self._q)  # noqa: SLF001 — same module
        except ConnectionClosed:
            self._end()
            raise
        if frame.opcode == Opcode.ERROR:
            self._end()
            raise ServerError.from_response(decode_payload(ErrorResponse, frame.payload))
        if frame.opcode != Opcode.SUBSCRIBE_EVENT:
            self._end()
            raise ProtocolError("expected SUBSCRIBE_EVENT frame")
        if frame.flags & FLAG_EOS:
            # Last frame on the stream; mark ended and drop the route.
            self._end()
            if not frame.payload:
                return None
        try:
            event = decode_payload(SubscriptionEvent, frame.payload)
        except ProtocolError:
            self._end()
            raise
        if event.journal is not None:
            self._last_cursor = event.journal.cursor
        return event

    def _end(self) -> None:
        self._ended = True
        self._finalizer()

    def __iter__(self) -> Subscription:
        return self

    def __next__(self) -> SubscriptionEvent:
        event = self.next()
        if event is None:
            raise StopIteration
        return event

    def unsubscribe(
        self, options: CallOptions = DEFAULT_CALL_OPTIONS
    ) -> Answered[UnsubscribeResponse]:
        """Tear the subscription down cleanly: send UNSUBSCRIBE on a fresh
        stream and await its UNSUBSCRIBE_RESP. The server then EOS-closes the
        event stream, which a subsequent :meth:`next` observes as ``None``."""
        req = UnsubscribeRequest(target_stream_id=self._stream_id)
        return self._conn.request_unary(
            Opcode.UNSUBSCRIBE_REQ, Opcode.UNSUBSCRIBE_RESP, UnsubscribeResponse, req, options
        )

    def close(self) -> None:
        """Deregister the subscription's route so a forgotten handle doesn't
        leak a route-table entry. Does not send UNSUBSCRIBE — call
        :meth:`unsubscribe` first for a clean shutdown."""
        self._end()

    def __enter__(self: _SelfSub) -> _SelfSub:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()


__all__ = ["HANDSHAKE_STREAM_ID", "HandshakeOutcome", "MuxConnection", "Subscription"]


def _operation_error(payload: bytes) -> ServerError:
    envelope, body = decode_response(payload)
    return ServerError.from_response(decode_payload(ErrorResponse, body), envelope)


def subscription_opening(frame: Frame) -> ResponseEnvelope:
    """Decode the frame acknowledging subscription admission."""
    if frame.opcode == Opcode.ERROR:
        raise _operation_error(frame.payload)
    if frame.opcode != Opcode.SUBSCRIBE_EVENT:
        raise ProtocolError("expected SUBSCRIBE_EVENT opening frame")
    envelope, body = decode_response(frame.payload)
    if body:
        raise ProtocolError("unexpected subscription opening body")
    return envelope
