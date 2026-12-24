//! HTTP response objects decode from JSON objects only, and a recall entity
//! reference carries both its `name` and `kind` keys.

use brain_db_sdk::http::types::{
    AssertionValue, RecallClaimRelation, RecallClaimValue, RecallEntityRef, RecallHitClaim,
};
use serde::de::DeserializeOwned;
use serde_json::{json, Value};

fn decode<T: DeserializeOwned>(value: Value) -> Result<T, String> {
    serde_json::from_value::<T>(value.clone())
        .and_then(|_| serde_json::from_str::<T>(&value.to_string()))
        .map_err(|error| error.to_string())
}

/// Both the text decoder and the `Value` decoder refuse the array.
fn refused_as_array<T: DeserializeOwned>(value: Value) {
    let from_text = serde_json::from_str::<T>(&value.to_string()).err();
    let from_value = serde_json::from_value::<T>(value.clone()).err();
    for (decoder, error) in [("text", from_text), ("value", from_value)] {
        let error = error
            .unwrap_or_else(|| panic!("{decoder} decoder accepted a positional array: {value}"))
            .to_string();
        assert!(error.contains("sequence"), "{decoder}: {value}: {error}");
    }
}

fn ada() -> Value {
    json!({"id": "11111111-1111-1111-1111-111111111111", "name": "Ada", "kind": "person"})
}

fn hit_claim(holder: Value, value: Value) -> Value {
    json!({
        "holder": holder,
        "subject_text": "Ada",
        "relation": {"class": "property", "label": "pet", "cardinality": "one"},
        "value": value,
        "polarity": "positive", "modality": "actual", "kind": "state",
        "event_at_unix_nanos": null, "currency": "current",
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

    let claim: RecallHitClaim = decode(hit_claim(ada(), literal())).expect("hit claim");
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
        json!(["11111111-1111-1111-1111-111111111111", "Ada", "person"]),
        literal(),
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
