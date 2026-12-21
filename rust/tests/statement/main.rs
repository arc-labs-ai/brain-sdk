//! Feature: typed-graph STATEMENT verbs on an exact space — supersede extends
//! the claim's history chain, tombstone withdraws it, and a new statement
//! stands beside an earlier one.
//!
//! Integration tests against a real server, gated on `BRAIN_SDK_IT_DATA` (see
//! `scripts/it-server.sh`). Each test mints a fresh, isolated agent and its own
//! subject entity, so the version chain it inspects is entirely its own.

#[path = "../common/mod.rs"]
mod common;

use brain_db_sdk::wire::types::{
    EntityCreateRequest, EvidenceRefWire, StatementCreateRequest, StatementGetRequest,
    StatementHistoryRequest, StatementKindWire, StatementObjectWire, StatementSupersedeRequest,
    StatementTombstoneRequest, StatementValueWire, WireUuid,
};
use brain_db_sdk::BrainClient;

async fn subject_entity(client: &BrainClient) -> WireUuid {
    client
        .create_entity(
            &EntityCreateRequest {
                act_as: None,
                entity_type_id: 1,
                canonical_name: common::unique_name("ada"),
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
        .expect("create subject entity")
        .value
        .entity_id
}

fn fact(subject: WireUuid, object: &str, evidence: &[[u8; 16]]) -> StatementCreateRequest {
    StatementCreateRequest {
        act_as: None,
        kind: StatementKindWire::Fact,
        subject,
        predicate: "org:works_on".to_string(),
        object: StatementObjectWire::Value(StatementValueWire::Text(object.to_string())),
        confidence: 0.9,
        evidence: EvidenceRefWire::Inline(evidence.to_vec()),
        extractor_id: 0,
        valid_from_unix_nanos: 0,
        valid_to_unix_nanos: u64::MAX,
        event_at_unix_nanos: 0,
        schema_version: 1,
        session_id: 0,
    }
}

/// Call options carrying a fresh idempotency key, as every edit verb takes.
fn keyed() -> brain_db_sdk::CallOptions {
    brain_db_sdk::CallOptions {
        idempotency_key: Some(*uuid::Uuid::now_v7().as_bytes()),
        ..Default::default()
    }
}

#[tokio::test]
async fn supersede_extends_the_history_chain() {
    let Some(it) = common::It::from_env() else {
        return common::skip("supersede_extends_the_history_chain");
    };
    let (client, _agent) = it.connect_fresh().await;
    let subject = subject_entity(&client).await;
    let evidence = common::evidence_memories(&client, 1).await;

    let first = client
        .create_statement(
            &fact(subject, "brain", &evidence),
            &brain_db_sdk::CallOptions::default(),
        )
        .await
        .expect("create")
        .value;

    let superseded = client
        .supersede_statement(
            &StatementSupersedeRequest {
                old_statement_id: first.statement_id,
                new_statement: fact(subject, "brain-db", &evidence),
                act_as: None,
            },
            &keyed(),
        )
        .await
        .expect("STATEMENT_SUPERSEDE commits")
        .value;
    assert_ne!(superseded.new_statement_id, first.statement_id);
    assert_eq!(superseded.version, 2);
    assert_eq!(superseded.chain_root, first.chain_root);

    let history = client
        .statement_history(
            &StatementHistoryRequest {
                anchor_id: first.statement_id,
                include_tombstoned: true,
                // `0` is not "server default" — STATEMENT_HISTORY rejects it with
                // "limit must be in 1..=1000". Matches the Python SDK's default.
                limit: 100,
                cursor: Vec::new(),
                act_as: None,
            },
            &brain_db_sdk::CallOptions::default(),
        )
        .await
        .expect("history");
    let objects: Vec<String> = history
        .value
        .iter()
        .filter_map(|s| match &s.object {
            StatementObjectWire::Value(StatementValueWire::Text(t)) => Some(t.clone()),
            _ => None,
        })
        .collect();
    assert_eq!(objects.len(), 2, "history holds both versions: {objects:?}");
    assert!(
        objects.iter().any(|o| o == "brain") && objects.iter().any(|o| o == "brain-db"),
        "history holds both versions: {objects:?}"
    );
    client.close().await.expect("close");
}

#[tokio::test]
async fn tombstone_withdraws_the_claim() {
    let Some(it) = common::It::from_env() else {
        return common::skip("tombstone_withdraws_the_claim");
    };
    let (client, _agent) = it.connect_fresh().await;
    let subject = subject_entity(&client).await;
    let evidence = common::evidence_memories(&client, 1).await;

    let claim = client
        .create_statement(
            &fact(subject, "brain", &evidence),
            &brain_db_sdk::CallOptions::default(),
        )
        .await
        .expect("create")
        .value;
    let tombstoned = client
        .tombstone_statement(
            &StatementTombstoneRequest {
                statement_id: claim.statement_id,
                reason: 1,
                reason_message: "superseded by hand".to_string(),
                act_as: None,
            },
            &keyed(),
        )
        .await
        .expect("STATEMENT_TOMBSTONE commits")
        .value;
    assert!(tombstoned.tombstoned_at_unix_nanos > 0);

    let withdrawn = client
        .get_statement(
            &StatementGetRequest {
                statement_id: claim.statement_id,
                follow_supersession: false,
                act_as: None,
            },
            &brain_db_sdk::CallOptions::default(),
        )
        .await
        .expect("get after tombstone")
        .value
        .statement;
    assert!(withdrawn.tombstoned, "got {withdrawn:?}");
    client.close().await.expect("close");
}

#[tokio::test]
async fn a_new_statement_stands_beside_an_earlier_one() {
    let Some(it) = common::It::from_env() else {
        return common::skip("a_new_statement_stands_beside_an_earlier_one");
    };
    let (client, _agent) = it.connect_fresh().await;
    let subject = subject_entity(&client).await;
    let evidence = common::evidence_memories(&client, 1).await;

    let first = client
        .create_statement(
            &fact(subject, "two", &evidence),
            &brain_db_sdk::CallOptions::default(),
        )
        .await
        .expect("create")
        .value;
    let second = client
        .create_statement(
            &fact(subject, "three", &evidence),
            &brain_db_sdk::CallOptions::default(),
        )
        .await
        .expect("a second statement is accepted")
        .value;
    assert_ne!(second.statement_id, first.statement_id);
    client.close().await.expect("close");
}
