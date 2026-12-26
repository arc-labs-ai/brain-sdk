use super::{BrainHttpClient, INSECURE_TRANSPORT_MESSAGE};
use crate::http::PutLlmCredentialInput;
use std::sync::{Arc, Mutex};

const KEY: &str = "sk-test-provider-key";

async fn check_put(base: &str, allows_keys: bool) {
    let mut client = BrainHttpClient::new("brain_test", base);
    let requests = Arc::new(Mutex::new(Vec::new()));
    client.request_log = Some(Arc::clone(&requests));

    let put_err = client
        .put_llm_credential(&PutLlmCredentialInput {
            provider: "openai".into(),
            model: Some("test".into()),
            base_url: None,
            api_key: Some(KEY.into()),
        })
        .await
        .unwrap_err();

    let requests = requests.lock().unwrap();
    if allows_keys {
        assert_eq!(put_err.status, 400);
        assert_eq!(requests.len(), 1);
        let request = &requests[0];
        assert_eq!(*request.method(), reqwest::Method::PUT);
        assert_eq!(request.url().as_str(), format!("{base}/v1/llm-credential"));
        let body = request.body().and_then(reqwest::Body::as_bytes).unwrap();
        let json: serde_json::Value = serde_json::from_slice(body).unwrap();
        assert_eq!(json["api_key"], KEY);
    } else {
        assert_eq!(put_err.status, 0);
        assert_eq!(put_err.code, "insecure_transport");
        assert_eq!(put_err.message, INSECURE_TRANSPORT_MESSAGE);
        assert!(requests.is_empty());
    }
}

#[tokio::test]
async fn non_loopback_plaintext_refuses_the_key_without_sending_http() {
    for base in [
        "http://localhost.remote.example",
        "http://127.0.0.1@remote.example",
        "http://128.0.0.1",
        "http://[::2]",
    ] {
        check_put(base, false).await;
    }
}

#[tokio::test]
async fn loopback_plaintext_sends_the_key() {
    for base in ["http://localhost", "http://127.253.12.97", "http://[::1]"] {
        check_put(base, true).await;
    }
}

#[tokio::test]
async fn https_to_non_loopback_sends_the_key() {
    check_put("https://remote.example", true).await;
}

/// An omitted model is absent from the body, so the edge selects the
/// provider's configured model.
#[tokio::test]
async fn an_unset_model_is_omitted_from_the_body() {
    let mut client = BrainHttpClient::new("brain_test", "http://127.0.0.1:1");
    let requests = Arc::new(Mutex::new(Vec::new()));
    client.request_log = Some(Arc::clone(&requests));
    let _ = client
        .put_llm_credential(&PutLlmCredentialInput {
            provider: "openai".into(),
            model: None,
            base_url: None,
            api_key: Some(KEY.into()),
        })
        .await;
    let requests = requests.lock().unwrap();
    let body = requests[0]
        .body()
        .and_then(reqwest::Body::as_bytes)
        .unwrap();
    let json: serde_json::Value = serde_json::from_slice(body).unwrap();
    assert!(json.get("model").is_none(), "{json}");
}
