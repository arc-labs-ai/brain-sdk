//! Feature: ENCODE_VECTOR_DIRECT — write a pre-computed embedding, bypassing
//! the server's owned embedding model.
//!
//! Integration test against a real server, gated on `BRAIN_SDK_IT_DATA` (see
//! `scripts/it-server.sh`). The vector rides the frame's trailing raw f32
//! section, not the CBOR map — the only verb in the protocol whose payload is
//! two differently-encoded regions, and so the easiest framing to get subtly
//! wrong without anything looking malformed.
//!
//! What proves the framing is the *accepting* case, not the rejecting ones.
//! Verified by dropping the trailer from the Python encoder: the wrong-length
//! cases still passed, because zero floats is also a wrong count. Only the
//! round-trip failed. A successful write can only happen if the trailer
//! arrived, carried the advertised number of f32s, and was little-endian — the
//! server checks all three. The rejection cases below prove the server
//! validates rather than accepts anything, without which the accepting case
//! would prove nothing.

#[path = "../common/mod.rs"]
mod common;

use brain_db_sdk::wire::types::{
    EncodeVectorDirectRequest, GetCapabilitiesRequest, MemoryKindWire,
};
use brain_db_sdk::EncodeBuilder;

#[tokio::test]
async fn encode_vector_direct_round_trips() {
    let Some(it) = common::It::from_env() else {
        return common::skip("encode_vector_direct_round_trips");
    };
    let (client, _agent) = it.connect_fresh().await;

    let fingerprint = fingerprint_of(&client).await;
    let dim = vector_dim_of(&client).await;

    let req = EncodeVectorDirectRequest {
        text: "A memory written with a client-supplied vector.".to_string(),
        vector: unit_vector(dim),
        model_fingerprint: fingerprint,
        session_id: 0,
        kind: MemoryKindWire::Episodic,
        salience_hint: 0.5,
        edges: vec![],
        txn_id: None,
        deduplicate: false,
        act_as: None,
        source_context: None,
    };
    let resp = client
        .encode_vector_direct(&req, &brain_db_sdk::CallOptions::default())
        .await
        .expect("encode_vector_direct");
    // Same durability contract as ENCODE: a returned response is WAL-durable.
    assert!(
        resp.value.lsn > 0,
        "direct-vector encode assigns a durable LSN"
    );
    assert!(
        resp.value.ingested_at > 0,
        "Brain assigns an ingestion time"
    );
    client.close().await.expect("close");
}

fn unit_vector(dim: usize) -> Vec<f32> {
    {
        #[allow(clippy::cast_precision_loss)] // test dimensions are < 2^24
        let inv = 1.0f32 / (dim as f32).sqrt();
        vec![inv; dim]
    }
}

fn request(fingerprint: [u8; 16], vector: Vec<f32>, label: &str) -> EncodeVectorDirectRequest {
    EncodeVectorDirectRequest {
        text: format!("{label} {}", uuid_like()),
        vector,
        model_fingerprint: fingerprint,
        session_id: 0,
        kind: MemoryKindWire::Episodic,
        salience_hint: 0.5,
        edges: vec![],
        txn_id: None,
        deduplicate: false,
        act_as: None,
        source_context: None,
    }
}

/// A per-call unique suffix so repeated runs do not dedupe into one memory.
fn uuid_like() -> String {
    uuid::Uuid::now_v7()
        .as_bytes()
        .iter()
        .fold(String::with_capacity(32), |mut s, b| {
            use std::fmt::Write as _;
            let _ = write!(s, "{b:02x}");
            s
        })
}

/// Learn the server's embedding-model fingerprint from a normal ENCODE.
async fn fingerprint_of(client: &brain_db_sdk::BrainClient) -> [u8; 16] {
    client
        .encode(
            &EncodeBuilder::new("fingerprint probe").build(),
            &brain_db_sdk::CallOptions::default(),
        )
        .await
        .expect("probe encode")
        .value
        .embedding_model_fp
}

/// Learn the server's vector width from GET_CAPABILITIES.
async fn vector_dim_of(client: &brain_db_sdk::BrainClient) -> usize {
    let response = client
        .capabilities(
            &GetCapabilitiesRequest { act_as: None },
            &brain_db_sdk::CallOptions::default(),
        )
        .await
        .expect("get capabilities");
    usize::from(response.value.capabilities.vector_dim)
}

#[tokio::test]
async fn a_wrong_length_vector_is_rejected() {
    // The server counts the f32s in the raw section. On its own this does not
    // prove the trailer is well-framed — a dropped trailer is zero floats,
    // which is also wrong. It establishes that the server is checking, which is
    // what makes the accepting case above meaningful.
    let Some(it) = common::It::from_env() else {
        return common::skip("a_wrong_length_vector_is_rejected");
    };
    let (client, _agent) = it.connect_fresh().await;
    let fp = fingerprint_of(&client).await;
    let dim = vector_dim_of(&client).await;

    for dim in [dim - 1, dim + 1, 8] {
        let err = client
            .encode_vector_direct(
                &request(fp, unit_vector(dim), "dim"),
                &brain_db_sdk::CallOptions::default(),
            )
            .await
            .expect_err("a wrong-length vector must be refused");
        assert!(
            format!("{err}").contains("dimension"),
            "expected a dimension complaint for {dim} floats, got: {err}"
        );
    }
    client.close().await.expect("close");
}

#[tokio::test]
async fn a_byte_swapped_vector_is_rejected() {
    // Pins little-endian byte order for the trailer. Three independent
    // implementations write these bytes, endianness is the classic thing to get
    // quietly wrong, and a byte-swapped trailer still has the right element
    // count so the dimension check sails past it. The server also requires a
    // roughly unit-magnitude vector, and a unit vector read in the wrong byte
    // order is nowhere near unit — magnitude is what catches it.
    let Some(it) = common::It::from_env() else {
        return common::skip("a_byte_swapped_vector_is_rejected");
    };
    let (client, _agent) = it.connect_fresh().await;
    let fp = fingerprint_of(&client).await;
    let dim = vector_dim_of(&client).await;

    let swapped: Vec<f32> = unit_vector(dim)
        .into_iter()
        .map(|x| f32::from_le_bytes(x.to_be_bytes()))
        .collect();
    let err = client
        .encode_vector_direct(
            &request(fp, swapped, "byte-swapped"),
            &brain_db_sdk::CallOptions::default(),
        )
        .await
        .expect_err("a mis-ordered vector must be refused");
    assert!(
        format!("{err}").contains("vector"),
        "expected the server to reject a mis-ordered vector, got: {err}"
    );
    client.close().await.expect("close");
}

#[tokio::test]
async fn a_wrong_model_fingerprint_is_rejected() {
    // The companion proof, for the CBOR half of the payload. That this check
    // fires confirms the CBOR map is read alongside the raw trailer, rather
    // than the payload being treated as one undivided blob.
    let Some(it) = common::It::from_env() else {
        return common::skip("a_wrong_model_fingerprint_is_rejected");
    };
    let (client, _agent) = it.connect_fresh().await;
    let dim = vector_dim_of(&client).await;

    let err = client
        .encode_vector_direct(
            &request([0u8; 16], unit_vector(dim), "wrong fingerprint"),
            &brain_db_sdk::CallOptions::default(),
        )
        .await
        .expect_err("a foreign fingerprint must be refused");
    assert!(
        format!("{err}").contains("fingerprint"),
        "expected a fingerprint complaint, got: {err}"
    );
    client.close().await.expect("close");
}
