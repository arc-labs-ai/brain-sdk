//! A compose receipt names what an `invalid_reference` refusal refused (a
//! referring role or a fact link) and the referring roles decoded facts kept
//! open. Every nullable field is present on the wire, and anything the engine
//! would refuse is refused here.

use brain_db_sdk::wire::cbor::{from_cbor_bytes, to_cbor_bytes};
use brain_db_sdk::wire::types::*;
use serde::de::DeserializeOwned;
use serde::Serialize;
use serde_json::{json, Value};

/// `value` on the wire as JSON, after checking it reads back whole from both
/// JSON and CBOR.
fn wire<T: Serialize + DeserializeOwned + PartialEq + std::fmt::Debug>(value: &T) -> Value {
    let json = serde_json::to_value(value).unwrap();
    assert_eq!(&serde_json::from_value::<T>(json.clone()).unwrap(), value);
    assert_eq!(&from_cbor_bytes::<T>(&to_cbor_bytes(value)).unwrap(), value);
    json
}

fn path(text: &str) -> FactFieldPath {
    text.parse().unwrap()
}

fn words(text: &str) -> RefusalWords {
    RefusalWords::exact(text).unwrap()
}

fn refused_row(refusal: ComposeRefusal) -> ComposeReceiptRowView {
    ComposeReceiptRowView {
        ordinal: 4,
        outcome: ComposeDisposition::Rejected(refusal),
    }
}

fn role_detail() -> Value {
    json!({
        "kind": "role", "relation": "object", "slot": "subject",
        "label": "named", "words": "Ilse Varga", "cause": "uncited",
    })
}

fn read_refusal(reason: &str, detail: &Value) -> Result<ComposeRefusal, serde_json::Error> {
    serde_json::from_value(json!({
        "reason": reason, "path": "facts[0].roles[0]", "detail": detail,
    }))
}

#[test]
fn a_designation_refusal_names_its_relation_slot_label_words_and_cause_on_the_wire() {
    // Probate filing: a named role whose words are cited nowhere.
    let row = refused_row(ComposeRefusal::unresolved(
        path("facts[3].roles[0]"),
        RefusalDetail::Role {
            relation: Some(words("object")),
            slot: StructuralSlot::Subject,
            label: ReferenceLabelView::Named,
            words: Some(words("Ilse Varga")),
            cause: DesignationFailure::Uncited,
        },
    ));
    assert_eq!(
        wire(&row),
        json!({"ordinal": 4, "outcome": {"rejected": {
            "reason": "invalid_reference",
            "path": "facts[3].roles[0]",
            "detail": {
                "kind": "role", "relation": "object", "slot": "subject",
                "label": "named", "words": "Ilse Varga", "cause": "uncited",
            },
        }}})
    );
    // Infrastructure ticket: a qualifier with neither relation nor words.
    let wordless = ComposeRefusal::unresolved(
        path("facts[2].roles[4]"),
        RefusalDetail::Role {
            relation: None,
            slot: StructuralSlot::Qualifiers,
            label: ReferenceLabelView::Described,
            words: None,
            cause: DesignationFailure::Uncited,
        },
    );
    let detail = &wire(&wordless)["detail"];
    assert_eq!(detail["relation"], Value::Null);
    assert_eq!(detail["words"], Value::Null);
    assert_eq!(detail["cause"], json!("uncited"));
    // Retail chat in French: non-ASCII words cited nowhere.
    let french = ComposeRefusal::unresolved(
        path("facts[0].roles[1]"),
        RefusalDetail::Role {
            relation: Some(words("rembourser")),
            slot: StructuralSlot::Object,
            label: ReferenceLabelView::Described,
            words: Some(words("la cliente épuisée")),
            cause: DesignationFailure::Uncited,
        },
    );
    assert_eq!(
        wire(&french)["detail"]["words"],
        json!("la cliente épuisée")
    );
    // Each designation cause and its wire name.
    let cause = DesignationFailure::Uncited;
    let name = match cause {
        DesignationFailure::Uncited => "uncited",
    };
    // Ops log "pump P-7 lost pressure".
    let refusal = ComposeRefusal::unresolved(
        path("facts[1].roles[2]"),
        RefusalDetail::Role {
            relation: Some(words("lose")),
            slot: StructuralSlot::Subject,
            label: ReferenceLabelView::Described,
            words: Some(words("pump P-7")),
            cause,
        },
    );
    assert_eq!(wire(&refusal)["detail"]["cause"], json!(name));
}

