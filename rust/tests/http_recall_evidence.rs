//! HTTP recall response decoding for hit claims, sets, omitted evidence
//! and retriever names.

use brain_db_sdk::http::types::{
    CreatedAt as HttpCreatedAt, DeclaredAgentView, DropReason, Modality, Polarity, PremiseBasis,
    PremiseExtraction, PremiseState, PremiseUnknownReason, RecallClaimCurrency, RecallClaimKind,
    RecallClaimRelation, RecallClaimValue, RecallEntityRef, RecallMemberEvidence, RecallMemberRole,
    RecallPremiseMemory, RecallPropertyCardinality, RecallResult, RecallSetReadingKind,
    RecallSetTruncation, RecallTraceEvidencePart, RecallTraceGap, ReferenceLabelView,
    RetrieverName, TimePoint as HttpTimePoint, TimePrecision as HttpTimePrecision, TraceItemKind,
};
use serde_json::{json, Value};

fn ada() -> Value {
    json!({"id": "11111111-1111-1111-1111-111111111111", "name": "Ada", "kind": "person"})
}

fn entity_claim() -> Value {
    json!({
        "holder": ada(),
        "subject_text": "Ada",
        "relation": {"class": "property", "label": "pet", "cardinality": "one"},
        "value": {
            "type": "entity",
            "entity": {"id": "22222222-2222-2222-2222-222222222222", "name": "Rex", "kind": null},
            "classes": ["dog"]
        },
        "polarity": "positive", "modality": "actual", "kind": "state",
        "event_at_unix_nanos": 9_007_199_254_740_993_u64, "assertion_times": [],
        "currency": "current",
        "sources": {"count": 1, "first": [{"memory_id": "1", "session_ordinal": 4}]}
    })
}

fn literal_claim() -> Value {
    json!({
        "holder": null,
        "subject_text": "Dark mode",
        "relation": {"class": "sense", "label": "reduces"},
        "value": {"type": "literal", "text": "glare"},
        "polarity": "negative", "modality": "possible", "kind": "event",
        "event_at_unix_nanos": null, "assertion_times": [], "currency": "superseded",
        "sources": {"count": 4, "first": [
            {"memory_id": "1", "session_ordinal": null},
            {"memory_id": "2", "session_ordinal": null},
            {"memory_id": "3", "session_ordinal": 2}
        ]}
    })
}

fn recall_set() -> Value {
    json!({
        "holder": ada(),
        "spans": [
            {"readings": [{"label": "pet", "kind": "relation_of"}], "relaxed": false},
            {"readings": [{"label": "holds", "kind": "holds"}], "relaxed": true,
             "occurrences": {"occurrences": 1, "open_ended": 0, "possibly_restated": 1}}
        ],
        "members": [{
            "claim": {
                "holder": ada(), "subject_text": "Ada",
                "relation": {"class": "holding", "label": "has"},
                "value": {"type": "quantity", "value": "2.5", "high": "3", "unit": "kg"},
                "polarity": "positive", "modality": "intended", "kind": "state",
                "event_at_unix_nanos": null, "assertion_times": [], "currency": "ended",
                "sources": {"count": 0, "first": []}
            },
            "role": "subject",
            "occurrences": [{
                "memory_id": "9007199254740993", "session_ordinal": 3,
                "at_unix_nanos": 1_700_000_000_000_000_000_u64
            }],
            "occurrence_total": 1,
            "evidence": {"type": "quote", "memory_id": "9007199254740993", "text": null}
        }],
        "total": 2,
        "truncation": "budget"
    })
}

fn recall_fixture(retrievers: Value, matched_created_at: &Value) -> Value {
    let hit = json!({
        "memory_id": "1",
        "text": "Memory evidence",
        "similarity_score": 0.0,
        "fused_score": 0.5,
        "confidence": 0.9,
        "salience_now": 0.5,
        "kind": "semantic",
        "space_id": null,
        "session_id": null,
        "ingested_at": "2",
        "creator": null,
        "created_at": matched_created_at,
        "contributing_retrievers": [],
        "salience_initial": 0.5,
        "lsn": "1",
        "flags": 0,
        "edges_out_count": 0,
        "edges_in_count": 0,
        "exchange": [
            {"memory_id":"9","text":"","ingested_at":"1","creator":null,"matched":false},
            {
                "memory_id": "1",
                "text": "Memory evidence",
                "created_at": matched_created_at,
                "ingested_at": "2",
                "creator": null,
                "matched": true
            }
        ]
    });
    let mut populated = hit.clone();
    populated["contributing_retrievers"] = retrievers;
    populated["claims"] = json!([entity_claim(), literal_claim()]);
    let mut empty = hit;
    empty["memory_id"] = json!("2");
    empty["exchange"][1]["memory_id"] = json!("2");
    empty["exchange"][0]["text"] = Value::Null;
    empty["claims"] = json!([]);

    json!({
        "shape": "passages",
        "shape_disposition": "not_declared",
        "evidence_complete": true,
        "claims": [],
        "sets": [recall_set()],
        "paths": [],
        "memories": [populated, empty],
        "is_final": true,
        "cumulative_count": 2
    })
}

