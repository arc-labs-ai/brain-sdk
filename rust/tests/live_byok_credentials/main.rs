//! Live wire round-trip for namespace BYOK credential provisioning.
//!
//! This suite is gated on `BRAIN_SDK_IT_DATA` and
//! `BRAIN_SDK_IT_LOOPBACK=1`. It uses a throwaway namespace so revocation
//! cannot remove the credential required by other integration tests.

#[path = "../common/mod.rs"]
mod common;

use brain_db_sdk::wire::types::{
    LlmCredentialDeleteRequest, LlmCredentialGetRequest, LlmCredentialPutRequest,
    LlmCredentialVerifyRequest, VerifyOutcome,
};

const FAKE_KEY: &str = "sk-fake-DO-NOT-USE";
const KIND: &str = "openai";
const PROVIDER: &str = "acme-public";
const BASE_URL: &str = "https://api.openai.com/v1";
const MODEL: &str = "gpt-4o-mini";

fn assert_full_key_is_absent<T: serde::Serialize>(response: &T) {
    let encoded = serde_json::to_string(response).expect("credential response serializes");
    assert!(
        !encoded.contains(FAKE_KEY),
        "credential responses must never contain the full provider key"
    );
}

#[tokio::test]
async fn credential_wire_round_trip_is_sealed_and_reversible() {
    let Some(it) = common::It::from_env() else {
        return common::skip("credential_wire_round_trip_is_sealed_and_reversible");
    };
    if !common::loopback_opted_in("credential_wire_round_trip_is_sealed_and_reversible") {
        return;
    }

    let namespace = format!(
        "sdk-it-byok-{}",
        common::hex16(uuid::Uuid::now_v7().as_bytes())
    );
    let (client, _space) = {
        // PUT carries a plaintext key, so the runner must share the server's
        // network namespace for the server to recognize the connection as
        // loopback.
        let space = *uuid::Uuid::now_v7().as_bytes();
        (it.connect_as_in_namespace(space, &namespace).await, space)
    };

    let absent = client
        .get_llm_credential(
            &LlmCredentialGetRequest { act_as: None },
            &brain_db_sdk::CallOptions::default(),
        )
        .await
        .expect("get absent credential");
    assert_full_key_is_absent(&absent.value);
    assert!(
        absent.value.credential.is_none(),
        "new namespace has no credential"
    );

    let put = client
        .put_llm_credential(
            &LlmCredentialPutRequest {
                kind: KIND.to_string(),
                provider: PROVIDER.to_string(),
                base_url: BASE_URL.to_string(),
                model: MODEL.to_string(),
                api_key: Some(FAKE_KEY.to_string()),
                act_as: None,
            },
            &brain_db_sdk::CallOptions::default(),
        )
        .await
        .expect("put credential");
    assert_full_key_is_absent(&put.value);
    assert_eq!(put.value.kind, KIND);
    assert_eq!(put.value.provider, PROVIDER);
    assert_eq!(put.value.base_url, BASE_URL);
    assert_eq!(put.value.model, MODEL);
    assert_eq!(
        put.value.fingerprint,
        format!("…{}", &FAKE_KEY[FAKE_KEY.len() - 4..]),
        "put returns the provider key's last-four display suffix"
    );
    assert_ne!(
        put.value.fingerprint, FAKE_KEY,
        "fingerprint is not the full key"
    );
    assert!(
        put.value.fingerprint.len() < FAKE_KEY.len(),
        "fingerprint is shorter than the full key"
    );

    let got = client
        .get_llm_credential(
            &LlmCredentialGetRequest { act_as: None },
            &brain_db_sdk::CallOptions::default(),
        )
        .await
        .expect("get installed credential");
    assert_full_key_is_absent(&got.value);
    let view = got.value.credential.expect("credential is installed");
    assert_eq!(view.kind, KIND);
    assert_eq!(view.provider, PROVIDER);
    assert_eq!(view.base_url, BASE_URL);
    assert_eq!(view.model, MODEL);
    assert_eq!(view.fingerprint, put.value.fingerprint);
    assert_eq!(
        view.fingerprint,
        format!("…{}", &FAKE_KEY[FAKE_KEY.len() - 4..]),
        "get returns the provider key's last-four display suffix"
    );
    assert_ne!(
        view.fingerprint, FAKE_KEY,
        "fingerprint is not the full key"
    );
    assert!(
        view.fingerprint.len() < FAKE_KEY.len(),
        "fingerprint is shorter than the full key"
    );

    let verified = client
        .verify_llm_credential(
            &LlmCredentialVerifyRequest { act_as: None },
            &brain_db_sdk::CallOptions::default(),
        )
        .await
        .expect("verify returns an outcome");
    assert_full_key_is_absent(&verified.value);
    assert_ne!(
        verified.value.outcome,
        VerifyOutcome::Ok,
        "the deliberately fake key must not verify successfully"
    );

    let deleted = client
        .delete_llm_credential(
            &LlmCredentialDeleteRequest { act_as: None },
            &brain_db_sdk::CallOptions::default(),
        )
        .await
        .expect("delete installed credential");
    assert_full_key_is_absent(&deleted.value);
    assert!(
        deleted.value.existed,
        "first delete reports a credential existed"
    );

    let deleted_again = client
        .delete_llm_credential(
            &LlmCredentialDeleteRequest { act_as: None },
            &brain_db_sdk::CallOptions::default(),
        )
        .await
        .expect("delete absent credential");
    assert_full_key_is_absent(&deleted_again.value);
    assert!(
        !deleted_again.value.existed,
        "second delete reports nothing existed"
    );

    let absent_again = client
        .get_llm_credential(
            &LlmCredentialGetRequest { act_as: None },
            &brain_db_sdk::CallOptions::default(),
        )
        .await
        .expect("get deleted credential");
    assert_full_key_is_absent(&absent_again.value);
    assert!(
        absent_again.value.credential.is_none(),
        "deleted credential is absent"
    );

    client.close().await.expect("close");
}
