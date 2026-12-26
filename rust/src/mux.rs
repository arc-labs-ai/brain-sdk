//! Multiplexed connection: many requests in flight at once over one socket.
//!
//! A [`MuxConnection`] splits the stream, runs a background **reader task** that
//! demultiplexes every inbound frame to the waiting request by its `stream_id`,
//! and lets callers issue requests concurrently — verbs take `&self`, so one
//! connection is shared (e.g. behind an `Arc`) across tasks.
//!
//! Each request registers an unbounded channel under a fresh `stream_id`,
//! writes its frame (writes are serialized by a mutex so frames never
//! interleave on the wire), and awaits frames routed to that channel until the
//! EOS frame — so streaming verbs (RECALL / QUERY) and single-shot verbs share
//! one path. An ERROR frame on the stream surfaces as [`BrainError::Server`].
//! When the reader task dies (a transport drop or a fatal frame-codec error)
//! it fails every outstanding request.
//!
//! `stream_id` 0 is the handshake stream; the handshake completes *before* the
//! reader task starts, so request stream ids (numbered from 1) never collide
//! with it even after the `u32` counter wraps.
//!
//! [`Subscription`] is the long-lived exception to the request/response shape:
//! SUBSCRIBE opens a stream the server pushes events on indefinitely, so it
//! can't collect to EOS like [`MuxConnection::request`]. It registers a route,
//! sends the SUBSCRIBE frame, and hands back a handle the caller drains one
//! event at a time. The shared write half, route table, stream-id counter and
//! timeout all live in a single private `Shared` behind an `Arc` so a subscription
//! can send its own UNSUBSCRIBE on a fresh stream without borrowing the
//! connection.

use crate::{Answered, CallOptions, ResponseEnvelope};
use std::collections::HashMap;
use std::sync::atomic::{AtomicU32, Ordering};
use std::sync::{Arc, Mutex};
use std::time::{Duration, SystemTime, UNIX_EPOCH};

use tokio::io::{split, AsyncRead, AsyncWrite, ReadHalf, WriteHalf};
use tokio::sync::mpsc;
use tokio::task::JoinHandle;

use crate::error::{BrainError, Result};
use crate::retry::{overload_delay, run_retry, RetryPolicy};
use crate::transport::{read_frame, write_frame};
use crate::wire::cbor::{from_cbor_bytes, to_cbor_bytes};
use crate::wire::envelope::can_retry_overload;
use crate::wire::frame::{Frame, FLAG_EOS, MAX_PAYLOAD_BYTES};
use crate::wire::opcode::Opcode;
use crate::wire::types::{
    AuthOkPayload, AuthPayload, ByeRequest, ClientPongRequest, ErrorResponse, EventType,
    HelloPayload, ServerPingResponse, SubscribeRequest, SubscriptionCursor, SubscriptionEvent,
    SubscriptionJournalEvent, UnsubscribeRequest, UnsubscribeResponse, WelcomePayload,
};

const HANDSHAKE_STREAM_ID: u32 = 0;

/// What the server told us during the handshake: the negotiated [`WelcomePayload`]
/// (connection identifier and server features) and the [`AuthOkPayload`] (the resolved
/// session — agent id and tenant namespace). Returned by
/// [`MuxConnection::handshake`] and surfaced to the caller as the initial session.
#[derive(Clone, Debug)]
pub struct HandshakeOutcome {
    /// WELCOME: the server's feature limits.
    pub welcome: WelcomePayload,
    /// AUTH_OK: the session the credential resolved to — identity, namespace
    /// and permissions.
    pub auth_ok: AuthOkPayload,
}

/// Wall-clock nanoseconds since the Unix epoch, saturating at 0 if the
/// clock is before the epoch. Used to stamp CLIENT_PONG replies.
fn now_unix_nanos() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map_or(0, |d| u64::try_from(d.as_nanos()).unwrap_or(u64::MAX))
}

/// The route table the reader task delivers frames into. `closed` is set once
/// the reader exits, so a request started after the connection died fails fast
/// instead of hanging.
struct RouteTable {
    routes: HashMap<u32, mpsc::UnboundedSender<Frame>>,
    closed: Option<CloseReason>,
}

enum CloseReason {
    Transport(String),
    IdleTimeout,
}

struct RequestRoute<'a> {
    table: &'a Mutex<RouteTable>,
    stream_id: u32,
}

impl Drop for RequestRoute<'_> {
    fn drop(&mut self) {
        self.table
            .lock()
            .expect("route table mutex poisoned")
            .routes
            .remove(&self.stream_id);
    }
}

/// Retire the connection if cancellation interrupts a frame write.
struct IncompleteWrite<'a> {
    table: &'a Mutex<RouteTable>,
    reader: &'a JoinHandle<()>,
    armed: bool,
}

impl Drop for IncompleteWrite<'_> {
    fn drop(&mut self) {
        if self.armed {
            let mut table = self.table.lock().expect("route table mutex poisoned");
            table.closed = Some(CloseReason::Transport("incomplete frame write".into()));
            table.routes.clear();
            self.reader.abort();
        }
    }
}

