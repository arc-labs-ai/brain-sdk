//! A memory inspect body carries the engine's assertion evidence: the time and
//! citation of each assertion behind a stored claim or relation, a claim with
//! no stated validity, a filler that names no individual (`generic`), a
//! compose refusal located at any fact field the engine can name, and a
//! compose stage the model declined.
//!
//! The `conformance/brain-encoded` bodies are `MemoryInspectResponse` values
//! brain-protocol's own serde accepted and re-encoded, so these tests decode
//! the bytes the engine sends and re-encode them byte for byte.

use brain_db_sdk::wire::cbor::{from_cbor_bytes, to_cbor_bytes};
use brain_db_sdk::wire::types::*;
use ciborium::value::Value;

use super::cbor_field_mut;

fn encoded(name: &str) -> Vec<u8> {
    let path = std::path::PathBuf::from(env!("CARGO_MANIFEST_DIR"))
        .join("../conformance/brain-encoded")
        .join(format!("{name}.cbor"));
    std::fs::read(&path).unwrap_or_else(|e| panic!("read {}: {e}", path.display()))
}

fn decode(name: &str) -> MemoryInspectResponse {
    let bytes = encoded(name);
    let inspected: MemoryInspectResponse = from_cbor_bytes(&bytes).unwrap();
    assert_eq!(to_cbor_bytes(&inspected), bytes);
    inspected
}

fn raw(name: &str) -> Value {
    from_cbor_bytes(&encoded(name)).unwrap()
}

fn refused(raw: &Value) -> String {
    from_cbor_bytes::<MemoryInspectResponse>(&to_cbor_bytes(raw))
        .unwrap_err()
        .to_string()
}

fn text(value: &str) -> Value {
    Value::Text(value.to_owned())
}

fn first_row_mut<'a>(value: &'a mut Value, section: &str) -> &'a mut Value {
    &mut cbor_field_mut(cbor_field_mut(value, section), "rows")
        .as_array_mut()
        .unwrap()[0]
}

fn receipt_mut(value: &mut Value) -> &mut Value {
    cbor_field_mut(cbor_field_mut(value, "assertion_inspect"), "receipt")
}

#[test]
fn a_stored_claim_and_relation_carry_each_supporting_assertions_time() {
    let inspected = decode("memory-inspect-assertion-evidence");
    let [dated, undated] = inspected.statements.unwrap().rows.try_into().unwrap();
    let [projected, superseded] = inspected.relations.unwrap().rows.try_into().unwrap();
    assert_eq!((dated.valid_from, dated.valid_to), (None, None));
    assert_eq!(undated.valid_from, Some(1_700_000_000_000_000_000));
    assert_eq!(undated.assertion_times, []);
    assert_eq!(superseded.valid_to, Some(1_700_000_000_000_000_001));
    assert_eq!(superseded.assertion_times, []);
    assert_eq!(dated.assertion_times, projected.assertion_times);

    let times = &dated.assertion_times;
    let ordinals: Vec<u32> = times.iter().map(|time| time.assertion_id.ordinal).collect();
    assert_eq!(ordinals, [1, 2, 3, 4, 5]);
    assert!(times
        .iter()
        .all(|time| time.citation == Span { start: 0, end: 5 }));
    let stated: Vec<(AssertionTimeAxis, AssertionTimeAnchor)> = times[..4]
        .iter()
        .map(|time| match time.time {
            ProjectedAssertionTime::Stated { axis, anchor, .. } => (axis, anchor),
            ProjectedAssertionTime::Unknown { .. } => panic!("expected a stated time"),
        })
        .collect();
    let axes: Vec<AssertionTimeAxis> = stated.iter().map(|(axis, _)| *axis).collect();
    assert_eq!(
        axes,
        [
            AssertionTimeAxis::Occurred,
            AssertionTimeAxis::Valid,
            AssertionTimeAxis::Recorded,
            AssertionTimeAxis::Occurred,
        ]
    );
    assert_eq!(stated[0].1, AssertionTimeAnchor::Absolute);
    assert!(matches!(
        stated[1].1,
        AssertionTimeAnchor::SourceCreated(Some(_))
    ));
    assert_eq!(stated[2].1, AssertionTimeAnchor::SourceRecorded(None));
    assert_eq!(
        stated[3].1,
        AssertionTimeAnchor::Assertion {
            ordinal: 1,
            relation: AnchorRelation::After,
        }
    );
    assert_eq!(
        times[4].time,
        ProjectedAssertionTime::Unknown {
            axis: AssertionTimeAxis::Valid,
        }
    );
}

