use std::process::Command;
use std::time::{SystemTime, UNIX_EPOCH};

use serde_json::{json, Value};

#[test]
fn no_arguments_reports_usage() {
    let output = Command::new(env!("CARGO_BIN_EXE_protocol-manifest"))
        .output()
        .expect("run protocol-manifest");

    assert_eq!(output.status.code(), Some(1));
    assert!(output.stdout.is_empty());
    assert_eq!(
        output.stderr,
        b"usage: protocol-manifest <file-or-directory> ...\n"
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
            }
        })
    );
    let diagnostics = manifest["unparsed"].as_array().expect("diagnostics array");
    let refused = [
        ("WrongField", "requires a plain String newtype"),
        ("TwoFields", "requires a plain String newtype"),
        ("NamedField", "requires a plain String newtype"),
        ("Mismatched", "must name the same local struct"),
        ("Infallible", "unsupported serde from"),
        ("CustomSerializer", "requires a plain String newtype"),
        (
            "ExplicitOutbound",
            "cannot resolve serde conversion struct String",
        ),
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
