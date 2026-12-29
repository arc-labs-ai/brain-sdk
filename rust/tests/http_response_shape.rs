//! HTTP response objects decode from JSON objects only, and a recall entity
//! reference carries both its `name` and `kind` keys. The rule holds on every
//! public decode path: the type's `deserialize` called by name, the SSE
//! opening frame, and reused wire DTOs inside HTTP objects.

use brain_db_sdk::http::types::{
    AssertionFiller, AssertionValue, HttpReceipt, RecallClaimRelation, RecallClaimValue,
    RecallEntityRef, RecallHitClaim, SourceSegment,
};
use brain_db_sdk::http::{BrainHttpClient, MemoryInspectQuery};
use serde::de::DeserializeOwned;
use serde::Deserialize;
use serde_json::{json, Value};

fn decode<T: DeserializeOwned>(value: Value) -> Result<T, String> {
    let text = value.to_string();
    serde_json::from_value::<T>(value)
        .and_then(|_| serde_json::from_str::<T>(&text))
        .map_err(|error| error.to_string())
}

/// Both the text decoder and the `Value` decoder refuse the array.
fn refused_as_array<T: DeserializeOwned>(value: Value) {
    let text = value.to_string();
    let from_text = serde_json::from_str::<T>(&text).err();
    let from_value = serde_json::from_value::<T>(value).err();
    for (decoder, error) in [("text", from_text), ("value", from_value)] {
        let error = error
            .unwrap_or_else(|| panic!("{decoder} decoder accepted a positional array: {text}"))
            .to_string();
        assert!(error.contains("sequence"), "{decoder}: {text}: {error}");
    }
}

fn ada() -> Value {
    json!({"id": "11111111-1111-1111-1111-111111111111", "name": "Ada", "kind": "person"})
}

fn hit_claim(holder: &Value, value: &Value) -> Value {
    json!({
        "holder": holder,
        "subject_text": "Ada",
        "relation": {"class": "property", "label": "pet", "cardinality": "one"},
        "value": value,
        "polarity": "positive", "modality": "actual", "kind": "state",
        "event_at_unix_nanos": null, "assertion_times": [], "currency": "current",
        "sources": {"count": 1, "first": [{"memory_id": "1", "session_ordinal": 4}]}
    })
}

fn literal() -> Value {
    json!({"type": "literal", "text": "glare"})
}

#[test]
fn valid_objects_decode() {
    let entity: RecallEntityRef = decode(ada()).expect("entity ref");
    assert_eq!(entity.name.as_deref(), Some("Ada"));
    assert_eq!(entity.kind.as_deref(), Some("person"));

    let claim: RecallHitClaim = decode(hit_claim(&ada(), &literal())).expect("hit claim");
    assert_eq!(claim.holder, Some(entity));

    let value: RecallClaimValue = decode(json!({
        "type": "entity",
        "entity": {"id": "22222222-2222-2222-2222-222222222222", "name": "Rex", "kind": null},
        "classes": ["dog"]
    }))
    .expect("entity claim value");
    assert!(matches!(value, RecallClaimValue::Entity { .. }));

    let assertion: AssertionValue =
        decode(json!({"entity": {"id": "33333333-3333-3333-3333-333333333333", "text": null}}))
            .expect("entity assertion value");
    assert!(matches!(assertion, AssertionValue::Entity { .. }));
}

#[test]
fn top_level_struct_refuses_positional_array() {
    refused_as_array::<RecallEntityRef>(json!([
        "11111111-1111-1111-1111-111111111111",
        "Ada",
        "person"
    ]));
}

#[test]
fn nested_struct_refuses_positional_array() {
    refused_as_array::<RecallHitClaim>(hit_claim(
        &json!(["11111111-1111-1111-1111-111111111111", "Ada", "person"]),
        &literal(),
    ));
}

