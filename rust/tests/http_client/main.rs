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

use brain_db_sdk::http::{
    AdmissionDisposition, AdmitReceiptView, AnchorOffsetView, AnchorRelation, AssertionFallback,
    AssertionLink, AssertionValue, AttributionAgent, AttributionBasis, AudienceMember,
    BrainHttpClient, Citation, CivilDateTime, ClaimState, ComposeDisposition, ComposeReason,
    ComposeReceiptView, CreateEntityInput, CreateRelationInput, CreateSessionInput, CreatedAt,
    DeleteSessionQuery, EdgeKind, EncodeVectorInput, GetRelationQuery, GetStatementQuery,
    GraphEdgeLabel, GraphFetchQuery, HttpRetryPolicy, Known, LinkKind, ListEntitiesQuery,
    ListRelationsQuery, ListSessionsQuery, ListStatementsQuery, MatchedStatement, MemoryKind,
    MemoryListQuery, MemoryListSort, MemoryListTimeAxis, Modality, OpenRelationLabel, Polarity,
    PredicateResolution, QuantityValue, QuestionView, RecallCell, RecallInput, RecallScope,
    Recurrence, RelationIdentity, ResolveEntityInput, RetrieverName, SchemaGetQuery,
    SchemaRederivationState, SchemaReplaceInput, SchemaUploadInput, SchemaValidateInput,
    ShapeDisposition, Source, SourceAttachment, SourceContext, SourceSegment, SpaceCounts, Span,
    StageKind, StatementObject, StatementValue, StructuralSlot, TimeBound, TimePoint,
    TimePrecision, TombstoneReason, TraverseInput, TrustTier, UnknownReason, WaitMode, Want, Zone,
    ZoneOffset,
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
                let resp = format!(
                    "HTTP/1.1 {status} X\r\ncontent-type: application/json\r\n\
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
const ENCODE_TAIL: &str = r#""lsn":9,"space_id":"0190a8b2-7c3d-7e4f-8a1b-2c3d4e5f6a7b",
    "session_id":0,"edges_out_count":0,"embedding_model_fp":"00112233445566778899aabbccddeeff",
    "pending_stages":["auto_edge","extractor"],"has_active_schema":false"#;

/// An empty `passages` `RecallResponseDto` body.
const RECALL_EMPTY: &str = r#"{"shape":"passages","evidence_complete":true,"memories":[],
    "shape_disposition":"not_declared","claims":[],"is_final":true,
    "cumulative_count":0}"#;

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

/// A `MemoryInspectDto` shaped as the manifest declares it, including a
/// `StageGraphEdgeDto` with its optional `event_at_unix_nanos` absent.
const INSPECT: &str = r#"{"memory_id":"m1","text":"the kettle whistled",
  "edges":[{"kind":"caused","direction":"outgoing","peer":"m2","weight":0.8,
    "created_at_unix_nanos":3}],
  "artifact":{"vector":[0.25,0.5],
    "record":{"memory_id":"m1","kind":"semantic","salience":0.5,"ingested_at":"1",
      "vector_dim":768,"text_len":19,"lsn":9},
    "keyword_fields":[{"field":"text","terms":["kettle"]}],
    "graph":{"nodes":[{"id":"n1","name":"kettle","kind":"entity","type_qname":"brain:Thing"}],
      "edges":[{"source":"n1","target":"n2","predicate":"whistled",
        "kind":"relation","confidence":0.9,"polarity":"positive","modality":"actual"}]}}}"#;

const ENTITY: &str = r#"{"entity_id":"e1","entity_type_id":7,
  "canonical_name":"Ada Lovelace","aliases":["Ada"],"mention_count":3,
  "created_at_unix_nanos":1,"updated_at_unix_nanos":2,"merged_into":null}"#;

