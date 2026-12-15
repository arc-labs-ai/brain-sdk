//! Enumeration, inspection, and schema-admin verbs against an in-process mock
//! server: SCHEMA_DROP (unary), EXTRACTOR_LIST (unary), MEMORY_LIST (unary),
//! MEMORY_INSPECT (unary), and GRAPH_FETCH (streamed).
//!
//! These ops have a wire type, a `BrainClient` method, and a conformance corpus
//! vector, but no request/response round-trip over a TCP connection — the
//! MEMORY_* / GRAPH_FETCH reads are otherwise exercised only through the HTTP
//! client, and SCHEMA_DROP / EXTRACTOR_LIST only through byte-level goldens.
//! This drives each through the real `BrainClient` codec and asserts the decoded
//! reply.

#[path = "../common/operation.rs"]
pub mod operation;

use tokio::net::{TcpListener, TcpStream};

use brain_db_sdk::transport::{read_frame, write_frame};
use brain_db_sdk::wire::cbor::{from_cbor_bytes, to_cbor_bytes};
use brain_db_sdk::wire::frame::{Frame, FLAG_EOS};
use brain_db_sdk::wire::opcode::Opcode;
use brain_db_sdk::wire::types::{
    AuthOkPayload, AuthPayload, EncodeStageArtifact, EncodeStageGraph, EncodeStageKeywordField,
    EncodeStageRecord, ExtractorListItem, ExtractorListRequest, ExtractorListResponseFrame,
    GraphEdge, GraphFetchRequest, GraphFetchResponseFrame, GraphNode, HelloPayload, Known,
    MemoryInspectRequest, MemoryInspectResponse, MemoryInspectSection, MemoryLifecycleWire,
    MemoryListDirWire, MemoryListItem, MemoryListRequest, MemoryListResponseFrame,
    MemoryListSortWire, MemoryListTotalWire, MemoryPipelineWire, MemoryRowCounts, PingRequest,
    PongResponse, SchemaDropRequest, SchemaDropResponse, SchemaScope, ServerFeatures,
    SpacePermissions, WelcomePayload, WireMemoryId,
};
use brain_db_sdk::{Auth, BrainClient};

const SERVER_AGENT: [u8; 16] = [0x22; 16];
/// A graph node id. Graph nodes are opaque 16-byte ids; a memory id is a
/// packed u128, so the two are no longer interchangeable in a fixture.
const NODE_ID: [u8; 16] = [0x55; 16];
const REQUEST_ID: [u8; 16] = [0x44; 16];
const MEMORY_ID: WireMemoryId = u128::from_be_bytes([0x55; 16]);
const ENTITY_ID: [u8; 16] = [0x66; 16];

async fn write_one<T: serde::Serialize>(sock: &mut TcpStream, op: Opcode, sid: u32, p: &T) {
    let frame = Frame::new(op.as_u16(), FLAG_EOS, sid, to_cbor_bytes(p));
    write_frame(sock, &frame).await.expect("write frame");
}

async fn handshake(sock: &mut TcpStream, buf: &mut Vec<u8>) {
    let hello_frame = read_frame(sock, buf).await.expect("hello");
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
            can_admin: true,
        },
        namespace: String::new(),
        server_time_unix_nanos: 1,
    };
    write_one(sock, Opcode::AuthOk, 0, &auth_ok).await;
}

