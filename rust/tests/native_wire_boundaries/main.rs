//! Native CBOR input forms for identifiers in nested payloads.

use brain_db_sdk::wire::cbor::{from_cbor_bytes, from_cbor_prefix, to_cbor_bytes};
use brain_db_sdk::wire::types::{
    EntityGetResponse, EvidenceRefWire, MemoryListRequest, RecallResponseFrame,
    RelationCreateRequest, StatementCreateRequest,
};
use ciborium::value::Value;
use serde::de::DeserializeOwned;

const ID: &[u8; 16] = b"0123456789abcdef";

fn corpus_body(payload: &[u8]) -> Value {
    let (_, consumed) = from_cbor_prefix::<Value>(payload).unwrap();
    from_cbor_bytes(&payload[consumed..]).unwrap()
}

fn field<'a>(value: &'a mut Value, name: &str) -> &'a mut Value {
    let (_, field_value) = value
        .as_map_mut()
        .unwrap()
        .iter_mut()
        .find(|(key, _)| key.as_text() == Some(name))
        .unwrap_or_else(|| panic!("missing {name}"));
    field_value
}

fn put(value: &mut Value, name: &str, entry: Value) {
    let fields = value.as_map_mut().unwrap();
    if let Some((_, value)) = fields
        .iter_mut()
        .find(|(key, _)| key.as_text() == Some(name))
    {
        *value = entry;
    } else {
        fields.push((Value::Text(name.into()), entry));
    }
}

fn assert_identifier_forms<T: DeserializeOwned>(fixture: &Value, read_id: impl Fn(T) -> [u8; 16]) {
    let encoded = to_cbor_bytes(fixture);
    let definite = [vec![0x50], ID.to_vec()].concat();
    let matches: Vec<_> = encoded
        .windows(definite.len())
        .enumerate()
        .filter_map(|(offset, bytes)| (bytes == definite).then_some(offset))
        .collect();
    let &[offset] = matches.as_slice() else {
        panic!("fixture must contain exactly one replacement point");
    };
    let mut chunked = vec![0x5f, 0x48];
    chunked.extend_from_slice(&ID[..8]);
    chunked.push(0x48);
    chunked.extend_from_slice(&ID[8..]);
    chunked.push(0xff);
    let integers = Value::Array(ID.iter().map(|&n| Value::Integer(n.into())).collect());
    for (name, replacement, accepted) in [
        ("definite", definite.clone(), true),
        ("chunked", chunked, true),
        ("short", [vec![0x4f], ID[..15].to_vec()].concat(), false),
        ("long", [vec![0x51], ID.to_vec(), vec![0]].concat(), false),
        ("text", [vec![0x70], ID.to_vec()].concat(), false),
        ("integer array", to_cbor_bytes(&integers), false),
        (
            "tagged",
            [vec![0xd9, 0x03, 0xe8], definite.clone()].concat(),
            false,
        ),
        (
            "self-described",
            [vec![0xd9, 0xd9, 0xf7], definite.clone()].concat(),
            false,
        ),
        (
            "short chunked",
            [vec![0x5f, 0x4f], ID[..15].to_vec(), vec![0xff]].concat(),
            false,
        ),
    ] {
        let body = [
            &encoded[..offset],
            &replacement,
            &encoded[offset + definite.len()..],
        ]
        .concat();
        let result = from_cbor_bytes::<T>(&body);
        if accepted {
            assert_eq!(
                &read_id(result.unwrap_or_else(|err| panic!("{name}: {err}"))),
                ID
            );
        } else {
            assert!(result.is_err(), "{name} identifier was accepted");
        }
    }
}

#[test]
fn merge_trail_identifiers_obey_the_byte_string_shape() {
    let mut value = corpus_body(include_bytes!(
        "../../../conformance/corpus/resp_entity_get.bin"
    ));
    put(
        &mut value,
        "resolved_from",
        Value::Array(vec![Value::Bytes(vec![0; 16]), Value::Bytes(ID.to_vec())]),
    );
    assert_identifier_forms(&value, |v: EntityGetResponse| v.resolved_from[1]);
}

