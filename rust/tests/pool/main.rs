//! Connection-pool integration test: a pool of 3 opens 3 independent sockets,
//! and round-robin `get()` spreads requests across all three. The mock server
//! tags each accepted connection with its accept order and echoes that tag as
//! the ENCODE response's `memory_id`, so the client can prove which socket
//! served each request — three round-robin encodes must touch all three.

#[path = "../common/operation.rs"]
pub mod operation;

use std::collections::HashSet;
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::Arc;

use tokio::net::{TcpListener, TcpStream};

use brain_db_sdk::transport::{read_frame, write_frame};
use brain_db_sdk::wire::cbor::{from_cbor_bytes, to_cbor_bytes};
use brain_db_sdk::wire::frame::{Frame, FLAG_EOS};
use brain_db_sdk::wire::opcode::Opcode;
use brain_db_sdk::wire::types::{
    AuthOkPayload, AuthPayload, EncodeRequest, EncodeResponse, HelloPayload, MemoryKindWire,
    ServerFeatures, SpacePermissions, WaitMode, WelcomePayload,
};
use brain_db_sdk::{Auth, Pool};

/// The agent id the mock server assigns from the credential.
const SERVER_AGENT: [u8; 16] = [0x22; 16];

async fn write_one<T: serde::Serialize>(sock: &mut TcpStream, op: Opcode, sid: u32, p: &T) {
    let frame = Frame::new(op.as_u16(), FLAG_EOS, sid, to_cbor_bytes(p));
    write_frame(sock, &frame).await.expect("write frame");
}

/// Serve one pooled connection: handshake, then answer every ENCODE with a
/// response whose `memory_id` is this connection's accept-order `tag` — so the
/// client can tell the sockets apart.
async fn serve_member(sock: TcpStream, tag: u128) {
    serve_member_until(sock, tag, false, Arc::new(AtomicUsize::new(0))).await;
}

