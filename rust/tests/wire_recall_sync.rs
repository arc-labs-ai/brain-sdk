//! RECALL wire values: the degraded markers, and a space read's `rows_visited`
//! and planned vector path with its regime.

use std::path::PathBuf;

use brain_db_sdk::wire::cbor::{from_cbor_bytes, to_cbor_bytes};
use brain_db_sdk::wire::types::{
    RankedItemKindWire, RecallDegradedWire, RecallResponseFrame, RecallTraceCoverage,
    RecallTraceDropReason, RecallTraceDroppedId, RecallTraceGap, RecallTraceIvfCacheTemperature,
    RecallTraceReadStrategy, RecallTraceSpaceRead, RecallTraceVectorPath, RecallTraceVectorPlan,
    RecallTraceVectorRegime,
};
use brain_db_sdk::ResponseEnvelope;
use ciborium::value::Value;

/// The body of a response corpus case, its envelope removed.
fn corpus_body(name: &str) -> Vec<u8> {
    let path = PathBuf::from(env!("CARGO_MANIFEST_DIR"))
        .join("../conformance/corpus")
        .join(format!("{name}.bin"));
    let raw = std::fs::read(&path).unwrap_or_else(|e| panic!("read {}: {e}", path.display()));
    let (_, body) = ResponseEnvelope::decode_prefix(&raw)
        .unwrap_or_else(|e| panic!("decode response envelope {name}: {e}"));
    body.to_vec()
}

fn field<'v>(map: &'v mut Value, key: &str) -> &'v mut Value {
    map.as_map_mut()
        .expect("map")
        .iter_mut()
        .find(|(k, _)| k.as_text() == Some(key))
        .map_or_else(|| panic!("missing CBOR field {key}"), |(_, v)| v)
}

fn keys(map: &Value) -> Vec<&str> {
    map.as_map()
        .expect("map")
        .iter()
        .map(|(k, _)| k.as_text().expect("text key"))
        .collect()
}

fn uint(n: u64) -> Value {
    Value::Integer(n.into())
}

fn text(s: &str) -> Value {
    Value::Text(s.into())
}

/// A recall frame carrying `degraded` as the raw code `code`.
fn recall_frame_with_degraded(code: u64) -> Vec<u8> {
    let mut raw: Value = from_cbor_bytes(&corpus_body("resp_recall_semantic_unavailable")).unwrap();
    *field(&mut raw, "degraded") = uint(code);
    to_cbor_bytes(&raw)
}

#[test]
fn a_recall_frame_carries_each_degraded_marker() {
    for (code, marker) in [
        (0, RecallDegradedWire::SemanticUnavailable),
        (1, RecallDegradedWire::GraphWalk),
        (2, RecallDegradedWire::SemanticPartial),
        (3, RecallDegradedWire::SemanticApproximate),
        (4, RecallDegradedWire::SlotsPartial),
    ] {
        let bytes = recall_frame_with_degraded(code);
        let frame: RecallResponseFrame =
            from_cbor_bytes(&bytes).unwrap_or_else(|e| panic!("degraded {code}: {e}"));
        assert_eq!(frame.degraded, Some(marker), "degraded {code}");
        assert_eq!(to_cbor_bytes(&marker), to_cbor_bytes(&code));
        assert_eq!(to_cbor_bytes(&frame), bytes, "degraded {code} re-encodes");
    }
}

#[test]
fn a_recall_frame_refuses_a_degraded_code_past_slots_partial() {
    for code in [5, 42, 255] {
        assert!(
            from_cbor_bytes::<RecallResponseFrame>(&recall_frame_with_degraded(code)).is_err(),
            "degraded {code} decoded"
        );
    }
}