#[test]
fn memory_list_entity_filter_obeys_the_byte_string_shape() {
    let mut value = corpus_body(include_bytes!(
        "../../../conformance/corpus/req_memory_list.bin"
    ));
    put(&mut value, "entity", Value::Bytes(ID.to_vec()));
    assert_identifier_forms(&value, |v: MemoryListRequest| v.entity.unwrap());
}

#[test]
fn recall_hop_path_identifier_obeys_the_byte_string_shape() {
    let mut value = corpus_body(include_bytes!(
        "../../../conformance/corpus/resp_recall_trace_space_reads.bin"
    ));
    let hop = field(field(field(&mut value, "trace"), "occurrence"), "hop");
    let path = [
        ("seed", Value::Integer(1.into())),
        ("r1", Value::Null),
        ("entity", Value::Bytes(ID.to_vec())),
        ("r2", Value::Null),
        ("target", Value::Integer(2.into())),
        ("path_score", Value::Float(0.5)),
        ("depth", Value::Integer(2.into())),
        ("admitted", Value::Bool(true)),
    ];
    put(
        hop,
        "paths",
        Value::Array(vec![Value::Map(
            path.into_iter()
                .map(|(k, v)| (Value::Text(k.into()), v))
                .collect(),
        )]),
    );
    assert_identifier_forms(&value, |v: RecallResponseFrame| {
        v.trace.unwrap().occurrence.hop.paths[0].entity
    });
}

#[test]
fn recall_space_read_identifier_obeys_the_byte_string_shape() {
    let mut value = corpus_body(include_bytes!(
        "../../../conformance/corpus/resp_recall_trace_space_reads.bin"
    ));
    let spaces = field(field(&mut value, "trace"), "space_reads")
        .as_array_mut()
        .unwrap();
    put(&mut spaces[0], "space", Value::Bytes(ID.to_vec()));
    assert_identifier_forms(&value, |v: RecallResponseFrame| {
        v.trace.unwrap().space_reads[0].space
    });
}

fn evidence_ids(evidence: EvidenceRefWire) -> Vec<[u8; 16]> {
    let EvidenceRefWire::Inline(ids) = evidence;
    ids
}

#[test]
fn statement_and_relation_evidence_accept_only_byte_string_ids_and_allow_an_empty_list() {
    let mut statement = corpus_body(include_bytes!(
        "../../../conformance/corpus/req_statement_create.bin"
    ));
    let mut relation = corpus_body(include_bytes!(
        "../../../conformance/corpus/req_relation_create.bin"
    ));
    for raw in [&mut statement, &mut relation] {
        put(
            field(raw, "evidence"),
            "Inline",
            Value::Array(vec![Value::Bytes(vec![0; 16]), Value::Bytes(ID.to_vec())]),
        );
    }
    assert_identifier_forms(&statement, |v: StatementCreateRequest| {
        evidence_ids(v.evidence)[1]
    });
    assert_identifier_forms(&relation, |v: RelationCreateRequest| {
        evidence_ids(v.evidence)[1]
    });

    for raw in [&mut statement, &mut relation] {
        put(field(raw, "evidence"), "Inline", Value::Array(vec![]));
    }
    assert_eq!(
        evidence_ids(
            from_cbor_bytes::<StatementCreateRequest>(&to_cbor_bytes(&statement))
                .unwrap()
                .evidence
        ),
        Vec::<[u8; 16]>::new()
    );
    assert_eq!(
        evidence_ids(
            from_cbor_bytes::<RelationCreateRequest>(&to_cbor_bytes(&relation))
                .unwrap()
                .evidence
        ),
        Vec::<[u8; 16]>::new()
    );
}
