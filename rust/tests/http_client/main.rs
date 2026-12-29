//! The HTTP tier: routing, auth, error mapping, and retry.
//!
//! `BrainHttpClient` is what talks to `brain-edge`, and it had no tests in any
//! of the three SDKs. The wire client's mock-server suites do not cover it — it
//! is a separate transport with its own error taxonomy and its own retry policy.
//!
//! Driven against a real in-process HTTP/1.1 server rather than a live edge:
//! the interesting behaviour here is what happens when things go *wrong* — a
//! 503 mid retry, a body that is not JSON, a socket that dies — none of which is
//! reachable on demand from a healthy edge.
//!
//! The server is ~60 lines rather than a `wiremock` dev-dependency. This crate
//! is about to be published, and a mock HTTP framework is a large dependency to
//! carry for a handful of canned replies. It speaks exactly enough HTTP/1.1 for
//! reqwest: request line, headers, `Content-Length` body, `Connection: close`.

use std::collections::HashMap;
use std::sync::{Arc, Mutex};
use std::time::Duration;

use brain_db_sdk::http::types::{
    Count, LifecycleFailureCause, MemoryFeedbackInput, MemoryFeedbackItem, MemoryFeedbackVerdict,
    MemoryHistoryChange, MemoryHistoryQuery, MemoryKindCounts, MemoryPipelineStageState,
    MemoryReextractOutcome, MemoryRelatedGroupKind, MemoryRelatedQuery, MemoryRestoreOutcome,
    MemorySpeaker, MemorySpeakersQuery, MemorySupersedeInput,
};
use brain_db_sdk::http::{
    AdmissionDisposition, AdmitReceiptView, AnchorOffsetView, AnchorRelation, AssertionFallback,
    AssertionLink, AssertionValue, AttributionAgent, AttributionBasis, AudienceMember,
    BrainHttpClient, Citation, CivilDateTime, ClaimState, ComposeDisposition, ComposeReason,
    ComposeReceiptView, CreateEntityInput, CreateRelationInput, CreateSessionInput, CreatedAt,
    DeleteSessionQuery, EdgeKind, EncodeVectorInput, ExtractionMode, FeedItem, ForgetInput,
    GenericRelationSlot, GetRelationQuery, GetStatementQuery, GraphEdgeLabel, GraphFetchQuery,
    HttpRetryPolicy, Known, LifecycleStage, LifecycleState, LinkKind, ListEntitiesQuery,
    ListEntityTypesQuery, ListExtractorsQuery, ListRelationsQuery, ListSessionsQuery,
    ListSpacesQuery, ListStatementsQuery, MemoryKind, MemoryLifecycle, MemoryListDir,
    MemoryListPipeline, MemoryListQuery, MemoryListSort, MemoryListState,
    MemoryPipelineFailureCause, MemoryPipelineStage, MemoryPipelineSummary, MemoryTotal, Modality,
    OpenRelationLabel, Polarity, PredicateResolution, QuantityBoundView, QuantityValue,
    QuestionView, RecallCell, RecallClaimRelation, RecallInput, RecallPropertyCardinality,
    Recurrence, ResolveEntityInput, RetrieverName, SchemaGetQuery, SchemaRederivationState,
    SchemaReplaceInput, SchemaUploadInput, SchemaValidateInput, ShapeDisposition, SimilarQuery,
    Source, SourceAttachment, SourceContext, SourceSegment, SpaceCounts, Span, StageKind,
    StatementObject, StatementValue, StepDirection, StructuralSlot, SubscribeQuery, TimeBound,
    TimePoint, TimePrecision, TombstoneReason, TraverseInput, TrustTier, UnknownReason, WaitMode,
    Want, Zone, ZoneOffset,
};
use serde_json::{json, Value};
use tokio::io::{AsyncReadExt, AsyncWriteExt};
use tokio::net::TcpListener;

/// One request as the server saw it.
#[derive(Clone, Debug)]
struct Seen {
    method: String,
    path: String,
    auth: Option<String>,
    space: Option<String>,
    idempotency_key: Option<String>,
    body: String,
}

#[derive(Default)]
struct State {
    seen: Vec<Seen>,
    /// Queued replies, consumed in order: `(status, body)`.
    replies: Vec<(u16, String)>,
    /// Memory id already stored for a given text, when this edge applies the
    /// dedup rule. `None` leaves replies entirely to the queue.
    deduped: Option<HashMap<String, String>>,
    /// Memory ids handed out so far, so each fresh write gets its own.
    minted: u32,
}

struct MockEdge {
    base_url: String,
    state: Arc<Mutex<State>>,
}

impl MockEdge {
    fn seen(&self) -> Vec<Seen> {
        self.state.lock().expect("state lock").seen.clone()
    }
}

/// Boot the mock edge with a queue of canned replies. Requests past the end of
/// the queue get `200 {}`.
async fn mock_edge(replies: Vec<(u16, &str)>) -> MockEdge {
    mock_edge_with(replies, false).await
}

/// Boot a mock edge that applies this route's dedup rule as well as serving
/// the queue: see [`dedup_reply`]. The write is recorded before the queue is
/// consulted, so a queued failure models a reply lost after the write landed.
async fn dedup_edge(replies: Vec<(u16, &str)>) -> MockEdge {
    mock_edge_with(replies, true).await
}

async fn mock_edge_with(replies: Vec<(u16, &str)>, dedup: bool) -> MockEdge {
    let listener = TcpListener::bind("127.0.0.1:0").await.expect("bind");
    let addr = listener.local_addr().expect("local_addr");
    let state = Arc::new(Mutex::new(State {
        seen: Vec::new(),
        deduped: dedup.then(HashMap::new),
        minted: 0,
        replies: replies
            .into_iter()
            .map(|(s, b)| (s, b.to_string()))
            .collect(),
    }));

    let served = Arc::clone(&state);
    tokio::spawn(async move {
        loop {
            let Ok((mut sock, _)) = listener.accept().await else {
                return;
            };
            let state = Arc::clone(&served);
            tokio::spawn(async move {
                let mut buf = Vec::new();
                let mut chunk = [0u8; 4096];
                // Read until the header block ends, then until Content-Length
                // bytes of body have arrived.
                let head_end = loop {
                    let n = match sock.read(&mut chunk).await {
                        Ok(0) | Err(_) => return,
                        Ok(n) => n,
                    };
                    buf.extend_from_slice(&chunk[..n]);
                    if let Some(i) = find(&buf, b"\r\n\r\n") {
                        break i + 4;
                    }
                };
                let head = String::from_utf8_lossy(&buf[..head_end]).to_string();
                let want: usize = header(&head, "content-length")
                    .and_then(|v| v.trim().parse().ok())
                    .unwrap_or(0);
                while buf.len() < head_end + want {
                    let n = match sock.read(&mut chunk).await {
                        Ok(0) | Err(_) => break,
                        Ok(n) => n,
                    };
                    buf.extend_from_slice(&chunk[..n]);
                }

                let mut lines = head.lines();
                let request_line = lines.next().unwrap_or_default();
                let mut parts = request_line.split_whitespace();
                let seen = Seen {
                    method: parts.next().unwrap_or_default().to_string(),
                    path: parts.next().unwrap_or_default().to_string(),
                    auth: header(&head, "authorization"),
                    space: header(&head, "x-brain-space"),
                    idempotency_key: header(&head, "idempotency-key"),
                    body: String::from_utf8_lossy(&buf[head_end..]).to_string(),
                };

                let (status, body) = {
                    let mut st = state.lock().expect("state lock");
                    let sent = seen.body.clone();
                    st.seen.push(seen);
                    // The write is applied first and the queue second, so a
                    // queued failure loses the reply to a write that landed.
                    let applied = dedup_reply(&mut st, &sent);
                    if st.replies.is_empty() {
                        applied.unwrap_or_else(|| (200, "{}".to_string()))
                    } else {
                        st.replies.remove(0)
                    }
                };

                // A 429 whose body names a throttle, or a monthly quota with
                // its reset time, carries a cool-off hint; a 429 that names a
                // bare refusal carries none, so scripted bodies let tests
                // choose between the two.
                let retry_header = if status == 429
                    && (body.contains("rate_limited") || body.contains("resets_at"))
                {
                    "retry-after: 0\r\n"
                } else {
                    ""
                };
                let content_type = if status >= 400 && body.contains(r#""type":"about:blank""#) {
                    "application/problem+json"
                } else if body.starts_with("event: lifecycle\n") {
                    "text/event-stream"
                } else {
                    "application/json"
                };
                let resp = format!(
                    "HTTP/1.1 {status} X\r\ncontent-type: {content_type}\r\n\
                     brain-server-request-id: 0000000000000000000000000000002a\r\n\
                     {retry_header}content-length: {}\r\nconnection: close\r\n\r\n{body}",
                    body.len()
                );
                let _ = sock.write_all(resp.as_bytes()).await;
                let _ = sock.shutdown().await;
            });
        }
    });

    MockEdge {
        base_url: format!("http://{addr}"),
        state,
    }
}

fn find(haystack: &[u8], needle: &[u8]) -> Option<usize> {
    haystack.windows(needle.len()).position(|w| w == needle)
}

/// The dedup rule the edge applies to a memory write, used as these tests'
/// oracle: a body that asks for dedup and repeats text already stored returns
/// the first memory's id with `was_deduplicated` set and stores nothing new,
/// while a body that opts out stores a fresh memory every time. A body that
/// carries no `deduplicate` field is deduped: that is the edge's default.
/// `None` when this edge does not apply the rule.
fn dedup_reply(st: &mut State, sent: &str) -> Option<(u16, String)> {
    st.deduped.as_ref()?;
    let text = json_string_field(sent, "text").unwrap_or_default();
    let asked = !sent.contains(r#""deduplicate":false"#);
    if asked {
        if let Some(id) = st.deduped.as_ref().and_then(|d| d.get(&text)) {
            return Some((200, encode_reply(&id.clone(), true)));
        }
    }
    st.minted += 1;
    let id = format!("mem-{}", st.minted);
    if asked {
        st.deduped
            .as_mut()
            .expect("dedup store")
            .insert(text, id.clone());
    }
    Some((200, encode_reply(&id, false)))
}

/// The `EncodeResponseDto` fields after `auto_edges_added`, for an
/// acknowledged write with no trace.
const ENCODE_TAIL: &str = r#""lsn":"9","space_id":"0190a8b2-7c3d-7e4f-8a1b-2c3d4e5f6a7b",
    "session_id":null,"edges_out_count":0,"embedding_model_fp":"00112233445566778899aabbccddeeff",
    "pending_stages":["embedding","auto_edge","extractor"],"has_active_schema":false,
    "processing_lag":0"#;

/// An empty `passages` `RecallResponseDto` body.
const RECALL_EMPTY: &str = r#"{"shape":"passages","evidence_complete":true,"checked_answer":null,"memories":[],
    "shape_disposition":"not_declared","relevance":"matched","claims":[],"sets":[],"paths":[],"is_final":true,
    "cumulative_count":0,"settled_through_lsn":"0","accepted_write_lsn":"0"}"#;

/// An `EncodeResponseDto` body naming one memory.
fn encode_reply(memory_id: &str, was_deduplicated: bool) -> String {
    format!(
        r#"{{"memory_id":"{memory_id}","was_deduplicated":{was_deduplicated},"salience":0.5,
            "kind":"episodic","ingested_at":"7","auto_edges_added":0,{ENCODE_TAIL}}}"#
    )
}

/// One top-level JSON string field, read without a parser. The test bodies
/// carry no escapes.
fn json_string_field(body: &str, name: &str) -> Option<String> {
    let needle = format!("\"{name}\":\"");
    let rest = &body[body.find(&needle)? + needle.len()..];
    Some(rest[..rest.find('"')?].to_string())
}

fn header(head: &str, name: &str) -> Option<String> {
    head.lines()
        .skip(1)
        .find_map(|l| {
            l.split_once(':')
                .filter(|(k, _)| k.eq_ignore_ascii_case(name))
        })
        .map(|(_, v)| v.trim().to_string())
}

const API_KEY: &str = "brain_test-key";

fn client(edge: &MockEdge) -> BrainHttpClient {
    // No sleeping in tests: the schedule is asserted separately from the
    // decision to retry.
    BrainHttpClient::new(API_KEY, &edge.base_url).with_retry_policy(HttpRetryPolicy::new(
        3,
        Duration::ZERO,
        Duration::ZERO,
    ))
}

const WHOAMI: &str = r#"{"namespace":"ns","space_id":"00000000-0000-0000-0000-000000000000",
  "space":"notes",
  "permissions":{"can_encode":true,"can_recall":true,"can_plan":true,
  "can_reason":true,"can_forget":true,"can_admin":false,"can_resolve":true}}"#;

fn civil_clock(day: u8, minute: u8) -> CivilDateTime {
    CivilDateTime {
        year: 2022,
        month: 11,
        day,
        hour: 0,
        minute,
        second: 0,
        nanosecond: 0,
    }
}

fn civil_minute() -> CreatedAt {
    CreatedAt {
        value: TimePoint::Civil(civil_clock(11, 6)),
        precision: TimePrecision::Minute,
        zone: Some(Zone::Floating),
    }
}

const INSPECT: &str = r#"{"memory_id":"1","text":"the kettle whistled",
  "sections":{
    "links":{"items":[
      {"kind":"caused","direction":"outgoing","peer":"2","weight":0.8,"created_at_unix_nanos":3},
      {"kind":"caused","direction":"incoming","peer":"3","weight":0.7,"created_at_unix_nanos":4,"annotation":"earlier"}],
      "total":null,"truncated":true},
    "statements":{"items":[{"id":"s1","subject":"e1","predicate":"whistled",
      "object":{"kind":"entity","id":"e2"},"polarity":"positive","kind":"event","confidence":0.9,"state":"current",
      "valid_from":3,"valid_to":null,"assertion_times":[],"superseded_by":null,"templated_questions":["What whistled?"]}],"total":1,"truncated":false},
    "entities":{"items":[{"id":"e1","name":"kettle","type_qname":"brain:Thing","kind":"thing","aliases":[]}],
      "total":1,"truncated":false},
    "questions":{"items":[{"ordinal":0,"text":"What whistled?","source":"hyde",
      "answer_range":{"start":0,"end":10}},{"ordinal":1,"text":"When?","source":"turn"}],
      "total":2,"truncated":false},
    "keywords":{"items":[{"field":"text","term":"kettle","ranges":[{"start":4,"end":10}]}],
      "total":1,"truncated":false},
    "indexing":{"items":[{"index":"text","state":"settled","at":3}],"total":1,"truncated":false},
    "exchange":{"items":[{"memory_id":"1","text":"the kettle whistled","ingested_at":"3",
      "creator":null,"matched":true}],"total":1,"truncated":false}
  },"pending":["relations"]}"#;

const ENTITY: &str = r#"{"entity_id":"e1","entity_type_id":7,
  "canonical_name":"Ada Lovelace","aliases":["Ada"],"mention_count":3,
  "created_at_unix_nanos":1,"updated_at_unix_nanos":2,"merged_into":null}"#;

const ENTITIES: &str = r#"{"entities":[{"entity_id":"e1","entity_type_id":7,
  "canonical_name":"Ada Lovelace","aliases":["Ada"],"mention_count":3,
  "created_at_unix_nanos":1,"updated_at_unix_nanos":2,"merged_into":null}],"count":1}"#;

const RELATION: &str = r#"{"relation_id":"r1","relation_type":"works_at","open_label":null,
  "symmetric":false,"evidence":{"assertion_times":[],"count":1,"sources":[{"memory_id":"42","assertion_id":null}]},
  "from_entity":"e1","from_name":"Ada Lovelace","from_kind":"person",
  "to_entity":"e2","to_name":null,"to_kind":null,
  "record":{"confidence":0.9,"valid_from_unix_nanos":1,
  "valid_to_unix_nanos":0,"tombstoned":false,"properties":null,
  "version":1,"superseded_by":null,"supersedes":null,"chain_root":"r1","extractor_id":4,
  "extracted_at_unix_nanos":77,"tombstoned_at_unix_nanos":0},
  "polarity":"negative","modality":"scheduled","recurrence":"single"}"#;

const STATEMENT: &str = r#"{"statement_id":"s1","assertion_times":[],"kind":"Fact","subject":"e1",
  "subject_name":"Ada Lovelace","subject_kind":"person",
  "predicate":"knows","object":{"kind":"entity","id":"e2"},"object_name":"Charles Babbage",
  "object_kind":null,"polarity":"negative","confidence":0.9,
  "state":"current","event_at_unix_nanos":1,"valid_from_unix_nanos":2,"valid_to_unix_nanos":0,
  "evidence":["340282366920938463463374607431768211455"],
  "tombstoned":false}"#;

const STATEMENTS: &str = r#"{"statements":[
  {"statement_id":"s1","assertion_times":[],"kind":"Fact","subject":"e1","predicate":"knows",
   "object":{"kind":"entity","id":"e2"},"polarity":"positive","confidence":0.9,"state":"current",
   "evidence":["42"],"event_at_unix_nanos":1,
   "valid_from_unix_nanos":2,"valid_to_unix_nanos":0,"tombstoned":false},
  {"statement_id":"s2","assertion_times":[],"kind":"Preference","subject":"e1","predicate":"drinks",
   "object":{"kind":"value","value":{"type":"text","value":"tea"}},"polarity":"positive","confidence":0.8,
   "state":"superseded","evidence":[],"event_at_unix_nanos":1,"valid_from_unix_nanos":2,"valid_to_unix_nanos":0,
   "tombstoned":false}],"count":2}"#;

const ENTITY_REDIRECTED: &str = r#"{"entity_id":"e9","entity_type_id":7,
  "canonical_name":"Ada Lovelace","aliases":["Ada"],"attributes":"0badc0de",
  "mention_count":3,"created_at_unix_nanos":1,"updated_at_unix_nanos":2,
  "merged_into":null,"resolved_from":["e1","e5"],"duplicate_candidates":["e3"]}"#;

const RELATION_SUCCESSOR: &str = r#"{"relation_id":"r2","relation_type":"works_at",
  "open_label":null,"symmetric":false,"evidence":{"assertion_times":[],"count":0,"sources":[]},
  "from_entity":"e1","to_entity":"e2",
  "record":{"confidence":0.9,"valid_from_unix_nanos":1,
  "valid_to_unix_nanos":0,"properties":"0badc0de",
  "version":2,"superseded_by":null,"supersedes":"r1","chain_root":"r1",
  "extractor_id":4,"extracted_at_unix_nanos":77,"tombstoned_at_unix_nanos":0,
  "tombstoned":false},"polarity":"negative","modality":"permitted","recurrence":"single"}"#;

const STATEMENT_SUCCESSOR: &str = r#"{"statement_id":"s2","assertion_times":[],"kind":"Fact","subject":"e1",
  "predicate":"knows","object":{"kind":"entity","id":"e2"},"polarity":"positive","confidence":0.9,
  "state":"current","event_at_unix_nanos":1,"valid_from_unix_nanos":2,"valid_to_unix_nanos":0,
  "evidence":[],
  "tombstoned":false,"version":2,"superseded_by":null,"supersedes":"s1",
  "chain_root":"s1","extractor_id":4,"extracted_at_unix_nanos":77,
  "schema_version":3,"tombstoned_at_unix_nanos":0,"tombstone_reason":"none"}"#;

/// Assert the edge saw exactly one request, and that it was `method path`.
/// `path` includes the query string, which is the point for the read routes:
/// a filter that never reaches the wire is a filter that silently does nothing.
#[track_caller]
fn assert_route(edge: &MockEdge, method: &str, path: &str) {
    let seen = edge.seen();
    assert_eq!(seen.len(), 1, "expected exactly one request");
    assert_eq!(
        (seen[0].method.as_str(), seen[0].path.as_str()),
        (method, path)
    );
}

/// The single request's path, for the cases that assert on parts of a query
/// string rather than the whole of it.
#[track_caller]
fn path_of(edge: &MockEdge) -> String {
    let seen = edge.seen();
    assert_eq!(seen.len(), 1, "expected exactly one request");
    seen[0].path.clone()
}

// --- routing and auth ------------------------------------------------------

#[tokio::test]
async fn encode_posts_to_the_right_route_carrying_the_key() {
    let reply = format!(
        r#"{{"memory_id":"42","was_deduplicated":false,"salience":0.5,"kind":"episodic",
            "ingested_at":"7","auto_edges_added":1,{ENCODE_TAIL}}}"#
    );
    let edge = mock_edge(vec![(200, &reply)]).await;

    let out = client(&edge)
        .encode(&brain_db_sdk::http::EncodeInput {
            text: "the sky is teal".to_string(),
            ..Default::default()
        })
        .await
        .expect("encode");

    let seen = edge.seen();
    assert_eq!(seen.len(), 1);
    assert_eq!(
        (seen[0].method.as_str(), seen[0].path.as_str()),
        ("POST", "/v1/memories")
    );
    assert_eq!(
        seen[0].auth.as_deref(),
        Some(format!("Bearer {API_KEY}").as_str()),
        "the API key must ride every request"
    );
    assert!(seen[0].body.contains("the sky is teal"));
    let body: Value = serde_json::from_str(&seen[0].body).unwrap();
    assert!(body.get("source_context").is_none());
    // The defaults ask for the edge's defaults by omission.
    assert!(!seen[0].body.contains("wait"), "{}", seen[0].body);
    assert!(
        !seen[0].body.contains("allow_duplicates"),
        "{}",
        seen[0].body
    );
    assert_eq!(out.memory_id, "42");
    assert_eq!(out.auto_edges_added, 1);
    assert_eq!(out.lsn, 9);
    assert_eq!(
        out.pending_stages,
        vec![
            StageKind::Embedding,
            StageKind::AutoEdge,
            StageKind::Extractor
        ]
    );
    assert_eq!(out.processing_lag, 0);
    assert_eq!(out.embedding_model_fp, "00112233445566778899aabbccddeeff");
    assert_eq!(out.kind, MemoryKind::Episodic);
    assert_eq!(out.ingested_at, 7);
    assert!(out.trace.is_none());
}

#[tokio::test]
async fn encode_sends_wait_and_allow_duplicates_when_set() {
    let reply = format!(
        r#"{{"memory_id":"42","was_deduplicated":false,"salience":0.5,"kind":"episodic",
            "ingested_at":"7","auto_edges_added":0,{ENCODE_TAIL}}}"#
    );
    let edge = mock_edge(vec![(200, &reply)]).await;
    client(&edge)
        .encode(&brain_db_sdk::http::EncodeInput {
            text: "t".to_string(),
            wait: WaitMode::Derived,
            allow_duplicates: true,
            ..Default::default()
        })
        .await
        .expect("encode");
    let body: serde_json::Value = serde_json::from_str(&edge.seen()[0].body).unwrap();
    assert_eq!(body["wait"], "derived");
    assert_eq!(body["allow_duplicates"], true);
}

