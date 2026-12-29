//! Multiplexed-connection concurrency test: two ENCODE requests in flight at
//! once, answered by the server in *reverse* order, must each be routed back to
//! the right caller by `stream_id`. Proves the reader-task demux, not just that
//! a single round-trip works.

#[path = "../common/operation.rs"]
pub mod operation;

use std::sync::Arc;
use std::time::Duration;

use tokio::net::{TcpListener, TcpStream};

use brain_db_sdk::mux::MuxConnection;
use brain_db_sdk::transport::{read_frame, write_frame};
use brain_db_sdk::wire::cbor::{from_cbor_bytes, to_cbor_bytes};
use brain_db_sdk::wire::frame::{Frame, FLAG_EOS};
use brain_db_sdk::wire::opcode::Opcode;
use brain_db_sdk::wire::types::{
    AuthOkPayload, AuthPayload, ClientPongRequest, EncodeRequest, EncodeResponse,
    HelloCapabilities, HelloPayload, MemoryKindWire, ServerFeatures, ServerPingResponse,
    SpacePermissions, WaitMode, WelcomePayload,
};
use brain_db_sdk::{Auth, BrainClient, ClientConfig, EncodeBuilder, RecallBuilder};

/// The agent id the mock server assigns from the credential.
const SERVER_AGENT: [u8; 16] = [0x22; 16];

async fn write_one<T: serde::Serialize>(sock: &mut TcpStream, op: Opcode, sid: u32, p: &T) {
    let frame = Frame::new(op.as_u16(), FLAG_EOS, sid, to_cbor_bytes(p));
    write_frame(sock, &frame).await.expect("write frame");
}

/// Handshake, then read TWO ENCODE requests before answering either — and
/// answer them in reverse receipt order. Each response echoes the request's
/// `session_id` as its `memory_id` so the client can verify routing.
async fn serve_two_concurrent(mut sock: TcpStream) {
    let mut buf = Vec::new();

    let hello_frame = read_frame(&mut sock, &mut buf).await.expect("hello");
    let hello: HelloPayload = from_cbor_bytes(&hello_frame.payload).expect("decode hello");
    let welcome = WelcomePayload {
        server_id: "mock-brain".to_string(),
        connection_id: [0xAB; 16],
        capabilities: hello.capabilities,
        server_features: ServerFeatures {
            max_payload_size: 1 << 20,
            max_concurrent_streams: 256,
            idle_timeout_seconds: 300,
            auth_methods: vec![],
        },
    };
    write_one(&mut sock, Opcode::Welcome, 0, &welcome).await;

    let auth_frame = read_frame(&mut sock, &mut buf).await.expect("auth");
    let _auth: AuthPayload = from_cbor_bytes(&auth_frame.payload).expect("decode auth");
    let auth_ok = AuthOkPayload {
        space_id: SERVER_AGENT,
        space_name: None,
        bound_shard_id: 0,
        permissions: SpacePermissions {
            can_act_as: false,
            can_resolve: false,
            can_encode: true,
            can_recall: true,
            can_plan: true,
            can_reason: true,
            can_forget: true,
            can_admin: false,
        },
        namespace: String::new(),
        server_time_unix_nanos: 1,
    };
    write_one(&mut sock, Opcode::AuthOk, 0, &auth_ok).await;

    // Read both requests first, then reply in reverse order.
    let f1 = read_frame(&mut sock, &mut buf).await.expect("req 1");
    let r1: EncodeRequest = from_cbor_bytes(&f1.payload).expect("decode req 1");
    let f2 = read_frame(&mut sock, &mut buf).await.expect("req 2");
    let r2: EncodeRequest = from_cbor_bytes(&f2.payload).expect("decode req 2");

    // Client-initiated op streams MUST be non-zero and odd (the real server
    // rejects even/zero client streams as BadFrame). A second request on a
    // reused connection must not land on an even id — guards the mux's
    // odd-only stream allocator against regression.
    for (label, id) in [("req 1", f1.stream_id), ("req 2", f2.stream_id)] {
        assert!(
            id != 0 && id % 2 == 1,
            "{label} used non-odd client stream id {id}"
        );
    }
    assert_ne!(
        f1.stream_id, f2.stream_id,
        "concurrent requests need distinct streams"
    );

    let resp2 = encode_response(&r2, SERVER_AGENT);
    write_one(&mut sock, Opcode::EncodeResp, f2.stream_id, &resp2).await;
    let resp1 = encode_response(&r1, SERVER_AGENT);
    write_one(&mut sock, Opcode::EncodeResp, f1.stream_id, &resp1).await;

    // BYE.
    let bye = read_frame(&mut sock, &mut buf).await.expect("bye");
    assert_eq!(bye.opcode, Opcode::Bye as u16);
}

/// Complete the handshake, accept one request, and keep the connection open
/// without producing any further frames. This models a peer that has vanished
/// without closing its socket, so the client must rely on the advertised
/// liveness promise rather than TCP teardown.
async fn serve_silently_after_handshake(mut sock: TcpStream, idle_timeout_seconds: u32) {
    let mut buf = Vec::new();

    let hello_frame = read_frame(&mut sock, &mut buf).await.expect("hello");
    let hello: HelloPayload = from_cbor_bytes(&hello_frame.payload).expect("decode hello");
    let welcome = WelcomePayload {
        server_id: "mock-brain".to_string(),
        connection_id: [0xAB; 16],
        capabilities: hello.capabilities,
        server_features: ServerFeatures {
            max_payload_size: 1 << 20,
            max_concurrent_streams: 256,
            idle_timeout_seconds,
            auth_methods: vec![],
        },
    };
    write_one(&mut sock, Opcode::Welcome, 0, &welcome).await;

    let _auth = read_frame(&mut sock, &mut buf).await.expect("auth");
    let auth_ok = AuthOkPayload {
        space_id: SERVER_AGENT,
        space_name: None,
        bound_shard_id: 0,
        permissions: SpacePermissions {
            can_act_as: false,
            can_resolve: false,
            can_encode: true,
            can_recall: true,
            can_plan: true,
            can_reason: true,
            can_forget: true,
            can_admin: false,
        },
        namespace: String::new(),
        server_time_unix_nanos: 1,
    };
    write_one(&mut sock, Opcode::AuthOk, 0, &auth_ok).await;

    // Let the client issue real work, then remain silent while holding the
    // socket open; this is the failure mode the watchdog protects callers from.
    let _request = read_frame(&mut sock, &mut buf).await.expect("request");
    std::future::pending::<()>().await;
}

