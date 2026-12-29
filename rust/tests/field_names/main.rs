//! Pins the invariant that makes a separate field-name guard unnecessary here.
//!
//! The Python and TypeScript SDKs each carry a `field-names` suite, because in
//! those languages the declared field and the wire key are independent strings:
//! `to_map()` / `encodeX()` write the key by hand, so a decoder and its encoder
//! can be inverted together and every byte-level assertion still passes. That
//! was verified by injecting exactly such a swap — all 134 Python tests and all
//! 88 TypeScript conformance cases stayed green while the caller read the wrong
//! value.
//!
//! Rust is not exposed to that, but for a specific reason worth writing down:
//! serde derives the wire key **from the field name**, so the two cannot
//! diverge — unless someone adds `#[serde(rename)]`. That single attribute is
//! the whole attack surface, and it is what this test forbids.
//!
//! For completeness, a rename would in fact be caught today: swapping two
//! renames also swaps their emission order, and `conformance` compares bytes.
//! But that is incidental — it holds only because struct order drives map
//! order. Forbidding the attribute keeps the guarantee resting on something
//! stated rather than on a coincidence of the encoding.
//!
//! `rename_all` is covered by the same check: it would silently recase every
//! key in a struct.

/// The wire types, read at compile time so this cannot drift from the file it
/// is asserting about.
const WIRE_TYPES: &str = include_str!("../../src/wire/types.rs");

/// Serde attributes allowed on an enum declaration. They spell the enum's
/// variants, never a struct field: `tag` and `rename_all` name an internally
/// tagged enum's variants (`{"state": "exact", ...}`), and `try_from` decodes
/// a selector enum through its helper map so exactly one selector is accepted.
/// The space_state and receipt_lookup corpus cases pin every such enum's bytes.
const ENUM_ATTRIBUTES: &[&str] = &["tag", "content", "rename_all", "remote", "try_from"];

/// Whether the attribute on `line` (0-based) annotates an enum declaration.
fn annotated_item(line: usize) -> Option<&'static str> {
    WIRE_TYPES
        .lines()
        .skip(line + 1)
        .map(str::trim)
        .find(|next| !next.starts_with("#[") && !next.starts_with("//"))
}

fn annotates_enum(line: usize) -> bool {
    annotated_item(line)
        .is_some_and(|item| item.starts_with("pub enum ") || item.starts_with("enum "))
}

// The native read views decode through checked helpers. Only their bounded
// row newtype is transparent, so the map keeps a plain CBOR array for rows.
fn checked_read_attribute(name: &str, line: usize) -> bool {
    match (name, annotated_item(line)) {
        // A client request ID is a nonempty string of at most 128 bytes; the
        // check runs on decode and the bytes stay a plain CBOR text string.
        ("try_from", Some(item)) => {
            item.starts_with("pub struct AssertionInspectView ")
                || item.starts_with("pub struct ReceiptRows<")
                || item.starts_with("pub struct ClientRequestId(")
        }
        ("bound", Some(item)) => item.starts_with("pub struct ReceiptRows<"),
        // A RECALL space read carries disk IVF work exactly when its strategy
        // is the disk IVF read, checked both ways; resp_recall_trace_space_reads
        // pins the bytes.
        ("remote", Some(item)) => {
            item.starts_with("struct EncodeGraphEdgeFields ")
                || item.starts_with("struct GraphEdgeFields ")
                || item.starts_with("pub struct RecallTraceSpaceRead ")
        }
        ("transparent", Some(item)) => item.starts_with("struct BoundedRows<"),
        // Lifecycle requests refuse a memory ID outside the 128-bit range on
        // decode; the encoded bytes are the ordinary memory ID.
        ("deserialize_with", Some(item)) => {
            item.starts_with("pub memory_id: WireMemoryId,")
                || item.starts_with("memory_id: WireMemoryId,")
        }
        // A pipeline stage record carries its state's tag and cause beside
        // the stage; resp_memory_get pins the bytes.
        ("flatten", Some(item)) => item.starts_with("pub state: MemoryPipelineStageStateWire,"),
        _ => false,
    }
}

#[test]
fn wire_types_never_rename_a_field() {
    let offenders: Vec<(usize, &str)> = WIRE_TYPES
        .lines()
        .enumerate()
        // Code only. A doc comment that *names* the attribute in order to
        // explain why a type avoids it is not a use of it, and matching prose
        // made the guard fire on its own rationale.
        .filter(|(_, line)| !line.trim_start().starts_with("//"))
        .filter(|(_, line)| line.contains("serde(rename"))
        .filter(|(i, line)| !(line.contains("serde(rename_all") && annotates_enum(*i)))
        .map(|(i, line)| (i + 1, line.trim()))
        .collect();

    assert!(
        offenders.is_empty(),
        "`#[serde(rename)]` decouples the Rust field name from the wire key, which is the \
         one way this SDK can hand a caller a value under the wrong name. If a rename is \
         genuinely required, add a field-name suite here first — see \
         python/tests/test_field_names.py and typescript/test/field-names.test.ts.\n\
         Found:\n{offenders:#?}"
    );
}

/// The serde attributes the wire types are allowed to use.
///
/// Not style policing: each of these changes what goes on the wire, and the
/// list exists so a new one has to be considered against the corpus rather
/// than arriving unnoticed. `with` selects a codec (`serde_bytes`,
/// `opt_byte_array16`), `skip_serializing_if` + `default` are the
/// omitted-when-default convention, `skip` is the raw-trailer vector.
///
/// `other` is the one entry that changes no byte this SDK writes. It marks the
/// catch-all variant of an integer-discriminant enum, so a discriminant this
/// build cannot name decodes to that variant instead of failing the frame it
/// arrived in. The server declares it on the same variants, and without it one
/// unrecognised value from a newer server costs the caller the whole response
/// rather than one field — which is how an unknown `ErrorCategoryWire` once
/// turned a perfectly good error frame into "malformed response". It is
/// deserialize-side only: the variant it marks still serializes as its own
/// discriminant, and the corpus pins the known ones.
#[test]
fn wire_types_use_only_reviewed_serde_attributes() {
    const ALLOWED: &[&str] = &[
        "with",
        "skip_serializing_if",
        "default",
        "deny_unknown_fields",
        "skip",
        "other",
    ];

    let mut unexpected: Vec<(usize, String)> = Vec::new();
    for (i, line) in WIRE_TYPES.lines().enumerate() {
        let trimmed = line.trim();
        // Code only, for the reason given on the rename guard above.
        if trimmed.starts_with("//") {
            continue;
        }
        let Some(rest) = trimmed.strip_prefix("#[serde(") else {
            continue;
        };
        for attr in rest.trim_end_matches(")]").split(',') {
            let name = attr.trim().split(['=', '(']).next().unwrap_or("").trim();
            if name.is_empty()
                || ALLOWED.contains(&name)
                || (ENUM_ATTRIBUTES.contains(&name) && annotates_enum(i))
                || checked_read_attribute(name, i)
            {
                continue;
            }
            unexpected.push((i + 1, name.to_string()));
        }
    }

    assert!(
        unexpected.is_empty(),
        "unreviewed serde attribute in the wire types — every attribute here changes the \
         bytes, so add a corpus case that pins the new behaviour before allowing it.\n\
         Allowed: {ALLOWED:?}\nFound:\n{unexpected:#?}"
    );
}