#[tokio::test]
async fn memory_http_roundtrip_sends_source_provenance_and_reads_the_ingestion_clock() {
    let reply = format!(
        r#"{{"memory_id":"42","was_deduplicated":false,"salience":0.5,"kind":"episodic",
            "ingested_at":"1700000000000000002","auto_edges_added":0,{ENCODE_TAIL}}}"#
    );
    let edge = mock_edge(vec![(200, &reply)]).await;
    let output = client(&edge)
        .encode(&brain_db_sdk::http::EncodeInput {
            text: "Arrived yesterday.".into(),
            source_context: Some(SourceContext {
                created_at: Some(civil_minute()),
                creator: Some("Nate".into()),
                submitter: Some("archive-import".into()),
                audience: vec![
                    AudienceMember {
                        agent: "Joanna".into(),
                        primary: true,
                    },
                    AudienceMember {
                        agent: "Mira".into(),
                        primary: false,
                    },
                ],
                source: Some(Source {
                    id: Some("note-42".into()),
                    title: None,
                    part_of: Some("weekly-notes".into()),
                }),
                attachments: vec![SourceAttachment {
                    text: "Observation".into(),
                    media_type: "image/png".into(),
                }],
                lang: Some("en".into()),
                region: Some("US".into()),
                segments: vec![SourceSegment {
                    span: Span { start: 0, end: 7 },
                    created_at: None,
                    creator: Some("Nate".into()),
                }],
                source_kind: Some(brain_db_sdk::http::SourceKindWire::ConversationTurn),
                creator_kind: Some(brain_db_sdk::http::AgentKindWire::Person),
                participants: vec!["Joanna".into(), "Nate".into()],
                audience_group: None,
                on_behalf_of: None,
                organization: Some("Acme".into()),
            }),
            ..Default::default()
        })
        .await
        .expect("encode");
    assert_eq!(output.memory_id, "42");
    assert_eq!(output.ingested_at, REPORT_INGESTED_AT);
    assert_route(&edge, "POST", "/v1/memories");
    let body: Value = serde_json::from_str(&edge.seen()[0].body).unwrap();
    assert_eq!(
        body,
        json!({
            "text": "Arrived yesterday.",
            "source_context": {
                "created_at": {"value": {"civil": {"year": 2022, "month": 11, "day": 11, "hour": 0,
                    "minute": 6, "second": 0, "nanosecond": 0}}, "precision": "minute", "zone": "floating"},
                "creator": "Nate",
                "submitter": "archive-import",
                "audience": [{"agent": "Joanna", "primary": true}, {"agent": "Mira", "primary": false}],
                "source": {"id": "note-42", "part_of": "weekly-notes"},
                "attachments": [{"text": "Observation", "media_type": "image/png"}],
                "lang": "en",
                "region": "US",
                "segments": [{"span": {"start": 0, "end": 7}, "creator": "Nate"}],
                "source_kind": "conversation_turn",
                "creator_kind": "person",
                "participants": ["Joanna", "Nate"],
                "organization": "Acme"
            }
        })
    );
}

#[tokio::test]
async fn encode_sends_client_request_id_only_when_set() {
    let reply = encode_reply("42", false);
    let edge = mock_edge(vec![(200, &reply), (200, &reply)]).await;
    let client = client(&edge);
    for client_request_id in [Some("client-42".into()), None] {
        let encoded = client
            .encode(&brain_db_sdk::http::EncodeInput {
                text: "kettle".into(),
                client_request_id,
                ..Default::default()
            })
            .await
            .expect("encode");
        assert_eq!(
            encoded.session_id, None,
            "a sessionless write has no session"
        );
    }
    let seen = edge.seen();
    let with_id: serde_json::Value = serde_json::from_str(&seen[0].body).unwrap();
    assert_eq!(with_id["client_request_id"], "client-42");
    let without_id: serde_json::Value = serde_json::from_str(&seen[1].body).unwrap();
    assert!(without_id.get("client_request_id").is_none());
}

#[tokio::test]
async fn forget_decodes_a_restore_deadline_and_null() {
    for (restore_until, expected) in [
        ("1765000000000000000", Some(1_765_000_000_000_000_000)),
        ("null", None),
    ] {
        let reply = format!(
            r#"{{"memory_id":"42","was_already_forgotten":false,"edges_removed":0,"restore_until":{restore_until}}}"#
        );
        let edge = mock_edge(vec![(200, &reply)]).await;
        let out = client(&edge)
            .forget(&ForgetInput {
                memory_id: "42".into(),
                hard: expected.is_none(),
            })
            .await
            .expect("forget");
        assert_eq!(out.restore_until, expected);
        assert_route(&edge, "DELETE", "/v1/memories");
    }
}

