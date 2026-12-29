use super::BrainHttpClient;
use crate::http::{
    CreateEntityInput, ListEntitiesQuery, MemoryResult, PutLlmCredentialInput, RecallInput,
    RetrieverName,
};
use std::sync::{Arc, Mutex};

type Log = Arc<Mutex<Vec<reqwest::Request>>>;

fn logged(client: BrainHttpClient) -> (BrainHttpClient, Log) {
    let mut client = client;
    let requests = Arc::new(Mutex::new(Vec::new()));
    client.request_log = Some(Arc::clone(&requests));
    (client, requests)
}

fn header(request: &reqwest::Request, name: &str) -> Option<String> {
    request
        .headers()
        .get(name)
        .map(|v| v.to_str().unwrap().to_string())
}

#[tokio::test]
async fn list_entities_sends_the_type_filter_as_type_id() {
    let (client, requests) = logged(BrainHttpClient::new("brain_test", "http://127.0.0.1:1"));
    let _ = client
        .list_entities(&ListEntitiesQuery {
            type_id: Some(7),
            limit: Some(2),
            ..Default::default()
        })
        .await;
    let requests = requests.lock().unwrap();
    assert_eq!(requests[0].url().path(), "/v1/entities");
    assert_eq!(requests[0].url().query(), Some("type_id=7&limit=2"));
}

#[tokio::test]
async fn create_entity_sends_the_type_as_entity_type_id() {
    let (client, requests) = logged(BrainHttpClient::new("brain_test", "http://127.0.0.1:1"));
    let _ = client
        .create_entity(&CreateEntityInput {
            entity_type_id: 7,
            canonical_name: "Ada".into(),
            aliases: Vec::new(),
        })
        .await;
    let requests = requests.lock().unwrap();
    let body = requests[0]
        .body()
        .and_then(reqwest::Body::as_bytes)
        .unwrap();
    let json: serde_json::Value = serde_json::from_slice(body).unwrap();
    assert_eq!(json["entity_type_id"], 7);
    assert!(json.get("type_id").is_none(), "{json}");
}

#[tokio::test]
async fn create_entity_sends_aliases_and_names_no_subject() {
    let (client, requests) = logged(BrainHttpClient::new("brain_test", "http://127.0.0.1:1"));
    let _ = client
        .create_entity(&CreateEntityInput {
            entity_type_id: 1,
            canonical_name: "Grace Hopper".into(),
            aliases: vec!["Amazing Grace".into(), "Grandma COBOL".into()],
        })
        .await;
    let requests = requests.lock().unwrap();
    let body = requests[0]
        .body()
        .and_then(reqwest::Body::as_bytes)
        .unwrap();
    let json: serde_json::Value = serde_json::from_slice(body).unwrap();
    assert_eq!(
        json,
        serde_json::json!({
            "entity_type_id": 1,
            "canonical_name": "Grace Hopper",
            "aliases": ["Amazing Grace", "Grandma COBOL"],
        })
    );
    assert!(requests[0].headers().get("x-brain-subject").is_none());
}

#[tokio::test]
async fn space_and_subject_ride_every_request_of_a_scoped_client() {
    let base = BrainHttpClient::new("brain_test", "http://127.0.0.1:1");
    let scoped = base
        .with_space("work-notes")
        .unwrap()
        .with_subject("user-42")
        .unwrap();
    let (scoped, requests) = logged(scoped);
    let _ = scoped
        .recall(&RecallInput {
            query: "q".into(),
            ..Default::default()
        })
        .await;
    let _ = scoped.list_entities(&ListEntitiesQuery::default()).await;
    let requests = requests.lock().unwrap();
    assert_eq!(requests.len(), 2);
    for request in requests.iter() {
        assert_eq!(
            header(request, "x-brain-space").as_deref(),
            Some("work-notes")
        );
        assert_eq!(
            header(request, "x-brain-subject").as_deref(),
            Some("user-42")
        );
        assert!(header(request, "x-brain-agent").is_none());
    }
}

