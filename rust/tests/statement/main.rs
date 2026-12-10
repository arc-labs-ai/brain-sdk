//! Feature: typed-graph STATEMENT verbs on an exact space — create → history;
//! supersede, tombstone and retract are refused, and a claim is corrected by
//! creating a new statement.
//!
//! Integration tests against a real server, gated on `BRAIN_SDK_IT_DATA` (see
//! `scripts/it-server.sh`). Each test mints a fresh, isolated agent and its own
//! subject entity, so the version chain it inspects is entirely its own.

#[path = "../common/mod.rs"]
mod common;

use brain_db_sdk::wire::types::{
    EntityCreateRequest, EvidenceRefWire, StatementCreateRequest, StatementHistoryRequest,
    StatementKindWire, StatementObjectWire, StatementRetractRequest, StatementSupersedeRequest,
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

#[tokio::test]
async fn supersede_and_tombstone_are_refused() {
    let Some(it) = common::It::from_env() else {
        return common::skip("supersede_and_tombstone_are_refused");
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
        .expect("create");

    let err = client
        .supersede_statement(
            &StatementSupersedeRequest {
                old_statement_id: first.value.statement_id,
                new_statement: fact(subject, "brain-db", &evidence),
                act_as: None,
            },
            &brain_db_sdk::CallOptions {
                idempotency_key: Some(*uuid::Uuid::now_v7().as_bytes()),
                ..Default::default()
            },
        )
        .await
        .expect_err("STATEMENT_SUPERSEDE is refused");
    assert!(err.is_unsupported_on_exact_space(), "got {err:?}");

    let err = client
        .tombstone_statement(
            &StatementTombstoneRequest {
                statement_id: first.value.statement_id,
                reason: 1,
                reason_message: "superseded by hand".to_string(),
                act_as: None,
            },
            &brain_db_sdk::CallOptions {
                idempotency_key: Some(*uuid::Uuid::now_v7().as_bytes()),
                ..Default::default()
            },
        )
        .await
        .expect_err("STATEMENT_TOMBSTONE is refused");
    assert!(err.is_unsupported_on_exact_space(), "got {err:?}");

    // The refusals changed nothing: the chain holds only the original claim.
    let history = client
        .statement_history(
            &StatementHistoryRequest {
                anchor_id: first.value.statement_id,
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
    assert_eq!(objects, ["brain"], "history holds only the original object");
    client.close().await.expect("close");
}

#[tokio::test]
async fn retract_is_refused() {
    let Some(it) = common::It::from_env() else {
        return common::skip("retract_is_refused");
    };
    let (client, _agent) = it.connect_fresh().await;
    let subject = subject_entity(&client).await;
    let evidence = common::evidence_memories(&client, 1).await;

    let claim = client
        .create_statement(
            &fact(subject, "two", &evidence),
            &brain_db_sdk::CallOptions::default(),
        )
        .await
        .expect("create");
    let err = client
        .retract_statement(
            &StatementRetractRequest {
                statement_id: claim.value.statement_id,
                reason: 1,
                reason_message: "was wrong".to_string(),
                act_as: None,
            },
            &brain_db_sdk::CallOptions {
                idempotency_key: Some(*uuid::Uuid::now_v7().as_bytes()),
                ..Default::default()
            },
        )
        .await
        .expect_err("STATEMENT_RETRACT is refused");
    assert!(err.is_unsupported_on_exact_space(), "got {err:?}");

    // A claim on a space is corrected by creating a new statement.
    client
        .create_statement(
            &fact(subject, "three", &evidence),
            &brain_db_sdk::CallOptions::default(),
        )
        .await
        .expect("a correcting statement is accepted");
    client.close().await.expect("close");
}