/// State both the connection and any live [`Subscription`] share: the write
/// half (serialized by a mutex), the route table, the stream-id allocator, and
/// the per-request timeout. Held behind an `Arc` so a subscription can send its
/// own UNSUBSCRIBE on a fresh stream without borrowing the `MuxConnection`.
struct Shared<S> {
    // Shared with the reader task so it can answer SERVER_PING with
    // CLIENT_PONG without a separate writer handle.
    writer: Arc<tokio::sync::Mutex<WriteHalf<S>>>,
    table: Arc<Mutex<RouteTable>>,
    next_stream_id: AtomicU32,
    request_timeout: Option<Duration>,
    /// The server's WELCOME `max_payload_size`, enforced before every write.
    ///
    /// This is a *policy* limit and is not the same as the frame format's
    /// structural 24-bit ceiling: a server may advertise less than 16 MiB, and
    /// nothing checked it — all three SDKs decoded this field and discarded it,
    /// so an oversize request went out and came back as a server error, or
    /// killed the connection, instead of failing locally with the number the
    /// server just supplied.
    max_payload_size: usize,
}

impl<S> Shared<S>
where
    S: AsyncWrite,
{
    fn alloc_stream_id(&self) -> u32 {
        // Client-initiated op streams MUST be non-zero and ODD (stream 0 is
        // the connection/handshake stream; the server rejects even client
        // streams as `BadFrame`). Start at 1 and step by 2 so every request
        // on a reused connection (REPL, pool) stays odd.
        self.next_stream_id.fetch_add(2, Ordering::Relaxed)
    }

    /// Register a route for `stream_id`, returning its receiver. Fails if the
    /// connection has already closed.
    fn register(&self, stream_id: u32) -> Result<mpsc::UnboundedReceiver<Frame>> {
        let (tx, rx) = mpsc::unbounded_channel();
        let mut table = self.table.lock().expect("route table mutex poisoned");
        if let Some(reason) = &table.closed {
            return Err(match reason {
                CloseReason::Transport(reason) => {
                    BrainError::Protocol(format!("connection closed: {reason}"))
                }
                CloseReason::IdleTimeout => BrainError::Closed,
            });
        }
        table.routes.insert(stream_id, tx);
        Ok(rx)
    }

    fn deregister(&self, stream_id: u32) {
        self.table
            .lock()
            .expect("route table mutex poisoned")
            .routes
            .remove(&stream_id);
    }

    /// Write one frame, serialized against every other writer on the socket.
    ///
    /// Checks the payload against the negotiated `max_payload_size` first, so
    /// an oversize request fails here — naming the server's own limit — rather
    /// than travelling the network to be rejected.
    async fn write(&self, frame: &Frame) -> Result<()> {
        if frame.payload.len() > self.max_payload_size {
            return Err(BrainError::Protocol(format!(
                "payload is {} bytes, over the {} the server advertised at WELCOME",
                frame.payload.len(),
                self.max_payload_size
            )));
        }
        let mut w = self.writer.lock().await;
        if self
            .table
            .lock()
            .expect("route table mutex poisoned")
            .closed
            .is_some()
        {
            return Err(self.closed_error());
        }
        write_frame(&mut *w, frame).await
    }

    /// Send `opcode`+`payload` as a single EOS frame on `stream_id`, then
    /// collect routed frames up to and including the inbound EOS.
    ///
    /// `timeout` overrides the per-frame deadline for this one request;
    /// `None` means "whatever this connection was configured with", not "wait
    /// forever" — an override exists to *raise* the limit, and a caller that
    /// wants an unbounded wait sets `request_timeout: None` on the config.
    async fn request_on(
        &self,
        frame: &Frame,
        mut rx: mpsc::UnboundedReceiver<Frame>,
        timeout: Option<Duration>,
    ) -> Result<Vec<Frame>> {
        let stream_id = frame.stream_id;
        let opcode = frame.opcode;
        if let Err(e) = self.write(frame).await {
            self.deregister(stream_id);
            return Err(e);
        }

        let deadline = timeout.or(self.request_timeout);
        let mut frames = Vec::new();
        loop {
            let next = match deadline {
                Some(timeout) => match tokio::time::timeout(timeout, rx.recv()).await {
                    Ok(v) => v,
                    Err(_) => {
                        self.deregister(stream_id);
                        return Err(BrainError::Timeout(timeout));
                    }
                },
                None => rx.recv().await,
            };
            match next {
                Some(frame) if frame.opcode == Opcode::Error as u16 => {
                    self.deregister(stream_id);
                    return Err(decode_server_error(
                        &frame.payload,
                        stream_id != 0 && opcode != Opcode::CancelStream.as_u16(),
                    )?);
                }
                Some(frame) => {
                    let is_last = frame.flags & FLAG_EOS != 0;
                    frames.push(frame);
                    if is_last {
                        // The reader removes the route on EOS; nothing to clean up.
                        return Ok(frames);
                    }
                }
                None => return Err(self.closed_error()),
            }
        }
    }

    /// The error to surface when a request's channel closed without an EOS:
    /// a transport failure, an idle-timeout closure, or the peer simply went away.
    fn closed_error(&self) -> BrainError {
        let table = self.table.lock().expect("route table mutex poisoned");
        match &table.closed {
            Some(CloseReason::Transport(reason)) => {
                BrainError::Protocol(format!("connection closed: {reason}"))
            }
            Some(CloseReason::IdleTimeout) => BrainError::Protocol(
                "connection closed: no frame arrived within the idle timeout the server advertised at WELCOME"
                    .to_owned(),
            ),
            None => BrainError::Closed,
        }
    }
}