#[test]
fn struct_inside_internally_tagged_enum_refuses_positional_array() {
    refused_as_array::<RecallClaimValue>(json!({
        "type": "entity",
        "entity": ["22222222-2222-2222-2222-222222222222", "Rex", null],
        "classes": ["dog"]
    }));
}

#[test]
fn internally_tagged_enum_refuses_positional_array() {
    refused_as_array::<RecallClaimRelation>(json!(["property", "pet", "one"]));
}

#[test]
fn struct_variant_refuses_positional_array() {
    refused_as_array::<AssertionValue>(json!({
        "entity": ["33333333-3333-3333-3333-333333333333", null]
    }));
}

#[test]
fn entity_ref_requires_name_and_kind_keys() {
    for key in ["name", "kind"] {
        let mut entity = ada();
        entity.as_object_mut().expect("object").remove(key);
        let error = decode::<RecallEntityRef>(entity).expect_err("missing key accepted");
        assert!(
            error.contains(&format!("missing field `{key}`")),
            "{key}: {error}"
        );
    }
    let unnamed: RecallEntityRef = decode(json!({
        "id": "22222222-2222-2222-2222-222222222222", "name": null, "kind": null
    }))
    .expect("null name and kind");
    assert_eq!((unnamed.name, unnamed.kind), (None, None));
}

/// `T::deserialize` called by path, on the text and the `Value` decoders.
fn refused_by_path<T: DeserializeOwned + std::fmt::Debug>(value: &Value) {
    let text = value.to_string();
    let from_text = T::deserialize(&mut serde_json::Deserializer::from_str(&text));
    let from_value = T::deserialize(value.clone());
    for (decoder, result) in [("text", from_text), ("value", from_value)] {
        let error = result
            .expect_err(&format!("{decoder}: by-path decode accepted {value}"))
            .to_string();
        assert!(error.contains("sequence"), "{decoder}: {value}: {error}");
    }
}

fn receipt() -> Value {
    json!({
        "op": "subscribe", "server_request_id": "0123456789abcdef0123456789abcdef",
        "replayed": false, "stages_us": {"open": 3}, "total_us": 3,
        "outcome": {"kind": "ok"}
    })
}

#[test]
fn deserialize_called_by_path_refuses_positional_array() {
    refused_by_path::<RecallEntityRef>(&json!([
        "11111111-1111-1111-1111-111111111111",
        "Ada",
        "person"
    ]));
    refused_by_path::<HttpReceipt>(&json!([
        "subscribe",
        "0123456789abcdef0123456789abcdef",
        false,
        {},
        3
    ]));
    let entity = RecallEntityRef::deserialize(ada()).expect("object by path");
    assert_eq!(entity.name.as_deref(), Some("Ada"));
}

#[test]
fn subscription_opening_refuses_positional_array() {
    let opened = HttpReceipt::decode_opening(&json!({"receipt": receipt()}).to_string())
        .expect("opening frame");
    assert_eq!(opened.op, "subscribe");
    for frame in [
        json!([receipt()]),
        json!({"receipt": ["subscribe", "0123456789abcdef0123456789abcdef", false, {}, 3]}),
    ] {
        let error = HttpReceipt::decode_opening(&frame.to_string())
            .expect_err(&format!("opening accepted {frame}"))
            .to_string();
        assert!(error.contains("sequence"), "{frame}: {error}");
    }
}

#[test]
fn reused_wire_dto_refuses_positional_array() {
    let segment = json!({"span": {"start": 0, "end": 4}});
    let decoded: SourceSegment = decode(segment).expect("object span");
    assert_eq!((decoded.span.start, decoded.span.end), (0, 4));
    refused_as_array::<SourceSegment>(json!({"span": [0, 4]}));
    refused_by_path::<SourceSegment>(&json!({"span": [0, 4]}));
}

fn filler() -> Value {
    json!({
        "slot": "subject",
        "value": {"entity": {"id": "33333333-3333-3333-3333-333333333333", "text": null}},
        "citation": {"span": {"start": 0, "end": 3}},
        "schema_role": null,
        "reference": {
            "span": {"start": 0, "end": 3}, "label": "speaker",
            "resolution": {"basis": "composer"}
        },
        "label": null, "question": null, "purpose": null
    })
}

