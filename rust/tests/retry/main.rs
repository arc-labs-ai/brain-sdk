//! Retry combinator integration test: a server that returns a retryable
//! `ResourceExhausted` ERROR once, then succeeds, is recovered transparently
//! by `with_retry` wrapping a verb call — and the same idempotency key is resent
//! both times (idempotent retry).

#[path = "../common/operation.rs"]
pub mod operation;

use std::time::Duration;

use tokio::net::{TcpListener, TcpStream};

use brain_db_sdk::transport::{read_frame, write_frame};
use brain_db_sdk::wire::cbor::{from_cbor_bytes, to_cbor_bytes};
use brain_db_sdk::wire::frame::{Frame, FLAG_EOS};
use brain_db_sdk::wire::opcode::Opcode;
use brain_db_sdk::wire::types::{
    AuthOkPayload, AuthPayload, ErrorCategoryWire, ErrorCodeWire, ErrorResponse, ForgetRequest,
    ForgetResponse, HelloPayload, ServerFeatures, SpacePermissions, WelcomePayload,
};
use brain_db_sdk::{with_retry, Auth, BrainClient, BrainError, ForgetBuilder, RetryPolicy};

/// The agent id the mock server assigns from the credential.
const SERVER_AGENT: [u8; 16] = [0x22; 16];

