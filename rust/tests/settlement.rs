//! Settlement and subscription contract fixtures for both SDK transports.

mod common;
#[path = "common/operation.rs"]
pub mod operation;

use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::Arc;
use std::time::Duration;

use brain_db_sdk::error::WaitSettledError;
use brain_db_sdk::http::{
    BrainHttpClient, SchemaRederivationStatus as HttpSchemaRederivationStatus,
    WaitSettledError as HttpWaitError,
};
use brain_db_sdk::transport::{read_frame, write_frame};
use brain_db_sdk::wire::cbor::{from_cbor_bytes, to_cbor_bytes};
use brain_db_sdk::wire::frame::{Frame, FLAG_EOS};
use brain_db_sdk::wire::opcode::Opcode;
use brain_db_sdk::wire::types::{
    AuthOkPayload, HelloPayload, LifecycleFailureCause, LifecycleStage, LifecycleState,
    SchemaRederivationState, SchemaRederivationStatus, ServerFeatures, SpacePermissions,
    SpaceStatusFailure, SpaceStatusRequest, SpaceStatusResponse, SubscribeRequest,
    SubscriptionFilter, SubscriptionJournalEvent, WelcomePayload,
};
use brain_db_sdk::{Auth, BrainClient, CallOptions, EncodeBuilder};
use tokio::io::{AsyncBufReadExt, AsyncWriteExt, BufReader};
use tokio::net::{TcpListener, TcpStream};

const TARGET: u64 = u64::MAX - 1;
const SCHEMA_COUNTER: u64 = 1 << 53;
const LIMIT: Duration = Duration::from_secs(2);

fn snapshot(poll: usize, failed: bool) -> SpaceStatusResponse {
    let failure = failed.then_some(SpaceStatusFailure {
        write_lsn: TARGET,
        member: 1,
        stage: LifecycleStage::Extraction,
        cause: LifecycleFailureCause::PermanentProviderFailure,
        at_unix_nanos: None,
        memory_id: None,
    });
    SpaceStatusResponse {
        accepted_write_lsn: if poll == 1 { TARGET } else { TARGET + 1 },
        settled_through_lsn: if poll == 1 { TARGET - 1 } else { TARGET },
        settled: false,
        quiescent: false,
        embedding_pending: u64::from(!failed),
        extraction_pending: u64::from(!failed),
        entity_resolution_pending: 0,
        statement_indexing_pending: 0,
        lexical_publication_pending: 0,
        statement_vectors_queued: 0,
        statement_vectors_in_flight: 0,
        links_pending: 3,
        auto_edges_pending: 0,
        temporal_edges_pending: 0,
        consolidation_pending: 5,
        failed_writes: u64::from(failed),
        open_references: 2,
        ambiguous_references: 1,
        unkeyed_references: 3,
        refused_facts: 4,
        first_failure: failure.clone(),
        latest_failure: failure,
        schema_rederivation: SchemaRederivationStatus {
            schema_generation_id: [0xab; 32],
            state: SchemaRederivationState::Running,
            scan_complete: true,
            examined: 4 * SCHEMA_COUNTER + 18,
            replaced: SCHEMA_COUNTER + 1,
            skipped: SCHEMA_COUNTER + 3,
            pending: SCHEMA_COUNTER + 5,
            failed: SCHEMA_COUNTER + 9,
        },
        processing_lag: u64::from(!failed),
        processing_lag_budget: 1_024,
    }
}

/// Reshapes a status body into brain-edge's JSON: write LSNs are decimal
/// strings, counts stay numbers, and failure stage and cause are snake_case
/// names.
fn edge_status_json(body: &mut serde_json::Value) {
    for key in ["accepted_write_lsn", "settled_through_lsn"] {
        stringify_lsn(&mut body[key]);
    }
    for key in ["first_failure", "latest_failure"] {
        let failure = &mut body[key];
        if failure.is_object() {
            stringify_lsn(&mut failure["write_lsn"]);
            failure["stage"] = serde_json::json!("extraction");
            failure["cause"] = serde_json::json!("permanent_provider_failure");
        }
    }
}

