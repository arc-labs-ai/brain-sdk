use super::*;
use crate::transport::{read_frame, write_frame};
use crate::wire::cbor::from_cbor_prefix;
use crate::wire::frame::{Frame, FLAG_EOS};
use crate::wire::types::{
    AdminApproveMergeRequest, AdminApproveMergeResponse, AdminListMergeProposalsRequest,
    AdminListMergeProposalsResponse, AdminListPendingContradictionsRequest,
    AdminListPendingContradictionsResponse, AdminRejectMergeRequest, AdminRejectMergeResponse,
    AuthOkPayload, ContradictionAuditView, ErrorCategoryWire, ErrorCodeWire, ErrorResponse,
    MergeProposalView, WelcomePayload,
};
use ciborium::value::Value;
use tokio::net::TcpListener;

fn map(fields: Vec<(&str, Value)>) -> Value {
    Value::Map(
        fields
            .into_iter()
            .map(|(key, value)| (Value::Text(key.into()), value))
            .collect(),
    )
}

fn id(byte: u8) -> Value {
    Value::Bytes(vec![byte; 16])
}

#[allow(clippy::needless_pass_by_value)]
fn bytes(value: Value) -> Vec<u8> {
    let mut out = Vec::new();
    ciborium::into_writer(&value, &mut out).expect("fixture bytes");
    out
}

#[allow(clippy::needless_pass_by_value)]
fn assert_fixture<T>(expected: T, engine_fields: Vec<(&str, Value)>)
where
    T: serde::Serialize + serde::de::DeserializeOwned + std::fmt::Debug + PartialEq,
{
    let fixture = bytes(map(engine_fields));
    let decoded: T = from_cbor_bytes(&fixture).expect("decode engine field layout");
    assert_eq!(decoded, expected);
    assert_eq!(to_cbor_bytes(&expected), fixture);
    let round_trip: T = from_cbor_bytes(&to_cbor_bytes(&expected)).expect("round trip");
    assert_eq!(round_trip, expected);
}

#[test]
fn list_request_round_trip() {
    assert_fixture(
        AdminListMergeProposalsRequest { limit: 37 },
        vec![("limit", 37.into())],
    );
}

#[test]
fn pending_contradictions_request_round_trip() {
    for limit in [0, 37, u32::MAX] {
        assert_fixture(
            AdminListPendingContradictionsRequest { limit },
            vec![("limit", limit.into())],
        );
    }
}

fn contradiction() -> ContradictionAuditView {
    ContradictionAuditView {
        audit_id: [6; 16],
        subject_id: [7; 16],
        predicate_id: 513,
        contradicting_statement_ids: vec![[8; 16], [9; 16]],
        detected_at_unix_nanos: 1_800_000_000_000_000_123,
        outcome: 0,
    }
}

fn contradiction_engine_fields() -> Vec<(&'static str, Value)> {
    vec![
        ("audit_id", id(6)),
        ("subject_id", id(7)),
        ("predicate_id", 513.into()),
        (
            "contradicting_statement_ids",
            Value::Array(vec![id(8), id(9)]),
        ),
        (
            "detected_at_unix_nanos",
            1_800_000_000_000_000_123u64.into(),
        ),
        ("outcome", 0.into()),
    ]
}

fn pending_contradictions_response_bytes() -> Vec<u8> {
    bytes(map(vec![(
        "contradictions",
        Value::Array(vec![map(contradiction_engine_fields())]),
    )]))
}

#[test]
fn pending_contradictions_response_matches_engine_fields() {
    let fixture = pending_contradictions_response_bytes();
    let expected = AdminListPendingContradictionsResponse {
        contradictions: vec![contradiction()],
    };
    assert_eq!(
        from_cbor_bytes::<AdminListPendingContradictionsResponse>(&fixture).unwrap(),
        expected
    );
    assert_eq!(to_cbor_bytes(&expected), fixture);

    let empty = bytes(map(vec![("contradictions", Value::Array(vec![]))]));
    assert_eq!(
        from_cbor_bytes::<AdminListPendingContradictionsResponse>(&empty)
            .unwrap()
            .contradictions,
        Vec::new()
    );
}

