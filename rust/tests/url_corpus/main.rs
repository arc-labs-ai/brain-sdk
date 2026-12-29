//! Connection-URL conformance: every case in `url-conformance/corpus.json`
//! must parse to the field-map it names, or be refused with the exact code it
//! names. The corpus is shared verbatim with the Python and TypeScript SDKs,
//! so a divergence here is a divergence between languages.

use std::path::PathBuf;
use std::time::Duration;

use brain_db_sdk::{BrainUrl, Endpoint};
use serde_json::Value;

fn corpus() -> Value {
    let path = PathBuf::from(env!("CARGO_MANIFEST_DIR"))
        .join("..")
        .join("url-conformance")
        .join("corpus.json");
    serde_json::from_str(&std::fs::read_to_string(path).expect("read URL corpus"))
        .expect("parse URL corpus")
}

#[test]
fn every_corpus_case_is_executed() {
    let corpus = corpus();
    let valid = corpus["valid"].as_array().expect("valid cases");
    let refuse = corpus["refuse"].as_array().expect("refusal cases");
    let mut executed = 0;

    for case in valid {
        let name = case["name"].as_str().unwrap_or("unnamed");
        let url = case["url"].as_str().expect("valid URL");
        let parsed = BrainUrl::parse(url).unwrap_or_else(|e| panic!("{name}: {e}"));
        let expect = &case["expect"];
        assert_eq!(
            parsed.endpoint(),
            if expect["endpoint"] == "wire" {
                Endpoint::Wire
            } else {
                Endpoint::Http
            },
            "{name}: endpoint"
        );
        assert_eq!(
            parsed.host(),
            expect["host"].as_str().unwrap(),
            "{name}: host"
        );
        assert_eq!(
            parsed.port(),
            u16::try_from(expect["port"].as_u64().unwrap()).expect("port fits u16"),
            "{name}: port"
        );
        assert_eq!(
            parsed.namespace(),
            expect["namespace"].as_str(),
            "{name}: namespace"
        );
        assert_eq!(
            parsed.sslmode().as_str(),
            expect["sslmode"].as_str().unwrap(),
            "{name}: sslmode"
        );
        assert_eq!(
            parsed.connect_timeout(),
            duration_ms(expect["connect_timeout_ms"].as_u64()),
            "{name}: connect timeout"
        );
        assert_eq!(
            parsed.request_timeout(),
            duration_ms(expect["request_timeout_ms"].as_u64()),
            "{name}: request timeout"
        );
        let canary = corpus["rules"]["secret_canary"].as_str().expect("canary");
        let prefix_chars = corpus["rules"]["credential_redaction_total_chars"]
            .as_u64()
            .expect("public credential prefix length");
        for (kind, rendered) in [
            ("display", parsed.to_string()),
            ("debug", format!("{parsed:?}")),
            ("pretty debug", format!("{parsed:#?}")),
        ] {
            assert!(
                !rendered.contains(canary),
                "{name}: credential leaked in {kind}"
            );
            let (_, authority) = rendered.split_once("://").expect("URL scheme");
            let (credential, _) = authority.split_once('@').expect("URL credential");
            let prefix = credential.strip_suffix('…').expect("redaction marker");
            assert_eq!(
                prefix.chars().count() as u64,
                prefix_chars,
                "{name}: {kind}"
            );
            assert_eq!(
                rendered,
                expect["display"].as_str().unwrap(),
                "{name}: {kind}"
            );
        }
        if let Some(http_options) = expect.get("http_options") {
            let options = parsed
                .into_http_options()
                .unwrap_or_else(|e| panic!("{name}: {e}"));
            assert_eq!(
                options.base_url(),
                http_options["base_url"].as_str().unwrap(),
                "{name}: HTTP base URL"
            );
        }
        executed += 1;
    }

    for case in refuse {
        let name = case["name"].as_str().unwrap_or("unnamed");
        let err = BrainUrl::parse(case["url"].as_str().unwrap()).expect_err(name);
        assert_eq!(
            err.url_code().expect(name).as_str(),
            case["code"].as_str().unwrap(),
            "{name}: code"
        );
        assert!(
            err.to_string()
                .contains(case["message_must_contain"].as_str().unwrap()),
            "{name}: {err}"
        );
        executed += 1;
    }

    assert_eq!(
        executed,
        valid.len() + refuse.len(),
        "not every corpus case was executed"
    );
}

#[test]
fn wire_url_is_refused_by_http_options() {
    let url = BrainUrl::parse(
        "brain://brain_AAAABBBBCCCCDDDDEEEEFFFFGGGGHHHHIIIIJJJJKKK@brain.acme.example/acme",
    )
    .unwrap();
    let Err(err) = url.into_http_options() else {
        panic!("wire URL must not configure HTTP");
    };
    assert!(err.to_string().contains("native data plane"));
    assert!(err.to_string().contains("brain+https://"));
    assert!(err.to_string().contains("HTTP edge"));
}

fn duration_ms(value: Option<u64>) -> Option<Duration> {
    value.map(Duration::from_millis)
}