#[tokio::test]
async fn a_per_request_space_leaves_the_base_client_unchanged() {
    let (base, requests) = logged(BrainHttpClient::new("brain_test", "http://127.0.0.1:1"));
    let id = "0190a8b2-7c3d-7e4f-8a1b-2c3d4e5f6a7b";
    let _ = base
        .with_space(id)
        .unwrap()
        .list_entities(&ListEntitiesQuery::default())
        .await;
    let _ = base.list_entities(&ListEntitiesQuery::default()).await;
    let requests = requests.lock().unwrap();
    assert_eq!(header(&requests[0], "x-brain-space").as_deref(), Some(id));
    assert!(header(&requests[1], "x-brain-space").is_none());
    assert!(header(&requests[1], "x-brain-subject").is_none());
}

#[tokio::test]
async fn provider_credential_calls_never_send_the_space() {
    let scoped = BrainHttpClient::new("brain_test", "http://127.0.0.1:1")
        .with_space("work-notes")
        .unwrap()
        .with_subject("user-42")
        .unwrap();
    let (scoped, requests) = logged(scoped);
    let _ = scoped
        .put_llm_credential(&PutLlmCredentialInput {
            provider: "openai".into(),
            model: Some("test".into()),
            base_url: None,
            api_key: Some("sk-test".into()),
        })
        .await;
    let _ = scoped.get_llm_credential().await;
    let _ = scoped.delete_llm_credential().await;
    let _ = scoped.verify_llm_credential().await;
    let _ = scoped.list_entities(&ListEntitiesQuery::default()).await;
    let requests = requests.lock().unwrap();
    assert_eq!(requests.len(), 5);
    for request in &requests[..4] {
        assert!(
            request.url().path().starts_with("/v1/llm-credential"),
            "{}",
            request.url()
        );
        assert!(
            header(request, "x-brain-space").is_none(),
            "{}",
            request.url()
        );
        assert_eq!(
            header(request, "x-brain-subject").as_deref(),
            Some("user-42")
        );
    }
    assert_eq!(
        header(&requests[4], "x-brain-space").as_deref(),
        Some("work-notes")
    );
}

#[tokio::test]
async fn every_request_names_the_sdk_in_x_brain_client() {
    let base = BrainHttpClient::new("brain_test", "http://127.0.0.1:1");
    let scoped = base.with_space("work-notes").unwrap();
    let (base, base_requests) = logged(base);
    let (scoped, scoped_requests) = logged(scoped);
    let _ = base.list_entities(&ListEntitiesQuery::default()).await;
    let _ = scoped
        .recall(&RecallInput {
            query: "q".into(),
            ..Default::default()
        })
        .await;
    let _ = scoped.get_llm_credential().await;
    let expected = format!("brain-sdk-rust/{}", crate::SDK_VERSION);
    assert!(expected.len() <= 64 && expected.bytes().all(|b| (0x20..=0x7e).contains(&b)));
    let base_requests = base_requests.lock().unwrap();
    let scoped_requests = scoped_requests.lock().unwrap();
    assert_eq!(base_requests.len() + scoped_requests.len(), 3);
    for request in base_requests.iter().chain(scoped_requests.iter()) {
        assert_eq!(
            header(request, "x-brain-client").as_deref(),
            Some(expected.as_str()),
            "{}",
            request.url()
        );
    }
}

#[test]
fn a_space_outside_the_uuid_and_slug_grammar_is_refused() {
    let client = BrainHttpClient::new("brain_test", "http://127.0.0.1:1");
    for ok in ["a", "0", "my-space", "a.b_c-d", &"a".repeat(63)] {
        assert!(client.with_space(ok).is_ok(), "{ok}");
    }
    for bad in ["", "-a", ".a", "Work", "a b", "a/b", "ü", &"a".repeat(64)] {
        let err = client.with_space(bad).unwrap_err();
        assert_eq!((err.status, err.code.as_str()), (0, "config"), "{bad}");
    }
}

#[test]
fn a_subject_outside_printable_ascii_is_refused() {
    let client = BrainHttpClient::new("brain_test", "http://127.0.0.1:1");
    assert!(client.with_subject("user@example.com").is_ok());
    for bad in ["", " user", "user ", "a\nb", "ü"] {
        let err = client.with_subject(bad).unwrap_err();
        assert_eq!((err.status, err.code.as_str()), (0, "config"), "{bad:?}");
    }
}