/// A connection that serves many concurrent requests over one socket.
pub struct MuxConnection<S> {
    shared: Arc<Shared<S>>,
    reader: JoinHandle<()>,
    retry: RetryPolicy,
}

impl<S> MuxConnection<S> {
    /// Whether the connection is dead: the reader task has ended (the peer
    /// closed the socket, or a read failed). Every further request on a closed
    /// connection fails immediately, so a pool should replace it.
    #[must_use]
    pub fn is_closed(&self) -> bool {
        self.reader.is_finished()
            || self
                .shared
                .table
                .lock()
                .map_or(true, |t| t.closed.is_some())
    }
}

impl<S> std::fmt::Debug for MuxConnection<S> {
    /// Hand-written so it does not require `S: Debug`, and so it reports the
    /// one thing worth seeing — how many requests are still in flight. Reads
    /// the table directly rather than through `route_count`, which is only
    /// available where `S: AsyncWrite`.
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        let live = self.shared.table.lock().ok().map(|t| t.routes.len());
        f.debug_struct("MuxConnection")
            .field("live_routes", &live)
            .finish_non_exhaustive()
    }
}

impl<S> Drop for MuxConnection<S> {
    fn drop(&mut self) {
        // The reader task borrows only the read half (moved into it); aborting
        // it on drop avoids a leaked task once the connection goes away.
        self.reader.abort();
    }
}

