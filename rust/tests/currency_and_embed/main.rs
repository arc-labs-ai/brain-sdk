//! The operations that move a claim's currency, and the tenant's embedding
//! key, driven through a real `BrainClient` against an in-process mock server.
//!
//! The corpus pins the *bytes* of the three currency-moving payloads, and the
//! drift gate pins their *names*. Neither reaches the client: a verb wired to
//! the wrong opcode, or decoding its reply as the wrong type, passes both and
//! fails the first caller. brain-edge calls these six methods, so the wiring is
//! what it actually depends on.
//!
//! The embedding-credential trio has no corpus vector upstream yet, which makes
//! this its only coverage.

use tokio::net::{TcpListener, TcpStream};

use brain_db_sdk::transport::{read_frame, write_frame};
use brain_db_sdk::wire::cbor::{from_cbor_bytes, to_cbor_bytes};
use brain_db_sdk::wire::frame::{Frame, FLAG_EOS};
use brain_db_sdk::wire::opcode::Opcode;
use brain_db_sdk::wire::types::{
    AuthOkPayload, AuthPayload, EmbedCredentialDeleteRequest, EmbedCredentialDeleteResponse,
    EmbedCredentialGetRequest, EmbedCredentialGetResponse, EmbedCredentialPutRequest,
    EmbedCredentialPutResponse, EmbedCredentialView, HelloPayload, ServerFeatures,
    SpacePermissions, StatementResolveConflictRequest, StatementResolveConflictResponse,
    StatementRetierRequest, StatementRetierResponse, StatementVoidRequest, StatementVoidResponse,
    VerifyOutcome, WelcomePayload,
};
use brain_db_sdk::{Auth, BrainClient};

const SERVER_AGENT: [u8; 16] = [0x22; 16];
const SURVIVOR_ID: [u8; 16] = [0x31; 16];
const VOIDED_ID: [u8; 16] = [0x32; 16];
const RETIERED_ID: [u8; 16] = [0x33; 16];
const REQUEST_ID: [u8; 16] = [0x44; 16];

async fn write_one<T: serde::Serialize>(sock: &mut TcpStream, op: Opcode, sid: u32, p: &T) {
    let frame = Frame::new(op.as_u16(), FLAG_EOS, sid, to_cbor_bytes(p));
    write_frame(sock, &frame).await.expect("write frame");
}

async fn handshake(sock: &mut TcpStream, buf: &mut Vec<u8>) {
    let hello_frame = read_frame(sock, buf).await.expect("hello");
    let hello: HelloPayload = from_cbor_bytes(&hello_frame.payload).expect("decode hello");
    let welcome = WelcomePayload {
        server_id: "mock-brain".to_string(),
        chosen_version: 1,
        connection_id: [0xAB; 16],
        capabilities: hello.capabilities,
        server_features: ServerFeatures {
            max_payload_size: 1 << 20,
            max_concurrent_streams: 64,
            idle_timeout_seconds: 300,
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
            can_encode: true,
            can_recall: true,
            can_plan: true,
            can_reason: true,
            can_forget: true,
            can_admin: false,
            can_act_as: false,
            // The bit the three currency-moving verbs need. It is never
            // sufficient on its own — the engine also takes the acting
            // identity's tier against the contest — which is why this
            // connection-level boolean cannot be read as "may close any
            // contest".
            can_resolve: true,
        },
        namespace: String::new(),
        server_time_unix_nanos: 1,
    };
    write_one(sock, Opcode::AuthOk, 0, &auth_ok).await;
}