async fn handshake_with_idle_timeout(addr: std::net::SocketAddr) -> MuxConnection<TcpStream> {
    let stream = TcpStream::connect(addr).await.expect("connect");
    let hello = HelloPayload {
        client_id: "idle-watchdog-test".to_string(),
        protocol_version: 1,
        capabilities: HelloCapabilities { streaming: true },
    };
    let auth = AuthPayload {
        method: brain_db_sdk::wire::types::AuthMethod::Token,
        credentials: brain_db_sdk::wire::types::AuthCredentials::Token(b"test-token".to_vec()),
    };
    MuxConnection::handshake(stream, hello, auth, None)
        .await
        .expect("handshake")
        .0
}

#[tokio::test]
async fn idle_watchdog_fails_waiters_when_the_peer_stops_sending() {
    let listener = TcpListener::bind("127.0.0.1:0").await.expect("bind");
    let addr = listener.local_addr().expect("addr");
    let server = tokio::spawn(async move {
        let (sock, _peer) = listener.accept().await.expect("accept");
        serve_silently_after_handshake(sock, 1).await;
    });

    let conn = handshake_with_idle_timeout(addr).await;
    let result = tokio::time::timeout(
        Duration::from_secs(10),
        conn.request_one(Opcode::EncodeReq, to_cbor_bytes(&encode_request(1))),
    )
    .await
    .expect("idle watchdog must finish before the test timeout");
    let err = result.expect_err("a silent peer must not leave the request pending");
    assert!(
        matches!(err, brain_db_sdk::BrainError::Protocol(ref message)
            if message.contains("no frame arrived within the idle timeout")),
        "expected the idle-timeout close reason, got: {err}"
    );

    server.abort();
}

#[tokio::test]
async fn zero_idle_timeout_leaves_a_quiet_connection_alive() {
    let listener = TcpListener::bind("127.0.0.1:0").await.expect("bind");
    let addr = listener.local_addr().expect("addr");
    let server = tokio::spawn(async move {
        let (sock, _peer) = listener.accept().await.expect("accept");
        serve_silently_after_handshake(sock, 0).await;
    });

    let conn = handshake_with_idle_timeout(addr).await;
    let result = tokio::time::timeout(
        Duration::from_secs(2),
        conn.request_one(Opcode::EncodeReq, to_cbor_bytes(&encode_request(2))),
    )
    .await;
    assert!(
        result.is_err(),
        "advertising zero must leave the quiet request waiting rather than killing it"
    );

    server.abort();
}

fn encode_response(req: &EncodeRequest, space_id: [u8; 16]) -> EncodeResponse {
    EncodeResponse {
        memory_id: u128::from(req.session_id),
        was_deduplicated: false,
        salience: 0.5,
        auto_edges_added: 0,
        lsn: 1,
        space_id,
        session_id: req.session_id,
        kind: MemoryKindWire::Semantic,
        ingested_at: 1,
        edges_out_count: 0,
        embedding_model_fp: [0; 16],
        pending_stages: vec![],
        has_active_schema: true,
        trace: None,
        processing_lag: 0,
    }
}

fn encode_request(session_id: u64) -> EncodeRequest {
    EncodeRequest {
        act_as: None,
        text: format!("memory {session_id}"),
        session_id,
        txn_id: None,
        source_context: None,
        wait: WaitMode::Ack,
        allow_duplicates: false,
    }
}

#[tokio::test]
async fn two_requests_in_flight_route_back_correctly() {
    let listener = TcpListener::bind("127.0.0.1:0").await.expect("bind");
    let addr = listener.local_addr().expect("addr");
    let server = tokio::spawn(async move {
        let (sock, _peer) = listener.accept().await.expect("accept");
        serve_two_concurrent(sock).await;
    });

    let stream = TcpStream::connect(addr).await.expect("connect");
    let hello = HelloPayload {
        client_id: "mux-test".to_string(),
        protocol_version: 1,
        capabilities: HelloCapabilities { streaming: true },
    };
    let auth = AuthPayload {
        method: brain_db_sdk::wire::types::AuthMethod::Token,
        credentials: brain_db_sdk::wire::types::AuthCredentials::Token(b"test-token".to_vec()),
    };
    let (conn, _outcome) = MuxConnection::handshake(stream, hello, auth, None)
        .await
        .expect("handshake");

    let conn = Arc::new(conn);

    // Fire both requests concurrently on the shared connection.
    let a = {
        let conn = Arc::clone(&conn);
        tokio::spawn(async move {
            conn.request_one(Opcode::EncodeReq, to_cbor_bytes(&encode_request(100)))
                .await
        })
    };
    let b = {
        let conn = Arc::clone(&conn);
        tokio::spawn(async move {
            conn.request_one(Opcode::EncodeReq, to_cbor_bytes(&encode_request(200)))
                .await
        })
    };

    let fa = a.await.expect("join a").expect("request a");
    let fb = b.await.expect("join b").expect("request b");
    let ra: EncodeResponse = from_cbor_bytes(&fa.payload).expect("decode resp a");
    let rb: EncodeResponse = from_cbor_bytes(&fb.payload).expect("decode resp b");

    // Despite the server replying in reverse order, each response routed back
    // to the request whose context it echoes.
    assert_eq!(ra.memory_id, 100);
    assert_eq!(ra.session_id, 100);
    assert_eq!(rb.memory_id, 200);
    assert_eq!(rb.session_id, 200);

    conn.send_bye().await.expect("bye");
    server.await.expect("server task");
}

// ===========================================================================
// SUBSCRIBE: a long-lived server-push stream.
//
// The mock server, on SUBSCRIBE_REQ, pushes two SUBSCRIBE_EVENT frames
// (non-EOS) on the subscription's stream, then — on UNSUBSCRIBE_REQ — replies
// UNSUBSCRIBE_RESP (EOS) plus a final EOS SUBSCRIBE_EVENT (empty terminator)
// on the subscription stream. The client must drain exactly the two events,
// `unsubscribe()` must succeed, `next()` must then return `None`, and the
// route table must be empty afterward (no leaked subscription route).
// ===========================================================================