#[test]
fn a_filler_that_names_no_individual_reads_as_generic() {
    let inspected = decode("memory-inspect-assertion-evidence");
    let assertions = inspected.assertion_inspect.unwrap().assertions;
    let subject = &assertions.rows()[0].roles()[0];
    assert_eq!(
        subject.reference,
        Some(RoleReferenceView {
            span: Some(Span { start: 0, end: 5 }),
            label: ReferenceLabelView::Described,
            resolution: ReferenceResolutionView::Generic,
        })
    );
}

#[test]
fn a_compose_refusal_names_any_field_the_engine_locates() {
    let inspected = decode("memory-inspect-assertion-evidence");
    let receipt = inspected.assertion_inspect.unwrap().receipt.unwrap();
    let ComposeReceiptView::Completed { outcomes, .. } = receipt.compose else {
        panic!("expected a completed composition");
    };
    let paths: Vec<&str> = outcomes.rows()[1..]
        .iter()
        .map(|row| match &row.outcome {
            ComposeDisposition::Rejected(refusal) => refusal.path().as_str(),
            ComposeDisposition::Decoded => panic!("expected a refusal"),
        })
        .collect();
    assert_eq!(
        paths,
        [
            "facts[0].roles[1].identity",
            "facts[0].roles[0].members",
            "facts[0].roles[2].known",
            "facts[1].predicate.known",
            "facts[1].predicate.text",
            "facts[2].holding",
            "facts[2].time.rule",
            "facts[2].time.approximate",
            "facts[2].value_time.rule",
            "facts[2].value_time.approximate",
            "facts[3].roles[0].holder",
            "facts[3].roles[0].class",
            "facts[3].roles[0].quantity",
            "facts[3].roles[0].flag",
            "facts[4].circumstances[0].quantity",
            "facts[511].circumstances[65535].quantity",
        ]
    );
}

#[test]
fn a_declined_composition_reads_as_a_failed_compose_stage() {
    let inspected = decode("memory-inspect-compose-declined");
    let receipt = inspected.assertion_inspect.unwrap().receipt.unwrap();
    assert_eq!(
        receipt.compose,
        ComposeReceiptView::Failed(ComposeFailure::Declined)
    );
    assert_eq!(receipt.admit, AdmitReceiptView::NotRun);
}

#[test]
fn a_compose_refusal_outside_the_engines_field_grammar_is_refused() {
    for path in [
        "facts[0].identity",
        "facts[0].members",
        "facts[0].circumstances[0].identity",
        "facts[0].property.identity",
        "facts[0].roles[0].holder.members",
        "facts[512].roles[0].identity",
    ] {
        let mut body = raw("memory-inspect-assertion-evidence");
        let compose = cbor_field_mut(receipt_mut(&mut body), "compose");
        let completed = cbor_field_mut(compose, "completed");
        let row = &mut cbor_field_mut(cbor_field_mut(completed, "outcomes"), "rows")
            .as_array_mut()
            .unwrap()[1];
        let rejected = cbor_field_mut(cbor_field_mut(row, "outcome"), "rejected");
        *cbor_field_mut(rejected, "path") = text(path);
        assert!(
            refused(&body).contains("invalid compose fact field path"),
            "{path} decoded"
        );
    }
}

#[test]
fn the_retired_unresolved_basis_is_refused() {
    let mut body = raw("memory-inspect-assertion-evidence");
    let inspection = cbor_field_mut(&mut body, "assertion_inspect");
    let assertion = first_row_mut(inspection, "assertions");
    let role = &mut cbor_field_mut(assertion, "roles").as_array_mut().unwrap()[0];
    let resolution = cbor_field_mut(cbor_field_mut(role, "reference"), "resolution");
    *cbor_field_mut(resolution, "basis") = text("unresolved");
    assert!(refused(&body).contains("unresolved"));
}

#[test]
fn a_stage_failure_the_stage_cannot_report_is_refused() {
    for (stage, failure) in [
        ("detect", "declined"),
        ("detect", "unavailable"),
        ("compose", "refused"),
    ] {
        let mut body = raw("memory-inspect-compose-declined");
        *cbor_field_mut(receipt_mut(&mut body), stage) =
            Value::Map(vec![(text("failed"), text(failure))]);
        assert!(
            refused(&body).contains(failure),
            "{stage} decoded {failure}"
        );
    }
}

#[test]
fn an_assertion_time_outside_its_shape_is_refused() {
    let mut body = raw("memory-inspect-assertion-evidence");
    let row = first_row_mut(&mut body, "statements");
    let time = &mut cbor_field_mut(row, "assertion_times")
        .as_array_mut()
        .unwrap()[0];
    let stated = cbor_field_mut(cbor_field_mut(time, "time"), "stated");
    *cbor_field_mut(stated, "axis") = text("event");
    assert!(refused(&body).contains("event"));
}
