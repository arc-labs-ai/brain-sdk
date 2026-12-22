//! HTTP recall response decoding for matched statements and retriever names.

use brain_db_sdk::http::types::{
    CreatedAt as HttpCreatedAt, RecallResult, RetrieverName, TimePoint as HttpTimePoint,
    TimePrecision as HttpTimePrecision,
};
use serde_json::{json, Value};

fn recall_fixture(retrievers: Value, matched_created_at: &Value) -> Value {
    let hit = json!({
        "memory_id": "1",
        "text": "Memory evidence",
        "similarity_score": 0.0,
        "fused_score": 0.5,
        "confidence": 0.9,
        "salience": 0.5,
        "kind": "semantic",
        "space_id": null,
        "session_id": "0",
        "ingested_at": "2",
        "creator": null,
        "created_at": matched_created_at,
        "last_accessed_at_unix_nanos": 1,
        "contributing_retrievers": [],
        "salience_initial": 0.5,
        "access_count": 0,
        "lsn": "1",
        "flags": 0,
        "edges_out_count": 0,
        "edges_in_count": 0,
        "exchange": [
            {"memory_id":"9","text":"","ingested_at":"1","creator":null,"matched":false},
            {
                "memory_id": "1",
                "text": "Memory evidence",
                "created_at": matched_created_at,
                "ingested_at": "2",
                "creator": null,
                "matched": true
            }
        ]
    });
    let mut populated = hit.clone();
    populated["contributing_retrievers"] = retrievers;
    populated["matched_statements"] = json!([
        {"text": "Ana likes tea", "subject": "Ana", "event_at_unix_nanos": null, "polarity": "negative"},
        {"text": "Ana visited Pune", "subject": "Ana", "event_at_unix_nanos": 9_007_199_254_740_993_u64, "polarity": "positive"}
    ]);
    let mut empty = hit;
    empty["memory_id"] = json!("2");
    empty["exchange"][1]["memory_id"] = json!("2");
    empty["exchange"][0]["text"] = Value::Null;
    empty["matched_statements"] = json!([]);

    json!({
        "shape": "passages",
        "shape_disposition": "not_declared",
        "evidence_complete": true,
        "claims": [],
        "memories": [populated, empty],
        "is_final": true,
        "cumulative_count": 2
    })
}

fn http_recall_fixture() -> Value {
    let mut fixture = recall_fixture(
        json!(["statement", "future_retriever"]),
        &json!({"value": {"instant": "9007199254740993"}, "precision": "nanos"}),
    );
    fixture["relevance"] = json!("matched");
    fixture["settled_through_lsn"] = json!("0");
    fixture["accepted_write_lsn"] = json!("0");
    fixture
}

fn omit_matched_statements(fixture: &mut Value) {
    assert_eq!(
        fixture["memories"][1]
            .as_object_mut()
            .unwrap()
            .remove("matched_statements"),
        Some(json!([]))
    );
}

#[test]
fn http_recall_decodes_matched_statements() {
    let body = http_recall_fixture().to_string();
    let response: RecallResult = serde_json::from_str(&body).unwrap();
    let [populated, empty] = response.memories.as_slice() else {
        panic!("expected two memory hits");
    };
    assert_eq!(
        populated.contributing_retrievers,
        [RetrieverName::Statement, RetrieverName::Unknown]
    );
    let [before, matched] = populated.exchange.as_slice() else {
        panic!("expected two exchange turns");
    };
    assert_eq!(before.created_at, None);
    assert_eq!(
        matched.created_at,
        Some(HttpCreatedAt {
            value: HttpTimePoint::Instant(9_007_199_254_740_993),
            precision: HttpTimePrecision::Nanos,
            zone: None,
        })
    );
    let [first, second] = populated.matched_statements.as_slice() else {
        panic!("expected two matched statements");
    };
    assert_eq!(
        (
            first.text.as_str(),
            first.subject.as_str(),
            first.event_at_unix_nanos
        ),
        ("Ana likes tea", "Ana", None)
    );
    assert_eq!(
        (
            second.text.as_str(),
            second.subject.as_str(),
            second.event_at_unix_nanos
        ),
        ("Ana visited Pune", "Ana", Some(9_007_199_254_740_993))
    );
    assert_eq!(empty.matched_statements.len(), 0);
    assert_eq!(empty.exchange[0].text, None);
    assert_eq!(empty.exchange[1].memory_id, "2");
}

#[test]
fn http_recall_rejects_omitted_matched_statements() {
    let mut fixture = http_recall_fixture();
    omit_matched_statements(&mut fixture);
    let error = serde_json::from_str::<RecallResult>(&fixture.to_string()).unwrap_err();
    assert!(error.is_data());
    assert!(
        error
            .to_string()
            .contains("missing field `matched_statements`"),
        "{error}"
    );
}
