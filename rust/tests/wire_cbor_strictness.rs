//! Native CBOR strictness: the decoder refuses a map holding a key twice and
//! a whole-number float where the wire declares an integer, matching what
//! the engine's decoder refuses.

use brain_db_sdk::wire::cbor::{from_cbor_bytes, from_cbor_prefix, to_cbor_bytes, CborError};
use brain_db_sdk::wire::types::ServerPingResponse;
use brain_db_sdk::ResponseEnvelope;
use ciborium::value::Value;

fn encode(value: &Value) -> Vec<u8> {
    let mut out = Vec::new();
    ciborium::into_writer(value, &mut out).expect("encode test value");
    out
}

fn text(s: &str) -> Value {
    Value::Text(s.into())
}

fn int(n: u64) -> Value {
    Value::Integer(n.into())
}

fn ping_map(entries: Vec<(Value, Value)>) -> Vec<u8> {
    encode(&Value::Map(entries))
}

/// A response envelope as the engine sends it, as a generic CBOR value.
fn envelope_value(outcome: &serde_json::Value) -> Value {
    let id = format!("{:032x}", 7);
    let envelope: ResponseEnvelope = serde_json::from_value(serde_json::json!({
        "server_request_id": id,
        "receipt": {
            "op": 1,
            "server_request_id": id,
            "replayed": false,
            "stages_us": {"queue": 5},
            "total_us": 9,
            "outcome": outcome
        }
    }))
    .expect("fixture envelope");
    ciborium::from_reader(to_cbor_bytes(&envelope).as_slice()).expect("generic decode")
}

fn entry<'v>(map: &'v mut Value, key: &str) -> &'v mut Value {
    let Value::Map(entries) = map else {
        panic!("not a map")
    };
    entries
        .iter_mut()
        .find(|(k, _)| k.as_text() == Some(key))
        .map_or_else(|| panic!("no {key}"), |(_, v)| v)
}

#[test]
fn a_struct_field_sent_twice_is_refused_as_a_duplicate_key() {
    let bytes = ping_map(vec![
        (text("server_timestamp_unix_nanos"), int(1)),
        (text("server_timestamp_unix_nanos"), int(2)),
    ]);
    assert!(matches!(
        from_cbor_bytes::<ServerPingResponse>(&bytes),
        Err(CborError::DuplicateKey)
    ));
}

#[test]
fn an_unknown_key_sent_twice_is_refused() {
    let bytes = ping_map(vec![
        (text("server_timestamp_unix_nanos"), int(1)),
        (text("future"), int(1)),
        (text("future"), int(2)),
    ]);
    assert!(matches!(
        from_cbor_bytes::<ServerPingResponse>(&bytes),
        Err(CborError::DuplicateKey)
    ));
}

#[test]
fn a_receipt_stage_sent_twice_is_refused() {
    let mut envelope = envelope_value(&serde_json::json!({"kind": "ok"}));
    let receipt = entry(&mut envelope, "receipt");
    let Value::Map(stages) = entry(receipt, "stages_us") else {
        panic!("stages_us is not a map")
    };
    stages.push((int(0), int(6)));
    let bytes = encode(&envelope);
    assert!(matches!(
        ResponseEnvelope::decode_prefix(&bytes),
        Err(CborError::DuplicateKey)
    ));
}

#[test]
fn a_duplicate_deep_inside_arrays_and_tags_is_refused() {
    let inner = Value::Map(vec![(text("k"), int(1)), (text("k"), int(2))]);
    let value = Value::Array(vec![int(0), Value::Tag(40, Box::new(inner))]);
    assert!(matches!(
        from_cbor_bytes::<Value>(&encode(&value)),
        Err(CborError::DuplicateKey)
    ));
}

