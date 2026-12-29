use super::*;
use crate::confidential_transport::INSECURE_TRANSPORT_MESSAGE;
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

async fn mock_handshake(stream: &mut (impl AsyncRead + AsyncWrite + Unpin), buf: &mut Vec<u8>) {
    let hello = read_frame(stream, buf).await.expect("HELLO");
    assert_eq!(hello.opcode, Opcode::Hello.as_u16());
    let hello: HelloPayload = from_cbor_bytes(&hello.payload).expect("decode HELLO");
    reply(
        stream,
        Opcode::Welcome,
        0,
        &WelcomePayload {
            server_id: "mock".into(),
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

    let auth = read_frame(stream, buf).await.expect("AUTH");
    assert_eq!(auth.opcode, Opcode::Auth.as_u16());
    reply(
        stream,
        Opcode::AuthOk,
        0,
        &AuthOkPayload {
            space_id: [0; 16],
            space_name: None,
            bound_shard_id: 0,
            permissions: SpacePermissions::from_bits(0),
            namespace: "test".into(),
            server_time_unix_nanos: 0,
        },
    )
    .await;
}

async fn serve(mut stream: impl AsyncRead + AsyncWrite + Unpin, allows_keys: bool) {
    let mut buf = Vec::new();
    mock_handshake(&mut stream, &mut buf).await;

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
                    .expect("registration carries a key")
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
                api_key: Some(KEY.into()),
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

#[tokio::test]
async fn envelope_receipt() {
    use crate::wire::envelope::{ReceiptOutcome, ResponseEnvelope, ServerRequestId};

    const KEY: [u8; 16] = [7; 16];
    const SUCCESS_ID: ServerRequestId = ServerRequestId(0x5eed_0001_0003_0000_0000_0000_0000_002a);
    const ERROR_ID: ServerRequestId = ServerRequestId(SUCCESS_ID.0 + 1);

    #[cfg(feature = "otel")]
    let _span = {
        use opentelemetry::trace::{
            SpanContext, SpanId, TraceContextExt, TraceFlags, TraceId, TraceState,
        };
        opentelemetry::Context::new()
            .with_remote_span_context(SpanContext::new(
                TraceId::from_bytes([0x11; 16]),
                SpanId::from_bytes([0x22; 8]),
                TraceFlags::SAMPLED,
                false,
                TraceState::from_key_value([("vendor", "sample")]).unwrap(),
            ))
            .attach()
    };

    // A corpus response is its own envelope followed by the body this test
    // re-envelopes.
    let body_of = |payload: &'static [u8]| ResponseEnvelope::decode_prefix(payload).unwrap().1;
    let (stream, mut peer) = tokio::io::duplex(4096);
    let serve = async {
        let mut buf = Vec::new();
        mock_handshake(&mut peer, &mut buf).await;
        for (id, opcode, body, outcome) in [
            (
                SUCCESS_ID,
                Opcode::EncodeResp,
                body_of(include_bytes!(
                    "../../../conformance/corpus/resp_encode.bin"
                )),
                serde_json::json!({"kind": "ok"}),
            ),
            (
                ERROR_ID,
                Opcode::Error,
                body_of(include_bytes!(
                    "../../../conformance/corpus/resp_error_act_as_denied.bin"
                )),
                serde_json::json!({"kind": "refused", "code": 51}),
            ),
        ] {
            let request = read_frame(&mut peer, &mut buf).await.unwrap();
            assert_eq!(request.opcode, Opcode::EncodeReq.as_u16());
            let (options, _) = from_cbor_prefix::<crate::CallOptions>(&request.payload).unwrap();
            assert_eq!(options.idempotency_key, Some(KEY));
            #[cfg(feature = "otel")]
            {
                let trace = options.trace_context.unwrap();
                assert_eq!(
                    &trace.traceparent,
                    b"00-11111111111111111111111111111111-2222222222222222-01"
                );
                assert_eq!(trace.tracestate.as_deref(), Some("vendor=sample"));
            }
            #[cfg(not(feature = "otel"))]
            assert!(options.trace_context.is_none());

            let envelope: ResponseEnvelope = serde_json::from_value(serde_json::json!({
                "server_request_id": id,
                "trace_id": "11111111111111111111111111111111",
                "receipt": {
                    "op": request.opcode,
                    "server_request_id": id,
                    "replayed": false,
                    "stages_us": {"apply": 3},
                    "total_us": 7,
                    "outcome": outcome
                }
            }))
            .unwrap();
            let mut payload = to_cbor_bytes(&envelope);
            payload.extend_from_slice(body);
            write_frame(
                &mut peer,
                &Frame::new(opcode.as_u16(), FLAG_EOS, request.stream_id, payload),
            )
            .await
            .unwrap();
        }
        assert_eq!(
            read_frame(&mut peer, &mut buf).await.unwrap().opcode,
            Opcode::Bye.as_u16()
        );
    };
    let call = async {
        let client = BrainClient::handshake_over(
            BrainStream::Mock {
                stream,
                peer: std::net::Ipv4Addr::LOCALHOST.into(),
                tls: false,
            },
            ClientConfig::new(Auth::Token(b"test".to_vec())),
        )
        .await
        .unwrap();
        let request = crate::EncodeBuilder::new("example").build();
        let options = crate::CallOptions {
            idempotency_key: Some(KEY),
            ..Default::default()
        };
        let result = client.encode(&request, &options).await.unwrap();
        assert_eq!(result.server_request_id, SUCCESS_ID);
        assert_eq!(result.receipt.server_request_id, SUCCESS_ID);
        assert_eq!(result.receipt.op, Opcode::EncodeReq.as_u16());
        assert_eq!(result.receipt.outcome, ReceiptOutcome::Ok);
        assert_eq!(result.receipt.total_us, 7);
        assert_eq!(result.receipt.stages_us.get(&8), Some(&3));
        assert_eq!(result.receipt.memories_read, None);
        assert_eq!(result.trace_id, Some([0x11; 16]));

        let error = client.encode(&request, &options).await.unwrap_err();
        assert!(error.is_act_as_denied());
        assert_eq!(error.server_request_id(), Some(ERROR_ID));
        let receipt = error.receipt().unwrap();
        assert_eq!(receipt.server_request_id, ERROR_ID);
        assert_eq!(receipt.outcome, ReceiptOutcome::Refused { code: 51 });
        assert_eq!(receipt.total_us, 7);
        client.close().await.unwrap();
    };
    tokio::join!(serve, call);
}
