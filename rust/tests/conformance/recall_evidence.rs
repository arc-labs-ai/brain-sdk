//! A recall hit carries its claims attributed to a holder, a frame carries
//! per-holder sets, and the trace names the evidence a read fault left out.
//! Decoding checks set totals and quote sources.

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

fn first_set_mut(frame: &mut Value) -> &mut Value {
    &mut cbor_field_mut(frame, "sets").as_array_mut().unwrap()[0]
}

fn first_member_mut(frame: &mut Value) -> &mut Value {
    &mut cbor_field_mut(first_set_mut(frame), "members")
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
fn a_recall_frame_carries_what_a_holder_has_under_a_span() {
    let frame: RecallResponseFrame = from_cbor_bytes(&read_bin("resp_recall")).unwrap();
    let [set] = &frame.sets[..] else {
        panic!("expected one set");
    };
    assert_eq!(set.holder(), &ana());
    assert_eq!(
        set.spans(),
        &[SetSpanWire {
            readings: vec![SetReadingWire {
                label: "drink".to_owned(),
                kind: SetReadingKindWire::Class,
            }],
            relaxed: false,
            occurrences: None,
        }]
    );
    assert_eq!(set.total(), 3);
    assert_eq!(set.truncation(), Some(SetTruncationWire::Budget));
    let [member] = set.members() else {
        panic!("expected one listed member");
    };
    let claim = member.claim();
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
    let [occurrence] = member.occurrences() else {
        panic!("expected one occurrence");
    };
    assert_eq!(occurrence.session_ordinal, Some(2));
    assert_eq!(occurrence.at_unix_nanos, Some(1_700_000_000_123_000_000));
    assert_eq!(member.role(), MemberRoleWire::Object);
    assert_eq!(member.occurrence_total(), 2);
    assert_eq!(
        member.evidence(),
        &MemberEvidenceWire::Quote {
            memory_id: occurrence.memory_id,
            text: OccurrenceQuote::new("Ana likes coffee".to_owned()).unwrap(),
        }
    );

    let answer = brain_db_sdk::RecallAnswer::from_frames(vec![frame.clone()]);
    assert_eq!(answer.sets, frame.sets);
}

#[test]
fn a_frame_without_sets_omits_the_key_and_reads_as_empty() {
    let frame: RecallResponseFrame = from_cbor_bytes(&read_bin("resp_recall_trace")).unwrap();
    assert_eq!(frame.sets, Sets::default());
    let encoded: Value = from_cbor_bytes(&to_cbor_bytes(&frame)).unwrap();
    assert!(!cbor_has_key(&encoded, "sets"));
    let answer = brain_db_sdk::RecallAnswer::from_frames(vec![frame]);
    assert_eq!(answer.sets, Sets::default());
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
        assertion_times: None,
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
fn a_hit_whose_claims_key_is_unknown_is_refused() {
    let mut frame = recall_frame();
    let hit = hit_mut(&mut frame);
    let claims = hit
        .as_map_mut()
        .unwrap()
        .iter_mut()
        .find(|(key, _)| key.as_text() == Some("claims"))
        .unwrap();
    claims.0 = text("unknown_evidence");
    claims.1 = Value::Array(Vec::new());
    let error = decode_error(&frame);
    assert!(error.contains("unknown_evidence"), "{error}");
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
fn a_set_member_checks_its_occurrence_total_and_quote_source() {
    let mut frame = recall_frame();
    *cbor_field_mut(first_member_mut(&mut frame), "occurrence_total") = Value::Integer(0.into());
    let error = decode_error(&frame);
    assert!(
        error.contains("an occurrence total of 0 is below"),
        "{error}"
    );

    let member = first_member_mut(&mut frame);
    *cbor_field_mut(member, "occurrence_total") = Value::Integer(2.into());
    *cbor_field_mut(member, "occurrences") = Value::Array(Vec::new());
    let error = decode_error(&frame);
    assert!(
        error.contains("quote must come from one of its listed occurrences"),
        "{error}"
    );
}

#[test]
fn a_quote_over_160_bytes_is_refused() {
    let with_quote = |quote: String| {
        let mut frame = recall_frame();
        let evidence = cbor_field_mut(first_member_mut(&mut frame), "evidence");
        *cbor_field_mut(cbor_field_mut(evidence, "quote"), "text") = Value::Text(quote);
        frame
    };
    let exact = "é".repeat(80);
    let frame = decodes(&with_quote(exact.clone()));
    let MemberEvidenceWire::Quote { text, .. } = frame.sets[0].members()[0].evidence() else {
        panic!("expected quoted evidence");
    };
    assert_eq!(text.as_str(), exact);
    let error = decode_error(&with_quote(format!("{exact}a")));
    assert!(
        error.contains("161-byte quote exceeds 160 bytes"),
        "{error}"
    );
}

#[test]
fn a_set_total_must_agree_with_its_members() {
    let with_total = |total: u64, truncated: bool| {
        let mut frame = recall_frame();
        let set = first_set_mut(&mut frame);
        *cbor_field_mut(set, "total") = Value::Integer(total.into());
        *cbor_field_mut(set, "truncation") = if truncated {
            text("budget")
        } else {
            Value::Null
        };
        frame
    };
    assert_eq!(decodes(&with_total(1, false)).sets[0].total(), 1);
    assert_eq!(decodes(&with_total(1, true)).sets[0].total(), 1);
    for (total, truncated) in [(3, false), (0, false), (0, true)] {
        let error = decode_error(&with_total(total, truncated));
        assert!(
            error.contains(&format!("a set total of {total} disagrees")),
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
        Value::Array(vec![text("claims"), text("sets")]),
    ));
    let decoded = decodes(&frame);
    assert_eq!(
        decoded.trace.as_ref().unwrap().diagnostics.omitted_evidence,
        [
            RecallTraceEvidencePart::Claims,
            RecallTraceEvidencePart::Sets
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

#[test]
fn a_hit_claim_carries_the_cited_times_of_its_supporting_assertions() {
    let assertion_id = |ordinal: i64| {
        Value::Map(vec![
            (text("memory_id"), Value::Integer((1_i64 << 16).into())),
            (text("generation"), Value::Integer(2.into())),
            (text("ordinal"), Value::Integer(ordinal.into())),
        ])
    };
    let span = |start: i64, end: i64| {
        Value::Map(vec![
            (text("start"), Value::Integer(start.into())),
            (text("end"), Value::Integer(end.into())),
        ])
    };
    let stated = Value::Map(vec![(
        text("stated"),
        Value::Map(vec![
            (text("axis"), text("occurred")),
            (
                text("bounds"),
                Value::Map(vec![
                    (
                        text("start"),
                        Value::Map(vec![(
                            text("known"),
                            Value::Map(vec![(text("Instant"), Value::Integer(10.into()))]),
                        )]),
                    ),
                    (text("end"), text("open")),
                ]),
            ),
            (text("precision"), text("Day")),
            (text("approximate"), Value::Bool(false)),
            (
                text("anchor"),
                Value::Map(vec![(
                    text("assertion"),
                    Value::Map(vec![
                        (text("ordinal"), Value::Integer(0.into())),
                        (text("relation"), text("after")),
                    ]),
                )]),
            ),
        ]),
    )]);
    let unknown = Value::Map(vec![(
        text("unknown"),
        Value::Map(vec![(text("axis"), text("valid"))]),
    )]);
    let cited = |ordinal: i64, time: Value| {
        Value::Map(vec![
            (text("assertion_id"), assertion_id(ordinal)),
            (text("citation"), span(0, 12)),
            (text("time"), time),
            (text("recorded_at_unix_nanos"), Value::Integer(99.into())),
        ])
    };
    let mut frame = recall_frame();
    let hit = hit_mut(&mut frame);
    let claim = &mut cbor_field_mut(hit, "claims").as_array_mut().unwrap()[0];
    claim.as_map_mut().unwrap().push((
        text("assertion_times"),
        Value::Array(vec![cited(1, stated), cited(2, unknown)]),
    ));
    let decoded = decodes(&frame);
    let times = decoded.memories[0].claims[0]
        .assertion_times
        .as_ref()
        .expect("the claim's assertion times decode");
    assert_eq!(times.len(), 2);
    assert_eq!(times[0].assertion_id.ordinal, 1);
    assert_eq!(times[0].citation, Span { start: 0, end: 12 });
    assert_eq!(times[0].recorded_at_unix_nanos, 99);
    assert_eq!(
        times[0].time,
        ProjectedAssertionTime::Stated {
            axis: AssertionTimeAxis::Occurred,
            bounds: AssertionTimeBounds {
                start: AssertionTimeBound::Known(TimePoint::Instant(10)),
                end: AssertionTimeBound::Open,
            },
            precision: TimePrecision::Day,
            approximate: false,
            anchor: AssertionTimeAnchor::Assertion {
                ordinal: 0,
                relation: AnchorRelation::After,
            },
        }
    );
    assert_eq!(
        times[1].time,
        ProjectedAssertionTime::Unknown {
            axis: AssertionTimeAxis::Valid
        }
    );
    let back: Value = from_cbor_bytes(&to_cbor_bytes(&decoded)).unwrap();
    let back_claim = hit_claim(&back);
    assert_eq!(
        cbor_field(&back_claim, "assertion_times"),
        cbor_field(&hit_claim(&frame), "assertion_times")
    );
}