/// A space read as the engine encodes it, with `planned` on the path coded
/// `path` and the regime coded `regime`.
fn space_read_value_in(path: u64, regime: u64, ef: Option<u64>) -> Value {
    let opt = |v: Option<u64>| v.map_or(Value::Null, uint);
    Value::Map(vec![
        (text("space"), Value::Bytes(vec![9; 16])),
        (text("tip"), Value::Null),
        (text("coverage"), uint(1)),
        (text("strategy"), uint(0)),
        (text("frames_opened"), uint(3)),
        (text("rows_visited"), uint(300)),
        (text("rows_scored"), uint(298)),
        (text("rows_dropped_dead"), uint(2)),
        (text("hits"), uint(4)),
        (text("latency_micros"), uint(900)),
        (
            text("planned"),
            Value::Map(vec![
                (text("path"), uint(path)),
                (text("regime"), uint(regime)),
                (text("ef"), opt(ef)),
                (text("rows"), uint(300)),
                (text("estimate_micros"), uint(9000)),
                (text("share_micros"), Value::Null),
                (text("index_wanted"), Value::Bool(true)),
            ]),
        ),
    ])
}

/// A space read planned over every row of the path coded `path`.
fn space_read_value(path: u64, ef: Option<u64>) -> Value {
    space_read_value_in(path, 0, ef)
}

#[test]
fn a_space_read_carries_rows_visited_and_the_planned_path() {
    for (code, path, ef) in [
        (0, RecallTraceVectorPath::Exact, None),
        (1, RecallTraceVectorPath::Ann, Some(64)),
        (2, RecallTraceVectorPath::ExactBounded, None),
    ] {
        let value = space_read_value(code, ef);
        let bytes = to_cbor_bytes(&value);
        let read: RecallTraceSpaceRead =
            from_cbor_bytes(&bytes).unwrap_or_else(|e| panic!("path {code}: {e}"));
        assert_eq!(
            read,
            RecallTraceSpaceRead {
                space: [9; 16],
                tip: None,
                coverage: RecallTraceCoverage::Covered,
                strategy: RecallTraceReadStrategy::Rescore,
                frames_opened: Some(3),
                rows_visited: Some(300),
                rows_scored: Some(298),
                rows_dropped_dead: Some(2),
                hits: 4,
                latency_micros: 900,
                planned: Some(RecallTraceVectorPlan {
                    path,
                    regime: RecallTraceVectorRegime::Unfiltered,
                    ef: ef.map(|ef| u32::try_from(ef).unwrap()),
                    rows: Some(300),
                    estimate_micros: Some(9000),
                    share_micros: None,
                    index_wanted: true,
                }),
                disk_ivf: None,
            },
            "path {code}"
        );
        assert_eq!(to_cbor_bytes(&read), bytes, "path {code} re-encodes");
        assert_eq!(to_cbor_bytes(&path), to_cbor_bytes(&code));
    }
}

#[test]
fn a_space_read_and_its_plan_keep_the_engine_key_order() {
    let read: RecallTraceSpaceRead =
        from_cbor_bytes(&to_cbor_bytes(&space_read_value(1, Some(64)))).unwrap();
    let mut raw: Value = from_cbor_bytes(&to_cbor_bytes(&read)).unwrap();
    assert_eq!(
        keys(&raw),
        [
            "space",
            "tip",
            "coverage",
            "strategy",
            "frames_opened",
            "rows_visited",
            "rows_scored",
            "rows_dropped_dead",
            "hits",
            "latency_micros",
            "planned",
        ]
    );
    assert_eq!(
        keys(field(&mut raw, "planned")),
        [
            "path",
            "regime",
            "ef",
            "rows",
            "estimate_micros",
            "share_micros",
            "index_wanted",
        ]
    );
}

#[test]
fn an_unplanned_space_read_encodes_null_for_the_new_fields() {
    let mut value = space_read_value(0, None);
    *field(&mut value, "rows_visited") = Value::Null;
    *field(&mut value, "planned") = Value::Null;
    let bytes = to_cbor_bytes(&value);
    let read: RecallTraceSpaceRead = from_cbor_bytes(&bytes).unwrap();
    assert_eq!(read.rows_visited, None);
    assert_eq!(read.planned, None);
    assert_eq!(to_cbor_bytes(&read), bytes);
}