fn http_recall_fixture() -> Value {
    let mut fixture = recall_fixture(
        json!(["statement", "future_retriever"]),
        &json!({"value": {"instant": "9007199254740993"}, "precision": "nanos"}),
    );
    fixture["relevance"] = json!("matched");
    fixture["settled_through_lsn"] = json!("0");
    fixture["accepted_write_lsn"] = json!("0");
    fixture["checked_answer"] = Value::Null;
    fixture
}

fn decode(fixture: &Value) -> Result<RecallResult, serde_json::Error> {
    serde_json::from_str(&fixture.to_string())
}

#[test]
fn http_recall_hit_decodes_its_claims_and_exchange() {
    let response = decode(&http_recall_fixture()).unwrap();
    let [populated, empty] = response.memories.as_slice() else {
        panic!("expected two memory hits");
    };
    assert_eq!(
        populated.contributing_retrievers,
        [RetrieverName::Statement, RetrieverName::Unknown]
    );
    let [before, matched] = populated.exchange.as_slice() else {
        panic!("expected two exchange turns");
    };
    assert_eq!(before.created_at, None);
    assert_eq!(
        matched.created_at,
        Some(HttpCreatedAt {
            value: HttpTimePoint::Instant(9_007_199_254_740_993),
            precision: HttpTimePrecision::Nanos,
            zone: None,
        })
    );
    let [entity, literal] = populated.claims.as_slice() else {
        panic!("expected two claims");
    };
    assert_eq!(
        entity.holder.as_ref().map(|holder| holder.name.as_deref()),
        Some(Some("Ada"))
    );
    assert_eq!(
        entity.relation,
        RecallClaimRelation::Property {
            label: "pet".into(),
            cardinality: RecallPropertyCardinality::One,
        }
    );
    assert_eq!(
        entity.value,
        RecallClaimValue::Entity {
            entity: RecallEntityRef {
                id: "22222222-2222-2222-2222-222222222222".into(),
                name: Some("Rex".into()),
                kind: None,
            },
            classes: vec!["dog".into()],
        }
    );
    assert_eq!(
        (
            entity.polarity,
            entity.modality,
            entity.kind,
            entity.currency
        ),
        (
            Polarity::Positive,
            Modality::Actual,
            RecallClaimKind::State,
            RecallClaimCurrency::Current
        )
    );
    assert_eq!(entity.event_at_unix_nanos, Some(9_007_199_254_740_993));
    assert_eq!(entity.sources.count(), 1);
    assert_eq!(entity.sources.first()[0].session_ordinal, Some(4));

    assert_eq!(literal.holder, None);
    assert_eq!(
        literal.value,
        RecallClaimValue::Literal {
            text: "glare".into()
        }
    );
    assert_eq!(literal.polarity, Polarity::Negative);
    assert_eq!(literal.currency, RecallClaimCurrency::Superseded);
    assert_eq!(literal.sources.count(), 4);
    assert_eq!(
        literal
            .sources
            .first()
            .iter()
            .map(|source| source.memory_id.as_str())
            .collect::<Vec<_>>(),
        ["1", "2", "3"]
    );

    assert_eq!(empty.claims, []);
    assert_eq!(empty.exchange[0].text, None);
    assert_eq!(empty.exchange[1].memory_id, "2");
}