fn stringify_lsn(field: &mut serde_json::Value) {
    let lsn = field.as_u64().expect("write LSN is a u64");
    *field = serde_json::Value::String(lsn.to_string());
}

async fn handshake(socket: &mut TcpStream, bytes: &mut Vec<u8>) {
    let hello = read_frame(socket, bytes).await.expect("hello");
    let hello: HelloPayload = from_cbor_bytes(&hello.payload).expect("HELLO body");
    let welcome = WelcomePayload {
        server_id: "fixture".into(),
        connection_id: [0; 16],
        capabilities: hello.capabilities,
        server_features: ServerFeatures {
            max_payload_size: 1 << 20,
            max_concurrent_streams: 16,
            idle_timeout_seconds: 30,
            auth_methods: Vec::new(),
        },
    };
    write_frame(
        socket,
        &Frame::new(
            Opcode::Welcome.as_u16(),
            FLAG_EOS,
            0,
            to_cbor_bytes(&welcome),
        ),
    )
    .await
    .expect("WELCOME");
    assert_eq!(
        read_frame(socket, bytes).await.expect("auth").opcode,
        Opcode::Auth.as_u16()
    );
    let auth = AuthOkPayload {
        space_id: [0; 16],
        space_name: None,
        bound_shard_id: 0,
        permissions: SpacePermissions::from_bits(0),
        namespace: "fixture".into(),
        server_time_unix_nanos: 1,
    };
    write_frame(
        socket,
        &Frame::new(Opcode::AuthOk.as_u16(), FLAG_EOS, 0, to_cbor_bytes(&auth)),
    )
    .await
    .expect("AUTH_OK");
}

#[tokio::test]
async fn status_wait_contract_native() {
    for mode in [
        "capture",
        "explicit",
        "settled_with_failure",
        "refusal",
        "deadline",
        "cancel",
    ] {
        let listener = TcpListener::bind("127.0.0.1:0").await.expect("bind");
        let address = listener.local_addr().expect("address");
        let (polled, started) = tokio::sync::oneshot::channel();
        let peer = tokio::spawn(async move {
            let (mut socket, _) = listener.accept().await.expect("accept");
            let mut bytes = Vec::new();
            handshake(&mut socket, &mut bytes).await;
            let mut first_poll = Some(polled);
            let mut polls = 0;
            loop {
                let frame = read_frame(&mut socket, &mut bytes)
                    .await
                    .expect("client frame");
                if frame.opcode == Opcode::Bye.as_u16() {
                    break polls;
                }
                if frame.opcode == Opcode::CancelStream.as_u16() {
                    continue;
                }
                assert_eq!(frame.opcode, 0x0060);
                let request: SpaceStatusRequest = operation::request_body(&frame);
                assert_eq!(request, SpaceStatusRequest::default());
                polls += 1;
                if let Some(notify) = first_poll.take() {
                    if mode == "cancel" {
                        notify.send(()).expect("cancellation receiver");
                    }
                }
                if mode == "refusal" {
                    use brain_db_sdk::wire::types::{
                        ErrorCategoryWire, ErrorCodeWire, ErrorResponse,
                    };
                    let mut payload = operation::envelope(frame.opcode, frame.stream_id, Some(64));
                    payload.extend(to_cbor_bytes(&ErrorResponse {
                        code: ErrorCodeWire::InvalidArgument,
                        category: ErrorCategoryWire::Validation,
                        message: "space not found".into(),
                        details: None,
                        retry_after_ms: None,
                    }));
                    write_frame(
                        &mut socket,
                        &Frame::new(Opcode::Error.as_u16(), FLAG_EOS, frame.stream_id, payload),
                    )
                    .await
                    .expect("typed refusal");
                } else if mode != "cancel" {
                    let mut body = snapshot(polls, mode == "settled_with_failure");
                    if mode == "explicit" {
                        body.accepted_write_lsn = TARGET + 1;
                    }
                    operation::write_reply(&mut socket, &frame, Opcode::SpaceStatusResp, &body)
                        .await;
                }
            }
        });
        let client = BrainClient::connect(address, Auth::Token(b"brain_test".to_vec()))
            .await
            .expect("native fixture");
        let request = SpaceStatusRequest::default();
        let options = CallOptions::default();
        let result = tokio::time::timeout(LIMIT, async {
            if mode == "cancel" {
                client
                    .wait_settled_cancellable(&request, &options, LIMIT, None, async {
                        started.await.expect("first poll");
                    })
                    .await
            } else {
                let timeout = if mode == "deadline" {
                    Duration::from_millis(15)
                } else {
                    LIMIT
                };
                client
                    .wait_settled(
                        &request,
                        &options,
                        timeout,
                        (mode == "explicit").then_some(TARGET),
                    )
                    .await
            }
        })
        .await
        .expect("bounded wait");
        match mode {
            "refusal" => assert!(matches!(result, Err(WaitSettledError::Request(
                brain_db_sdk::BrainError::Server { code: brain_db_sdk::wire::types::ErrorCodeWire::InvalidArgument, message, .. }
            )) if message == "space not found")),
            // A terminal failure below the target does not fail the wait: the
            // wait returns the snapshot, and with it the failures it reports.
            "settled_with_failure" => {
                assert_eq!(result.expect("target reached").value, snapshot(2, true));
            }
            "deadline" => assert!(
                matches!(result, Err(WaitSettledError::Timeout(_))),
                "{result:?}"
            ),
            "cancel" => assert!(
                matches!(result, Err(WaitSettledError::Cancelled)),
                "{result:?}"
            ),
            _ => assert_eq!(result.expect("target reached").value, snapshot(2, false)),
        }
        client.close().await.expect("close native");
        assert_eq!(
            tokio::time::timeout(LIMIT, peer)
                .await
                .expect("peer exits")
                .expect("fixture"),
            if matches!(mode, "capture" | "explicit" | "settled_with_failure") {
                2
            } else {
                1
            }
        );
    }
}