#[test]
fn a_link_refusal_and_a_refusal_without_detail_read_back_on_the_wire() {
    for (cause, name) in [
        (LinkFailure::NoWindowFact, "no_window_fact"),
        (LinkFailure::NoPriorFact, "no_prior_fact"),
    ] {
        let refusal = ComposeRefusal::unresolved(
            path("facts[1].links"),
            RefusalDetail::Link {
                relation: Some(words("appeal")),
                cause,
            },
        );
        assert_eq!(
            wire(&refusal)["detail"],
            json!({"kind": "link", "relation": "appeal", "cause": name})
        );
    }
    let quote = ComposeRefusal::new(ComposeReason::QuoteNotFound, path("facts[1].quote")).unwrap();
    assert_eq!(
        wire(&quote),
        json!({"reason": "quote_not_found", "path": "facts[1].quote", "detail": null})
    );
    assert_eq!(quote.detail(), None);
    assert!(
        ComposeRefusal::new(ComposeReason::InvalidReference, path("facts[0].roles[0]")).is_err(),
        "invalid_reference always records what it refused"
    );
}

#[test]
fn a_refusal_detail_that_disagrees_with_its_reason_is_refused() {
    let refusal = read_refusal("invalid_reference", &role_detail()).unwrap();
    assert_eq!(refusal.reason(), ComposeReason::InvalidReference);
    assert!(matches!(
        refusal.detail(),
        Some(RefusalDetail::Role {
            cause: DesignationFailure::Uncited,
            ..
        })
    ));
    assert!(read_refusal("invalid_reference", &Value::Null).is_err());
    assert!(read_refusal("quote_not_found", &role_detail()).is_err());
    assert!(
        serde_json::from_value::<ComposeRefusal>(json!({
            "reason": "quote_not_found", "path": "facts[1].quote",
        }))
        .is_err(),
        "a refusal without its detail field is refused"
    );
    assert!(serde_json::from_value::<ComposeRefusal>(json!({
        "reason": "quote_not_found", "path": "facts[1].quote", "detail": null, "fact": null,
    }))
    .is_err());
}

#[test]
fn a_malformed_refusal_detail_is_refused() {
    let malformed = |field: &str, value: Value| {
        let mut detail = role_detail();
        detail[field] = value;
        read_refusal("invalid_reference", &detail).is_err()
    };
    assert!(malformed("words", json!(" Ilse Varga")));
    assert!(malformed("words", json!("Ilse Varga\u{3000}")));
    assert!(malformed("words", json!("   ")));
    assert!(malformed("words", json!("")));
    assert!(malformed("words", json!("x".repeat(256))));
    assert!(!malformed("words", json!("x".repeat(255))));
    // 128 two-byte characters are 256 bytes.
    assert!(malformed("words", json!("é".repeat(128))));
    assert!(malformed("relation", json!("")));
    assert!(malformed("cause", json!("unknown")));
    // A designation the composer can canonicalize is never refused.
    for removed in [
        "blank",
        "named_without_name",
        "described_with_name",
        "undesignated",
    ] {
        assert!(malformed("cause", json!(removed)), "{removed}");
    }
    // A placement failure is an opening, never a refusal cause.
    assert!(malformed("cause", json!("no_referent")));
    assert!(malformed("slot", json!("nowhere")));
    assert!(malformed("label", json!("someone")));
    assert!(malformed("kind", json!("person")));
    assert!(malformed("extra", json!(1)));
    for field in ["cause", "relation", "words", "slot", "label", "kind"] {
        let mut missing = role_detail();
        missing.as_object_mut().unwrap().remove(field);
        assert!(
            read_refusal("invalid_reference", &missing).is_err(),
            "{field}"
        );
    }
    let link = json!({"kind": "link", "relation": "appeal", "cause": "no_window_fact"});
    assert!(read_refusal("invalid_reference", &link).is_ok());
    for field in ["relation", "cause"] {
        let mut missing = link.clone();
        missing.as_object_mut().unwrap().remove(field);
        assert!(
            read_refusal("invalid_reference", &missing).is_err(),
            "{field}"
        );
    }
    let mut designated_link = link;
    designated_link["cause"] = json!("uncited");
    assert!(read_refusal("invalid_reference", &designated_link).is_err());
}

