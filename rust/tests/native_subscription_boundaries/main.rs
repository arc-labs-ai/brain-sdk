//! Native change-feed notices preserve the cursor and loss count.

use brain_db_sdk::wire::cbor::{from_cbor_bytes, to_cbor_bytes};
use brain_db_sdk::wire::types::{SubscriptionEvent, SubscriptionJournalEvent};
use ciborium::value::Value;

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

fn omit(value: &mut Value, name: &str) {
    value
        .as_map_mut()
        .unwrap()
        .retain(|(key, _)| key.as_text() != Some(name));
}

fn live_notice() -> Value {
    from_cbor_bytes(include_bytes!(
        "../../../conformance/corpus/resp_memory_live_lagged_event.bin"
    ))
    .unwrap()
}

#[test]
fn native_live_loss_preserves_unsigned_counts_and_the_reached_cursor() {
    for missed in [0, u64::MAX] {
        let mut value = live_notice();
        let data = field(field(&mut value, "journal"), "data");
        let cursor = field(data, "cursor").clone();
        put(data, "missed", Value::Integer(missed.into()));
        put(data, "extra", Value::Array(vec![]));
        let event: SubscriptionEvent = from_cbor_bytes(&to_cbor_bytes(&value)).unwrap();
        assert!(event.memory_id.is_none());
        let Some(SubscriptionJournalEvent::LiveLagged(notice)) = event.journal.as_deref() else {
            panic!("expected live loss");
        };
        assert_eq!(notice.missed, missed);
        assert_eq!(to_cbor_bytes(&notice.cursor), to_cbor_bytes(&cursor));
    }
}

#[test]
fn native_live_loss_refuses_a_missing_null_negative_or_oversized_count() {
    for invalid in [
        None,
        Some(Value::Null),
        Some(Value::Integer((-1).into())),
        Some(Value::Tag(
            2,
            Box::new(Value::Bytes(vec![1, 0, 0, 0, 0, 0, 0, 0, 0])),
        )),
    ] {
        let mut value = live_notice();
        let data = field(field(&mut value, "journal"), "data");
        if let Some(bad) = invalid {
            put(data, "missed", bad);
        } else {
            omit(data, "missed");
        }
        assert!(from_cbor_bytes::<SubscriptionEvent>(&to_cbor_bytes(&value)).is_err());
    }
}

#[test]
fn the_stage_completed_event_discriminant_is_reserved() {
    let mut raw = live_notice();
    omit(&mut raw, "journal");
    put(&mut raw, "event_type", Value::Integer(27.into()));
    put(&mut raw, "stage_kind", Value::Integer(0.into()));
    assert!(from_cbor_bytes::<SubscriptionEvent>(&to_cbor_bytes(&raw)).is_err());
}

#[test]
fn native_live_loss_refuses_unknown_cursor_fields() {
    let mut value = live_notice();
    let cursor = field(field(field(&mut value, "journal"), "data"), "cursor");
    put(cursor, "extra", Value::Null);
    assert!(from_cbor_bytes::<SubscriptionEvent>(&to_cbor_bytes(&value)).is_err());
}
