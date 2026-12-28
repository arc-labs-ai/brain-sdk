//! Verb round-trip tests: RECALL streaming and FORGET against an in-process
//! mock server, plus the ergonomic builders' defaults.
//!
//! RECALL is the streaming case: the mock server replies with two
//! `RECALL_RESP` frames on the request's stream, the first without EOS and the
//! second with it, and the client must collect both and flatten their results.

use tokio::net::{TcpListener, TcpStream};

use brain_db_sdk::transport::{read_frame, write_frame};
use brain_db_sdk::wire::cbor::{from_cbor_bytes, from_cbor_prefix, to_cbor_bytes};
use brain_db_sdk::wire::envelope::{RequestEnvelope, ResponseEnvelope};
use brain_db_sdk::wire::frame::{Frame, FLAG_EOS};
use brain_db_sdk::wire::opcode::Opcode;
use brain_db_sdk::wire::types::permissions;
use brain_db_sdk::wire::types::{
    AnswerShapeWire, AuthOkPayload, AuthPayload, Capped, CheckedAnswerWire, ClientRequestId,
    ClientRequestIdError, ForgetRequest, ForgetResponse, HelloPayload, Known, MemoryKindWire,
    MemoryLifecycleWire, MemoryPipelineWire, MemoryResult, MemoryRowCounts, RecallRequest,
    RecallResponseFrame, RetrieverNameWire, ServerFeatures, ShapeDispositionWire, SpacePermissions,
    WantWire, WelcomePayload, MAX_CHECKED_SOURCES,
};
use brain_db_sdk::{Auth, BrainClient, CallOptions, EncodeBuilder, ForgetBuilder, RecallBuilder};

/// The agent id the mock server assigns from the credential.
const SERVER_AGENT: [u8; 16] = [0x22; 16];