#[tokio::test]
async fn status_wait_contract_http() {
    for mode in [
        "capture",
        "explicit",
        "settled_with_failure",
        "refusal",
        "deadline",
        "cancel",
        "malformed",
    ] {
        let listener = TcpListener::bind("127.0.0.1:0").await.expect("bind");
        let address = listener.local_addr().expect("address");
        let polls = Arc::new(AtomicUsize::new(0));
        let count = Arc::clone(&polls);
        let (polled, started) = tokio::sync::oneshot::channel();
        let peer = tokio::spawn(async move {
            let mut first_poll = Some(polled);
            let expected = if matches!(mode, "capture" | "explicit" | "settled_with_failure") {
                2
            } else {
                1
            };
            for _ in 0..expected {
                let (socket, _) = listener.accept().await.expect("accept");
                let mut socket = BufReader::new(socket);
                let mut line = String::new();
                socket.read_line(&mut line).await.expect("request line");
                assert_eq!(line, "GET /v1/spaces/notes/status HTTP/1.1\r\n");
                loop {
                    line.clear();
                    assert_ne!(socket.read_line(&mut line).await.expect("header"), 0);
                    if line == "\r\n" {
                        break;
                    }
                }
                let poll = count.fetch_add(1, Ordering::Relaxed) + 1;
                if mode == "cancel" {
                    first_poll
                        .take()
                        .expect("first poll")
                        .send(())
                        .expect("cancellation receiver");
                    continue;
                }
                let mut body = serde_json::to_value(snapshot(poll, mode == "settled_with_failure"))
                    .expect("JSON status");
                if mode == "explicit" {
                    body["accepted_write_lsn"] = serde_json::json!(TARGET + 1);
                }
                edge_status_json(&mut body);
                let rederivation = &mut body["schema_rederivation"];
                for key in ["examined", "replaced", "skipped", "pending", "failed"] {
                    stringify_lsn(&mut rederivation[key]);
                }
                rederivation["schema_generation_id"] = serde_json::json!("ab".repeat(32));
                let status = if mode == "refusal" {
                    body =
                        serde_json::json!({"code":"invalid_argument","message":"space not found"});
                    "400 Bad Request"
                } else {
                    if mode == "malformed" {
                        body["accepted_write_lsn"] = serde_json::json!(TARGET);
                    }
                    "200 OK"
                };
                let body = body.to_string();
                let response = format!("HTTP/1.1 {status}\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{body}", body.len());
                socket
                    .write_all(response.as_bytes())
                    .await
                    .expect("HTTP response");
            }
            // Keep the listener open while the client completes its wait.
            std::future::pending::<()>().await;
        });
        let client = BrainHttpClient::new("brain_test", format!("http://{address}"));
        let result = tokio::time::timeout(LIMIT, async {
            if mode == "cancel" {
                client
                    .wait_settled_cancellable("notes", LIMIT, None, async {
                        started.await.expect("first poll");
                    })
                    .await
            } else {
                let timeout = if mode == "deadline" {
                    Duration::from_millis(20)
                } else {
                    LIMIT
                };
                client
                    .wait_settled("notes", timeout, (mode == "explicit").then_some(TARGET))
                    .await
            }
        })
        .await
        .expect("bounded wait");
        assert_eq!(
            polls.load(Ordering::Relaxed),
            if matches!(mode, "capture" | "explicit" | "settled_with_failure") {
                2
            } else {
                1
            }
        );
        peer.abort();
        assert!(peer.await.expect_err("fixture cancelled").is_cancelled());
        match mode {
            // A terminal failure below the target does not fail the wait: the
            // wait returns the failures the space reports.
            "settled_with_failure" => {
                let value = result.expect("target reached");
                assert_eq!(value.settled_through_lsn, TARGET);
                assert_eq!(value.failed_writes, 1);
                for failure in [&value.first_failure, &value.latest_failure] {
                    let failure = failure.as_ref().expect("reported failure");
                    assert_eq!((failure.write_lsn, failure.member), (TARGET, 1));
                    assert_eq!(
                        failure.cause,
                        LifecycleFailureCause::PermanentProviderFailure
                    );
                }
            }
            "deadline" => assert!(
                matches!(result, Err(HttpWaitError::Timeout(_))),
                "{result:?}"
            ),
            "cancel" => assert!(
                matches!(result, Err(HttpWaitError::Cancelled)),
                "{result:?}"
            ),
            "refusal" => {
                assert!(
                    matches!(result, Err(HttpWaitError::Request(error)) if error.status == 400)
                );
            }
            "malformed" => assert!(
                matches!(result, Err(HttpWaitError::Request(error)) if error.code == "protocol")
            ),
            _ => {
                let value = result.expect("target reached");
                assert_eq!(value.accepted_write_lsn, u64::MAX);
                assert_eq!(value.settled_through_lsn, TARGET);
                assert!(!value.settled);
                assert!(!value.quiescent);
                assert_eq!((value.links_pending, value.consolidation_pending), (3, 5));
                let expected = snapshot(2, false).schema_rederivation;
                assert_eq!(
                    value.schema_rederivation,
                    HttpSchemaRederivationStatus {
                        schema_generation_id: expected.schema_generation_id,
                        state: expected.state,
                        scan_complete: expected.scan_complete,
                        examined: expected.examined,
                        replaced: expected.replaced,
                        skipped: expected.skipped,
                        pending: expected.pending,
                        failed: expected.failed,
                    }
                );
            }
        }
    }
}