fn ivf_body() -> &'static [u8] {
    let wire = include_bytes!("../../conformance/recall-ivf/resp_recall_trace_ivf.bin");
    ResponseEnvelope::decode_prefix(wire).unwrap().1
}

fn ivf_read() -> Value {
    let mut body: Value = from_cbor_bytes(ivf_body()).unwrap();
    field(field(&mut body, "trace"), "space_reads")
        .as_array_mut()
        .unwrap()
        .remove(0)
}

#[test]
fn a_traced_recall_carries_disk_ivf_work_and_the_plan_without_a_probe_beam() {
    let body = ivf_body();
    let frame: RecallResponseFrame = from_cbor_bytes(body).unwrap();
    let trace = frame.trace.as_ref().unwrap();
    let [read] = trace.space_reads.as_slice() else {
        panic!("expected one space read");
    };
    let plan = read.planned.as_ref().unwrap();
    assert_eq!(plan.path, RecallTraceVectorPath::Ivf);
    assert_eq!(plan.ef, None);
    assert_eq!(read.strategy, RecallTraceReadStrategy::DiskIvf);
    let work = read.disk_ivf.unwrap();
    assert_eq!(work.chunks_erased, 1);
    assert_eq!(
        work.cache_temperature,
        RecallTraceIvfCacheTemperature::Mixed
    );
    assert_eq!(work.bytes_read, u64::MAX);
    assert_eq!(work.io_wait_us, (1_u64 << 53) + 1);
    assert_eq!(work.hop_us, 0);
    assert!(!work.complete);
    assert_eq!(to_cbor_bytes(&frame), body);
}

#[test]
fn disk_ivf_work_must_accompany_the_executed_disk_ivf_strategy() {
    let mut missing = ivf_read();
    missing
        .as_map_mut()
        .unwrap()
        .retain(|(k, _)| k.as_text() != Some("disk_ivf"));
    assert!(from_cbor_bytes::<RecallTraceSpaceRead>(&to_cbor_bytes(&missing)).is_err());

    let mut unexpected = ivf_read();
    *field(&mut unexpected, "strategy") = uint(0);
    assert!(from_cbor_bytes::<RecallTraceSpaceRead>(&to_cbor_bytes(&unexpected)).is_err());

    let mut unknown = missing;
    *field(&mut unknown, "strategy") = uint(6);
    assert!(from_cbor_bytes::<RecallTraceSpaceRead>(&to_cbor_bytes(&unknown)).is_err());
}

#[test]
fn disk_ivf_work_requires_typed_counters_cache_temperature_and_completion() {
    for (key, value) in [
        ("bytes_read", Value::Integer((-1).into())),
        ("bytes_read", Value::Float(0.5)),
        (
            "bytes_read",
            Value::Tag(2, Box::new(Value::Bytes(vec![1, 0, 0, 0, 0, 0, 0, 0, 0]))),
        ),
        ("cache_temperature", uint(4)),
        ("complete", uint(1)),
    ] {
        let mut read = ivf_read();
        *field(field(&mut read, "disk_ivf"), key) = value;
        assert!(
            from_cbor_bytes::<RecallTraceSpaceRead>(&to_cbor_bytes(&read)).is_err(),
            "{key}"
        );
    }
    let mut missing = ivf_read();
    field(&mut missing, "disk_ivf")
        .as_map_mut()
        .unwrap()
        .retain(|(k, _)| k.as_text() != Some("lists_read"));
    assert!(from_cbor_bytes::<RecallTraceSpaceRead>(&to_cbor_bytes(&missing)).is_err());

    for (code, temperature) in [
        (0, RecallTraceIvfCacheTemperature::Unobserved),
        (1, RecallTraceIvfCacheTemperature::Cold),
        (2, RecallTraceIvfCacheTemperature::Mixed),
        (3, RecallTraceIvfCacheTemperature::Warm),
    ] {
        let mut read = ivf_read();
        let work = field(&mut read, "disk_ivf");
        *field(work, "cache_temperature") = uint(code);
        *field(work, "complete") = Value::Bool(true);
        let bytes = to_cbor_bytes(&read);
        let decoded: RecallTraceSpaceRead = from_cbor_bytes(&bytes).unwrap();
        let work = decoded.disk_ivf.unwrap();
        assert_eq!(work.cache_temperature, temperature);
        assert!(work.complete);
        assert_eq!(work.chunks_erased, 1);
        assert_eq!(to_cbor_bytes(&decoded), bytes);
    }
}

