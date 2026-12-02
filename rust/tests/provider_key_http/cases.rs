use super::{BrainHttpClient, INSECURE_TRANSPORT_MESSAGE};
use crate::http::{PutLlmCredentialInput, TestLlmCredentialInput};
use std::sync::{Arc, Mutex};

const KEY: &str = "sk-test-provider-key";

async fn check_calls(base: &str, allows_keys: bool) {
    let mut client = BrainHttpClient::new("brain_test", base);
    let requests = Arc::new(Mutex::new(Vec::new()));
    client.request_log = Some(Arc::clone(&requests));

    let put_err = client
        .put_llm_credential(&PutLlmCredentialInput {
            provider: "openai".into(),
            model: "test".into(),
            api_key: KEY.into(),
        })
        .await
        .unwrap_err();
    let test_err = client
        .test_llm_credential(&TestLlmCredentialInput {
            provider: "openai".into(),
            api_key: KEY.into(),
        })
        .await
        .unwrap_err();

    let requests = requests.lock().unwrap();
    if allows_keys {
        assert_eq!(put_err.status, 400);
        assert_eq!(test_err.status, 400);
        assert_eq!(requests.len(), 2);
        for (request, method, path) in [
            (&requests[0], reqwest::Method::PUT, "/v1/llm-credential"),
            (
                &requests[1],
                reqwest::Method::POST,
                "/v1/llm-credential/test",
            ),
        ] {
            assert_eq!(*request.method(), method);
            assert_eq!(request.url().as_str(), format!("{base}{path}"));
            let body = request.body().and_then(reqwest::Body::as_bytes).unwrap();
            let json: serde_json::Value = serde_json::from_slice(body).unwrap();
            assert_eq!(json["api_key"], KEY);
        }
    } else {
        for error in [put_err, test_err] {
            assert_eq!(error.status, 0);
            assert_eq!(error.code, "insecure_transport");
            assert_eq!(error.message, INSECURE_TRANSPORT_MESSAGE);
        }
        assert!(requests.is_empty());
    }
}

#[tokio::test]
async fn non_loopback_plaintext_refuses_both_calls_without_sending_http() {
    for base in [
        "http://localhost.remote.example",
        "http://127.0.0.1@remote.example",
        "http://128.0.0.1",
        "http://[::2]",
    ] {
        check_calls(base, false).await;
    }
}

#[tokio::test]
async fn loopback_plaintext_sends_both_calls() {
    for base in ["http://localhost", "http://127.253.12.97", "http://[::1]"] {
        check_calls(base, true).await;
    }
}

#[tokio::test]
async fn https_to_non_loopback_sends_both_calls() {
    check_calls("https://remote.example", true).await;
}