#[test]
fn the_subject_is_not_printed() {
    let client = BrainHttpClient::new("brain_test", "http://127.0.0.1:1")
        .with_subject("user-secret-42")
        .unwrap();
    assert!(!format!("{client:?}").contains("user-secret-42"));
}

#[test]
fn a_recall_hit_decodes_its_fused_and_rerank_scores() {
    let hit: MemoryResult = serde_json::from_str(
        r#"{"memory_id":"1","text":"t","similarity_score":0.0,"fused_score":0.031,
            "rerank_score":0.88,"confidence":0.9,"salience_now":0.5,"kind":"episodic",
            "ingested_at":"7","creator":null,
            "space_id":"0190a8b2-7c3d-7e4f-8a1b-2c3d4e5f6a7b","session_id":null,
            "edges":null,"contributing_retrievers":["semantic"],"exchange":[],"claims":[],
            "salience_initial":0.5,"lsn":"1","flags":0,
            "consolidated_at_unix_nanos":null,
            "edges_out_count":0,"edges_in_count":0}"#,
    )
    .unwrap();
    assert_eq!(hit.similarity_score, 0.0);
    assert_eq!(hit.fused_score, 0.031);
    assert_eq!(hit.rerank_score, Some(0.88));
    assert_eq!(hit.created_at, None);

    let hit: MemoryResult = serde_json::from_str(
        r#"{"memory_id":"1","text":"t","similarity_score":0.7,"fused_score":0.5,
            "rerank_score":null,"confidence":0.9,"salience_now":0.5,"kind":"episodic",
            "ingested_at":"7","creator":null,
            "space_id":"0190a8b2-7c3d-7e4f-8a1b-2c3d4e5f6a7b","session_id":null,
            "edges":null,"contributing_retrievers":["semantic"],"exchange":[],"claims":[],
            "salience_initial":0.5,"lsn":"1","flags":0,
            "consolidated_at_unix_nanos":null,
            "edges_out_count":0,"edges_in_count":0}"#,
    )
    .unwrap();
    assert_eq!(hit.rerank_score, None);
}

#[test]
fn a_recall_hit_needs_claims_with_unix_nanos_event_times() {
    let hit = |claims: &str| {
        serde_json::from_str::<MemoryResult>(&format!(
            r#"{{"memory_id":"1","text":"t","similarity_score":0.0,"fused_score":0.5,
                "rerank_score":null,"confidence":0.9,"salience_now":0.5,"kind":"episodic",
                "ingested_at":"7","creator":null,"space_id":null,"session_id":null,
                "edges":null,
                "contributing_retrievers":["statement"],"exchange":[]{claims},
                "salience_initial":0.5,"lsn":"1","flags":0,
                "consolidated_at_unix_nanos":null,
                "edges_out_count":0,"edges_in_count":0}}"#
        ))
    };
    assert!(hit("").is_err(), "claims is required");
    assert!(hit(
        r#","claims":[{"holder":null,"subject_text":"s","relation":{"class":"sense","label":"r"},
            "value":{"type":"literal","text":"t"},"polarity":"positive","modality":"actual",
            "kind":"event","event_at_unix_nanos":"2026-01-01T00:00:00Z","currency":"current",
            "sources":{"count":0,"first":[]}}]"#
    )
    .is_err());
    let decoded = hit(r#","claims":[]"#).unwrap();
    assert_eq!(decoded.contributing_retrievers, [RetrieverName::Statement]);
    assert_eq!(decoded.claims, []);
}

#[test]
fn a_recall_hit_without_fused_score_is_refused() {
    let missing = serde_json::from_str::<MemoryResult>(
        r#"{"memory_id":"1","text":"t","similarity_score":0.7,"rerank_score":null,
            "confidence":0.9,"salience_now":0.5,"kind":"episodic","ingested_at":"7","creator":null,
            "space_id":"0190a8b2-7c3d-7e4f-8a1b-2c3d4e5f6a7b","session_id":null,
            "edges":null,"contributing_retrievers":["semantic"],"exchange":[],"claims":[],
            "salience_initial":0.5,"lsn":"1","flags":0,
            "consolidated_at_unix_nanos":null,
            "edges_out_count":0,"edges_in_count":0}"#,
    );
    let error = missing.expect_err("fused_score is required");
    assert!(error.to_string().contains("missing field `fused_score`"));
}