const ENTITIES: &str = r#"{"entities":[{"entity_id":"e1","entity_type_id":7,
  "canonical_name":"Ada Lovelace","aliases":["Ada"],"mention_count":3,
  "created_at_unix_nanos":1,"updated_at_unix_nanos":2,"merged_into":null}],"count":1}"#;

const RELATION: &str = r#"{"relation_id":"r1","label":{"typed":{"relation_type":"works_at"}},
  "from_entity":"e1","to_entity":"e2","confidence":0.9,"valid_from_unix_nanos":1,
  "valid_to_unix_nanos":0,"is_symmetric":false,"tombstoned":false,
  "version":1,"chain_root":"r1","extractor_id":4,"extracted_at_unix_nanos":77,
  "tombstoned_at_unix_nanos":0,
  "polarity":"negative","modality":"scheduled","recurrence":"single"}"#;

const STATEMENT: &str = r#"{"statement_id":"s1","kind":"Fact","subject":"e1",
  "predicate":"knows","object":{"kind":"entity","id":"e2"},"confidence":0.9,
  "state":"current","event_at_unix_nanos":1,"valid_from_unix_nanos":2,"valid_to_unix_nanos":0,
  "tombstoned":false}"#;

const STATEMENTS: &str = r#"{"statements":[
  {"statement_id":"s1","kind":"Fact","subject":"e1","predicate":"knows",
   "object":{"kind":"entity","id":"e2"},"confidence":0.9,"state":"current",
   "event_at_unix_nanos":1,
   "valid_from_unix_nanos":2,"valid_to_unix_nanos":0,"tombstoned":false},
  {"statement_id":"s2","kind":"Preference","subject":"e1","predicate":"drinks",
   "object":{"kind":"value","value":{"type":"text","value":"tea"}},"confidence":0.8,
   "state":"superseded","event_at_unix_nanos":1,"valid_from_unix_nanos":2,"valid_to_unix_nanos":0,
   "tombstoned":false}],"count":2}"#;

const ENTITY_REDIRECTED: &str = r#"{"entity_id":"e9","entity_type_id":7,
  "canonical_name":"Ada Lovelace","aliases":["Ada"],"attributes":"0badc0de",
  "mention_count":3,"created_at_unix_nanos":1,"updated_at_unix_nanos":2,
  "merged_into":null,"resolved_from":["e1","e5"],"duplicate_candidates":["e3"]}"#;

const RELATION_SUCCESSOR: &str = r#"{"relation_id":"r2","label":{"typed":{"relation_type":"works_at"}},
  "from_entity":"e1","to_entity":"e2","confidence":0.9,"valid_from_unix_nanos":1,
  "valid_to_unix_nanos":0,"is_symmetric":false,"properties":"0badc0de",
  "version":2,"superseded_by":null,"supersedes":"r1","chain_root":"r1",
  "extractor_id":4,"extracted_at_unix_nanos":77,"tombstoned_at_unix_nanos":0,
  "tombstoned":false,"polarity":"negative","modality":"permitted","recurrence":"single"}"#;

