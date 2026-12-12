//! Feature: typed-graph ENTITY verbs on an exact space — create is idempotent
//! by name, every mutation after create is refused, and a never-created space
//! refuses the create itself.
//!
//! Integration tests against a real server, gated on `BRAIN_SDK_IT_DATA` (see
//! `scripts/it-server.sh`). Each test mints a fresh, isolated agent.

#[path = "../common/mod.rs"]
mod common;

use brain_db_sdk::wire::types::{
    EntityCreateRequest, EntityGetRequest, EntityMergeRequest, EntityRenameRequest,
    EntityTombstoneRequest, EntityUnmergeRequest, EntityUpdateRequest,
};
use brain_db_sdk::BrainError;

fn create(name: &str) -> EntityCreateRequest {
    EntityCreateRequest {
        act_as: None,
        entity_type_id: 1,
        canonical_name: name.to_string(),
        aliases: vec![],
        attributes_blob: vec![],
        session_id: 0,
    }
}

/// Assert `result` is the exact-space refusal for `verb`.
fn assert_refused<T: std::fmt::Debug>(verb: &str, result: Result<T, BrainError>) {
    let err = result.expect_err(verb);
    assert!(
        err.is_unsupported_on_exact_space(),
        "{verb} is refused on an exact space, got {err:?}"
    );
}

#[tokio::test]
async fn create_returns_the_existing_id_for_a_same_name_entity() {
    let Some(it) = common::It::from_env() else {
        return common::skip("create_returns_the_existing_id_for_a_same_name_entity");
    };
    let (client, _agent) = it.connect_fresh().await;
    let name = common::unique_name("ada");

    let first = client
        .create_entity(&create(&name), &brain_db_sdk::CallOptions::default())
        .await
        .expect("create")
        .value
        .entity_id;
    let second = client
        .create_entity(&create(&name), &brain_db_sdk::CallOptions::default())
        .await
        .expect("a same-name create succeeds")
        .value
        .entity_id;
    assert_eq!(second, first, "a same-name create returns the existing id");

    let fetched = client
        .get_entity(
            &EntityGetRequest {
                entity_id: first,
                act_as: None,
            },
            &brain_db_sdk::CallOptions::default(),
        )
        .await
        .expect("get")
        .value
        .entity;
    assert_eq!(fetched.canonical_name.as_deref(), Some(name.as_str()));
    client.close().await.expect("close");
}

#[tokio::test]
async fn update_rename_and_tombstone_are_refused() {
    let Some(it) = common::It::from_env() else {
        return common::skip("update_rename_and_tombstone_are_refused");
    };
    let (client, _agent) = it.connect_fresh().await;
    let name = common::unique_name("ada");

    let id = client
        .create_entity(&create(&name), &brain_db_sdk::CallOptions::default())
        .await
        .expect("create")
        .value
        .entity_id;

    assert_refused(
        "ENTITY_UPDATE",
        client
            .update_entity(
                &EntityUpdateRequest {
                    entity_id: id,
                    canonical_name: "Ada Lovelace".to_string(),
                    aliases: vec!["Ada".to_string()],
                    attributes_blob: b"role=mathematician".to_vec(),
                    act_as: None,
                },
                &brain_db_sdk::CallOptions {
                    idempotency_key: Some(*uuid::Uuid::now_v7().as_bytes()),
                    ..Default::default()
                },
            )
            .await,
    );
    assert_refused(
        "ENTITY_RENAME",
        client
            .rename_entity(
                &EntityRenameRequest {
                    entity_id: id,
                    new_canonical_name: "Countess Lovelace".to_string(),
                    move_to_alias: true,
                    act_as: None,
                },
                &brain_db_sdk::CallOptions {
                    idempotency_key: Some(*uuid::Uuid::now_v7().as_bytes()),
                    ..Default::default()
                },
            )
            .await,
    );
    assert_refused(
        "ENTITY_TOMBSTONE",
        client
            .tombstone_entity(
                &EntityTombstoneRequest {
                    entity_id: id,
                    reason: "test cleanup".to_string(),
                    act_as: None,
                },
                &brain_db_sdk::CallOptions {
                    idempotency_key: Some(*uuid::Uuid::now_v7().as_bytes()),
                    ..Default::default()
                },
            )
            .await,
    );

    // The refusals changed nothing: the entity still carries its created name.
    let fetched = client
        .get_entity(
            &EntityGetRequest {
                entity_id: id,
                act_as: None,
            },
            &brain_db_sdk::CallOptions::default(),
        )
        .await
        .expect("get after refusals")
        .value
        .entity;
    assert_eq!(fetched.canonical_name.as_deref(), Some(name.as_str()));
    client.close().await.expect("close");
}

#[tokio::test]
async fn merge_and_unmerge_are_refused() {
    let Some(it) = common::It::from_env() else {
        return common::skip("merge_and_unmerge_are_refused");
    };
    let (client, _agent) = it.connect_fresh().await;

    let survivor = client
        .create_entity(
            &create(&common::unique_name("nyc")),
            &brain_db_sdk::CallOptions::default(),
        )
        .await
        .expect("create a")
        .value
        .entity_id;
    let merged = client
        .create_entity(
            &create(&common::unique_name("new-york-city")),
            &brain_db_sdk::CallOptions::default(),
        )
        .await
        .expect("create b")
        .value
        .entity_id;
    assert_ne!(survivor, merged, "distinct names are distinct entities");

    assert_refused(
        "ENTITY_MERGE",
        client
            .merge_entities(
                &EntityMergeRequest {
                    survivor,
                    merged,
                    confidence: 0.95,
                    reason: "same city".to_string(),
                    act_as: None,
                },
                &brain_db_sdk::CallOptions {
                    idempotency_key: Some(*uuid::Uuid::now_v7().as_bytes()),
                    ..Default::default()
                },
            )
            .await,
    );
    assert_refused(
        "ENTITY_UNMERGE",
        client
            .unmerge_entity(
                &EntityUnmergeRequest {
                    merged_entity: merged,
                    act_as: None,
                },
                &brain_db_sdk::CallOptions {
                    idempotency_key: Some(*uuid::Uuid::now_v7().as_bytes()),
                    ..Default::default()
                },
            )
            .await,
    );
    client.close().await.expect("close");
}

#[tokio::test]
async fn a_never_created_space_refuses_entity_create() {
    let Some(it) = common::It::from_env() else {
        return common::skip("a_never_created_space_refuses_entity_create");
    };
    let (client, _agent) = it.connect_fresh_uncreated().await;

    let err = client
        .create_entity(
            &create(&common::unique_name("ghost")),
            &brain_db_sdk::CallOptions::default(),
        )
        .await
        .expect_err("a never-created space refuses ENTITY_CREATE");
    assert!(err.is_space_not_found(), "got {err:?}");
    client.close().await.expect("close");
}
