use std::process::Command;
use std::time::{SystemTime, UNIX_EPOCH};

use serde_json::{json, Value};

#[test]
fn selected_manual_codecs_require_a_verified_string_projection() {
    let directory = concat!(env!("CARGO_MANIFEST_DIR"), "/tests/fixtures/declarations");
    let run = |fixture: &str, selections: &[&str]| {
        let output = Command::new(env!("CARGO_BIN_EXE_protocol-manifest"))
            .arg("--wire-helpers")
            .args(selections.iter().flat_map(|name| ["--select", name]))
            .arg(format!("{directory}/{fixture}"))
            .output()
            .expect("run protocol-manifest");
        assert!(output.status.success(), "{:?}", output.stderr);
        serde_json::from_slice::<serde_json::Value>(&output.stdout).expect("read manifest")
    };

    let string = run("kept-manual-string.rs", &["Location"]);
    assert_eq!(string["structs"]["Location"]["newtype"], "String");
    assert_eq!(string["unparsed"], serde_json::json!([]));

    let numeric = run(
        "refused-manual-numeric.rs",
        &["NumericWrite", "NumericRead"],
    );
    assert_eq!(numeric["structs"], serde_json::json!({}));
    assert_eq!(
        numeric["unparsed"],
        serde_json::json!([
            "refused-manual-numeric.rs: struct NumericWrite: unsupported manual serde string codec",
            "refused-manual-numeric.rs: struct NumericRead: unsupported manual serde string codec"
        ])
    );
}

#[test]
fn no_arguments_reports_usage() {
    let output = Command::new(env!("CARGO_BIN_EXE_protocol-manifest"))
        .output()
        .expect("run protocol-manifest");

    assert_eq!(output.status.code(), Some(1));
    assert!(output.stdout.is_empty());
    assert_eq!(
        output.stderr,
        b"usage: protocol-manifest [--wire-helpers] [--select NAME] <file-or-directory> ...\n"
    );
}

#[test]
fn missing_input_reports_path() {
    let nonce = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .expect("system clock is after the Unix epoch")
        .as_nanos();
    let path = std::path::absolute(std::env::temp_dir())
        .expect("resolve scratch directory")
        .join(format!(
            "missing-protocol-input-{}-{nonce}.rs",
            std::process::id()
        ));
    let output = Command::new(env!("CARGO_BIN_EXE_protocol-manifest"))
        .arg(&path)
        .output()
        .expect("run protocol-manifest");

    assert_eq!(output.status.code(), Some(1));
    assert!(output.stdout.is_empty());
    let prefix = format!("{}: ", path.display());
    assert!(
        output.stderr.starts_with(prefix.as_bytes()),
        "expected stderr to start with {prefix:?}, got {:?}",
        String::from_utf8_lossy(&output.stderr)
    );
}

#[test]
fn validated_string_newtype() {
    let nonce = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .expect("system clock is after the Unix epoch")
        .as_nanos();
    let path = std::env::temp_dir().join(format!(
        "validated-string-input-{}-{nonce}.rs",
        std::process::id()
    ));
    std::fs::write(
        &path,
        r#"
        #[derive(serde::Serialize, serde::Deserialize)]
        #[serde(try_from = "String")]
        pub struct ClientRequestId(String);

        #[serde(try_from = "String")]
        pub struct WrongField(u64);

        #[serde(try_from = "String")]
        pub struct TwoFields(String, String);

        #[serde(try_from = "String")]
        pub struct NamedField { pub value: String }

        #[serde(try_from = "String", into = "Other")]
        pub struct Mismatched(String);

        #[serde(from = "String")]
        pub struct Infallible(String);

        #[serde(try_from = "String")]
        pub struct CustomSerializer(#[serde(serialize_with = "custom")] String);

        #[serde(try_from = "String", into = "String")]
        pub struct ExplicitOutbound(String);

        #[derive(serde::Serialize, serde::Deserialize)]
        #[serde(try_from = "Capped<Item, MAX_ITEMS>", into = "Capped<Item, MAX_ITEMS>")]
        pub struct CheckedItems(Capped<Item, MAX_ITEMS>);

        #[derive(serde::Serialize, serde::Deserialize)]
        #[serde(try_from = "Capped<Item, MAX_ITEMS>", into = "Capped<Item, MAX_ITEMS>")]
        pub struct OtherItems(Vec<Item>);

        #[derive(serde::Serialize, serde::Deserialize)]
        #[serde(transparent)]
        pub struct TransparentItems(Vec<Item>);

        #[derive(serde::Serialize, serde::Deserialize)]
        #[serde(transparent)]
        pub struct NamedTransparent {
            pub inner: Vec<Item>,
        }

        #[derive(serde::Serialize, serde::Deserialize)]
        pub struct OrdinaryItems(Vec<Item>);
        "#,
    )
    .expect("write projection input");
    let output = Command::new(env!("CARGO_BIN_EXE_protocol-manifest"))
        .arg(&path)
        .output();
    std::fs::remove_file(path).expect("remove projection input");
    let output = output.expect("run protocol-manifest");
    assert!(
        output.status.success(),
        "{}",
        String::from_utf8_lossy(&output.stderr)
    );
    let manifest: Value = serde_json::from_slice(&output.stdout).expect("parse manifest");
    assert_eq!(
        manifest["structs"],
        json!({
            "ClientRequestId": {
                "kind": "validated_string_newtype",
                "fields": [],
                "serde": {"try_from": "String"},
            },
            "ExplicitOutbound": {
                "kind": "validated_string_newtype",
                "fields": [],
                "serde": {"try_from": "String", "into": "String"},
            },
            "CheckedItems": {
                "fields": [],
                "newtype": "Capped<Item, MAX_ITEMS>",
                "serde": {
                    "try_from": "Capped<Item, MAX_ITEMS>",
                    "into": "Capped<Item, MAX_ITEMS>",
                },
            },
            "TransparentItems": {
                "fields": [],
                "newtype": "Vec<Item>",
                "serde": {"transparent": true},
            },
        })
    );
    let diagnostics = manifest["unparsed"].as_array().expect("diagnostics array");
    assert!(manifest["structs"].get("NamedTransparent").is_none());
    let refused = [
        (
            "NamedTransparent",
            "named transparent fields are unsupported",
        ),
        ("WrongField", "requires a plain String newtype"),
        ("TwoFields", "requires a plain String newtype"),
        ("NamedField", "requires a plain String newtype"),
        ("Mismatched", "must name the same local struct"),
        ("Infallible", "unsupported serde from"),
        ("CustomSerializer", "requires a plain String newtype"),
        ("OtherItems", "must name the newtype's field type"),
    ];
    assert_eq!(diagnostics.len(), refused.len(), "{diagnostics:?}");
    for (name, reason) in refused {
        let prefix = format!("struct {name}:");
        assert!(
            diagnostics.iter().any(|diagnostic| {
                diagnostic
                    .as_str()
                    .is_some_and(|message| message.contains(&prefix) && message.contains(reason))
            }),
            "missing refusal for {name}: {diagnostics:?}"
        );
    }
}
