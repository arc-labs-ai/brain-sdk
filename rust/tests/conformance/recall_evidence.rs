//! A recall hit carries its claims attributed to a holder, a frame carries
//! per-holder facets, and the trace names the evidence a read fault left out.
//! Every evidence list is capped, and decoding refuses a frame over a cap.

use brain_db_sdk::wire::cbor::{from_cbor_bytes, to_cbor_bytes};
use brain_db_sdk::wire::types::*;
use ciborium::value::Value;

use super::{cbor_field, cbor_field_mut, cbor_has_key, read_bin};

fn text(value: &str) -> Value {
    Value::Text(value.to_owned())
}

fn recall_frame() -> Value {
    from_cbor_bytes(&read_bin("resp_recall")).unwrap()
}

fn hit_mut(frame: &mut Value) -> &mut Value {
    &mut cbor_field_mut(frame, "memories").as_array_mut().unwrap()[0]
}

fn hit_claim(frame: &Value) -> Value {
    let hit = &cbor_field(frame, "memories").as_array().unwrap()[0];
    cbor_field(hit, "claims").as_array().unwrap()[0].clone()
}

fn first_facet_mut(frame: &mut Value) -> &mut Value {
    &mut cbor_field_mut(frame, "facets").as_array_mut().unwrap()[0]
}

fn first_member_mut(frame: &mut Value) -> &mut Value {
    &mut cbor_field_mut(first_facet_mut(frame), "members")
        .as_array_mut()
        .unwrap()[0]
}

fn decode_error(frame: &Value) -> String {
    from_cbor_bytes::<RecallResponseFrame>(&to_cbor_bytes(frame))
        .unwrap_err()
        .to_string()
}

fn decodes(frame: &Value) -> RecallResponseFrame {
    from_cbor_bytes(&to_cbor_bytes(frame)).unwrap()
}

fn ana() -> EntityRefWire {
    EntityRefWire {
        id: [10; 16],
        name: Some("Ana".to_owned()),
        kind: Some("person".to_owned()),
    }
}

#[test]
fn a_recall_hit_carries_its_claims_attributed_to_a_holder() {
    let frame: RecallResponseFrame = from_cbor_bytes(&read_bin("resp_recall")).unwrap();
    let [hit] = frame.memories.as_slice() else {
        panic!("expected one recall hit");
    };
    let [claim] = &hit.claims[..] else {
        panic!("expected one claim");
    };
    assert_eq!(claim.holder, Some(ana()));
    assert_eq!(claim.subject_text, "Ana");
    assert_eq!(
        claim.relation,
        ClaimRelationWire {
            label: "likes".to_owned(),
            class: RelationClassWire::Property(PropertyCardinalityWire::Many),
        }
    );
    assert_eq!(
        claim.value,
        ClaimValueWire::Literal {
            text: "coffee".to_owned()
        }
    );
    assert_eq!(claim.polarity, Polarity::Negative);
    assert_eq!(claim.modality, Modality::Actual);
    assert_eq!(claim.kind, ClaimKindWire::State);
    assert_eq!(claim.event_at_unix_nanos, Some(7));
    assert_eq!(claim.currency, ClaimCurrencyWire::Current);
    assert_eq!(claim.sources.count(), 1);
    assert_eq!(
        claim.sources.first(),
        [ClaimSourceWire {
            memory_id: hit.memory_id,
            session_ordinal: None,
        }]
    );
}

