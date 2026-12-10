use super::*;
use crate::error::INSECURE_TRANSPORT_MESSAGE;
use crate::transport::{read_frame, write_frame};
use crate::wire::cbor::from_cbor_prefix;
use crate::wire::frame::{Frame, FLAG_EOS};
use crate::wire::types::{
    AuthOkPayload, ErrorCategoryWire, ErrorCodeWire, ErrorResponse, WelcomePayload,
};
use tokio::io::{AsyncRead, AsyncWrite};

const KEY: &str = "sk-test-provider-key";

async fn reply(
    stream: &mut (impl AsyncWrite + Unpin),
    opcode: Opcode,
    stream_id: u32,
    body: &impl serde::Serialize,
) {
    let frame = Frame::new(opcode.as_u16(), FLAG_EOS, stream_id, to_cbor_bytes(body));
    write_frame(stream, &frame).await.expect("write reply");
}

async fn serve(mut stream: impl AsyncRead + AsyncWrite + Unpin, allows_keys: bool) {
    let mut buf = Vec::new();
    let hello = read_frame(&mut stream, &mut buf).await.expect("HELLO");
    assert_eq!(hello.opcode, Opcode::Hello.as_u16());
    let hello: HelloPayload = from_cbor_bytes(&hello.payload).expect("decode HELLO");
    reply(
        &mut stream,
        Opcode::Welcome,
        0,
        &WelcomePayload {
            server_id: "mock".into(),
            chosen_version: 1,
            connection_id: [0; 16],
            capabilities: hello.capabilities,
            server_features: ServerFeatures {
                max_payload_size: 0,
                max_concurrent_streams: 0,
                idle_timeout_seconds: 0,
                auth_methods: vec![],
            },
        },
    )
    .await;

    let auth = read_frame(&mut stream, &mut buf).await.expect("AUTH");
    assert_eq!(auth.opcode, Opcode::Auth.as_u16());
    reply(
        &mut stream,
        Opcode::AuthOk,
        0,
        &AuthOkPayload {
            space_id: [0; 16],
            bound_shard_id: 0,
            permissions: SpacePermissions::from_bits(0),
            namespace: "test".into(),
            server_time_unix_nanos: 0,
        },
    )
    .await;

    if allows_keys {
        for opcode in [Opcode::LlmCredentialPutReq, Opcode::EmbedCredentialPutReq] {
            let request = read_frame(&mut stream, &mut buf)
                .await
                .expect("credential request");
            assert_eq!(request.opcode, opcode.as_u16());
            let (options, consumed) = from_cbor_prefix::<ciborium::value::Value>(&request.payload)
                .expect("request envelope");
            assert_eq!(
                options,
                ciborium::value::Value::Map(vec![(
                    ciborium::value::Value::Text("idempotency_key".into()),
                    ciborium::value::Value::Bytes(vec![
                        u8::from(
                            opcode == Opcode::EmbedCredentialPutReq
                        );
                        16
                    ]),
                )])
            );
            let body = &request.payload[consumed..];
            let key = if opcode == Opcode::LlmCredentialPutReq {
                from_cbor_bytes::<LlmCredentialPutRequest>(body)
                    .expect("LLM credential request")
                    .api_key
            } else {
                from_cbor_bytes::<EmbedCredentialPutRequest>(body)
                    .expect("embed credential request")
                    .api_key
            };
            assert_eq!(key, KEY);
            let envelope: crate::wire::envelope::ResponseEnvelope =
                serde_json::from_value(serde_json::json!({
                    "server_request_id": "09090909090909090909090909090909",
                    "receipt": {
                        "op": opcode.as_u16(),
                        "server_request_id": "09090909090909090909090909090909",
                        "replayed": false,
                        "stages_us": {},
                        "total_us": 1,
                        "outcome": {"kind": "refused", "code": ErrorCodeWire::ActAsDenied as u16}
                    }
                }))
                .expect("response envelope fixture");
            let mut payload = to_cbor_bytes(&envelope);
            payload.extend(to_cbor_bytes(&ErrorResponse {
                code: ErrorCodeWire::ActAsDenied,
                category: ErrorCategoryWire::Authorization,
                message: "mock refusal".into(),
                details: None,
                retry_after_ms: None,
            }));
            write_frame(
                &mut stream,
                &Frame::new(Opcode::Error.as_u16(), FLAG_EOS, request.stream_id, payload),
            )
            .await
            .expect("write refusal");
        }
    }

    // In the insecure case BYE must follow AUTH with no credential bytes in
    // between. The real frame decoder checks even a partial unexpected write.
    let bye = read_frame(&mut stream, &mut buf).await.expect("BYE");
    assert_eq!(bye.opcode, Opcode::Bye.as_u16());
    assert_eq!(buf, [] as [u8; 0]);
}

async fn check_calls(client: BrainClient, allows_keys: bool) {
    let llm = client
        .put_llm_credential(
            &LlmCredentialPutRequest {
                kind: "openai".into(),
                provider: "test".into(),
                base_url: "https://provider.example".into(),
                model: "test".into(),
                api_key: KEY.into(),
                act_as: None,
            },
            &crate::CallOptions {
                idempotency_key: Some([0; 16]),
                ..Default::default()
            },
        )
        .await
        .expect_err("mock refusal or client-side refusal");
    let embed = client
        .put_embed_credential(
            &EmbedCredentialPutRequest {
                provider: "test".into(),
                api_key: KEY.into(),
                act_as: None,
            },
            &crate::CallOptions {
                idempotency_key: Some([1; 16]),
                ..Default::default()
            },
        )
        .await
        .expect_err("mock refusal or client-side refusal");
    for error in [llm, embed] {
        if allows_keys {
            assert!(error.is_act_as_denied(), "{error}");
        } else {
            assert!(matches!(error, BrainError::InsecureTransport), "{error}");
            assert_eq!(error.to_string(), INSECURE_TRANSPORT_MESSAGE);
            assert!(!error.is_retryable());
        }
    }
    client.close().await.expect("close");
}

async fn check_transport(peer: &str, tls: bool, allows_keys: bool) {
    let (stream, server) = tokio::io::duplex(4096);
    let server = tokio::spawn(serve(server, allows_keys));
    let stream = BrainStream::Mock {
        stream,
        peer: peer.parse().expect("mock peer IP"),
        tls,
    };
    let config = ClientConfig::new(Auth::Token(b"test".to_vec()));
    let client = BrainClient::handshake_over(stream, config).await.unwrap();
    check_calls(client, allows_keys).await;
    server.await.unwrap();
}

#[tokio::test]
async fn non_loopback_plaintext_refuses_both_calls_without_writing() {
    for peer in ["192.0.2.1", "::ffff:192.0.2.1"] {
        check_transport(peer, false, false).await;
    }
}

#[tokio::test]
async fn loopback_plaintext_sends_both_calls() {
    for peer in ["127.0.0.1", "127.253.12.97", "::1", "::ffff:127.2.3.4"] {
        check_transport(peer, false, true).await;
    }
}

#[tokio::test]
async fn tls_to_non_loopback_sends_both_calls() {
    check_transport("192.0.2.1", true, true).await;
}
