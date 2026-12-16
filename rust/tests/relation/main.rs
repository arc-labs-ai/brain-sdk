//! Feature: typed-graph RELATION verbs on an exact space — create with 1-8
//! evidence memories → get → traverse; supersede, tombstone and a create with
//! properties are refused.
//!
//! Integration tests against a real server, gated on `BRAIN_SDK_IT_DATA`
//! (see `scripts/it-server.sh`). Each test mints a fresh, isolated agent.

#[path = "../common/mod.rs"]
mod common;

use brain_db_sdk::wire::types::{
    EntityCreateRequest, EvidenceRefWire, RelationCreateRequest, RelationGetRequest,
    RelationIdentity, RelationSupersedeRequest, RelationTombstoneRequest, RelationTraverseRequest,
    RelationView, ValidityFilterWire, WireUuid,
};
use brain_db_sdk::{memory_id_bytes, BrainClient, EncodeBuilder};

const RELATION_TYPE: &str = "org:collaborated_with";

async fn entity(client: &BrainClient, stem: &str) -> WireUuid {
    client
        .create_entity(
            &EntityCreateRequest {
                act_as: None,
                entity_type_id: 1,
                canonical_name: common::unique_name(stem),
                aliases: vec![],
                attributes_blob: vec![],
                session_id: 0,
            },
            &brain_db_sdk::CallOptions {
                idempotency_key: Some(*uuid::Uuid::now_v7().as_bytes()),
                ..Default::default()
            },
        )
        .await
        .expect("create entity")
        .value
        .entity_id
}

fn relation(from: WireUuid, to: WireUuid, evidence: Vec<[u8; 16]>) -> RelationCreateRequest {
    RelationCreateRequest {
        act_as: None,
        relation_type: RELATION_TYPE.to_string(),
        definition: None,
        from_entity: from,
        to_entity: to,
        properties_blob: vec![],
        session_id: 0,
        evidence: EvidenceRefWire::Inline(evidence),
        extractor_id: 0,
        confidence: 0.8,
        valid_from_unix_nanos: 0,
        valid_to_unix_nanos: u64::MAX,
    }
}

#[tokio::test]
async fn create_get_then_supersede_and_tombstone_are_refused() {
    let Some(it) = common::It::from_env() else {
        return common::skip("create_get_then_supersede_and_tombstone_are_refused");
    };
    let (client, _agent) = it.connect_fresh().await;
    let a = entity(&client, "ada").await;
    let b = entity(&client, "babbage").await;
    let evidence = common::evidence_memories(&client, 2).await;

    let rel = client
        .create_relation(
            &relation(a, b, evidence.clone()),
            &brain_db_sdk::CallOptions::default(),
        )
        .await
        .expect("create relation");

    let got = client
        .get_relation(
            &RelationGetRequest {
                relation_id: rel.value.relation_id,
                follow_supersession: false,
                act_as: None,
            },
            &brain_db_sdk::CallOptions::default(),
        )
        .await
        .expect("get relation");
    let RelationView::Typed(relation_view) = got.value.relation else {
        panic!("expected a typed relation");
    };
    assert_eq!(relation_view.identity.relation_type, RELATION_TYPE);

    let err = client
        .supersede_relation(
            &RelationSupersedeRequest {
                old_relation_id: rel.value.relation_id,
                new_relation: relation(a, b, evidence),
                act_as: None,
            },
            &brain_db_sdk::CallOptions {
                idempotency_key: Some(*uuid::Uuid::now_v7().as_bytes()),
                ..Default::default()
            },
        )
        .await
        .expect_err("RELATION_SUPERSEDE is refused");
    assert!(err.is_unsupported_on_exact_space(), "got {err:?}");

    let err = client
        .tombstone_relation(
            &RelationTombstoneRequest {
                relation_id: rel.value.relation_id,
                reason: 2,
                reason_message: "test cleanup".to_string(),
                act_as: None,
            },
            &brain_db_sdk::CallOptions {
                idempotency_key: Some(*uuid::Uuid::now_v7().as_bytes()),
                ..Default::default()
            },
        )
        .await
        .expect_err("RELATION_TOMBSTONE is refused");
    assert!(err.is_unsupported_on_exact_space(), "got {err:?}");

    // The refusals changed nothing: the relation is still readable.
    client
        .get_relation(
            &RelationGetRequest {
                relation_id: rel.value.relation_id,
                follow_supersession: true,
                act_as: None,
            },
            &brain_db_sdk::CallOptions::default(),
        )
        .await
        .expect("get after refusals");
    client.close().await.expect("close");
}