#[test]
fn http_recall_decodes_sets_with_a_withheld_quote() {
    let response = decode(&http_recall_fixture()).unwrap();
    let [set] = response.sets.as_slice() else {
        panic!("expected one set");
    };
    assert_eq!(set.holder().name.as_deref(), Some("Ada"));
    assert_eq!(
        set.spans()[0].readings[0].kind,
        RecallSetReadingKind::RelationOf
    );
    assert!(!set.spans()[0].relaxed);
    assert_eq!(set.spans()[0].occurrences, None);
    assert!(set.spans()[1].relaxed);
    let counts = set.spans()[1].occurrences.unwrap();
    assert_eq!(
        (
            counts.occurrences,
            counts.open_ended,
            counts.possibly_restated
        ),
        (1, 0, 1)
    );
    assert_eq!(
        (set.total(), set.truncation()),
        (2, Some(RecallSetTruncation::Budget))
    );
    let [member] = set.members() else {
        panic!("expected one member");
    };
    assert_eq!(
        member.claim().value,
        RecallClaimValue::Quantity {
            value: "2.5".into(),
            high: Some("3".into()),
            unit: Some("kg".into()),
        }
    );
    assert_eq!(member.role(), RecallMemberRole::Subject);
    assert_eq!(member.occurrence_total(), 1);
    assert_eq!(member.occurrences()[0].memory_id, "9007199254740993");
    assert_eq!(
        member.evidence(),
        &RecallMemberEvidence::Quote {
            memory_id: "9007199254740993".into(),
            text: None
        }
    );
    assert_eq!(
        member.occurrences()[0].at_unix_nanos,
        Some(1_700_000_000_000_000_000)
    );
}

#[test]
fn http_recall_accepts_a_set_quote_at_the_utf8_byte_limit() {
    let mut fixture = http_recall_fixture();
    let text = "é".repeat(80);
    fixture["sets"][0]["members"][0]["evidence"]["text"] = json!(text);

    let response = decode(&fixture).unwrap();
    assert_eq!(
        response.sets[0].members()[0].evidence(),
        &RecallMemberEvidence::Quote {
            memory_id: "9007199254740993".into(),
            text: Some(text),
        }
    );
}

#[test]
fn http_recall_refuses_set_quotes_over_the_utf8_byte_limit() {
    for (text, bytes) in [("é".repeat(80) + "a", 161), ("é".repeat(81), 162)] {
        let mut fixture = http_recall_fixture();
        fixture["sets"][0]["members"][0]["evidence"]["text"] = json!(text);

        let error = decode(&fixture).unwrap_err();
        assert!(error.is_data());
        assert!(
            error
                .to_string()
                .contains(&format!("a set quote of {bytes} bytes exceeds 160 bytes")),
            "{error}"
        );
    }
}

#[test]
fn http_recall_reads_an_undated_set_occurrence_as_no_time() {
    let mut fixture = http_recall_fixture();
    fixture["sets"][0]["members"][0]["occurrences"][0]["at_unix_nanos"] = Value::Null;
    let response = decode(&fixture).unwrap();
    assert_eq!(
        response.sets[0].members()[0].occurrences()[0].at_unix_nanos,
        None
    );
}

#[test]
fn http_recall_premise_that_cannot_be_judged_is_unknown_with_its_reason() {
    let mut fixture = http_recall_fixture();
    fixture["premise"] = json!({
        "state": "unknown",
        "asked": ["11111111-1111-1111-1111-111111111111"],
        "found": [],
        "unknown": "unresolved",
        "claims": [],
        "memories": [{"memory": "3", "extraction": "settled", "unresolved": 1}]
    });
    let premise = decode(&fixture).unwrap().premise.expect("premise");
    assert_eq!(premise.state, PremiseState::Unknown);
    assert_eq!(premise.unknown, Some(PremiseUnknownReason::Unresolved));
    assert_eq!(premise.contradiction, None);
    assert_eq!(
        premise.memories,
        [RecallPremiseMemory {
            memory: "3".into(),
            extraction: PremiseExtraction::Settled,
            unresolved: 1,
        }]
    );
}