fn opened(
    key: Option<ReferentKey>,
    spelled: Option<&str>,
    cause: PlacementFailure,
) -> OpenedRoleView {
    OpenedRoleView::new(
        0,
        path("facts[0].roles[0]"),
        StructuralSlot::Subject,
        ReferenceLabelView::Described,
        key,
        spelled.map(words),
        cause,
    )
    .unwrap()
}

fn opened_row() -> Value {
    json!({
        "ordinal": 0, "path": "facts[0].roles[0]", "slot": "subject",
        "label": "described", "key": "description", "words": "standby generator",
        "cause": "no_identity",
    })
}

#[test]
fn an_opened_role_names_its_key_kind_words_and_placement_cause_on_the_wire() {
    // Ops log "the standby generator tripped", no identity declared.
    let generator = opened(
        Some(ReferentKey::Description),
        Some("standby generator"),
        PlacementFailure::NoIdentity,
    );
    assert_eq!(wire(&generator), opened_row());
    assert_eq!(generator.key(), Some(ReferentKey::Description));
    assert_eq!(generator.words().unwrap().as_str(), "standby generator");
    // Chat "They are so cute", kept as its words.
    let they = OpenedRoleView::new(
        2,
        path("facts[2].roles[0]"),
        StructuralSlot::Subject,
        ReferenceLabelView::ProForm,
        None,
        Some(words("They")),
        PlacementFailure::NoReferent,
    )
    .unwrap();
    assert_eq!(
        wire(&they),
        json!({
            "ordinal": 2, "path": "facts[2].roles[0]", "slot": "subject",
            "label": "pro_form", "key": null, "words": "They", "cause": "no_referent",
        })
    );
    let wordless = opened(None, None, PlacementFailure::NoMembers);
    let json = wire(&wordless);
    assert_eq!((&json["key"], &json["words"]), (&Value::Null, &Value::Null));
    // Lab note in German: a named nurse the context contradicts.
    let nurse = opened(
        Some(ReferentKey::Name),
        Some("Schwester Jürgensen"),
        PlacementFailure::Contradicted,
    );
    assert_eq!(wire(&nurse)["key"], json!("name"));
    for (cause, name) in [
        (PlacementFailure::NoAgent, "no_agent"),
        (PlacementFailure::NoIdentity, "no_identity"),
        (PlacementFailure::Contradicted, "contradicted"),
        (PlacementFailure::NoReferent, "no_referent"),
        (PlacementFailure::NoMembers, "no_members"),
    ] {
        let row = opened(
            Some(ReferentKey::Description),
            Some("presiding judge"),
            cause,
        );
        assert_eq!(wire(&row)["cause"], json!(name));
    }
    assert!(
        OpenedRoleView::new(
            0,
            path("facts[0].roles[0]"),
            StructuralSlot::Subject,
            ReferenceLabelView::Named,
            Some(ReferentKey::Name),
            None,
            PlacementFailure::NoIdentity,
        )
        .is_err(),
        "a key always carries its words"
    );
}

#[test]
fn a_malformed_opened_role_is_refused_on_the_wire() {
    assert!(serde_json::from_value::<OpenedRoleView>(opened_row()).is_ok());
    let malformed = |field: &str, value: Value| {
        let mut bad = opened_row();
        bad[field] = value;
        serde_json::from_value::<OpenedRoleView>(bad).is_err()
    };
    // A key with no words.
    assert!(malformed("words", Value::Null));
    assert!(malformed("words", json!(" standby generator")));
    assert!(malformed("words", json!("")));
    assert!(malformed("key", json!("words")));
    assert!(malformed("cause", json!("uncited")));
    assert!(malformed("path", json!("facts[0].nowhere")));
    assert!(malformed("slot", json!("nowhere")));
    assert!(malformed("label", json!("someone")));
    assert!(malformed("extra", json!(true)));
    for field in ["key", "words", "cause", "ordinal", "path", "slot", "label"] {
        let mut missing = opened_row();
        missing.as_object_mut().unwrap().remove(field);
        assert!(
            serde_json::from_value::<OpenedRoleView>(missing).is_err(),
            "{field}"
        );
    }
}