const STATEMENT_SUCCESSOR: &str = r#"{"statement_id":"s2","kind":"Fact","subject":"e1",
  "predicate":"knows","object":{"kind":"entity","id":"e2"},"confidence":0.9,
  "state":"current","event_at_unix_nanos":1,"valid_from_unix_nanos":2,"valid_to_unix_nanos":0,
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
        vec![StageKind::AutoEdge, StageKind::Extractor]
    );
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
                "segments": [{"span": {"start": 0, "end": 7}, "creator": "Nate"}]
            }
        })
    );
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
        r#"{{{ids},"session_id":7,"created":true,"created_at_unix_nanos":0,
        "last_active_unix_nanos":0,"memory_count":0}}"#
    );
    let listed = format!(r#"{{{ids},"sessions":[]}}"#);
    let erased = format!(r#"{{{ids},"session_id":7,"existed":true,"memories_forgotten":0}}"#);
    let edge = mock_edge(vec![(200, &provisioned), (200, &listed), (200, &erased)]).await;
    let c = client(&edge);
    let p = c
        .create_session(&CreateSessionInput {
            session_id: 7,
            title: None,
        })
        .await
        .expect("create");
    assert_eq!(p.space_id, ID);
    let l = c
        .list_sessions(&ListSessionsQuery::default())
        .await
        .expect("list");
    assert_eq!(l.space_id, ID);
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

// --- the routes added from contract/http-routes.json -----------------------
//
// One assertion per route: the method and the path the edge actually serves.
// These are transcriptions of a manifest, and a transcription error (a route
// off by a path segment, a filter that never makes it into the query string)
// is invisible without them — the mock answers everything, and a real edge
// answers a wrong path with a 404 that reads like an empty result.

#[tokio::test]
async fn memory_reads_hit_their_routes() {
    let edge = mock_edge(vec![(
        200,
        r#"{"items":[],"cumulative_count":0,"is_final":true,"next_cursor":null}"#,
    )])
    .await;
    client(&edge)
        .memory_list(&MemoryListQuery {
            limit: Some(2),
            dir: Some("desc".to_string()),
            ..Default::default()
        })
        .await
        .expect("memory_list");
    assert_route(&edge, "GET", "/v1/memories?limit=2&dir=desc");

    // The enum filters travel as their names.
    let edge = mock_edge(vec![(
        200,
        r#"{"items":[],"cumulative_count":0,"is_final":true}"#,
    )])
    .await;
    let page = client(&edge)
        .memory_list(&MemoryListQuery {
            sort: Some(MemoryListSort::Salience),
            time_axis: Some(MemoryListTimeAxis::Occurred),
            kinds: Some("episodic,semantic".to_string()),
            from_unix_nanos: Some(5),
            text_contains: Some("kettle".to_string()),
            ..Default::default()
        })
        .await
        .expect("memory_list");
    assert_route(
        &edge,
        "GET",
        "/v1/memories?sort=salience&kinds=episodic%2Csemantic&time_axis=occurred&from_unix_nanos=5&text_contains=kettle",
    );
    assert!(page.is_final);
    assert_eq!(page.next_cursor, None);

    let edge = mock_edge(vec![(200, INSPECT)]).await;
    let out = client(&edge)
        .memory_inspect("m1")
        .await
        .expect("memory_inspect");
    assert_route(&edge, "GET", "/v1/memories/m1/inspect");
    assert_eq!(out.memory_id, "m1");
    // The memory↔memory edges are the read side of `link`, and decoding them
    // is the only way a caller sees an edge they asserted — `artifact.graph`
    // is the extractor's own graph and never carries one.
    assert_eq!(out.edges.len(), 1);
    assert_eq!(out.edges[0].kind, "caused");
    assert_eq!(out.edges[0].direction, "outgoing");
    assert_eq!(out.edges[0].peer, "m2");
    // Absent on the wire when the edge carries no note; it must decode as
    // None rather than fail the whole inspect.
    assert!(out.edges[0].annotation.is_none());
    let record = out.artifact.record.expect("record");
    assert_eq!(record.kind, MemoryKind::Semantic);
    assert_eq!(record.vector_dim, 768);
    assert_eq!(record.lsn, 9);
    assert_eq!(record.ingested_at, 1);
    assert!(record.created_at.is_none());
    assert!(out.source_context.is_none());
    assert!(out.assertion_inspect.is_none());
    let graph = out.artifact.graph.expect("graph");
    // `event_at_unix_nanos` skips when absent on the edge; it must decode as
    // None rather than fail the whole inspect.
    assert_eq!(graph.edges[0].event_at_unix_nanos, None);
    assert_eq!(graph.edges[0].polarity, Some(Polarity::Positive));
    assert_eq!(graph.edges[0].modality, Some(Modality::Actual));
    assert_eq!(out.artifact.keyword_fields[0].terms, ["kettle"]);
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
        "memory_id": REPORTED_MEMORY_ID, "text": text, "edges": [],
        "artifact": {
            "vector": [], "keyword_fields": [],
            "record": {
                "memory_id": REPORTED_MEMORY_ID, "kind": "semantic", "salience": 0.5,
                "created_at": created_at, "ingested_at": REPORT_INGESTED_AT.to_string(),
                "vector_dim": 768, "text_len": text.len(), "lsn": 9
            }
        }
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
        "outcome": {"rejected": {"reason": "invalid_edtf", "path": "facts[3].time.value"}}
    }));
    let mut admitted = Vec::from(admitted);
    admitted.push(
        json!({"ordinal": 3, "disposition": {"dropped": {"compose_rejected": "invalid_edtf"}}}),
    );
    body["assertion_inspect"] = json!({
        "assertions": {"rows": [{
            "assertion_id": report_id, "schema_generation_id": generation,
            "kind": "event", "text": text, "span": {"start": 0, "end": 42},
            "predicate": {
                "base_form": "ask", "definition": "request information",
                "text": "asks", "span": {"start": 4, "end": 8}, "lang": "en",
                "resolution": {"declared": 29}
            },
            "roles": [{
                "slot": "subject", "value": {"entity": {"id": "44".repeat(16), "text": "Ada"}},
                "citation": {"span": {"start": 0, "end": 3}}
            }, {
                "slot": "content", "value": {"assertion": content_id}, "question": "whether",
                "citation": {"span": {"start": 17, "end": 42}}
            }],
            "circumstances": [], "polarity": "positive", "modality": "actual",
            "recurrence": "single", "attribution": [], "links": [], "nested": false,
            "fallback": "declared"
        }, {
            "assertion_id": content_id, "schema_generation_id": generation,
            "kind": "event", "text": "2 kg shipped after pickup", "span": {"start": 17, "end": 42},
            "predicate": {
                "base_form": "ship", "definition": "send a shipment",
                "text": "shipped", "span": {"start": 22, "end": 29}, "lang": "en", "resolution": "open"
            },
            "roles": [],
            "circumstances": [{
                "slot": "quantity",
                "value": {"quantity": {
                    "value": {"value": "2.000000000000000001"}, "unit": {"text": "kg", "code": "kg"},
                    "property": "mass", "of": null, "approximate": false, "subset_of": null,
                    "inferred": false, "derived": false,
                    "spans": {"value": {"start": 17, "end": 18}, "unit": {"start": 19, "end": 21}}
                }},
                "citation": {"span": {"start": 17, "end": 21}}
            }, {"slot": "time", "value": {"time": time}, "citation": {"span": {"start": 30, "end": 42}}}],
            "time": time, "polarity": "positive", "modality": "possible", "recurrence": "single",
            "attribution": [
                {"agent": {"entity": "44".repeat(16)}, "basis": "observed", "span": {"start": 0, "end": 3}},
                {"agent": "creator", "basis": "reported", "span": null}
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
                "outcomes": {"rows": composed, "total": 4}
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
        .memory_inspect_with_query(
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
    let record = out.artifact.record.expect("record");
    assert_eq!(record.memory_id, REPORTED_MEMORY_ID);
    assert_eq!(record.created_at, source.created_at);
    assert_eq!(record.ingested_at, REPORT_INGESTED_AT);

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
    assert_eq!(content.modality, Modality::Possible);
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
    assert_eq!(reporter.basis, AttributionBasis::Reported);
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
    assert_eq!(refusal.reason, ComposeReason::InvalidEdtf);
    assert_eq!(refusal.path.as_str(), "facts[3].time.value");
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
    body["artifact"]["record"]
        .as_object_mut()
        .unwrap()
        .remove("created_at");
    body["artifact"]["record"]["ingested_at"] = json!("18446744073709551615");
    body["assertion_inspect"] = Value::Null;
    let reply = body.to_string();
    let edge = mock_edge(vec![(200, &reply)]).await;
    let out = client(&edge)
        .with_retry_policy(HttpRetryPolicy::none())
        .memory_inspect(REPORTED_MEMORY_ID)
        .await
        .expect("inspect without source time");
    assert!(out
        .source_context
        .expect("source context")
        .created_at
        .is_none());
    let record = out.artifact.record.expect("record");
    assert!(record.created_at.is_none());
    assert_eq!(record.ingested_at, u64::MAX);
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
            json!("invalid_edtf"),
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
        (
            "/artifact/record/ingested_at",
            json!(1_700_000_000_000_000_002_u64),
        ),
        (
            "/artifact/record/ingested_at",
            json!("18446744073709551616"),
        ),
    ] {
        let mut invalid_body = body.clone();
        *invalid_body.pointer_mut(field).expect("fixture field") = invalid;
        let reply = invalid_body.to_string();
        let edge = mock_edge(vec![(200, &reply)]).await;
        let error = client(&edge)
            .with_retry_policy(HttpRetryPolicy::none())
            .memory_inspect(REPORTED_MEMORY_ID)
            .await
            .expect_err(field);
        assert_eq!(error.code, "transport", "{field}");
        assert!(
            error.message.contains("/inspect response:"),
            "{field}: {error}"
        );
    }

    let mut body = body;
    body["artifact"]["record"]
        .as_object_mut()
        .unwrap()
        .remove("ingested_at");
    let reply = body.to_string();
    let edge = mock_edge(vec![(200, &reply)]).await;
    let error = client(&edge)
        .with_retry_policy(HttpRetryPolicy::none())
        .memory_inspect(REPORTED_MEMORY_ID)
        .await
        .expect_err("required ingestion clock");
    assert_eq!(error.code, "transport");
    assert!(
        error.message.contains("missing field `ingested_at`"),
        "{error}"
    );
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
    assert!(
        matches!(&out.identity, RelationIdentity::Typed { relation_id, relation_type, .. }
        if relation_id == "r1" && relation_type == "works_at")
    );
    let typed = out.typed().expect("typed relation");
    assert!((typed.confidence - 0.9).abs() < f32::EPSILON);
    assert!(!typed.is_symmetric);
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
    let typed = out.typed().expect("typed relation");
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
async fn relation_list_preserves_fractional_confidence_and_assertion_projection() {
    let body = format!(
        r#"{{"relations":[{RELATION},{{
            "label":{{"generic":{{"slot":"recipient","base_form":"send",
                "definition":"cause to be delivered","lang":"en"}}}},
            "assertion_id":{{"memory_id":"42","generation":"9007199254740993","ordinal":2}},
            "ordinal":0,"from_entity":"e1","to_entity":"e2",
            "polarity":"negative","modality":"possible","recurrence":"single"
        }}],"count":2}}"#
    );
    let edge = mock_edge(vec![(200, &body)]).await;
    let list = client(&edge)
        .list_relations("e1", &ListRelationsQuery::default())
        .await
        .expect("list relations");
    assert_route(&edge, "GET", "/v1/entities/e1/relations");
    let [typed, projected] = list.relations.as_slice() else {
        panic!("expected a typed relation and an assertion projection");
    };
    assert!((typed.typed().unwrap().confidence - 0.9).abs() < f32::EPSILON);
    assert!(projected.typed().is_none());
    assert!(matches!(
        &projected.identity,
        RelationIdentity::Generic { assertion_id, ordinal: 0, slot: StructuralSlot::Recipient, .. }
            if assertion_id.generation == 9_007_199_254_740_993
    ));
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
    let typed = out.typed().expect("typed relation");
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
async fn recall_sends_its_scope_only_when_one_is_asked_for() {
    // An omitted `scope` is what asks for the edge's own default (the caller's
    // own space); sending "space" explicitly would be the SDK deciding.
    let edge = mock_edge(vec![(200, RECALL_EMPTY)]).await;
    client(&edge)
        .recall(&RecallInput {
            query: "kettle".to_string(),
            ..Default::default()
        })
        .await
        .expect("recall");
    assert!(
        !edge.seen()[0].body.contains("scope"),
        "scope must be absent"
    );

    let edge = mock_edge(vec![(200, RECALL_EMPTY)]).await;
    client(&edge)
        .recall(&RecallInput {
            query: "kettle".to_string(),
            scope: Some(RecallScope::Namespace),
            ..Default::default()
        })
        .await
        .expect("recall");
    assert!(edge.seen()[0].body.contains(r#""scope":"namespace""#));
}

/// A shaped recall: the request declares a cell and a shape, and the answer
/// carries claims, the disposition and per-hit detail in the edge's spelling.
#[tokio::test]
async fn write_assertion_contract_shaped_recall_round_trips_claims_and_hit_detail() {
    let edge = mock_edge(vec![(
        200,
        r#"{"shape":"singular","evidence_complete":true,
            "memories":[{"memory_id":"340282366920938463463374607431768211455","text":"Arrived yesterday.",
              "similarity_score":0.7,"fused_score":0.5,"rerank_score":null,
              "confidence":0.9,"salience":0.5,"kind":"semantic","ingested_at":"7",
              "creator":"Nate",
              "space_id":null,"session_id":3,
              "last_accessed_at_unix_nanos":8,
              "edges":[{"target":"12","kind":"derived_from","weight":0.25}],
              "contributing_retrievers":["semantic","graph","statement","a_future_lane"],
              "exchange":[{"memory_id":"12","text":null,"ingested_at":"4","creator":null,"matched":false}],
              "matched_statements":[
                {"text":"Ada lives in Lisbon","subject":"Ada","event_at_unix_nanos":1700000000000000000},
                {"text":"Ada likes tea","subject":"Ada","event_at_unix_nanos":null}],
              "salience_initial":0.4,
              "access_count":2,"lsn":11,"flags":1,"consolidated_at_unix_nanos":null,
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
            "shape_disposition":"honoured",
            "cell":{"subject":"0190a8b2-7c3d-7e4f-8a1b-2c3d4e5f6a7c","predicate":"app:lives_in"},
            "claims":[{"statement_id":"0190a8b2-7c3d-7e4f-8a1b-2c3d4e5f6a7d",
              "object_label":"Lisbon","state":"current","tier":"asserted","confidence":0.8,
              "valid_from_unix_nanos":1,"valid_to_unix_nanos":0,
              "evidence":["340282366920938463463374607431768211455"]}],
            "claims_next_cursor":"0aff","is_final":true,"cumulative_count":1,
            "estimated_remaining":0}"#,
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
            kind_filter: Some(vec![MemoryKind::Semantic]),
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
    assert_eq!(body["kind_filter"], serde_json::json!(["semantic"]));
    assert_eq!(body["session_filter"], serde_json::json!([3]));
    assert_eq!(body["claims_cursor"], "01ab");
    for unset in ["include_text", "salience_floor", "age_bound_unix_nanos"] {
        assert!(body.get(unset).is_none(), "{unset} must be absent");
    }

    assert_eq!(out.shape, "singular");
    assert_eq!(out.shape_disposition, ShapeDisposition::Honoured);
    assert_eq!(out.cell, Some(cell));
    assert_eq!(out.claims[0].state, ClaimState::Current);
    assert_eq!(out.claims[0].tier, TrustTier::Asserted);
    assert_eq!(out.claims_next_cursor.as_deref(), Some("0aff"));
    assert_eq!(out.claims[0].object_entity_id, None);
    assert_eq!(out.claims[0].evidence[0], out.memories[0].memory_id);
    assert_eq!(out.empty_reason, None);
    assert_eq!(out.estimated_remaining, Some(0));
    let hit = &out.memories[0];
    assert_eq!(
        hit.contributing_retrievers,
        vec![
            RetrieverName::Semantic,
            RetrieverName::Graph,
            RetrieverName::Statement,
            RetrieverName::Unknown
        ]
    );
    assert_eq!(
        hit.matched_statements,
        vec![
            MatchedStatement {
                text: "Ada lives in Lisbon".to_string(),
                subject: "Ada".to_string(),
                event_at_unix_nanos: Some(1_700_000_000_000_000_000),
            },
            MatchedStatement {
                text: "Ada likes tea".to_string(),
                subject: "Ada".to_string(),
                event_at_unix_nanos: None,
            },
        ]
    );
    let edges = hit.edges.as_ref().expect("edges were asked for");
    assert_eq!(
        (edges[0].target.as_str(), edges[0].kind),
        ("12", EdgeKind::DerivedFrom)
    );
    assert_eq!((hit.session_id, hit.lsn), (3, 11));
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
async fn space_state_reads_its_route_and_decodes_known_figures() {
    let edge = mock_edge(vec![(
        200,
        r#"{"counts":{"state":"exact","value":{"memories":4,"entities":2,"relations":1,"sessions":1}},
            "stored_bytes":{"state":"unknown","reason":"rebuilding"},
            "stats_epoch":17}"#,
    )])
    .await;
    let out = client(&edge)
        .space_state("work/notes")
        .await
        .expect("space_state");
    // The space is one path segment, whatever it contains.
    assert_route(&edge, "GET", "/v1/spaces/work%2Fnotes/state");
    assert_eq!(
        out.counts,
        Known::Exact {
            value: SpaceCounts {
                memories: 4,
                entities: 2,
                relations: 1,
                sessions: 1,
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
}

#[tokio::test]
async fn write_assertion_contract_status_keeps_idle_complete_and_exact_counters() {
    let mut snapshot = json!({
        "settled": true,
        "accepted_write_lsn": "43",
        "settled_through_lsn": "43",
        "extraction_pending": "0",
        "entity_resolution_pending": "0",
        "statement_indexing_pending": "0",
        "lexical_publication_pending": "0",
        "statement_vectors_queued": "0",
        "statement_vectors_in_flight": "0",
        "auto_edges_pending": "0",
        "temporal_edges_pending": "0",
        "failed_writes": "0",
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
            },
        };
        assert_eq!(got, expect);
    }
}

#[tokio::test]
async fn write_assertion_contract_graph_fetch_keeps_qualification() {
    let edge = mock_edge(vec![(
        200,
        r#"{"nodes":[{"id":"n1","kind":"entity","label":"Ada","type_qname":"brain:Person"}],
            "edges":[{"from_id":"n1","to_id":"n2","kind":"relation","relation_id":"r1",
              "label":{"typed":{"relation_type":"knows"}},
              "polarity":"negative","modality":"permitted","recurrence":"single"},
              {"from_id":"n1","to_id":"n3","kind":"statement","label":"describes"}]}"#,
    )])
    .await;
    let out = client(&edge)
        .graph_fetch(&GraphFetchQuery {
            limit: Some(10),
            include_statements: Some(true),
            ..Default::default()
        })
        .await
        .expect("graph_fetch");
    assert_route(&edge, "GET", "/v1/graph?limit=10&include_statements=true");
    assert_eq!(out.nodes[0].type_qname, "brain:Person");
    assert_eq!(
        out.edges[0].label,
        GraphEdgeLabel::Relation {
            identity: RelationIdentity::Typed {
                relation_id: "r1".into(),
                relation_type: "knows".into(),
                assertion_id: None,
                open_label: None,
            },
            polarity: Polarity::Negative,
            modality: Modality::Permitted,
            recurrence: Recurrence::Single,
        }
    );
    assert_eq!(
        out.edges[1].label,
        GraphEdgeLabel::Display("describes".into())
    );
    // Absent on the last page, and absent is not an error.
    assert_eq!(out.next_cursor, None);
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
}

const TRAVERSAL_RELATIONS: &str =
    include_str!("../../../contract/fixtures/traversal-relations.json");

#[tokio::test]
async fn traversal_preserves_declared_open_and_assertion_projected_relations() {
    let edge = mock_edge(vec![(200, TRAVERSAL_RELATIONS)]).await;
    let start = "00000000-0000-0000-0000-000000000001";
    let out = client(&edge)
        .traverse_relations(
            start,
            &TraverseInput {
                direction: "outgoing".to_string(),
                max_depth: Some(3),
                ..Default::default()
            },
        )
        .await
        .expect("traverse_relations");
    assert_route(&edge, "POST", &format!("/v1/entities/{start}/traverse"));
    assert_eq!(out.total_paths, 1);
    assert!(!out.truncated);
    let [declared, open, projected] = out.paths[0].steps.as_slice() else {
        panic!("expected three traversal steps");
    };
    assert_eq!(declared.from, start);
    assert_eq!(declared.to, open.from);
    assert_eq!(open.to, projected.from);
    assert_eq!([declared.depth, open.depth, projected.depth], [1, 2, 3]);
    assert_eq!(declared.recurrence, Recurrence::Recurring);
    assert_eq!(
        declared.identity,
        RelationIdentity::Typed {
            relation_id: "00000000-0000-0000-0000-000000000011".into(),
            relation_type: "org:works_at".into(),
            assertion_id: None,
            open_label: None,
        }
    );
    assert_eq!(
        open.identity,
        RelationIdentity::Typed {
            relation_id: "00000000-0000-0000-0000-000000000012".into(),
            relation_type: "brain:related_to".into(),
            assertion_id: None,
            open_label: Some(OpenRelationLabel {
                text: "coaches".into(),
                definition: "provides regular training".into(),
            }),
        }
    );
    let RelationIdentity::Generic {
        assertion_id,
        ordinal,
        slot,
        base_form,
        definition,
        lang,
    } = &projected.identity
    else {
        panic!("expected an assertion-projected relation");
    };
    assert_eq!(
        assertion_id.memory_id,
        "170141183460469231731687303715884105728"
    );
    assert_eq!(assertion_id.generation, 9_007_199_254_740_993);
    assert_eq!(
        (assertion_id.ordinal, *ordinal, *slot),
        (2, 0, StructuralSlot::Recipient)
    );
    assert_eq!(
        (base_form.as_str(), definition.as_str(), lang.as_str()),
        ("send", "cause to be delivered", "en")
    );
    assert_eq!(projected.polarity, Polarity::Negative);
    assert_eq!(projected.modality, Modality::Possible);
    assert_eq!(projected.recurrence, Recurrence::Single);
}

#[tokio::test]
async fn traversal_rejects_a_step_without_a_relation_label() {
    let mut response: Value = serde_json::from_str(TRAVERSAL_RELATIONS).unwrap();
    let step = response["paths"][0]["steps"][0].as_object_mut().unwrap();
    step.remove("label");
    step.insert("relation_type".into(), json!("org:works_at"));
    let body = response.to_string();
    let edge = mock_edge(vec![(200, &body)]).await;
    assert!(client(&edge)
        .traverse_relations("e1", &TraverseInput::default())
        .await
        .is_err());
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
        r#"{{"spaces":[{{"space_id":"{ID}","created_at_unix_nanos":1,
        "last_active_unix_nanos":2,"memory_count":3,"session_count":1}}],
        "cross_shard_complete":true}}"#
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
    assert_eq!(l.spaces[0].space_id, ID);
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
            EdgeKind::Supports,
            EdgeOrigin::AutoDerived
        )
    );
}