async fn serve(mut sock: TcpStream) {
    let mut buf = Vec::new();
    handshake(&mut sock, &mut buf).await;

    // STATEMENT_RESOLVE_CONFLICT: the survivor displaces the rest of the cell.
    let f = read_frame(&mut sock, &mut buf).await.expect("resolve");
    assert_eq!(f.opcode, Opcode::StatementResolveConflictReq as u16);
    let req: StatementResolveConflictRequest = from_cbor_bytes(&f.payload).expect("decode resolve");
    assert_eq!(req.survivor_statement_id, SURVIVOR_ID);
    assert_eq!(req.reason_message, "the lease was renewed");
    write_one(
        &mut sock,
        Opcode::StatementResolveConflictResp,
        f.stream_id,
        &StatementResolveConflictResponse {
            resolved_at_unix_nanos: 1_700_000_000_000_000_000,
            superseded_count: 2,
        },
    )
    .await;

    // STATEMENT_VOID: the interval is excluded, and the rows it truncated get
    // their `valid_to` back.
    let f = read_frame(&mut sock, &mut buf).await.expect("void");
    assert_eq!(f.opcode, Opcode::StatementVoidReq as u16);
    let req: StatementVoidRequest = from_cbor_bytes(&f.payload).expect("decode void");
    assert_eq!(req.statement_id, VOIDED_ID);
    write_one(
        &mut sock,
        Opcode::StatementVoidResp,
        f.stream_id,
        &StatementVoidResponse {
            voided_at_unix_nanos: 1_700_000_000_000_000_001,
            reverted_valid_to_count: 1,
        },
    )
    .await;

    // STATEMENT_RETIER: the reply names the tier the row carried before.
    let f = read_frame(&mut sock, &mut buf).await.expect("retier");
    assert_eq!(f.opcode, Opcode::StatementRetierReq as u16);
    let req: StatementRetierRequest = from_cbor_bytes(&f.payload).expect("decode retier");
    assert_eq!(req.statement_id, RETIERED_ID);
    assert_eq!(req.new_tier, 1, "lowering Asserted to Observed");
    write_one(
        &mut sock,
        Opcode::StatementRetierResp,
        f.stream_id,
        &StatementRetierResponse {
            retiered_at_unix_nanos: 1_700_000_000_000_000_002,
            previous_tier: 2,
        },
    )
    .await;

    // EMBED_CREDENTIAL_PUT: the request names a provider and nothing else.
    let f = read_frame(&mut sock, &mut buf).await.expect("embed put");
    assert_eq!(f.opcode, Opcode::EmbedCredentialPutReq as u16);
    let req: EmbedCredentialPutRequest = from_cbor_bytes(&f.payload).expect("decode embed put");
    assert_eq!(req.provider, "house-openai");
    assert_eq!(req.api_key, "sk-tenant-key-0000");
    write_one(
        &mut sock,
        Opcode::EmbedCredentialPutResp,
        f.stream_id,
        &EmbedCredentialPutResponse {
            provider: "house-openai".to_string(),
            model: "text-embedding-3-small".to_string(),
            vector_space: "oai-3-small-1536".to_string(),
            fingerprint: "…0000".to_string(),
            created_at_unix_nanos: 1_700_000_000_000_000_003,
            replaced: false,
            probe: VerifyOutcome::Ok,
        },
    )
    .await;

    // EMBED_CREDENTIAL_GET: a credential resolved off the namespace base.
    let f = read_frame(&mut sock, &mut buf).await.expect("embed get");
    assert_eq!(f.opcode, Opcode::EmbedCredentialGetReq as u16);
    let _req: EmbedCredentialGetRequest = from_cbor_bytes(&f.payload).expect("decode embed get");
    write_one(
        &mut sock,
        Opcode::EmbedCredentialGetResp,
        f.stream_id,
        &EmbedCredentialGetResponse {
            credential: Some(EmbedCredentialView {
                provider: "house-openai".to_string(),
                model: "text-embedding-3-small".to_string(),
                vector_space: "oai-3-small-1536".to_string(),
                fingerprint: "…0000".to_string(),
                created_at_unix_nanos: 1_700_000_000_000_000_003,
                inherited: true,
            }),
        },
    )
    .await;

    // EMBED_CREDENTIAL_DELETE: nothing was installed at this scope.
    let f = read_frame(&mut sock, &mut buf).await.expect("embed delete");
    assert_eq!(f.opcode, Opcode::EmbedCredentialDeleteReq as u16);
    let _req: EmbedCredentialDeleteRequest =
        from_cbor_bytes(&f.payload).expect("decode embed delete");
    write_one(
        &mut sock,
        Opcode::EmbedCredentialDeleteResp,
        f.stream_id,
        &EmbedCredentialDeleteResponse { existed: false },
    )
    .await;

    let bye = read_frame(&mut sock, &mut buf).await.expect("bye");
    assert_eq!(bye.opcode, Opcode::Bye as u16);
}

