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

fn project_source(label: &str, source: &str) -> Value {
    project_source_with(label, source, &[])
}

fn project_wire_source(label: &str, source: &str) -> Value {
    project_source_with(label, source, &["--wire-helpers"])
}

fn project_source_with(label: &str, source: &str, flags: &[&str]) -> Value {
    let nonce = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .expect("system clock is after the Unix epoch")
        .as_nanos();
    let path = std::env::temp_dir().join(format!("{label}-{}-{nonce}.rs", std::process::id()));
    std::fs::write(&path, source).expect("write projection input");
    let output = Command::new(env!("CARGO_BIN_EXE_protocol-manifest"))
        .args(flags)
        .arg(&path)
        .output();
    std::fs::remove_file(&path).expect("remove projection input");
    let output = output.expect("run protocol-manifest");
    assert!(
        output.status.success(),
        "{}",
        String::from_utf8_lossy(&output.stderr)
    );
    let mut manifest: Value = serde_json::from_slice(&output.stdout).expect("parse manifest");
    let prefix = format!("{}: ", path.file_name().unwrap().to_string_lossy());
    for diagnostic in manifest["unparsed"]
        .as_array_mut()
        .expect("diagnostics array")
    {
        let message = diagnostic.as_str().expect("diagnostic text");
        *diagnostic = Value::from(message.strip_prefix(&prefix).unwrap_or(message));
    }
    manifest
}

#[test]
fn private_named_fields_project_like_public_ones() {
    let manifest = project_source(
        "private-fields-input",
        r#"
        #[derive(Clone, Debug)]
        pub struct Sealed {
            reason: Reason,
            fact: Option<Fact>,
        }

        pub struct Mixed {
            pub kept: u32,
            hidden: Vec<u8>,
            #[serde(rename = "wire_last")]
            last: u64,
        }

        pub struct RawField {
            pub kept: u32,
            r#type: u8,
        }
        "#,
    );
    assert_eq!(
        manifest["structs"],
        json!({
            "Sealed": {
                "fields": [
                    {"name": "reason", "type": "Reason", "serde": {}},
                    {"name": "fact", "type": "Option<Fact>", "serde": {}},
                ],
                "serde": {},
            },
            "Mixed": {
                "fields": [
                    {"name": "kept", "type": "u32", "serde": {}},
                    {"name": "hidden", "type": "Vec<u8>", "serde": {}},
                    {"name": "last", "type": "u64", "serde": {"rename": "wire_last"}},
                ],
                "serde": {},
            },
            "RawField": {
                "fields": [{"name": "kept", "type": "u32", "serde": {}}],
                "serde": {},
            },
        })
    );
    assert_eq!(
        manifest["unparsed"],
        json!(["struct RawField: r#type: u8,"])
    );
}

#[test]
fn malformed_declaration_is_still_refused() {
    let manifest = project_source(
        "malformed-private-input",
        "pub struct Truncated {\n    reason: Reason,\n",
    );
    assert_eq!(manifest["structs"], json!({}));
    let diagnostics = manifest["unparsed"].as_array().expect("diagnostics array");
    assert_eq!(diagnostics.len(), 1, "{diagnostics:?}");
    assert!(
        diagnostics[0]
            .as_str()
            .is_some_and(|message| message.starts_with("Rust syntax error: ")),
        "{diagnostics:?}"
    );
}

#[test]
fn private_view_enums_are_wire_helpers() {
    let source = r#"
        #[derive(Serialize, Deserialize)]
        #[serde(rename_all = "snake_case")]
        enum ReferentKeyView {
            Name,
            Description,
        }

        #[derive(Serialize, Deserialize)]
        enum InternalState {
            Ready,
        }
        "#;
    let manifest = project_wire_source("private-view-enum-input", source);
    assert_eq!(
        manifest["enums"],
        json!({
            "ReferentKeyView": {
                "encoding": "tagged",
                "repr": null,
                "serde": {"rename_all": "snake_case"},
                "variants": [{"name": "Name"}, {"name": "Description"}],
            },
        })
    );
    assert_eq!(manifest["unparsed"], json!([]));
    let plain = project_source("private-view-enum-plain-input", source);
    assert_eq!(plain["enums"], json!({}));
}