#[test]
fn approve_request_round_trip() {
    assert_fixture(
        AdminApproveMergeRequest {
            proposal_id: [1; 16],
        },
        vec![("proposal_id", id(1))],
    );
}

#[test]
fn reject_request_round_trip() {
    assert_fixture(
        AdminRejectMergeRequest {
            proposal_id: [3; 16],
        },
        vec![("proposal_id", id(3))],
    );
}

fn proposal() -> MergeProposalView {
    MergeProposalView {
        proposal_id: [1; 16],
        source_entity: [2; 16],
        candidate_entity: [3; 16],
        confidence: 0.75,
        tier_that_proposed: 2,
        status: 0,
        proposed_at_unix_nanos: 101,
        last_recheck_confidence: 0.5,
        last_recheck_unix_nanos: 202,
        resolved_at_unix_nanos: 0,
    }
}

fn list_response_bytes() -> Vec<u8> {
    bytes(map(vec![(
        "proposals",
        Value::Array(vec![map(vec![
            ("proposal_id", id(1)),
            ("source_entity", id(2)),
            ("candidate_entity", id(3)),
            ("confidence", Value::Float(0.75)),
            ("tier_that_proposed", 2.into()),
            ("status", 0.into()),
            ("proposed_at_unix_nanos", 101.into()),
            ("last_recheck_confidence", Value::Float(0.5)),
            ("last_recheck_unix_nanos", 202.into()),
            ("resolved_at_unix_nanos", 0.into()),
        ])]),
    )]))
}

#[test]
fn list_response_matches_engine_fields() {
    let fixture = list_response_bytes();
    let expected = AdminListMergeProposalsResponse {
        proposals: vec![proposal()],
    };
    assert_eq!(
        from_cbor_bytes::<AdminListMergeProposalsResponse>(&fixture).unwrap(),
        expected
    );
    assert_eq!(to_cbor_bytes(&expected), fixture);
    let empty = bytes(map(vec![("proposals", Value::Array(vec![]))]));
    assert_eq!(
        from_cbor_bytes::<AdminListMergeProposalsResponse>(&empty)
            .unwrap()
            .proposals,
        Vec::new()
    );
}

#[test]
fn approve_response_matches_engine_fields() {
    assert_fixture(
        AdminApproveMergeResponse {
            proposal_id: [1; 16],
            audit_id: [5; 16],
        },
        vec![("proposal_id", id(1)), ("audit_id", id(5))],
    );
}

#[test]
fn reject_response_matches_engine_fields() {
    assert_fixture(
        AdminRejectMergeResponse {
            proposal_id: [3; 16],
        },
        vec![("proposal_id", id(3))],
    );
}

#[test]
fn operator_credentials_redact_token() {
    assert_eq!(
        format!("{:?}", OperatorCredentials::token(b"secret".to_vec())),
        "OperatorCredentials(\"[redacted]\")"
    );
}

async fn send<T: serde::Serialize>(sock: &mut TcpStream, op: Opcode, stream_id: u32, value: &T) {
    write_frame(
        sock,
        &Frame::new(op as u16, FLAG_EOS, stream_id, to_cbor_bytes(value)),
    )
    .await
    .expect("send");
}