fn completed_compose(opened: Option<Value>) -> Value {
    let mut completed = json!({
        "used": {"rows": [], "total": 0, "returned": 0},
        "unused": {"rows": [], "total": 0, "returned": 0},
        "outcomes": {"rows": [{"ordinal": 1, "outcome": "decoded"}], "total": 1, "returned": 1},
    });
    if let Some(opened) = opened {
        completed["opened"] = opened;
    }
    json!({"completed": completed})
}

#[test]
fn a_completed_compose_receipt_carries_its_opened_roles() {
    let receipt: ComposeReceiptView = serde_json::from_value(completed_compose(Some(json!({
        "rows": [opened_row()], "total": 3, "returned": 1,
    }))))
    .unwrap();
    let ComposeReceiptView::Completed { opened, .. } = &receipt else {
        panic!("expected a completed composition");
    };
    assert_eq!((opened.total(), opened.returned()), (3, 1));
    assert_eq!(opened.rows()[0].cause(), PlacementFailure::NoIdentity);
    assert_eq!(
        &from_cbor_bytes::<ComposeReceiptView>(&to_cbor_bytes(&receipt)).unwrap(),
        &receipt
    );
    assert!(
        serde_json::from_value::<ComposeReceiptView>(completed_compose(None)).is_err(),
        "a completed composition without opened roles is refused"
    );
    for counts in [
        json!({"rows": [opened_row()], "total": 0, "returned": 1}),
        json!({"rows": [opened_row()], "total": 1, "returned": 0}),
        json!({"rows": vec![opened_row(); 65], "total": 65, "returned": 65}),
        json!({"rows": [], "total": 0}),
    ] {
        assert!(
            serde_json::from_value::<ComposeReceiptView>(completed_compose(Some(counts.clone())))
                .is_err(),
            "{counts}"
        );
    }
    let full = json!({"rows": vec![opened_row(); 64], "total": 70, "returned": 64});
    assert!(serde_json::from_value::<ComposeReceiptView>(completed_compose(Some(full))).is_ok());
}

#[test]
fn an_inspected_compose_receipt_pages_its_outcomes_and_carries_opened_roles_whole() {
    let inspected = json!({"completed": {
        "used": {"rows": [], "total": 0},
        "unused": {"rows": [], "total": 0},
        "outcomes": {"rows": [{"ordinal": 1, "outcome": "decoded"}], "total": 1},
        "opened": {"rows": [opened_row()], "total": 1, "returned": 1},
    }});
    let receipt: ComposeReceiptView<InspectPage<u32>, InspectPage<ComposeReceiptRowView>> =
        serde_json::from_value(inspected.clone()).unwrap();
    let ComposeReceiptView::Completed { opened, .. } = &receipt else {
        panic!("expected a completed composition");
    };
    assert_eq!(opened.rows().len(), 1);
    let mut paged = inspected;
    paged["completed"]["opened"] = json!({"rows": [opened_row()], "total": 1});
    assert!(serde_json::from_value::<
        ComposeReceiptView<InspectPage<u32>, InspectPage<ComposeReceiptRowView>>,
    >(paged)
    .is_err());
}

#[test]
fn a_role_description_is_a_fact_field_path() {
    let description: FactFieldPath = "facts[3].roles[1].description".parse().unwrap();
    assert_eq!(description.as_str(), "facts[3].roles[1].description");
    assert!("facts[511].roles[65535].description"
        .parse::<FactFieldPath>()
        .is_ok());
    assert!("facts[0].description".parse::<FactFieldPath>().is_err());
}

#[test]
fn a_role_same_as_claim_is_a_fact_field_path() {
    let same_as: FactFieldPath = "facts[2].roles[1].same_as".parse().unwrap();
    assert_eq!(same_as.as_str(), "facts[2].roles[1].same_as");
    assert!("facts[511].roles[65535].same_as"
        .parse::<FactFieldPath>()
        .is_ok());
    assert!("facts[0].same_as".parse::<FactFieldPath>().is_err());
    assert!("facts[0].circumstances[0].same_as"
        .parse::<FactFieldPath>()
        .is_err());
    assert!("facts[0].roles[0].holder.same_as"
        .parse::<FactFieldPath>()
        .is_err());
    assert!("facts[0].circumstances[0].description"
        .parse::<FactFieldPath>()
        .is_err());
}