/// [`serve_member`], optionally hanging up right after the handshake — a
/// server restart, as a pooled client sees it.
async fn serve_member_until(mut sock: TcpStream, tag: u128, hang_up: bool, byes: Arc<AtomicUsize>) {
    let mut buf = Vec::new();

    let hello_frame = read_frame(&mut sock, &mut buf).await.expect("hello");
    let hello: HelloPayload = from_cbor_bytes(&hello_frame.payload).expect("decode hello");
    let welcome = WelcomePayload {
        server_id: "mock-brain".to_string(),
        connection_id: [0xAB; 16],
        capabilities: hello.capabilities,
        server_features: ServerFeatures {
            max_payload_size: 1 << 20,
            max_concurrent_streams: 64,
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
    if hang_up {
        return; // drops the socket: the peer sees EOF
    }

    // Answer ENCODEs (tagged with this socket's id) until the peer goes away.
    loop {
        let Ok(frame) = read_frame(&mut sock, &mut buf).await else {
            return;
        };
        if frame.opcode == Opcode::Bye as u16 {
            byes.fetch_add(1, Ordering::SeqCst);
            return;
        }
        if frame.opcode != Opcode::EncodeReq as u16 {
            continue;
        }
        let req: EncodeRequest = operation::request_body(&frame);
        let resp = EncodeResponse {
            memory_id: tag,
            was_deduplicated: false,
            salience: 0.5,
            auto_edges_added: 0,
            lsn: 1,
            space_id: SERVER_AGENT,
            session_id: req.session_id,
            kind: MemoryKindWire::Semantic,
            created_at_unix_nanos: 1,
            edges_out_count: 0,
            embedding_model_fp: [0; 16],
            pending_stages: vec![],
            has_active_schema: true,
            trace: None,
        };
        operation::write_reply(&mut sock, &frame, Opcode::EncodeResp, &resp).await;
    }
}

fn request() -> EncodeRequest {
    EncodeRequest {
        speaker: None,
        act_as: None,
        text: "pooled".to_string(),
        session_id: 1,
        txn_id: None,
        occurred_at_unix_nanos: None,
        wait: WaitMode::Ack,
        allow_duplicates: false,
    }
}

#[tokio::test]
async fn pool_spreads_requests_across_all_members() {
    const SIZE: usize = 3;
    let listener = TcpListener::bind("127.0.0.1:0").await.expect("bind");
    let addr = listener.local_addr().expect("addr");

    // Accept SIZE connections, tagging each with its accept order.
    let server = tokio::spawn(async move {
        for tag in 0..SIZE as u128 {
            let (sock, _peer) = listener.accept().await.expect("accept");
            tokio::spawn(serve_member(sock, tag));
        }
    });

    let pool = Pool::connect(addr, SIZE, Auth::Token(b"test-token".to_vec()))
        .await
        .expect("pool connect");
    assert_eq!(pool.size(), SIZE);

    // Three round-robin encodes should touch three distinct sockets, so the
    // returned memory_ids (each the serving socket's tag) cover {0, 1, 2}.
    let mut seen = HashSet::new();
    for _ in 0..SIZE {
        let client = pool.get();
        let resp = client
            .encode(&request(), &brain_db_sdk::CallOptions::default())
            .await
            .expect("encode");
        seen.insert(resp.value.memory_id);
    }
    assert_eq!(
        seen,
        (0..SIZE as u128).collect::<HashSet<_>>(),
        "round-robin must spread across every pooled socket"
    );

    server.await.expect("server task");
}

#[tokio::test]
async fn pool_rejects_zero_size() {
    // 127.0.0.1:1 is never connected to — the size check fires before any I/O.
    // `Pool` isn't `Debug` (it holds a live connection), so match rather than
    // `expect_err`.
    let addr = "127.0.0.1:1".parse().expect("addr");
    match Pool::connect(addr, 0, Auth::Token(b"test-token".to_vec())).await {
        Err(brain_db_sdk::BrainError::Protocol(_)) => {}
        Err(other) => panic!("expected Protocol error, got {other:?}"),
        Ok(_) => panic!("zero size should be rejected"),
    }
}

#[tokio::test]
async fn get_healthy_replaces_a_member_the_server_closed() {
    let listener = TcpListener::bind("127.0.0.1:0").await.expect("bind");
    let addr = listener.local_addr().expect("addr");
    // First connection: handshake, then the "server restarts" (hangs up).
    // Second connection (the reconnect): serves normally, tagged 7.
    let server = tokio::spawn(async move {
        let (sock, _) = listener.accept().await.expect("accept 1");
        tokio::spawn(serve_member_until(
            sock,
            0,
            true,
            Arc::new(AtomicUsize::new(0)),
        ));
        let (sock, _) = listener.accept().await.expect("accept 2");
        tokio::spawn(serve_member(sock, 7));
    });

    let pool = Pool::connect(addr, 1, Auth::Token(b"test-token".to_vec()))
        .await
        .expect("pool connect");
    // Wait for the client's reader to observe the hang-up.
    for _ in 0..50 {
        if pool.get().is_closed() {
            break;
        }
        tokio::time::sleep(std::time::Duration::from_millis(10)).await;
    }
    assert!(
        pool.get().is_closed(),
        "the dropped member is detected as closed"
    );

    // `get()` alone would hand out the dead socket forever; `get_healthy()`
    // reconnects it in place, and later calls reuse the fresh one.
    let client = pool.get_healthy().await.expect("reconnect");
    assert!(!client.is_closed());
    let resp = client
        .encode(&request(), &brain_db_sdk::CallOptions::default())
        .await
        .expect("encode on fresh socket");
    assert_eq!(resp.value.memory_id, 7, "served by the reconnected socket");
    assert!(
        !pool.get().is_closed(),
        "the slot now holds the fresh connection"
    );

    server.await.expect("server task");
}

/// Serve `count` members on `listener`, counting BYE frames received.
async fn serve_counting(
    listener: TcpListener,
    count: usize,
    byes: Arc<AtomicUsize>,
) -> Vec<tokio::task::JoinHandle<()>> {
    let mut handles = Vec::new();
    for tag in 0..count as u128 {
        let (sock, _peer) = listener.accept().await.expect("accept");
        handles.push(tokio::spawn(serve_member_until(
            sock,
            tag,
            false,
            Arc::clone(&byes),
        )));
    }
    handles
}

#[tokio::test]
async fn close_sends_bye_to_every_member() {
    // Rust's pool had no `close` at all while Python's and TypeScript's both
    // did, so a Rust caller could only drop the pool — which closes each
    // socket with a TCP FIN and never tells the server the connection is
    // finished with. The server's connection accounting sees an abrupt
    // disappearance rather than a goodbye.
    const SIZE: usize = 3;
    let listener = TcpListener::bind("127.0.0.1:0").await.expect("bind");
    let addr = listener.local_addr().expect("addr");
    let byes = Arc::new(AtomicUsize::new(0));

    let server = tokio::spawn({
        let byes = Arc::clone(&byes);
        async move { serve_counting(listener, SIZE, byes).await }
    });

    let pool = Pool::connect(addr, SIZE, Auth::Token(b"test-token".to_vec()))
        .await
        .expect("pool connect");
    let handles = server.await.expect("server accept task");

    pool.close().await;

    // Joining each member's task is the synchronisation: the serve loop returns
    // the moment it reads BYE, so every handle completing means every BYE
    // landed. A sleep here would be the flaky version of the same assertion.
    for h in handles {
        h.await.expect("member task");
    }
    assert_eq!(
        byes.load(Ordering::SeqCst),
        SIZE,
        "every pooled member must receive a BYE"
    );
}

#[tokio::test]
async fn close_skips_a_member_that_is_still_borrowed() {
    // The documented limitation, asserted rather than left as prose.
    // `BrainClient::close` consumes the client, so the pool can only send BYE
    // for a member it solely owns. A clone handed out by `get` and still held
    // blocks that, and the socket closes when the borrow drops instead.
    //
    // Python and TypeScript have no such rule because their `close` needs no
    // ownership. Matching them would mean widening `BrainClient`'s API for the
    // pool alone, which is the worse trade — so the behaviour is pinned here
    // instead of papered over.
    let listener = TcpListener::bind("127.0.0.1:0").await.expect("bind");
    let addr = listener.local_addr().expect("addr");
    let byes = Arc::new(AtomicUsize::new(0));

    let server = tokio::spawn({
        let byes = Arc::clone(&byes);
        async move { serve_counting(listener, 1, byes).await }
    });

    let pool = Pool::connect(addr, 1, Auth::Token(b"test-token".to_vec()))
        .await
        .expect("pool connect");
    let handles = server.await.expect("server accept task");

    let borrowed = pool.get();
    pool.close().await;
    assert_eq!(
        byes.load(Ordering::SeqCst),
        0,
        "a borrowed member cannot be consumed, so it gets no BYE"
    );

    // Dropping the borrow closes the socket, which ends the serve loop — the
    // connection is released either way, just without the courtesy frame.
    drop(borrowed);
    for h in handles {
        h.await.expect("member task");
    }
    assert_eq!(
        byes.load(Ordering::SeqCst),
        0,
        "still no BYE after the drop"
    );
}