#[tokio::test]
async fn operator_calls_and_permission_refusal_over_wire() {
    let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
    let addr = listener.local_addr().unwrap();
    let server = tokio::spawn(async move {
        let (mut sock, _) = listener.accept().await.unwrap();
        let mut buf = Vec::new();
        let hello = read_frame(&mut sock, &mut buf).await.unwrap();
        assert_eq!(hello.opcode, Opcode::Hello as u16);
        let hello: HelloPayload = from_cbor_bytes(&hello.payload).unwrap();
        send(
            &mut sock,
            Opcode::Welcome,
            0,
            &WelcomePayload {
                server_id: "operator-test".into(),
                chosen_version: 1,
                connection_id: [0; 16],
                capabilities: hello.capabilities,
                server_features: ServerFeatures {
                    max_payload_size: 1 << 20,
                    max_concurrent_streams: 16,
                    idle_timeout_seconds: 300,
                    auth_methods: vec![],
                },
            },
        )
        .await;
        let auth = read_frame(&mut sock, &mut buf).await.unwrap();
        assert_eq!(auth.opcode, Opcode::Auth as u16);
        let auth: AuthPayload = from_cbor_bytes(&auth.payload).unwrap();
        assert_eq!(
            auth.credentials,
            AuthCredentials::Token(b"operator-token".to_vec())
        );
        send(
            &mut sock,
            Opcode::AuthOk,
            0,
            &AuthOkPayload {
                space_id: [0; 16],
                space_name: None,
                bound_shard_id: 0,
                permissions: SpacePermissions {
                    can_act_as: false,
                    can_resolve: false,
                    can_encode: false,
                    can_recall: false,
                    can_plan: false,
                    can_reason: false,
                    can_forget: false,
                    can_admin: true,
                },
                namespace: String::new(),
                server_time_unix_nanos: 1,
            },
        )
        .await;

        let mut previous_stream_id = 0;
        for (opcode, response_opcode, response_bytes) in [
            (0x0170, 0x01F0, list_response_bytes()),
            (
                0x0171,
                0x01F1,
                bytes(map(vec![("proposal_id", id(1)), ("audit_id", id(5))])),
            ),
            (0x0172, 0x01F2, bytes(map(vec![("proposal_id", id(3))]))),
            (0x0178, 0x01F8, pending_contradictions_response_bytes()),
            (
                0x0178,
                Opcode::Error as u16,
                to_cbor_bytes(&ErrorResponse {
                    code: ErrorCodeWire::AdminPermissionRequired,
                    category: ErrorCategoryWire::Authorization,
                    message: "contradictions require an operator token".into(),
                    details: None,
                    retry_after_ms: None,
                }),
            ),
            (
                0x0170,
                Opcode::Error as u16,
                to_cbor_bytes(&ErrorResponse {
                    code: ErrorCodeWire::AdminPermissionRequired,
                    category: ErrorCategoryWire::Authorization,
                    message: "operator token required".into(),
                    details: None,
                    retry_after_ms: None,
                }),
            ),
        ] {
            let request = read_frame(&mut sock, &mut buf).await.unwrap();
            assert_eq!(request.opcode, opcode);
            assert_ne!(request.stream_id, 0);
            assert_ne!(request.stream_id, previous_stream_id);
            previous_stream_id = request.stream_id;
            let (options, consumed) = from_cbor_prefix::<Value>(&request.payload).unwrap();
            let key = match opcode {
                0x0171 => Some(id(2)),
                0x0172 => Some(id(4)),
                _ => None,
            };
            assert_eq!(
                options,
                map(key
                    .into_iter()
                    .map(|value| ("idempotency_key", value))
                    .collect())
            );
            let body = &request.payload[consumed..];
            match opcode {
                0x0170 => assert_eq!(
                    from_cbor_bytes::<AdminListMergeProposalsRequest>(body)
                        .unwrap()
                        .limit,
                    37
                ),
                0x0171 => assert_eq!(
                    from_cbor_bytes::<AdminApproveMergeRequest>(body).unwrap(),
                    AdminApproveMergeRequest {
                        proposal_id: [1; 16],
                    }
                ),
                0x0172 => assert_eq!(
                    from_cbor_bytes::<AdminRejectMergeRequest>(body).unwrap(),
                    AdminRejectMergeRequest {
                        proposal_id: [3; 16],
                    }
                ),
                0x0178 => assert_eq!(
                    from_cbor_bytes::<AdminListPendingContradictionsRequest>(body).unwrap(),
                    AdminListPendingContradictionsRequest { limit: 37 }
                ),
                _ => unreachable!(),
            }
            let outcome = if response_opcode == Opcode::Error.as_u16() {
                vec![
                    ("kind", Value::Text("refused".into())),
                    ("code", Value::Integer(0x31.into())),
                ]
            } else {
                vec![("kind", Value::Text("ok".into()))]
            };
            let mut payload = bytes(map(vec![
                ("server_request_id", id(9)),
                (
                    "receipt",
                    map(vec![
                        ("op", Value::Integer(opcode.into())),
                        ("server_request_id", id(9)),
                        ("replayed", Value::Bool(false)),
                        ("stages_us", map(vec![])),
                        ("total_us", Value::Integer(1.into())),
                        ("outcome", map(outcome)),
                    ]),
                ),
            ]));
            payload.extend(response_bytes);
            write_frame(
                &mut sock,
                &Frame::new(response_opcode, FLAG_EOS, request.stream_id, payload),
            )
            .await
            .unwrap();
        }
        assert_eq!(
            read_frame(&mut sock, &mut buf).await.unwrap().opcode,
            Opcode::Bye as u16
        );
    });
    let client = OperatorClient::connect_with(
        addr,
        ClientConfig::new(Auth::Token(b"ordinary-token".to_vec())),
        OperatorCredentials::token(b"operator-token".to_vec()),
    )
    .await
    .unwrap();
    assert!(client.connection_info().permissions.can_admin);
    let list = AdminListMergeProposalsRequest { limit: 37 };
    assert_eq!(
        client
            .list_merge_proposals(&list, &crate::CallOptions::default())
            .await
            .unwrap()
            .value
            .proposals,
        vec![proposal()]
    );
    assert_eq!(
        client
            .approve_merge(
                &AdminApproveMergeRequest {
                    proposal_id: [1; 16],
                },
                &crate::CallOptions {
                    idempotency_key: Some([2; 16]),
                    ..Default::default()
                }
            )
            .await
            .unwrap()
            .value,
        AdminApproveMergeResponse {
            proposal_id: [1; 16],
            audit_id: [5; 16]
        }
    );
    assert_eq!(
        client
            .reject_merge(
                &AdminRejectMergeRequest {
                    proposal_id: [3; 16],
                },
                &crate::CallOptions {
                    idempotency_key: Some([4; 16]),
                    ..Default::default()
                }
            )
            .await
            .unwrap()
            .value,
        AdminRejectMergeResponse {
            proposal_id: [3; 16]
        }
    );
    let contradictions = AdminListPendingContradictionsRequest { limit: 37 };
    assert_eq!(
        client
            .list_pending_contradictions(&contradictions, &crate::CallOptions::default())
            .await
            .unwrap()
            .value,
        AdminListPendingContradictionsResponse {
            contradictions: vec![contradiction()]
        }
    );
    let error = client
        .list_pending_contradictions(&contradictions, &crate::CallOptions::default())
        .await
        .unwrap_err();
    assert!(!error.is_retryable());
    assert!(error.to_string().contains("can_admin"));
    match error {
        BrainError::AdminPermissionRequired {
            response, message, ..
        } => {
            assert_eq!(response.code, ErrorCodeWire::AdminPermissionRequired);
            assert_eq!(response.category, ErrorCategoryWire::Authorization);
            assert_eq!(message, "contradictions require an operator token");
            assert_eq!(response.message, message);
        }
        other => panic!("expected typed permission refusal, got {other:?}"),
    }
    let error = client
        .list_merge_proposals(&list, &crate::CallOptions::default())
        .await
        .unwrap_err();
    assert!(!error.is_retryable());
    assert!(error.to_string().contains("can_admin"));
    match error {
        BrainError::AdminPermissionRequired {
            response, message, ..
        } => {
            assert_eq!(response.code, ErrorCodeWire::AdminPermissionRequired);
            assert_eq!(response.category, ErrorCategoryWire::Authorization);
            assert_eq!(message, "operator token required");
        }
        other => panic!("expected typed permission refusal, got {other:?}"),
    }
    client.close().await.unwrap();
    server.await.unwrap();
}
