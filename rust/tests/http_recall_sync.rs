//! The HTTP recall answer names every degraded value the edge reports, and a
//! traced space read carries the rows it visited and the vector plan chosen
//! for it: each declared path and regime decodes, an undeclared path or regime
//! or a plan sent as a positional array is refused.

use brain_db_sdk::http::types::{
    RecallDegraded, RecallTraceSpaceRead, RecallTraceVectorPlan, VectorPath, VectorRegime,
};
use serde::de::DeserializeOwned;
use serde_json::{json, Value};

fn decode<T: DeserializeOwned>(value: Value) -> Result<T, String> {
    let from_text = serde_json::from_str::<T>(&value.to_string()).map_err(|e| e.to_string());
    let from_value = serde_json::from_value::<T>(value).map_err(|e| e.to_string());
    match (from_value, from_text) {
        (Ok(_), Ok(decoded)) => Ok(decoded),
        (Err(error), _) | (_, Err(error)) => Err(error),
    }
}

fn space_read(rows_visited: Value, planned: Value) -> Value {
    let mut read = json!({
        "space_id": "0190f5a2-7c3e-7000-8000-000000000001",
        "tip": null,
        "coverage": "covered",
        "strategy": "rescore",
        "frames_opened": 2,
        "rows_scored": 300,
        "rows_dropped_dead": 0,
        "hits": 12,
        "latency_micros": 840
    });
    read["rows_visited"] = rows_visited;
    read["planned"] = planned;
    read
}

fn plan(path: &str, ef: Value) -> Value {
    let mut plan = json!({
        "path": path,
        "regime": "unfiltered",
        "rows": 300,
        "estimate_micros": 1200,
        "share_micros": 900,
        "index_wanted": true
    });
    plan["ef"] = ef;
    plan
}

#[test]
fn every_degraded_value_decodes_and_serialises_under_its_own_name() {
    for (name, value) in [
        ("semantic_unavailable", RecallDegraded::SemanticUnavailable),
        ("graph_walk", RecallDegraded::GraphWalk),
        ("semantic_partial", RecallDegraded::SemanticPartial),
        ("semantic_approximate", RecallDegraded::SemanticApproximate),
        ("slots_partial", RecallDegraded::SlotsPartial),
    ] {
        assert_eq!(decode::<RecallDegraded>(json!(name)), Ok(value), "{name}");
        assert_eq!(serde_json::to_value(value).expect("serialise"), json!(name));
    }
    assert_eq!(
        decode::<RecallDegraded>(json!("semantic_lost")),
        Ok(RecallDegraded::Unknown)
    );
}

#[test]
fn a_planned_space_read_decodes_for_each_path() {
    for (name, path, ef) in [
        ("exact", VectorPath::Exact, None),
        ("ann", VectorPath::Ann, Some(64)),
        ("exact_bounded", VectorPath::ExactBounded, None),
    ] {
        let read: RecallTraceSpaceRead = decode(space_read(json!(280), plan(name, json!(ef))))
            .unwrap_or_else(|error| panic!("{name}: {error}"));
        assert_eq!(read.rows_visited, Some(280), "{name}");
        assert_eq!(read.rows_scored, Some(300), "{name}");
        assert_eq!(
            read.planned,
            Some(RecallTraceVectorPlan {
                path,
                regime: VectorRegime::Unfiltered,
                ef,
                rows: Some(300),
                estimate_micros: Some(1200),
                share_micros: Some(900),
                index_wanted: true,
            }),
            "{name}"
        );
        assert_eq!(serde_json::to_value(path).expect("serialise"), json!(name));
    }
}

#[test]
fn an_unplanned_space_read_reads_none() {
    let read: RecallTraceSpaceRead = decode(space_read(json!(null), json!(null))).expect("null");
    assert_eq!((read.rows_visited, read.planned), (None, None));

    let mut absent = space_read(json!(null), json!(null));
    let fields = absent.as_object_mut().expect("object");
    fields.remove("rows_visited");
    fields.remove("planned");
    let read: RecallTraceSpaceRead = decode(absent).expect("absent");
    assert_eq!((read.rows_visited, read.planned), (None, None));

    let plan: RecallTraceVectorPlan = decode(json!({
        "path": "exact", "regime": "scan_filtered", "ef": null, "rows": null, "estimate_micros": null,
        "share_micros": null, "index_wanted": false
    }))
    .expect("plan of nulls");
    assert_eq!(
        (plan.ef, plan.rows, plan.estimate_micros, plan.share_micros),
        (None, None, None, None)
    );
    assert!(!plan.index_wanted);
}

#[test]
fn an_undeclared_path_is_refused() {
    for path in ["unknown", "hnsw", "Exact", "exactBounded", ""] {
        let error = decode::<RecallTraceSpaceRead>(space_read(json!(1), plan(path, json!(null))))
            .expect_err(path);
        assert!(error.contains("unknown variant"), "{path}: {error}");
    }
    assert!(decode::<VectorPath>(json!(1)).is_err());
}