/// Drive the handshake, a two-frame recall and a forget after a passage recall.
async fn serve_recall_forget(mut sock: TcpStream, checked_answer: Option<CheckedAnswerWire>) {
    let mut buf = Vec::new();

    // Handshake.
    let hello_frame = read_frame(&mut sock, &mut buf).await.expect("hello");
    let hello: HelloPayload = from_cbor_bytes(&hello_frame.payload).expect("decode hello");
    let welcome = WelcomePayload {
        server_id: "mock-brain".to_string(),
        connection_id: [0xCD; 16],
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

    // RECALL: two streamed frames, EOS only on the second.
    let recall_frame = read_frame(&mut sock, &mut buf).await.expect("recall");
    assert_eq!(recall_frame.opcode, Opcode::RecallReq as u16);
    let (_, prefix) =
        from_cbor_prefix::<RequestEnvelope>(&recall_frame.payload).expect("recall envelope");
    let recall: RecallRequest =
        from_cbor_bytes(&recall_frame.payload[prefix..]).expect("decode recall");
    assert_eq!(recall.cue_text, "dark mode");
    let want = checked_answer.as_ref().map(|_| WantWire::CheckedCount);
    assert_eq!(recall.want, want);
    let sid = recall_frame.stream_id;

    let first = RecallResponseFrame {
        shape: AnswerShapeWire::Passages,
        shape_disposition: ShapeDispositionWire::NotDeclared,
        empty_reason: None,
        emptied_by_state: None,
        cell: None,
        claims: Vec::new(),
        claims_next_cursor: Vec::new(),
        event_result: None,
        checked_answer: None,
        evidence_complete: true,
        relevance: brain_db_sdk::wire::types::RecallRelevanceWire::Unjudged,
        premise: None,
        memories: vec![sample_result(0xAA, "first hit")],
        sets: brain_db_sdk::wire::types::Sets::default(),
        paths: brain_db_sdk::wire::types::Paths::default(),
        is_final: false,
        cumulative_count: 1,
        estimated_remaining: Some(1),
        trace: None,
        settled_through_lsn: 40,
        accepted_write_lsn: 42,
        degraded: None,
    };
    write_streamed(&mut sock, Opcode::RecallResp, sid, &first, false).await;

    let mut second_hit = sample_result(0xBB, "second hit");
    if let Some(CheckedAnswerWire::Count { sources, .. }) = &checked_answer {
        second_hit.memory_id = sources[0];
        second_hit.exchange[0].memory_id = sources[0];
    }
    let second = RecallResponseFrame {
        shape: AnswerShapeWire::Passages,
        shape_disposition: ShapeDispositionWire::NotDeclared,
        empty_reason: None,
        emptied_by_state: None,
        cell: None,
        claims: Vec::new(),
        claims_next_cursor: Vec::new(),
        event_result: None,
        checked_answer: checked_answer.map(Box::new),
        evidence_complete: true,
        relevance: brain_db_sdk::wire::types::RecallRelevanceWire::Unjudged,
        premise: Some(brain_db_sdk::wire::types::PremiseWire {
            state: brain_db_sdk::wire::types::PremiseStateWire::Supported,
            asked: vec![[0x11; 16]],
            found: vec![[0x11; 16]],
            contradiction: None,
            unknown: None,
            claims: Vec::new(),
            memories: Vec::new(),
        }),
        memories: vec![second_hit],
        sets: vec![brain_db_sdk::wire::types::SetView::new(
            brain_db_sdk::wire::types::EntityRefWire {
                id: [0x11; 16],
                name: None,
                kind: None,
            },
            Vec::new(),
            Vec::new(),
            1,
            Some(brain_db_sdk::wire::types::SetTruncationWire::Budget),
        )
        .unwrap()],
        paths: brain_db_sdk::wire::types::Paths::default(),
        is_final: true,
        cumulative_count: 2,
        estimated_remaining: Some(0),
        trace: None,
        settled_through_lsn: 40,
        accepted_write_lsn: 42,
        degraded: None,
    };
    write_streamed(&mut sock, Opcode::RecallResp, sid, &second, true).await;

    // FORGET: single frame.
    if want.is_none() {
        let forget_frame = read_frame(&mut sock, &mut buf).await.expect("forget");
        assert_eq!(forget_frame.opcode, Opcode::ForgetReq as u16);
        let (_, prefix) =
            from_cbor_prefix::<RequestEnvelope>(&forget_frame.payload).expect("forget envelope");
        let forget: ForgetRequest =
            from_cbor_bytes(&forget_frame.payload[prefix..]).expect("decode forget");
        let resp = ForgetResponse {
            memory_id: forget.memory_id,
            was_already_forgotten: false,
            edges_removed: 3,
            restore_until: Some(1_900_000_000_000_000_000),
        };
        write_one(&mut sock, Opcode::ForgetResp, forget_frame.stream_id, &resp).await;
    }

    // BYE.
    let bye = read_frame(&mut sock, &mut buf).await.expect("bye");
    assert_eq!(bye.opcode, Opcode::Bye as u16);
}

fn sample_claim(tag: u8) -> brain_db_sdk::wire::types::HitClaim {
    use brain_db_sdk::wire::types::{
        Capped, ClaimCurrencyWire, ClaimKindWire, ClaimRelationWire, ClaimSourceWire, ClaimSources,
        ClaimValueWire, HitClaim, Modality, Polarity, RelationClassWire,
    };
    HitClaim {
        holder: None,
        subject_text: "Alice".into(),
        relation: ClaimRelationWire {
            label: "visited".into(),
            class: RelationClassWire::Sense,
        },
        value: ClaimValueWire::Literal {
            text: "the museum".into(),
        },
        polarity: Polarity::Positive,
        modality: Modality::Actual,
        kind: ClaimKindWire::Event,
        event_at_unix_nanos: Some(1_700_000_000_000_000_000),
        assertion_times: None,
        currency: ClaimCurrencyWire::Current,
        sources: ClaimSources::new(
            1,
            Capped::new(vec![ClaimSourceWire {
                memory_id: u128::from(tag),
                session_ordinal: None,
            }])
            .unwrap(),
        )
        .unwrap(),
    }
}

fn sample_result(tag: u8, text: &str) -> MemoryResult {
    MemoryResult {
        speaker: None,
        claims: brain_db_sdk::wire::types::Capped::new(vec![sample_claim(tag)]).unwrap(),
        matched_question: None,
        exchange: vec![brain_db_sdk::wire::types::ExchangeMember {
            memory_id: u128::from(tag),
            text: text.into(),
            created_at: None,
            promoted_assertion: None,
            ingested_at: 1,
            speaker: None,
            attachments: Vec::new(),
            matched: true,
        }],
        memory_id: u128::from(tag),
        text: text.to_string(),
        attachments: Vec::new(),
        similarity_score: 0.9,
        confidence: 0.8,
        salience_now: 0.5,
        kind: MemoryKindWire::Semantic,
        space_id: [tag; 16],
        session_id: 0,
        ingested_at: 1,
        session_ordinal: None,
        lifecycle: MemoryLifecycleWire::Current,
        counts: Known::Exact {
            value: MemoryRowCounts {
                statements: 1,
                entities: 0,
                people: 1,
                relations: 0,
                links_in: 0,
                links_out: 0,
            },
        },
        pipeline: MemoryPipelineWire::Settled,
        edges: None,
        contributing_retrievers: vec![RetrieverNameWire::Statement],
        fused_score: 0.7,
        rerank_score: None,
        salience_initial: 0.5,
        lsn: 1,
        flags: 0,
        consolidated_at_unix_nanos: None,
        created_at: None,
        promoted_assertion: None,
        edges_out_count: 0,
        edges_in_count: 0,
        graph: None,
    }
}

async fn write_one<T: serde::Serialize>(sock: &mut TcpStream, op: Opcode, sid: u32, p: &T) {
    write_streamed(sock, op, sid, p, true).await;
}

async fn write_streamed<T: serde::Serialize>(
    sock: &mut TcpStream,
    op: Opcode,
    sid: u32,
    p: &T,
    eos: bool,
) {
    let flags = if eos { FLAG_EOS } else { 0 };
    let mut payload = Vec::new();
    let request = match op {
        Opcode::RecallResp => Some(Opcode::RecallReq),
        Opcode::ForgetResp => Some(Opcode::ForgetReq),
        _ => None,
    };
    if let Some(request) = request {
        let id = format!("{sid:032x}");
        let envelope: ResponseEnvelope = serde_json::from_value(serde_json::json!({
            "server_request_id": id,
            "receipt": {
                "op": request.as_u16(),
                "server_request_id": id,
                "replayed": false,
                "stages_us": {},
                "total_us": 0,
                "outcome": {"kind": "ok"}
            }
        }))
        .expect("fixture receipt");
        payload.extend(to_cbor_bytes(&envelope));
    }
    payload.extend(to_cbor_bytes(p));
    let frame = Frame::new(op.as_u16(), flags, sid, payload);
    write_frame(sock, &frame).await.expect("write frame");
}

#[tokio::test]
async fn recall_streams_and_flattens_then_forget() {
    let listener = TcpListener::bind("127.0.0.1:0").await.expect("bind");
    let addr = listener.local_addr().expect("addr");
    let server = tokio::spawn(async move {
        let (sock, _peer) = listener.accept().await.expect("accept");
        serve_recall_forget(sock, None).await;
    });

    let client = BrainClient::connect(addr, Auth::Token(b"test-token".to_vec()))
        .await
        .expect("connect");

    // RECALL: builder defaults + the two streamed frames flatten in order.
    let answer = client
        .recall(
            &RecallBuilder::new("dark mode").max_results(5).build(),
            &brain_db_sdk::CallOptions::default(),
        )
        .await
        .expect("recall");
    assert_eq!(answer.value.shape, AnswerShapeWire::Passages);
    assert!(answer.value.checked_answer.is_none());
    assert_eq!(answer.value.settled_through_lsn, 40);
    assert_eq!(answer.value.accepted_write_lsn, 42);
    let premise = answer.value.premise.as_ref().expect("final frame premise");
    assert_eq!(
        premise.state,
        brain_db_sdk::wire::types::PremiseStateWire::Supported
    );
    assert_eq!(premise.asked, vec![[0x11; 16]]);
    assert_eq!(answer.value.memories.len(), 2);
    assert_eq!(answer.value.memories[0].text, "first hit");
    assert!(matches!(
        answer.value.memories[0].counts,
        Known::Exact {
            value: MemoryRowCounts { people: 1, .. }
        }
    ));
    assert_eq!(answer.value.memories[1].text, "second hit");
    for memory in &answer.value.memories {
        assert!(memory.created_at.is_none());
        assert!(memory.promoted_assertion.is_none());
        assert_eq!(memory.ingested_at, 1);
        assert_eq!(memory.exchange.len(), 1);
        assert!(memory.exchange[0].created_at.is_none());
        assert!(memory.exchange[0].promoted_assertion.is_none());
        assert_eq!(memory.exchange[0].ingested_at, 1);
    }
    assert_eq!(
        answer.value.memories[0].contributing_retrievers,
        [RetrieverNameWire::Statement]
    );
    assert_eq!(answer.value.memories[0].claims[..], [sample_claim(0xAA)]);
    assert_eq!(answer.value.sets.len(), 1);
    assert_eq!(answer.value.sets[0].total(), 1);

    // FORGET via the builder.
    let resp = client
        .forget(
            &ForgetBuilder::new(0xAA).build(),
            &brain_db_sdk::CallOptions::default(),
        )
        .await
        .expect("forget");
    assert_eq!(resp.value.memory_id, 0xAA);
    assert_eq!(resp.value.edges_removed, 3);

    client.close().await.expect("bye");
    server.await.expect("server task");
}

#[tokio::test]
async fn checked_recall_sdk_collects_the_final_count_and_full_width_source() {
    let source_id = (1u128 << 100) | 0x1234;
    let recalled = CheckedAnswerWire::Count {
        count: (1u64 << 54) | 1,
        sources: Capped::new(vec![source_id]).unwrap(),
    };
    let server_answer = recalled.clone();
    let listener = TcpListener::bind("127.0.0.1:0").await.expect("bind");
    let addr = listener.local_addr().expect("addr");
    let server = tokio::spawn(async move {
        let (sock, _) = listener.accept().await.expect("accept");
        serve_recall_forget(sock, Some(server_answer)).await;
    });
    let client = BrainClient::connect(addr, Auth::Token(b"test-token".to_vec()))
        .await
        .expect("connect");
    let request = RecallBuilder::new("dark mode")
        .want(WantWire::CheckedCount)
        .max_results(10)
        .build();
    let mut answer = client
        .recall(&request, &CallOptions::default())
        .await
        .expect("checked recall")
        .value;
    assert_eq!(answer.memories.len(), 2);
    assert_eq!(answer.memories[1].memory_id, source_id);
    assert_eq!(answer.checked_answer.as_deref(), Some(&recalled));

    answer.memories.clear();
    assert!(!answer.is_empty());
    answer.checked_answer = None;
    assert!(answer.is_empty());

    client.close().await.expect("bye");
    server.await.expect("server task");
}

#[test]
fn checked_recall_sdk_refuses_over_limit_sources_and_mismatched_status() {
    for invalid in [
        serde_json::json!({
            "status": "count",
            "count": 1,
            "sources": vec![1; MAX_CHECKED_SOURCES + 1],
        }),
        serde_json::json!({
            "status": "incomplete",
            "reason": "source_unavailable",
            "count": 1,
        }),
    ] {
        assert!(from_cbor_bytes::<CheckedAnswerWire>(&to_cbor_bytes(&invalid)).is_err());
    }
    let empty = brain_db_sdk::RecallAnswer::from_frames(Vec::new());
    assert!(empty.checked_answer.is_none());
    assert!(empty.is_empty());
}

#[test]
fn memories_encode_client_request_id() {
    #[derive(serde::Deserialize)]
    struct WireMetadata {
        client_request_id: Option<String>,
    }

    let id = "é".repeat(64);
    let options = CallOptions {
        client_request_id: Some(ClientRequestId::try_from(id.clone()).expect("128-byte ID")),
        ..CallOptions::default()
    };
    let body = to_cbor_bytes(&EncodeBuilder::new("dark mode").build());
    let supersede = to_cbor_bytes(&brain_db_sdk::wire::types::MemorySupersedeRequest {
        memory_id: 1,
        text: "light mode".into(),
        session_id: 0,
        source_context: None,
        act_as: None,
    });
    for (opcode, body) in [
        (Opcode::EncodeReq, body),
        (Opcode::MemorySupersedeReq, supersede),
    ] {
        let payload = options
            .encode(opcode, body.clone())
            .expect("encode request");
        let (metadata, used) = from_cbor_prefix::<WireMetadata>(&payload).expect("decode metadata");
        assert_eq!(metadata.client_request_id.as_deref(), Some(id.as_str()));
        assert_eq!(&payload[used..], body.as_slice());
    }

    assert_eq!(
        ClientRequestId::try_from(id + "x"),
        Err(ClientRequestIdError::TooLong { len: 129 })
    );
}

#[test]
fn builder_defaults_are_sane() {
    let encode = EncodeBuilder::new("hi").build();
    assert!(encode.source_context.is_none());

    let recall = RecallBuilder::new("hi").build();
    assert_eq!(recall.max_results, 10);
    assert!(recall.include_text);
    assert!(recall.include_edges);

    let forget = ForgetBuilder::new(7).build();
    assert_eq!(forget.memory_id, 7);
    // Soft by default; .hard() flips it.
    let hard = ForgetBuilder::new(7).hard().build();
    assert_ne!(
        format!("{:?}", forget.mode),
        format!("{:?}", hard.mode),
        "hard() must change the mode"
    );
}

/// A delegated op is granted exactly `grant & delegator & DELEGABLE`, with no
/// floor, so a builder that left the grant empty produced a request the server
/// refused every capability — including the one the verb itself needs. Each
/// builder names its own bit, and names nothing else.
#[test]
fn a_delegated_builder_names_the_bit_its_verb_needs() {
    let encode = EncodeBuilder::new("x")
        .act_as("acme", "bot:u1", "u")
        .build();
    let recall = RecallBuilder::new("q").act_as("acme", "bot:u1").build();
    let forget = ForgetBuilder::new(7).act_as("acme", "bot:u1").build();
    assert_eq!(recall.act_as.as_ref().expect("act_as").subject, "");

    assert_eq!(
        encode.act_as.as_ref().expect("act_as").grant,
        permissions::ENCODE
    );
    assert_eq!(
        recall.act_as.as_ref().expect("act_as").grant,
        permissions::RECALL
    );
    assert_eq!(
        forget.act_as.as_ref().expect("act_as").grant,
        permissions::FORGET
    );

    // The bit is delegable and survives a principal that holds it, which is
    // what makes the request permitted rather than merely well-formed.
    let delegator = permissions::STANDARD_SPACE | permissions::ACT_AS;
    let effective = |grant: u32| grant & delegator & permissions::DELEGABLE;
    assert_eq!(
        effective(encode.act_as.as_ref().expect("act_as").grant),
        permissions::ENCODE
    );

    // Naming the bit can never widen what the connection itself may do.
    let narrow = permissions::RECALL;
    assert_eq!(
        encode.act_as.as_ref().expect("act_as").grant & narrow & permissions::DELEGABLE,
        0
    );
}

#[test]
fn a_delegated_encode_names_the_end_user() {
    let named = EncodeBuilder::new("x")
        .act_as("acme", "bot:u1", "end-user-42")
        .build();
    let act_as = named.act_as.as_ref().expect("act_as");
    assert_eq!(act_as.subject, "end-user-42");
    assert_eq!(act_as.grant, permissions::ENCODE);
    assert_eq!(act_as.namespace, "acme");
    assert_eq!(act_as.space, "bot:u1");

    let r = RecallBuilder::new("q")
        .act_as_for_subject("a", "s", "u")
        .build();
    assert_eq!(r.act_as.as_ref().expect("act_as").subject, "u");
    let f = ForgetBuilder::new(7)
        .act_as_for_subject("a", "s", "u")
        .build();
    assert_eq!(f.act_as.as_ref().expect("act_as").subject, "u");
}