#[test]
fn handwritten_string_codecs_project_as_strings() {
    let manifest = project_wire_source(
        "handwritten-string-input",
        r#"
        struct WordsView(Words);

        impl Serialize for WordsView {
            fn serialize<S: Serializer>(&self, serializer: S) -> Result<S::Ok, S::Error> {
                serializer.serialize_str(self.0.as_str())
            }
        }

        impl<'de> Deserialize<'de> for WordsView {
            fn deserialize<D: Deserializer<'de>>(deserializer: D) -> Result<Self, D::Error> {
                let text = Box::<str>::deserialize(deserializer)?;
                Words::exact(&text).map(Self).ok_or_else(|| de::Error::custom("refused"))
            }
        }

        pub struct Counted {
            pub total: u32,
        }

        impl Serialize for Counted {
            fn serialize<S: Serializer>(&self, serializer: S) -> Result<S::Ok, S::Error> {
                serializer.serialize_u32(self.total)
            }
        }

        impl<'de> Deserialize<'de> for Counted {
            fn deserialize<D: Deserializer<'de>>(deserializer: D) -> Result<Self, D::Error> {
                u32::deserialize(deserializer).map(|total| Self { total })
            }
        }
        "#,
    );
    assert_eq!(
        manifest["structs"],
        json!({
            "WordsView": {"fields": [], "newtype": "String", "serde": {}},
            "Counted": {
                "fields": [{"name": "total", "type": "u32", "serde": {}}],
                "serde": {},
            },
        })
    );
    assert_eq!(manifest["unparsed"], json!([]));
}

#[test]
fn local_codec_pairs_encode_as_the_struct_they_go_through() {
    let manifest = project_wire_source(
        "local-codec-pair-input",
        r#"
        #[derive(Serialize, Deserialize)]
        struct RefusalView {
            reason: Reason,
        }

        #[derive(Serialize, Deserialize)]
        struct OtherView {
            reason: Reason,
        }

        #[derive(Serialize, Deserialize)]
        #[serde(remote = "Disposition", rename_all = "snake_case")]
        enum DispositionCodec {
            Decoded,
            Rejected(
                #[serde(serialize_with = "write_refusal", deserialize_with = "read_refusal")]
                Refusal,
            ),
            Detailed {
                #[serde(serialize_with = "write_refusal", deserialize_with = "read_refusal")]
                refusal: Refusal,
            },
            WriteOnly(#[serde(serialize_with = "write_refusal")] Refusal),
            Mismatched(
                #[serde(serialize_with = "write_refusal", deserialize_with = "read_other")]
                Refusal,
            ),
        }

        pub struct Envelope {
            #[serde(serialize_with = "write_refusal", deserialize_with = "read_refusal")]
            pub refusal: Refusal,
        }

        fn write_refusal<S: Serializer>(refusal: &Refusal, serializer: S) -> Result<S::Ok, S::Error> {
            RefusalView { reason: refusal.reason() }.serialize(serializer)
        }

        fn read_refusal<'de, D: Deserializer<'de>>(deserializer: D) -> Result<Refusal, D::Error> {
            let view = RefusalView::deserialize(deserializer)?;
            Ok(Refusal::new(view.reason))
        }

        fn read_other<'de, D: Deserializer<'de>>(deserializer: D) -> Result<Refusal, D::Error> {
            let view = OtherView::deserialize(deserializer)?;
            Ok(Refusal::new(view.reason))
        }
        "#,
    );
    assert_eq!(manifest["unparsed"], json!([]));
    let variants = &manifest["enums"]["DispositionCodec"]["variants"];
    assert_eq!(variants[1]["payload"], "RefusalView");
    assert_eq!(
        variants[2]["struct"],
        json!([{"name": "refusal", "type": "RefusalView", "serde": {}}])
    );
    assert_eq!(
        variants[3]["payload"],
        r#"#[serde(serialize_with = "write_refusal")] Refusal"#
    );
    assert!(
        variants[4]["payload"]
            .as_str()
            .is_some_and(|payload| payload.ends_with("Refusal") && payload.contains("read_other")),
        "{variants}"
    );
    assert_eq!(
        manifest["structs"]["Envelope"]["fields"],
        json!([{"name": "refusal", "type": "RefusalView", "serde": {}}])
    );
}