use brain_db_sdk::wire::types::{
    EventType, LifecycleEvent, LifecycleState, RestoredEvent, SubscribeRequest, SubscriptionCursor,
    SubscriptionEvent, SubscriptionFilter, SubscriptionJournalEvent, SupersededEvent,
    UnsubscribeRequest, UnsubscribeResponse,
};

fn sample_cursor(position: u64) -> SubscriptionCursor {
    SubscriptionCursor {
        generation: [7; 16],
        position,
    }
}

fn sample_event(lsn: u64) -> SubscriptionEvent {
    SubscriptionEvent {
        event_type: EventType::Lifecycle,
        memory_id: None,
        session_id: 0,
        text: String::new(),
        kind: MemoryKindWire::Episodic,
        salience: 0.0,
        timestamp_unix_nanos: 0,
        lsn: 0,
        graph_payload: None,
        edge_payload: None,
        journal: Some(Box::new(SubscriptionJournalEvent::Lifecycle(
            LifecycleEvent {
                cursor: sample_cursor(lsn),
                memory_id: None,
                write_lsn: lsn,
                member: 0,
                attempt: 0,
                state: LifecycleState::Accepted,
            },
        ))),
    }
}

async fn serve_subscription(mut sock: TcpStream, events: Vec<Vec<u8>>) {
    let mut buf = Vec::new();

    // Handshake.
    let hello_frame = read_frame(&mut sock, &mut buf).await.expect("hello");
    let hello: HelloPayload = from_cbor_bytes(&hello_frame.payload).expect("decode hello");
    let welcome = WelcomePayload {
        server_id: "mock-brain".to_string(),
        connection_id: [0xAB; 16],
        capabilities: hello.capabilities,
        server_features: ServerFeatures {
            max_payload_size: 1 << 20,
            max_concurrent_streams: 256,
            idle_timeout_seconds: 300,
            auth_methods: vec![],
        },
    };
    write_one(&mut sock, Opcode::Welcome, 0, &welcome).await;

    let auth_frame = read_frame(&mut sock, &mut buf).await.expect("auth");
    let _auth: AuthPayload = from_cbor_bytes(&auth_frame.payload).expect("decode auth");
    let auth_ok = AuthOkPayload {
        space_id: SERVER_AGENT,
        space_name: None,
        bound_shard_id: 0,
        permissions: SpacePermissions {
            can_act_as: false,
            can_resolve: false,
            can_encode: true,
            can_recall: true,
            can_plan: true,
            can_reason: true,
            can_forget: true,
            can_admin: false,
        },
        namespace: String::new(),
        server_time_unix_nanos: 1,
    };
    write_one(&mut sock, Opcode::AuthOk, 0, &auth_ok).await;

    // SUBSCRIBE_REQ on stream N.
    let f = read_frame(&mut sock, &mut buf).await.expect("subscribe");
    assert_eq!(f.opcode, Opcode::SubscribeReq as u16);
    assert_ne!(f.flags & FLAG_EOS, 0, "SUBSCRIBE_REQ is a single EOS frame");
    let _: SubscribeRequest = operation::request_body(&f);
    let sub_stream = f.stream_id;

    let opening = Frame::new(
        Opcode::SubscribeEvent.as_u16(),
        0,
        sub_stream,
        operation::envelope(Opcode::SubscribeReq.as_u16(), sub_stream, None),
    );
    write_frame(&mut sock, &opening)
        .await
        .expect("write subscription opening");

    // Push events without EOS so the stream stays open.
    for payload in events {
        let ev = Frame::new(Opcode::SubscribeEvent.as_u16(), 0, sub_stream, payload);
        write_frame(&mut sock, &ev).await.expect("write event");
    }

    // UNSUBSCRIBE_REQ on a fresh stream M.
    let f = read_frame(&mut sock, &mut buf).await.expect("unsubscribe");
    assert_eq!(f.opcode, Opcode::UnsubscribeReq as u16);
    let unsub: UnsubscribeRequest = operation::request_body(&f);
    assert_eq!(unsub.target_stream_id, sub_stream);

    // UNSUBSCRIBE_RESP (EOS) on stream M.
    operation::write_reply(
        &mut sock,
        &f,
        Opcode::UnsubscribeResp,
        &UnsubscribeResponse {
            target_stream_id: sub_stream,
            final_cursor: Some(sample_cursor(2)),
        },
    )
    .await;

    let terminator = Frame::new(
        Opcode::SubscribeEvent.as_u16(),
        FLAG_EOS,
        sub_stream,
        Vec::new(),
    );
    // Final EOS SUBSCRIBE_EVENT on the subscription stream: Brain's terminator
    // carries no event, and the client reads it as end-of-stream. A payload on
    // this frame decodes as one more subscription event, so every consumer
    // would see a phantom memory after the feed ended.
    assert!(
        terminator.payload.is_empty(),
        "the subscription terminator carries no event"
    );
    write_frame(&mut sock, &terminator)
        .await
        .expect("write terminator");

    let bye = read_frame(&mut sock, &mut buf).await.expect("bye");
    assert_eq!(bye.opcode, Opcode::Bye as u16);
}