/// whoami names the space by the deployment's id and its human-readable name;
/// session results carry the deployment's id only. Brain's storage id never
/// appears.
#[tokio::test]
async fn whoami_and_session_results_name_the_space_by_its_deployment_id() {
    const ID: &str = "00000000-0000-0000-0000-000000000000";
    let edge = mock_edge(vec![(200, WHOAMI)]).await;
    let me = client(&edge).whoami().await.expect("whoami");
    assert_eq!(me.space_id, ID);
    assert_eq!(me.space, "notes");

    let ids = format!(r#""space_id":"{ID}""#);
    let provisioned = format!(
        r#"{{{ids},"session_id":"18446744073709551615","created":true,"created_at_unix_nanos":0,
        "last_active_unix_nanos":0,"memory_count":0}}"#
    );
    let listed = format!(r#"{{"data":[],"meta":{{{ids}}}}}"#);
    let erased = format!(r#"{{{ids},"session_id":"7","existed":true,"memories_forgotten":0}}"#);
    let edge = mock_edge(vec![(200, &provisioned), (200, &listed), (200, &erased)]).await;
    let c = client(&edge);
    let p = c
        .create_session(&CreateSessionInput {
            session_id: u64::MAX,
            title: None,
        })
        .await
        .expect("create");
    assert_eq!(p.space_id, ID);
    assert_eq!(p.session_id, u64::MAX);
    let body: serde_json::Value = serde_json::from_str(&edge.seen()[0].body).expect("JSON body");
    assert_eq!(body["session_id"], "18446744073709551615");
    let l = c
        .list_sessions(&ListSessionsQuery::default())
        .await
        .expect("list");
    assert_eq!(l.meta.space_id, ID);
    let e = c
        .delete_session(7, &DeleteSessionQuery::default())
        .await
        .expect("delete");
    assert_eq!(e.space_id, ID);
}

#[tokio::test]
async fn whoami_and_capabilities_are_gets() {
    // A wrong path is a 404 against a real edge and silence against a mock, so
    // the route each verb uses is asserted directly.
    let edge = mock_edge(vec![(200, WHOAMI)]).await;
    client(&edge).whoami().await.expect("whoami");
    let seen = edge.seen();
    assert_eq!(
        (seen[0].method.as_str(), seen[0].path.as_str()),
        ("GET", "/v1/whoami")
    );

    let edge = mock_edge(vec![(200, "{}")]).await;
    let _ = client(&edge).capabilities().await;
    let seen = edge.seen();
    assert_eq!(
        (seen[0].method.as_str(), seen[0].path.as_str()),
        ("GET", "/v1/capabilities")
    );
}

#[tokio::test]
async fn memories_http_list_decodes_optional_source_and_redacts_key_id() {
    let edge = mock_edge(vec![(200, r#"{"data":[{
        "memory_id":"1","text":"kettle","kind":"episodic","session_id":"7",
        "space_id":"space-a","ingested_at":"1",
        "lifecycle":{"state":"superseded","superseded_by":"2"},
        "salience_now":0.25,"salience_initial":0.5,
        "counts":{"state":"exact","value":{"statements":0,"entities":0,"people":0,"relations":0,"links_in":0,"links_out":0}},
        "pipeline":{"state":"failed","stage":"extraction","cause":"retry_exhausted"},
        "source":{"client_request_id":"request-1","key_id":"00000000-0000-4000-8000-000000000001"}
    },{
        "memory_id":"2","text":"tea","kind":"episodic","session_id":"7",
        "space_id":"space-a","ingested_at":"2",
        "lifecycle":{"state":"superseded","superseded_by":"3"},
        "salience_now":0.25,"salience_initial":0.5,
        "counts":{"state":"exact","value":{"statements":0,"entities":0,"people":0,"relations":0,"links_in":0,"links_out":0}},
        "pipeline":{"state":"failed","stage":"extraction","cause":"retry_exhausted"}
    }],"meta":{"total":{"exactness":"exact","value":2}}}"#)])
    .await;
    let page = client(&edge)
        .memory_list(&MemoryListQuery::default())
        .await
        .expect("list page");

    assert_eq!(page.data.len(), 2);
    let row = &page.data[0];
    let source = row.source.as_ref().expect("source attribution");
    let key_id = "00000000-0000-4000-8000-000000000001";
    assert_eq!(source.client_request_id.as_deref(), Some("request-1"));
    assert_eq!(source.key_id.as_deref(), Some(key_id));
    assert!(!format!("{row:?}").contains(key_id));
    assert!(page.data[1].source.is_none());
}

#[tokio::test]
async fn memories_http_list_refuses_non_decimal_session_id() {
    let edge = mock_edge(vec![(200, r#"{"data":[{
        "memory_id":"1","text":"kettle","kind":"episodic","session_id":"08",
        "space_id":"space-a","ingested_at":"1",
        "lifecycle":{"state":"superseded","superseded_by":"2"},
        "salience_now":0.25,"salience_initial":0.5,
        "counts":{"state":"exact","value":{"statements":0,"entities":0,"people":0,"relations":0,"links_in":0,"links_out":0}},
        "pipeline":{"state":"failed","stage":"extraction","cause":"retry_exhausted"}
    }],"meta":{"total":{"exactness":"exact","value":1}}}"#)])
    .await;
    let error = client(&edge)
        .memory_list(&MemoryListQuery::default())
        .await
        .expect_err("invalid session identifier must fail the page");
    assert_eq!(error.code, "protocol");
    assert!(
        error
            .message
            .contains("expected an unsigned decimal string"),
        "{error}"
    );
}

#[tokio::test]
async fn encode_refuses_numeric_lsn() {
    let response = encode_reply("42", false).replace(r#""lsn":"9""#, r#""lsn":7"#);
    let edge = mock_edge(vec![(200, &response)]).await;
    let error = client(&edge)
        .encode(&brain_db_sdk::http::EncodeInput {
            text: "the sky is teal".into(),
            ..Default::default()
        })
        .await
        .expect_err("a numeric LSN must fail the encode response");
    assert_eq!(error.code, "protocol");
    assert!(error.message.contains("expected a string"), "{error}");
}

// --- the routes added from contract/http-routes.json -----------------------
//
// One assertion per route: the method and the path the edge actually serves.
// These are transcriptions of a manifest, and a transcription error (a route
// off by a path segment, a filter that never makes it into the query string)
// is invisible without them — the mock answers everything, and a real edge
// answers a wrong path with a 404 that reads like an empty result.

#[tokio::test]
async fn memories_http_get_detail() {
    let detail = r#"{
        "memory_id":"340282366920938463463374607431768211455",
        "text":"kettle","kind":"episodic","space_id":"space-a",
        "session_id":"9007199254740993","lifecycle":{"state":"current"},
        "ingested_at":"12",
        "salience_now":0.25,"salience_initial":0.5,
        "counts":{"state":"exact","value":{"statements":1,"entities":1,"people":1,"relations":0,"links_in":0,"links_out":0}},
        "text_len":6,"lsn":"7","stored_at":12,
        "pipeline":{"settled":false,"halted":true,"stages":[
            {"stage":"extraction","state":"failed","cause":"retry_exhausted","attempt":2,"at":13}
        ]}
    }"#;
    let numeric_lsn = detail.replace(r#""lsn":"7""#, r#""lsn":7"#);
    let edge = mock_edge(vec![
        (503, r#"{"code":"engine.unavailable","detail":"shard restarting"}"#),
        (200, detail),
        (200, &numeric_lsn),
        (404, r#"{"type":"about:blank","title":"Not found","status":404,"code":"resource.not_found","detail":"no such memory","instance":"/v1/memories/42","trace_id":"trace-42"}"#),
    ]).await;
    let client = client(&edge);
    let detail = client
        .memory_get("42")
        .await
        .expect("memory detail after retry");
    assert_eq!(detail.memory_id, u128::MAX.to_string());
    assert_eq!(detail.session_id, Some(9_007_199_254_740_993));
    assert_eq!(detail.lsn, 7);
    assert_eq!(detail.ingested_at, 12);
    assert!(detail.created_at.is_none());
    assert_eq!(detail.lifecycle, MemoryLifecycle::Current);
    let Known::Exact { value: counts } = detail.counts else {
        panic!("expected exact memory row counts");
    };
    assert_eq!(counts.people, 1);
    let pipeline = detail.pipeline.expect("pipeline detail");
    assert_eq!(pipeline.stages[0].attempt, 2);
    assert_eq!(
        pipeline.stages[0].state,
        MemoryPipelineStageState::Failed {
            cause: MemoryPipelineFailureCause::RetryExhausted,
        }
    );

    let error = client.memory_get("42").await.expect_err("numeric LSN");
    assert_eq!(error.code, "protocol");

    let error = client.memory_get("42").await.expect_err("missing memory");
    assert_eq!(error.status, 404);
    assert_eq!(error.code, "resource.not_found");
    assert_eq!(error.message, "no such memory");

    let seen = edge.seen();
    assert_eq!(seen.len(), 4);
    for request in seen {
        assert_eq!(request.method, "GET");
        assert_eq!(request.path, "/v1/memories/42");
    }
}

#[tokio::test]
async fn memories_http_get_detail_refuses_an_invalid_ingestion_clock() {
    let detail: Value = serde_json::from_str(
        r#"{
        "memory_id":"42","text":"kettle","kind":"episodic","space_id":"space-a",
        "session_id":"1","lifecycle":{"state":"current"},"ingested_at":"12",
        "salience_now":0.25,"salience_initial":0.5,
        "counts":{"state":"unknown","reason":"not_computed"},
        "text_len":6,"lsn":"7","stored_at":12,"pipeline":null
    }"#,
    )
    .unwrap();
    let mut invalid = Vec::new();
    for clock in [
        json!(1_700_000_000_000_000_002_u64),
        json!("18446744073709551616"),
    ] {
        let mut body = detail.clone();
        body["ingested_at"] = clock;
        invalid.push(body.to_string());
    }
    let mut missing = detail.clone();
    missing.as_object_mut().unwrap().remove("ingested_at");
    invalid.push(missing.to_string());
    for reply in invalid {
        let edge = mock_edge(vec![(200, &reply)]).await;
        let error = client(&edge)
            .with_retry_policy(HttpRetryPolicy::none())
            .memory_get("42")
            .await
            .expect_err("invalid ingestion clock");
        assert_eq!(error.code, "protocol", "{error}");
    }
}

#[tokio::test]
async fn memories_http_reextract() {
    let edge = mock_edge(vec![
        (
            503,
            r#"{"code":"engine.unavailable","detail":"shard restarting"}"#,
        ),
        (
            200,
            r#"{"memory_id":"42","outcome":"queued","write_lsn":"7"}"#,
        ),
        (
            200,
            r#"{"memory_id":"42","outcome":"already_extracted","write_lsn":"0"}"#,
        ),
        (
            200,
            r#"{"memory_id":"42","outcome":"queued","write_lsn":7}"#,
        ),
        (
            200,
            r#"{"memory_id":"42","outcome":"unknown","write_lsn":"7"}"#,
        ),
    ])
    .await;
    let client = client(&edge);
    let queued = client
        .memory_reextract("42/other")
        .await
        .expect("queued after retry");
    assert_eq!(queued.memory_id, "42");
    assert_eq!(queued.outcome, MemoryReextractOutcome::Queued);
    assert_eq!(queued.write_lsn, 7);
    let repeated = client
        .memory_reextract("42/other")
        .await
        .expect("already extracted");
    assert_eq!(repeated.outcome, MemoryReextractOutcome::AlreadyExtracted);
    let error = client
        .memory_reextract("42/other")
        .await
        .expect_err("numeric write LSN");
    assert_eq!(error.code, "protocol");
    assert!(error.message.contains("expected a string"), "{error}");
    let error = client
        .memory_reextract("42/other")
        .await
        .expect_err("unknown outcome");
    assert_eq!(error.code, "protocol");

    let seen = edge.seen();
    assert_eq!(seen.len(), 5);
    for request in seen {
        assert_eq!(request.method, "POST");
        assert_eq!(request.path, "/v1/memories/42%2Fother/reextract");
        assert_eq!(request.body, "");
    }
}

#[tokio::test]
async fn memories_http_restore() {
    let edge = mock_edge(vec![
        (503, r#"{"code":"engine.unavailable","detail":"shard restarting"}"#),
        (200, r#"{"memory_id":"42","outcome":"restored"}"#),
        (200, r#"{"memory_id":"42","outcome":"already_active"}"#),
        (200, r#"{"memory_id":"42","outcome":"unknown"}"#),
        (404, r#"{"type":"about:blank","title":"Not found","status":404,"code":"resource.not_found","detail":"no such memory","instance":"/v1/memories/{id}/restore","trace_id":"trace-42"}"#),
    ]).await;
    let client = client(&edge);
    let restored = client
        .memory_restore("42/other")
        .await
        .expect("restored after retry");
    assert_eq!(restored.memory_id, "42");
    assert_eq!(restored.outcome, MemoryRestoreOutcome::Restored);
    let repeated = client
        .memory_restore("42/other")
        .await
        .expect("already active");
    assert_eq!(repeated.outcome, MemoryRestoreOutcome::AlreadyActive);
    let error = client
        .memory_restore("42/other")
        .await
        .expect_err("unknown outcome");
    assert_eq!(error.code, "protocol");
    let error = client
        .memory_restore("42/other")
        .await
        .expect_err("missing memory");
    assert_eq!(error.status, 404);
    assert_eq!(error.code, "resource.not_found");

    let seen = edge.seen();
    assert_eq!(seen.len(), 5);
    for request in seen {
        assert_eq!(request.method, "POST");
        assert_eq!(request.path, "/v1/memories/42%2Fother/restore");
        assert_eq!(request.body, "");
    }
}

#[tokio::test]
async fn memories_http_feedback() {
    let edge = mock_edge(vec![
        (503, r#"{"code":"engine.unavailable","detail":"shard restarting"}"#),
        (200, r#"{"recorded":1,"unknown":["340282366920938463463374607431768211455"],
            "wrong_claims":["0190a8b2-7c3d-7e4f-8a1b-2c3d4e5f6a7b"],
            "recorded_at_unix_nanos":1792843455566064875}"#),
        (200, r#"{"recorded":1,"unknown":[42],"wrong_claims":[],"recorded_at_unix_nanos":1}"#),
        (400, r#"{"type":"about:blank","title":"Bad Request","status":400,"code":"request.invalid","detail":"items: must hold 1 to 64 distinct memories","instance":"/v1/memories/feedback","trace_id":"trace-42"}"#),
    ]).await;
    let client = client(&edge)
        .with_idempotency_key("feedback-42")
        .expect("valid key");
    let input = MemoryFeedbackInput {
        items: vec![
            MemoryFeedbackItem {
                memory_id: "42".into(),
                verdict: MemoryFeedbackVerdict::Used,
                statement_id: None,
            },
            MemoryFeedbackItem {
                memory_id: u128::MAX.to_string(),
                verdict: MemoryFeedbackVerdict::Wrong,
                statement_id: Some("0190a8b2-7c3d-7e4f-8a1b-2c3d4e5f6a7b".into()),
            },
            MemoryFeedbackItem {
                memory_id: "7".into(),
                verdict: MemoryFeedbackVerdict::NotUsed,
                statement_id: None,
            },
        ],
    };
    let result = client
        .memory_feedback(&input)
        .await
        .expect("recorded after retry");
    assert_eq!(result.recorded, 1);
    assert_eq!(result.unknown, vec![u128::MAX.to_string()]);
    assert_eq!(
        result.wrong_claims,
        vec!["0190a8b2-7c3d-7e4f-8a1b-2c3d4e5f6a7b".to_string()]
    );
    assert_eq!(result.recorded_at_unix_nanos, 1_792_843_455_566_064_875);
    assert!(result.server_request_id.is_some());

    let error = client
        .memory_feedback(&input)
        .await
        .expect_err("numeric unknown id");
    assert_eq!(error.code, "protocol");
    let error = client
        .memory_feedback(&MemoryFeedbackInput::default())
        .await
        .expect_err("empty items");
    assert_eq!(error.status, 400);
    assert_eq!(error.code, "request.invalid");
    assert!(error.message.starts_with("items:"), "{error}");

    let seen = edge.seen();
    assert_eq!(seen.len(), 4, "the 503 is retried and the 400 is not");
    for request in &seen {
        assert_eq!(request.method, "POST");
        assert_eq!(request.path, "/v1/memories/feedback");
        assert_eq!(request.idempotency_key.as_deref(), Some("feedback-42"));
    }
    let expected = serde_json::json!({"items": [
        {"memory_id": "42", "verdict": "used"},
        {
            "memory_id": "340282366920938463463374607431768211455",
            "verdict": "wrong",
            "statement_id": "0190a8b2-7c3d-7e4f-8a1b-2c3d4e5f6a7b"
        },
        {"memory_id": "7", "verdict": "not_used"}
    ]});
    for request in [&seen[0], &seen[1]] {
        assert_eq!(
            serde_json::from_str::<Value>(&request.body).expect("JSON body"),
            expected
        );
    }
    assert_eq!(
        serde_json::from_str::<Value>(&seen[3].body).expect("JSON body"),
        serde_json::json!({"items": []}),
    );
}

#[tokio::test]
async fn a_feedback_write_without_a_key_mints_one_per_call() {
    let reply = r#"{"recorded":1,"unknown":[],"wrong_claims":[],"recorded_at_unix_nanos":1}"#;
    let edge = mock_edge(vec![
        (
            503,
            r#"{"code":"engine.unavailable","detail":"shard restarting"}"#,
        ),
        (200, reply),
        (200, reply),
    ])
    .await;
    let client = client(&edge);
    let input = MemoryFeedbackInput {
        items: vec![MemoryFeedbackItem {
            memory_id: "42".into(),
            verdict: MemoryFeedbackVerdict::Used,
            statement_id: None,
        }],
    };
    client.memory_feedback(&input).await.expect("first call");
    client.memory_feedback(&input).await.expect("second call");

    let keys: Vec<String> = edge
        .seen()
        .into_iter()
        .map(|request| {
            request
                .idempotency_key
                .expect("every attempt carries a key")
        })
        .collect();
    assert_eq!(keys.len(), 3);
    assert_eq!(keys[0], keys[1], "a retry repeats its call's key");
    assert_ne!(keys[1], keys[2], "a new call is a new write");
}

#[tokio::test]
async fn memories_http_speakers() {
    let edge = mock_edge(vec![
        (200, r#"{"data":[{"name":"Ada"},{"name":"Grace Hopper"}],"meta":{"next_cursor":"0a1b"}}"#),
        (200, r#"{"data":[],"meta":{}}"#),
        (400, r#"{"type":"about:blank","title":"Bad Request","status":400,"code":"request.invalid","detail":"limit: must be in 1..=100","instance":"/v1/memories/speakers","trace_id":"trace-42"}"#),
    ]).await;
    let client = client(&edge);
    let page = client
        .list_memory_speakers(&MemorySpeakersQuery {
            limit: Some(2),
            cursor: Some("ff00".into()),
        })
        .await
        .expect("speakers page");
    assert_eq!(
        page.data,
        vec![
            MemorySpeaker { name: "Ada".into() },
            MemorySpeaker {
                name: "Grace Hopper".into()
            }
        ]
    );
    assert_eq!(page.meta.next_cursor.as_deref(), Some("0a1b"));

    let last = client
        .list_memory_speakers(&MemorySpeakersQuery::default())
        .await
        .expect("last page");
    assert_eq!(last.data, []);
    assert!(last.meta.next_cursor.is_none());

    let error = client
        .list_memory_speakers(&MemorySpeakersQuery {
            limit: Some(0),
            cursor: None,
        })
        .await
        .expect_err("bad limit");
    assert_eq!(error.status, 400);
    assert_eq!(error.code, "request.invalid");

    let seen = edge.seen();
    assert_eq!(seen.len(), 3);
    assert_eq!(seen[0].method, "GET");
    assert_eq!(seen[0].path, "/v1/memories/speakers?limit=2&cursor=ff00");
    assert_eq!(seen[1].path, "/v1/memories/speakers");
    assert_eq!(seen[2].path, "/v1/memories/speakers?limit=0");
    assert!(seen.iter().all(|request| request.idempotency_key.is_none()));
}

/// The four registry listings send `limit` and `cursor` as query parameters
/// and decode `{data, meta}`; `meta.next_cursor` is absent on the last page.
#[tokio::test]
async fn registry_lists_page_with_cursors() {
    let edge = mock_edge(vec![
        (200, r#"{"data":[{"session_id":"18446744073709551615","created_at_unix_nanos":1,"last_active_unix_nanos":2,"title":null,"memory_count":3}],"meta":{"space_id":"sp","next_cursor":"0a"}}"#),
        (200, r#"{"data":[],"meta":{"space_id":"sp"}}"#),
        (200, r#"{"data":[{"space_id":"sp","created_at_unix_nanos":1,"last_active_unix_nanos":2,"memory_count":3,"session_count":4}],"meta":{"next_cursor":"0b","cross_shard_complete":false}}"#),
        (200, r#"{"data":[],"meta":{"cross_shard_complete":true}}"#),
        (200, r#"{"data":[{"entity_type_id":1,"type_qname":"org:Person","declared":true,"created_at_unix_nanos":5}],"meta":{"next_cursor":"6f"}}"#),
        (200, r#"{"data":[],"meta":{}}"#),
        (200, r#"{"data":[{"extractor_id":7,"namespace":"org","name":"org.default","kind":"llm","schema_version":1,"created_at_unix_nanos":5}],"meta":{"next_cursor":"0c"}}"#),
        (200, r#"{"data":[],"meta":{}}"#),
    ])
    .await;
    let c = client(&edge);

    let sessions = c
        .list_sessions(&ListSessionsQuery {
            limit: Some(1),
            cursor: Some("ff".into()),
        })
        .await
        .expect("sessions page");
    assert_eq!(sessions.data[0].session_id, u64::MAX);
    assert_eq!(sessions.meta.space_id, "sp");
    assert_eq!(sessions.meta.next_cursor.as_deref(), Some("0a"));
    let last = c
        .list_sessions(&ListSessionsQuery::default())
        .await
        .expect("last sessions page");
    assert!(last.data.is_empty());
    assert!(last.meta.next_cursor.is_none());

    let spaces = c
        .list_spaces(&ListSpacesQuery {
            limit: Some(1000),
            cursor: Some("0a".into()),
            ids: Some("sp,other".into()),
        })
        .await
        .expect("spaces page");
    assert_eq!(spaces.data[0].session_count, 4);
    assert_eq!(spaces.meta.next_cursor.as_deref(), Some("0b"));
    assert!(!spaces.meta.cross_shard_complete);
    let last = c
        .list_spaces(&ListSpacesQuery::default())
        .await
        .expect("last spaces page");
    assert!(last.meta.next_cursor.is_none());
    assert!(last.meta.cross_shard_complete);

    let types = c
        .list_entity_types(&ListEntityTypesQuery {
            limit: Some(7),
            cursor: Some("6f7267".into()),
        })
        .await
        .expect("entity types page");
    assert_eq!(types.data[0].type_qname, "org:Person");
    assert_eq!(types.meta.next_cursor.as_deref(), Some("6f"));
    let last = c
        .list_entity_types(&ListEntityTypesQuery::default())
        .await
        .expect("last entity types page");
    assert!(last.data.is_empty() && last.meta.next_cursor.is_none());

    let extractors = c
        .list_extractors(&ListExtractorsQuery {
            limit: Some(2),
            cursor: None,
        })
        .await
        .expect("extractors page");
    assert_eq!(extractors.data[0].extractor_id, 7);
    assert_eq!(extractors.meta.next_cursor.as_deref(), Some("0c"));
    let last = c
        .list_extractors(&ListExtractorsQuery {
            limit: None,
            cursor: Some("0c".into()),
        })
        .await
        .expect("last extractors page");
    assert!(last.data.is_empty() && last.meta.next_cursor.is_none());

    let paths: Vec<_> = edge
        .seen()
        .into_iter()
        .map(|r| (r.method, r.path))
        .collect();
    let get = |path: &str| ("GET".to_string(), path.to_string());
    assert_eq!(
        paths,
        [
            get("/v1/sessions?limit=1&cursor=ff"),
            get("/v1/sessions"),
            get("/v1/spaces?limit=1000&cursor=0a&ids=sp%2Cother"),
            get("/v1/spaces"),
            get("/v1/entity-types?limit=7&cursor=6f7267"),
            get("/v1/entity-types"),
            get("/v1/extractors?limit=2"),
            get("/v1/extractors?cursor=0c"),
        ]
    );
}

/// A listing whose body is not the `{data, meta}` page is refused, not read
/// as an empty page.
#[tokio::test]
async fn registry_lists_refuse_a_body_without_the_page_meta() {
    let edge = mock_edge(vec![
        (200, r#"{"sessions":[],"space_id":"sp"}"#),
        (200, r#"{"data":[],"meta":{}}"#),
        (200, r#"{"items":[],"total":0}"#),
        (200, r#"{"data":[],"meta":{"next_cursor":7}}"#),
    ])
    .await;
    let c = client(&edge);
    assert!(c
        .list_sessions(&ListSessionsQuery::default())
        .await
        .is_err());
    assert!(
        c.list_spaces(&ListSpacesQuery::default()).await.is_err(),
        "a spaces page must say whether it covers every shard"
    );
    assert!(c
        .list_entity_types(&ListEntityTypesQuery::default())
        .await
        .is_err());
    assert!(c
        .list_extractors(&ListExtractorsQuery::default())
        .await
        .is_err());
}

#[tokio::test]
async fn memories_http_supersede() {
    let edge = mock_edge(vec![
        (503, r#"{"code":"engine.unavailable","detail":"shard restarting"}"#),
        (200, r#"{"memory_id":"43","superseded_id":"42","lsn":"8","pending_stages":["extractor"]}"#),
        (200, r#"{"memory_id":"43","superseded_id":"42","lsn":"08","pending_stages":[]}"#),
        (409, r#"{"type":"about:blank","title":"Conflict","status":409,"code":"resource.conflict","detail":"conflicting replay","instance":"/v1/memories/{id}/supersede","trace_id":"trace-42"}"#),
    ]).await;
    let client = client(&edge);
    let input = MemorySupersedeInput {
        text: "revised memory".into(),
        session: Some(9_007_199_254_740_993),
        source_context: Some(SourceContext {
            creator: Some("speaker".into()),
            ..SourceContext::default()
        }),
        client_request_id: Some("write-42".into()),
    };
    let result = client
        .memory_supersede("42/other", &input)
        .await
        .expect("replacement after retry");
    assert_eq!(result.memory_id, "43");
    assert_eq!(result.superseded_id, "42");
    assert_eq!(result.lsn, 8);
    assert_eq!(result.pending_stages, vec![StageKind::Extractor]);
    let minimal = MemorySupersedeInput {
        text: "revised memory".into(),
        ..Default::default()
    };
    let error = client
        .memory_supersede("42/other", &minimal)
        .await
        .expect_err("non-canonical LSN");
    assert_eq!(error.code, "protocol");
    let error = client
        .memory_supersede("42/other", &input)
        .await
        .expect_err("conflicting replay");
    assert_eq!(error.status, 409);
    assert_eq!(error.code, "resource.conflict");

    let seen = edge.seen();
    assert_eq!(seen.len(), 4);
    for request in &seen {
        assert_eq!(request.method, "POST");
        assert_eq!(request.path, "/v1/memories/42%2Fother/supersede");
    }
    let expected = serde_json::json!({
        "text": "revised memory",
        "session": "9007199254740993",
        "source_context": {"creator": "speaker"},
        "client_request_id": "write-42"
    });
    for request in [&seen[0], &seen[1]] {
        assert_eq!(
            serde_json::from_str::<serde_json::Value>(&request.body).expect("JSON body"),
            expected
        );
    }
    assert_eq!(
        serde_json::from_str::<serde_json::Value>(&seen[2].body).expect("JSON body"),
        serde_json::json!({"text": "revised memory"}),
    );
}

#[tokio::test]
async fn memories_http_history() {
    let edge = mock_edge(vec![
        (200, r#"{"data":[{"at":13,"change":"superseded","by_memory":"340282366920938463463374607431768211455"}],
            "meta":{"next_cursor":"next","truncated_before":10}}"#),
        (200, r#"{"data":[],"meta":{}}"#),
    ]).await;
    let client = client(&edge);
    let query = MemoryHistoryQuery {
        limit: Some(2),
        cursor: Some("a+b/=".into()),
    };
    let page = client
        .memory_history("42/other", &query)
        .await
        .expect("history page");
    assert_eq!(page.data.len(), 1);
    assert_eq!(page.data[0].change, MemoryHistoryChange::Superseded);
    assert_eq!(page.data[0].by_memory, Some(u128::MAX.to_string()));
    assert_eq!(page.meta.next_cursor.as_deref(), Some("next"));
    assert_eq!(page.meta.truncated_before, Some(10));

    let page = client
        .memory_history("42", &MemoryHistoryQuery::default())
        .await
        .expect("empty history page");
    assert!(page.data.is_empty());
    assert!(page.meta.next_cursor.is_none());

    let seen = edge.seen();
    assert_eq!(seen.len(), 2);
    assert_eq!(seen[0].method, "GET");
    assert_eq!(
        seen[0].path,
        "/v1/memories/42%2Fother/history?limit=2&cursor=a%2Bb%2F%3D"
    );
    assert_eq!(seen[1].path, "/v1/memories/42/history");
}

#[tokio::test]
async fn memories_http_related() {
    let edge = mock_edge(vec![
        (200, r#"{"data":[{"group":"same_exchange","count":1,"next_cursor":"next","items":[{
            "memory_id":"340282366920938463463374607431768211455",
            "text":"kettle","kind":"episodic","space_id":"space-a","session_id":"9007199254740993",
            "lifecycle":{"state":"current"},"ingested_at":"12",
            "salience_now":0.25,"salience_initial":0.5,
            "counts":{"state":"exact","value":{"statements":0,"entities":0,"people":0,"relations":0,"links_in":0,"links_out":0}},
            "pipeline":{"state":"settled"},"via":["exchange-a","exchange-b"]
        }],"count_exact":true}],"meta":{}}"#),
        (200, r#"{"data":[],"meta":{}}"#),
    ]).await;
    let client = client(&edge);
    let query = MemoryRelatedQuery {
        group: Some(MemoryRelatedGroupKind::SameExchange),
        limit: Some(2),
        cursor: Some("a+b/=".into()),
    };
    let page = client
        .memory_related("42", &query)
        .await
        .expect("related page");
    assert_eq!(page.data.len(), 1);
    let group = &page.data[0];
    assert_eq!(group.group, MemoryRelatedGroupKind::SameExchange);
    assert_eq!(group.count, 1);
    assert_eq!(group.next_cursor.as_deref(), Some("next"));
    assert_eq!(group.items.len(), 1);
    assert_eq!(group.items[0].memory.memory_id, u128::MAX.to_string());
    assert_eq!(
        group.items[0].memory.session_id,
        Some(9_007_199_254_740_993)
    );
    assert_eq!(group.items[0].via, ["exchange-a", "exchange-b"]);
    assert!(group.count_exact);

    let page = client
        .memory_related("42", &MemoryRelatedQuery::default())
        .await
        .expect("empty related page");
    assert!(page.data.is_empty());

    let seen = edge.seen();
    assert_eq!(seen.len(), 2);
    assert_eq!(seen[0].method, "GET");
    assert_eq!(
        seen[0].path,
        "/v1/memories/42/related?group=same_exchange&limit=2&cursor=a%2Bb%2F%3D"
    );
    assert_eq!(seen[1].path, "/v1/memories/42/related");
}

#[tokio::test]
async fn memories_http_get_session() {
    let edge = mock_edge(vec![
        (200, r#"{"session_id":"9007199254740993","title":"notes","memory_count":1,"created_at":11,"last_active":12}"#),
        (200, r#"{"session_id":"08","memory_count":0,"created_at":11,"last_active":12}"#),
    ]).await;
    let client = client(&edge);
    let detail = client
        .get_session(9_007_199_254_740_993)
        .await
        .expect("session detail");
    assert_eq!(detail.session_id, 9_007_199_254_740_993);
    assert_eq!(detail.title.as_deref(), Some("notes"));
    assert_eq!(detail.memory_count, 1);
    assert_eq!(detail.created_at, 11);
    assert_eq!(detail.last_active, 12);

    let error = client
        .get_session(8)
        .await
        .expect_err("non-canonical session ID");
    assert_eq!(error.code, "protocol");
    let seen = edge.seen();
    assert_eq!(seen.len(), 2);
    assert!(seen.iter().all(|request| request.method == "GET"));
    assert_eq!(seen[0].path, "/v1/sessions/9007199254740993");
    assert_eq!(seen[1].path, "/v1/sessions/8");
}

#[tokio::test]
async fn memories_http_similar() {
    let edge = mock_edge(vec![
        (200, r#"{"data":[{
            "memory_id":"340282366920938463463374607431768211455",
            "text":"kettle","kind":"episodic","speaker":null,"space_id":"space-a",
            "session_id":"9007199254740993","session_ordinal":null,
            "ingested_at":"9007199254740994",
            "lifecycle":{"state":"superseded","superseded_by":"9007199254740993"},
            "salience_now":0.25,"salience_initial":0.5,
            "counts":{"state":"exact","value":{"statements":1,"entities":2,"people":1,"relations":3,"links_in":4,"links_out":5}},
            "pipeline":{"state":"failed","stage":"extraction","cause":"retry_exhausted"},
            "source":{"client_request_id":"request-a","key_id":"key-a"},
            "score":0.75
        }],"meta":{"incomplete":true}}"#),
        (200, r#"{"data":[],"meta":{"incomplete":false}}"#),
    ]).await;
    let client = client(&edge);

    for (field, query) in [0, 101]
        .map(|limit| {
            (
                "limit",
                SimilarQuery {
                    limit: Some(limit),
                    ..SimilarQuery::default()
                },
            )
        })
        .into_iter()
        .chain(
            [-0.1, 1.1, f64::NAN, f64::INFINITY, f64::NEG_INFINITY].map(|score| {
                (
                    "min_score",
                    SimilarQuery {
                        min_score: Some(score),
                        ..SimilarQuery::default()
                    },
                )
            }),
        )
    {
        let error = client.memory_similar("42", &query).await.expect_err(field);
        assert_eq!(error.code, "config");
        assert!(error.message.starts_with(field), "{error}");
        assert!(edge.seen().is_empty());
    }

    let query = SimilarQuery {
        limit: Some(100),
        min_score: Some(0.0),
        same_speaker: Some(false),
    };
    let page = client
        .memory_similar("42", &query)
        .await
        .expect("similar page");
    assert_eq!(
        page.server_request_id,
        Some(brain_db_sdk::ServerRequestId(42))
    );
    assert!(page.meta.incomplete);
    assert_eq!(page.data.len(), 1);
    let item = &page.data[0];
    assert_eq!(item.score, 0.75);
    assert_eq!(item.memory.memory_id, u128::MAX.to_string());
    assert_eq!(item.memory.session_id, Some(9_007_199_254_740_993));
    assert_eq!(item.memory.space_id, "space-a");
    assert!(item.memory.speaker.is_none());
    let source = item.memory.source.as_ref().expect("source attribution");
    assert_eq!(source.client_request_id.as_deref(), Some("request-a"));
    assert_eq!(source.key_id.as_deref(), Some("key-a"));

    let page = client
        .memory_similar("42", &SimilarQuery::default())
        .await
        .expect("empty page");
    assert_eq!(
        page.server_request_id,
        Some(brain_db_sdk::ServerRequestId(42))
    );
    assert!(page.data.is_empty());
    assert!(!page.meta.incomplete);

    let seen = edge.seen();
    assert_eq!(seen.len(), 2);
    assert_eq!(seen[0].method, "GET");
    assert_eq!(
        seen[0].path,
        "/v1/memories/42/similar?limit=100&min_score=0.0&same_speaker=false"
    );
    assert_eq!(seen[1].path, "/v1/memories/42/similar");
}

#[tokio::test]
async fn memories_http_list_canonical_query_and_partial_page() {
    let edge = mock_edge(vec![
        (200, r#"{"data":[{
            "memory_id":"340282366920938463463374607431768211455",
            "text":"kettle","kind":"episodic","speaker":"A & B",
            "session_id":"9007199254740993","session_ordinal":null,
            "space_id":"space-a","ingested_at":"9007199254740994",
            "lifecycle":{"state":"superseded","superseded_by":"9007199254740993"},
            "salience_now":0.25,"salience_initial":0.5,
            "counts":{"state":"exact","value":{"statements":1,"entities":2,"people":1,"relations":3,"links_in":4,"links_out":5}},
            "pipeline":{"state":"failed","stage":"extraction","cause":"retry_exhausted"}
        }],"meta":{"next_cursor":"next+/=","total":{"exactness":"estimate","value":9007199254740994}}}"#),
        (200, r#"{"data":[],"meta":{"next_cursor":"later","scanned_through":9007199254740993,"total":{"exactness":"unknown"}}}"#),
        (400, r#"{"type":"about:blank","title":"Invalid request","status":400,"code":"request.invalid","detail":"cursor does not match filters","instance":"/v1/memories","trace_id":"trace-42"}"#),
        (200, r#"{"data":[],"meta":{"total":{"exactness":"exact","value":18446744073709551615}}}"#),
        (200, r#"{"data":[],"meta":{"total":{"exactness":"estimate","value":"42"}}}"#),
        (200, r#"{"data":[],"meta":{"total":{"exactness":"exact","value":-1}}}"#),
    ])
    .await;
    let client =
        client(&edge).with_retry_policy(HttpRetryPolicy::new(1, Duration::ZERO, Duration::ZERO));
    let query = MemoryListQuery {
        limit: Some(2),
        cursor: None,
        dir: Some(MemoryListDir::Asc),
        sort: Some(MemoryListSort::Created),
        q: Some("tea + kettle".into()),
        kinds: Some("episodic,semantic".into()),
        state: Some(MemoryListState::Superseded),
        pipeline: Some(MemoryListPipeline::Failed),
        speaker: Some("A & B".into()),
        entity: Some("00000000-0000-4000-8000-000000000001".into()),
        session: Some(9_007_199_254_740_993),
        ids: Some("340282366920938463463374607431768211455,9007199254740993".into()),
        ingested_from: Some(5),
        ingested_to: Some(9_007_199_254_740_994),
    };
    let page = client.memory_list(&query).await.expect("populated page");
    let request_id = Some(brain_db_sdk::ServerRequestId(42));
    assert_eq!(page.server_request_id, request_id);
    assert_eq!(page.data.len(), 1);
    let row = &page.data[0];
    assert_eq!(row.memory_id, "340282366920938463463374607431768211455");
    assert_eq!(row.speaker.as_deref(), Some("A & B"));
    assert_eq!(row.session_id, Some(9_007_199_254_740_993));
    assert_eq!(row.session_ordinal, None);
    assert_eq!(
        row.lifecycle,
        MemoryLifecycle::Superseded {
            superseded_by: "9007199254740993".into()
        }
    );
    assert!(
        matches!(&row.counts, Known::Exact { value } if value.links_in == 4 && value.links_out == 5)
    );
    assert_eq!(
        row.pipeline,
        MemoryPipelineSummary::Failed {
            stage: MemoryPipelineStage::Extraction,
            cause: MemoryPipelineFailureCause::RetryExhausted,
        }
    );
    assert_eq!(
        page.meta.total,
        MemoryTotal::Estimate {
            value: 9_007_199_254_740_994
        }
    );

    let continuation = MemoryListQuery {
        cursor: page.meta.next_cursor,
        ..query
    };
    let partial = client
        .memory_list(&continuation)
        .await
        .expect("partial page");
    assert!(partial.data.is_empty());
    assert_eq!(partial.meta.next_cursor.as_deref(), Some("later"));
    assert_eq!(partial.meta.scanned_through, Some(9_007_199_254_740_993));
    assert_eq!(partial.meta.total, MemoryTotal::Unknown);

    let invalid = MemoryListQuery {
        state: Some(MemoryListState::Current),
        ..continuation
    };
    let error = client
        .memory_list(&invalid)
        .await
        .expect_err("cursor bound to filters");
    assert_eq!(error.status, 400);
    assert_eq!(error.code, "request.invalid");
    assert_eq!(error.server_request_id(), request_id);

    let exact = client.memory_list(&invalid).await.expect("exact total");
    assert_eq!(exact.meta.total, MemoryTotal::Exact { value: u64::MAX });

    for invalid_total in ["string total", "negative total"] {
        let error = client.memory_list(&invalid).await.expect_err(invalid_total);
        assert_eq!(error.status, 0);
        assert_eq!(error.code, "protocol");
        assert!(error.message.contains("meta.total.value"), "{error}");
    }

    let seen = edge.seen();
    assert_eq!(seen.len(), 6);
    assert!(seen
        .iter()
        .all(|request| request.method == "GET" && request.body.is_empty()));
    let filters = "dir=asc&sort=created&q=tea+%2B+kettle&kinds=episodic%2Csemantic&state=superseded&pipeline=failed&speaker=A+%26+B&entity=00000000-0000-4000-8000-000000000001&session=9007199254740993&ids=340282366920938463463374607431768211455%2C9007199254740993&ingested_from=5&ingested_to=9007199254740994";
    assert_eq!(seen[0].path, format!("/v1/memories?limit=2&{filters}"));
    assert_eq!(
        seen[1].path,
        format!("/v1/memories?limit=2&cursor=next%2B%2F%3D&{filters}")
    );
    assert_eq!(
        seen[2].path,
        format!(
            "/v1/memories?limit=2&cursor=next%2B%2F%3D&{}",
            filters.replace("state=superseded", "state=current")
        )
    );
}

#[tokio::test]
async fn memories_http_inspect_sections_decode() {
    use brain_db_sdk::http::types::{
        InspectQuestionSource, MemoryInspectQuery, MemoryInspectSectionName,
    };

    let edge = mock_edge(vec![(200, INSPECT)]).await;
    let out = client(&edge)
        .memory_inspect("1", &MemoryInspectQuery::default())
        .await
        .expect("memory_inspect");
    assert_route(&edge, "GET", "/v1/memories/1/inspect");
    assert_eq!(out.memory_id, "1");
    assert_eq!(out.text, "the kettle whistled");
    assert!(out.vector.is_none());
    assert!(out.source_context.is_none());
    assert!(out.assertion_inspect.is_none());
    assert_eq!(out.pending, [MemoryInspectSectionName::Relations]);
    let sections = out.sections;
    assert!(sections.relations.is_none());
    assert_eq!(sections.links.total, None);
    assert!(sections.links.truncated);
    let links = sections.links.items;
    assert_eq!(links.len(), 2);
    assert_eq!(links[0].kind, "caused");
    assert_eq!(links[0].direction, "outgoing");
    assert_eq!(links[0].peer, "2");
    assert_eq!(links[0].annotation, None);
    assert_eq!(links[1].direction, "incoming");
    assert_eq!(links[1].annotation.as_deref(), Some("earlier"));

    let statements = sections.statements.expect("statements");
    assert_eq!(statements.total, Some(1));
    assert!(!statements.truncated);
    let statement = &statements.items[0];
    assert_eq!(statement.templated_questions, ["What whistled?"]);

    let questions = sections.questions.expect("questions");
    assert_eq!(questions.items[0].source, InspectQuestionSource::Hyde);
    let answer = questions.items[0].answer_range.expect("answer range");
    assert_eq!((answer.start, answer.end), (0, 10));
    assert_eq!(questions.items[1].answer_range, None);
    let entity = &sections.entities.expect("entities").items[0];
    assert_eq!(entity.id, "e1");
    assert_eq!(entity.kind.as_deref(), Some("thing"));
    assert_eq!(sections.keywords.expect("keywords").items[0].term, "kettle");
    assert_eq!(
        sections.indexing.expect("indexing").items[0].state,
        "settled"
    );
    assert!(sections.exchange.expect("exchange").items[0].matched);
}

#[tokio::test]
async fn memories_http_inspect_request_options() {
    use brain_db_sdk::http::types::{MemoryInspectInclude, MemoryInspectQuery};

    let reply = INSPECT.replacen('{', r#"{"vector":[0.25,-0.5],"#, 1);
    let edge = mock_edge(vec![(200, &reply), (200, &reply)]).await;
    let http = client(&edge);

    for limit in [0, 201] {
        let error =
            MemoryInspectQuery::new(Some(42), Some(MemoryInspectInclude::Vector), Some(limit))
                .expect_err("out-of-range limit");
        assert_eq!(error.code, "config");
        assert!(error.message.contains("section_limit"), "{error}");
    }
    assert!(edge.seen().is_empty());

    for limit in [1, 200] {
        let query =
            MemoryInspectQuery::new(Some(42), Some(MemoryInspectInclude::Vector), Some(limit))
                .expect("valid inspect options");
        let out = http
            .memory_inspect("1", &query)
            .await
            .expect("inspect with vector");
        assert_eq!(out.vector.as_deref(), Some([0.25, -0.5].as_slice()));
    }
    let seen = edge.seen();
    assert_eq!(seen.len(), 2);
    for (request, limit) in seen.iter().zip([1, 200]) {
        assert_eq!(request.method, "GET");
        assert_eq!(request.body, "");
        assert_eq!(
            request.path,
            format!("/v1/memories/1/inspect?as_of=42&include=vector&section_limit={limit}")
        );
    }
}

#[tokio::test]
async fn memories_http_inspect_sections_reject_malformed_fields() {
    use brain_db_sdk::http::types::MemoryInspectQuery;

    for (section, field) in [
        (r#"{"items":[],"total":null}"#, "truncated"),
        (r#"{"items":[],"total":"1","truncated":false}"#, "total"),
        (r#"{"items":[],"truncated":false}"#, "total"),
    ] {
        let reply = format!(
            r#"{{"memory_id":"1","text":"the kettle whistled","sections":{{"links":{section}}},"pending":[]}}"#
        );
        let edge = mock_edge(vec![(200, &reply), (200, INSPECT)]).await;
        let err = client(&edge)
            .memory_inspect("1", &MemoryInspectQuery::default())
            .await
            .expect_err(field);
        assert_eq!(err.code, "protocol");
        assert!(err.message.contains("decode"), "{err}");
        assert!(err.message.contains(field), "{err}");
        assert_eq!(edge.seen().len(), 1);
    }
}

const REPORTED_MEMORY_ID: &str = "554597137599862185103829696512";
const REPORT_GENERATION: u64 = 9_007_199_254_740_993;
const REPORT_INGESTED_AT: u64 = 1_700_000_000_000_000_002;

fn reported_memory_inspect() -> Value {
    let generation = "ab".repeat(32);
    let id = |ordinal: u32| {
        json!({
            "memory_id": REPORTED_MEMORY_ID, "generation": REPORT_GENERATION.to_string(), "ordinal": ordinal
        })
    };
    let report_id = id(1);
    let content_id = id(2);
    let mention_id = id(3);
    let composed = [1, 2, 3].map(|ordinal| json!({"ordinal": ordinal, "outcome": "decoded"}));
    let admitted = [1, 2, 3].map(|ordinal| {
        json!({
            "ordinal": ordinal, "disposition": {"admitted": id(ordinal)}
        })
    });
    let text = "Ada asks whether 2 kg shipped after pickup";
    let created_at = json!({
        "value": {"instant": "1700000000000000001"}, "precision": "nanos", "zone": {"offset": 0}
    });
    let anchor = json!({"target": report_id, "relation": "after", "offset": {"exact": "PT30M"}});
    let time = json!({
        "text": "after pickup", "span": {"start": 30, "end": 42},
        "value": "2023-11-14T22:43Z", "precision": "minute", "zone": {"offset": 0},
        "approximate": true, "anchor": anchor
    });
    let mut body = json!({
        "memory_id": REPORTED_MEMORY_ID, "text": text,
        "sections": {"links": {"items": [], "total": 0, "truncated": false}},
        "pending": []
    });
    body["source_context"] = json!({
        "created_at": created_at, "creator": "Ada", "submitter": "warehouse-import",
        "audience": [{"agent": "Bo", "primary": true}, {"agent": "Chen", "primary": false}],
        "source": {"id": "note-42", "title": "Shipment log", "part_of": "weekly-notes"},
        "attachments": [{"text": "Shipment label", "media_type": "image/png"}],
        "lang": "en", "region": "US",
        "segments": [{"span": {"start": 0, "end": 3}, "created_at": created_at, "creator": "Ada"}]
    });
    let mut composed = Vec::from(composed);
    composed.push(json!({
        "ordinal": 3,
        "outcome": {"rejected": {"reason": "malformed_time", "path": "facts[3].time.value", "detail": null}}
    }));
    let mut admitted = Vec::from(admitted);
    admitted.push(
        json!({"ordinal": 3, "disposition": {"dropped": {"compose_rejected": "malformed_time"}}}),
    );
    body["assertion_inspect"] = json!({
        "assertions": {"rows": [{
            "assertion_id": report_id, "schema_generation_id": generation,
            "kind": "event", "text": text, "span": {"start": 0, "end": 42},
            "predicate": {
                "base_form": "ask", "definition": "request information",
                "text": "asks", "span": {"start": 4, "end": 8}, "lang": "en",
                "resolution": {"declared": 29}, "symmetric": false
            },
            "roles": [{
                "slot": "subject", "value": {"entity": {"id": "44".repeat(16), "text": "Ada"}},
                "citation": {"span": {"start": 0, "end": 3}},
                "reference": {
                    "span": {"start": 0, "end": 3}, "label": "named",
                    "resolution": {"basis": "identity", "rule": "short_form"}
                }
            }, {
                "slot": "content", "value": {"assertion": content_id}, "question": "whether",
                "citation": {"span": {"start": 17, "end": 42}}, "reference": null
            }],
            "circumstances": [], "polarity": "positive", "modality": "actual",
            "recurrence": "single", "attribution": [], "links": [], "nested": false,
            "fallback": "declared"
        }, {
            "assertion_id": content_id, "schema_generation_id": generation,
            "kind": "event", "text": "2 kg shipped after pickup", "span": {"start": 17, "end": 42},
            "predicate": {
                "base_form": "ship", "definition": "send a shipment",
                "text": "shipped", "span": {"start": 22, "end": 29}, "lang": "en", "resolution": "open",
                "symmetric": false
            },
            "roles": [],
            "circumstances": [{
                "slot": "quantity",
                "value": {"quantity": {
                    "value": {"value": "2.000000000000000001"}, "unit": {"text": "kg", "code": "kg"},
                    "property": "mass", "of": null, "bound": "at_least", "subset_of": null,
                    "inferred": false, "derived": false,
                    "spans": {"value": {"start": 17, "end": 18}, "unit": {"start": 19, "end": 21}}
                }},
                "citation": {"span": {"start": 17, "end": 21}}
            }, {"slot": "time", "value": {"time": time}, "citation": {"span": {"start": 30, "end": 42}}}],
            "time": time, "polarity": "positive", "modality": "asked", "recurrence": "single",
            "attribution": [
                {"agent": {"entity": "44".repeat(16)}, "basis": "observed", "span": {"start": 0, "end": 3}},
                {"agent": "creator", "basis": "shared", "span": null}
            ],
            "links": [{"kind": "supports", "target": report_id}],
            "nested": true, "fallback": "open"
        }, {
            "assertion_id": mention_id, "schema_generation_id": generation,
            "kind": "state", "text": "pickup", "span": {"start": 36, "end": 42},
            "predicate": null, "roles": [], "circumstances": [], "polarity": "positive",
            "modality": "actual", "recurrence": "single", "attribution": [], "links": [], "nested": false,
            "fallback": {"unstructured": {"created_at": created_at}}
        }], "total": 4, "next": "next_assertions"},
        "receipt": {
            "schema_generation_id": generation,
            "detect": {"completed": {"findings": {"rows": [], "total": 0}}},
            "compose": {"completed": {
                "used": {"rows": [], "total": 0},
                "unused": {"rows": [], "total": 0},
                "outcomes": {"rows": composed, "total": 4},
                "opened": {"rows": [], "total": 0, "returned": 0}
            }},
            "admit": {"completed": {
                "outcomes": {"rows": admitted, "total": 4},
                "downgrades": {"rows": [], "total": 0},
                "diagnostics": {"rows": [
                    {"ordinal": 3, "kind": "quote_normalized", "path": "facts[3].quote"},
                    {"ordinal": 3, "kind": "quote_normalized", "path": "facts[3].quote"}
                ], "total": 2}
            }}
        }
    });
    body
}

#[tokio::test]
async fn memory_http_roundtrip_preserves_assertions_and_independent_clocks() {
    let body = reported_memory_inspect();
    let reply = body.to_string();
    let edge = mock_edge(vec![(200, &reply)]).await;
    let out = client(&edge)
        .with_retry_policy(HttpRetryPolicy::none())
        .memory_inspect(
            REPORTED_MEMORY_ID,
            &brain_db_sdk::http::MemoryInspectQuery {
                trace: Some(true),
                limit: Some(4),
                compose_outcomes: Some("continue_compose".into()),
                ..Default::default()
            },
        )
        .await
        .expect("inspect");
    assert_route(
        &edge,
        "GET",
        &format!("/v1/memories/{REPORTED_MEMORY_ID}/inspect?trace=true&limit=4&compose_outcomes=continue_compose"),
    );
    assert_eq!(out.memory_id, REPORTED_MEMORY_ID);
    assert_eq!(out.text, body["text"].as_str().unwrap());

    let source = out.source_context.expect("source context");
    assert_eq!(
        serde_json::to_value(&source).unwrap(),
        body["source_context"]
    );
    assert_eq!(
        source.created_at,
        Some(CreatedAt {
            value: TimePoint::Instant(1_700_000_000_000_000_001),
            precision: TimePrecision::Nanos,
            zone: Some(Zone::Offset(ZoneOffset::UTC)),
        })
    );

    let inspect = out.assertion_inspect.expect("assertion inspection");
    let [report, content, mention] = inspect.assertions.rows.as_slice() else {
        panic!("expected a report, its nested content, and an unstructured mention");
    };
    assert_eq!(inspect.assertions.total, 4);
    assert_eq!(inspect.assertions.next.as_deref(), Some("next_assertions"));
    for row in inspect.assertions.rows.as_slice() {
        assert_eq!(row.assertion_id.memory_id, REPORTED_MEMORY_ID);
        assert_eq!(row.assertion_id.generation, REPORT_GENERATION);
        assert_eq!(row.schema_generation_id, [0xab; 32]);
    }
    assert_eq!(report.fallback, AssertionFallback::Declared);
    let predicate = report.predicate.as_ref().expect("declared predicate");
    assert_eq!(predicate.resolution, PredicateResolution::Declared(29));
    assert_eq!(predicate.text.as_deref(), Some("asks"));
    let [subject, proposition] = report.roles.as_slice() else {
        panic!("expected an entity and a question");
    };
    assert_eq!(subject.slot, StructuralSlot::Subject);
    assert_eq!(
        subject.value,
        AssertionValue::Entity {
            id: "44".repeat(16),
            text: Some("Ada".into())
        }
    );
    assert_eq!(subject.citation, Citation::Span(Span { start: 0, end: 3 }));
    assert_eq!(
        subject.reference,
        Some(brain_db_sdk::http::RoleReferenceView {
            span: Some(Span { start: 0, end: 3 }),
            label: brain_db_sdk::http::ReferenceLabelView::Named,
            resolution: brain_db_sdk::http::ReferenceResolutionView::Identity {
                rule: brain_db_sdk::http::IdentityRuleView::ShortForm,
            },
        })
    );
    assert_eq!(proposition.reference, None);
    assert_eq!(proposition.slot, StructuralSlot::Content);
    assert_eq!(
        proposition.value,
        AssertionValue::Assertion(content.assertion_id.clone())
    );
    assert_eq!(proposition.question, Some(QuestionView::Whether));
    assert!(content.nested);
    assert_eq!(content.fallback, AssertionFallback::Open);
    assert_eq!(
        content.predicate.as_ref().unwrap().resolution,
        PredicateResolution::Open
    );
    assert_eq!(content.modality, Modality::Asked);
    let [quantity, time_filler] = content.circumstances.as_slice() else {
        panic!("expected a quantity and anchored time");
    };
    assert_eq!(quantity.slot, StructuralSlot::Quantity);
    let AssertionValue::Quantity(quantity) = &quantity.value else {
        panic!("expected a quantity value");
    };
    assert_eq!(
        quantity.value,
        QuantityValue::Value("2.000000000000000001".into())
    );
    assert_eq!(quantity.unit.code.as_deref(), Some("kg"));
    assert_eq!(quantity.bound, QuantityBoundView::AtLeast);
    assert_eq!(quantity.spans.value, Some(Span { start: 17, end: 18 }));
    let time = content.time.as_ref().expect("assertion time");
    assert_eq!(time_filler.slot, StructuralSlot::Time);
    assert_eq!(
        time_filler.value,
        AssertionValue::Time(Box::new(time.clone()))
    );
    assert_eq!(time.value.as_deref(), Some("2023-11-14T22:43Z"));
    assert_eq!(time.span, Some(Span { start: 30, end: 42 }));
    assert_eq!(time.precision, TimePrecision::Minute);
    assert_eq!(time.zone, Zone::Offset(ZoneOffset::UTC));
    assert!(time.approximate);
    assert_eq!(
        time.rule, None,
        "a time that does not repeat carries no rule"
    );
    let anchor = time.anchor.as_ref().expect("relative anchor");
    assert_eq!(anchor.target, report.assertion_id);
    assert_eq!(anchor.relation, AnchorRelation::After);
    assert_eq!(anchor.offset, Some(AnchorOffsetView::Exact("PT30M".into())));
    let [origin, reporter] = content.attribution.as_slice() else {
        panic!("expected origin followed by reporter");
    };
    assert_eq!(origin.agent, AttributionAgent::Entity("44".repeat(16)));
    assert_eq!(origin.basis, AttributionBasis::Observed);
    assert_eq!(reporter.agent, AttributionAgent::Creator);
    assert_eq!(reporter.basis, AttributionBasis::Shared);
    assert_eq!(
        content.links,
        [AssertionLink {
            kind: LinkKind::Supports,
            target: report.assertion_id.clone()
        }]
    );
    assert_eq!(
        mention.fallback,
        AssertionFallback::Unstructured {
            created_at: source.created_at
        }
    );
    assert!(mention.predicate.is_none());
    let receipt = inspect.receipt.as_ref().expect("settled receipt");
    assert_eq!(receipt.schema_generation_id, report.schema_generation_id);
    let ComposeReceiptView::Completed { outcomes, .. } = &receipt.compose else {
        panic!("expected completed composition");
    };
    let ComposeDisposition::Rejected(refusal) = &outcomes.rows[3].outcome else {
        panic!("expected a rejected fact");
    };
    assert_eq!(refusal.reason(), ComposeReason::MalformedTime);
    assert_eq!(refusal.path().as_str(), "facts[3].time.value");
    assert_eq!(refusal.detail(), None);
    let AdmitReceiptView::Completed {
        outcomes,
        diagnostics,
        ..
    } = &receipt.admit
    else {
        panic!("expected completed admission");
    };
    assert_eq!((outcomes.total, outcomes.rows.len()), (4, 4));
    assert_eq!(
        diagnostics.rows[0].path().unwrap().as_str(),
        "facts[3].quote"
    );
    assert_eq!(diagnostics.rows[0], diagnostics.rows[1]);
    for (outcome, row) in outcomes.rows.iter().zip(inspect.assertions.rows.as_slice()) {
        assert_eq!(outcome.ordinal, row.assertion_id.ordinal);
        assert_eq!(
            outcome.disposition,
            AdmissionDisposition::Admitted(row.assertion_id.clone())
        );
    }

    let mut body = body;
    body["source_context"]
        .as_object_mut()
        .unwrap()
        .remove("created_at");
    body["assertion_inspect"] = Value::Null;
    let reply = body.to_string();
    let edge = mock_edge(vec![(200, &reply)]).await;
    let out = client(&edge)
        .with_retry_policy(HttpRetryPolicy::none())
        .memory_inspect(
            REPORTED_MEMORY_ID,
            &brain_db_sdk::http::MemoryInspectQuery::default(),
        )
        .await
        .expect("inspect without source time");
    assert!(out
        .source_context
        .expect("source context")
        .created_at
        .is_none());
}

#[tokio::test]
async fn memory_http_roundtrip_rejects_invalid_assertions_and_clocks() {
    let body = reported_memory_inspect();
    for (field, invalid) in [
        (
            "/assertion_inspect/assertions/rows/0/roles/1/value",
            json!({"unsupported": "shipment"}),
        ),
        (
            "/assertion_inspect/assertions/rows/2/fallback",
            json!("unsupported"),
        ),
        (
            "/assertion_inspect/assertions/rows/1/time/anchor/target/generation",
            json!("0"),
        ),
        (
            "/assertion_inspect/assertions/rows/0/assertion_id/memory_id",
            json!("340282366920938463463374607431768211456"),
        ),
        (
            "/assertion_inspect/assertions/rows/1/circumstances/0/value/quantity/value/value",
            json!("2e3"),
        ),
        (
            "/assertion_inspect/assertions/rows/1/time/span/end",
            json!(30),
        ),
        (
            "/assertion_inspect/receipt/compose/completed/outcomes/rows/3/outcome/rejected",
            json!("malformed_time"),
        ),
        (
            "/assertion_inspect/receipt/admit/completed/diagnostics/rows/0/path",
            Value::Null,
        ),
        ("/assertion_inspect/assertions/total", json!(2)),
        ("/source_context/created_at/zone", json!("floating")),
        (
            "/source_context/created_at/precision",
            json!("unknown_within_range"),
        ),
    ] {
        let mut invalid_body = body.clone();
        *invalid_body.pointer_mut(field).expect("fixture field") = invalid;
        let reply = invalid_body.to_string();
        let edge = mock_edge(vec![(200, &reply)]).await;
        let error = client(&edge)
            .with_retry_policy(HttpRetryPolicy::none())
            .memory_inspect(
                REPORTED_MEMORY_ID,
                &brain_db_sdk::http::MemoryInspectQuery::default(),
            )
            .await
            .expect_err(field);
        assert_eq!(error.code, "protocol", "{field}");
        assert!(
            error.message.contains("/inspect response:"),
            "{field}: {error}"
        );
    }
}

#[tokio::test]
async fn entity_reads_hit_their_routes() {
    let edge = mock_edge(vec![(200, ENTITIES)]).await;
    let out = client(&edge)
        .list_entities(&ListEntitiesQuery {
            prefix: Some("Ada L".to_string()),
            include_merged: Some(false),
            limit: Some(5),
            ..Default::default()
        })
        .await
        .expect("list_entities");
    assert_route(
        &edge,
        "GET",
        "/v1/entities?prefix=Ada+L&include_merged=false&limit=5",
    );
    assert_eq!(out.count, 1);
    assert_eq!(
        out.entities[0].canonical_name.as_deref(),
        Some("Ada Lovelace")
    );
    assert_eq!(out.entities[0].aliases, ["Ada"]);
    assert_eq!(out.entities[0].merged_into, None);

    let edge = mock_edge(vec![(200, ENTITY)]).await;
    let out = client(&edge).get_entity("e1").await.expect("get_entity");
    assert_route(&edge, "GET", "/v1/entities/e1");
    assert_eq!(out.entity_type_id, 7);
    assert_eq!(out.mention_count, 3);

    let edge = mock_edge(vec![(200, r#"{"relations":[],"count":0}"#)]).await;
    client(&edge)
        .list_relations(
            "e1",
            &ListRelationsQuery {
                direction: Some("from".to_string()),
                relation_type: Some("works_at".to_string()),
                ..Default::default()
            },
        )
        .await
        .expect("list_relations");
    let path = path_of(&edge);
    assert!(path.starts_with("/v1/entities/e1/relations?"), "{path}");
    // The edge reads this filter as `type`; `relation_type` is the Rust field
    // name and would be ignored on the wire.
    assert!(path.contains("type=works_at"), "{path}");
    assert!(!path.contains("relation_type="), "{path}");
}

#[tokio::test]
async fn a_default_query_sends_no_query_string() {
    // Every filter is optional, and an unset one must not be sent: the edge's
    // own default is the answer, not the zero value of the Rust type.
    let edge = mock_edge(vec![(200, ENTITIES)]).await;
    let _ = client(&edge)
        .list_entities(&ListEntitiesQuery::default())
        .await;
    assert_route(&edge, "GET", "/v1/entities");
}

#[tokio::test]
async fn statement_detail_preserves_decimal_evidence_ids() {
    let edge = mock_edge(vec![(200, STATEMENT)]).await;
    let out = client(&edge)
        .get_statement("s1", &GetStatementQuery::default())
        .await
        .expect("get_statement");
    assert_eq!(out.evidence, ["340282366920938463463374607431768211455"]);
    assert_eq!(out.polarity, Polarity::Negative);
    assert_eq!(
        (
            out.subject_name.as_deref(),
            out.subject_kind.as_deref(),
            out.object_name.as_deref(),
            out.object_kind.as_deref()
        ),
        (
            Some("Ada Lovelace"),
            Some("person"),
            Some("Charles Babbage"),
            None
        )
    );
}

#[tokio::test]
async fn statement_detail_requires_evidence() {
    let mut reply: serde_json::Value = serde_json::from_str(STATEMENT).unwrap();
    reply.as_object_mut().unwrap().remove("evidence").unwrap();
    let reply = reply.to_string();
    let edge = mock_edge(vec![(200, &reply)]).await;
    let error = client(&edge)
        .get_statement("s1", &GetStatementQuery::default())
        .await
        .expect_err("missing evidence must fail the statement response");
    assert_eq!(error.code, "protocol");
    assert!(
        error.message.contains("missing field `evidence`"),
        "{error}"
    );
}

#[tokio::test]
async fn a_false_flag_is_sent_rather_than_skipped() {
    // `follow_supersession` defaults to true on the edge, so a client that
    // could not send `false` could not ask for the exact row it named.
    let edge = mock_edge(vec![(200, STATEMENT)]).await;
    client(&edge)
        .get_statement(
            "s1",
            &GetStatementQuery {
                follow_supersession: Some(false),
            },
        )
        .await
        .expect("get_statement");
    assert_route(&edge, "GET", "/v1/statements/s1?follow_supersession=false");
}

#[tokio::test]
async fn an_id_cannot_reshape_the_route() {
    // Ids are caller data. Unescaped, `../` or a `?` would address a different
    // route entirely.
    let edge = mock_edge(vec![(200, ENTITY)]).await;
    client(&edge)
        .get_entity("../schema?x=1")
        .await
        .expect("get_entity");
    assert_route(&edge, "GET", "/v1/entities/%2E%2E%2Fschema%3Fx%3D1");
}

#[tokio::test]
async fn write_assertion_contract_statement_and_relation_reads_hit_their_routes() {
    let edge = mock_edge(vec![(200, STATEMENTS)]).await;
    let out = client(&edge)
        .list_statements(&ListStatementsQuery {
            predicate: Some("knows".to_string()),
            only_current: Some(false),
            min_confidence: Some(0.5),
            ..Default::default()
        })
        .await
        .expect("list_statements");
    let path = path_of(&edge);
    assert!(path.starts_with("/v1/statements?"), "{path}");
    assert!(path.contains("predicate=knows"), "{path}");
    assert!(path.contains("only_current=false"), "{path}");
    assert!(path.contains("min_confidence=0.5"), "{path}");
    assert_eq!(out.count, 2);
    assert_eq!(out.statements[0].evidence, ["42"]);
    // The object side is a tagged union, not a string: `kind` selects the arm.
    match &out.statements[0].object {
        StatementObject::Entity { id } => assert_eq!(id, "e2"),
        other => panic!("expected an entity object, got {other:?}"),
    }
    match &out.statements[1].object {
        StatementObject::Value {
            value: StatementValue::Text { value },
        } => assert_eq!(value, "tea"),
        other => panic!("expected a text value object, got {other:?}"),
    }

    let edge = mock_edge(vec![(200, RELATION)]).await;
    let out = client(&edge)
        .with_retry_policy(HttpRetryPolicy::new(1, Duration::ZERO, Duration::ZERO))
        .get_relation("r1", &GetRelationQuery::default())
        .await
        .expect("get_relation");
    assert_route(&edge, "GET", "/v1/relations/r1");
    assert_eq!(
        (
            out.identity.relation_id.as_str(),
            out.identity.relation_type.as_str()
        ),
        ("r1", "works_at")
    );
    assert!(!out.identity.symmetric);
    assert_eq!(out.identity.evidence.count, 1);
    assert_eq!(out.identity.evidence.sources[0].memory_id, "42");
    assert_eq!(
        (
            out.from_name.as_deref(),
            out.from_kind.as_deref(),
            out.to_name.as_deref(),
            out.to_kind.as_deref()
        ),
        (Some("Ada Lovelace"), Some("person"), None, None)
    );
    assert_eq!(out.identity.evidence.sources[0].assertion_id, None);
    assert!((out.record.confidence - 0.9).abs() < f32::EPSILON);
    assert_eq!(
        (out.polarity, out.modality),
        (Polarity::Negative, Modality::Scheduled)
    );
}

#[tokio::test]
async fn a_read_carries_the_supersession_chain_and_its_provenance() {
    // Without these, the head of a chain was indistinguishable from a row that
    // had never been revised: `superseded_by` absent is what makes this row
    // the current one, `supersedes` and `chain_root` are what make its history
    // reachable at all.
    let edge = mock_edge(vec![(200, STATEMENT_SUCCESSOR)]).await;
    let out = client(&edge)
        .get_statement("s2", &GetStatementQuery::default())
        .await
        .expect("get_statement");
    assert_eq!(out.version, 2);
    assert_eq!(out.supersedes.as_deref(), Some("s1"));
    assert_eq!(
        out.superseded_by, None,
        "nothing replaced it — it is the head"
    );
    assert_eq!(out.chain_root, "s1", "the claim's identity, not this row's");
    assert_eq!(out.extractor_id, 4);
    assert_eq!(out.extracted_at_unix_nanos, 77);
    assert_eq!(out.schema_version, 3);
    assert_eq!(
        (out.tombstoned_at_unix_nanos, out.tombstone_reason),
        (0, TombstoneReason::None)
    );

    let edge = mock_edge(vec![(200, RELATION_SUCCESSOR)]).await;
    let out = client(&edge)
        .get_relation("r2", &GetRelationQuery::default())
        .await
        .expect("get_relation");
    // The blob a supersede would otherwise drop, read back as hex.
    let typed = &out.record;
    assert_eq!(typed.properties.as_deref(), Some("0badc0de"));
    assert_eq!(typed.version, 2);
    assert_eq!(typed.supersedes.as_deref(), Some("r1"));
    assert_eq!(typed.superseded_by, None);
    assert_eq!(typed.chain_root, "r1");
    assert_eq!(typed.extractor_id, 4);
    assert_eq!(typed.extracted_at_unix_nanos, 77);
    assert_eq!(typed.tombstoned_at_unix_nanos, 0);
    assert_eq!(
        (out.polarity, out.modality),
        (Polarity::Negative, Modality::Permitted)
    );
}

#[tokio::test]
async fn relation_list_carries_the_projected_label_predicate_symmetry_and_sources() {
    let body = format!(
        r#"{{"relations":[{RELATION},{{
            "relation_id":"r7","relation_type":"brain:related_to",
            "open_label":{{"text":"is the lead at","definition":"holds a leading position",
                "role":{{"slot":"qualifier","name":"organization"}},"predicate_id":9}},
            "symmetric":true,
            "evidence":{{"assertion_times":[],"count":40,"sources":[
                {{"memory_id":"42","assertion_id":{{"memory_id":"42","generation":"9007199254740993","ordinal":2}}}},
                {{"memory_id":"43","assertion_id":null}}]}},
            "from_entity":"e1","to_entity":"e2",
            "record":{{"confidence":0.5,"valid_from_unix_nanos":0,"valid_to_unix_nanos":0,
                "tombstoned":false,"properties":null,"version":1,"superseded_by":null,
                "supersedes":null,"chain_root":"r7","extractor_id":0,
                "extracted_at_unix_nanos":1,"tombstoned_at_unix_nanos":0}},
            "polarity":"negative","modality":"possible","recurrence":"single"
        }}],"count":2}}"#
    );
    let edge = mock_edge(vec![(200, &body)]).await;
    let list = client(&edge)
        .list_relations(
            "e1",
            &ListRelationsQuery {
                label: Some("is the lead at".into()),
                as_of_unix_nanos: Some(5),
                ..ListRelationsQuery::default()
            },
        )
        .await
        .expect("list relations");
    assert_route(
        &edge,
        "GET",
        "/v1/entities/e1/relations?label=is+the+lead+at&as_of_unix_nanos=5",
    );
    let [typed, projected] = list.relations.as_slice() else {
        panic!("expected a declared relation and a projected one");
    };
    assert!((typed.record.confidence - 0.9).abs() < f32::EPSILON);
    assert!(projected.identity.symmetric);
    let label = projected.identity.open_label.as_ref().expect("open label");
    assert_eq!(label.predicate_id, Some(9));
    assert_eq!(
        label
            .role
            .as_ref()
            .map(|role| (role.slot, role.name.as_deref())),
        Some((GenericRelationSlot::Qualifier, Some("organization")))
    );
    let evidence = &projected.identity.evidence;
    assert_eq!(
        evidence.count, 40,
        "the count is not bounded by the listed sources"
    );
    assert_eq!(
        evidence.sources[0]
            .assertion_id
            .as_ref()
            .map(|id| id.generation),
        Some(9_007_199_254_740_993)
    );
    assert_eq!(evidence.sources[1].assertion_id, None);
}

#[tokio::test]
async fn a_merged_away_id_is_disclosed_by_resolved_from() {
    // The edge walked `e1 → e5 → e9` and answered with e9. Nothing else in the
    // body says the id moved, so a caller blind to `resolved_from` files e9's
    // name, aliases and mentions under the e1 it asked for.
    let edge = mock_edge(vec![(200, ENTITY_REDIRECTED)]).await;
    let out = client(&edge).get_entity("e1").await.expect("get_entity");
    assert_eq!(out.entity_id, "e9", "the survivor, not the id requested");
    assert_eq!(out.resolved_from, ["e1", "e5"]);
    assert_eq!(out.duplicate_candidates, ["e3"]);
    // `update_entity` replaces this blob, so a caller must be able to read it.
    assert_eq!(out.attributes.as_deref(), Some("0badc0de"));
}

#[tokio::test]
async fn an_edge_that_omits_the_provenance_fields_still_decodes() {
    // A missing field must cost the caller that field, not the whole read.
    let edge = mock_edge(vec![(200, ENTITY)]).await;
    let out = client(&edge).get_entity("e1").await.expect("get_entity");
    assert_eq!(out.resolved_from, Vec::<String>::new());
    assert_eq!(out.duplicate_candidates, Vec::<String>::new());
    assert_eq!(out.attributes, None);

    let edge = mock_edge(vec![(200, RELATION)]).await;
    let out = client(&edge)
        .get_relation("r1", &GetRelationQuery::default())
        .await
        .expect("get_relation");
    let typed = &out.record;
    assert_eq!((typed.version, typed.chain_root.as_str()), (1, "r1"));
    assert_eq!(
        (typed.properties.as_deref(), typed.superseded_by.as_deref()),
        (None, None)
    );

    let edge = mock_edge(vec![(200, STATEMENT)]).await;
    let out = client(&edge)
        .get_statement("s1", &GetStatementQuery::default())
        .await
        .expect("get_statement");
    assert_eq!(
        (out.version, out.schema_version, out.tombstone_reason),
        (0, 0, TombstoneReason::None)
    );
    assert_eq!((out.supersedes, out.superseded_by), (None, None));
}

#[tokio::test]
async fn recall_sends_only_contract_keys() {
    let edge = mock_edge(vec![(200, RECALL_EMPTY), (200, RECALL_EMPTY)]).await;
    let client = client(&edge);
    client
        .recall(&RecallInput {
            query: "kettle".into(),
            kinds: vec![MemoryKind::Semantic],
            speaker: Some("Ada".into()),
            entity: Some("e1".into()),
            state: Some(MemoryListState::Forgotten),
            ..Default::default()
        })
        .await
        .expect("filtered recall");
    client
        .recall(&RecallInput {
            query: "kettle".into(),
            ..Default::default()
        })
        .await
        .expect("default recall");

    let seen = edge.seen();
    let filtered: serde_json::Value = serde_json::from_str(&seen[0].body).unwrap();
    assert_eq!(
        filtered,
        serde_json::json!({
            "query": "kettle",
            "kinds": ["semantic"],
            "speaker": "Ada",
            "entity": "e1",
            "state": "forgotten"
        })
    );
    let defaults: serde_json::Value = serde_json::from_str(&seen[1].body).unwrap();
    assert_eq!(defaults, serde_json::json!({"query": "kettle"}));
}

/// A shaped recall: the request declares a cell and a shape, and the answer
/// carries claims, the disposition and per-hit detail in the edge's spelling.
#[tokio::test]
async fn write_assertion_contract_shaped_recall_round_trips_claims_and_hit_detail() {
    let edge = mock_edge(vec![(
        200,
        r#"{"shape":"singular","evidence_complete":true,"checked_answer":null,
            "memories":[{"memory_id":"340282366920938463463374607431768211455","text":"Arrived yesterday.",
              "attachments":[{"text":"a red kite over the beach","media_type":"image/jpeg"},
                {"text":"ticket stub","media_type":"image/png"}],
              "similarity_score":0.7,"fused_score":0.5,"rerank_score":null,
              "confidence":0.9,"salience_now":0.5,"kind":"semantic","ingested_at":"7",
              "creator":"Nate",
              "space_id":null,"session_id":"3",
              "edges":[{"target":"12","kind":"derived_from","weight":0.25}],
              "contributing_retrievers":["semantic","graph","statement","a_future_lane"],
              "exchange":[{"memory_id":"12","text":null,"ingested_at":"4","creator":null,"matched":false}],
              "claims":[{"holder":{"id":"0190a8b2-7c3d-7e4f-8a1b-2c3d4e5f6a7c","name":"Ada","kind":"person"},
                "subject_text":"Ada","relation":{"class":"property","label":"lives in","cardinality":"one"},
                "value":{"type":"entity","entity":{"id":"0190a8b2-7c3d-7e4f-8a1b-2c3d4e5f6a7e","name":"Lisbon","kind":"place"},"classes":["city"]},
                "polarity":"positive","modality":"actual","kind":"state",
                "event_at_unix_nanos":1700000000000000000,"assertion_times":[],"currency":"current",
                "sources":{"count":1,"first":[{"memory_id":"340282366920938463463374607431768211455","session_ordinal":null}]}}],
              "salience_initial":0.4,
              "lsn":"11","flags":1,"consolidated_at_unix_nanos":null,
              "created_at":{"value":{"civil":{"year":2022,"month":11,"day":11,"hour":0,"minute":6,
                "second":0,"nanosecond":0}},"precision":"minute","zone":"floating"},
              "assertion":{"id":{"memory_id":"340282366920938463463374607431768211455",
                "generation":"9007199254740993","ordinal":2},
                "time":{"start":{"known":{"civil":{"year":2022,"month":11,"day":10,
                  "hour":0,"minute":0,"second":0,"nanosecond":0}}},
                  "end":{"known":{"civil":{"year":2022,"month":11,"day":11,
                  "hour":0,"minute":0,"second":0,"nanosecond":0}}},
                  "precision":"day","approximate":false,"span":{"start":8,"end":17},
                  "anchor":null,"text":"yesterday"}},
              "edges_out_count":1,"edges_in_count":0}],
            "shape_disposition":"honoured","relevance":"matched",
            "cell":{"subject":"0190a8b2-7c3d-7e4f-8a1b-2c3d4e5f6a7c","predicate":"app:lives_in"},
            "claims":[{"statement_id":"0190a8b2-7c3d-7e4f-8a1b-2c3d4e5f6a7d","assertion_times":[],
              "object_label":"Lisbon","state":"current","polarity":"positive","tier":"asserted","confidence":0.8,
              "valid_from_unix_nanos":1,"valid_to_unix_nanos":0,
              "evidence":["340282366920938463463374607431768211455"]}],
            "sets":[],"paths":[],
            "claims_next_cursor":"0aff","is_final":true,"cumulative_count":1,
            "estimated_remaining":0,"settled_through_lsn":"0","accepted_write_lsn":"0"}"#,
    )])
    .await;
    let cell = RecallCell {
        subject: "0190a8b2-7c3d-7e4f-8a1b-2c3d4e5f6a7c".to_string(),
        predicate: "app:lives_in".to_string(),
    };
    let out = client(&edge)
        .recall(&RecallInput {
            query: "where does Ada live?".to_string(),
            want: Some(Want::Singular),
            resolved_cell: Some(cell.clone()),
            include_edges: true,
            kinds: vec![MemoryKind::Semantic],
            session_filter: Some(vec![3]),
            claims_cursor: Some("01ab".to_string()),
            ..Default::default()
        })
        .await
        .expect("recall");

    let body: serde_json::Value = serde_json::from_str(&edge.seen()[0].body).unwrap();
    assert_eq!(body["want"], "singular");
    assert_eq!(body["resolved_cell"]["predicate"], "app:lives_in");
    assert_eq!(body["include_edges"], true);
    assert_eq!(body["kinds"], serde_json::json!(["semantic"]));
    assert_eq!(body["session_filter"], serde_json::json!(["3"]));
    assert_eq!(body["claims_cursor"], "01ab");
    for unset in ["include_text", "salience_floor", "age_bound_unix_nanos"] {
        assert!(body.get(unset).is_none(), "{unset} must be absent");
    }

    assert_eq!(out.shape, "singular");
    assert_eq!(out.shape_disposition, ShapeDisposition::Honoured);
    assert_eq!(out.cell, Some(cell));
    assert_eq!(out.claims[0].state, ClaimState::Current);
    assert_eq!(out.claims[0].tier, TrustTier::Asserted);
    assert_eq!(out.claims[0].polarity, Polarity::Positive);
    assert_eq!(out.claims_next_cursor.as_deref(), Some("0aff"));
    assert_eq!(out.claims[0].object_entity_id, None);
    assert_eq!(out.claims[0].evidence[0], out.memories[0].memory_id);
    assert_eq!(out.empty_reason, None);
    assert_eq!(out.estimated_remaining, Some(0));
    let hit = &out.memories[0];
    let described: Vec<(&str, &str)> = hit
        .attachments
        .iter()
        .map(|row| (row.text.as_str(), row.media_type.as_str()))
        .collect();
    assert_eq!(
        described,
        [
            ("a red kite over the beach", "image/jpeg"),
            ("ticket stub", "image/png")
        ]
    );
    assert_eq!(hit.exchange[0].attachments, Vec::<SourceAttachment>::new());
    assert_eq!(
        hit.contributing_retrievers,
        vec![
            RetrieverName::Semantic,
            RetrieverName::Graph,
            RetrieverName::Statement,
            RetrieverName::Unknown
        ]
    );
    let [claim] = hit.claims.as_slice() else {
        panic!("expected one hit claim");
    };
    assert_eq!(claim.subject_text, "Ada");
    assert_eq!(
        claim.relation,
        RecallClaimRelation::Property {
            label: "lives in".to_string(),
            cardinality: RecallPropertyCardinality::One,
        }
    );
    assert_eq!(claim.polarity, Polarity::Positive);
    assert_eq!(claim.event_at_unix_nanos, Some(1_700_000_000_000_000_000));
    assert_eq!(
        claim.sources.first()[0].memory_id,
        "340282366920938463463374607431768211455"
    );
    assert_eq!(out.sets, []);
    let edges = hit.edges.as_ref().expect("edges were asked for");
    assert_eq!(
        (edges[0].target.as_str(), edges[0].kind),
        ("12", EdgeKind::DerivedFrom)
    );
    assert_eq!((hit.session_id, hit.lsn), (Some(3), 11));
    assert_eq!(hit.ingested_at, 7);
    assert_eq!(hit.created_at, Some(civil_minute()));
    let assertion = hit.assertion.as_ref().expect("promoting assertion");
    assert_eq!(assertion.id.memory_id, hit.memory_id);
    assert_eq!(assertion.id.generation, 9_007_199_254_740_993);
    assert_eq!(assertion.id.ordinal, 2);
    let time = assertion.time.as_ref().expect("promoting assertion time");
    assert_eq!(time.precision, TimePrecision::Day);
    assert!(time.anchor.is_none());
    assert_eq!(
        time.start,
        TimeBound::Known(TimePoint::Civil(civil_clock(10, 0)))
    );
    assert_eq!(
        time.end,
        TimeBound::Known(TimePoint::Civil(civil_clock(11, 0)))
    );
    assert!(!time.approximate);
    let span = time.span.expect("promoting assertion time span");
    assert_eq!((span.start, span.end), (8, 17));
    assert_eq!(time.text.as_deref(), Some("yesterday"));
    assert_eq!(hit.exchange[0].ingested_at, 4);
    assert!(hit.exchange[0].created_at.is_none());
    assert!(hit.exchange[0].assertion.is_none());
    assert_eq!(hit.kind, MemoryKind::Semantic);
    assert_eq!(
        hit.space_id, None,
        "a namespace-scoped hit with no nameable space"
    );
}

#[tokio::test]
async fn space_status_counts_are_numbers_and_write_lsns_are_strings() {
    let body = serde_json::json!({
        "settled": false,
        "quiescent": false,
        "accepted_write_lsn": "18446744073709551615",
        "settled_through_lsn": "9007199254740993",
        "embedding_pending": 10,
        "extraction_pending": 1,
        "entity_resolution_pending": 2,
        "statement_indexing_pending": 3,
        "lexical_publication_pending": 4,
        "statement_vectors_queued": 5,
        "statement_vectors_in_flight": 6,
        "links_pending": 12,
        "auto_edges_pending": 7,
        "temporal_edges_pending": 8,
        "consolidation_pending": 13,
        "failed_writes": 9,
        "open_references": 14,
        "ambiguous_references": 15,
        "unkeyed_references": 17,
        "refused_facts": 16,
        "processing_lag": 11,
        "processing_lag_budget": 1_000_000,
        "first_failure": {
            "write_lsn": "9007199254740994", "member": 0,
            "stage": "extraction", "cause": "permanent_provider_failure"
        },
        "latest_failure": {
            "write_lsn": "9007199254740995", "member": 1,
            "stage": "embedding", "cause": "retry_exhausted",
            "at_unix_nanos": 1_700_000_000_000_000_000_u64, "memory_id": "340282366920938463463374607431768211455"
        },
        "schema_rederivation": {
            "schema_generation_id": "00".repeat(32), "state": "idle", "scan_complete": false,
            "examined": "0", "replaced": "0", "skipped": "0", "pending": "0", "failed": "0"
        }
    });
    let reply = body.to_string();
    let edge = mock_edge(vec![(200, &reply)]).await;
    let status = client(&edge)
        .space_status("work/notes")
        .await
        .expect("space status");
    assert_route(&edge, "GET", "/v1/spaces/work%2Fnotes/status");
    assert_eq!(
        [
            status.extraction_pending,
            status.entity_resolution_pending,
            status.statement_indexing_pending,
            status.lexical_publication_pending,
            status.statement_vectors_queued,
            status.statement_vectors_in_flight,
            status.auto_edges_pending,
            status.temporal_edges_pending,
            status.failed_writes,
            status.embedding_pending,
            status.processing_lag,
            status.processing_lag_budget,
            status.links_pending,
            status.consolidation_pending,
            status.open_references,
            status.ambiguous_references,
            status.refused_facts,
            status.unkeyed_references,
        ],
        [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 1_000_000, 12, 13, 14, 15, 16, 17]
    );
    assert!(!status.quiescent);
    assert_eq!(status.accepted_write_lsn, u64::MAX);
    assert_eq!(status.settled_through_lsn, 9_007_199_254_740_993);
    let first = status.first_failure.expect("first failure");
    assert_eq!(first.write_lsn, 9_007_199_254_740_994);
    assert_eq!(first.member, 0);
    assert_eq!(first.stage, LifecycleStage::Extraction);
    assert_eq!(first.cause, LifecycleFailureCause::PermanentProviderFailure);
    assert_eq!((first.at_unix_nanos, first.memory_id), (None, None));
    let latest = status.latest_failure.expect("latest failure");
    assert_eq!(latest.write_lsn, 9_007_199_254_740_995);
    assert_eq!(latest.member, 1);
    assert_eq!(latest.stage, LifecycleStage::Embedding);
    assert_eq!(latest.cause, LifecycleFailureCause::RetryExhausted);
    assert_eq!(latest.at_unix_nanos, Some(1_700_000_000_000_000_000));
    assert_eq!(
        latest.memory_id.as_deref(),
        Some("340282366920938463463374607431768211455")
    );

    for field in [
        "extraction_pending",
        "entity_resolution_pending",
        "statement_indexing_pending",
        "lexical_publication_pending",
        "statement_vectors_queued",
        "statement_vectors_in_flight",
        "auto_edges_pending",
        "temporal_edges_pending",
        "failed_writes",
        "embedding_pending",
        "processing_lag",
        "processing_lag_budget",
        "links_pending",
        "consolidation_pending",
        "open_references",
        "ambiguous_references",
        "unkeyed_references",
        "refused_facts",
    ] {
        let mut invalid = body.clone();
        invalid[field] = serde_json::Value::String(body[field].to_string());
        let reply = invalid.to_string();
        let edge = mock_edge(vec![(200, &reply)]).await;
        let error = client(&edge)
            .space_status("work/notes")
            .await
            .expect_err("string count");
        assert_eq!(error.code, "protocol");
        assert!(error.message.contains(&format!("{field}:")), "{error}");
    }

    for failure in ["first_failure", "latest_failure"] {
        for field in ["stage", "cause"] {
            for value in [serde_json::json!(0), serde_json::json!("unknown_name")] {
                let mut invalid = body.clone();
                invalid[failure][field] = value;
                let reply = invalid.to_string();
                let edge = mock_edge(vec![(200, &reply)]).await;
                let error = client(&edge)
                    .space_status("work/notes")
                    .await
                    .expect_err("invalid lifecycle failure name");
                assert_eq!(error.code, "protocol");
                assert!(error.message.contains(&format!("{field}:")), "{error}");
            }
        }
    }
}

#[tokio::test]
async fn space_status_refuses_a_reply_missing_any_resolution_count() {
    let body = serde_json::json!({
        "settled": true, "quiescent": true,
        "accepted_write_lsn": "7", "settled_through_lsn": "7",
        "embedding_pending": 0, "extraction_pending": 0, "entity_resolution_pending": 0,
        "statement_indexing_pending": 0, "lexical_publication_pending": 0,
        "statement_vectors_queued": 0, "statement_vectors_in_flight": 0,
        "links_pending": 0, "auto_edges_pending": 0, "temporal_edges_pending": 0,
        "consolidation_pending": 0, "failed_writes": 0,
        "open_references": 3, "ambiguous_references": 2, "unkeyed_references": 4,
        "refused_facts": 1,
        "processing_lag": 0, "processing_lag_budget": 1_024,
        "first_failure": null, "latest_failure": null,
        "schema_rederivation": {
            "schema_generation_id": "00".repeat(32), "state": "idle", "scan_complete": false,
            "examined": "0", "replaced": "0", "skipped": "0", "pending": "0", "failed": "0"
        }
    });
    let reply = body.to_string();
    let edge = mock_edge(vec![(200, &reply)]).await;
    let status = client(&edge)
        .space_status("work/notes")
        .await
        .expect("open, ambiguous and unkeyed references and refused facts decode");
    assert_eq!(
        (
            status.open_references,
            status.ambiguous_references,
            status.unkeyed_references,
            status.refused_facts
        ),
        (3, 2, 4, 1)
    );
    assert!(status.settled && status.quiescent);
    assert_eq!(status.failed_writes, 0, "resolution counts never fold in");
    for field in [
        "open_references",
        "ambiguous_references",
        "unkeyed_references",
        "refused_facts",
    ] {
        let mut missing = body.clone();
        missing.as_object_mut().unwrap().remove(field);
        let reply = missing.to_string();
        let edge = mock_edge(vec![(200, &reply)]).await;
        let error = client(&edge)
            .space_status("work/notes")
            .await
            .expect_err("missing resolution count");
        assert_eq!(error.code, "protocol", "{field}");
    }
}

#[tokio::test]
async fn space_status_refuses_a_resolution_count_outside_u64() {
    let body = serde_json::json!({
        "settled": true, "quiescent": true,
        "accepted_write_lsn": "7", "settled_through_lsn": "7",
        "embedding_pending": 0, "extraction_pending": 0, "entity_resolution_pending": 0,
        "statement_indexing_pending": 0, "lexical_publication_pending": 0,
        "statement_vectors_queued": 0, "statement_vectors_in_flight": 0,
        "links_pending": 0, "auto_edges_pending": 0, "temporal_edges_pending": 0,
        "consolidation_pending": 0, "failed_writes": 0,
        "open_references": 3, "ambiguous_references": 2, "unkeyed_references": 4,
        "refused_facts": 1,
        "processing_lag": 0, "processing_lag_budget": 1_024,
        "first_failure": null, "latest_failure": null,
        "schema_rederivation": {
            "schema_generation_id": "00".repeat(32), "state": "idle", "scan_complete": false,
            "examined": "0", "replaced": "0", "skipped": "0", "pending": "0", "failed": "0"
        }
    })
    .to_string();
    for (field, kept) in [
        ("open_references", r#""open_references":3"#),
        ("ambiguous_references", r#""ambiguous_references":2"#),
        ("unkeyed_references", r#""unkeyed_references":4"#),
        ("refused_facts", r#""refused_facts":1"#),
    ] {
        assert!(body.contains(kept), "{body}");
        let max = body.replace(kept, &format!(r#""{field}":{}"#, u64::MAX));
        let edge = mock_edge(vec![(200, &max)]).await;
        client(&edge)
            .space_status("work/notes")
            .await
            .unwrap_or_else(|error| panic!("{field} = u64::MAX decodes: {error}"));
        for value in [
            "-1",
            "1.5",
            "null",
            "18446744073709551616",
            r#""3""#,
            "true",
        ] {
            let reply = body.replace(kept, &format!(r#""{field}":{value}"#));
            let edge = mock_edge(vec![(200, &reply)]).await;
            let error = client(&edge)
                .space_status("work/notes")
                .await
                .expect_err("a resolution count outside u64 is refused");
            assert_eq!(error.code, "protocol", "{field} = {value}");
        }
    }
}

#[tokio::test]
async fn memories_http_space_state_counts() {
    let body = r#"{
        "extraction":"disabled",
        "counts":{"state":"exact","value":{
            "memories":{"exactness":"exact","value":12},
            "entities":{"exactness":"unindexed"},
            "relations":{"exactness":"exact","value":1},
            "sessions":{"exactness":"exact","value":1},
            "statements":{"exactness":"exact","value":7},
            "forgotten":{"exactness":"exact","value":2}
        }},
        "by_kind":{"state":"exact","value":{
            "episodic":{"exactness":"exact","value":8},
            "semantic":{"exactness":"exact","value":4},
            "consolidated":{"exactness":"unindexed"}
        }},
        "stored_bytes":{"state":"unknown","reason":"rebuilding"},
        "stats_epoch":17
    }"#;
    let paused = body.replace(r#""extraction":"disabled""#, r#""extraction":"paused""#);
    let missing = body.replace(r#""extraction":"disabled","#, "");
    let plain_count = body.replace(r#"{"exactness":"exact","value":12}"#, "12");
    let string_count = body.replace(r#"{"exactness":"exact","value":12}"#, r#""12""#);
    let state_tagged_count = body.replace(
        r#"{"exactness":"exact","value":12}"#,
        r#"{"state":"exact","value":12}"#,
    );
    let numeric_bytes = body.replace(
        r#"{"state":"unknown","reason":"rebuilding"}"#,
        r#"{"state":"exact","value":{"records":64,"vectors":32,"lexical":16,"graph":8}}"#,
    );
    let string_value = body.replace(r#""value":12"#, r#""value":"12""#);
    let skipped = concat!(
        "event: lifecycle\n",
        "id: 07070707-0707-0707-0707-070707070707:17\n",
        r#"data: {"position":"17","write_lsn":"12","member":0,"attempt":"1","state":{"state":"skipped","obligation":{"stage":0,"item":"04040404-0404-0404-0404-040404040404","token":"2"}}}"#,
        "\n\n",
    );
    let edge = mock_edge(vec![
        (200, body),
        (200, &plain_count),
        (200, &string_count),
        (200, &string_value),
        (200, &state_tagged_count),
        (200, &numeric_bytes),
        (200, &paused),
        (200, &missing),
        (200, skipped),
    ])
    .await;
    let http =
        client(&edge).with_retry_policy(HttpRetryPolicy::new(1, Duration::ZERO, Duration::ZERO));
    let out = http.space_state("work/notes").await.expect("space state");
    assert_route(&edge, "GET", "/v1/spaces/work%2Fnotes/state");
    assert_eq!(out.extraction, ExtractionMode::Disabled);
    assert_eq!(
        out.counts,
        Known::Exact {
            value: SpaceCounts {
                memories: Count::Exact { value: 12 },
                entities: Count::Unindexed,
                relations: Count::Exact { value: 1 },
                sessions: Count::Exact { value: 1 },
                statements: Count::Exact { value: 7 },
                forgotten: Count::Exact { value: 2 },
            }
        }
    );
    assert_eq!(
        out.by_kind,
        Known::Exact {
            value: MemoryKindCounts {
                episodic: Count::Exact { value: 8 },
                semantic: Count::Exact { value: 4 },
                consolidated: Count::Unindexed,
            }
        }
    );
    assert_eq!(
        out.stored_bytes,
        Known::Unknown {
            reason: UnknownReason::Rebuilding
        }
    );
    assert_eq!(out.stats_epoch, 17);

    for invalid in ["plain count", "string count", "string value", "state tag"] {
        let error = http.space_state("work/notes").await.expect_err(invalid);
        assert_eq!(error.code, "protocol");
        assert!(error.message.contains("memories:"), "{error}");
    }

    let out = http.space_state("work/notes").await.expect("numeric bytes");
    let Known::Exact { value: bytes } = out.stored_bytes else {
        panic!("expected exact stored bytes");
    };
    assert_eq!(
        (bytes.records, bytes.vectors, bytes.lexical, bytes.graph),
        (64, 32, 16, 8)
    );

    for (invalid, expected) in [
        ("unknown extraction mode", "unknown variant `paused`"),
        ("missing extraction mode", "missing field `extraction`"),
    ] {
        let error = http.space_state("work/notes").await.expect_err(invalid);
        assert_eq!(error.code, "protocol");
        assert!(error.message.contains(expected), "{error}");
    }

    let mut feed = http
        .subscribe(&SubscribeQuery::default())
        .await
        .expect("subscribe");
    let Some(Ok(FeedItem::Lifecycle(event))) = feed.next().await else {
        panic!("expected a lifecycle event");
    };
    assert_eq!(event.position, 17);
    let LifecycleState::Skipped { obligation } = event.state else {
        panic!("expected a skipped obligation");
    };
    assert_eq!(obligation.stage, LifecycleStage::Extraction);
    assert_eq!(obligation.item, "04040404-0404-0404-0404-040404040404");
    assert_eq!(obligation.token, 2);
}

#[tokio::test]
async fn write_assertion_contract_status_keeps_idle_complete_and_exact_counters() {
    let mut snapshot = json!({
        "settled": true,
        "quiescent": true,
        "accepted_write_lsn": "43",
        "settled_through_lsn": "43",
        "extraction_pending": 0,
        "entity_resolution_pending": 0,
        "statement_indexing_pending": 0,
        "lexical_publication_pending": 0,
        "statement_vectors_queued": 0,
        "statement_vectors_in_flight": 0,
        "links_pending": 0,
        "auto_edges_pending": 0,
        "temporal_edges_pending": 0,
        "consolidation_pending": 0,
        "failed_writes": 0,
        "open_references": 0,
        "ambiguous_references": 0,
        "unkeyed_references": 0,
        "refused_facts": 0,
        "embedding_pending": 0,
        "processing_lag": 0,
        "processing_lag_budget": 1_024,
        "first_failure": null,
        "latest_failure": null
    });
    for (state, expected, scan_complete, examined, replaced, skipped, generation_byte) in [
        ("idle", SchemaRederivationState::Idle, false, 0, 0, 0, 0x66),
        (
            "complete",
            SchemaRederivationState::Complete,
            true,
            u64::MAX,
            u64::MAX - 2,
            2,
            0xab,
        ),
    ] {
        snapshot["schema_rederivation"] = json!({
            "schema_generation_id": format!("{generation_byte:02x}").repeat(32),
            "state": state,
            "scan_complete": scan_complete,
            "examined": examined.to_string(),
            "replaced": replaced.to_string(),
            "skipped": skipped.to_string(),
            "pending": "0",
            "failed": "0"
        });
        let body = snapshot.to_string();
        let edge = mock_edge(vec![(200, &body)]).await;
        let out = client(&edge).space_status("notes").await.expect("status");
        assert_route(&edge, "GET", "/v1/spaces/notes/status");
        assert!(out.settled);
        assert_eq!((out.accepted_write_lsn, out.settled_through_lsn), (43, 43));
        let progress = out.schema_rederivation;
        assert_eq!(progress.schema_generation_id, [generation_byte; 32]);
        assert_eq!(progress.state, expected);
        assert_eq!(progress.scan_complete, scan_complete);
        assert_eq!(
            (
                progress.examined,
                progress.replaced,
                progress.skipped,
                progress.pending,
                progress.failed
            ),
            (examined, replaced, skipped, 0, 0)
        );
    }
}

#[tokio::test]
async fn a_statement_object_is_internally_tagged() {
    // The tag sits alongside the variant's own fields rather than wrapping
    // them (`{"kind":"entity","id":"…"}`, not `{"kind":"entity","content":…}`),
    // and the tag values are snake_case — `unix_nanos`, not `unixNanos`. Every
    // arm is exercised because a mistagged one decode-fails only on the
    // statements that happen to use it.
    for (object, expect) in [
        (r#"{"kind":"entity","id":"e2"}"#, "entity e2"),
        (r#"{"kind":"memory","id":"m1"}"#, "memory m1"),
        (r#"{"kind":"statement","id":"s2"}"#, "statement s2"),
        (
            r#"{"kind":"value","value":{"type":"text","value":"tea"}}"#,
            "text tea",
        ),
        (
            r#"{"kind":"value","value":{"type":"integer","value":-7}}"#,
            "integer -7",
        ),
        (
            r#"{"kind":"value","value":{"type":"float","value":0.5}}"#,
            "float 0.5",
        ),
        (
            r#"{"kind":"value","value":{"type":"bool","value":true}}"#,
            "bool true",
        ),
        (
            r#"{"kind":"value","value":{"type":"unix_nanos","value":42}}"#,
            "unix_nanos 42",
        ),
        (
            r#"{"kind":"value","value":{"type":"blob","value":"0102ff"}}"#,
            "blob 0102ff",
        ),
        (
            r#"{"kind":"value","value":{"type":"time","value":"T09:30"}}"#,
            "time T09:30",
        ),
    ] {
        let body = STATEMENT.replace(r#"{"kind":"entity","id":"e2"}"#, object);
        let edge = mock_edge(vec![(200, &body)]).await;
        let out = client(&edge)
            .get_statement("s1", &GetStatementQuery::default())
            .await
            .unwrap_or_else(|e| panic!("decode {object}: {e}"));
        let got = match &out.object {
            StatementObject::Entity { id } => format!("entity {id}"),
            StatementObject::Memory { id } => format!("memory {id}"),
            StatementObject::Statement { id } => format!("statement {id}"),
            StatementObject::Value { value } => match value {
                StatementValue::Text { value } => format!("text {value}"),
                StatementValue::Integer { value } => format!("integer {value}"),
                StatementValue::Float { value } => format!("float {value}"),
                StatementValue::Bool { value } => format!("bool {value}"),
                StatementValue::UnixNanos { value } => format!("unix_nanos {value}"),
                StatementValue::Blob { value } => format!("blob {value}"),
                StatementValue::Time { value } => format!("time {value}"),
            },
        };
        assert_eq!(got, expect);
    }
}

#[tokio::test]
async fn graph_fetch_keeps_relation_identity_statements_and_node_kinds() {
    let edge = mock_edge(vec![(
        200,
        r#"{"nodes":[{"id":"n1","kind":"entity","label":"Ada","type_qname":"brain:Person",
              "entity_kind":"person"},
             {"id":"n3","kind":"statement","label":"salary: 1","type_qname":null,
              "entity_kind":null,"state":"contested"}],
            "edges":[{"from_id":"n1","to_id":"n2","kind":"relation","relation_id":"r1",
              "relation_type":"knows","open_label":null,"symmetric":true,
              "evidence":{"assertion_times":[],"count":2,"sources":[]},
              "polarity":"negative","modality":"permitted","recurrence":"single"},
              {"from_id":"n1","to_id":"n3","kind":"has_statement","label":"salary",
               "statement":{"statement_id":"n3","assertion_times":[],"predicate":"brain:salary--01","state":"contested",
                 "polarity":"negative"}},
              {"from_id":"m1","to_id":"m2","kind":"supersedes","label":"supersedes"}]}"#,
    )])
    .await;
    let out = client(&edge)
        .graph_fetch(&GraphFetchQuery {
            limit: Some(10),
            include_statements: Some(true),
            as_of_unix_nanos: Some(7),
            ..Default::default()
        })
        .await
        .expect("graph_fetch");
    assert_route(
        &edge,
        "GET",
        "/v1/graph?limit=10&include_statements=true&as_of_unix_nanos=7",
    );
    assert_eq!(out.nodes[0].type_qname.as_deref(), Some("brain:Person"));
    assert_eq!(out.nodes[0].entity_kind.as_deref(), Some("person"));
    assert_eq!(out.nodes[0].state, None);
    assert_eq!(out.nodes[1].type_qname, None);
    assert_eq!(out.nodes[1].state, Some(ClaimState::Contested));
    let GraphEdgeLabel::Relation {
        identity,
        polarity,
        modality,
        recurrence,
    } = &out.edges[0].label
    else {
        panic!("a relation edge carries its identity");
    };
    assert_eq!(
        (
            identity.relation_id.as_str(),
            identity.relation_type.as_str()
        ),
        ("r1", "knows")
    );
    assert!(identity.symmetric);
    assert_eq!(identity.evidence.count, 2);
    assert_eq!(
        (*polarity, *modality, *recurrence),
        (Polarity::Negative, Modality::Permitted, Recurrence::Single)
    );
    assert_eq!(out.edges[0].statement, None);
    assert_eq!(out.edges[1].label, GraphEdgeLabel::Display("salary".into()));
    let statement = out.edges[1].statement.as_ref().expect("statement edge");
    assert_eq!(
        (
            statement.predicate.as_str(),
            statement.state,
            statement.polarity
        ),
        (
            "brain:salary--01",
            ClaimState::Contested,
            Polarity::Negative
        )
    );
    assert_eq!(out.edges[2].kind, "supersedes");
    // Absent on the last page, and absent is not an error.
    assert_eq!(out.next_cursor, None);
}

#[tokio::test]
async fn graph_fetch_refuses_a_fact_edge_without_its_statement() {
    let edge = mock_edge(vec![(
        200,
        r#"{"nodes":[],"edges":[{"from_id":"n1","to_id":"n2","kind":"fact","label":"knows"}]}"#,
    )])
    .await;
    assert!(client(&edge)
        .graph_fetch(&GraphFetchQuery::default())
        .await
        .is_err());
}

#[tokio::test]
async fn entity_writes_hit_their_routes() {
    let edge = mock_edge(vec![(200, r#"{"entity_id":"e9"}"#)]).await;
    let out = client(&edge)
        .create_entity(&CreateEntityInput {
            entity_type_id: 7,
            canonical_name: "Ada Lovelace".to_string(),
            aliases: vec!["Ada".to_string()],
        })
        .await
        .expect("create_entity");
    assert_route(&edge, "POST", "/v1/entities");
    assert!(edge.seen()[0].body.contains("Ada Lovelace"));
    assert_eq!(out.entity_id, "e9");

    let edge = mock_edge(vec![(
        200,
        r#"{"outcome":"created","tier":"created","confidence":1.0,"entity_id":"e9","candidate_ids":[]}"#,
    )])
    .await;
    let out = client(&edge)
        .resolve_entity(&ResolveEntityInput {
            candidate_name: "Ada".to_string(),
            allow_create: true,
            ..Default::default()
        })
        .await
        .expect("resolve_entity");
    assert_route(&edge, "POST", "/v1/entities/resolve");
    // Unset optional inputs stay off the wire, as everywhere else in this tier.
    let body = &edge.seen()[0].body;
    assert!(body.contains(r#""allow_create":true"#), "{body}");
    assert!(!body.contains("type_hint"), "{body}");
    assert!(!body.contains("resolution_context"), "{body}");
    assert_eq!(out.entity_id.as_deref(), Some("e9"));
    assert_eq!(out.tier, brain_db_sdk::http::ResolutionTier::Created);
    assert_eq!(out.candidate_ids, Vec::<String>::new());
}

const TRAVERSAL_RELATIONS: &str =
    include_str!("../../../contract/fixtures/traversal-relations.json");

#[tokio::test]
async fn traversal_walks_in_step_order_with_identity_direction_and_reached_nodes() {
    let edge = mock_edge(vec![(200, TRAVERSAL_RELATIONS)]).await;
    let start = "00000000-0000-0000-0000-000000000001";
    let out = client(&edge)
        .traverse_relations(
            start,
            &TraverseInput {
                direction: "both".to_string(),
                labels: vec!["coaches".into()],
                max_depth: Some(3),
                valid_from_unix_nanos: Some(10),
                valid_to_unix_nanos: Some(20),
                include_qualified: true,
                ..Default::default()
            },
        )
        .await
        .expect("traverse_relations");
    assert_route(&edge, "POST", &format!("/v1/entities/{start}/traverse"));
    let sent: Value = serde_json::from_str(&edge.seen()[0].body).unwrap();
    assert_eq!(
        sent,
        json!({"direction": "both", "labels": ["coaches"], "max_depth": 3,
            "valid_from_unix_nanos": 10, "valid_to_unix_nanos": 20, "include_qualified": true})
    );
    assert_eq!(out.total_paths, 1);
    assert!(!out.truncated);
    let [declared, open, projected] = out.paths[0].steps.as_slice() else {
        panic!("expected three traversal steps");
    };
    assert_eq!(declared.from, start);
    assert_eq!(declared.to, open.from);
    assert_eq!(open.to, projected.from);
    assert_eq!([declared.depth, open.depth, projected.depth], [1, 2, 3]);
    assert_eq!(
        [declared.direction, open.direction, projected.direction],
        [
            StepDirection::Forward,
            StepDirection::Reverse,
            StepDirection::Forward
        ]
    );
    assert_eq!(declared.recurrence, Recurrence::Recurring);
    assert_eq!(declared.identity.relation_type, "org:works_at");
    assert_eq!(declared.identity.open_label, None);
    assert_eq!(declared.identity.evidence.sources[0].memory_id, "42");
    assert!(open.identity.symmetric);
    assert_eq!(
        open.identity.open_label,
        Some(OpenRelationLabel {
            text: "coaches".into(),
            definition: "provides regular training".into(),
            role: None,
            source_role: None,
            predicate_id: None,
        })
    );
    let label = projected.identity.open_label.as_ref().expect("open label");
    assert_eq!(label.predicate_id, Some(17));
    assert_eq!(
        label.role.as_ref().map(|role| role.slot),
        Some(GenericRelationSlot::Recipient)
    );
    let source = &projected.identity.evidence.sources[0];
    let assertion_id = source.assertion_id.as_ref().expect("projecting assertion");
    assert_eq!(assertion_id.generation, 9_007_199_254_740_993);
    assert_eq!(assertion_id.ordinal, 2);
    assert_eq!(projected.identity.evidence.count, 3);
    assert_eq!(projected.polarity, Polarity::Negative);
    assert_eq!(projected.modality, Modality::Possible);
    assert_eq!(out.nodes.len(), 4);
    assert_eq!(
        (out.nodes[0].name.as_deref(), out.nodes[0].kind.as_deref()),
        (Some("Ada"), Some("person"))
    );
    assert_eq!((&out.nodes[2].name, &out.nodes[2].kind), (&None, &None));
}

#[tokio::test]
async fn traversal_rejects_a_step_without_its_direction_or_evidence() {
    for field in ["direction", "evidence"] {
        let mut response: Value = serde_json::from_str(TRAVERSAL_RELATIONS).unwrap();
        response["paths"][0]["steps"][0]
            .as_object_mut()
            .unwrap()
            .remove(field);
        let body = response.to_string();
        let edge = mock_edge(vec![(200, &body)]).await;
        assert!(
            client(&edge)
                .traverse_relations("e1", &TraverseInput::default())
                .await
                .is_err(),
            "a step without {field} is refused"
        );
    }
}

#[tokio::test]
async fn relation_writes_send_open_wording_and_omit_an_unspecified_definition() {
    let edge = mock_edge(vec![
        (200, r#"{"relation_id":"r1"}"#),
        (200, r#"{"relation_id":"r2"}"#),
        (200, r#"{"new_relation_id":"r3","version":2}"#),
    ])
    .await;
    let client = client(&edge);
    let open = CreateRelationInput {
        relation_type: "coaches".into(),
        definition: Some("provides regular training".into()),
        from_entity: "e1".into(),
        to_entity: "e2".into(),
        ..Default::default()
    };
    assert_eq!(
        client.create_relation(&open).await.unwrap().relation_id,
        "r1"
    );
    let declared = CreateRelationInput {
        relation_type: "org:works_at".into(),
        definition: None,
        ..open
    };
    assert_eq!(
        client.create_relation(&declared).await.unwrap().relation_id,
        "r2"
    );
    let replacement = CreateRelationInput {
        relation_type: "brain:related_to".into(),
        ..declared
    };
    assert_eq!(
        client
            .supersede_relation("r1", &replacement)
            .await
            .unwrap()
            .new_relation_id,
        "r3"
    );
    let seen = edge.seen();
    assert_eq!(seen.len(), 3);
    for (request, path, wording, definition) in [
        (
            &seen[0],
            "/v1/relations",
            "coaches",
            Some("provides regular training"),
        ),
        (&seen[1], "/v1/relations", "org:works_at", None),
        (
            &seen[2],
            "/v1/relations/r1/supersede",
            "brain:related_to",
            None,
        ),
    ] {
        assert_eq!(
            (request.method.as_str(), request.path.as_str()),
            ("POST", path)
        );
        let body: Value = serde_json::from_str(&request.body).unwrap();
        assert_eq!(body["relation_type"], wording);
        assert_eq!(body["from_entity"], "e1");
        assert_eq!(body["to_entity"], "e2");
        assert_eq!(body.get("definition"), definition.map(Value::from).as_ref());
    }
}

#[tokio::test]
async fn schema_routes_are_three_verbs_on_one_path() {
    let edge = mock_edge(vec![(
        200,
        r#"{"namespace":"ns","schema_version":3,"schema_document":"entity Person",
            "uploaded_at_unix_nanos":7}"#,
    )])
    .await;
    let out = client(&edge)
        .get_schema(&SchemaGetQuery {
            namespace: Some("ns".to_string()),
            version: Some(3),
        })
        .await
        .expect("get_schema");
    assert_route(&edge, "GET", "/v1/schema?namespace=ns&version=3");
    assert_eq!(out.schema_document, "entity Person");

    let edge = mock_edge(vec![(
        200,
        r#"{"namespace":"ns","schema_version":4,
            "validation_errors":[]}"#,
    )])
    .await;
    client(&edge)
        .upload_schema(&SchemaUploadInput {
            schema_document: "entity Person".to_string(),
            dry_run: true,
            scope: None,
        })
        .await
        .expect("upload_schema");
    assert_route(&edge, "POST", "/v1/schema");
    let body = &edge.seen()[0].body;
    assert!(body.contains(r#""dry_run":true"#), "{body}");
    // `None` omits the field entirely, which the edge reads as the namespace
    // base. Sending `"scope":null` would be a different request.
    assert!(!body.contains("scope"), "{body}");

    let edge = mock_edge(vec![(
        200,
        r#"{"namespace":"ns","would_be_version":4,"validation_errors":[
            {"code":"E1","message":"bad","line":2,"column":3,"length":4,"severity":"warning"}]}"#,
    )])
    .await;
    let out = client(&edge)
        .validate_schema(&SchemaValidateInput {
            schema_document: "entity ?".to_string(),
            scope: None,
        })
        .await
        .expect("validate_schema");
    assert_route(&edge, "POST", "/v1/schema/validate");
    assert_eq!(out.validation_errors[0].line, 2);
    assert_eq!(
        out.validation_errors[0].severity,
        brain_db_sdk::http::SchemaSeverity::Warning
    );

    let edge = mock_edge(vec![(
        200,
        r#"{"namespace":"ns","schema_version":5,"dropped_count":12,"validation_errors":[]}"#,
    )])
    .await;
    let out = client(&edge)
        .replace_schema(&SchemaReplaceInput {
            schema_document: "entity Person".to_string(),
            force_drop_existing: true,
            scope: None,
        })
        .await
        .expect("replace_schema");
    assert_route(&edge, "PUT", "/v1/schema");
    assert!(edge.seen()[0]
        .body
        .contains(r#""force_drop_existing":true"#));
    assert_eq!(out.dropped_count, 12);
}

#[tokio::test]
async fn write_assertion_contract_schema_validation_keeps_issue_codes() {
    let edge = mock_edge(vec![(
        200,
        r#"{"namespace":"observatory","would_be_version":0,"validation_errors":[{
            "code":"InvalidRoleShape","message":"projection role object must be required",
            "line":14,"column":22,"length":6,"severity":"error"
        }]}"#,
    )])
    .await;
    let out = client(&edge)
        .validate_schema(&SchemaValidateInput {
            schema_document: "namespace observatory\ndefine predicate calibrated {\n    kind: Event\n    roles: [object: optional text]\n}\n".into(),
            scope: Some("space".into()),
        })
        .await
        .expect("validate schema");
    assert_route(&edge, "POST", "/v1/schema/validate");
    let body: Value = serde_json::from_str(&edge.seen()[0].body).unwrap();
    assert_eq!(body["scope"], "space");
    assert_eq!(out.would_be_version, 0);
    let [issue] = out.validation_errors.as_slice() else {
        panic!("expected one schema issue");
    };
    assert_eq!(issue.code, "InvalidRoleShape");
    assert_eq!((issue.line, issue.column, issue.length), (14, 22, 6));
    assert_eq!(issue.severity, brain_db_sdk::http::SchemaSeverity::Error);
}

// --- error mapping ---------------------------------------------------------

#[tokio::test]
async fn an_error_body_becomes_a_structured_error() {
    let edge = mock_edge(vec![(
        404,
        r#"{"code":"resource.not_found","detail":"no such memory"}"#,
    )])
    .await;

    let err = client(&edge).whoami().await.expect_err("must fail");
    assert_eq!(err.status, 404);
    assert_eq!(err.code, "resource.not_found");
    assert_eq!(err.message, "no such memory");
}

#[tokio::test]
async fn a_non_json_error_body_still_yields_an_error() {
    // An edge behind a proxy can return HTML; the client must not die parsing it.
    let edge = mock_edge(vec![(502, "<html>Bad Gateway</html>")]).await;
    let err = client(&edge).whoami().await.expect_err("must fail");
    assert_eq!(err.status, 502);
}

#[tokio::test]
async fn a_transport_failure_is_a_brain_error() {
    // A caller matching on BrainHttpError must not also have to handle a raw
    // reqwest error. Port 1 is reserved and refuses connections.
    let err = BrainHttpClient::new(API_KEY, "http://127.0.0.1:1")
        .with_retry_policy(HttpRetryPolicy::none())
        .whoami()
        .await
        .expect_err("must fail");
    assert_eq!(err.status, 0);
    assert_eq!(err.code, "transport");
}

// --- retry -----------------------------------------------------------------

#[tokio::test]
async fn an_idempotent_verb_retries_a_503_and_succeeds() {
    let edge = mock_edge(vec![
        (
            503,
            r#"{"code":"engine.unavailable","detail":"shard restarting"}"#,
        ),
        (200, WHOAMI),
    ])
    .await;

    client(&edge).whoami().await.expect("retry then succeed");
    assert_eq!(
        edge.seen().len(),
        2,
        "a 503 on an idempotent GET must be retried"
    );
}

#[tokio::test]
async fn an_idempotent_verb_retries_a_429_with_retry_after_and_succeeds() {
    let edge = mock_edge(vec![
        (
            429,
            r#"{"error":{"code":"rate_limited","message":"slow down"}}"#,
        ),
        (200, WHOAMI),
    ])
    .await;

    client(&edge).whoami().await.expect("hinted 429 must retry");
    assert_eq!(edge.seen().len(), 2, "waiting can clear a hinted throttle");
}

#[tokio::test]
async fn a_429_quota_with_retry_after_can_retry() {
    let edge = mock_edge(vec![
        (429, r#"{"type":"https://errors.arc-labs.ai/quota/exceeded","title":"Quota exceeded","status":429,"code":"quota.exceeded","detail":"monthly quota exceeded","instance":"/v1/whoami","trace_id":"quota-test","resets_at":"2027-01-01T00:00:00Z"}"#),
        (200, WHOAMI),
    ]).await;
    client(&edge)
        .whoami()
        .await
        .expect("hinted monthly quota can retry");
    assert_eq!(edge.seen().len(), 2);
}

#[tokio::test]
async fn a_429_without_retry_after_is_a_single_request_verdict() {
    let edge = mock_edge(vec![
        (
            429,
            r#"{"error":{"code":"quota.exceeded","message":"quota"}}"#,
        ),
        (
            429,
            r#"{"error":{"code":"quota.exceeded","message":"quota"}}"#,
        ),
    ])
    .await;

    let err = client(&edge)
        .whoami()
        .await
        .expect_err("unhinted 429 is terminal");
    assert_eq!(err.status, 429);
    assert_eq!(
        edge.seen().len(),
        1,
        "a refusal without a cool-off is not retried"
    );
}

#[tokio::test]
async fn an_edge_field_refusal_reaches_the_caller_with_its_field() {
    let edge = mock_edge(vec![(
        400,
        r#"{"code":"request.invalid","engine_code":"invalid_argument","detail":"text is invalid","errors":[{"field":"text","code":"invalid_argument","message":"text is invalid"}]}"#,
    )])
    .await;

    let err = client(&edge)
        .whoami()
        .await
        .expect_err("field refusal must fail");
    assert_eq!(err.field_errors[0].field, "text");
}

#[tokio::test]
async fn retry_gives_up_after_max_attempts() {
    let body = r#"{"code":"engine.unavailable","detail":"no"}"#;
    let edge = mock_edge(vec![(503, body); 5]).await;

    let err = client(&edge).whoami().await.expect_err("must fail");
    assert_eq!(err.status, 503);
    assert_eq!(
        edge.seen().len(),
        3,
        "max_attempts=3 means three requests, not three retries"
    );
}

#[tokio::test]
async fn the_new_routes_retry_by_idempotence_not_by_verb() {
    let unavailable = r#"{"code":"engine.unavailable","detail":"shard restarting"}"#;

    // A read: retried like the other GETs.
    let edge = mock_edge(vec![(503, unavailable), (200, ENTITIES)]).await;
    client(&edge)
        .list_entities(&ListEntitiesQuery::default())
        .await
        .expect("retry then succeed");
    assert_eq!(edge.seen().len(), 2, "a read must be retried");

    // A dry run: a POST that changes nothing, so repeating it is free.
    let edge = mock_edge(vec![
        (503, unavailable),
        (
            200,
            r#"{"namespace":"ns","would_be_version":4,"validation_errors":[]}"#,
        ),
    ])
    .await;
    client(&edge)
        .validate_schema(&SchemaValidateInput {
            schema_document: "entity Person".to_string(),
            scope: None,
        })
        .await
        .expect("retry then succeed");
    assert_eq!(
        edge.seen().len(),
        2,
        "validate is a dry run and must be retried"
    );

    // A write: one attempt, whatever the status.
    let edge = mock_edge(vec![(503, unavailable); 3]).await;
    let err = client(&edge)
        .create_entity(&CreateEntityInput::default())
        .await
        .expect_err("must fail");
    assert_eq!(err.status, 503);
    assert_eq!(edge.seen().len(), 1, "a write must not be retried");

    // The destructive one, most of all: a retried replace would drop the rows
    // the first attempt just wrote.
    let edge = mock_edge(vec![(503, unavailable); 3]).await;
    let err = client(&edge)
        .replace_schema(&SchemaReplaceInput {
            schema_document: "entity Person".to_string(),
            force_drop_existing: true,
            scope: None,
        })
        .await
        .expect_err("must fail");
    assert_eq!(err.status, 503);
    assert_eq!(edge.seen().len(), 1, "replace_schema must never be retried");
}

#[tokio::test]
async fn a_4xx_is_not_retried() {
    // Retrying a client error just multiplies it — the request will not become
    // valid on a second attempt.
    let body = r#"{"code":"auth.invalid_key","detail":"bad key"}"#;
    let edge = mock_edge(vec![(401, body); 3]).await;

    let err = client(&edge).whoami().await.expect_err("must fail");
    assert_eq!(err.status, 401);
    assert_eq!(edge.seen().len(), 1);
}

// ---------------------------------------------------------------------------
// `try_new` — the validation Python and TypeScript do from their constructor.
//
// `new` returns `Self` and so cannot report a bad key or URL; changing that
// signature is a breaking change. `try_new` is where a Rust caller gets the
// guarantee the other two SDKs already give, with the same `status: 0` /
// `code: "config"` shape they raise.
//
// The two tables below are the SAME tables the Python suite
// (`tests/http_config/`) parametrises over, and that is the point: they were
// built by running both implementations over one input set and diffing the
// verdicts. Two cases differed and both were Rust's fault — a leading-space
// base_url, which Python accepts because `urlparse` strips whitespace, and the
// message for a malformed scheme, where Python reports "no scheme" and Rust
// said "got  scheme". If a verdict here moves, the SDKs have drifted.
// ---------------------------------------------------------------------------

/// Accepted by Python's constructor, so accepted here.
const ACCEPTED_BASE_URLS: &[&str] = &[
    "https://edge.example",
    "http://127.0.0.1:8080",
    "HTTPS://edge.example",
    "HtTpS://edge.example",
    "https://edge.example/",
    "https://edge.example///",
    "https://",
    "https:///",
    "https://edge.example/path://x",
    " https://edge.example",
];

/// Rejected by Python's constructor, so rejected here.
const REJECTED_BASE_URLS: &[&str] = &[
    "",
    "   ",
    "://foo",
    "//edge.example",
    "edge.example",
    "httpx://edge.example",
    "file:///etc/passwd",
    "ftp://edge.example",
    "ws://edge.example",
    "https ://edge.example",
];

#[test]
fn try_new_accepts_every_base_url_python_accepts() {
    for base in ACCEPTED_BASE_URLS {
        assert!(
            BrainHttpClient::try_new("brain_key", *base).is_ok(),
            "{base:?} must be accepted - Python's constructor accepts it"
        );
    }
}

#[test]
fn try_new_rejects_every_base_url_python_rejects() {
    for base in REJECTED_BASE_URLS {
        let err = BrainHttpClient::try_new("brain_key", *base)
            .err()
            .unwrap_or_else(|| panic!("{base:?} must be rejected, but built a client"));
        assert_eq!(err.status, 0, "{base:?}");
        assert_eq!(err.code, "config", "{base:?}");
    }
}

#[test]
fn a_malformed_scheme_reads_as_no_scheme_exactly_as_python_reports_it() {
    // `urlparse` returns an empty scheme for anything outside RFC 3986 scheme
    // grammar, so Python says "no scheme" for all of these. Rust originally
    // echoed the raw text and produced "got  scheme" and "got https  scheme" -
    // same verdict, different message, which is the kind of divergence that
    // makes two SDKs feel unrelated.
    for base in ["://foo", "https ://edge.example", "edge.example", ""] {
        let err = BrainHttpClient::try_new("brain_key", base).unwrap_err();
        assert_eq!(
            err.message, "base_url must be http:// or https://, got no scheme",
            "{base:?}"
        );
    }
}

#[test]
fn a_well_formed_but_unsupported_scheme_is_named_in_the_message() {
    let err = BrainHttpClient::try_new("brain_key", "file:///etc/passwd").unwrap_err();
    assert_eq!(
        err.message,
        "base_url must be http:// or https://, got file scheme"
    );
}

#[test]
fn try_new_rejects_an_empty_api_key() {
    // An empty key is otherwise sent as `Authorization: Bearer ` and comes back
    // as an opaque 401, which reads as *wrong* credentials rather than *absent*
    // ones.
    let err = BrainHttpClient::try_new("", "https://edge.example")
        .expect_err("an empty api_key must not build a client");
    assert_eq!(err.status, 0);
    assert_eq!(err.code, "config");
    assert!(err.message.contains("api_key"), "message: {}", err.message);
}

#[test]
fn try_new_accepts_any_api_key_an_http_header_can_carry() {
    // Deliberate, and matched by the other two: the check is header-legality,
    // not plausibility. Guessing at credential formats would reject keys a
    // future server issues, and a whitespace key is a server-side
    // authentication failure rather than a client-side configuration one.
    // HTAB is in this list on purpose — RFC 7230 permits it in a field value
    // and reqwest sends it, so rejecting it would make the constructor
    // stricter than the request path it guards.
    let long = "x".repeat(8192);
    for key in [" ", "\t", "brain_\u{e9}key", long.as_str()] {
        assert!(
            BrainHttpClient::try_new(key, "https://edge.example").is_ok(),
            "key {key:?} must be accepted"
        );
    }
}

#[test]
fn try_new_catches_the_argument_swap_new_warns_about() {
    // `new(api_key, base_url)` takes both as `impl Into<String>`, so a swapped
    // call compiles and silently sends the URL as the bearer token. This is the
    // real payoff of the scheme check in Rust: an api_key in the URL slot
    // carries no scheme, so the mistake fails loudly at construction.
    let err = BrainHttpClient::try_new("https://edge.example", "brain_key")
        .expect_err("a bare api_key is not a base_url");
    assert_eq!(err.status, 0);
    assert_eq!(err.code, "config");
    assert!(
        err.message.contains("no scheme"),
        "message: {}",
        err.message
    );
}

#[test]
fn try_new_trims_the_base_url_it_stores_not_just_the_one_it_checks() {
    // Validating a trimmed copy while storing the original would pass this
    // check and then hand reqwest a URL with a leading space, moving the
    // failure to the first request instead of the constructor.
    let client = BrainHttpClient::try_new("brain_key", "  https://edge.example  ")
        .expect("surrounding whitespace is trimmed, as urlparse does");
    let shown = format!("{client:?}");
    assert!(
        shown.contains("https://edge.example"),
        "base not trimmed: {shown}"
    );
    assert!(
        !shown.contains("  https"),
        "stored base kept its padding: {shown}"
    );
}

#[tokio::test]
async fn a_control_character_api_key_fails_without_injecting_a_header() {
    // A credential read from an env file with a trailing newline is the
    // ordinary way a CR or LF gets into a bearer token. reqwest refuses to
    // build the request at all, which is the safe outcome - but "safe" has to
    // be asserted rather than assumed, so this also checks what reached the
    // socket.
    //
    // Python needed a fix to reach the same place: `http.client` raised a bare
    // `ValueError` that escaped its error taxonomy entirely.
    let edge = mock_edge(vec![(200, WHOAMI), (200, WHOAMI), (200, WHOAMI)]).await;
    for key in ["evil\r\nX-Injected: 1", "evil\nX-Injected: 1", "evil\0key"] {
        let client = BrainHttpClient::new(key, &edge.base_url);
        let err = client
            .whoami()
            .await
            .expect_err("a control character in the key must not reach the wire");
        assert_eq!(err.status, 0, "key {key:?}");
        assert_eq!(err.code, "transport", "key {key:?}");
    }
    for seen in edge.seen() {
        assert!(
            !seen.auth.unwrap_or_default().contains("X-Injected"),
            "a header was injected through the api_key"
        );
    }
}

#[test]
fn try_new_rejects_a_control_character_in_the_api_key() {
    // This was the last place the three SDKs disagreed. reqwest and `fetch`
    // refuse to build the request, so Rust and TypeScript failed late but
    // safely; Python's `urllib` sent a NUL straight through into the
    // Authorization header, where a proxy may truncate the value. All three
    // now refuse at construction, on the same rule and with the same message.
    //
    // A credential read from an env file with a trailing newline is the
    // ordinary way one of these gets in.
    for key in [
        "evil\0key",
        "evil\rX: 1",
        "evil\nX: 1",
        "evil\u{7f}key",
        "evil\u{b}key",
    ] {
        let err = BrainHttpClient::try_new(key, "https://edge.example")
            .err()
            .unwrap_or_else(|| panic!("key {key:?} must be rejected"));
        assert_eq!(err.status, 0, "key {key:?}");
        assert_eq!(err.code, "config", "key {key:?}");
        assert_eq!(
            err.message, "api_key must not contain control characters",
            "key {key:?}"
        );
        // The message must not echo the credential, even in part.
        assert!(!err.message.contains("evil"), "the message leaked the key");
    }
}

// ---------------------------------------------------------------------------
// Wide memory ids.
// ---------------------------------------------------------------------------
//
// Brain's memory ids are 128-bit and real ones already exceed `u64::MAX`:
// `18446744078004518912` came off a live server during acceptance, against a
// ceiling of `18446744073709551615`. The HTTP contract carries the id as a
// decimal string for that reason — it is also why the TypeScript SDK needs
// `http-bigint`, since `JSON.parse` has no integer wider than a double.
//
// Rust cannot round it either, because the field is a `String`. That is the
// point of pinning it: nothing fails today, so nothing would notice if the
// field were narrowed to `u64`, which would truncate ids that already exist.
//
// Mirrors `typescript/test/http-bigint` and
// `python/tests/http_client/test_http_wide_ids.py`.

#[test]
fn a_wide_memory_id_is_carried_verbatim() {
    use brain_db_sdk::http::types::EncodeResult;

    // Real and boundary values, not round numbers.
    for wire_id in [
        "18446744073709551615",                    // u64::MAX
        "18446744073709551616",                    // u64::MAX + 1
        "18446744078004518912",                    // observed on a live server
        "340282366920938463463374607431768211455", // u128::MAX
    ] {
        let body = format!(
            r#"{{"memory_id":"{wire_id}","was_deduplicated":false,"salience":0.5,
                 "kind":"episodic","ingested_at":"1794490715610387801",
                 "auto_edges_added":0,{ENCODE_TAIL}}}"#
        );
        let r: EncodeResult = serde_json::from_str(&body).expect("decodes");
        assert_eq!(r.ingested_at, 1_794_490_715_610_387_801);

        // The exact decimal the server sent: no parse, no reformat, no loss.
        assert_eq!(r.memory_id, wire_id);
        // And still the number it claims to be, which a caller that does
        // convert it depends on.
        assert_eq!(
            r.memory_id
                .parse::<u128>()
                .expect("a decimal id")
                .to_string(),
            wire_id
        );
    }
}

#[test]
fn a_wide_id_would_not_survive_a_64_bit_field() {
    // Pins why the field is a String. If it is narrowed, this is the
    // arithmetic that makes the ids wrong rather than the type that makes the
    // build fail.
    let observed: u128 = 18_446_744_078_004_518_912;
    assert!(observed > u128::from(u64::MAX));
    assert_ne!(
        observed & u128::from(u64::MAX),
        observed,
        "truncation would change the id"
    );
}

// --- encode_vector dedup ---------------------------------------------------

/// The same vector write twice over, with `deduplicate` left at its default.
fn vector_input() -> EncodeVectorInput {
    EncodeVectorInput {
        text: "the kettle whistled".to_string(),
        vector: vec![0.5, 0.5],
        model_fingerprint: "0".repeat(32),
        ..Default::default()
    }
}

#[tokio::test]
async fn encode_vector_converges_on_a_repeat_by_default() {
    let edge = dedup_edge(vec![]).await;
    let client = client(&edge);

    let first = client.encode_vector(&vector_input()).await.expect("first");
    let second = client.encode_vector(&vector_input()).await.expect("second");

    let seen = edge.seen();
    assert_eq!(seen.len(), 2, "both calls reach the edge");
    assert!(
        seen[0].body.contains(r#""deduplicate":true"#),
        "the default must ask the edge to dedupe explicitly, so the flag says \
         what the caller wants rather than relying on the edge's default: {}",
        seen[0].body
    );
    assert_eq!(
        first.memory_id, second.memory_id,
        "a repeat must collapse onto the memory the first call stored"
    );
    assert!(!first.was_deduplicated, "the first write is a real write");
    assert!(second.was_deduplicated, "the repeat writes nothing new");
}

#[tokio::test]
async fn encode_vector_stores_two_when_duplicates_are_asked_for() {
    let edge = dedup_edge(vec![]).await;
    let client = client(&edge);
    let input = EncodeVectorInput {
        deduplicate: false,
        ..vector_input()
    };

    let first = client.encode_vector(&input).await.expect("first");
    let second = client.encode_vector(&input).await.expect("second");

    assert!(
        edge.seen()[0].body.contains(r#""deduplicate":false"#),
        "the opt-out must reach the wire as an explicit false — an absent \
         field is deduped by the edge: {}",
        edge.seen()[0].body
    );
    assert_ne!(
        first.memory_id, second.memory_id,
        "the opt-out must store a distinct memory per call"
    );
    assert!(
        !second.was_deduplicated,
        "nothing was collapsed, so nothing is reported as deduplicated"
    );
}

#[test]
fn deduplicate_is_always_on_the_wire() {
    // Serialization is where the opt-out is lost or kept, so assert the body
    // bytes rather than the struct field.
    let explicit_false = serde_json::to_string(&EncodeVectorInput {
        deduplicate: false,
        ..vector_input()
    })
    .expect("serialize the opt-out");
    assert!(
        explicit_false.contains(r#""deduplicate":false"#),
        "an explicit false must reach the edge, or the opt-out cannot be \
         expressed at all: {explicit_false}"
    );

    let defaulted = serde_json::to_string(&vector_input()).expect("serialize the default");
    assert!(
        defaulted.contains(r#""deduplicate":true"#),
        "the default must ask for dedup explicitly: {defaulted}"
    );
}

#[tokio::test]
async fn a_retried_encode_vector_stores_one_memory() {
    // The write lands and its reply is lost: the edge records the memory, then
    // answers 503, which sends the client back around. The retry must name the
    // memory already stored rather than add a second one.
    let edge = dedup_edge(vec![(503, "upstream is away")]).await;

    let out = client(&edge)
        .encode_vector(&vector_input())
        .await
        .expect("the retry succeeds");

    let seen = edge.seen();
    assert_eq!(seen.len(), 2, "one lost reply, one retry");
    assert!(
        seen.iter()
            .all(|s| s.body.contains(r#""deduplicate":true"#)),
        "every attempt must carry the flag, or the retry adds a memory"
    );
    assert_eq!(
        out.memory_id, "mem-1",
        "the retry names the memory the lost attempt stored"
    );
    assert!(
        out.was_deduplicated,
        "a retry must converge on the first attempt's write, not add a second"
    );
}

// --- the one JSON contract: names, hex, space ids ---------------------------

/// Space results name the space `space_id`, the id the deployment addresses
/// it by.
#[tokio::test]
async fn space_results_carry_space_id() {
    const ID: &str = "0190a8b2-7c3d-7e4f-8a1b-2c3d4e5f6a7b";
    let provisioned = format!(
        r#"{{"space_id":"{ID}","created":true,"created_at_unix_nanos":1,
        "last_active_unix_nanos":2,"memory_count":0,"session_count":0}}"#
    );
    let listed = format!(
        r#"{{"data":[{{"space_id":"{ID}","created_at_unix_nanos":1,
        "last_active_unix_nanos":2,"memory_count":3,"session_count":1}}],
        "meta":{{"cross_shard_complete":true}}}}"#
    );
    let erased = format!(r#"{{"space_id":"{ID}","existed":true,"memories_forgotten":3}}"#);
    let edge = mock_edge(vec![(200, &provisioned), (200, &listed), (200, &erased)]).await;
    let c = client(&edge);
    let p = c
        .create_space(&brain_db_sdk::http::CreateSpaceInput::default())
        .await
        .expect("create_space");
    assert_eq!(p.space_id, ID);
    let l = c
        .list_spaces(&brain_db_sdk::http::ListSpacesQuery::default())
        .await
        .expect("list_spaces");
    assert_eq!(l.data[0].space_id, ID);
    let e = c.delete_space().await.expect("delete_space");
    assert_eq!((e.space_id.as_str(), e.memories_forgotten), (ID, 3));
}

#[tokio::test]
async fn llm_credential_defaults_reads_deployment_models_and_propagates_auth_errors() {
    let edge = mock_edge(vec![
        (
            200,
            r#"{"openai":"openai-deployment-model","anthropic":"anthropic-deployment-model"}"#,
        ),
        (401, r#"{"code":"auth.invalid_key","detail":"bad key"}"#),
    ])
    .await;
    let c = client(&edge).with_space("work-notes").unwrap();

    let defaults: brain_db_sdk::http::LlmProviderDefaults =
        c.get_llm_credential_defaults().await.unwrap();
    assert_eq!(defaults.openai, "openai-deployment-model");
    assert_eq!(defaults.anthropic, "anthropic-deployment-model");

    let err = c.get_llm_credential_defaults().await.unwrap_err();
    assert_eq!(err.status, 401);
    assert_eq!(err.code, "auth.invalid_key");

    let seen = edge.seen();
    assert_eq!(seen.len(), 2);
    let auth = format!("Bearer {API_KEY}");
    for request in seen {
        assert_eq!(request.method, "GET");
        assert_eq!(request.path, "/v1/llm-credential/defaults");
        assert_eq!(request.auth.as_deref(), Some(auth.as_str()));
        assert!(request.space.is_none());
        assert_eq!(request.body, "");
    }
}

/// A provider credential's timestamp is unix nanoseconds on both GET and PUT.
#[tokio::test]
async fn credential_base_url_and_outcome_use_the_http_contract() {
    use brain_db_sdk::http::{
        LlmCredentialBaseUrlProblem, LlmCredentialVerifyOutcome, PutLlmCredentialInput,
    };
    let stored = r#"{"provider":"openai","model":"gpt-4o","base_url":"https://proxy.example/v1",
        "base_url_allowed":false,"fingerprint":"abcd","created_at_unix_nanos":1794490715610387801}"#;
    let edge = mock_edge(vec![
        (200, stored),
        (200, stored),
        (
            409,
            r#"{"code":"llm_credential.base_url_key_required","detail":"re-enter the key"}"#,
        ),
        (200, r#"{"provider":"openai","status":"refused_by_policy"}"#),
    ])
    .await;
    let c = client(&edge);
    let got = c.get_llm_credential().await.unwrap();
    assert!(!got.base_url_allowed);
    assert_eq!(got.base_url, "https://proxy.example/v1");
    assert_eq!(got.created_at_unix_nanos, 1_794_490_715_610_387_801);
    let mut input = PutLlmCredentialInput {
        provider: "openai".into(),
        model: None,
        base_url: Some("HTTPS://proxy.example:443/v1/".into()),
        api_key: Some("sk-test".into()),
    };
    let put = c.put_llm_credential(&input).await.unwrap();
    assert_eq!(put.base_url, got.base_url);
    assert_eq!(put.created_at_unix_nanos, got.created_at_unix_nanos);
    input.api_key = None;
    let refused = c.put_llm_credential(&input).await.unwrap_err();
    assert_eq!(
        refused.llm_credential_base_url_problem(),
        Some(LlmCredentialBaseUrlProblem::KeyRequired)
    );
    let checked = c.verify_llm_credential().await.unwrap();
    assert_eq!(checked.status, LlmCredentialVerifyOutcome::RefusedByPolicy);
    let requests = edge.seen();
    let with_key: serde_json::Value = serde_json::from_str(&requests[1].body).unwrap();
    let without_key: serde_json::Value = serde_json::from_str(&requests[2].body).unwrap();
    assert_eq!(with_key["base_url"], "HTTPS://proxy.example:443/v1/");
    assert_eq!(with_key["api_key"], "sk-test");
    assert!(without_key.get("api_key").is_none());
    assert_eq!(with_key["base_url"], without_key["base_url"]);
}

/// A retirement reason travels as its name, and an omitted one is absent so
/// the edge records `user_request`.
#[tokio::test]
async fn a_retirement_reason_is_sent_by_name() {
    use brain_db_sdk::http::{RetireReason, RetireStatementQuery, TombstoneRelationQuery};
    let edge = mock_edge(vec![
        (200, r#"{"tombstoned_at_unix_nanos":1}"#),
        (200, r#"{"tombstoned_at_unix_nanos":1}"#),
    ])
    .await;
    let c = client(&edge);
    c.tombstone_statement(
        "s1",
        &RetireStatementQuery {
            reason: Some(RetireReason::SchemaInvalidation),
            message: None,
        },
    )
    .await
    .expect("tombstone_statement");
    c.tombstone_relation("r1", &TombstoneRelationQuery::default())
        .await
        .expect("tombstone_relation");
    let seen = edge.seen();
    assert_eq!(seen[0].path, "/v1/statements/s1?reason=schema_invalidation");
    assert_eq!(seen[1].path, "/v1/relations/r1");
}

/// A change-feed edge event names its kinds; the edge-kind byte and tag are
/// gone.
#[test]
fn an_edge_event_decodes_its_names() {
    use brain_db_sdk::http::{EdgeEndKind, EdgeEvent, EdgeOrigin};
    let event: EdgeEvent = serde_json::from_str(
        r#"{"from_kind":"memory","from_id":"5","to_kind":"entity",
            "to_id":"0190a8b2-7c3d-7e4f-8a1b-2c3d4e5f6a7b","kind":"supports",
            "relation_type_id":null,"weight":0.5,"relation_id":null,
            "superseded_relation_id":null,"origin":"auto_derived"}"#,
    )
    .expect("decode edge event");
    assert_eq!(
        (event.from_kind, event.to_kind, event.kind, event.origin),
        (
            EdgeEndKind::Memory,
            EdgeEndKind::Entity,
            brain_db_sdk::http::EdgeEventKind::Supports,
            EdgeOrigin::AutoDerived
        )
    );
}

#[test]
fn a_recall_trace_names_each_second_hop_path_by_decimal_memory_ids() {
    let occurrence: brain_db_sdk::http::types::RecallTraceOccurrence = serde_json::from_str(
        r#"{"seeds":2,"admissions":1,"reached":3,"visited":9,"cap":"peers",
            "hop":{"reads":4,"hubs_skipped":0,"steps_rejected_by_witness":1,"paths":[
              {"seed":"340282366920938463463374607431768211454",
               "r1":"07070707-0707-0707-0707-070707070707",
               "entity":"08080808-0808-0808-0808-080808080808","r2":null,
               "target":"340282366920938463463374607431768211455",
               "path_score":0.25,"depth":2,"admitted":true}]}}"#,
    )
    .expect("decode the trace occurrence");
    assert_eq!((occurrence.admissions, occurrence.reached), (1, 3));
    let [path] = occurrence.hop.paths.as_slice() else {
        panic!("one hop path")
    };
    assert_eq!(path.target, "340282366920938463463374607431768211455");
    assert_eq!(path.r2, None, "a target reached by mention has no r2");
    assert_eq!((path.depth, path.admitted), (2, true));
}

#[test]
fn a_repeating_assertion_time_reads_its_rule_and_no_calendar_day() {
    let time: brain_db_sdk::http::AssertionTime = serde_json::from_value(serde_json::json!({
        "text": "on the first Monday of each month", "span": null, "value": "T09:30",
        "precision": "unknown", "zone": "floating", "approximate": false, "anchor": null,
        "rule": "FREQ=MONTHLY;BYDAY=1MO"
    }))
    .unwrap();
    assert_eq!(time.rule.as_deref(), Some("FREQ=MONTHLY;BYDAY=1MO"));
    assert_eq!(time.value.as_deref(), Some("T09:30"));
}

#[test]
fn a_thread_continuation_edge_kind_reads_by_its_snake_case_name() {
    assert_eq!(
        serde_json::from_str::<EdgeKind>(r#""continued_by""#).unwrap(),
        EdgeKind::ContinuedBy
    );
    assert_eq!(
        serde_json::to_value(EdgeKind::ContinuedBy).unwrap(),
        json!("continued_by")
    );
}

const EDGE_KIND_NAMES: [(&str, EdgeKind); 10] = [
    ("caused", EdgeKind::Caused),
    ("followed_by", EdgeKind::FollowedBy),
    ("derived_from", EdgeKind::DerivedFrom),
    ("similar_to", EdgeKind::SimilarTo),
    ("contradicts", EdgeKind::Contradicts),
    ("supports", EdgeKind::Supports),
    ("references", EdgeKind::References),
    ("part_of", EdgeKind::PartOf),
    ("supersedes", EdgeKind::Supersedes),
    ("continued_by", EdgeKind::ContinuedBy),
];

/// Edge kind values no client accepts: an unlisted name, the edge's own
/// `unknown`, other spellings of a listed name, and non-text values.
fn refused_edge_kinds() -> [serde_json::Value; 8] {
    [
        json!("unknown"),
        json!("refines"),
        json!("Caused"),
        json!("FOLLOWED_BY"),
        json!("followedBy"),
        json!(3),
        json!(null),
        json!(["caused"]),
    ]
}

#[test]
fn every_memory_edge_kind_reads_by_its_name_on_a_recalled_edge() {
    for (name, kind) in EDGE_KIND_NAMES {
        let edge: brain_db_sdk::http::types::RecallEdge =
            serde_json::from_value(json!({"target": "7", "kind": name, "weight": 0.5}))
                .unwrap_or_else(|e| panic!("decode recalled edge kind {name}: {e}"));
        assert_eq!(edge.kind, kind, "{name}");
        assert_eq!(serde_json::to_value(kind).unwrap(), json!(name));
    }
}

#[test]
fn a_recalled_edge_with_an_unlisted_or_misspelled_kind_is_refused() {
    for kind in refused_edge_kinds() {
        let decoded = serde_json::from_value::<brain_db_sdk::http::types::RecallEdge>(
            json!({"target": "7", "kind": kind, "weight": 0.5}),
        );
        assert!(decoded.is_err(), "edge kind {kind} must be refused");
    }
}

fn edge_event_with_kind(kind: &serde_json::Value) -> serde_json::Value {
    json!({"from_kind": "memory", "from_id": "5", "to_kind": "memory", "to_id": "6",
           "kind": kind, "relation_type_id": null, "weight": 0.5, "relation_id": null,
           "superseded_relation_id": null, "origin": "explicit"})
}

#[test]
fn every_edge_event_kind_reads_by_its_name() {
    use brain_db_sdk::http::{EdgeEvent, EdgeEventKind};
    let names = [
        ("caused", EdgeEventKind::Caused),
        ("followed_by", EdgeEventKind::FollowedBy),
        ("derived_from", EdgeEventKind::DerivedFrom),
        ("similar_to", EdgeEventKind::SimilarTo),
        ("contradicts", EdgeEventKind::Contradicts),
        ("supports", EdgeEventKind::Supports),
        ("references", EdgeEventKind::References),
        ("part_of", EdgeEventKind::PartOf),
        ("supersedes", EdgeEventKind::Supersedes),
        ("continued_by", EdgeEventKind::ContinuedBy),
        ("mentions", EdgeEventKind::Mentions),
        ("relation", EdgeEventKind::Relation),
    ];
    for (name, kind) in names {
        let event: EdgeEvent = serde_json::from_value(edge_event_with_kind(&json!(name)))
            .unwrap_or_else(|e| panic!("decode edge event kind {name}: {e}"));
        assert_eq!(event.kind, kind, "{name}");
    }
}

#[test]
fn an_edge_event_with_an_unlisted_or_misspelled_kind_is_refused() {
    use brain_db_sdk::http::EdgeEvent;
    for kind in refused_edge_kinds()
        .into_iter()
        .chain([json!("Mentions"), json!("RELATION")])
    {
        let decoded = serde_json::from_value::<EdgeEvent>(edge_event_with_kind(&kind));
        assert!(decoded.is_err(), "edge event kind {kind} must be refused");
    }
}

fn edge_event_with(field: &str, value: serde_json::Value) -> serde_json::Value {
    let mut event = edge_event_with_kind(&json!("supports"));
    event[field] = value;
    event
}

/// End-kind and origin values no client accepts: the retired `unknown`, an
/// unlisted name, and non-text values.
fn refused_edge_names() -> [serde_json::Value; 5] {
    [
        json!("unknown"),
        json!("statement"),
        json!(0),
        json!(null),
        json!(["memory"]),
    ]
}

#[test]
fn every_edge_end_kind_reads_by_its_name() {
    use brain_db_sdk::http::{EdgeEndKind, EdgeEvent};
    for (name, kind) in [
        ("memory", EdgeEndKind::Memory),
        ("entity", EdgeEndKind::Entity),
    ] {
        for field in ["from_kind", "to_kind"] {
            let event: EdgeEvent = serde_json::from_value(edge_event_with(field, json!(name)))
                .unwrap_or_else(|e| panic!("decode edge {field} {name}: {e}"));
            let decoded = if field == "from_kind" {
                event.from_kind
            } else {
                event.to_kind
            };
            assert_eq!(decoded, kind, "{field} {name}");
        }
        assert_eq!(serde_json::to_value(kind).unwrap(), json!(name));
    }
}

#[test]
fn an_edge_event_with_an_unlisted_or_misspelled_end_kind_is_refused() {
    use brain_db_sdk::http::EdgeEvent;
    for value in refused_edge_names()
        .into_iter()
        .chain([json!("Memory"), json!("ENTITY")])
    {
        for field in ["from_kind", "to_kind"] {
            let decoded =
                serde_json::from_value::<EdgeEvent>(edge_event_with(field, value.clone()));
            assert!(decoded.is_err(), "edge {field} {value} must be refused");
        }
    }
}

#[test]
fn every_edge_origin_reads_by_its_name() {
    use brain_db_sdk::http::{EdgeEvent, EdgeOrigin};
    for (name, origin) in [
        ("explicit", EdgeOrigin::Explicit),
        ("auto_derived", EdgeOrigin::AutoDerived),
    ] {
        let event: EdgeEvent = serde_json::from_value(edge_event_with("origin", json!(name)))
            .unwrap_or_else(|e| panic!("decode edge origin {name}: {e}"));
        assert_eq!(event.origin, origin, "{name}");
        assert_eq!(serde_json::to_value(origin).unwrap(), json!(name));
    }
}

#[test]
fn an_edge_event_with_an_unlisted_or_misspelled_origin_is_refused() {
    use brain_db_sdk::http::EdgeEvent;
    for value in refused_edge_names().into_iter().chain([
        json!("Explicit"),
        json!("autoDerived"),
        json!("AUTO_DERIVED"),
    ]) {
        let decoded = serde_json::from_value::<EdgeEvent>(edge_event_with("origin", value.clone()));
        assert!(decoded.is_err(), "edge origin {value} must be refused");
    }
}

#[test]
fn a_fact_refused_as_a_self_relation_reads_as_a_dropped_admission() {
    assert_eq!(
        serde_json::from_value::<AdmissionDisposition>(json!({"dropped": "self_relation"}))
            .unwrap(),
        AdmissionDisposition::Dropped(brain_db_sdk::http::AdmissionReason::SelfRelation)
    );
    for unknown in [
        json!("self_reference"),
        json!("SelfRelation"),
        json!(""),
        json!(13),
        json!(null),
    ] {
        assert!(
            serde_json::from_value::<AdmissionDisposition>(json!({"dropped": unknown.clone()}))
                .is_err(),
            "{unknown}"
        );
    }
}