#[test]
fn a_recall_frame_carries_what_a_holder_has_under_a_key() {
    let frame: RecallResponseFrame = from_cbor_bytes(&read_bin("resp_recall")).unwrap();
    let [facet] = &frame.facets[..] else {
        panic!("expected one facet");
    };
    assert_eq!(facet.holder(), &ana());
    assert_eq!(
        facet.key(),
        &FacetKeyWire {
            label: "drink".to_owned(),
            kind: FacetKeyKindWire::Class,
        }
    );
    assert_eq!((facet.total(), facet.truncated()), (3, true));
    let [member] = facet.members() else {
        panic!("expected one listed member");
    };
    let claim = &member.claim;
    assert_eq!(claim.relation.class, RelationClassWire::Holding);
    let ClaimValueWire::Entity { entity, classes } = &claim.value else {
        panic!("expected an entity value");
    };
    assert_eq!(entity.name.as_deref(), Some("coffee"));
    assert_eq!(&classes[..], ["drink".to_owned()]);
    assert_eq!(claim.modality, Modality::Intended);
    assert_eq!(claim.currency, ClaimCurrencyWire::Ended);
    assert_eq!(claim.event_at_unix_nanos, None);
    assert_eq!(claim.sources.count(), 4);
    assert_eq!(
        claim
            .sources
            .first()
            .iter()
            .map(|source| (source.memory_id, source.session_ordinal))
            .collect::<Vec<_>>(),
        [(11, Some(2)), (12, Some(2)), (13, Some(2))]
    );
    let [occurrence] = &member.occurrences[..] else {
        panic!("expected one occurrence");
    };
    assert_eq!(occurrence.session_ordinal, Some(2));
    assert_eq!(occurrence.at_unix_nanos, 1_700_000_000_123_000_000);
    assert_eq!(occurrence.quote.as_str(), "Ana likes coffee");

    let answer = brain_db_sdk::RecallAnswer::from_frames(vec![frame.clone()]);
    assert_eq!(answer.facets, frame.facets);
}

#[test]
fn a_frame_without_facets_omits_the_key_and_reads_as_empty() {
    let frame: RecallResponseFrame = from_cbor_bytes(&read_bin("resp_recall_trace")).unwrap();
    assert!(frame.facets.is_empty());
    let encoded: Value = from_cbor_bytes(&to_cbor_bytes(&frame)).unwrap();
    assert!(!cbor_has_key(&encoded, "facets"));
    assert!(brain_db_sdk::RecallAnswer::from_frames(vec![frame])
        .facets
        .is_empty());
}

#[test]
fn every_claim_value_and_relation_class_round_trips() {
    let source = ClaimSourceWire {
        memory_id: 5,
        session_ordinal: Some(1),
    };
    let claim = |relation: RelationClassWire, value: ClaimValueWire| HitClaim {
        holder: None,
        subject_text: "the team".to_owned(),
        relation: ClaimRelationWire {
            label: "rel".to_owned(),
            class: relation,
        },
        value,
        polarity: Polarity::Positive,
        modality: Modality::Possible,
        kind: ClaimKindWire::Event,
        event_at_unix_nanos: None,
        currency: ClaimCurrencyWire::Superseded,
        sources: ClaimSources::new(1, Capped::new(vec![source]).unwrap()).unwrap(),
    };
    let claims = vec![
        claim(
            RelationClassWire::Property(PropertyCardinalityWire::One),
            ClaimValueWire::Quantity {
                value: "2.5".to_owned(),
                high: Some("3".to_owned()),
                unit: Some("km".to_owned()),
            },
        ),
        claim(
            RelationClassWire::Sense,
            ClaimValueWire::Time {
                stated: "2026-05".to_owned(),
            },
        ),
        claim(
            RelationClassWire::Declared,
            ClaimValueWire::Quantity {
                value: "4".to_owned(),
                high: None,
                unit: None,
            },
        ),
    ];
    let encoded: Value = from_cbor_bytes(&to_cbor_bytes(&claims)).unwrap();
    let rows = encoded.as_array().unwrap();
    assert_eq!(
        cbor_field(cbor_field(&rows[0], "relation"), "class"),
        &Value::Map(vec![(text("property"), text("one"))])
    );
    assert_eq!(
        cbor_field(cbor_field(&rows[1], "value"), "time"),
        &Value::Map(vec![(text("stated"), text("2026-05"))])
    );
    assert_eq!(
        cbor_field(cbor_field(&rows[2], "relation"), "class"),
        &text("declared")
    );
    assert_eq!(cbor_field(&rows[0], "currency"), &text("superseded"));
    assert_eq!(cbor_field(&rows[0], "modality"), &text("possible"));
    let decoded: Vec<HitClaim> = from_cbor_bytes(&to_cbor_bytes(&claims)).unwrap();
    assert_eq!(decoded, claims);
}