#[test]
fn keys_compare_by_value_not_by_encoding() {
    // {1: 0, 1 (two-byte head): 0}
    let wide_integer = [0xA2, 0x01, 0x00, 0x18, 0x01, 0x00];
    // {"ab": 0, (_ "a" "b"): 0}
    let chunked_text = [
        0xA2, 0x62, b'a', b'b', 0x00, 0x7F, 0x61, b'a', 0x61, b'b', 0xFF, 0x00,
    ];
    // indefinite map {"a": 0, "a": 0}
    let indefinite_map = [0xBF, 0x61, b'a', 0x00, 0x61, b'a', 0x00, 0xFF];
    for bytes in [&wide_integer[..], &chunked_text[..], &indefinite_map[..]] {
        assert!(
            matches!(
                from_cbor_bytes::<Value>(bytes),
                Err(CborError::DuplicateKey)
            ),
            "{bytes:02x?}"
        );
    }
}

#[test]
fn distinct_keys_are_accepted() {
    // An integer key and a whole-number float key are different keys.
    let integer_and_float = Value::Map(vec![(int(1), int(0)), (Value::Float(1.0), int(0))]);
    let text_and_bytes = Value::Map(vec![
        (text("a"), int(0)),
        (Value::Bytes(b"a".to_vec()), int(0)),
    ]);
    // The same key in two sibling maps is not a duplicate.
    let siblings = Value::Array(vec![
        Value::Map(vec![(text("k"), int(1))]),
        Value::Map(vec![(text("k"), int(1))]),
    ]);
    for value in [integer_and_float, text_and_bytes, siblings] {
        assert!(from_cbor_bytes::<Value>(&encode(&value)).is_ok());
    }
}

#[test]
fn the_raw_vector_section_after_a_prefix_is_not_scanned() {
    let mut payload = ping_map(vec![(text("server_timestamp_unix_nanos"), int(1))]);
    let cbor_len = payload.len();
    // Bytes that would read as {1: 0, 1: 0}.
    payload.extend_from_slice(&[0xA2, 0x01, 0x00, 0x01, 0x00, 0x00, 0x00, 0x00]);
    let (ping, consumed) = from_cbor_prefix::<ServerPingResponse>(&payload).expect("prefix");
    assert_eq!(ping.server_timestamp_unix_nanos, 1);
    assert_eq!(consumed, cbor_len);

    let mut duplicated = ping_map(vec![
        (text("server_timestamp_unix_nanos"), int(1)),
        (text("server_timestamp_unix_nanos"), int(1)),
    ]);
    duplicated.extend_from_slice(&[0; 4]);
    assert!(matches!(
        from_cbor_prefix::<ServerPingResponse>(&duplicated),
        Err(CborError::DuplicateKey)
    ));
}

#[test]
fn a_whole_number_float_is_refused_for_an_integer_field() {
    let key = [
        0xA1, 0x78, 0x1B, // map(1), text(27)
    ]
    .into_iter()
    .chain(*b"server_timestamp_unix_nanos")
    .collect::<Vec<u8>>();
    let floats: [&[u8]; 3] = [
        &[0xF9, 0x3C, 0x00],                                     // f16 1.0
        &[0xFA, 0x3F, 0x80, 0x00, 0x00],                         // f32 1.0
        &[0xFB, 0x3F, 0xF0, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00], // f64 1.0
    ];
    let mut integer = key.clone();
    integer.push(0x01);
    assert_eq!(
        from_cbor_bytes::<ServerPingResponse>(&integer)
            .expect("integer")
            .server_timestamp_unix_nanos,
        1
    );
    for float in floats {
        let mut bytes = key.clone();
        bytes.extend_from_slice(float);
        assert!(
            matches!(
                from_cbor_bytes::<ServerPingResponse>(&bytes),
                Err(CborError::Decode(_))
            ),
            "{float:02x?}"
        );
    }
}