async fn serve_subscription_then_drop(mut sock: TcpStream) {
    let mut buf = Vec::new();

    let hello_frame = read_frame(&mut sock, &mut buf).await.expect("hello");
    let hello: HelloPayload = from_cbor_bytes(&hello_frame.payload).expect("decode hello");
    let welcome = WelcomePayload {
        server_id: "mock-brain".to_string(),
        connection_id: [0xAB; 16],
        capabilities: hello.capabilities,
        server_features: ServerFeatures {
            max_payload_size: 1 << 20,
            max_concurrent_streams: 256,
            idle_timeout_seconds: 300,
            auth_methods: vec![],
        },
    };
    write_one(&mut sock, Opcode::Welcome, 0, &welcome).await;

    let auth_frame = read_frame(&mut sock, &mut buf).await.expect("auth");
    let _auth: AuthPayload = from_cbor_bytes(&auth_frame.payload).expect("decode auth");
    let auth_ok = AuthOkPayload {
        space_id: SERVER_AGENT,
        space_name: None,
        bound_shard_id: 0,
        permissions: SpacePermissions {
            can_act_as: false,
            can_resolve: false,
            can_encode: true,
            can_recall: true,
            can_plan: true,
            can_reason: true,
            can_forget: true,
            can_admin: false,
        },
        namespace: String::new(),
        server_time_unix_nanos: 1,
    };
    write_one(&mut sock, Opcode::AuthOk, 0, &auth_ok).await;

    let frame = read_frame(&mut sock, &mut buf).await.expect("subscribe");
    assert_eq!(frame.opcode, Opcode::SubscribeReq as u16);
    let _: SubscribeRequest = operation::request_body(&frame);
    let opening = Frame::new(
        Opcode::SubscribeEvent.as_u16(),
        0,
        frame.stream_id,
        operation::envelope(Opcode::SubscribeReq.as_u16(), frame.stream_id, None),
    );
    write_frame(&mut sock, &opening)
        .await
        .expect("write subscription opening");

    let event = Frame::new(
        Opcode::SubscribeEvent.as_u16(),
        0,
        frame.stream_id,
        to_cbor_bytes(&sample_event(1)),
    );
    write_frame(&mut sock, &event).await.expect("write event");
}

#[test]
fn subscribe_types_round_trip() {
    let req = SubscribeRequest {
        filter: SubscriptionFilter {
            session_filter: Some(vec![1, 2]),
            kinds: Some(vec![MemoryKindWire::Semantic]),
            similar_to: None,
            spaces: Some(vec![[7u8; 16]]),
            memory_ids: Some(vec![123]),
        },
        include_history: true,
        from_cursor: Some(sample_cursor(42)),
        max_inflight: 16,
        act_as: None,
    };
    let bytes = to_cbor_bytes(&req);
    let back: SubscribeRequest = from_cbor_bytes(&bytes).expect("decode subscribe req");
    assert_eq!(back, req);

    let ev = sample_event(9);
    let bytes = to_cbor_bytes(&ev);
    let back: SubscriptionEvent = from_cbor_bytes(&bytes).expect("decode event");
    assert_eq!(back, ev);

    let resp = UnsubscribeResponse {
        target_stream_id: 5,
        final_cursor: Some(sample_cursor(99)),
    };
    let bytes = to_cbor_bytes(&resp);
    let back: UnsubscribeResponse = from_cbor_bytes(&bytes).expect("decode unsub resp");
    assert_eq!(back, resp);
}

#[tokio::test]
async fn subscription_drains_events_unsubscribes_and_leaks_no_route() {
    let listener = TcpListener::bind("127.0.0.1:0").await.expect("bind");
    let addr = listener.local_addr().expect("addr");
    let server = tokio::spawn(async move {
        let (sock, _peer) = listener.accept().await.expect("accept");
        serve_subscription(
            sock,
            vec![
                to_cbor_bytes(&sample_event(1)),
                to_cbor_bytes(&sample_event(2)),
            ],
        )
        .await;
    });

    let stream = TcpStream::connect(addr).await.expect("connect");
    let hello = HelloPayload {
        client_id: "sub-test".to_string(),
        protocol_version: 1,
        capabilities: HelloCapabilities { streaming: true },
    };
    let auth = AuthPayload {
        method: brain_db_sdk::wire::types::AuthMethod::Token,
        credentials: brain_db_sdk::wire::types::AuthCredentials::Token(b"test-token".to_vec()),
    };
    let (conn, _outcome) = MuxConnection::handshake(stream, hello, auth, None)
        .await
        .expect("handshake");
    let conn = Arc::new(conn);

    let mut sub = conn
        .subscribe(
            &SubscribeRequest {
                filter: SubscriptionFilter {
                    session_filter: None,
                    kinds: None,
                    similar_to: None,
                    spaces: None,
                    memory_ids: None,
                },
                include_history: false,
                from_cursor: None,
                max_inflight: 8,
                act_as: None,
            },
            &brain_db_sdk::CallOptions::default(),
        )
        .await
        .expect("subscribe");

    // The subscription occupies exactly one route while live.
    assert_eq!(conn.route_count(), 1, "subscription route registered");

    // Drain exactly the two pushed events.
    let e1 = sub
        .value
        .next()
        .await
        .expect("event 1")
        .expect("event 1 ok");
    assert_eq!(e1, sample_event(1));
    let e2 = sub
        .value
        .next()
        .await
        .expect("event 2")
        .expect("event 2 ok");
    assert_eq!(e2, sample_event(2));
    assert_eq!(
        sub.value.last_cursor(),
        Some(sample_cursor(2)),
        "the handle carries the resume cursor"
    );

    // Clean teardown: UNSUBSCRIBE on a fresh stream; server EOS-closes the
    // subscription stream in response.
    let resp = sub
        .value
        .unsubscribe(&brain_db_sdk::CallOptions::default())
        .await
        .expect("unsubscribe");
    assert_eq!(resp.value.final_cursor, Some(sample_cursor(2)));

    // The terminating EOS event ends the stream — no deadlock here proves the
    // subscription path doesn't block forever waiting on EOS like `request()`.
    assert!(
        sub.value.next().await.is_none(),
        "stream ended after unsubscribe"
    );

    // No leaked route: the subscription stream's route was removed on EOS, and
    // the unsubscribe stream's route was removed on its own EOS response.
    drop(sub);
    assert_eq!(conn.route_count(), 0, "no leaked routes after teardown");

    conn.send_bye().await.expect("bye");
    server.await.expect("server task");
}