#[tokio::test]
async fn live_cross_principal_settlement() {
    let Some(target) = common::It::from_env() else {
        return common::skip("live_cross_principal_settlement");
    };
    tokio::time::timeout(Duration::from_secs(20), async {
        let (writer, space) = target.connect_fresh().await;
        let reader = target.connect_uncreated(space).await;
        let options = CallOptions::default();
        let request = SubscribeRequest {
            filter: SubscriptionFilter {
                spaces: Some(vec![space]),
                session_filter: None,
                kinds: None,
                similar_to: None,
                memory_ids: None,
            },
            include_history: false,
            from_cursor: None,
            max_inflight: 128,
            act_as: None,
        };
        let mut stream = reader
            .subscribe(&request, &options)
            .await
            .expect("subscribe")
            .value;
        let write = writer
            .encode(
                &EncodeBuilder::new("Settlement integration").build(),
                &options,
            )
            .await
            .expect("write")
            .value;
        let mut states = Vec::new();
        loop {
            let event = stream.next().await.expect("event").expect("valid event");
            if let Some(SubscriptionJournalEvent::Lifecycle(event)) = event.journal.as_deref() {
                if event.write_lsn == write.lsn {
                    states.push(event.state);
                    if matches!(
                        event.state,
                        LifecycleState::Settled | LifecycleState::Halted { .. }
                    ) {
                        break;
                    }
                }
            }
        }
        assert_eq!(states.first(), Some(&LifecycleState::Accepted));
        let outcome = reader
            .wait_settled(
                &SpaceStatusRequest::default(),
                &options,
                Duration::from_secs(5),
                Some(write.lsn),
            )
            .await;
        if std::env::var("BRAIN_SDK_SETTLEMENT_EXPECT_FAILURE").as_deref() == Ok("1") {
            let Some(LifecycleState::Halted { stage, cause }) = states.last() else {
                panic!("expected halted terminal event, got {states:?}");
            };
            let settled = outcome.expect("settled with its failure").value;
            assert!(settled.settled_through_lsn >= write.lsn);
            assert!(settled
                .latest_failure
                .is_some_and(|failed| failed.write_lsn == write.lsn
                    && failed.stage == *stage
                    && failed.cause == *cause));
        } else {
            assert_eq!(states.last(), Some(&LifecycleState::Settled));
            assert!(outcome.expect("settled status").value.settled_through_lsn >= write.lsn);
        }
        let delegated = SpaceStatusRequest {
            act_as: Some(brain_db_sdk::wire::types::ActAs {
                namespace: format!("{}-ungranted", target.namespace),
                space: "settlement:other".into(),
                subject: String::new(),
                grant: brain_db_sdk::wire::types::permissions::RECALL,
            }),
        };
        assert!(reader
            .space_status(&delegated, &options)
            .await
            .expect_err("delegation outside the grant")
            .is_act_as_denied());
        stream.unsubscribe(&options).await.expect("unsubscribe");
        reader.close().await.expect("close reader");
        writer.close().await.expect("close writer");
    })
    .await
    .expect("finite live settlement");
}