async fn serve(mut sock: TcpStream) {
    let mut buf = Vec::new();
    handshake(&mut sock, &mut buf).await;

    // SCHEMA_DROP (first call): a declared type is actually removed.
    let f = read_frame(&mut sock, &mut buf)
        .await
        .expect("schema drop 1");
    assert_eq!(f.opcode, Opcode::SchemaDropReq as u16);
    let req: SchemaDropRequest = operation::request_body(&f);
    assert_eq!(req.namespace, "people");
    assert_eq!(req.target_name, "born_in");
    operation::write_reply(
        &mut sock,
        &f,
        Opcode::SchemaDropResp,
        &SchemaDropResponse {
            namespace: "people".to_string(),
            schema_version: 3,
            target_kind: req.target_kind,
            target_name: req.target_name.clone(),
            dropped: true,
            live_rows: 0,
            validation_errors: vec![],
        },
    )
    .await;

    // SCHEMA_DROP (second call): the type is already gone — a lenient re-drop is
    // a no-op that reports dropped=false with schema_version=0.
    let f = read_frame(&mut sock, &mut buf)
        .await
        .expect("schema drop 2");
    assert_eq!(f.opcode, Opcode::SchemaDropReq as u16);
    let req: SchemaDropRequest = operation::request_body(&f);
    operation::write_reply(
        &mut sock,
        &f,
        Opcode::SchemaDropResp,
        &SchemaDropResponse {
            namespace: "people".to_string(),
            schema_version: 0,
            target_kind: req.target_kind,
            target_name: req.target_name.clone(),
            dropped: false,
            live_rows: 0,
            validation_errors: vec![],
        },
    )
    .await;

    // EXTRACTOR_LIST (unary): the always-on extractor registry snapshot.
    let f = read_frame(&mut sock, &mut buf)
        .await
        .expect("extractor list");
    assert_eq!(f.opcode, Opcode::ExtractorListReq as u16);
    let _req: ExtractorListRequest = operation::request_body(&f);
    operation::write_reply(
        &mut sock,
        &f,
        Opcode::ExtractorListResp,
        &ExtractorListResponseFrame {
            items: vec![
                ExtractorListItem {
                    extractor_id: 1,
                    namespace: "brain".to_string(),
                    name: "pattern".to_string(),
                    kind: 0,
                    schema_version: 1,
                    created_at_unix_nanos: 10,
                },
                ExtractorListItem {
                    extractor_id: 2,
                    namespace: "brain".to_string(),
                    name: "classifier".to_string(),
                    kind: 1,
                    schema_version: 1,
                    created_at_unix_nanos: 20,
                },
            ],
            total: 2,
            is_final: true,
        },
    )
    .await;

    // MEMORY_LIST (unary): a page with one item.
    let f = read_frame(&mut sock, &mut buf).await.expect("memory list");
    assert_eq!(f.opcode, Opcode::MemoryListReq as u16);
    let req: MemoryListRequest = operation::request_body(&f);
    assert_eq!(req.limit, 50);
    assert_eq!(req.dir, MemoryListDirWire::Desc);
    operation::write_reply(
        &mut sock,
        &f,
        Opcode::MemoryListResp,
        &MemoryListResponseFrame {
            items: vec![MemoryListItem {
                memory_id: MEMORY_ID,
                space_id: SERVER_AGENT,
                session_id: 0,
                session_ordinal: None,
                speaker: None,
                text: "the kettle is on".to_string(),
                kind: 0,
                lifecycle: MemoryLifecycleWire::Current,
                created_at_unix_nanos: 100,
                occurred_at_unix_nanos: 0,
                salience_now: 0.5,
                salience_initial: 0.5,
                counts: Known::Exact {
                    value: MemoryRowCounts {
                        statements: 1,
                        entities: 1,
                        people: 1,
                        relations: 0,
                        links_in: 0,
                        links_out: 0,
                    },
                },
                pipeline: MemoryPipelineWire::Settled,
                source: None,
            }],
            next_cursor: vec![17],
            total: MemoryListTotalWire::Exact { value: 1 },
            scanned_through: None,
        },
    )
    .await;

    let f = read_frame(&mut sock, &mut buf)
        .await
        .expect("next memory page");
    assert_eq!(f.opcode, Opcode::MemoryListReq as u16);
    let req: MemoryListRequest = operation::request_body(&f);
    assert_eq!(req.cursor, [17]);
    operation::write_reply(
        &mut sock,
        &f,
        Opcode::MemoryListResp,
        &MemoryListResponseFrame {
            items: Vec::new(),
            next_cursor: vec![42],
            total: MemoryListTotalWire::Unknown,
            scanned_through: Some(80),
        },
    )
    .await;

    // MEMORY_INSPECT (unary): the durable write-artifact bundle for one memory.
    let f = read_frame(&mut sock, &mut buf)
        .await
        .expect("memory inspect");
    assert_eq!(f.opcode, Opcode::MemoryInspectReq as u16);
    let req: MemoryInspectRequest = operation::request_body(&f);
    assert_eq!(req.memory_id, MEMORY_ID);
    operation::write_reply(
        &mut sock,
        &f,
        Opcode::MemoryInspectResp,
        &MemoryInspectResponse {
            memory_id: MEMORY_ID,
            text: "the kettle is on".to_string(),
            artifact: EncodeStageArtifact {
                record: Some(EncodeStageRecord {
                    memory_id: MEMORY_ID,
                    kind: 0,
                    salience: 0.5,
                    created_at_unix_nanos: 100,
                    occurred_at_unix_nanos: 0,
                    vector_dim: 384,
                    text_len: 16,
                    lsn: 9,
                }),
                keyword_fields: vec![EncodeStageKeywordField {
                    field: "text".to_string(),
                    terms: vec!["kettle".to_string()],
                }],
                graph: Some(EncodeStageGraph::default()),
                ..Default::default()
            },
            links: MemoryInspectSection {
                rows: Vec::new(),
                total: Some(0),
                truncated: false,
            },
            statements: None,
            entities: None,
            relations: None,
            questions: None,
            keywords: None,
            indexing: None,
            exchange: None,
            pending: Vec::new(),
        },
    )
    .await;

    // GRAPH_FETCH (streamed): a single final frame with one node + one edge.
    let f = read_frame(&mut sock, &mut buf).await.expect("graph fetch");
    assert_eq!(f.opcode, Opcode::GraphFetchReq as u16);
    let req: GraphFetchRequest = operation::request_body(&f);
    assert_eq!(req.limit, 100);
    operation::write_reply(
        &mut sock,
        &f,
        Opcode::GraphFetchResp,
        &GraphFetchResponseFrame {
            nodes: vec![GraphNode {
                id: ENTITY_ID,
                kind: brain_db_sdk::wire::types::GraphNodeKindWire::Entity,
                label: "Ada".to_string(),
                type_qname: "brain:Person".to_string(),
            }],
            edges: vec![GraphEdge {
                from_id: ENTITY_ID,
                to_id: NODE_ID,
                kind: brain_db_sdk::wire::types::GraphEdgeKindWire::Mentions,
                label: String::new(),
            }],
            next_cursor: Vec::new(),
            is_final: true,
        },
    )
    .await;

    // --- PING: client-initiated liveness probe, echoed back as PONG ------
    let f = read_frame(&mut sock, &mut buf).await.expect("ping");
    assert_eq!(f.opcode, Opcode::Ping as u16);
    let req: PingRequest = from_cbor_bytes(&f.payload).expect("decode ping");
    write_one(
        &mut sock,
        Opcode::Pong,
        f.stream_id,
        &PongResponse {
            client_timestamp_unix_nanos: req.client_timestamp_unix_nanos,
            server_timestamp_unix_nanos: 42,
        },
    )
    .await;

    let bye = read_frame(&mut sock, &mut buf).await.expect("bye");
    assert_eq!(bye.opcode, Opcode::Bye as u16);
}