#[test]
fn objects_nested_inside_reused_wire_dtos_refuse_positional_arrays() {
    let decoded: AssertionFiller = decode(filler()).expect("filler");
    assert!(decoded.reference.is_some());
    for (pointer, array) in [
        ("/citation/span", json!([0, 3])),
        ("/reference/span", json!([0, 3])),
        ("/reference/resolution", json!(["composer"])),
        (
            "/reference",
            json!([{"start": 0, "end": 3}, "speaker", {"basis": "composer"}]),
        ),
    ] {
        let mut value = filler();
        *value.pointer_mut(pointer).expect(pointer) = array;
        refused_as_array::<AssertionFiller>(value);
    }
}

/// An inspection response whose questions and keywords each carry a text
/// range.
fn inspection() -> Value {
    json!({
        "memory_id": "5", "text": "token", "pending": [],
        "sections": {
            "links": {"items": [], "total": 0, "truncated": false},
            "questions": {"items": [{
                "ordinal": 0, "text": "why", "source": "hyde",
                "answer_range": {"start": 0, "end": 1}
            }], "total": 1, "truncated": false},
            "keywords": {"items": [{
                "field": "body", "term": "token", "ranges": [{"start": 0, "end": 1}]
            }], "total": 1, "truncated": false}
        }
    })
}

/// Serves each body once, in order, as a 200 to `GET /v1/memories/5/inspect`.
fn serve_inspections(bodies: Vec<String>) -> (String, std::thread::JoinHandle<()>) {
    use std::io::{Read, Write};
    let listener = std::net::TcpListener::bind(("127.0.0.1", 0)).expect("bind");
    let address = format!("http://{}", listener.local_addr().expect("address"));
    let worker = std::thread::spawn(move || {
        for body in bodies {
            let (mut peer, _) = listener.accept().expect("accept");
            peer.set_read_timeout(Some(std::time::Duration::from_secs(5)))
                .expect("timeout");
            let mut request = [0; 4096];
            let size = peer.read(&mut request).expect("request");
            assert!(request[..size].starts_with(b"GET /v1/memories/5/inspect"));
            write!(
                peer,
                "HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n\
                 Content-Length: {}\r\nConnection: close\r\n\r\n{body}",
                body.len()
            )
            .expect("response");
        }
    });
    (address, worker)
}

#[tokio::test]
async fn memory_inspect_refuses_positional_question_keyword_and_range_objects() {
    let cases = [
        (
            "/sections/questions/items/0",
            json!([0, "why", "hyde", null]),
        ),
        ("/sections/questions/items/0/answer_range", json!([0, 1])),
        ("/sections/keywords/items/0", json!(["body", "token", []])),
        ("/sections/keywords/items/0/ranges/0", json!([0, 1])),
    ];
    let mut bodies = vec![inspection().to_string()];
    for (path, array) in &cases {
        let mut body = inspection();
        *body.pointer_mut(path).expect(path) = array.clone();
        bodies.push(body.to_string());
    }
    let (address, worker) = serve_inspections(bodies);
    let client = BrainHttpClient::new("test-key", address);
    let query = MemoryInspectQuery::default();

    let detail = client.memory_inspect("5", &query).await.expect("objects");
    let questions = detail.sections.questions.expect("questions").items;
    assert_eq!(questions[0].answer_range.map(|range| range.end), Some(1));
    let keywords = detail.sections.keywords.expect("keywords").items;
    assert_eq!(keywords[0].ranges[0].start, 0);

    for (path, array) in &cases {
        let error = client
            .memory_inspect("5", &query)
            .await
            .expect_err(&format!("{path} accepted {array}"))
            .to_string();
        assert!(error.contains("sequence"), "{path}: {error}");
    }
    worker.join().expect("server");
}