#[test]
fn http_recall_premise_names_each_claim_with_how_its_subject_was_decided() {
    let mut fixture = http_recall_fixture();
    fixture["premise"] = json!({
        "state": "supported",
        "asked": ["11111111-1111-1111-1111-111111111111"],
        "found": ["11111111-1111-1111-1111-111111111111"],
        "claims": [
            {"statement": "77777777-7777-7777-7777-777777777777", "memory": "11",
             "subject": "11111111-1111-1111-1111-111111111111",
             "basis": {"basis": "declared", "agent": "creator"}},
            {"statement": "88888888-8888-8888-8888-888888888888", "memory": "12",
             "subject": "11111111-1111-1111-1111-111111111111",
             "basis": {"basis": "composer", "label": "pro_form"}},
            {"statement": "99999999-9999-9999-9999-999999999999", "memory": "13",
             "subject": "11111111-1111-1111-1111-111111111111",
             "basis": {"basis": "composer", "label": null}},
            {"statement": "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa", "memory": "14",
             "subject": "11111111-1111-1111-1111-111111111111",
             "basis": {"basis": "unrecorded"}}
        ],
        "memories": [
            {"memory": "11", "extraction": "settled", "unresolved": 0},
            {"memory": "15", "extraction": "pending", "unresolved": 0}
        ]
    });
    let premise = decode(&fixture).unwrap().premise.expect("premise");
    assert_eq!(premise.state, PremiseState::Supported);
    assert_eq!(
        premise
            .claims
            .iter()
            .map(|claim| claim.basis)
            .collect::<Vec<_>>(),
        [
            PremiseBasis::Declared {
                agent: DeclaredAgentView::Creator
            },
            PremiseBasis::Composer {
                label: Some(ReferenceLabelView::ProForm)
            },
            PremiseBasis::Composer { label: None },
            PremiseBasis::Unrecorded,
        ]
    );
    assert_eq!(premise.claims[0].memory, "11");
    assert_eq!(premise.memories[1].extraction, PremiseExtraction::Pending);
}

#[test]
fn http_recall_names_unknown_claim_classes_and_values() {
    let mut fixture = http_recall_fixture();
    fixture["memories"][0]["claims"][0]["relation"] =
        json!({"class": "future_class", "label": "x"});
    fixture["memories"][0]["claims"][0]["value"] = json!({"type": "future_value", "x": 1});
    fixture["memories"][0]["claims"][0]["currency"] = json!("future_currency");
    let response = decode(&fixture).unwrap();
    let claim = &response.memories[0].claims[0];
    assert_eq!(claim.relation, RecallClaimRelation::Unknown);
    assert_eq!(claim.value, RecallClaimValue::Unknown);
    assert_eq!(claim.currency, RecallClaimCurrency::Unknown);
}

#[test]
fn http_recall_refuses_evidence_past_its_bounds() {
    let mut too_many_claims = http_recall_fixture();
    too_many_claims["memories"][1]["claims"] = json!(vec![literal_claim(); 7]);
    assert!(decode(&too_many_claims).is_err(), "seven claims on one hit");

    let mut mismatched = http_recall_fixture();
    mismatched["memories"][0]["claims"][1]["sources"]["count"] = json!(2);
    assert!(decode(&mismatched).is_err(), "three sources listed for two");
}

#[test]
fn http_recall_refuses_inconsistent_sets() {
    let mut uncut = http_recall_fixture();
    uncut["sets"][0]["truncation"] = Value::Null;
    assert!(decode(&uncut)
        .unwrap_err()
        .to_string()
        .contains("a set total of 2 disagrees"));

    let mut cut = http_recall_fixture();
    cut["sets"][0]["total"] = json!(0);
    assert!(decode(&cut)
        .unwrap_err()
        .to_string()
        .contains("a set total of 0 disagrees"));

    let mut occurrences = http_recall_fixture();
    occurrences["sets"][0]["members"][0]["occurrence_total"] = json!(0);
    assert!(decode(&occurrences)
        .unwrap_err()
        .to_string()
        .contains("an occurrence total of 0 is below"));

    let mut quote = http_recall_fixture();
    quote["sets"][0]["members"][0]["evidence"]["memory_id"] = json!("9007199254740994");
    assert!(decode(&quote)
        .unwrap_err()
        .to_string()
        .contains("quote must come from one of its listed occurrences"));
}

#[test]
fn http_recall_decodes_unknown_set_variants() {
    let mut fixture = http_recall_fixture();
    let set = &mut fixture["sets"][0];
    set["truncation"] = json!("future_limit");
    set["spans"][0]["readings"][0]["kind"] = json!("future_reading");
    set["members"][0]["role"] = json!("future_role");
    set["members"][0]["evidence"] = json!({"type": "future_source", "data": 1});
    let response = decode(&fixture).unwrap();
    let set = &response.sets[0];
    assert_eq!(set.truncation(), Some(RecallSetTruncation::Unknown));
    assert_eq!(
        set.spans()[0].readings[0].kind,
        RecallSetReadingKind::Unknown
    );
    assert_eq!(set.members()[0].role(), RecallMemberRole::Unknown);
    assert_eq!(set.members()[0].evidence(), &RecallMemberEvidence::Unknown);
}