#[tokio::test]
async fn create_needs_one_to_eight_evidence_memories_and_no_properties() {
    let Some(it) = common::It::from_env() else {
        return common::skip("create_needs_one_to_eight_evidence_memories_and_no_properties");
    };
    let (client, _agent) = it.connect_fresh().await;
    let a = entity(&client, "ada").await;
    let b = entity(&client, "babbage").await;
    let evidence = common::evidence_memories(&client, 8).await;

    client
        .create_relation(
            &relation(a, b, evidence.clone()),
            &brain_db_sdk::CallOptions::default(),
        )
        .await
        .expect("eight evidence memories are accepted");

    client
        .create_relation(
            &relation(a, b, vec![]),
            &brain_db_sdk::CallOptions::default(),
        )
        .await
        .expect_err("a relation without evidence is refused");

    let mut nine = evidence.clone();
    nine.push(*uuid::Uuid::now_v7().as_bytes());
    client
        .create_relation(&relation(a, b, nine), &brain_db_sdk::CallOptions::default())
        .await
        .expect_err("a relation with nine evidence ids is refused");

    let mut with_properties = relation(a, b, vec![evidence[0]]);
    with_properties.properties_blob = b"since=1833".to_vec();
    let err = client
        .create_relation(&with_properties, &brain_db_sdk::CallOptions::default())
        .await
        .expect_err("RELATION_CREATE with properties is refused");
    assert!(err.is_unsupported_on_exact_space(), "got {err:?}");
    client.close().await.expect("close");
}

#[tokio::test]
async fn traverse_from_entity() {
    let Some(it) = common::It::from_env() else {
        return common::skip("traverse_from_entity");
    };
    let (client, _agent) = it.connect_fresh().await;
    let a = entity(&client, "ada").await;
    let b = entity(&client, "babbage").await;
    let encoded = client
        .encode(
            &EncodeBuilder::new(common::unique_name("ada worked with babbage")).build(),
            &brain_db_sdk::CallOptions::default(),
        )
        .await
        .expect("encode evidence");
    let rel = client
        .create_relation(
            &relation(a, b, vec![memory_id_bytes(encoded.value.memory_id)]),
            &brain_db_sdk::CallOptions::default(),
        )
        .await
        .expect("create relation");

    // Walk outgoing edges from `a`; the one edge a→b is the whole graph.
    let paths = client
        .traverse_relations(
            &RelationTraverseRequest {
                start_entity: a,
                relation_types: vec![RELATION_TYPE.to_string()],
                direction: 0,
                max_depth: 3,
                max_nodes: 100,
                labels: Vec::new(),
                validity: ValidityFilterWire::Any,
                include_superseded: false,
                act_as: None,
            },
            &brain_db_sdk::CallOptions {
                idempotency_key: Some(*uuid::Uuid::now_v7().as_bytes()),
                ..Default::default()
            },
        )
        .await
        .expect("traverse");
    assert!(
        paths.value.iter().any(|p| p
            .steps
            .iter()
            .any(|s| matches!(&s.identity, RelationIdentity::Typed(identity) if identity.relation_id == rel.value.relation_id) && s.from == a && s.to == b)),
        "traversal reaches the neighbor across the created edge, got {paths:?}"
    );
    client.close().await.expect("close");
}