#[test]
fn a_whole_number_float_is_refused_in_a_receipt_and_a_tagged_outcome() {
    let mut envelope = envelope_value(&serde_json::json!({"kind": "ok"}));
    *entry(entry(&mut envelope, "receipt"), "total_us") = Value::Float(9.0);
    assert!(matches!(
        ResponseEnvelope::decode_prefix(&encode(&envelope)),
        Err(CborError::Decode(_))
    ));

    let refused = serde_json::json!({"kind": "refused", "code": 64});
    let accepted = envelope_value(&refused);
    assert!(ResponseEnvelope::decode_prefix(&encode(&accepted)).is_ok());
    let mut envelope = accepted;
    *entry(entry(entry(&mut envelope, "receipt"), "outcome"), "code") = Value::Float(64.0);
    assert!(matches!(
        ResponseEnvelope::decode_prefix(&encode(&envelope)),
        Err(CborError::Decode(_))
    ));
}

#[test]
fn a_duplicate_inside_an_ignored_unknown_value_is_refused() {
    let ignored = Value::Map(vec![(text("k"), int(1)), (text("k"), int(2))]);
    let bytes = ping_map(vec![
        (text("server_timestamp_unix_nanos"), int(1)),
        (text("future"), Value::Array(vec![ignored])),
    ]);
    assert!(matches!(
        from_cbor_bytes::<ServerPingResponse>(&bytes),
        Err(CborError::DuplicateKey)
    ));
}

#[test]
fn a_duplicate_in_a_large_map_is_refused() {
    let mut entries: Vec<(Value, Value)> = (0..100).map(|n| (int(n), int(0))).collect();
    assert!(from_cbor_bytes::<Value>(&encode(&Value::Map(entries.clone()))).is_ok());
    entries.push((int(3), int(1)));
    assert!(matches!(
        from_cbor_bytes::<Value>(&encode(&Value::Map(entries))),
        Err(CborError::DuplicateKey)
    ));
}

#[test]
fn compound_keys_compare_by_their_items() {
    let key = |items: &[u64]| Value::Array(items.iter().map(|n| int(*n)).collect());
    let same = Value::Map(vec![(key(&[1, 2]), int(0)), (key(&[1, 2]), int(0))]);
    assert!(matches!(
        from_cbor_bytes::<Value>(&encode(&same)),
        Err(CborError::DuplicateKey)
    ));
    let different = Value::Map(vec![(key(&[1, 2]), int(0)), (key(&[1]), int(0))]);
    assert!(from_cbor_bytes::<Value>(&encode(&different)).is_ok());
}

#[test]
fn deeply_nested_maps_decode_and_are_checked_at_the_deepest_level() {
    let nest = |innermost: Value| {
        (0..200).fold(innermost, |inner, _| Value::Map(vec![(text("a"), inner)]))
    };
    assert!(from_cbor_bytes::<Value>(&encode(&nest(int(0)))).is_ok());
    let duplicate = Value::Map(vec![(text("k"), int(1)), (text("k"), int(2))]);
    assert!(matches!(
        from_cbor_bytes::<Value>(&encode(&nest(duplicate))),
        Err(CborError::DuplicateKey)
    ));
}

fn ping_with_unknown(keys: &[Value]) -> Vec<u8> {
    let mut entries = vec![(text("server_timestamp_unix_nanos"), int(1))];
    entries.extend(keys.iter().map(|key| (key.clone(), int(0))));
    ping_map(entries)
}

#[test]
fn a_long_unknown_key_sent_twice_is_refused() {
    let word = text("a_future_field_longer_than_one_word");
    let page = text(&"k".repeat(300));
    for key in [word, page] {
        assert!(matches!(
            from_cbor_bytes::<ServerPingResponse>(&ping_with_unknown(&[key.clone(), key])),
            Err(CborError::DuplicateKey)
        ));
    }
    let distinct = [
        text("a_future_field_longer_than_one_word"),
        text("a_future_field_longer_than_one_wore"),
        Value::Bytes(b"a_future_field_longer_than_one_word".to_vec()),
    ];
    assert!(from_cbor_bytes::<ServerPingResponse>(&ping_with_unknown(&distinct)).is_ok());
}