#[tokio::test]
async fn memories_mux_lifecycle_events() {
    use brain_db_sdk::wire::cbor::CborError;
    use brain_db_sdk::BrainError;

    let superseded = SubscriptionEvent {
        event_type: EventType::Superseded,
        memory_id: Some(41),
        journal: Some(Box::new(SubscriptionJournalEvent::Superseded(
            SupersededEvent {
                cursor: sample_cursor(1),
                memory_id: 41,
                superseded_by: 42,
            },
        ))),
        ..sample_event(1)
    };
    let restored = SubscriptionEvent {
        event_type: EventType::Restored,
        memory_id: Some(42),
        journal: Some(Box::new(SubscriptionJournalEvent::Restored(
            RestoredEvent {
                cursor: sample_cursor(2),
                memory_id: 42,
            },
        ))),
        ..sample_event(2)
    };
    let mismatched = SubscriptionEvent {
        event_type: EventType::Restored,
        ..sample_event(3)
    };

    let mut unknown_kind = to_cbor_bytes(&sample_event(3));
    let kind = b"lifecycle";
    let offset = unknown_kind
        .windows(kind.len())
        .position(|bytes| bytes == kind)
        .expect("journal kind");
    unknown_kind[offset..offset + kind.len()].copy_from_slice(b"undefined");

    let listener = TcpListener::bind("127.0.0.1:0").await.expect("bind");
    let addr = listener.local_addr().expect("addr");
    let payloads = vec![
        to_cbor_bytes(&superseded),
        to_cbor_bytes(&restored),
        to_cbor_bytes(&mismatched),
        unknown_kind,
    ];
    let server = tokio::spawn(async move {
        let (sock, _) = listener.accept().await.expect("accept");
        serve_subscription(sock, payloads).await;
    });

    tokio::time::timeout(Duration::from_secs(5), async {
        let client = BrainClient::connect(addr, Auth::Token(b"test-token".to_vec()))
            .await
            .expect("connect");
        let options = brain_db_sdk::CallOptions::default();
        let mut sub = client
            .subscribe(
                &SubscribeRequest {
                    filter: SubscriptionFilter {
                        session_filter: None,
                        kinds: None,
                        similar_to: None,
                        spaces: None,
                        memory_ids: None,
                    },
                    include_history: false,
                    from_cursor: None,
                    max_inflight: 8,
                    act_as: None,
                },
                &options,
            )
            .await
            .expect("subscribe")
            .value;

        for (expected, position) in [(superseded, 1), (restored, 2)] {
            assert_eq!(
                sub.next()
                    .await
                    .expect("journal event")
                    .expect("decode event"),
                expected
            );
            assert_eq!(sub.last_cursor(), Some(sample_cursor(position)));
        }
        assert!(matches!(
            sub.next().await,
            Some(Err(BrainError::Protocol(_)))
        ));
        assert_eq!(sub.last_cursor(), Some(sample_cursor(2)));
        assert!(matches!(
            sub.next().await,
            Some(Err(BrainError::Cbor(CborError::Decode(_))))
        ));
        assert_eq!(sub.last_cursor(), Some(sample_cursor(2)));
        sub.unsubscribe(&options).await.expect("unsubscribe");
        client.close().await.expect("close");
        server.await.expect("server task");
    })
    .await
    .expect("subscription exchange timed out");
}

/// A `live_lagged` notice reports live business events the subscriber lost;
/// the journal it carries a cursor for lost nothing. The feed delivers the
/// notice, records its cursor as the position reached, and keeps delivering.
/// The notice is valid only under event type 35.
#[tokio::test]
async fn a_live_feed_loss_notice_is_delivered_and_the_feed_continues() {
    use brain_db_sdk::wire::types::LiveLaggedEvent;
    use brain_db_sdk::BrainError;

    let superseded = SubscriptionEvent {
        event_type: EventType::Superseded,
        memory_id: Some(41),
        journal: Some(Box::new(SubscriptionJournalEvent::Superseded(
            SupersededEvent {
                cursor: sample_cursor(1),
                memory_id: 41,
                superseded_by: 42,
            },
        ))),
        ..sample_event(1)
    };
    let live_lagged = SubscriptionEvent {
        event_type: EventType::Lagged,
        memory_id: None,
        journal: Some(Box::new(SubscriptionJournalEvent::LiveLagged(
            LiveLaggedEvent {
                cursor: sample_cursor(2),
                missed: 7,
            },
        ))),
        ..sample_event(2)
    };
    let restored = SubscriptionEvent {
        event_type: EventType::Restored,
        memory_id: Some(42),
        journal: Some(Box::new(SubscriptionJournalEvent::Restored(
            RestoredEvent {
                cursor: sample_cursor(3),
                memory_id: 42,
            },
        ))),
        ..sample_event(3)
    };
    let mistyped = SubscriptionEvent {
        event_type: EventType::Restored,
        ..live_lagged.clone()
    };

    let listener = TcpListener::bind("127.0.0.1:0").await.expect("bind");
    let addr = listener.local_addr().expect("addr");
    let payloads = vec![
        to_cbor_bytes(&superseded),
        to_cbor_bytes(&live_lagged),
        to_cbor_bytes(&restored),
        to_cbor_bytes(&mistyped),
    ];
    let server = tokio::spawn(async move {
        let (sock, _) = listener.accept().await.expect("accept");
        serve_subscription(sock, payloads).await;
    });

    tokio::time::timeout(Duration::from_secs(5), async {
        let client = BrainClient::connect(addr, Auth::Token(b"test-token".to_vec()))
            .await
            .expect("connect");
        let options = brain_db_sdk::CallOptions::default();
        let mut sub = client
            .subscribe(
                &SubscribeRequest {
                    filter: SubscriptionFilter {
                        session_filter: None,
                        kinds: None,
                        similar_to: None,
                        spaces: None,
                        memory_ids: None,
                    },
                    include_history: false,
                    from_cursor: None,
                    max_inflight: 8,
                    act_as: None,
                },
                &options,
            )
            .await
            .expect("subscribe")
            .value;

        for (expected, position) in [(superseded, 1), (live_lagged, 2), (restored, 3)] {
            assert_eq!(
                sub.next()
                    .await
                    .expect("subscription event")
                    .expect("decode event"),
                expected
            );
            assert_eq!(sub.last_cursor(), Some(sample_cursor(position)));
        }
        assert!(matches!(
            sub.next().await,
            Some(Err(BrainError::Protocol(message)))
                if message == "invalid SUBSCRIBE_EVENT journal payload"
        ));
        assert_eq!(sub.last_cursor(), Some(sample_cursor(3)));
        sub.unsubscribe(&options).await.expect("unsubscribe");
        client.close().await.expect("close");
        server.await.expect("server task");
    })
    .await
    .expect("subscription exchange timed out");
}