#[test]
fn a_hit_without_claims_is_refused_and_the_old_key_is_unknown() {
    let mut frame = recall_frame();
    let hit = hit_mut(&mut frame);
    let claims = hit
        .as_map_mut()
        .unwrap()
        .iter_mut()
        .find(|(key, _)| key.as_text() == Some("claims"))
        .unwrap();
    claims.0 = text("matched_statements");
    claims.1 = Value::Array(Vec::new());
    let error = decode_error(&frame);
    assert!(error.contains("matched_statements"), "{error}");
}

#[test]
fn a_hit_over_six_claims_is_refused() {
    let mut frame = recall_frame();
    let claim = hit_claim(&frame);
    *cbor_field_mut(hit_mut(&mut frame), "claims") = Value::Array(vec![claim.clone(); 6]);
    assert_eq!(decodes(&frame).memories[0].claims.len(), MAX_HIT_CLAIMS);
    *cbor_field_mut(hit_mut(&mut frame), "claims") = Value::Array(vec![claim; 7]);
    let error = decode_error(&frame);
    assert!(error.contains("at most 6"), "{error}");
}

#[test]
fn claim_sources_list_exactly_the_first_three_citing_memories() {
    let source = |id: u64| {
        Value::Map(vec![
            (text("memory_id"), Value::Integer(id.into())),
            (text("session_ordinal"), Value::Null),
        ])
    };
    let with_sources = |count: u32, listed: u64| {
        let mut frame = recall_frame();
        let mut claim = hit_claim(&frame);
        *cbor_field_mut(&mut claim, "sources") = Value::Map(vec![
            (text("count"), Value::Integer(count.into())),
            (
                text("first"),
                Value::Array((0..listed).map(source).collect()),
            ),
        ]);
        *cbor_field_mut(hit_mut(&mut frame), "claims") = Value::Array(vec![claim]);
        frame
    };

    let many = decodes(&with_sources(9, 3));
    assert_eq!(many.memories[0].claims[0].sources.count(), 9);
    assert_eq!(many.memories[0].claims[0].sources.first().len(), 3);

    for (count, listed, refusal) in [
        (9, 4, "at most 3"),
        (9, 2, "do not match a count of 9"),
        (1, 0, "do not match a count of 1"),
        (0, 1, "do not match a count of 0"),
    ] {
        let error = decode_error(&with_sources(count, listed));
        assert!(error.contains(refusal), "{count}/{listed}: {error}");
    }
    assert!(ClaimSources::new(2, Capped::new(Vec::new()).unwrap()).is_err());
}

#[test]
fn an_entity_value_over_two_classes_is_refused() {
    let mut frame = recall_frame();
    let claim = cbor_field_mut(first_member_mut(&mut frame), "claim");
    let entity_value = cbor_field_mut(cbor_field_mut(claim, "value"), "entity");
    *cbor_field_mut(entity_value, "classes") =
        Value::Array(vec![text("drink"), text("food"), text("gift")]);
    let error = decode_error(&frame);
    assert!(error.contains("at most 2"), "{error}");
}

#[test]
fn facet_lists_are_capped_per_frame_facet_and_member() {
    let base = recall_frame();
    let facet = cbor_field(&base, "facets").as_array().unwrap()[0].clone();
    let member = cbor_field(&facet, "members").as_array().unwrap()[0].clone();
    let occurrence = cbor_field(&member, "occurrences").as_array().unwrap()[0].clone();

    let mut seven_facets = base.clone();
    *cbor_field_mut(&mut seven_facets, "facets") = Value::Array(vec![facet; 7]);
    let error = decode_error(&seven_facets);
    assert!(error.contains("at most 6"), "{error}");

    let with_members = |count: usize, occurrences: usize| {
        let mut frame = base.clone();
        let mut row = member.clone();
        *cbor_field_mut(&mut row, "occurrences") =
            Value::Array(vec![occurrence.clone(); occurrences]);
        let facet = first_facet_mut(&mut frame);
        *cbor_field_mut(facet, "members") = Value::Array(vec![row; count]);
        *cbor_field_mut(facet, "total") = Value::Integer(u64::try_from(count).unwrap().into());
        *cbor_field_mut(facet, "truncated") = Value::Bool(false);
        frame
    };
    assert_eq!(decodes(&with_members(32, 2)).facets[0].members().len(), 32);
    let error = decode_error(&with_members(33, 1));
    assert!(error.contains("at most 32"), "{error}");
    assert_eq!(
        decodes(&with_members(8, 8)).facets[0].members()[0]
            .occurrences
            .len(),
        MAX_MEMBER_OCCURRENCES
    );
    let error = decode_error(&with_members(1, 9));
    assert!(error.contains("at most 8"), "{error}");
    let error = decode_error(&with_members(9, 8));
    assert!(
        error.contains("72 occurrences exceed the frame cap of 64"),
        "{error}"
    );
}