impl<S> MuxConnection<S>
where
    S: AsyncRead + AsyncWrite + Send + 'static,
{
    /// Run the handshake on `stream`, then split it and spawn the reader task.
    /// Returns the live connection and the negotiated [`HandshakeOutcome`].
    ///
    /// The handshake runs inline on the split halves (HELLO → WELCOME → AUTH →
    /// AUTH_OK on stream 0); any bytes buffered past AUTH_OK are handed to the
    /// reader task so no frame is lost at the seam.
    pub async fn handshake(
        stream: S,
        hello: HelloPayload,
        auth: AuthPayload,
        request_timeout: Option<Duration>,
    ) -> Result<(Self, HandshakeOutcome)> {
        let (mut read_half, mut write_half) = split(stream);
        let mut buf = Vec::new();

        send(&mut write_half, Opcode::Hello, HANDSHAKE_STREAM_ID, &hello).await?;
        let welcome_frame =
            read_handshake_reply(&mut read_half, &mut buf, Opcode::Welcome, request_timeout)
                .await?;
        let welcome: WelcomePayload = from_cbor_bytes(&welcome_frame.payload)?;

        send(&mut write_half, Opcode::Auth, HANDSHAKE_STREAM_ID, &auth).await?;
        let auth_ok_frame =
            read_handshake_reply(&mut read_half, &mut buf, Opcode::AuthOk, request_timeout).await?;
        let auth_ok: AuthOkPayload = from_cbor_bytes(&auth_ok_frame.payload)?;

        let table = Arc::new(Mutex::new(RouteTable {
            routes: HashMap::new(),
            closed: None,
        }));
        let writer = Arc::new(tokio::sync::Mutex::new(write_half));
        let reader = tokio::spawn(reader_loop(
            read_half,
            buf,
            Arc::clone(&table),
            Arc::clone(&writer),
            (welcome.server_features.idle_timeout_seconds != 0).then(|| {
                Duration::from_secs(u64::from(welcome.server_features.idle_timeout_seconds) * 2)
            }),
        ));

        let shared = Arc::new(Shared {
            writer,
            table,
            next_stream_id: AtomicU32::new(1),
            request_timeout,
            // A server that leaves this field at its default advertises 0.
            // Zero is not a meaningful payload cap -- read literally it refuses
            // every request -- so it means "unset", and the structural 24-bit
            // ceiling stands in. Reading it literally bricked the client
            // against any such server.
            max_payload_size: if welcome.server_features.max_payload_size == 0 {
                MAX_PAYLOAD_BYTES
            } else {
                welcome.server_features.max_payload_size as usize
            },
        });

        let conn = Self {
            shared,
            reader,
            retry: RetryPolicy::default(),
        };
        Ok((conn, HandshakeOutcome { welcome, auth_ok }))
    }

    /// Set the retry policy for overload refusals on this connection.
    #[must_use]
    pub fn with_retry_policy(mut self, policy: RetryPolicy) -> Self {
        self.retry = policy;
        self
    }

    /// Send one request and collect its response frames up to and including the
    /// EOS frame. Safe to call concurrently from many tasks on a shared
    /// connection; responses are routed back by `stream_id`.
    pub async fn request(&self, opcode: Opcode, payload: Vec<u8>) -> Result<Vec<Frame>> {
        self.request_with_timeout(opcode, payload, None).await
    }

    /// [`Self::request`] under a deadline of this one request's choosing.
    ///
    /// The mux cannot tell which verb it is carrying, let alone that an ENCODE
    /// asked to block on derivation, so the policy lives in the client and the
    /// mechanism lives here. `None` defers to the connection's configured
    /// `request_timeout`.
    pub async fn request_with_timeout(
        &self,
        opcode: Opcode,
        payload: Vec<u8>,
        timeout: Option<Duration>,
    ) -> Result<Vec<Frame>> {
        run_retry(
            Frame::new(opcode.as_u16(), FLAG_EOS, 0, payload),
            self.retry.max_total_wait,
            |mut frame| async move {
                frame.stream_id = self.shared.alloc_stream_id();
                let result = match self.shared.register(frame.stream_id) {
                    Ok(rx) => self.shared.request_on(&frame, rx, timeout).await,
                    Err(err) => Err(err),
                };
                (frame, result)
            },
            |frame, attempt, err, remaining| {
                if !err.is_overloaded()
                    || attempt >= self.retry.max_attempts
                    || opcode == Opcode::CancelStream
                    || (attempt == 1 && !can_retry_overload(opcode, &frame.payload))
                {
                    return None;
                }
                let floor = err
                    .retry_after()
                    .or_else(|| self.retry.backoff(attempt, None))
                    .unwrap_or_default();
                overload_delay(floor, remaining)
            },
        )
        .await
    }

    /// Send a CONNECTION-LEVEL request and collect its response frames.
    ///
    /// `PING`/`PONG`, like `HELLO` and `BYE`, are connection-level opcodes:
    /// the server rejects them on any stream but 0 with
    /// `connection-level opcode requires stream_id = 0`. They therefore
    /// cannot go through [`Self::request`], which allocates an odd op-stream
    /// id — a `ping()` built on that path never completed a round trip.
    ///
    /// Stream 0 is also the handshake stream, but it is free by the time any
    /// request runs: `HELLO`/`AUTH` complete before the reader loop starts,
    /// and the server's own `SERVER_PING` keepalive is intercepted by the
    /// reader before routing, so it never lands in the table.
    pub async fn request_on_connection(
        &self,
        opcode: Opcode,
        payload: Vec<u8>,
    ) -> Result<Vec<Frame>> {
        let rx = self.shared.register(HANDSHAKE_STREAM_ID)?;
        self.shared
            .request_on(
                &Frame::new(opcode.as_u16(), FLAG_EOS, HANDSHAKE_STREAM_ID, payload),
                rx,
                None,
            )
            .await
    }

    /// Send one request and require exactly one EOS response frame.
    pub async fn request_one(&self, opcode: Opcode, payload: Vec<u8>) -> Result<Frame> {
        self.request_one_with_timeout(opcode, payload, None).await
    }

    /// [`Self::request_one`] under a deadline of this one request's choosing;
    /// `None` defers to the connection's configured `request_timeout`.
    pub async fn request_one_with_timeout(
        &self,
        opcode: Opcode,
        payload: Vec<u8>,
        timeout: Option<Duration>,
    ) -> Result<Frame> {
        let mut frames = self.request_with_timeout(opcode, payload, timeout).await?;
        if frames.len() != 1 {
            return Err(BrainError::Protocol(format!(
                "expected a single response frame, got {}",
                frames.len()
            )));
        }
        Ok(frames.remove(0))
    }

    /// Poll status once. The request budget includes write contention and the response.
    pub async fn request_status_once(
        &self,
        payload: Vec<u8>,
        remaining: Duration,
    ) -> Result<Frame> {
        if payload.len() > self.shared.max_payload_size {
            return Err(BrainError::Protocol(
                "SPACE_STATUS exceeds negotiated payload limit".into(),
            ));
        }
        let timeout = self
            .shared
            .request_timeout
            .map_or(remaining, |limit| limit.min(remaining));
        tokio::time::timeout(timeout, async {
            let stream_id = self.shared.alloc_stream_id();
            let mut rx = self.shared.register(stream_id)?;
            let _route = RequestRoute {
                table: &self.shared.table,
                stream_id,
            };
            let request = Frame::new(
                Opcode::SpaceStatusReq.as_u16(),
                FLAG_EOS,
                stream_id,
                payload,
            );
            {
                let mut writer = self.shared.writer.lock().await;
                if self.is_closed() {
                    return Err(self.shared.closed_error());
                }
                let mut write = IncompleteWrite {
                    table: &self.shared.table,
                    reader: &self.reader,
                    armed: true,
                };
                write_frame(&mut *writer, &request).await?;
                write.armed = false;
            }
            let frame = rx.recv().await.ok_or_else(|| self.shared.closed_error())?;
            if frame.flags & FLAG_EOS == 0 {
                return Err(BrainError::Protocol(
                    "expected terminal SPACE_STATUS response".into(),
                ));
            }
            if frame.opcode == Opcode::Error.as_u16() {
                return Err(decode_server_error(&frame.payload, true)?);
            }
            Ok(frame)
        })
        .await
        .map_err(|_| BrainError::Timeout(timeout))?
    }

    /// Open a long-lived subscription. Allocates a stream id, registers its
    /// route, sends the SUBSCRIBE frame, and returns a [`Subscription`] the
    /// caller drains with [`Subscription::next`]. Unlike [`Self::request`],
    /// this does **not** collect to EOS — the server pushes events until the
    /// client unsubscribes.
    pub async fn subscribe(
        &self,
        request: &SubscribeRequest,
        options: &CallOptions,
    ) -> Result<Answered<Subscription<S>>> {
        let payload = options.encode(Opcode::SubscribeReq, to_cbor_bytes(request))?;
        let stream_id = self.shared.alloc_stream_id();
        let rx = self.shared.register(stream_id)?;
        let frame = Frame::new(Opcode::SubscribeReq.as_u16(), FLAG_EOS, stream_id, payload);
        let mut subscription = Subscription {
            shared: Arc::clone(&self.shared),
            stream_id,
            rx,
            ended: false,
            last_cursor: request.from_cursor,
        };
        self.shared.write(&frame).await?;
        let opening = match self.shared.request_timeout {
            Some(timeout) => tokio::time::timeout(timeout, subscription.rx.recv())
                .await
                .map_err(|_| BrainError::Timeout(timeout))?,
            None => subscription.rx.recv().await,
        }
        .ok_or_else(|| self.shared.closed_error())?;
        if opening.opcode == Opcode::Error.as_u16() {
            return Err(decode_server_error(&opening.payload, true)?);
        }
        if opening.opcode != Opcode::SubscribeEvent.as_u16() || opening.flags & FLAG_EOS != 0 {
            return Err(BrainError::Protocol(
                "expected SUBSCRIBE_EVENT opening frame".into(),
            ));
        }
        let (envelope, body) = ResponseEnvelope::decode_prefix(&opening.payload)?;
        if !body.is_empty() {
            return Err(BrainError::Protocol(
                "unexpected subscription opening payload".into(),
            ));
        }
        Ok(envelope.answer(subscription))
    }

    /// Send BYE to end the session cleanly.
    pub async fn send_bye(&self) -> Result<()> {
        // A CBOR map, not an empty payload: the server decodes this as a
        // `ByeRequest`, and zero bytes is not valid CBOR.
        let frame = Frame::new(
            Opcode::Bye.as_u16(),
            FLAG_EOS,
            HANDSHAKE_STREAM_ID,
            to_cbor_bytes(&ByeRequest::default()),
        );
        self.shared.write(&frame).await
    }

    /// Number of live routes in the table. Test/diagnostics hook: a clean
    /// subscription teardown must leave no leaked route behind.
    ///
    /// # Panics
    ///
    /// If the route-table mutex is poisoned — which means another thread
    /// panicked while holding it, and the connection's routing state is no
    /// longer trustworthy.
    #[must_use]
    pub fn route_count(&self) -> usize {
        self.shared
            .table
            .lock()
            .expect("route table mutex poisoned")
            .routes
            .len()
    }
}