#[test]
fn http_recall_only_allows_missing_occurrences_in_truncated_sets() {
    let mut fixture = http_recall_fixture();
    fixture["sets"][0]["total"] = json!(1);
    fixture["sets"][0]["members"][0]["occurrence_total"] = json!(2);
    let response = decode(&fixture).unwrap();
    let member = &response.sets[0].members()[0];
    assert_eq!(
        (member.occurrence_total(), member.occurrences().len()),
        (2, 1)
    );

    fixture["sets"][0]["truncation"] = Value::Null;
    let error = decode(&fixture).unwrap_err();
    assert!(error.is_data());
    assert!(error
        .to_string()
        .contains("an untruncated set member has an occurrence total of 2 but lists 1"));
}

#[test]
fn http_recall_accepts_the_maximum_set_memory_id() {
    let mut fixture = http_recall_fixture();
    let member = &mut fixture["sets"][0]["members"][0];
    let max = u128::MAX.to_string();
    member["occurrences"][0]["memory_id"] = json!(max);
    member["evidence"]["memory_id"] = json!(max);

    let response = decode(&fixture).unwrap();
    let member = &response.sets[0].members()[0];
    assert_eq!(member.occurrences()[0].memory_id, max);
    assert_eq!(
        member.evidence(),
        &RecallMemberEvidence::Quote {
            memory_id: max,
            text: None
        }
    );
}

#[test]
fn http_recall_refuses_set_memory_ids_above_u128() {
    let mut fixture = http_recall_fixture();
    let oversized = json!("340282366920938463463374607431768211456");
    for field in [
        "/sets/0/members/0/evidence/memory_id",
        "/sets/0/members/0/occurrences/0/memory_id",
    ] {
        let mut invalid = fixture.clone();
        *invalid.pointer_mut(field).unwrap() = oversized.clone();
        let error = decode(&invalid).unwrap_err();
        assert!(
            error
                .to_string()
                .contains("expected a decimal u128 memory ID"),
            "{field} produced {error}"
        );
    }

    fixture["sets"][0]["members"][0]["evidence"]["memory_id"] = oversized.clone();
    fixture["sets"][0]["members"][0]["occurrences"][0]["memory_id"] = oversized;
    assert!(decode(&fixture).is_err());
}

#[test]
fn http_recall_requires_the_json_scalar_types_of_sets() {
    for (field, invalid, expected) in [
        (
            "/sets/0/members/0/evidence/memory_id",
            json!(9_007_199_254_740_993_u64),
            "a string",
        ),
        (
            "/sets/0/members/0/occurrences/0/memory_id",
            json!(9_007_199_254_740_993_u64),
            "a string",
        ),
        ("/sets/0/total", json!(-1), "u32"),
        ("/sets/0/members/0/occurrence_total", json!(1.5), "u32"),
        ("/sets/0/spans/1/occurrences/occurrences", json!(-1), "u32"),
        (
            "/sets/0/spans/1/occurrences/open_ended",
            json!(false),
            "u32",
        ),
        (
            "/sets/0/spans/1/occurrences/possibly_restated",
            json!("1"),
            "u32",
        ),
        ("/sets/0/spans/0/relaxed", json!("no"), "a boolean"),
        (
            "/sets/0/members/0/evidence",
            json!({"type": "hit", "rank": -1}),
            "u32",
        ),
    ] {
        let mut fixture = http_recall_fixture();
        *fixture.pointer_mut(field).unwrap() = invalid;
        let error = decode(&fixture).unwrap_err();
        assert!(error.is_data());
        assert!(
            error.to_string().contains(expected),
            "{field} produced {error}"
        );
    }
}