#[test]
fn an_unknown_key_repeated_among_many_unknown_keys_is_refused() {
    let mut keys: Vec<Value> = (0..40).map(|n| text(&format!("future_{n}"))).collect();
    assert!(from_cbor_bytes::<ServerPingResponse>(&ping_with_unknown(&keys)).is_ok());
    keys.push(text("future_3"));
    assert!(matches!(
        from_cbor_bytes::<ServerPingResponse>(&ping_with_unknown(&keys)),
        Err(CborError::DuplicateKey)
    ));
}

#[test]
fn a_duplicate_in_an_indefinite_length_struct_map_is_refused() {
    let field = b"server_timestamp_unix_nanos";
    let mut bytes = vec![0xBF, 0x78, 0x1B];
    bytes.extend_from_slice(field);
    bytes.push(0x01);
    let unknown = [0x66, b'f', b'u', b't', b'u', b'r', b'e', 0x00];
    bytes.extend_from_slice(&unknown);
    let mut once = bytes.clone();
    once.push(0xFF);
    assert_eq!(
        from_cbor_bytes::<ServerPingResponse>(&once)
            .expect("indefinite map")
            .server_timestamp_unix_nanos,
        1
    );
    bytes.extend_from_slice(&unknown);
    bytes.push(0xFF);
    assert!(matches!(
        from_cbor_bytes::<ServerPingResponse>(&bytes),
        Err(CborError::DuplicateKey)
    ));
}

/// A 14-byte byte-string key; for every `i` the canonical key encoding
/// (marker 8, length 14, payload) has the same fingerprint under the
/// decoder's key hash, so the keys differ only in their bytes.
fn fingerprint_colliding_key(i: u64) -> Value {
    const MULTIPLIER: u64 = 0x517c_c1b7_2722_0a95;
    let step = |hash: u64, word: u64| (hash.rotate_left(5) ^ word).wrapping_mul(MULTIPLIER);
    let mut first = [0u8; 8];
    first[0] = 8;
    first[1] = 14;
    first[2..].copy_from_slice(&i.to_le_bytes()[..6]);
    let second = 0x1234_5678_9abc_def0 ^ step(16, u64::from_le_bytes(first)).rotate_left(5);
    let mut payload = first[2..].to_vec();
    payload.extend_from_slice(&second.to_le_bytes());
    Value::Bytes(payload)
}

const LARGE_MAP: u64 = 40_000;

/// Decodes `entries` as a generic value and returns whether the decode was
/// refused as a duplicate key, failing if it took longer than a decode
/// linear in the key count can take.
fn refused_in_bounded_time(entries: Vec<(Value, Value)>) -> bool {
    let bytes = encode(&Value::Map(entries));
    let started = std::time::Instant::now();
    let outcome = from_cbor_bytes::<Value>(&bytes);
    let elapsed = started.elapsed();
    assert!(
        elapsed < std::time::Duration::from_secs(2),
        "decode of a {LARGE_MAP}-key map took {elapsed:?}"
    );
    match outcome {
        Ok(_) => false,
        Err(CborError::DuplicateKey) => true,
        Err(other) => panic!("unexpected decode error: {other:?}"),
    }
}

#[test]
fn a_large_map_of_long_keys_sharing_a_fingerprint_is_checked_by_their_bytes() {
    let mut entries: Vec<(Value, Value)> = (0..LARGE_MAP)
        .map(|i| (fingerprint_colliding_key(i), int(0)))
        .collect();
    assert!(!refused_in_bounded_time(entries.clone()));
    entries.push((fingerprint_colliding_key(LARGE_MAP / 2), int(1)));
    assert!(refused_in_bounded_time(entries));
}