#[tokio::test]
async fn memories_mux_forgotten_advances_cursor() {
    use brain_db_sdk::wire::types::{ForgetMode, ForgottenEvent};
    use brain_db_sdk::BrainError;

    let cursor = sample_cursor(2);
    let forgotten = SubscriptionEvent {
        event_type: EventType::Forgotten,
        memory_id: Some(41),
        journal: Some(Box::new(SubscriptionJournalEvent::Forgotten(
            ForgottenEvent {
                cursor,
                memory_id: 41,
                mode: ForgetMode::Soft,
            },
        ))),
        ..sample_event(2)
    };
    let mismatched = SubscriptionEvent {
        event_type: EventType::Forgotten,
        memory_id: Some(41),
        journal: Some(Box::new(SubscriptionJournalEvent::Restored(
            RestoredEvent {
                cursor: sample_cursor(3),
                memory_id: 41,
            },
        ))),
        ..sample_event(3)
    };
    let missing = SubscriptionEvent {
        event_type: EventType::Forgotten,
        memory_id: Some(41),
        journal: None,
        ..sample_event(4)
    };

    let listener = TcpListener::bind("127.0.0.1:0").await.expect("bind");
    let addr = listener.local_addr().expect("addr");
    let payloads = vec![
        to_cbor_bytes(&forgotten),
        to_cbor_bytes(&mismatched),
        to_cbor_bytes(&missing),
    ];
    let server = tokio::spawn(async move {
        let (sock, _) = listener.accept().await.expect("accept");
        serve_subscription(sock, payloads).await;
    });

    tokio::time::timeout(Duration::from_secs(5), async {
        let client = BrainClient::connect(addr, Auth::Token(b"test-token".to_vec()))
            .await
            .expect("connect");
        let options = brain_db_sdk::CallOptions::default();
        let mut sub = client
            .subscribe(
                &SubscribeRequest {
                    filter: SubscriptionFilter {
                        session_filter: None,
                        kinds: None,
                        similar_to: None,
                        spaces: None,
                        memory_ids: None,
                    },
                    include_history: false,
                    from_cursor: None,
                    max_inflight: 8,
                    act_as: None,
                },
                &options,
            )
            .await
            .expect("subscribe")
            .value;

        assert_eq!(
            sub.next()
                .await
                .expect("forgotten event")
                .expect("decode forgotten event"),
            forgotten
        );
        assert_eq!(sub.last_cursor(), Some(cursor));

        for invalid_body in ["mismatched journal", "missing journal"] {
            assert!(
                matches!(
                    sub.next().await,
                    Some(Err(BrainError::Protocol(message)))
                        if message == "invalid SUBSCRIBE_EVENT journal payload"
                ),
                "{invalid_body} must produce a protocol error"
            );
            assert_eq!(sub.last_cursor(), Some(cursor));
        }
        sub.unsubscribe(&options).await.expect("unsubscribe");
        client.close().await.expect("close");
        server.await.expect("server task");
    })
    .await
    .expect("subscription exchange timed out");
}

// ===========================================================================
// A broken feed must report failure, not completion: treating a severed feed
// as finished makes the consumer stop reading while the server is still
// producing events, and nothing else reports that the feed was lost.
// ===========================================================================

#[tokio::test]
async fn a_feed_cut_mid_stream_is_an_error_not_an_ending() {
    let listener = TcpListener::bind("127.0.0.1:0").await.expect("bind");
    let addr = listener.local_addr().expect("addr");
    let server = tokio::spawn(async move {
        let (sock, _peer) = listener.accept().await.expect("accept");
        serve_subscription_then_drop(sock).await;
    });

    let stream = TcpStream::connect(addr).await.expect("connect");
    let hello = HelloPayload {
        client_id: "sub-drop-test".to_string(),
        protocol_version: 1,
        capabilities: HelloCapabilities { streaming: true },
    };
    let auth = AuthPayload {
        method: brain_db_sdk::wire::types::AuthMethod::Token,
        credentials: brain_db_sdk::wire::types::AuthCredentials::Token(b"test-token".to_vec()),
    };
    let (conn, _outcome) = MuxConnection::handshake(stream, hello, auth, None)
        .await
        .expect("handshake");
    let mut sub = conn
        .subscribe(
            &SubscribeRequest {
                filter: SubscriptionFilter {
                    session_filter: None,
                    kinds: None,
                    similar_to: None,
                    spaces: None,
                    memory_ids: None,
                },
                include_history: false,
                from_cursor: None,
                max_inflight: 8,
                act_as: None,
            },
            &brain_db_sdk::CallOptions::default(),
        )
        .await
        .expect("subscribe");

    let event = sub.value.next().await.expect("event").expect("event ok");
    assert_eq!(event, sample_event(1));
    assert!(
        matches!(sub.value.next().await, Some(Err(_))),
        "a severed feed is an error"
    );
    assert_eq!(
        sub.value.last_cursor(),
        Some(sample_cursor(1)),
        "the handle carries the resume cursor"
    );

    server.await.expect("server task");
}

// ===========================================================================
// Keepalive: the server's idle-timer SERVER_PING must be answered by the
// client's reader task with a CLIENT_PONG on stream 0 (echoing the server
// timestamp), or the real server would reap the connection. The client issues
// no op here — the auto-reply must come purely from the reader.
// ===========================================================================