#[test]
fn http_recall_decodes_uncut_sets_with_hit_evidence() {
    let mut set = recall_set();
    set["total"] = json!(1);
    set["truncation"] = Value::Null;
    set["members"][0]["evidence"] = json!({"type": "hit", "rank": 0});
    let mut fixture = http_recall_fixture();
    fixture["sets"] = json!(vec![set; 7]);
    let response = decode(&fixture).unwrap();
    assert_eq!(response.sets.len(), 7);
    assert_eq!(response.sets[0].truncation(), None);
    assert_eq!(
        response.sets[0].members()[0].evidence(),
        &RecallMemberEvidence::Hit { rank: 0 }
    );
    assert_eq!(
        serde_json::from_value::<RecallTraceEvidencePart>(json!("sets")).unwrap(),
        RecallTraceEvidencePart::Sets
    );
}

#[test]
fn http_recall_requires_claims_and_sets() {
    let mut no_claims = http_recall_fixture();
    no_claims["memories"][1]
        .as_object_mut()
        .unwrap()
        .remove("claims");
    let error = decode(&no_claims).unwrap_err();
    assert!(error.is_data());
    assert!(
        error.to_string().contains("missing field `claims`"),
        "{error}"
    );

    let mut no_sets = http_recall_fixture();
    no_sets.as_object_mut().unwrap().remove("sets");
    let error = decode(&no_sets).unwrap_err();
    assert!(
        error.to_string().contains("missing field `sets`"),
        "{error}"
    );

    let mut no_truncation = http_recall_fixture();
    no_truncation["sets"][0]
        .as_object_mut()
        .unwrap()
        .remove("truncation");
    let error = decode(&no_truncation).unwrap_err();
    assert!(
        error.to_string().contains("missing field `truncation`"),
        "{error}"
    );
}

#[test]
fn http_recall_hit_reads_its_salience_at_the_read_time() {
    let mut fixture = http_recall_fixture();
    fixture["memories"][0]["salience_now"] = json!(0.25);
    let recall = decode(&fixture).unwrap();
    assert_eq!(recall.memories[0].salience_now, 0.25);
    assert_eq!(recall.memories[0].salience_initial, 0.5);

    let mut no_salience = http_recall_fixture();
    no_salience["memories"][0]
        .as_object_mut()
        .unwrap()
        .remove("salience_now");
    let error = decode(&no_salience).unwrap_err();
    assert!(
        error.to_string().contains("missing field `salience_now`"),
        "{error}"
    );
}

fn recall_path() -> Value {
    json!({
        "anchor": {"entity": ada(), "operand": 0, "ambiguous": false},
        "edges": [{
            "evidence": {
                "type": "claim",
                "statement_id": "33333333-3333-3333-3333-333333333333"
            },
            "relation": {"class": "sense", "label": "sees"},
            "direction": "forward",
            "from": ada(),
            "to": {"type": "literal", "text": "Northside Clinic"},
            "memories": [{"memory_id": "170", "quote": "Ada sees Dr. Lee"}]
        }],
        "answer": {"type": "literal", "text": "Northside Clinic"},
        "completion": {"state": "complete"},
        "score": 0.5,
        "truncated_steps": 0
    })
}

fn http_recall_path_fixture() -> Value {
    let mut fixture = http_recall_fixture();
    fixture["paths"] = json!([recall_path()]);
    fixture
}

#[test]
fn http_recall_refuses_claim_source_memory_ids_that_are_not_decimal_u128() {
    for invalid in ["340282366920938463463374607431768211456", "abc"] {
        let mut fixture = http_recall_fixture();
        fixture["memories"][0]["claims"][0]["sources"]["first"][0]["memory_id"] = json!(invalid);
        let error = decode(&fixture).unwrap_err();
        assert!(
            error
                .to_string()
                .contains("expected a decimal u128 memory ID"),
            "{invalid} produced {error}"
        );
    }
}

#[test]
fn http_recall_requires_the_claim_source_session_ordinal_key() {
    let mut fixture = http_recall_fixture();
    fixture["memories"][0]["claims"][0]["sources"]["first"][0]
        .as_object_mut()
        .unwrap()
        .remove("session_ordinal");
    let error = decode(&fixture).unwrap_err();
    assert!(
        error
            .to_string()
            .contains("missing field `session_ordinal`"),
        "{error}"
    );
}

#[test]
fn http_recall_refuses_path_memory_ids_that_are_not_decimal_u128() {
    let fixture = http_recall_path_fixture();
    assert_eq!(decode(&fixture).unwrap().paths.len(), 1);
    for invalid in ["340282366920938463463374607431768211456", "abc"] {
        let mut invalid_fixture = fixture.clone();
        invalid_fixture["paths"][0]["edges"][0]["memories"][0]["memory_id"] = json!(invalid);
        let error = decode(&invalid_fixture).unwrap_err();
        assert!(
            error
                .to_string()
                .contains("expected a decimal u128 memory ID"),
            "{invalid} produced {error}"
        );
    }
}