#[tokio::test]
async fn currency_and_embedding_verbs_over_connection() {
    let listener = TcpListener::bind("127.0.0.1:0").await.expect("bind");
    let addr = listener.local_addr().expect("addr");
    let server = tokio::spawn(async move {
        let (sock, _peer) = listener.accept().await.expect("accept");
        serve(sock).await;
    });

    let client = BrainClient::connect(addr, Auth::Token(b"test-token".to_vec()))
        .await
        .expect("connect");

    assert!(
        client.connection().permissions.can_resolve,
        "the RESOLVE bit decodes off AUTH_OK"
    );

    let resolved = client
        .resolve_statement_conflict(
            &StatementResolveConflictRequest {
                survivor_statement_id: SURVIVOR_ID,
                reason_message: "the lease was renewed".to_string(),
                act_as: None,
            },
            &brain_db_sdk::CallOptions {
                idempotency_key: Some(REQUEST_ID),
                ..Default::default()
            },
        )
        .await
        .expect("resolve_statement_conflict");
    assert_eq!(
        resolved.value.superseded_count, 2,
        "the survivor displaced the other two claims in the cell"
    );

    let voided = client
        .void_statement(
            &StatementVoidRequest {
                statement_id: VOIDED_ID,
                reason_message: "the contract was never signed".to_string(),
                act_as: None,
            },
            &brain_db_sdk::CallOptions {
                idempotency_key: Some(REQUEST_ID),
                ..Default::default()
            },
        )
        .await
        .expect("void_statement");
    assert_eq!(
        voided.value.reverted_valid_to_count, 1,
        "the claim the voided one beat got its interval back"
    );

    let retiered = client
        .retier_statement(
            &StatementRetierRequest {
                statement_id: RETIERED_ID,
                new_tier: 1,
                reason_message: "downgraded: the source was a draft".to_string(),
                act_as: None,
            },
            &brain_db_sdk::CallOptions {
                idempotency_key: Some(REQUEST_ID),
                ..Default::default()
            },
        )
        .await
        .expect("retier_statement");
    assert_eq!(
        retiered.value.previous_tier, 2,
        "the reply names the tier the row carried before the change"
    );

    let put = client
        .put_embed_credential(
            &EmbedCredentialPutRequest {
                provider: "house-openai".to_string(),
                api_key: "sk-tenant-key-0000".to_string(),
                act_as: None,
            },
            &brain_db_sdk::CallOptions {
                idempotency_key: Some(REQUEST_ID),
                ..Default::default()
            },
        )
        .await
        .expect("put_embed_credential");
    assert!(
        !put.value.replaced,
        "a first registration is not a rotation"
    );
    assert_eq!(put.value.probe, VerifyOutcome::Ok);
    assert_eq!(put.value.vector_space, "oai-3-small-1536");

    let got = client
        .get_embed_credential(
            &EmbedCredentialGetRequest { act_as: None },
            &brain_db_sdk::CallOptions::default(),
        )
        .await
        .expect("get_embed_credential");
    let view = got.value.credential.expect("a credential resolves");
    assert!(
        view.inherited,
        "this one came from the namespace base, not the caller's own space"
    );
    assert_eq!(view.fingerprint, "…0000");

    let deleted = client
        .delete_embed_credential(
            &EmbedCredentialDeleteRequest { act_as: None },
            &brain_db_sdk::CallOptions {
                idempotency_key: Some(REQUEST_ID),
                ..Default::default()
            },
        )
        .await
        .expect("delete_embed_credential");
    assert!(
        !deleted.value.existed,
        "revoking nothing reports it rather than reporting success"
    );

    client.close().await.expect("close");
    server.await.expect("server task");
}

/// The redacting `Debug` is the only thing between a request log and a live
/// embedding key, and it is hand-written rather than derived — so it is the
/// kind of thing a later refactor silently replaces.
#[test]
fn an_embed_put_requests_debug_redacts_the_key() {
    let req = EmbedCredentialPutRequest {
        provider: "house-openai".to_string(),
        api_key: "sk-must-not-appear".to_string(),
        act_as: None,
    };
    let rendered = format!("{req:?}");
    assert!(!rendered.contains("sk-must-not-appear"), "{rendered}");
    assert!(rendered.contains("[redacted]"), "{rendered}");
    assert!(rendered.contains("house-openai"), "{rendered}");
}