fn memory_list_request() -> MemoryListRequest {
    MemoryListRequest {
        sort: MemoryListSortWire::Created,
        dir: MemoryListDirWire::Desc,
        limit: 50,
        cursor: Vec::new(),
        kinds: Vec::new(),
        q: None,
        state: Default::default(),
        pipeline: None,
        speaker: None,
        entity: None,
        session: None,
        ids: Vec::new(),
        created_from: None,
        created_to: None,
        act_as: None,
    }
}

#[tokio::test]
async fn reads_and_admin_verbs_over_connection() {
    let listener = TcpListener::bind("127.0.0.1:0").await.expect("bind");
    let addr = listener.local_addr().expect("addr");
    let server = tokio::spawn(async move {
        let (sock, _peer) = listener.accept().await.expect("accept");
        serve(sock).await;
    });

    let client = BrainClient::connect(addr, Auth::Token(b"test-token".to_vec()))
        .await
        .expect("connect");

    // SCHEMA_DROP — a real removal, then a lenient re-drop no-op. Both response
    // shapes (dropped flag + schema_version) must decode.
    let dropped = client
        .drop_schema(
            &SchemaDropRequest {
                namespace: "people".to_string(),
                target_kind: 0,
                target_name: "born_in".to_string(),
                force: true,
                act_as: None,
                // A drop narrows exactly the scope it names: at the base it
                // leaves every space's overlay standing.
                scope: SchemaScope::Namespace,
            },
            &brain_db_sdk::CallOptions {
                idempotency_key: Some(REQUEST_ID),
                ..Default::default()
            },
        )
        .await
        .expect("drop_schema (first)");
    assert!(dropped.value.dropped);
    assert_eq!(dropped.value.schema_version, 3);

    let redropped = client
        .drop_schema(
            &SchemaDropRequest {
                namespace: "people".to_string(),
                target_kind: 0,
                target_name: "born_in".to_string(),
                force: true,
                act_as: None,
                // A drop narrows exactly the scope it names: at the base it
                // leaves every space's overlay standing.
                scope: SchemaScope::Namespace,
            },
            &brain_db_sdk::CallOptions {
                idempotency_key: Some(REQUEST_ID),
                ..Default::default()
            },
        )
        .await
        .expect("drop_schema (second)");
    assert!(
        !redropped.value.dropped,
        "a re-drop of an already-gone type is a no-op, not a removal"
    );
    assert_eq!(redropped.value.schema_version, 0);

    // EXTRACTOR_LIST — read-only introspection over the always-on extractors.
    let extractors = client
        .extractor_list(
            &ExtractorListRequest { act_as: None },
            &brain_db_sdk::CallOptions::default(),
        )
        .await
        .expect("extractor_list");
    assert_eq!(extractors.value.total, 2);
    assert_eq!(extractors.value.items.len(), 2);
    assert_eq!(extractors.value.items[0].name, "pattern");
    assert_eq!(extractors.value.items[1].kind, 1);

    // MEMORY_LIST — scoped page of the caller's memories.
    let memories = client
        .memory_list(
            &memory_list_request(),
            &brain_db_sdk::CallOptions::default(),
        )
        .await
        .expect("memory_list");
    assert_eq!(memories.value.items.len(), 1);
    assert_eq!(memories.value.items[0].memory_id, MEMORY_ID);
    assert_eq!(memories.value.items[0].text, "the kettle is on");
    assert!(matches!(
        memories.value.items[0].counts,
        Known::Exact {
            value: MemoryRowCounts { people: 1, .. }
        }
    ));

    let mut request = memory_list_request();
    request.cursor = memories.value.next_cursor;
    let partial = client
        .memory_list(&request, &brain_db_sdk::CallOptions::default())
        .await
        .expect("next memory page");
    assert!(partial.value.items.is_empty());
    assert_eq!(partial.value.next_cursor, [42]);
    assert_eq!(partial.value.scanned_through, Some(80));

    // MEMORY_INSPECT — the durable per-memory write-artifact bundle.
    let inspected = client
        .memory_inspect(
            &MemoryInspectRequest {
                memory_id: MEMORY_ID,
                section_limit: None,
                as_of: None,
                include: Vec::new(),
                act_as: None,
            },
            &brain_db_sdk::CallOptions::default(),
        )
        .await
        .expect("memory_inspect");
    assert_eq!(inspected.value.memory_id, MEMORY_ID);
    let record = inspected.value.artifact.record.expect("record");
    assert_eq!(record.vector_dim, 384);
    assert_eq!(record.lsn, 9);
    assert_eq!(inspected.value.artifact.keyword_fields[0].terms, ["kettle"]);

    // GRAPH_FETCH — flattened typed-graph export (nodes + edges).
    let (nodes, edges) = client
        .graph_fetch(
            &GraphFetchRequest {
                limit: 100,
                cursor: Vec::new(),
                include_statements: false,
                include_memories: true,
                include_memory_edges: false,
                include_tombstoned: false,
                act_as: None,
            },
            &brain_db_sdk::CallOptions::default(),
        )
        .await
        .expect("graph_fetch")
        .value;
    assert_eq!(nodes.len(), 1);
    assert_eq!(nodes[0].id, ENTITY_ID);
    assert_eq!(edges.len(), 1);
    assert_eq!(edges[0].from_id, ENTITY_ID);

    // PING — client-initiated liveness probe; the PONG echoes our timestamp.
    let pong = client.ping(Some(123_456_789)).await.expect("ping");
    assert_eq!(pong.client_timestamp_unix_nanos, 123_456_789);
    assert_eq!(pong.server_timestamp_unix_nanos, 42);

    client.close().await.expect("bye");
    server.await.expect("server task");
}
