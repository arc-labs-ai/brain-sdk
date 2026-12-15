use std::process::Command;
use std::time::{SystemTime, UNIX_EPOCH};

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