#[tokio::test]
async fn http_envelope_receipt() {
    use crate::http::HttpReceiptOutcome;
    use crate::ServerRequestId;
    use tokio::io::{AsyncBufReadExt, AsyncWriteExt, BufReader};
    use tokio::net::TcpListener;

    const ID: ServerRequestId = ServerRequestId(0x5eed_0001_0003_0000_0000_0000_0000_002a);
    let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
    let client = BrainHttpClient::new(
        "brain_test",
        format!("http://{}", listener.local_addr().unwrap()),
    )
    .with_retry_policy(crate::http::HttpRetryPolicy::none());

    let serve = async {
        for (status, outcome) in [
            ("200 OK", serde_json::json!({"kind": "ok"})),
            (
                "403 Forbidden",
                serde_json::json!({"kind": "refused", "code": "space_not_found"}),
            ),
            ("503 Service Unavailable", serde_json::Value::Null),
        ] {
            let (socket, _) = listener.accept().await.unwrap();
            let mut socket = BufReader::new(socket);
            let mut line = String::new();
            loop {
                assert_ne!(socket.read_line(&mut line).await.unwrap(), 0);
                if line == "\r\n" {
                    break;
                }
                line.clear();
            }
            let (headers, body) = if outcome.is_null() {
                (
                    String::new(),
                    serde_json::json!({"detail": "gateway unavailable"}),
                )
            } else {
                (
                    format!("brain-server-request-id: {ID}\r\n"),
                    serde_json::json!({
                        "entity_id": "42",
                        "receipt": {
                            "op": "entity_create",
                            "server_request_id": ID.to_string(),
                            "replayed": false,
                            "stages_us": {"apply": 3},
                            "total_us": 7,
                            "outcome": outcome
                        }
                    }),
                )
            };
            let body = body.to_string();
            let reply = format!(
                "HTTP/1.1 {status}\r\n{headers}connection: close\r\ncontent-length: {}\r\n\r\n{body}",
                body.len()
            );
            socket.get_mut().write_all(reply.as_bytes()).await.unwrap();
        }
    };
    let call = async {
        let input = CreateEntityInput {
            entity_type_id: 1,
            canonical_name: "example".into(),
            aliases: Vec::new(),
        };
        let result = client.create_entity(&input).await.unwrap();
        assert_eq!(result.entity_id, "42");
        assert_eq!(result.server_request_id, Some(ID));
        let receipt = result.receipt.unwrap();
        assert_eq!(receipt.op, "entity_create");
        assert_eq!(receipt.server_request_id, ID.to_string());
        assert_eq!(receipt.outcome, HttpReceiptOutcome::Ok);
        assert_eq!(receipt.stages_us.get("apply"), Some(&3));

        let error = client.create_entity(&input).await.unwrap_err();
        assert_eq!(error.status, 403);
        assert_eq!(error.server_request_id(), Some(ID));
        let receipt = error.receipt().unwrap();
        assert_eq!(receipt.server_request_id, ID.to_string());
        assert_eq!(
            receipt.outcome,
            HttpReceiptOutcome::Refused {
                code: "space_not_found".into()
            }
        );

        let error = client.create_entity(&input).await.unwrap_err();
        assert_eq!(error.status, 503);
        assert!(error.server_request_id().is_none());
        assert!(error.receipt().is_none());
    };
    tokio::join!(serve, call);
}

#[tokio::test]
async fn routes_that_refuse_a_body_are_sent_none() {
    let (client, requests) = logged(BrainHttpClient::new("brain_test", "http://127.0.0.1:1"));
    let _ = client.delete_space().await;
    let _ = client.delete_llm_credential().await;
    let requests = requests.lock().unwrap();
    assert_eq!(requests.len(), 2);
    for request in requests.iter() {
        assert_eq!(request.method(), reqwest::Method::DELETE);
        assert!(request.body().is_none(), "{}", request.url());
        assert!(
            header(request, "content-type").is_none(),
            "{}",
            request.url()
        );
    }
}