async fn serve_keepalive(mut sock: TcpStream) {
    let mut buf = Vec::new();

    let hello_frame = read_frame(&mut sock, &mut buf).await.expect("hello");
    let hello: HelloPayload = from_cbor_bytes(&hello_frame.payload).expect("decode hello");
    let welcome = WelcomePayload {
        server_id: "mock-brain".to_string(),
        connection_id: [0xAB; 16],
        capabilities: hello.capabilities,
        server_features: ServerFeatures {
            max_payload_size: 1 << 20,
            max_concurrent_streams: 256,
            idle_timeout_seconds: 300,
            auth_methods: vec![],
        },
    };
    write_one(&mut sock, Opcode::Welcome, 0, &welcome).await;

    let auth_frame = read_frame(&mut sock, &mut buf).await.expect("auth");
    let _auth: AuthPayload = from_cbor_bytes(&auth_frame.payload).expect("decode auth");
    let auth_ok = AuthOkPayload {
        space_id: SERVER_AGENT,
        space_name: None,
        bound_shard_id: 0,
        permissions: SpacePermissions {
            can_act_as: false,
            can_resolve: false,
            can_encode: true,
            can_recall: true,
            can_plan: true,
            can_reason: true,
            can_forget: true,
            can_admin: false,
        },
        namespace: String::new(),
        server_time_unix_nanos: 1,
    };
    write_one(&mut sock, Opcode::AuthOk, 0, &auth_ok).await;

    // Idle-timer heartbeat.
    write_one(
        &mut sock,
        Opcode::ServerPing,
        0,
        &ServerPingResponse {
            server_timestamp_unix_nanos: 0xDEAD_BEEF,
        },
    )
    .await;

    // The client's reader must answer with CLIENT_PONG on stream 0, echoing
    // the server timestamp. This is the only frame the client sends.
    let f = read_frame(&mut sock, &mut buf).await.expect("client pong");
    assert_eq!(
        f.opcode,
        Opcode::ClientPong as u16,
        "SERVER_PING must be answered with CLIENT_PONG"
    );
    assert_eq!(f.stream_id, 0, "CLIENT_PONG rides the connection stream 0");
    let pong: ClientPongRequest = from_cbor_bytes(&f.payload).expect("decode client pong");
    assert_eq!(
        pong.server_timestamp_unix_nanos, 0xDEAD_BEEF,
        "CLIENT_PONG must echo the SERVER_PING timestamp"
    );
}

#[tokio::test]
async fn server_ping_is_answered_with_client_pong() {
    let listener = TcpListener::bind("127.0.0.1:0").await.expect("bind");
    let addr = listener.local_addr().expect("addr");
    let server = tokio::spawn(async move {
        let (sock, _peer) = listener.accept().await.expect("accept");
        serve_keepalive(sock).await;
    });

    let stream = TcpStream::connect(addr).await.expect("connect");
    let hello = HelloPayload {
        client_id: "keepalive-test".to_string(),
        protocol_version: 1,
        capabilities: HelloCapabilities { streaming: true },
    };
    let auth = AuthPayload {
        method: brain_db_sdk::wire::types::AuthMethod::Token,
        credentials: brain_db_sdk::wire::types::AuthCredentials::Token(b"test-token".to_vec()),
    };
    // Hold `conn` across `server.await` so its reader task stays alive long
    // enough to observe SERVER_PING and auto-reply. The server task returns
    // only once it has read and asserted the CLIENT_PONG.
    let (_conn, _outcome) = MuxConnection::handshake(stream, hello, auth, None)
        .await
        .expect("handshake");
    server.await.expect("server task: SERVER_PING answered");
}

// ---------------------------------------------------------------------------
// The negotiated payload limit.
//
// WELCOME carries `max_payload_size`, a *server policy* limit distinct from the
// frame format's structural 24-bit ceiling. All three SDKs decoded this field
// and then discarded it, so a request over the server's limit went out on the
// wire and came back as a server error — or killed the connection — instead of
// failing locally with the number the server had just supplied.
//
// `python/tests/test_mux.py` and `typescript/test/mux.test.ts` assert the same
// property, so the three cannot drift apart on it again.
// ---------------------------------------------------------------------------

/// What the mock servers above advertise in WELCOME.
const ADVERTISED_MAX: u32 = 1 << 20;

/// Completes the handshake, then reads until the peer goes away. Answers
/// nothing after AUTH_OK: an oversize request must be refused before it reaches
/// the socket, so this server must never see one.
async fn serve_handshake_only(mut sock: TcpStream) {
    let mut buf = Vec::new();
    let hello_frame = read_frame(&mut sock, &mut buf).await.expect("hello");
    let hello: HelloPayload = from_cbor_bytes(&hello_frame.payload).expect("decode hello");
    let welcome = WelcomePayload {
        server_id: "mock-brain".to_string(),
        connection_id: [0xAB; 16],
        capabilities: hello.capabilities,
        server_features: ServerFeatures {
            max_payload_size: ADVERTISED_MAX,
            max_concurrent_streams: 256,
            idle_timeout_seconds: 300,
            auth_methods: vec![],
        },
    };
    write_one(&mut sock, Opcode::Welcome, 0, &welcome).await;

    let _ = read_frame(&mut sock, &mut buf).await.expect("auth");
    let auth_ok = AuthOkPayload {
        space_id: SERVER_AGENT,
        space_name: None,
        bound_shard_id: 0,
        permissions: SpacePermissions {
            can_act_as: false,
            can_resolve: false,
            can_encode: true,
            can_recall: true,
            can_plan: true,
            can_reason: true,
            can_forget: true,
            can_admin: false,
        },
        namespace: String::new(),
        server_time_unix_nanos: 1,
    };
    write_one(&mut sock, Opcode::AuthOk, 0, &auth_ok).await;

    while read_frame(&mut sock, &mut buf).await.is_ok() {}
}

#[tokio::test]
async fn a_payload_over_the_negotiated_limit_is_refused_locally() {
    let listener = TcpListener::bind("127.0.0.1:0").await.expect("bind");
    let addr = listener.local_addr().expect("addr");
    tokio::spawn(async move {
        let (sock, _peer) = listener.accept().await.expect("accept");
        serve_handshake_only(sock).await;
    });

    let hello = HelloPayload {
        client_id: "limit-test".to_string(),
        protocol_version: 1,
        capabilities: HelloCapabilities { streaming: true },
    };
    let auth = AuthPayload {
        method: brain_db_sdk::wire::types::AuthMethod::Token,
        credentials: brain_db_sdk::wire::types::AuthCredentials::Token(b"opaque-token".to_vec()),
    };
    let stream = TcpStream::connect(addr).await.expect("connect");
    let (conn, outcome) = MuxConnection::handshake(stream, hello, auth, None)
        .await
        .expect("handshake");
    assert_eq!(
        outcome.welcome.server_features.max_payload_size,
        ADVERTISED_MAX
    );

    let oversize = vec![b'x'; ADVERTISED_MAX as usize + 1];
    let err = conn
        .request(Opcode::EncodeReq, oversize)
        .await
        .expect_err("a payload over the advertised limit must be refused");

    // The message must name the SERVER's number, not a local constant — that
    // is the whole point of enforcing the negotiated value.
    let text = err.to_string();
    assert!(
        text.contains(&ADVERTISED_MAX.to_string()) && text.contains("WELCOME"),
        "expected the server's advertised limit in the message, got: {text}"
    );
}

