//! BYOK credential contract.
//!
//! The wire codes, retry classification and secret redaction are a
//! cross-SDK contract. These tests keep the Rust surface aligned with the
//! Python and TypeScript SDKs, where a missing key must stop immediately while
//! a transient credential-resolution failure may be retried.

use brain_db_sdk::wire::cbor::{from_cbor_bytes, to_cbor_bytes};
use brain_db_sdk::wire::types::{
    EmbedCredentialProbeOutcome, ErrorCategoryWire, ErrorCodeWire, ErrorResponse,
    LlmCredentialPutRequest, LlmCredentialVerifyResponse, VerifyOutcome,
};
use brain_db_sdk::BrainError;

fn server_error(code: ErrorCodeWire, category: ErrorCategoryWire) -> BrainError {
    BrainError::from_server(ErrorResponse {
        code,
        category,
        message: "test".into(),
        details: None,
        retry_after_ms: None,
    })
}

#[test]
fn wire_codes_match_the_contract() {
    // The numeric block assigns the category, so moving one silently changes
    // whether clients retry it.
    assert_eq!(ErrorCodeWire::LlmCredentialMissing as u16, 0x0066);
    assert_eq!(
        ErrorCodeWire::LlmCredentialBaseUrlKeyRequired as u16,
        0x0068
    );
    assert_eq!(ErrorCodeWire::LlmCredentialUnavailable as u16, 0x0095);
}

#[test]
fn missing_is_terminal_and_unavailable_is_retryable() {
    let missing = server_error(
        ErrorCodeWire::LlmCredentialMissing,
        ErrorCategoryWire::Conflict,
    );
    assert!(missing.is_llm_credential_missing());
    assert!(!missing.is_llm_credential_unavailable());
    assert!(!missing.is_retryable());

    let unavailable = server_error(
        ErrorCodeWire::LlmCredentialUnavailable,
        ErrorCategoryWire::Unavailable,
    );
    assert!(unavailable.is_llm_credential_unavailable());
    assert!(!unavailable.is_llm_credential_missing());
    assert!(unavailable.is_retryable());
}

#[test]
fn keyless_change_of_provider_or_url_is_terminal_until_a_key_is_supplied() {
    let refused = server_error(
        ErrorCodeWire::LlmCredentialBaseUrlKeyRequired,
        ErrorCategoryWire::Conflict,
    );
    assert!(refused.is_llm_credential_base_url_key_required());
    assert!(!refused.is_llm_credential_missing());
    assert!(!refused.is_retryable());
}

#[test]
fn unrelated_errors_do_not_match_credential_predicates() {
    let err = server_error(ErrorCodeWire::ActAsDenied, ErrorCategoryWire::Authorization);
    assert!(!err.is_llm_credential_missing());
    assert!(!err.is_llm_credential_unavailable());
    assert!(!err.is_llm_credential_base_url_key_required());
}

fn put_request(api_key: Option<&str>) -> LlmCredentialPutRequest {
    LlmCredentialPutRequest {
        kind: "openai".into(),
        provider: "acme-public".into(),
        base_url: "https://api.openai.com/v1".into(),
        model: "gpt-4o".into(),
        api_key: api_key.map(String::from),
        act_as: None,
    }
}

#[test]
fn model_only_update_sends_no_api_key_field() {
    let bytes = to_cbor_bytes(&put_request(None));
    let value: ciborium::Value = ciborium::from_reader(bytes.as_slice()).expect("cbor map");
    let keys: Vec<String> = value
        .as_map()
        .expect("map")
        .iter()
        .filter_map(|(k, _)| k.as_text().map(str::to_owned))
        .collect();
    assert_eq!(keys, ["kind", "provider", "base_url", "model"]);
    let decoded: LlmCredentialPutRequest = from_cbor_bytes(&bytes).expect("decode");
    assert_eq!(decoded.api_key, None);
}

#[test]
fn every_verify_outcome_round_trips_with_required_provider_and_model() {
    for (outcome, wire) in [
        (VerifyOutcome::Ok, "ok"),
        (VerifyOutcome::Unauthorized, "unauthorized"),
        (VerifyOutcome::NotFound, "not_found"),
        (VerifyOutcome::Unreachable, "unreachable"),
        (VerifyOutcome::RefusedByPolicy, "refused_by_policy"),
        (VerifyOutcome::TlsError, "tls_error"),
        (VerifyOutcome::Timeout, "timeout"),
        (VerifyOutcome::RateLimited, "rate_limited"),
    ] {
        assert_eq!(outcome.as_wire(), wire);
        assert_eq!(VerifyOutcome::from_wire(wire), Some(outcome));
        let response = LlmCredentialVerifyResponse {
            outcome,
            provider: "openai".into(),
            model: "gpt-4.1-mini".into(),
            detail: None,
        };
        let decoded: LlmCredentialVerifyResponse =
            from_cbor_bytes(&to_cbor_bytes(&response)).expect("decode");
        assert_eq!(decoded, response);
    }
    for retired in ["no_credential", "model_unavailable"] {
        assert_eq!(VerifyOutcome::from_wire(retired), None);
    }
}

#[test]
fn embedding_probe_keeps_its_registration_wire_values() {
    for (outcome, wire) in [
        (EmbedCredentialProbeOutcome::Ok, "ok"),
        (EmbedCredentialProbeOutcome::NoCredential, "no_credential"),
        (EmbedCredentialProbeOutcome::Unauthorized, "unauthorized"),
        (
            EmbedCredentialProbeOutcome::ModelUnavailable,
            "model_unavailable",
        ),
        (EmbedCredentialProbeOutcome::Unreachable, "unreachable"),
    ] {
        assert_eq!(
            serde_json::to_value(outcome).expect("json"),
            serde_json::Value::String(wire.into())
        );
    }
}

#[test]
fn wire_put_request_debug_redacts_the_provider_key() {
    let key = "sk-live-DO-NOT-LOG";
    let request = LlmCredentialPutRequest {
        kind: "openai".into(),
        provider: "acme-public".into(),
        base_url: "https://api.openai.com/v1".into(),
        model: "gpt-4o".into(),
        api_key: Some(key.into()),
        act_as: None,
    };

    let shown = format!("{request:?}");
    assert!(!shown.contains(key));
    assert!(shown.contains("openai"));
}