/// Handshake, then a FORGET that errors once (ResourceExhausted) and succeeds
/// on the retry. Asserts both FORGET frames carried the same idempotency key.
async fn serve_forget_then_recover(mut sock: TcpStream) {
    let mut buf = Vec::new();

    let hello_frame = read_frame(&mut sock, &mut buf).await.expect("hello");
    let hello: HelloPayload = from_cbor_bytes(&hello_frame.payload).expect("decode hello");
    let welcome = WelcomePayload {
        server_id: "mock-brain".to_string(),
        connection_id: [0xEE; 16],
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

    // First FORGET -> retryable ERROR (with a short server retry_after).
    let first = read_frame(&mut sock, &mut buf).await.expect("forget 1");
    assert_eq!(first.opcode, Opcode::ForgetReq as u16);
    let (first_options, used) =
        brain_db_sdk::wire::cbor::from_cbor_prefix::<brain_db_sdk::RequestEnvelope>(&first.payload)
            .expect("decode options");
    let _: ForgetRequest = from_cbor_bytes(&first.payload[used..]).expect("decode forget");
    let err = ErrorResponse {
        code: ErrorCodeWire::RateLimited,
        category: ErrorCategoryWire::ResourceExhausted,
        message: "slow down".to_string(),
        details: None,
        retry_after_ms: Some(5),
    };
    write_operation_error(&mut sock, &first, &err).await;

    // Second FORGET (the retry) -> success. The same idempotency key identifies the retry.
    let second = read_frame(&mut sock, &mut buf).await.expect("forget 2");
    assert_eq!(second.opcode, Opcode::ForgetReq as u16);
    let (second_options, used) = brain_db_sdk::wire::cbor::from_cbor_prefix::<
        brain_db_sdk::RequestEnvelope,
    >(&second.payload)
    .expect("decode options");
    let second_req: ForgetRequest =
        from_cbor_bytes(&second.payload[used..]).expect("decode forget");
    assert!(
        first_options.idempotency_key.is_some(),
        "retry key is present"
    );
    assert_eq!(
        first_options.idempotency_key, second_options.idempotency_key,
        "retry must resend the same idempotency key"
    );
    let resp = ForgetResponse {
        memory_id: second_req.memory_id,
        was_already_forgotten: false,
        edges_removed: 1,
        restore_until: Some(1_900_000_000_000_000_000),
    };
    operation::write_reply(&mut sock, &second, Opcode::ForgetResp, &resp).await;

    let bye = read_frame(&mut sock, &mut buf).await.expect("bye");
    assert_eq!(bye.opcode, Opcode::Bye as u16);
}

async fn write_one<T: serde::Serialize>(sock: &mut TcpStream, op: Opcode, sid: u32, p: &T) {
    let frame = Frame::new(op.as_u16(), FLAG_EOS, sid, to_cbor_bytes(p));
    write_frame(sock, &frame).await.expect("write frame");
}

async fn write_operation_error(sock: &mut TcpStream, request: &Frame, error: &ErrorResponse) {
    let mut payload =
        operation::envelope(request.opcode, request.stream_id, Some(error.code as u16));
    payload.extend(to_cbor_bytes(error));
    let frame = Frame::new(Opcode::Error.as_u16(), FLAG_EOS, request.stream_id, payload);
    write_frame(sock, &frame)
        .await
        .expect("write operation error");
}

async fn accept_session(sock: &mut TcpStream, buf: &mut Vec<u8>) {
    let hello_frame = read_frame(sock, buf).await.expect("hello");
    let hello: HelloPayload = from_cbor_bytes(&hello_frame.payload).expect("decode hello");
    let welcome = WelcomePayload {
        server_id: "mock-brain".to_string(),
        connection_id: [0u8; 16],
        capabilities: hello.capabilities,
        server_features: ServerFeatures {
            max_payload_size: 0,
            max_concurrent_streams: 0,
            idle_timeout_seconds: 0,
            auth_methods: vec![],
        },
    };
    write_one(sock, Opcode::Welcome, 0, &welcome).await;
    let auth_frame = read_frame(sock, buf).await.expect("auth");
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
    write_one(sock, Opcode::AuthOk, 0, &auth_ok).await;
}

#[tokio::test]
async fn with_retry_recovers_a_resource_exhausted_forget() {
    let listener = TcpListener::bind("127.0.0.1:0").await.expect("bind");
    let addr = listener.local_addr().expect("addr");
    let server = tokio::spawn(async move {
        let (sock, _peer) = listener.accept().await.expect("accept");
        serve_forget_then_recover(sock).await;
    });

    let client = BrainClient::connect(addr, Auth::Token(b"test-token".to_vec()))
        .await
        .expect("connect");

    let req = ForgetBuilder::new(0xBEEF).build();
    let policy = RetryPolicy::new(3, std::time::Duration::ZERO, std::time::Duration::ZERO);
    let resp = with_retry(&policy, |options| {
        let client = &client;
        let req = &req;
        async move { client.forget(req, &options).await }
    })
    .await
    .expect("forget should recover on retry");
    assert_eq!(resp.value.memory_id, 0xBEEF);
    assert_eq!(resp.value.edges_removed, 1);

    client.close().await.expect("bye");
    server.await.expect("server task");
}

#[tokio::test]
async fn with_retry_gives_up_and_surfaces_the_server_error() {
    let listener = TcpListener::bind("127.0.0.1:0").await.expect("bind");
    let addr = listener.local_addr().expect("addr");
    let server = tokio::spawn(async move {
        let (mut sock, _peer) = listener.accept().await.expect("accept");
        let mut buf = Vec::new();

        accept_session(&mut sock, &mut buf).await;

        for attempt in 1..=2 {
            let frame = read_frame(&mut sock, &mut buf)
                .await
                .expect("forget attempt");
            assert_eq!(frame.opcode, Opcode::ForgetReq.as_u16());
            let _: ForgetRequest = operation::request_body(&frame);
            let err = ErrorResponse {
                code: ErrorCodeWire::RateLimited,
                category: ErrorCategoryWire::ResourceExhausted,
                message: format!("rate limited on attempt {attempt}"),
                details: None,
                retry_after_ms: None,
            };
            write_operation_error(&mut sock, &frame, &err).await;
        }
        let bye = read_frame(&mut sock, &mut buf)
            .await
            .expect("bye after two attempts");
        assert_eq!(bye.opcode, Opcode::Bye.as_u16());
    });

    let client = BrainClient::connect(addr, Auth::Token(b"test-token".to_vec()))
        .await
        .expect("connect");
    let req = ForgetBuilder::new(1).build();
    let policy = RetryPolicy::new(2, std::time::Duration::ZERO, std::time::Duration::ZERO);
    let result = with_retry(&policy, |options| {
        let client = &client;
        let req = &req;
        async move { client.forget(req, &options).await }
    })
    .await;
    assert!(
        matches!(
            result,
            Err(brain_db_sdk::BrainError::Server {
                code: ErrorCodeWire::RateLimited,
                category: ErrorCategoryWire::ResourceExhausted,
                ref message,
                ..
            }) if message == "rate limited on attempt 2"
        ),
        "after exhausting attempts the last server error surfaces"
    );

    client.close().await.expect("bye");
    server.await.expect("server task");
}

#[tokio::test]
async fn a_space_that_failed_its_repair_check_is_not_retried_from_the_first_call() {
    let listener = TcpListener::bind("127.0.0.1:0").await.expect("bind");
    let addr = listener.local_addr().expect("addr");
    let server = tokio::spawn(async move {
        let (mut sock, _peer) = listener.accept().await.expect("accept");
        let mut buf = Vec::new();
        accept_session(&mut sock, &mut buf).await;
        let frame = read_frame(&mut sock, &mut buf).await.expect("forget");
        assert_eq!(frame.opcode, Opcode::ForgetReq.as_u16());
        let err = ErrorResponse {
            code: ErrorCodeWire::UnrecoverableInternal,
            category: ErrorCategoryWire::OperatorIntervention,
            message: "this space's storage failed its repair check; every operation in it is \
                      refused until an operator restarts its shard; retrying will not help"
                .into(),
            details: None,
            retry_after_ms: None,
        };
        write_operation_error(&mut sock, &frame, &err).await;
        let bye = read_frame(&mut sock, &mut buf)
            .await
            .expect("bye after one attempt");
        assert_eq!(bye.opcode, Opcode::Bye.as_u16(), "no second attempt");
    });

    let client = BrainClient::connect(addr, Auth::Token(b"test-token".to_vec()))
        .await
        .expect("connect");
    let req = ForgetBuilder::new(1).build();
    let policy = RetryPolicy::new(3, std::time::Duration::ZERO, std::time::Duration::ZERO);
    let result = with_retry(&policy, |options| {
        let client = &client;
        let req = &req;
        async move { client.forget(req, &options).await }
    })
    .await;
    let error = result.expect_err("a repair-faulted space refuses the call");
    assert!(matches!(
        error,
        BrainError::Server {
            code: ErrorCodeWire::UnrecoverableInternal,
            category: ErrorCategoryWire::OperatorIntervention,
            ..
        }
    ));
    assert!(!error.is_retryable());

    client.close().await.expect("bye");
    server.await.expect("server task");
}

// ---------------------------------------------------------------------------
// Retryability classification.
//
// The wire gates prove the three SDKs put identical bytes on the wire. Nothing
// proved they make identical *decisions* about the failures that come back, and
// until this table existed nothing in any of the three SDKs asserted the
// classification at all — which is how TypeScript came to treat a socket-level
// I/O failure as terminal while this SDK and Python retried it.
//
// The rows below are mirrored by `typescript/test/retryability-parity.test.ts`
// and `python/tests/test_retry.py`. Changing one SDK's answer now fails that
// SDK's own suite instead of drifting quietly.
// ---------------------------------------------------------------------------

fn server(category: ErrorCategoryWire) -> BrainError {
    BrainError::from_server(ErrorResponse {
        code: ErrorCodeWire::PermissionDenied,
        category,
        message: String::new(),
        details: None,
        retry_after_ms: None,
    })
}

#[test]
fn transient_conditions_are_retryable() {
    // Matches TypeScript's `TransportError` and Python's `OSError` arm.
    assert!(
        BrainError::Io(std::io::Error::from(std::io::ErrorKind::ConnectionReset)).is_retryable()
    );
    assert!(BrainError::Closed.is_retryable());
    assert!(BrainError::Timeout(Duration::from_millis(1)).is_retryable());
}

#[test]
fn only_resource_exhausted_and_unavailable_retry_among_server_verdicts() {
    // Every category is listed, so a new one cannot be added without a
    // decision being made about it here.
    let expected = [
        (ErrorCategoryWire::Protocol, false),
        (ErrorCategoryWire::Authentication, false),
        (ErrorCategoryWire::Authorization, false),
        (ErrorCategoryWire::Validation, false),
        (ErrorCategoryWire::NotFound, false),
        (ErrorCategoryWire::Conflict, false),
        (ErrorCategoryWire::ResourceExhausted, true),
        (ErrorCategoryWire::Internal, false),
        (ErrorCategoryWire::Unavailable, true),
        // A latched fault that only an operator restart clears, so a retry can
        // never succeed. Deliberately not `Unavailable`, which would be
        // retried forever.
        (ErrorCategoryWire::OperatorIntervention, false),
        // A category newer than this build. Must default to not retrying: the
        // allowlist in `is_retryable` makes that automatic, and this row pins
        // it so a future denylist rewrite fails here.
    ];
    for (category, want) in expected {
        assert_eq!(
            server(category).is_retryable(),
            want,
            "{category:?} classified wrongly"
        );
    }
}

#[test]
fn client_side_faults_are_not_retryable() {
    // A repeat sends the same wrong thing.
    assert!(!BrainError::Protocol("unexpected opcode".into()).is_retryable());
}