#[test]
fn a_long_key_repeated_through_a_large_map_is_refused() {
    let mut entries: Vec<(Value, Value)> = (0..LINEAR_KEYS).map(|n| (int(n), int(0))).collect();
    let long = text("a_long_key_that_is_longer_than_one_word");
    entries.extend((LINEAR_KEYS..LARGE_MAP).map(|_| (long.clone(), int(0))));
    assert!(refused_in_bounded_time(entries));
}

/// More keys than the decoder compares one by one as they arrive.
const LINEAR_KEYS: u64 = 33;

#[test]
fn a_large_map_of_distinct_long_keys_is_accepted() {
    let entries: Vec<(Value, Value)> = (0..LARGE_MAP)
        .map(|i| (text(&format!("a_distinct_long_key_{i:08}")), int(0)))
        .collect();
    assert!(!refused_in_bounded_time(entries));
}

fn id_body(field: &str, id: Value) -> Vec<u8> {
    encode(&Value::Map(vec![
        (text("txn_id"), id),
        (text(field), int(5)),
    ]))
}

#[test]
fn a_16_byte_id_is_a_16_byte_byte_string_only() {
    use brain_db_sdk::wire::types::TxnBeginRequest;

    let valid = id_body("timeout_seconds", Value::Bytes(vec![1; 16]));
    let request: TxnBeginRequest = from_cbor_bytes(&valid).expect("a 16-byte id decodes");
    assert_eq!(request.txn_id, [1; 16]);
    for (case, id) in [
        ("an array of 16 integers", Value::Array(vec![int(1); 16])),
        ("a 15-byte string", Value::Bytes(vec![1; 15])),
        ("a 17-byte string", Value::Bytes(vec![1; 17])),
        ("a text string", text("0123456789abcdef")),
    ] {
        assert!(
            from_cbor_bytes::<TxnBeginRequest>(&id_body("timeout_seconds", id)).is_err(),
            "txn_id decoded from {case}"
        );
    }
}

#[test]
fn listed_and_optional_ids_are_byte_strings_only() {
    use brain_db_sdk::wire::types::{EvidenceRefWire, SubscriptionFilter};

    let evidence = |id: Value| encode(&Value::Map(vec![(text("Inline"), Value::Array(vec![id]))]));
    assert_eq!(
        from_cbor_bytes::<EvidenceRefWire>(&evidence(Value::Bytes(vec![2; 16]))).unwrap(),
        EvidenceRefWire::Inline(vec![[2; 16]])
    );
    assert!(from_cbor_bytes::<EvidenceRefWire>(&evidence(Value::Array(vec![int(2); 16]))).is_err());

    let filter = |spaces: Value| {
        encode(&Value::Map(vec![
            (text("session_filter"), Value::Null),
            (text("kinds"), Value::Null),
            (text("similar_to"), Value::Null),
            (text("spaces"), spaces),
            (text("memory_ids"), Value::Null),
        ]))
    };
    let decoded: SubscriptionFilter =
        from_cbor_bytes(&filter(Value::Array(vec![Value::Bytes(vec![3; 16])]))).unwrap();
    assert_eq!(decoded.spaces, Some(vec![[3; 16]]));
    let integer_id = Value::Array(vec![int(3); 16]);
    assert!(
        from_cbor_bytes::<SubscriptionFilter>(&filter(Value::Array(vec![integer_id]))).is_err()
    );
}

#[test]
fn an_optional_id_is_null_or_a_16_byte_byte_string() {
    use brain_db_sdk::wire::types::ForgetRequest;

    let request = ForgetRequest {
        memory_id: 7,
        mode: brain_db_sdk::wire::types::ForgetMode::Soft,
        txn_id: Some([4; 16]),
        act_as: None,
    };
    let mut raw: Value = ciborium::from_reader(to_cbor_bytes(&request).as_slice()).unwrap();
    assert_eq!(
        from_cbor_bytes::<ForgetRequest>(&encode(&raw)).unwrap(),
        request
    );
    *entry(&mut raw, "txn_id") = Value::Array(vec![int(4); 16]);
    assert!(from_cbor_bytes::<ForgetRequest>(&encode(&raw)).is_err());
    *entry(&mut raw, "txn_id") = Value::Null;
    assert_eq!(
        from_cbor_bytes::<ForgetRequest>(&encode(&raw))
            .unwrap()
            .txn_id,
        None
    );
}