#[test]
fn a_planned_path_past_ivf_is_refused() {
    for code in [4, 42, 255] {
        let bytes = to_cbor_bytes(&space_read_value(code, None));
        assert!(
            from_cbor_bytes::<RecallTraceSpaceRead>(&bytes).is_err(),
            "path {code} decoded"
        );
    }
}

#[test]
fn a_planned_read_carries_each_vector_regime() {
    for (code, regime) in [
        (0, RecallTraceVectorRegime::Unfiltered),
        (1, RecallTraceVectorRegime::ScanFiltered),
        (2, RecallTraceVectorRegime::OverMatches),
        (3, RecallTraceVectorRegime::MatchAware),
        (4, RecallTraceVectorRegime::Deepened),
    ] {
        let bytes = to_cbor_bytes(&space_read_value_in(0, code, None));
        let read: RecallTraceSpaceRead =
            from_cbor_bytes(&bytes).unwrap_or_else(|e| panic!("regime {code}: {e}"));
        assert_eq!(read.planned.unwrap().regime, regime, "regime {code}");
        assert_eq!(to_cbor_bytes(&read), bytes, "regime {code} re-encodes");
    }
}

#[test]
fn a_planned_regime_past_deepened_is_refused() {
    for code in [5, 42, 255] {
        let bytes = to_cbor_bytes(&space_read_value_in(0, code, None));
        assert!(
            from_cbor_bytes::<RecallTraceSpaceRead>(&bytes).is_err(),
            "regime {code} decoded"
        );
    }
}

#[test]
fn a_plan_without_its_regime_is_refused() {
    let mut value = space_read_value(0, None);
    field(&mut value, "planned")
        .as_map_mut()
        .unwrap()
        .retain(|(k, _)| k.as_text() != Some("regime"));
    assert!(from_cbor_bytes::<RecallTraceSpaceRead>(&to_cbor_bytes(&value)).is_err());
}

#[test]
fn a_plan_without_index_wanted_is_refused() {
    let mut value = space_read_value(0, None);
    field(&mut value, "planned")
        .as_map_mut()
        .unwrap()
        .retain(|(k, _)| k.as_text() != Some("index_wanted"));
    assert!(from_cbor_bytes::<RecallTraceSpaceRead>(&to_cbor_bytes(&value)).is_err());
}