/// A live server-push subscription stream. Drain events with [`Self::next`];
/// call [`Self::unsubscribe`] for a clean teardown (the server then EOS-closes
/// the event stream, which `next` observes as end-of-stream).
///
/// Dropping a subscription deregisters its route so a forgotten handle doesn't
/// leak an entry in the route table — but `Drop` can't send UNSUBSCRIBE (it
/// isn't async), so a dropped-without-unsubscribe subscription leaves the
/// server pushing into a now-dead channel until it notices. Prefer
/// `unsubscribe().await` before dropping.
///
/// A subscription wait carries no deadline: a feed is quiet by design and may
/// publish nothing for hours, so silence is not a fault. Liveness instead rides
/// on the server's SERVER_PING, which it sends within the
/// `idle_timeout_seconds` it advertises at WELCOME. The reader closes the
/// connection after two advertised intervals without receiving any frame.
pub struct Subscription<S> {
    shared: Arc<Shared<S>>,
    stream_id: u32,
    rx: mpsc::UnboundedReceiver<Frame>,
    /// Set once an EOS frame has been observed: the next `next()` returns
    /// `None` without touching the (already-removed) channel.
    ended: bool,
    last_cursor: Option<SubscriptionCursor>,
}

impl<S> std::fmt::Debug for Subscription<S> {
    /// Hand-written so it does not require `S: Debug`.
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("Subscription")
            .field("stream_id", &self.stream_id)
            .field("ended", &self.ended)
            .field("last_cursor", &self.last_cursor)
            .finish_non_exhaustive()
    }
}