#[test]
fn the_json_projection_of_an_id_reads_back() {
    use brain_db_sdk::wire::types::{EvidenceRefWire, TxnBeginRequest};

    let request = TxnBeginRequest {
        txn_id: [5; 16],
        timeout_seconds: 9,
        act_as: None,
    };
    let json = serde_json::to_value(&request).unwrap();
    assert_eq!(json["txn_id"], serde_json::json!(vec![5u8; 16]));
    assert_eq!(
        serde_json::from_value::<TxnBeginRequest>(json).unwrap(),
        request
    );

    let evidence = EvidenceRefWire::Inline(vec![[6; 16]]);
    let json = serde_json::to_value(&evidence).unwrap();
    assert_eq!(
        serde_json::from_value::<EvidenceRefWire>(json).unwrap(),
        evidence
    );
    assert!(serde_json::from_value::<TxnBeginRequest>(
        serde_json::json!({"txn_id": vec![5u8; 15], "timeout_seconds": 9})
    )
    .is_err());
}

#[test]
fn a_hop_path_and_a_list_filter_carry_their_ids_as_16_byte_byte_strings_only() {
    use brain_db_sdk::wire::types::{
        MemoryListDirWire, MemoryListRequest, MemoryListSortWire, MemoryListStateWire,
        RecallTraceHopPath,
    };

    let path = RecallTraceHopPath {
        seed: 1,
        r1: Some([7; 16]),
        entity: [8; 16],
        r2: None,
        target: 2,
        path_score: 0.5,
        depth: 2,
        admitted: true,
    };
    let mut raw: Value = ciborium::from_reader(to_cbor_bytes(&path).as_slice()).unwrap();
    assert_eq!(*entry(&mut raw, "r1"), Value::Bytes(vec![7; 16]));
    assert_eq!(*entry(&mut raw, "entity"), Value::Bytes(vec![8; 16]));
    assert_eq!(
        from_cbor_bytes::<RecallTraceHopPath>(&encode(&raw)).unwrap(),
        path
    );
    for (key, refused) in [
        ("r1", Value::Array(vec![int(7); 16])),
        ("r2", Value::Array(vec![int(7); 16])),
        ("entity", Value::Array(vec![int(8); 16])),
        ("entity", Value::Bytes(vec![8; 15])),
    ] {
        let mut mutated = raw.clone();
        *entry(&mut mutated, key) = refused;
        assert!(
            from_cbor_bytes::<RecallTraceHopPath>(&encode(&mutated)).is_err(),
            "hop path {key} decoded from a value that is not a 16-byte byte string"
        );
    }

    let request = MemoryListRequest {
        sort: MemoryListSortWire::Created,
        dir: MemoryListDirWire::Desc,
        limit: 50,
        cursor: Vec::new(),
        kinds: Vec::new(),
        q: None,
        state: MemoryListStateWire::default(),
        pipeline: None,
        speaker: None,
        entity: Some([9; 16]),
        session: None,
        ids: Vec::new(),
        ingested_from: None,
        ingested_to: None,
        act_as: None,
    };
    let mut raw: Value = ciborium::from_reader(to_cbor_bytes(&request).as_slice()).unwrap();
    assert_eq!(*entry(&mut raw, "entity"), Value::Bytes(vec![9; 16]));
    assert_eq!(
        from_cbor_bytes::<MemoryListRequest>(&encode(&raw)).unwrap(),
        request
    );
    *entry(&mut raw, "entity") = Value::Array(vec![int(9); 16]);
    assert!(from_cbor_bytes::<MemoryListRequest>(&encode(&raw)).is_err());
}