#[tokio::test]
async fn status_wait_contract_http_resume_preserves_filters_and_the_last_event_id() {
    use brain_db_sdk::http::{FeedItem, SubscribeQuery};

    let listener = TcpListener::bind("127.0.0.1:0").await.expect("bind");
    let address = listener.local_addr().expect("address");
    let cursor = format!("07070707-0707-0707-0707-070707070707:{TARGET}");
    let expected = cursor.clone();
    let peer = tokio::spawn(async move {
        for valid in [true, false] {
            let (socket, _) = listener.accept().await.expect("accept");
            let mut socket = BufReader::new(socket);
            let mut line = String::new();
            socket.read_line(&mut line).await.expect("request line");
            let target = line.split_whitespace().nth(1).expect("request target");
            let url = reqwest::Url::parse(&format!("http://localhost{target}")).unwrap();
            assert_eq!(url.path(), "/v1/subscribe");
            let query: std::collections::BTreeMap<_, _> = url.query_pairs().collect();
            assert_eq!(query.len(), 6);
            for (key, value) in [
                ("sessions", "7,8"),
                ("kinds", "episodic,semantic"),
                ("memories", "42,43"),
                ("include_history", "true"),
                ("from_cursor", expected.as_str()),
                ("max_inflight", "4"),
            ] {
                assert_eq!(query.get(key).map(std::borrow::Cow::as_ref), Some(value));
            }
            let mut resumed = None;
            let mut accept = None;
            loop {
                line.clear();
                assert_ne!(socket.read_line(&mut line).await.expect("header"), 0);
                if line == "\r\n" {
                    break;
                }
                if let Some((key, value)) = line.split_once(':') {
                    if key.eq_ignore_ascii_case("last-event-id") {
                        resumed = Some(value.trim().to_owned());
                    } else if key.eq_ignore_ascii_case("accept") {
                        accept = Some(value.trim().to_owned());
                    }
                }
            }
            assert_eq!(accept.as_deref(), Some("text/event-stream"));
            assert_eq!(
                resumed.as_deref(),
                if valid { None } else { Some(expected.as_str()) }
            );
            let mut payload = serde_json::json!({
                "position": TARGET.to_string(), "write_lsn": TARGET.to_string(),
                "member": 0, "attempt": "1", "state": { "state": "settled" }
            });
            let id = if valid {
                expected.clone()
            } else {
                payload["position"] = serde_json::json!(TARGET);
                format!("07070707-0707-0707-0707-070707070707:{}", TARGET + 1)
            };
            let body = format!("id: {id}\nevent: lifecycle\ndata: {payload}\n\n");
            let response = format!("HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{body}", body.len());
            socket
                .write_all(response.as_bytes())
                .await
                .expect("event response");
        }
    });
    tokio::time::timeout(LIMIT, async {
        let client = BrainHttpClient::new("brain_test", format!("http://{address}"));
        let query = SubscribeQuery {
            sessions: Some("7,8".into()),
            kinds: Some("episodic,semantic".into()),
            memories: Some("42,43".into()),
            include_history: true,
            from_cursor: Some(cursor.clone()),
            max_inflight: Some(4),
        };
        let mut stream = client.subscribe(&query).await.expect("open feed");
        assert!(
            matches!(stream.next().await, Some(Ok(FeedItem::Lifecycle(event)))
            if event.position == TARGET && event.write_lsn == TARGET)
        );
        assert_eq!(stream.last_event_id(), Some(cursor.as_str()));
        stream.close();
        assert!(stream.next().await.is_none());
        let mut resumed = client
            .subscribe_resuming(&query, stream.last_event_id().expect("cursor"))
            .await
            .expect("resume feed");
        assert!(matches!(resumed.next().await, Some(Err(error)) if error.code == "protocol"));
        assert_eq!(resumed.last_event_id(), None);
        assert!(resumed.next().await.is_none());
        peer.await.expect("fixture");
    })
    .await
    .expect("finite subscriptions");
}

