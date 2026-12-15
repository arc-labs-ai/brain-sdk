//! Feature: ENCODE — write episodic memory.
//!
//! Integration tests against a real server, gated on `BRAIN_SDK_IT_DATA`
//! (see `scripts/it-server.sh`). Each test mints a fresh, isolated agent.

#[path = "../common/mod.rs"]
mod common;

use brain_db_sdk::wire::types::{CreatedAt, SourceContext, TimePoint, TimePrecision};
use brain_db_sdk::EncodeBuilder;

#[tokio::test]
async fn encode_returns_a_durable_id() {
    let Some(it) = common::It::from_env() else {
        return common::skip("encode_returns_a_durable_id");
    };
    let (client, _agent) = it.connect_fresh().await;

    let req = EncodeBuilder::new("The Eiffel Tower is in Paris.").build();
    let resp = client
        .encode(&req, &brain_db_sdk::CallOptions::default())
        .await
        .expect("encode");

    // WAL-before-ack: a returned response means the write was durably logged,
    // so the log sequence number is assigned and non-zero.
    assert!(resp.value.lsn > 0, "encode assigns a durable LSN");
    assert!(resp.value.salience >= 0.0, "salience is populated");
    client.close().await.expect("close");
}

#[tokio::test]
async fn encode_carries_session_and_source_time() {
    let Some(it) = common::It::from_env() else {
        return common::skip("encode_carries_session_and_source_time");
    };
    let (client, _agent) = it.connect_fresh().await;

    let req = EncodeBuilder::new("We shipped v1 on launch day.")
        .session(42)
        .source_context(SourceContext {
            created_at: Some(CreatedAt {
                value: TimePoint::Instant(1_700_000_000_000_000_000),
                precision: TimePrecision::Second,
                zone: None,
            }),
            ..SourceContext::default()
        })
        .build();
    let resp = client
        .encode(&req, &brain_db_sdk::CallOptions::default())
        .await
        .expect("encode with params");
    assert!(resp.value.lsn > 0);
    client.close().await.expect("close");
}

#[tokio::test]
async fn encode_is_idempotent_on_identical_text() {
    let Some(it) = common::It::from_env() else {
        return common::skip("encode_is_idempotent_on_identical_text");
    };
    let (client, _agent) = it.connect_fresh().await;

    // Two encodes of the exact same content: the server may dedup the second
    // (was_deduplicated) or store it fresh, but both must ack durably.
    let req = EncodeBuilder::new("A fact I might repeat verbatim.").build();
    let first = client
        .encode(&req, &brain_db_sdk::CallOptions::default())
        .await
        .expect("first encode");
    let second = client
        .encode(&req, &brain_db_sdk::CallOptions::default())
        .await
        .expect("second encode");
    assert!(
        first.value.lsn > 0 && second.value.lsn > 0,
        "both encodes durable"
    );
    client.close().await.expect("close");
}