#[test]
fn a_planned_space_read_decodes_for_each_regime() {
    for (name, regime) in [
        ("unfiltered", VectorRegime::Unfiltered),
        ("scan_filtered", VectorRegime::ScanFiltered),
        ("over_matches", VectorRegime::OverMatches),
        ("match_aware", VectorRegime::MatchAware),
        ("deepened", VectorRegime::Deepened),
    ] {
        let mut planned = plan("exact", json!(null));
        planned["regime"] = json!(name);
        let read: RecallTraceSpaceRead = decode(space_read(json!(280), planned))
            .unwrap_or_else(|error| panic!("{name}: {error}"));
        assert_eq!(read.planned.expect("planned").regime, regime, "{name}");
        assert_eq!(
            serde_json::to_value(regime).expect("serialise"),
            json!(name)
        );
    }
}

#[test]
fn an_undeclared_or_missing_regime_is_refused() {
    for regime in ["unknown", "filtered", "OverMatches", "over-matches", ""] {
        let mut planned = plan("exact", json!(null));
        planned["regime"] = json!(regime);
        let error = decode::<RecallTraceVectorPlan>(planned).expect_err(regime);
        assert!(error.contains("unknown variant"), "{regime}: {error}");
    }
    let mut missing = plan("exact", json!(null));
    missing.as_object_mut().expect("object").remove("regime");
    let error = decode::<RecallTraceVectorPlan>(missing).expect_err("missing regime");
    assert!(error.contains("regime"), "{error}");
}

#[test]
fn a_plan_sent_as_an_array_is_refused() {
    let positional = json!(["ann", "unfiltered", 64, 300, 1200, 900, true]);
    let error =
        decode::<RecallTraceSpaceRead>(space_read(json!(1), positional.clone())).expect_err("read");
    assert!(error.contains("sequence"), "{error}");
    let error = decode::<RecallTraceVectorPlan>(positional).expect_err("plan");
    assert!(error.contains("sequence"), "{error}");
}

#[test]
fn a_plan_without_index_wanted_or_with_a_wide_beam_is_refused() {
    let mut missing = plan("ann", json!(64));
    missing
        .as_object_mut()
        .expect("object")
        .remove("index_wanted");
    let error = decode::<RecallTraceVectorPlan>(missing).expect_err("missing index_wanted");
    assert!(error.contains("index_wanted"), "{error}");

    let wide = plan("ann", json!(u64::from(u32::MAX) + 1));
    assert!(decode::<RecallTraceVectorPlan>(wide).is_err());

    let negative = space_read(json!(-1), json!(null));
    assert!(decode::<RecallTraceSpaceRead>(negative).is_err());

    let text = space_read(json!(1), plan("ann", json!("64")));
    assert!(decode::<RecallTraceSpaceRead>(text).is_err());
}

#[test]
fn a_missing_optional_plan_key_reads_as_none() {
    for (path, key) in [
        ("exact", "ef"),
        ("exact_bounded", "ef"),
        ("ann", "rows"),
        ("ann", "estimate_micros"),
        ("ann", "share_micros"),
    ] {
        let ef = if path == "ann" {
            json!(64)
        } else {
            json!(null)
        };
        let mut absent = plan(path, ef);
        absent.as_object_mut().expect("object").remove(key);
        let plan: RecallTraceVectorPlan =
            decode(absent).unwrap_or_else(|error| panic!("{path} without {key}: {error}"));
        let read = match key {
            "ef" => plan.ef.map(u64::from),
            "rows" => plan.rows,
            "estimate_micros" => plan.estimate_micros,
            _ => plan.share_micros,
        };
        assert_eq!(read, None, "{path} without {key}");
    }
}

#[test]
fn a_plan_carries_ef_exactly_on_the_ann_path() {
    for path in ["exact", "exact_bounded"] {
        let error = decode::<RecallTraceVectorPlan>(plan(path, json!(64))).expect_err(path);
        assert!(
            error.contains("an exact plan carries no ef"),
            "{path}: {error}"
        );
        let error = decode::<RecallTraceSpaceRead>(space_read(json!(1), plan(path, json!(64))))
            .expect_err(path);
        assert!(
            error.contains("an exact plan carries no ef"),
            "{path}: {error}"
        );
    }

    let mut absent = plan("ann", json!(null));
    let error = decode::<RecallTraceVectorPlan>(absent.clone()).expect_err("ann with null ef");
    assert!(error.contains("an ann plan requires ef"), "{error}");
    absent.as_object_mut().expect("object").remove("ef");
    let error = decode::<RecallTraceVectorPlan>(absent).expect_err("ann without ef");
    assert!(error.contains("an ann plan requires ef"), "{error}");

    let error = decode::<RecallTraceVectorPlan>(plan("ann", json!(0))).expect_err("ann ef 0");
    assert!(
        error.contains("an ann plan requires a nonzero ef"),
        "{error}"
    );
    let plan: RecallTraceVectorPlan = decode(plan("ann", json!(1))).expect("ann ef 1");
    assert_eq!(plan.ef, Some(1));
}
