//! Feature: typed-graph ENTITY verbs on an exact space — create is idempotent
//! by name, update, rename, tombstone, merge and unmerge commit in the space,
//! and a never-created space refuses the create itself.
//!
//! Integration tests against a real server, gated on `BRAIN_SDK_IT_DATA` (see
//! `scripts/it-server.sh`). Each test mints a fresh, isolated agent.

#[path = "../common/mod.rs"]
mod common;

use brain_db_sdk::wire::types::{
    EntityCreateRequest, EntityGetRequest, EntityMergeRequest, EntityRenameRequest,
    EntityTombstoneRequest, EntityUnmergeRequest, EntityUpdateRequest,
};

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

/// Call options carrying a fresh idempotency key, as every edit verb takes.
fn keyed() -> brain_db_sdk::CallOptions {
    brain_db_sdk::CallOptions {
        idempotency_key: Some(*uuid::Uuid::now_v7().as_bytes()),
        ..Default::default()
    }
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
async fn update_rename_and_tombstone_commit_in_the_space() {
    let Some(it) = common::It::from_env() else {
        return common::skip("update_rename_and_tombstone_commit_in_the_space");
    };
    let (client, _agent) = it.connect_fresh().await;
    let name = common::unique_name("ada");

    let id = client
        .create_entity(&create(&name), &brain_db_sdk::CallOptions::default())
        .await
        .expect("create")
        .value
        .entity_id;

    let attributes = b"role=mathematician".to_vec();
    let updated = client
        .update_entity(
            &EntityUpdateRequest {
                entity_id: id,
                canonical_name: name.clone(),
                aliases: vec!["Ada".to_string()],
                attributes_blob: attributes.clone(),
                act_as: None,
            },
            &keyed(),
        )
        .await
        .expect("ENTITY_UPDATE commits")
        .value
        .entity;
    assert_eq!(updated.entity_id, id);
    assert_eq!(updated.attributes_blob, attributes);

    let new_name = common::unique_name("countess-lovelace");
    let renamed = client
        .rename_entity(
            &EntityRenameRequest {
                entity_id: id,
                new_canonical_name: new_name.clone(),
                act_as: None,
            },
            &keyed(),
        )
        .await
        .expect("ENTITY_RENAME commits")
        .value
        .entity;
    assert_eq!(renamed.entity_id, id);
    let fetched = client
        .get_entity(
            &EntityGetRequest {
                entity_id: id,
                act_as: None,
            },
            &brain_db_sdk::CallOptions::default(),
        )
        .await
        .expect("get after rename")
        .value
        .entity;
    assert!(
        fetched.canonical_name.as_deref() == Some(new_name.as_str())
            || fetched.aliases.contains(&new_name),
        "the renamed entity answers to its new name: {fetched:?}"
    );

    let tombstoned = client
        .tombstone_entity(
            &EntityTombstoneRequest {
                entity_id: id,
                reason: "test cleanup".to_string(),
                act_as: None,
            },
            &keyed(),
        )
        .await
        .expect("ENTITY_TOMBSTONE commits")
        .value;
    assert!(tombstoned.tombstoned_at_unix_nanos > 0);
    client.close().await.expect("close");
}

#[tokio::test]
async fn merge_and_unmerge_commit_in_the_space() {
    let Some(it) = common::It::from_env() else {
        return common::skip("merge_and_unmerge_commit_in_the_space");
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

    let merge = client
        .merge_entities(
            &EntityMergeRequest {
                survivor,
                merged,
                confidence: 0.95,
                reason: "same city".to_string(),
                act_as: None,
            },
            &keyed(),
        )
        .await
        .expect("ENTITY_MERGE commits")
        .value;
    assert_ne!(merge.audit_id, [0u8; 16], "a merge names its audit row");
    assert!(merge.grace_period_seconds > 0);

    let restored = client
        .unmerge_entity(
            &EntityUnmergeRequest {
                merged_entity: merged,
                act_as: None,
            },
            &keyed(),
        )
        .await
        .expect("ENTITY_UNMERGE commits")
        .value;
    assert_eq!(restored.restored_entity_id, merged);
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