#[test]
fn a_quote_over_160_bytes_is_refused() {
    let with_quote = |quote: String| {
        let mut frame = recall_frame();
        let occurrence = &mut cbor_field_mut(first_member_mut(&mut frame), "occurrences")
            .as_array_mut()
            .unwrap()[0];
        *cbor_field_mut(occurrence, "quote") = Value::Text(quote);
        frame
    };
    let exact = "é".repeat(80);
    assert_eq!(
        decodes(&with_quote(exact.clone())).facets[0].members()[0].occurrences[0]
            .quote
            .as_str(),
        exact
    );
    let error = decode_error(&with_quote(format!("{exact}a")));
    assert!(
        error.contains("161-byte quote exceeds 160 bytes"),
        "{error}"
    );
}

#[test]
fn a_facet_total_must_agree_with_its_members() {
    let with_total = |total: u64, truncated: bool| {
        let mut frame = recall_frame();
        let facet = first_facet_mut(&mut frame);
        *cbor_field_mut(facet, "total") = Value::Integer(total.into());
        *cbor_field_mut(facet, "truncated") = Value::Bool(truncated);
        frame
    };
    assert_eq!(decodes(&with_total(1, false)).facets[0].total(), 1);
    assert_eq!(decodes(&with_total(1, true)).facets[0].total(), 1);
    for (total, truncated) in [(3, false), (0, false), (0, true)] {
        let error = decode_error(&with_total(total, truncated));
        assert!(
            error.contains(&format!("a facet total of {total} disagrees")),
            "{total}/{truncated}: {error}"
        );
    }
}

#[test]
fn a_recall_trace_names_the_evidence_a_read_fault_left_out() {
    let mut frame: Value = from_cbor_bytes(&read_bin("resp_recall_trace")).unwrap();
    let decoded: RecallResponseFrame = decodes(&frame);
    let diagnostics = &decoded.trace.as_ref().unwrap().diagnostics;
    assert_eq!(diagnostics.omitted_evidence, []);
    let encoded: Value = from_cbor_bytes(&to_cbor_bytes(&decoded)).unwrap();
    assert!(!cbor_has_key(
        cbor_field(cbor_field(&encoded, "trace"), "diagnostics"),
        "omitted_evidence"
    ));

    let diagnostics = cbor_field_mut(cbor_field_mut(&mut frame, "trace"), "diagnostics");
    diagnostics.as_map_mut().unwrap().push((
        text("omitted_evidence"),
        Value::Array(vec![text("claims"), text("facets")]),
    ));
    let decoded = decodes(&frame);
    assert_eq!(
        decoded.trace.as_ref().unwrap().diagnostics.omitted_evidence,
        [
            RecallTraceEvidencePart::Claims,
            RecallTraceEvidencePart::Facets
        ]
    );
    assert_eq!(to_cbor_bytes(&decoded), to_cbor_bytes(&frame));

    let diagnostics = cbor_field_mut(cbor_field_mut(&mut frame, "trace"), "diagnostics");
    *cbor_field_mut(diagnostics, "omitted_evidence") = Value::Array(vec![text("statements")]);
    assert!(decode_error(&frame).contains("statements"));
}

#[test]
fn a_hit_without_its_exchange_is_refused() {
    let mut frame = recall_frame();
    hit_mut(&mut frame)
        .as_map_mut()
        .unwrap()
        .retain(|(key, _)| key.as_text() != Some("exchange"));
    let error = decode_error(&frame);
    assert!(
        error.contains("missing field") && error.contains("exchange"),
        "{error}"
    );
}