#[test]
fn vector_path_discriminants_match_the_manifest() {
    let manifest: serde_json::Value =
        serde_json::from_str(include_str!("../../conformance/protocol.json")).unwrap();
    let variants = manifest["enums"]["RecallTraceVectorPath"]["variants"]
        .as_array()
        .expect("manifest declares RecallTraceVectorPath");
    assert_eq!(variants.len(), 4);
    for variant in variants {
        let raw = variant["discriminant"].as_u64().unwrap();
        let bytes = to_cbor_bytes(&raw);
        let value: RecallTraceVectorPath = from_cbor_bytes(&bytes)
            .unwrap_or_else(|error| panic!("vector path variant {variant}: {error}"));
        assert_eq!(format!("{value:?}"), variant["name"].as_str().unwrap());
        assert_eq!(to_cbor_bytes(&value), bytes);
    }
    let degraded = manifest["enums"]["RecallDegradedWire"]["variants"]
        .as_array()
        .expect("manifest declares RecallDegradedWire");
    assert_eq!(degraded.len(), 5);
    for variant in degraded {
        let raw = variant["discriminant"].as_u64().unwrap();
        let value: RecallDegradedWire = from_cbor_bytes(&to_cbor_bytes(&raw))
            .unwrap_or_else(|error| panic!("degraded variant {variant}: {error}"));
        assert_eq!(format!("{value:?}"), variant["name"].as_str().unwrap());
    }
    let regimes = manifest["enums"]["RecallTraceVectorRegime"]["variants"]
        .as_array()
        .expect("manifest declares RecallTraceVectorRegime");
    assert_eq!(regimes.len(), 5);
    for variant in regimes {
        let raw = variant["discriminant"].as_u64().unwrap();
        let value: RecallTraceVectorRegime = from_cbor_bytes(&to_cbor_bytes(&raw))
            .unwrap_or_else(|error| panic!("regime variant {variant}: {error}"));
        assert_eq!(format!("{value:?}"), variant["name"].as_str().unwrap());
    }
}

#[test]
fn every_gap_reason_the_engine_declares_decodes_and_re_encodes() {
    let manifest: serde_json::Value =
        serde_json::from_str(include_str!("../../conformance/protocol.json")).unwrap();
    let variants = manifest["enums"]["RecallTraceDropReason"]["variants"]
        .as_array()
        .expect("manifest declares RecallTraceDropReason");
    assert_eq!(variants.len(), 6);
    for variant in variants {
        let raw = variant["discriminant"].as_u64().unwrap();
        let bytes = to_cbor_bytes(&raw);
        let value: RecallTraceDropReason = from_cbor_bytes(&bytes)
            .unwrap_or_else(|error| panic!("gap reason variant {variant}: {error}"));
        assert_eq!(format!("{value:?}"), variant["name"].as_str().unwrap());
        assert_eq!(to_cbor_bytes(&value), bytes);
    }
    assert_eq!(
        from_cbor_bytes::<RecallTraceDropReason>(&to_cbor_bytes(&5_u64)).unwrap(),
        RecallTraceDropReason::SetIncomplete
    );
    assert!(from_cbor_bytes::<RecallTraceDropReason>(&to_cbor_bytes(&6_u64)).is_err());
}

#[test]
fn a_traced_recall_names_an_incomplete_set_by_its_holder_entity() {
    let holder = 0x2222_2222_2222_2222_2222_2222_2222_2222_u128;
    let mut frame: RecallResponseFrame = from_cbor_bytes(ivf_body()).unwrap();
    frame.trace.as_mut().unwrap().resolution.gaps = vec![RecallTraceGap {
        item: RecallTraceDroppedId {
            kind: RankedItemKindWire::Entity,
            id: holder,
        },
        reason: Some(RecallTraceDropReason::SetIncomplete),
    }];
    let bytes = to_cbor_bytes(&frame);

    let mut raw: Value = from_cbor_bytes(&bytes).unwrap();
    let gaps = field(field(&mut raw, "trace"), "resolution");
    let gap = &mut field(gaps, "gaps").as_array_mut().unwrap()[0];
    assert_eq!(*field(gap, "reason"), uint(5));
    assert_eq!(*field(field(gap, "item"), "kind"), uint(2));

    let decoded: RecallResponseFrame = from_cbor_bytes(&bytes).unwrap();
    let [gap] = decoded.trace.as_ref().unwrap().resolution.gaps.as_slice() else {
        panic!("expected one gap");
    };
    assert_eq!(gap.reason, Some(RecallTraceDropReason::SetIncomplete));
    assert_eq!(gap.item.kind, RankedItemKindWire::Entity);
    assert_eq!(gap.item.id, holder);
    assert_eq!(to_cbor_bytes(&decoded), bytes);
}