// ---------------------------------------------------------------------------
// Two deadlines, not one.
//
// A read and a derived write are two different populations, so they get two
// deadlines. `ClientConfig::request_timeout` is right for a read (milliseconds)
// and far too tight for an ENCODE that asked to block on derivation: measured
// against a live server,
// three `WaitMode::Derived` encodes in isolation took 26.9s (~9s each), and a
// ten-way concurrent burst put three of the ten past 30s, the slowest at
// 45.5s. So the
// caller doing the correct thing — a derived write is the only way to get
// read-your-writes — was the one that hit a client-side `Timeout`.
//
// The mux cannot see a wait mode, so it only grew the *mechanism*: a
// per-request deadline. The policy (which number an ENCODE gets) lives in the
// client. `serve_handshake_only` never answers a request, so the deadline that
// fires is the only thing under test.
//
// `python/tests/mux/test_mux.py`, `python/tests/aio_mux/test_aio_mux.py` and
// `typescript/test/mux/mux.test.ts` assert the same properties.
// ---------------------------------------------------------------------------

// Scaled down from the shipped 30s / 120s: the ratio is what matters, and a
// test that waits out the real numbers is a test nobody runs.
const FLAT: Duration = Duration::from_millis(150);
const DERIVED: Duration = Duration::from_millis(800);

/// Bind a silent mock server and return its address.
async fn spawn_silent_server() -> std::net::SocketAddr {
    let listener = TcpListener::bind("127.0.0.1:0").await.expect("bind");
    let addr = listener.local_addr().expect("addr");
    tokio::spawn(async move {
        while let Ok((sock, _peer)) = listener.accept().await {
            tokio::spawn(serve_handshake_only(sock));
        }
    });
    addr
}

#[tokio::test]
async fn a_per_request_deadline_overrides_the_connection_default() {
    let addr = spawn_silent_server().await;
    let hello = HelloPayload {
        client_id: "deadline-test".to_string(),
        protocol_version: 1,
        capabilities: HelloCapabilities { streaming: true },
    };
    let auth = AuthPayload {
        method: brain_db_sdk::wire::types::AuthMethod::Token,
        credentials: brain_db_sdk::wire::types::AuthCredentials::Token(b"opaque-token".to_vec()),
    };
    let stream = TcpStream::connect(addr).await.expect("connect");
    let (conn, _outcome) = MuxConnection::handshake(stream, hello, auth, Some(FLAT))
        .await
        .expect("handshake");

    let err = conn
        .request_one(Opcode::EncodeReq, to_cbor_bytes(&encode_request(1)))
        .await
        .expect_err("the server never answers");
    assert!(
        matches!(err, brain_db_sdk::BrainError::Timeout(d) if d == FLAT),
        "expected the connection default, got: {err}"
    );

    let err = conn
        .request_one_with_timeout(
            Opcode::EncodeReq,
            to_cbor_bytes(&encode_request(2)),
            Some(DERIVED),
        )
        .await
        .expect_err("the server never answers");
    assert!(
        matches!(err, brain_db_sdk::BrainError::Timeout(d) if d == DERIVED),
        "expected the per-request override, got: {err}"
    );
}

fn silent_config() -> ClientConfig {
    let mut config = ClientConfig::new(Auth::Token(b"opaque-token".to_vec()));
    config.request_timeout = Some(FLAT);
    config.derived_write_timeout = Some(DERIVED);
    config
}

#[tokio::test]
async fn a_derived_encode_waits_under_the_derived_deadline() {
    let addr = spawn_silent_server().await;
    let client = BrainClient::connect_with(addr, silent_config())
        .await
        .expect("connect");

    let started = std::time::Instant::now();
    let err = client
        .encode(
            &EncodeBuilder::new("a derived write").wait_derived().build(),
            &brain_db_sdk::CallOptions::default(),
        )
        .await
        .expect_err("the server never answers");
    let elapsed = started.elapsed();

    assert!(
        matches!(err, brain_db_sdk::BrainError::Timeout(d) if d == DERIVED),
        "expected the derived deadline, got: {err}"
    );
    // The number alone could come from anywhere; the wall clock proves the
    // request really outlived the flat deadline rather than reporting one
    // value and enforcing another.
    assert!(elapsed >= FLAT * 2, "gave up after {elapsed:?}");
}

/// The point of a second number is that it is *not* applied to everything:
/// raising the flat default instead would make every read hang for two minutes
/// on a dead connection.
#[tokio::test]
async fn an_ack_encode_and_a_read_keep_the_flat_deadline() {
    let addr = spawn_silent_server().await;
    let client = BrainClient::connect_with(addr, silent_config())
        .await
        .expect("connect");

    let started = std::time::Instant::now();
    let err = client
        .encode(
            &EncodeBuilder::new("an ordinary write").build(),
            &brain_db_sdk::CallOptions::default(),
        )
        .await
        .expect_err("the server never answers");
    assert!(
        matches!(err, brain_db_sdk::BrainError::Timeout(d) if d == FLAT),
        "expected the flat deadline, got: {err}"
    );

    let err = client
        .recall(
            &RecallBuilder::new("a cue").build(),
            &brain_db_sdk::CallOptions::default(),
        )
        .await
        .expect_err("the server never answers");
    assert!(
        matches!(err, brain_db_sdk::BrainError::Timeout(d) if d == FLAT),
        "expected the flat deadline, got: {err}"
    );

    assert!(
        started.elapsed() < DERIVED,
        "a read waited on the write's deadline"
    );
}