impl<S> Subscription<S>
where
    S: AsyncWrite,
{
    /// The stream id the server pushes events on. Pass it to the server's
    /// UNSUBSCRIBE target if driving the protocol manually.
    #[must_use]
    pub fn stream_id(&self) -> u32 {
        self.stream_id
    }

    /// The last journal cursor delivered, or the supplied resume cursor before
    /// the first journal event. Pass it as `SubscribeRequest::from_cursor`.
    #[must_use]
    pub fn last_cursor(&self) -> Option<SubscriptionCursor> {
        self.last_cursor
    }

    /// Await the next subscription event. Returns `Some(Ok(event))` for each
    /// pushed event; `Some(Err(_))` if a frame failed to decode, the server sent
    /// an ERROR on the stream, or the connection dropped before the stream was
    /// closed; and `None` only once the server EOS-closed the stream or the
    /// handle was closed locally. A severed feed is a failure because the
    /// server is still producing events the caller is no longer receiving.
    ///
    /// An EOS-flagged frame carrying an event yields that event; the *following*
    /// call returns `None`. An EOS frame with an empty payload ends the stream
    /// immediately.
    pub async fn next(&mut self) -> Option<Result<SubscriptionEvent>> {
        if self.ended {
            return None;
        }
        let Some(frame) = self.rx.recv().await else {
            self.ended = true;
            return Some(Err(self.shared.closed_error()));
        };
        if frame.opcode == Opcode::Error as u16 {
            self.ended = true;
            return Some(match from_cbor_bytes::<ErrorResponse>(&frame.payload) {
                Ok(err) => Err(BrainError::from_server(err)),
                Err(e) => Err(e.into()),
            });
        }
        if frame.opcode != Opcode::SubscribeEvent.as_u16() {
            return Some(Err(BrainError::Protocol(format!(
                "expected SUBSCRIBE_EVENT, got {:#06x}",
                frame.opcode
            ))));
        }
        if frame.flags & FLAG_EOS != 0 {
            // Last frame on the stream. The reader has already removed the
            // route; mark ended so the next call short-circuits to `None`.
            self.ended = true;
            // A terminal EOS frame may carry a final event or be empty.
            if frame.payload.is_empty() {
                return None;
            }
        }
        match from_cbor_bytes::<SubscriptionEvent>(&frame.payload) {
            Ok(event) => {
                match (event.event_type, event.journal.as_deref()) {
                    (EventType::Lifecycle, Some(SubscriptionJournalEvent::Lifecycle(body))) => {
                        self.last_cursor = Some(body.cursor);
                    }
                    (EventType::Superseded, Some(SubscriptionJournalEvent::Superseded(body))) => {
                        self.last_cursor = Some(body.cursor);
                    }
                    (EventType::Forgotten, Some(SubscriptionJournalEvent::Forgotten(body))) => {
                        self.last_cursor = Some(body.cursor);
                    }
                    (EventType::Restored, Some(SubscriptionJournalEvent::Restored(body))) => {
                        self.last_cursor = Some(body.cursor);
                    }
                    (EventType::Lagged, Some(SubscriptionJournalEvent::Lagged(body)))
                        if body.first_missed <= body.last_missed
                            && body.last_missed == body.cursor.position =>
                    {
                        self.last_cursor = Some(body.cursor);
                    }
                    (EventType::Lagged, Some(SubscriptionJournalEvent::LiveLagged(body))) => {
                        self.last_cursor = Some(body.cursor);
                    }
                    (
                        EventType::Lifecycle
                        | EventType::Lagged
                        | EventType::Superseded
                        | EventType::Forgotten
                        | EventType::Restored,
                        _,
                    )
                    | (_, Some(_)) => {
                        return Some(Err(BrainError::Protocol(
                            "invalid SUBSCRIBE_EVENT journal payload".into(),
                        )));
                    }
                    (_, None) => {}
                }
                Some(Ok(event))
            }
            Err(e) => Some(Err(e.into())),
        }
    }

    /// Tear the subscription down cleanly: send UNSUBSCRIBE on a fresh stream
    /// and await its UNSUBSCRIBE_RESP. A subsequent [`Self::next`] returns
    /// `None` after successful teardown.
    pub async fn unsubscribe(
        &mut self,
        options: &CallOptions,
    ) -> Result<Answered<UnsubscribeResponse>> {
        let req = UnsubscribeRequest {
            target_stream_id: self.stream_id,
        };
        let payload = options.encode(Opcode::UnsubscribeReq, to_cbor_bytes(&req))?;
        let stream_id = self.shared.alloc_stream_id();
        let rx = self.shared.register(stream_id)?;
        let _route = RequestRoute {
            table: &self.shared.table,
            stream_id,
        };
        let mut frames = self
            .shared
            .request_on(
                &Frame::new(
                    Opcode::UnsubscribeReq.as_u16(),
                    FLAG_EOS,
                    stream_id,
                    payload,
                ),
                rx,
                None,
            )
            .await?;
        if frames.len() != 1 {
            return Err(BrainError::Protocol(format!(
                "expected a single UNSUBSCRIBE_RESP frame, got {}",
                frames.len()
            )));
        }
        let frame = frames.remove(0);
        if frame.opcode != Opcode::UnsubscribeResp as u16 {
            return Err(BrainError::Protocol(format!(
                "expected UNSUBSCRIBE_RESP ({:#06x}), got {:#06x}",
                Opcode::UnsubscribeResp as u16,
                frame.opcode
            )));
        }
        let (envelope, body) = ResponseEnvelope::decode_prefix(&frame.payload)?;
        let response: UnsubscribeResponse = from_cbor_bytes(body)?;
        if response.target_stream_id != self.stream_id {
            return Err(BrainError::Protocol(
                "UNSUBSCRIBE_RESP names another stream".into(),
            ));
        }
        self.ended = true;
        self.shared.deregister(self.stream_id);
        let (sender, receiver) = mpsc::unbounded_channel();
        drop(sender);
        self.rx = receiver;
        Ok(envelope.answer(response))
    }
}

fn decode_server_error(payload: &[u8], enveloped: bool) -> Result<BrainError> {
    if enveloped {
        let (envelope, body) = ResponseEnvelope::decode_prefix(payload)?;
        Ok(BrainError::from_operation(from_cbor_bytes(body)?, envelope))
    } else {
        Ok(BrainError::from_server(from_cbor_bytes(payload)?))
    }
}

