//! Recall response decoding for matched statements and retriever names.

use brain_db_sdk::http::types::{
    CreatedAt as HttpCreatedAt, RecallResult, RetrieverName, TimePoint as HttpTimePoint,
    TimePrecision as HttpTimePrecision,
};
use brain_db_sdk::wire::cbor::{from_cbor_bytes, to_cbor_bytes, CborError};
use brain_db_sdk::wire::types::{
    AnswerShapeWire, CreatedAt, Polarity, RecallResponseFrame, RetrieverNameWire,
    ShapeDispositionWire, TimePoint, TimePrecision,
};
use ciborium::Value as CborValue;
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

fn native_recall_fixture() -> Value {
    recall_fixture(
        json!([3]),
        &json!({"value": {"Instant": 9_007_199_254_740_993_u64}, "precision": "Nanos"}),
    )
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

fn native_clocks(row: &mut Value) {
    let fields = row.as_object_mut().unwrap();
    let creator = fields.remove("creator").unwrap();
    fields.insert("speaker".into(), creator);
    let ingested = fields["ingested_at"]
        .as_str()
        .unwrap()
        .parse::<u64>()
        .unwrap();
    fields.insert("ingested_at".into(), json!(ingested));
}

fn native_payload(mut fixture: Value) -> Vec<u8> {
    let frame = fixture.as_object_mut().unwrap();
    frame.insert("shape".into(), json!(AnswerShapeWire::Passages));
    frame.insert(
        "shape_disposition".into(),
        json!(ShapeDispositionWire::NotDeclared),
    );
    frame.insert("claims_next_cursor".into(), json!([]));
    let memories = frame["memories"].as_array_mut().unwrap();
    for (index, memory) in memories.iter_mut().enumerate() {
        memory["memory_id"] = json!(index + 1);
        memory["session_id"] = json!(memory["session_id"]
            .as_str()
            .unwrap()
            .parse::<u64>()
            .unwrap());
        memory["lsn"] = json!(memory["lsn"].as_str().unwrap().parse::<u64>().unwrap());
        memory["kind"] = json!(1);
        native_clocks(memory);
        let fields = memory.as_object_mut().unwrap();
        let salience = fields.remove("salience").unwrap();
        fields.insert("salience_now".into(), salience);
        fields.remove("access_count");
        fields.remove("last_accessed_at_unix_nanos");
        fields.insert("lifecycle".into(), json!({"state": "current"}));
        fields.insert(
            "counts".into(),
            json!({"state": "exact", "value": {
                "statements": 0, "entities": 0, "people": 0, "relations": 0, "links_in": 0, "links_out": 0
            }}),
        );
        fields.insert("pipeline".into(), json!({"state": "settled"}));
        if let Some(exchange) = memory.get_mut("exchange") {
            for turn in exchange.as_array_mut().unwrap() {
                native_clocks(turn);
                turn["memory_id"] =
                    json!(turn["memory_id"].as_str().unwrap().parse::<u64>().unwrap());
                if turn["text"].is_null() {
                    turn["text"] = json!("");
                }
            }
        }
    }
    let mut payload: CborValue = serde_json::from_str(&fixture.to_string()).unwrap();
    let (_, memories) = payload
        .as_map_mut()
        .unwrap()
        .iter_mut()
        .find(|(key, _)| key.as_text() == Some("memories"))
        .unwrap();
    for (memory, source) in memories
        .as_array_mut()
        .unwrap()
        .iter_mut()
        .zip(fixture["memories"].as_array().unwrap())
    {
        for (key, value) in memory.as_map_mut().unwrap() {
            match key.as_text().unwrap() {
                "space_id" => *value = CborValue::Bytes(vec![0; 16]),
                name @ ("similarity_score" | "fused_score" | "confidence" | "salience_now"
                | "salience_initial") => {
                    *value = CborValue::Float(source[name].as_f64().unwrap());
                }
                _ => {}
            }
        }
    }

    to_cbor_bytes(&payload)
}

#[test]
fn native_recall_decodes_matched_statements() {
    let payload = native_payload(native_recall_fixture());
    let response: RecallResponseFrame = from_cbor_bytes(&payload).unwrap();
    let [populated, empty] = response.memories.as_slice() else {
        panic!("expected two memory hits");
    };
    assert_eq!(
        populated.contributing_retrievers,
        [RetrieverNameWire::Statement]
    );
    let [before, matched] = populated.exchange.as_slice() else {
        panic!("expected two exchange turns");
    };
    assert_eq!(before.memory_id, 9);
    assert!(!before.matched);
    assert_eq!(before.created_at, None);
    assert!(matched.matched);
    assert_eq!(matched.memory_id, populated.memory_id);
    assert_eq!(
        matched.created_at,
        Some(CreatedAt {
            value: TimePoint::Instant(9_007_199_254_740_993),
            precision: TimePrecision::Nanos,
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
        (first.polarity, second.polarity),
        (Polarity::Negative, Polarity::Positive),
        "a denied statement is read as negative"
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
}

#[test]
fn native_recall_rejects_omitted_exchange() {
    let mut fixture = native_recall_fixture();
    fixture["memories"][0]
        .as_object_mut()
        .unwrap()
        .remove("exchange");
    let error = from_cbor_bytes::<RecallResponseFrame>(&native_payload(fixture)).unwrap_err();
    assert!(matches!(error, CborError::Decode(detail) if detail.contains("exchange")));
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
fn native_recall_rejects_omitted_matched_statements() {
    let mut fixture = native_recall_fixture();
    omit_matched_statements(&mut fixture);
    let error = from_cbor_bytes::<RecallResponseFrame>(&native_payload(fixture)).unwrap_err();
    assert!(
        matches!(error, CborError::Decode(ref detail) if detail.contains("missing field") && detail.contains("matched_statements")),
        "{error}"
    );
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