#[test]
fn http_recall_caps_path_quotes_at_the_utf8_byte_limit() {
    let mut fixture = http_recall_path_fixture();
    let quote = &mut fixture["paths"][0]["edges"][0]["memories"][0]["quote"];
    *quote = json!("é".repeat(80));
    assert!(decode(&fixture).is_ok());

    *fixture
        .pointer_mut("/paths/0/edges/0/memories/0/quote")
        .unwrap() = json!("é".repeat(80) + "a");
    let error = decode(&fixture).unwrap_err();
    assert!(error.is_data());
    assert!(
        error
            .to_string()
            .contains("a path quote of 161 bytes exceeds 160 bytes"),
        "{error}"
    );
}

#[test]
fn http_recall_span_occurrences_may_be_absent_but_not_null() {
    let fixture = http_recall_fixture();
    let set = &decode(&fixture).unwrap().sets[0];
    assert!(set.spans()[0].occurrences.is_none());
    assert!(set.spans()[1].occurrences.is_some());

    let mut null_fixture = fixture;
    null_fixture["sets"][0]["spans"][0]["occurrences"] = Value::Null;
    let error = decode(&null_fixture).unwrap_err();
    assert!(error.is_data());
    assert!(error.to_string().contains("invalid type: null"), "{error}");
}

#[test]
fn http_recall_requires_the_path_quote_key_and_allows_null() {
    let mut fixture = http_recall_path_fixture();
    fixture["paths"][0]["edges"][0]["memories"][0]["quote"] = Value::Null;
    let result = decode(&fixture).unwrap();
    assert!(result.paths[0].edges()[0].memories[0].quote.is_none());

    fixture["paths"][0]["edges"][0]["memories"][0]
        .as_object_mut()
        .unwrap()
        .remove("quote");
    let error = decode(&fixture).unwrap_err();
    assert!(
        error.to_string().contains("missing field `quote`"),
        "{error}"
    );
}

#[test]
fn http_recall_requires_set_collections_to_be_arrays() {
    for field in [
        "/sets",
        "/sets/0/spans",
        "/sets/0/spans/0/readings",
        "/sets/0/members",
        "/sets/0/members/0/occurrences",
    ] {
        let mut fixture = http_recall_fixture();
        *fixture.pointer_mut(field).unwrap() = json!({});
        let error = decode(&fixture).unwrap_err();
        assert!(error.is_data(), "{field} produced {error}");
        assert!(
            error.to_string().contains("invalid type: map"),
            "{field} produced {error}"
        );
    }
}

#[test]
fn http_recall_requires_set_names_and_tags_to_be_strings() {
    for field in [
        "/sets/0/spans/0/readings/0/kind",
        "/sets/0/spans/0/readings/0/label",
        "/sets/0/members/0/role",
        "/sets/0/truncation",
        "/sets/0/members/0/evidence/type",
    ] {
        for invalid in [json!(0), json!(7)] {
            let mut fixture = http_recall_fixture();
            *fixture.pointer_mut(field).unwrap() = invalid.clone();
            let error = decode(&fixture).unwrap_err();
            let message = error.to_string();
            assert!(
                [
                    "expected value",
                    "expected a string",
                    "expected variant identifier"
                ]
                .iter()
                .any(|refusal| message.contains(refusal)),
                "{field}={invalid} produced {error}"
            );
        }
    }
}

#[test]
fn an_incomplete_set_gap_names_the_sets_holder_entity() {
    let gap: RecallTraceGap = serde_json::from_value(json!({
        "item": {"kind": "entity", "id": "11111111-1111-1111-1111-111111111111"},
        "reason": "set_incomplete"
    }))
    .unwrap();
    assert_eq!(gap.reason, Some(DropReason::SetIncomplete));
    assert_eq!(gap.item.kind, TraceItemKind::Entity);
    assert_eq!(gap.item.id, "11111111-1111-1111-1111-111111111111");
    assert_eq!(
        serde_json::to_value(DropReason::SetIncomplete).unwrap(),
        json!("set_incomplete")
    );
}