impl<S> Drop for Subscription<S> {
    fn drop(&mut self) {
        // Deregister the subscription's route so a dropped handle doesn't leak
        // a route-table entry. Cannot send UNSUBSCRIBE here (Drop isn't async);
        // a clean shutdown should call `unsubscribe().await` first.
        self.shared
            .table
            .lock()
            .expect("route table mutex poisoned")
            .routes
            .remove(&self.stream_id);
    }
}

/// Demultiplex inbound frames to waiting requests until the stream ends or a
/// fatal error occurs, then fail every outstanding request.
async fn reader_loop<S>(
    mut read_half: ReadHalf<S>,
    mut buf: Vec<u8>,
    table: Arc<Mutex<RouteTable>>,
    writer: Arc<tokio::sync::Mutex<WriteHalf<S>>>,
    idle_timeout: Option<Duration>,
) where
    // `ReadHalf<S>`/`WriteHalf<S>` are `Unpin` regardless of `S`, so the
    // read/write calls need only `S: AsyncRead + AsyncWrite`. Send/'static
    // for the spawned task come from the call site (handshake bound).
    S: AsyncRead + AsyncWrite,
{
    let mut last_frame_received = tokio::time::Instant::now();
    loop {
        let (result, idle_expired) = match idle_timeout {
            Some(timeout) => match tokio::time::timeout_at(
                last_frame_received + timeout,
                read_frame(&mut read_half, &mut buf),
            )
            .await
            {
                Ok(result) => (result, false),
                Err(_) => (Err(BrainError::Closed), true),
            },
            None => (read_frame(&mut read_half, &mut buf).await, false),
        };
        match result {
            Ok(frame) => {
                last_frame_received = tokio::time::Instant::now();
                // Server idle-timer heartbeat: reply CLIENT_PONG on stream 0
                // so the server doesn't reap an otherwise-idle connection.
                // The reply echoes the server timestamp (0 if the payload
                // can't be decoded — the server only needs *a* frame to reset
                // its idle timer). Best-effort: a write failure surfaces as
                // the next read error, which closes the connection cleanly.
                if frame.opcode == Opcode::ServerPing.as_u16() {
                    let server_ts = from_cbor_bytes::<ServerPingResponse>(&frame.payload)
                        .map_or(0, |p| p.server_timestamp_unix_nanos);
                    let pong = ClientPongRequest {
                        server_timestamp_unix_nanos: server_ts,
                        client_timestamp_unix_nanos: now_unix_nanos(),
                    };
                    let reply = Frame::new(
                        Opcode::ClientPong.as_u16(),
                        FLAG_EOS,
                        HANDSHAKE_STREAM_ID,
                        to_cbor_bytes(&pong),
                    );
                    let mut w = writer.lock().await;
                    let _ = write_frame(&mut *w, &reply).await;
                    continue;
                }
                let stream_id = frame.stream_id;
                let is_last = frame.flags & FLAG_EOS != 0;
                {
                    let mut t = table.lock().expect("route table mutex poisoned");
                    if let Some(tx) = t.routes.get(&stream_id) {
                        // A receiver dropped (request cancelled) just means the send
                        // fails; drop the frame and the route.
                        let _ = tx.send(frame);
                        if is_last {
                            t.routes.remove(&stream_id);
                        }
                    }
                    // An unknown stream_id is a late frame for a timed-out/cancelled
                    // request; drop it.
                }
            }
            Err(e) => {
                let reason = if idle_expired {
                    CloseReason::IdleTimeout
                } else {
                    CloseReason::Transport(e.to_string())
                };
                {
                    let mut t = table.lock().expect("route table mutex poisoned");
                    t.closed = Some(reason);
                    // Dropping every sender wakes each waiting `rx.recv()` with
                    // `None`, so all outstanding requests fail.
                    t.routes.clear();
                }
                let mut w = writer.lock().await;
                let _ = tokio::io::AsyncWriteExt::shutdown(&mut *w).await;
                return;
            }
        }
    }
}

/// Write a CBOR-bodied frame on a write half (handshake helper).
async fn send<W, T>(write_half: &mut W, opcode: Opcode, stream_id: u32, payload: &T) -> Result<()>
where
    W: AsyncWrite + Unpin,
    T: serde::Serialize,
{
    let frame = Frame::new(
        opcode.as_u16(),
        FLAG_EOS,
        stream_id,
        crate::wire::cbor::to_cbor_bytes(payload),
    );
    write_frame(write_half, &frame).await
}

/// Read one handshake reply and require it to carry `expected`.
async fn read_handshake_reply<R: AsyncRead + Unpin>(
    read_half: &mut R,
    buf: &mut Vec<u8>,
    expected: Opcode,
    timeout: Option<Duration>,
) -> Result<Frame> {
    let frame = match timeout {
        Some(t) => tokio::time::timeout(t, read_frame(read_half, buf))
            .await
            .map_err(|_| BrainError::Timeout(t))??,
        None => read_frame(read_half, buf).await?,
    };
    if frame.opcode == Opcode::Error as u16 {
        let err: ErrorResponse = from_cbor_bytes(&frame.payload)?;
        return Err(BrainError::from_server(err));
    }
    if frame.opcode != expected.as_u16() {
        return Err(BrainError::Protocol(format!(
            "expected {expected:?} ({:#06x}), got opcode {:#06x}",
            expected.as_u16(),
            frame.opcode
        )));
    }
    Ok(frame)
}