#[tokio::test]
async fn status_wait_contract_native_resume() {
    use brain_db_sdk::wire::types::{
        EventType, LifecycleEvent, MemoryKindWire, SubscriptionCursor, SubscriptionEvent,
    };

    let listener = TcpListener::bind("127.0.0.1:0").await.expect("bind");
    let address = listener.local_addr().expect("address");
    let cursor = SubscriptionCursor {
        generation: [7; 16],
        position: TARGET,
    };
    let peer = tokio::spawn(async move {
        let (mut socket, _) = listener.accept().await.expect("accept");
        let mut bytes = Vec::new();
        handshake(&mut socket, &mut bytes).await;
        for expected in [None, Some(cursor)] {
            let frame = read_frame(&mut socket, &mut bytes)
                .await
                .expect("subscribe");
            assert_eq!(frame.opcode, Opcode::SubscribeReq.as_u16());
            assert_eq!(
                operation::request_body::<SubscribeRequest>(&frame).from_cursor,
                expected
            );
            let opcode = Opcode::SubscribeEvent.as_u16();
            let opening = operation::envelope(frame.opcode, frame.stream_id, None);
            write_frame(
                &mut socket,
                &Frame::new(opcode, 0, frame.stream_id, opening),
            )
            .await
            .expect("opening receipt");
            let payload = if expected.is_none() {
                to_cbor_bytes(&SubscriptionEvent {
                    event_type: EventType::Lifecycle,
                    memory_id: None,
                    session_id: 0,
                    text: String::new(),
                    kind: MemoryKindWire::Episodic,
                    salience: 0.0,
                    timestamp_unix_nanos: 1,
                    lsn: TARGET,
                    graph_payload: None,
                    edge_payload: None,
                    journal: Some(Box::new(SubscriptionJournalEvent::Lifecycle(
                        LifecycleEvent {
                            cursor,
                            memory_id: None,
                            write_lsn: TARGET,
                            member: 0,
                            attempt: 1,
                            state: LifecycleState::Settled,
                        },
                    ))),
                })
            } else {
                vec![0xff]
            };
            write_frame(
                &mut socket,
                &Frame::new(opcode, FLAG_EOS, frame.stream_id, payload),
            )
            .await
            .expect("bare event");
        }
        assert_eq!(
            read_frame(&mut socket, &mut bytes)
                .await
                .expect("BYE")
                .opcode,
            Opcode::Bye.as_u16()
        );
    });
    tokio::time::timeout(LIMIT, async {
        let client = BrainClient::connect(address, Auth::Token(b"brain_test".to_vec()))
            .await
            .expect("connect");
        let options = CallOptions::default();
        let mut request = SubscribeRequest {
            filter: SubscriptionFilter {
                spaces: Some(vec![[0; 16]]),
                session_filter: None,
                kinds: None,
                similar_to: None,
                memory_ids: None,
            },
            include_history: false,
            from_cursor: None,
            max_inflight: 8,
            act_as: None,
        };
        let mut stream = client
            .subscribe(&request, &options)
            .await
            .expect("open")
            .value;
        assert!(matches!(stream.next().await, Some(Ok(event))
            if matches!(event.journal.as_deref(), Some(SubscriptionJournalEvent::Lifecycle(event))
                if event.cursor == cursor && event.write_lsn == TARGET)));
        assert!(stream.next().await.is_none());
        request.from_cursor = stream.last_cursor();
        assert_eq!(request.from_cursor, Some(cursor));
        let mut resumed = client
            .subscribe(&request, &options)
            .await
            .expect("resume")
            .value;
        assert!(matches!(resumed.next().await, Some(Err(_))));
        assert_eq!(resumed.last_cursor(), Some(cursor));
        client.close().await.expect("close");
        peer.await.expect("fixture");
    })
    .await
    .expect("finite subscriptions");
}

