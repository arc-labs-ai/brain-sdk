//! TXN_BEGIN, TXN_COMMIT and TXN_ABORT use the same closed selector map.

use brain_db_sdk::wire::cbor::{from_cbor_bytes, to_cbor_bytes};
use brain_db_sdk::wire::types::{ActAs, TxnAbortRequest, TxnBeginRequest, TxnCommitRequest};
use ciborium::value::Value;
use serde::{de::DeserializeOwned, Serialize};

const ID: [u8; 16] = *b"0123456789abcdef";

fn map(entries: &[(&str, Value)]) -> Value {
    Value::Map(
        entries
            .iter()
            .map(|(name, value)| (Value::Text((*name).into()), value.clone()))
            .collect(),
    )
}

fn selector_fields() -> [(&'static str, Value); 2] {
    [
        ("namespace", Value::Text("team".into())),
        ("space", Value::Text(String::new())),
    ]
}

fn check<T: DeserializeOwned + Serialize>(
    base: &[(&str, Value)],
    make: impl Fn(Option<ActAs>) -> T,
    select: impl Fn(T) -> Option<ActAs>,
) {
    let minimal = ActAs {
        namespace: "team".into(),
        space: String::new(),
        subject: String::new(),
        grant: 0,
    };
    let full = ActAs {
        space: "team:notes".into(),
        subject: "member".into(),
        grant: 6,
        ..minimal.clone()
    };
    let defaults = selector_fields();
    let full_fields = [
        ("namespace", Value::Text("team".into())),
        ("space", Value::Text("team:notes".into())),
        ("subject", Value::Text("member".into())),
        ("grant", Value::Integer(6.into())),
    ];
    let base_wire = to_cbor_bytes(&map(base));
    assert_eq!(to_cbor_bytes(&make(None)), base_wire);
    assert_eq!(select(from_cbor_bytes(&base_wire).unwrap()), None);
    for (input, expected) in [
        (None, Value::Null),
        (Some(minimal), map(&defaults)),
        (Some(full), map(&full_fields)),
    ] {
        let wire = to_cbor_bytes(&map(&[base, &[("act_as", expected)]].concat()));
        if input.is_some() {
            assert_eq!(to_cbor_bytes(&make(input.clone())), wire);
        }
        assert_eq!(select(from_cbor_bytes(&wire).unwrap()), input);
    }

    for invalid in [
        ("selector", Value::Null),
        ("act_as", map(&defaults[..1])),
        (
            "act_as",
            map(&[&defaults[..], &[("space_id", Value::Bytes(ID.to_vec()))]].concat()),
        ),
        (
            "act_as",
            map(&[
                ("namespace", defaults[0].1.clone()),
                ("space", Value::Bytes(ID.to_vec())),
            ]),
        ),
        (
            "act_as",
            map(&[
                &defaults[..],
                &[("grant", Value::Integer((1u64 << 32).into()))],
            ]
            .concat()),
        ),
        (
            "act_as",
            Value::Array(vec![
                Value::Text("team".into()),
                Value::Text("notes".into()),
            ]),
        ),
    ] {
        let wire = to_cbor_bytes(&map(&[base, &[invalid]].concat()));
        assert!(from_cbor_bytes::<T>(&wire).is_err(), "accepted {wire:?}");
    }
}

#[test]
fn transactions_use_the_same_optional_identity_selector_and_reject_other_shapes() {
    let base = [("txn_id", Value::Bytes(ID.to_vec()))];
    check(
        &[&base[..], &[("timeout_seconds", Value::Integer(7.into()))]].concat(),
        |act_as| TxnBeginRequest {
            txn_id: ID,
            timeout_seconds: 7,
            act_as,
        },
        |v| v.act_as,
    );
    check(
        &base,
        |act_as| TxnCommitRequest { txn_id: ID, act_as },
        |v| v.act_as,
    );
    check(
        &base,
        |act_as| TxnAbortRequest { txn_id: ID, act_as },
        |v| v.act_as,
    );
}