#[cfg(test)]
mod overload_tests {
    use super::*;
    use crate::wire::cbor::from_cbor_prefix;
    use crate::wire::envelope::{Receipt, ReceiptOutcome, ServerRequestId};
    use crate::wire::types::{ErrorCategoryWire, ErrorCodeWire};
    use std::collections::BTreeMap;
    use tokio::io::duplex;

    async fn exercise_overload(
        keyed: bool,
        refusals: usize,
        budget_ms: u64,
        expected_attempts: usize,
    ) {
        let (client, mut peer) = duplex(4096);
        let (read_half, write_half) = split(client);
        let table = Arc::new(Mutex::new(RouteTable {
            routes: HashMap::new(),
            closed: None,
        }));
        let writer = Arc::new(tokio::sync::Mutex::new(write_half));
        let reader = tokio::spawn(reader_loop(
            read_half,
            Vec::new(),
            Arc::clone(&table),
            Arc::clone(&writer),
            None,
        ));
        let conn = MuxConnection {
            shared: Arc::new(Shared {
                writer,
                table,
                next_stream_id: AtomicU32::new(1),
                request_timeout: Some(Duration::from_secs(2)),
                max_payload_size: MAX_PAYLOAD_BYTES,
            }),
            reader,
            retry: RetryPolicy {
                max_total_wait: Duration::from_millis(budget_ms),
                ..RetryPolicy::new(3, Duration::from_millis(1), Duration::from_millis(2))
            },
        };
        let opcode = Opcode::EncodeReq;
        let payload = if keyed {
            CallOptions::default().encode(opcode, vec![0xa0]).unwrap()
        } else {
            vec![0xa0, 0xa0]
        };
        let serve = async {
            let mut buffer = Vec::new();
            let mut first_key = None;
            let mut last_refusal = None::<tokio::time::Instant>;
            let mut attempts = 0;
            while let Ok(request) = read_frame(&mut peer, &mut buffer).await {
                attempts += 1;
                if let Some(sent) = last_refusal {
                    assert!(sent.elapsed() >= Duration::from_millis(20));
                }
                let (options, _) = from_cbor_prefix::<CallOptions>(&request.payload).unwrap();
                if attempts == 1 {
                    first_key = options.idempotency_key;
                    assert_eq!(first_key.is_some(), keyed);
                }
                assert_eq!(options.idempotency_key, first_key);
                let refused = attempts <= refusals;
                let response = if refused {
                    let id = ServerRequestId(attempts as u128);
                    let envelope = ResponseEnvelope {
                        server_request_id: id,
                        trace_id: None,
                        receipt: Receipt {
                            op: opcode.as_u16(),
                            namespace: None,
                            space: None,
                            server_request_id: id,
                            replayed: false,
                            stages_us: BTreeMap::new(),
                            total_us: 0,
                            memories_read: None,
                            memories_written: None,
                            rows_scanned: None,
                            bytes_read: None,
                            bytes_written: None,
                            provider_calls: None,
                            embed_tokens: None,
                            cache_hits: None,
                            cache_misses: None,
                            provider_usage: Vec::new(),
                            schema_version: None,
                            schema_decl: None,
                            outcome: ReceiptOutcome::Refused { code: 0x0091 },
                        },
                    };
                    let mut payload = to_cbor_bytes(&envelope);
                    payload.extend(to_cbor_bytes(&ErrorResponse {
                        code: ErrorCodeWire::Overloaded,
                        category: ErrorCategoryWire::Unavailable,
                        message: "busy".into(),
                        details: None,
                        retry_after_ms: Some(20),
                    }));
                    last_refusal = Some(tokio::time::Instant::now());
                    Frame::new(Opcode::Error.as_u16(), FLAG_EOS, request.stream_id, payload)
                } else {
                    Frame::new(
                        Opcode::EncodeResp.as_u16(),
                        FLAG_EOS,
                        request.stream_id,
                        vec![],
                    )
                };
                write_frame(&mut peer, &response).await.unwrap();
            }
            assert_eq!(attempts, expected_attempts);
        };
        let request = async move {
            let result = conn.request_one(opcode, payload).await;
            if expected_attempts > refusals {
                assert_eq!(result.unwrap().opcode, Opcode::EncodeResp.as_u16());
            } else {
                assert!(result.unwrap_err().is_overloaded());
            }
        };
        tokio::time::timeout(Duration::from_secs(3), async {
            tokio::join!(serve, request)
        })
        .await
        .unwrap();
    }

    #[tokio::test]
    async fn overload_reuses_the_write_key_and_honors_the_hint() {
        exercise_overload(true, 1, 100, 2).await;
    }

    #[tokio::test]
    async fn overload_returns_the_typed_error_at_the_attempt_limit() {
        exercise_overload(true, 4, 100, 3).await;
    }

    #[tokio::test]
    async fn overload_returns_the_typed_error_at_the_wait_limit() {
        exercise_overload(true, 4, 30, 2).await;
    }

    #[tokio::test]
    async fn overload_does_not_replay_a_keyless_write() {
        exercise_overload(false, 1, 100, 1).await;
    }
}