#[test]
fn native_space_status_carries_resolution_counts_without_touching_either_verdict() {
    let mut status = snapshot(2, false);
    status.settled = true;
    status.quiescent = true;
    status.open_references = u64::MAX;
    status.ambiguous_references = 1 << 32;
    status.unkeyed_references = 1 << 33;
    status.refused_facts = 24;
    let bytes = to_cbor_bytes(&status);
    let decoded: SpaceStatusResponse = from_cbor_bytes(&bytes).unwrap();
    assert_eq!(decoded, status);
    assert!(decoded.settled && decoded.quiescent);
    assert_eq!(decoded.failed_writes, 0, "resolution counts never fold in");
    let raw: ciborium::value::Value = from_cbor_bytes(&bytes).unwrap();
    let keys: Vec<&str> = raw
        .as_map()
        .unwrap()
        .iter()
        .filter_map(|(key, _)| key.as_text())
        .collect();
    let at = |name: &str| keys.iter().position(|key| *key == name).unwrap();
    assert!(at("failed_writes") < at("open_references"));
    assert!(at("open_references") < at("ambiguous_references"));
    assert!(at("ambiguous_references") < at("unkeyed_references"));
    assert!(at("unkeyed_references") < at("refused_facts"));
    assert!(at("refused_facts") < at("first_failure"));
    for field in [
        "open_references",
        "ambiguous_references",
        "unkeyed_references",
        "refused_facts",
    ] {
        let mut missing = raw.clone();
        missing
            .as_map_mut()
            .unwrap()
            .retain(|(key, _)| key.as_text() != Some(field));
        assert!(
            from_cbor_bytes::<SpaceStatusResponse>(&to_cbor_bytes(&missing)).is_err(),
            "{field}"
        );
        for wrong in [
            ciborium::value::Value::Text("3".into()),
            ciborium::value::Value::Integer((-1).into()),
            ciborium::value::Value::Null,
        ] {
            let mut retyped = raw.clone();
            for (key, value) in retyped.as_map_mut().unwrap() {
                if key.as_text() == Some(field) {
                    *value = wrong.clone();
                }
            }
            assert!(
                from_cbor_bytes::<SpaceStatusResponse>(&to_cbor_bytes(&retyped)).is_err(),
                "{field} as {wrong:?}"
            );
        }
    }
}
