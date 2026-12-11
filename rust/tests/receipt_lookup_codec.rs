//! Receipt lookup responses and their identifier and stage codecs.

use brain_db_sdk::wire::cbor::{from_cbor_bytes, to_cbor_bytes};
use brain_db_sdk::wire::envelope::{
    ProviderUsage, Receipt, ReceiptOutcome, SchemaDecl, ServerRequestId,
};
use brain_db_sdk::wire::types::ReceiptLookupResponse;
use ciborium::value::Value;

const REQUEST_ID: ServerRequestId = ServerRequestId(0x0123_4567_89ab_cdef_0123_4567_89ab_cdef);
const REQUEST_ID_HEX: &str = "0123456789abcdef0123456789abcdef";

fn found() -> ReceiptLookupResponse {
    ReceiptLookupResponse::Found {
        receipt: Box::new(Receipt {
            op: 1,
            namespace: Some([1; 16]),
            space: Some([2; 16]),
            server_request_id: REQUEST_ID,
            replayed: true,
            stages_us: [(0, 10), (5, 20), (11, 30)].into(),
            total_us: 250,
            memories_read: Some(1),
            memories_written: Some(2),
            rows_scanned: Some(3),
            bytes_read: Some(4),
            bytes_written: Some(5),
            provider_calls: Some(1),
            embed_tokens: Some(6),
            cache_hits: Some(0),
            cache_misses: Some(1),
            provider_usage: vec![ProviderUsage {
                model: "test-model".into(),
                calls: 1,
                prompt_tokens: Some(7),
                completion_tokens: Some(8),
            }],
            schema_version: Some(9),
            schema_decl: Some(SchemaDecl { kind: 1, id: 10 }),
            outcome: ReceiptOutcome::Ok,
        }),
    }
}

#[test]
fn populated_found_round_trips_in_cbor_and_json() {
    let expected = found();
    assert_eq!(
        from_cbor_bytes::<ReceiptLookupResponse>(&to_cbor_bytes(&expected)).unwrap(),
        expected
    );
    let json = serde_json::to_string(&expected).unwrap();
    assert_eq!(
        serde_json::from_str::<ReceiptLookupResponse>(&json).unwrap(),
        expected
    );
}

#[test]
fn receipt_lookup_without_receipt_round_trips_in_cbor() {
    for expected in [
        ReceiptLookupResponse::NotFound,
        ReceiptLookupResponse::InFlight,
    ] {
        assert_eq!(
            from_cbor_bytes::<ReceiptLookupResponse>(&to_cbor_bytes(&expected)).unwrap(),
            expected
        );
    }
}

#[test]
fn bare_request_id_round_trips_in_cbor_and_json() {
    let cbor = to_cbor_bytes(&REQUEST_ID);
    assert_eq!(cbor[0], 0x50);
    assert_eq!(&cbor[1..], &REQUEST_ID.0.to_be_bytes());
    assert_eq!(
        from_cbor_bytes::<ServerRequestId>(&cbor).unwrap(),
        REQUEST_ID
    );

    let json = serde_json::to_string(&REQUEST_ID).unwrap();
    assert_eq!(json, format!("\"{REQUEST_ID_HEX}\""));
    assert_eq!(
        serde_json::from_str::<ServerRequestId>(&json).unwrap(),
        REQUEST_ID
    );
}

fn found_with_cbor_field(field: &str, value: Value) -> Vec<u8> {
    let Value::Map(mut response) = from_cbor_bytes(&to_cbor_bytes(&found())).unwrap() else {
        panic!("expected a response map");
    };
    let (_, Value::Map(receipt)) = response
        .iter_mut()
        .find(|(key, _)| key.as_text() == Some("receipt"))
        .unwrap()
    else {
        panic!("expected a receipt map");
    };
    receipt
        .iter_mut()
        .find(|(key, _)| key.as_text() == Some(field))
        .unwrap()
        .1 = value;
    to_cbor_bytes(&Value::Map(response))
}

#[test]
fn rejects_malformed_hex_in_bare_and_nested_json_ids() {
    for id in [
        REQUEST_ID_HEX.to_uppercase(),
        REQUEST_ID_HEX[..31].into(),
        "g".repeat(32),
    ] {
        let bare = serde_json::to_string(&id).unwrap();
        let mut nested = serde_json::to_value(found()).unwrap();
        nested["receipt"]["server_request_id"] = id.into();
        for error in [
            serde_json::from_str::<ServerRequestId>(&bare).unwrap_err(),
            serde_json::from_value::<ReceiptLookupResponse>(nested).unwrap_err(),
        ] {
            assert!(
                error
                    .to_string()
                    .contains("expected a 32-character lowercase request id"),
                "{error}"
            );
        }
    }
}

#[test]
fn rejects_invalid_cbor_request_id_lengths() {
    for length in [15, 17] {
        let id = Value::Bytes(vec![0; length]);
        for error in [
            from_cbor_bytes::<ServerRequestId>(&to_cbor_bytes(&id)).unwrap_err(),
            from_cbor_bytes::<ReceiptLookupResponse>(&found_with_cbor_field(
                "server_request_id",
                id,
            ))
            .unwrap_err(),
        ] {
            assert!(
                error
                    .to_string()
                    .contains(&format!("invalid length {length}")),
                "{error}"
            );
        }
    }
}

#[test]
fn rejects_invalid_cbor_uuid_lengths() {
    for field in ["namespace", "space"] {
        let cbor = found_with_cbor_field(field, Value::Bytes(vec![0; 15]));
        let error = from_cbor_bytes::<ReceiptLookupResponse>(&cbor).unwrap_err();
        assert!(
            error.to_string().contains("invalid length 15"),
            "{field}: {error}"
        );
    }
}

#[test]
fn rejects_noncanonical_json_uuids() {
    let mut json = serde_json::to_value(found()).unwrap();
    json["receipt"]["namespace"] = "ABCDEFAB-CDEF-ABCD-EFAB-CDEFABCDEFAB".into();
    let error = serde_json::from_value::<ReceiptLookupResponse>(json).unwrap_err();
    assert!(
        error
            .to_string()
            .contains("expected a lowercase hyphenated UUID"),
        "{error}"
    );
}

#[test]
fn rejects_unknown_json_stage_name() {
    let mut json = serde_json::to_value(found()).unwrap();
    json["receipt"]["stages_us"] = serde_json::json!({"unknown": 10});
    let error = serde_json::from_value::<ReceiptLookupResponse>(json).unwrap_err();
    assert!(
        error.to_string().contains("unknown receipt stage"),
        "{error}"
    );
}

#[test]
fn rejects_cbor_stage_code_outside_u8() {
    let stages = Value::Map(vec![(256u16.into(), 10u8.into())]);
    let cbor = found_with_cbor_field("stages_us", stages);
    let error = from_cbor_bytes::<ReceiptLookupResponse>(&cbor).unwrap_err();
    assert!(error.to_string().contains("integer `256`"), "{error}");
}
