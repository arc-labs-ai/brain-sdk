//! Corpus drift-guard: every vendored `.bin` must decode to a value
//! whose JSON projection matches its `.json` mirror, and re-encode to
//! the exact same bytes. This is the byte-level proof that the SDK's
//! codec agrees with the server's wire format.
//!
//! Two case shapes:
//! - `frame_*` cases mirror a full `Frame` (header + payload); the
//!   `.json` carries `opcode_hex / flags / stream_id / payload_len /
//!   payload_hex`.
//! - every other case is a payload-only `.bin`; the `.json` is the
//!   serde_json mirror of the decoded payload struct.
//!
//! The decode side compares as `serde_json::Value`. The crate's
//! `arbitrary_precision` feature lets a `Value` hold the packed `u128`
//! `MemoryId`, and serializing the typed value (rather than parsing the
//! mirror into the struct) sidesteps `serde_bytes`' asymmetric handling
//! of a JSON `null` for an `Option<[u8; N]>` field.

use std::collections::BTreeMap;
use std::path::PathBuf;

use brain_db_sdk::wire::cbor::{
    f32_slice_to_le_bytes, from_cbor_bytes, from_cbor_prefix, le_bytes_to_f32_vec, to_cbor_bytes,
};
use brain_db_sdk::wire::frame::Frame;
use brain_db_sdk::wire::types::*;
use serde::de::DeserializeOwned;

mod compose_refusals;
mod memory_inspect_evidence;
mod recall_evidence;
mod recall_paths;

fn corpus_dir() -> PathBuf {
    PathBuf::from(env!("CARGO_MANIFEST_DIR"))
        .join("..")
        .join("conformance")
        .join("corpus")
}

fn read_mirror(name: &str) -> serde_json::Value {
    let text = std::fs::read_to_string(corpus_dir().join(format!("{name}.json")))
        .unwrap_or_else(|e| panic!("read {name}.json: {e}"));
    serde_json::from_str(&text).unwrap_or_else(|e| panic!("parse {name}.json: {e}"))
}

/// Whether a corpus mirror is `{envelope, body}`: the case's payload carries
/// an operation envelope ahead of its body.
fn carries_envelope(mirror: &serde_json::Value) -> bool {
    mirror
        .as_object()
        .is_some_and(|fields| fields.len() == 2 && fields.contains_key("envelope"))
        && mirror.get("body").is_some()
}

/// The body of an operation payload: the envelope ahead of it — a request's
/// call options or a response's receipt — decodes with the SDK's own envelope
/// codec and re-encodes to the same bytes.
fn strip_envelope<'a>(name: &str, payload: &'a [u8], response: bool) -> &'a [u8] {
    use brain_db_sdk::wire::envelope::{RequestEnvelope, ResponseEnvelope};

    let consumed = if response {
        let (envelope, body) = ResponseEnvelope::decode_prefix(payload)
            .unwrap_or_else(|e| panic!("decode response envelope {name}: {e}"));
        let consumed = payload.len() - body.len();
        assert_eq!(
            to_cbor_bytes(&envelope),
            payload[..consumed],
            "{name}: re-encoded response envelope != .bin"
        );
        consumed
    } else {
        let (options, consumed): (RequestEnvelope, usize) = from_cbor_prefix(payload)
            .unwrap_or_else(|e| panic!("decode request envelope {name}: {e}"));
        assert_eq!(
            to_cbor_bytes(&options),
            payload[..consumed],
            "{name}: re-encoded request envelope != .bin"
        );
        consumed
    };
    &payload[consumed..]
}

/// A case's `.bin`: a whole frame for `frame_*`, otherwise the payload body
/// with its envelope, if any, checked and removed.
fn read_bin(name: &str) -> Vec<u8> {
    let raw = std::fs::read(corpus_dir().join(format!("{name}.bin")))
        .unwrap_or_else(|e| panic!("read {name}.bin: {e}"));
    if name.starts_with("frame_") || !carries_envelope(&read_mirror(name)) {
        raw
    } else {
        strip_envelope(name, &raw, name.starts_with("resp_")).to_vec()
    }
}

/// Rewrites every `server_request_id` the server's mirror spells as its 16
/// bytes into the SDK's JSON spelling, 32 lowercase hex digits.
fn spell_request_ids(value: &mut serde_json::Value) {
    match value {
        serde_json::Value::Object(fields) => {
            for (key, child) in fields.iter_mut() {
                let bytes: Option<Vec<u8>> = child.as_array().and_then(|items| {
                    items
                        .iter()
                        .map(|b| b.as_u64().and_then(|b| u8::try_from(b).ok()))
                        .collect()
                });
                match bytes {
                    Some(bytes) if key == "server_request_id" && bytes.len() == 16 => {
                        *child = serde_json::Value::String(hex(&bytes));
                    }
                    _ => spell_request_ids(child),
                }
            }
        }
        serde_json::Value::Array(items) => items.iter_mut().for_each(spell_request_ids),
        _ => {}
    }
}

/// A case's `.json` mirror of what [`read_bin`] returns.
fn read_json(name: &str) -> serde_json::Value {
    let mirror = read_mirror(name);
    let mut mirror = if !name.starts_with("frame_") && carries_envelope(&mirror) {
        mirror["body"].clone()
    } else {
        mirror
    };
    spell_request_ids(&mut mirror);
    mirror
}

fn hex(b: &[u8]) -> String {
    b.iter()
        .fold(String::with_capacity(b.len() * 2), |mut s, x| {
            use std::fmt::Write as _;
            let _ = write!(s, "{x:02x}");
            s
        })
}

fn hex_to_bytes(s: &str) -> Vec<u8> {
    assert!(s.len() % 2 == 0, "odd-length hex");
    (0..s.len())
        .step_by(2)
        .map(|i| u8::from_str_radix(&s[i..i + 2], 16).expect("hex byte"))
        .collect()
}

/// Decode a whole-CBOR payload `.bin` to `T`, assert its JSON projection
/// equals the `.json` mirror, then re-encode and assert byte-exact
/// equality with the `.bin`.
fn check_payload<T>(name: &str)
where
    T: serde::Serialize + DeserializeOwned,
{
    let bin = read_bin(name);
    let value: T = from_cbor_bytes(&bin).unwrap_or_else(|e| panic!("decode CBOR {name}: {e}"));

    let got = serde_json::to_value(&value).unwrap_or_else(|e| panic!("{name}: value -> json: {e}"));
    assert_eq!(
        got,
        read_json(name),
        "{name}: decoded value != .json mirror"
    );

    let reencoded = to_cbor_bytes(&value);
    assert_eq!(
        reencoded,
        bin,
        "{name}: re-encoded bytes != .bin\n got: {}\n exp: {}",
        hex(&reencoded),
        hex(&bin),
    );

    assert_ids_are_byte_strings_only::<T>(name, &bin);
}

/// Every 16-byte id on the native wire is a CBOR byte string of exactly 16
/// bytes, as the engine's codec reads it: the same id sent as an array of 16
/// integers is refused. Each 16-byte byte string in the case is replaced, one
/// at a time, by that array, and the typed decode must fail.
fn assert_ids_are_byte_strings_only<T: DeserializeOwned>(name: &str, bin: &[u8]) {
    use ciborium::value::Value;

    fn id_paths(value: &Value, path: &mut Vec<usize>, out: &mut Vec<Vec<usize>>) {
        match value {
            Value::Bytes(bytes) if bytes.len() == 16 => out.push(path.clone()),
            Value::Array(items) => {
                for (at, item) in items.iter().enumerate() {
                    path.push(at);
                    id_paths(item, path, out);
                    path.pop();
                }
            }
            Value::Map(entries) => {
                for (at, (_, item)) in entries.iter().enumerate() {
                    path.push(at);
                    id_paths(item, path, out);
                    path.pop();
                }
            }
            // A tagged byte string is a bignum (a wide memory id), not a
            // 16-byte id.
            _ => {}
        }
    }

    fn at_path<'v>(value: &'v mut Value, path: &[usize]) -> &'v mut Value {
        let Some((&first, rest)) = path.split_first() else {
            return value;
        };
        match value {
            Value::Array(items) => at_path(&mut items[first], rest),
            Value::Map(entries) => at_path(&mut entries[first].1, rest),
            _ => unreachable!("id path leads through a container"),
        }
    }

    let generic: Value =
        from_cbor_bytes(bin).unwrap_or_else(|e| panic!("{name}: generic decode: {e}"));
    let mut paths = Vec::new();
    id_paths(&generic, &mut Vec::new(), &mut paths);
    for path in paths {
        let mut mutated = generic.clone();
        let slot = at_path(&mut mutated, &path);
        let Value::Bytes(id) = slot else {
            unreachable!("path names a byte string")
        };
        *slot = Value::Array(id.iter().map(|&b| Value::Integer(b.into())).collect());
        assert!(
            from_cbor_bytes::<T>(&to_cbor_bytes(&mutated)).is_err(),
            "{name}: the 16-byte id at {path:?} decoded from an array of integers"
        );
    }
}

/// Decode a full `Frame` `.bin`, assert its header fields and payload
/// match the `.json` frame mirror, then re-encode byte-exact.
fn check_frame(name: &str) {
    let bin = read_bin(name);
    let expected = read_json(name);

    let (frame, rest) =
        Frame::decode(&bin).unwrap_or_else(|e| panic!("decode frame {name}: {e:?}"));
    assert!(rest.is_empty(), "{name}: trailing bytes after frame");

    let expected_opcode = {
        let h = expected["opcode_hex"].as_str().expect("opcode_hex");
        u16::from_str_radix(h.trim_start_matches("0x"), 16).expect("opcode hex")
    };
    assert_eq!(frame.opcode, expected_opcode, "{name}: opcode");
    assert_eq!(
        u64::from(frame.flags),
        expected["flags"].as_u64().expect("flags"),
        "{name}: flags"
    );
    assert_eq!(
        u64::from(frame.stream_id),
        expected["stream_id"].as_u64().expect("stream_id"),
        "{name}: stream_id"
    );
    assert_eq!(
        frame.payload.len() as u64,
        expected["payload_len"].as_u64().expect("payload_len"),
        "{name}: payload_len"
    );

    let expected_payload = hex_to_bytes(expected["payload_hex"].as_str().expect("payload_hex"));
    assert_eq!(
        frame.payload, expected_payload,
        "{name}: frame payload bytes"
    );

    let reencoded = frame
        .encode()
        .expect("corpus frames fit the 24-bit length field");
    assert_eq!(reencoded, bin, "{name}: re-encoded frame != .bin");
}

/// `req_encode_vector_direct.bin` is `CBOR map ++ raw LE f32`, so it needs the
/// prefix codec plus the trailing-vector seam rather than the whole-buffer
/// decode `check_payload` uses. Decode the CBOR prefix, attach the trailer to
/// `vector`, check the JSON projection (the `.json` mirror omits `vector`,
/// which is `serde(skip)`), then re-encode prefix + trailer byte-exact.
fn check_vector_payload(name: &str) {
    let bin = read_bin(name);

    let (mut req, consumed): (EncodeVectorDirectRequest, usize) =
        from_cbor_prefix(&bin).unwrap_or_else(|e| panic!("decode CBOR {name}: {e}"));
    req.vector = le_bytes_to_f32_vec(&bin[consumed..]).expect("trailing f32");
    assert_eq!(req.vector, vec![1.0_f32, 0.5, -0.25, 0.125]);

    let got = serde_json::to_value(&req).expect("value -> json");
    assert_eq!(
        got,
        read_json(name),
        "{name}: decoded value != .json mirror"
    );

    let mut reencoded = to_cbor_bytes(&req);
    assert_eq!(reencoded.len(), consumed, "CBOR prefix invariant to vector");
    reencoded.extend_from_slice(&f32_slice_to_le_bytes(&req.vector));
    assert_eq!(reencoded, bin, "{name}: re-encoded bytes != .bin");
}

/// The ENCODE_VECTOR_DIRECT *frame* payload is `CBOR map ++ raw LE f32`.
/// Decode the prefix to the struct, read the trailer into `vector`, then
/// re-encode (CBOR prefix + trailer) and assert the whole frame is byte-exact.
fn check_vector_frame(name: &str) {
    let bin = read_bin(name);
    let (frame, rest) = Frame::decode(&bin).expect("decode frame");
    assert_eq!(rest, &[] as &[u8]);

    let body = strip_envelope(name, &frame.payload, false);
    let (mut req, consumed): (EncodeVectorDirectRequest, usize) =
        from_cbor_prefix(body).expect("cbor prefix");
    req.vector = le_bytes_to_f32_vec(&body[consumed..]).expect("trailing f32");
    // LE trailer: 0000803f 0000003f 000080be 0000003e.
    assert_eq!(req.vector, vec![1.0_f32, 0.5, -0.25, 0.125]);

    let mut payload = to_cbor_bytes(&req);
    assert_eq!(payload.len(), consumed, "CBOR prefix invariant to vector");
    payload.extend_from_slice(&f32_slice_to_le_bytes(&req.vector));
    assert_eq!(payload, body, "re-encoded payload != frame body");

    let rebuilt = frame
        .encode()
        .expect("corpus frames fit the 24-bit length field");
    assert_eq!(rebuilt, bin, "re-encoded frame != .bin");
}

// ---------------------------------------------------------------------------
// Case registry, driven by `index.json`.
//
// The case list used to be a hand-written sequence of `check_payload::<T>(name)`
// calls. It covered every case, but nothing said so: add a vector to the corpus
// and Rust would silently not test it, while Python and TypeScript — both
// index-driven — would fail loudly. Registering the handlers by name and
// iterating the index closes that asymmetry.
//
// A `Box<dyn Fn(&str)>` is what lets heterogeneous `check_payload::<T>` share
// one map: each monomorphised instance already has the shape `fn(&str)`.
// ---------------------------------------------------------------------------

type Checker = Box<dyn Fn(&str)>;

fn registry() -> BTreeMap<&'static str, Checker> {
    let mut m: BTreeMap<&'static str, Checker> = BTreeMap::new();

    /// `payload!("case_name", TypeName)` — whole-buffer CBOR round-trip.
    macro_rules! payload {
        ($name:literal, $t:ty) => {
            m.insert($name, Box::new(check_payload::<$t>) as Checker);
        };
    }

    payload!("req_hello", HelloPayload);
    payload!("req_auth", AuthPayload);
    payload!("resp_welcome", WelcomePayload);
    payload!("resp_auth_ok", AuthOkPayload);
    m.insert("req_encode", Box::new(check_encode_source_context));
    payload!("req_encode_trace", EncodeRequest);
    payload!("req_encode_allow_duplicates", EncodeRequest);
    payload!("req_recall", RecallRequest);
    payload!("req_forget", ForgetRequest);
    payload!("req_encode_act_as", EncodeRequest);
    payload!("req_recall_act_as", RecallRequest);
    payload!("req_forget_act_as", ForgetRequest);
    payload!("req_plan_act_as", PlanRequest);
    payload!("req_reason_act_as", ReasonRequest);
    payload!("req_entity_create_act_as", EntityCreateRequest);
    payload!("resp_auth_ok_act_as", AuthOkPayload);
    payload!("resp_error_act_as_denied", ErrorResponse);
    payload!("resp_encode", EncodeResponse);
    payload!("resp_encode_trace", EncodeResponse);
    m.insert("resp_recall", Box::new(check_recall_exchange));
    payload!("resp_recall_trace", RecallResponseFrame);
    // The two shapes a top-K response structurally cannot carry: a cell whose
    // value is disputed, and the explicit "there is no such fact".
    payload!("resp_recall_contested", RecallResponseFrame);
    payload!("resp_recall_empty", RecallResponseFrame);
    payload!("resp_recall_semantic_unavailable", RecallResponseFrame);
    payload!("resp_recall_semantic_partial", RecallResponseFrame);
    payload!("resp_recall_semantic_approximate", RecallResponseFrame);
    payload!("resp_recall_slots_partial", RecallResponseFrame);
    payload!("resp_recall_trace_space_reads", RecallResponseFrame);
    payload!("req_memory_get", MemoryGetRequest);
    payload!("resp_memory_get", MemoryGetResponse);
    payload!("req_memory_similar", MemorySimilarRequest);
    payload!("resp_memory_similar", MemorySimilarResponse);
    payload!("req_memory_speakers", MemorySpeakersRequest);
    payload!("resp_memory_speakers", MemorySpeakersResponse);
    payload!("req_memory_list", MemoryListRequest);
    payload!("resp_memory_list", MemoryListResponseFrame);
    payload!("req_memory_inspect", MemoryInspectRequest);
    payload!("req_memory_inspect_page", MemoryInspectRequest);
    payload!("resp_memory_inspect_page", MemoryInspectResponse);
    m.insert("resp_memory_inspect", Box::new(check_inspection_generation));
    m.insert(
        "resp_memory_inspect_truncated",
        Box::new(check_inspection_generation),
    );
    payload!("req_graph_fetch", GraphFetchRequest);
    payload!("resp_graph_fetch", GraphFetchResponseFrame);
    payload!("resp_forget", ForgetResponse);
    payload!("req_memory_history", MemoryHistoryRequest);
    payload!("resp_memory_history", MemoryHistoryResponse);
    payload!("req_memory_related", MemoryRelatedRequest);
    payload!("resp_memory_related", MemoryRelatedResponse);
    payload!("req_memory_supersede", MemorySupersedeRequest);
    payload!("resp_memory_supersede", MemorySupersedeResponse);
    payload!("req_memory_restore", RestoreRequest);
    payload!("resp_memory_restore", RestoreResponse);
    payload!("req_memory_reextract", ReextractRequest);
    payload!("resp_memory_reextract", ReextractResponse);
    payload!("resp_memory_lagged_event", SubscriptionEvent);
    payload!("resp_memory_live_lagged_event", SubscriptionEvent);
    payload!("resp_memory_forgotten_event", SubscriptionEvent);
    payload!("resp_memory_superseded_event", SubscriptionEvent);
    payload!("resp_memory_restored_event", SubscriptionEvent);
    payload!("resp_memory_lifecycle_event", SubscriptionEvent);
    payload!("resp_memory_halted_event", SubscriptionEvent);
    payload!("req_entity_create", EntityCreateRequest);
    payload!("resp_entity_create", EntityCreateResponse);
    payload!("req_statement_create", StatementCreateRequest);
    payload!("resp_statement_create", StatementCreateResponse);
    payload!("req_relation_create", RelationCreateRequest);
    payload!("req_relation_create_open", RelationCreateRequest);
    payload!("resp_relation_create", RelationCreateResponse);
    payload!("req_schema_upload", SchemaUploadRequest);
    payload!("req_schema_upload_user_labels", SchemaUploadRequest);
    payload!("resp_schema_upload", SchemaUploadResponse);
    m.insert(
        "resp_schema_upload_invalid_role",
        Box::new(check_schema_issue),
    );
    payload!("req_materialize_procedural", MaterializeProceduralRequest);
    payload!("resp_materialize_procedural", MaterializeProceduralResponse);
    payload!("resp_entity_get", EntityGetResponse);
    payload!("resp_entity_list", EntityListResponseFrame);
    payload!("resp_entity_resolve", EntityResolveResponse);
    payload!("resp_statement_get", StatementGetResponse);
    payload!("resp_statement_list", StatementListResponseFrame);
    payload!("resp_relation_list", RelationListFromResponseFrame);
    payload!("resp_plan", PlanResponseFrame);
    payload!("resp_plan_trace", PlanResponseFrame);
    payload!("resp_reason", ReasonResponseFrame);
    payload!("resp_reason_trace", ReasonResponseFrame);
    payload!("resp_link", LinkResponse);
    payload!("resp_txn_begin", TxnBeginResponse);
    payload!("resp_txn_commit", TxnCommitResponse);
    payload!("resp_txn_abort", TxnAbortResponse);
    payload!("resp_get_capabilities", GetCapabilitiesResponse);
    payload!("resp_subscribe_event", SubscriptionEvent);
    payload!("req_space_create", SpaceCreateRequest);
    payload!("req_space_create_extraction_disabled", SpaceCreateRequest);
    payload!("req_space_list", SpaceListRequest);
    payload!("req_space_delete", SpaceDeleteRequest);
    payload!("resp_space_create", SpaceCreateResponse);
    payload!("resp_space_list", SpaceListResponse);
    payload!("resp_space_delete", SpaceDeleteResponse);
    payload!("req_space_state", SpaceStateRequest);
    payload!("resp_space_state", SpaceStateResponse);
    payload!("resp_space_state_bytes", SpaceStateResponse);
    m.insert(
        "resp_space_status_schema_rederivation",
        Box::new(check_schema_rederivation),
    );
    payload!("req_space_status", SpaceStatusRequest);
    payload!("resp_space_status", SpaceStatusResponse);
    payload!("req_receipt_lookup", ReceiptLookupRequest);
    payload!("req_receipt_lookup_by_request_id", ReceiptLookupRequest);
    payload!("resp_receipt_lookup_found", ReceiptLookupResponse);
    payload!("resp_receipt_lookup_in_flight", ReceiptLookupResponse);
    payload!("resp_receipt_lookup_not_found", ReceiptLookupResponse);
    payload!("req_session_create", SessionCreateRequest);
    payload!("req_session_get", SessionGetRequest);
    payload!("req_session_list", SessionListRequest);
    payload!("req_session_delete", SessionDeleteRequest);
    payload!("resp_session_create", SessionCreateResponse);
    payload!("resp_session_get", SessionView);
    payload!("resp_session_list", SessionListResponse);
    payload!("resp_session_delete", SessionDeleteResponse);
    payload!("req_llm_credential_put", LlmCredentialPutRequest);
    payload!("req_llm_credential_put_model", LlmCredentialPutRequest);
    payload!("resp_llm_credential_put", LlmCredentialPutResponse);
    payload!("req_llm_credential_get", LlmCredentialGetRequest);
    payload!("resp_llm_credential_get", LlmCredentialGetResponse);
    // The absent arm is pinned separately: `None` is the state a namespace
    // sits in before it registers anything, so its encoding is contract.
    payload!("resp_llm_credential_get_absent", LlmCredentialGetResponse);
    payload!("req_llm_credential_delete", LlmCredentialDeleteRequest);
    payload!("resp_llm_credential_delete", LlmCredentialDeleteResponse);
    payload!("req_llm_credential_verify", LlmCredentialVerifyRequest);
    payload!("resp_llm_credential_verify", LlmCredentialVerifyResponse);
    payload!("resp_llm_credential_verify_ok", LlmCredentialVerifyResponse);
    payload!(
        "resp_llm_credential_verify_not_found",
        LlmCredentialVerifyResponse
    );
    payload!(
        "resp_llm_credential_verify_unreachable",
        LlmCredentialVerifyResponse
    );
    payload!(
        "resp_llm_credential_verify_refused_by_policy",
        LlmCredentialVerifyResponse
    );
    payload!(
        "resp_llm_credential_verify_tls_error",
        LlmCredentialVerifyResponse
    );
    payload!(
        "resp_llm_credential_verify_timeout",
        LlmCredentialVerifyResponse
    );
    payload!(
        "resp_llm_credential_verify_rate_limited",
        LlmCredentialVerifyResponse
    );

    payload!("req_embed_credential_put", EmbedCredentialPutRequest);
    payload!("resp_embed_credential_put", EmbedCredentialPutResponse);
    payload!("req_embed_credential_get", EmbedCredentialGetRequest);
    payload!("resp_embed_credential_get", EmbedCredentialGetResponse);
    // Pinned separately from the present arm: an absent embedding credential
    // encodes `credential` as an explicit CBOR null rather than omitting the
    // key, so a client that omits it writes different bytes for the state
    // every namespace sits in before it registers anything.
    payload!(
        "resp_embed_credential_get_absent",
        EmbedCredentialGetResponse
    );
    payload!("req_embed_credential_delete", EmbedCredentialDeleteRequest);
    payload!(
        "resp_embed_credential_delete",
        EmbedCredentialDeleteResponse
    );
    payload!("req_entity_type_list", EntityTypeListRequest);
    payload!("resp_entity_type_list", EntityTypeListResponseFrame);
    payload!("req_extractor_list", ExtractorListRequest);
    payload!("resp_extractor_list", ExtractorListResponseFrame);
    payload!("resp_pong", PongResponse);
    payload!("resp_server_ping", ServerPingResponse);

    payload!("req_query_explain", QueryExplainRequest);
    payload!("req_query_trace", QueryTraceRequest);
    payload!("resp_query_explain", QueryExplainResponse);
    payload!("resp_query_trace", QueryTraceResponse);

    payload!("req_entity_get", EntityGetRequest);
    payload!("req_entity_update", EntityUpdateRequest);
    payload!("req_entity_rename", EntityRenameRequest);
    payload!("req_entity_merge", EntityMergeRequest);
    payload!("req_entity_unmerge", EntityUnmergeRequest);
    payload!("req_entity_resolve", EntityResolveRequest);
    payload!("req_entity_list", EntityListRequest);
    payload!("req_entity_tombstone", EntityTombstoneRequest);
    payload!("resp_entity_update", EntityUpdateResponse);
    payload!("resp_entity_rename", EntityRenameResponse);
    payload!("resp_entity_merge", EntityMergeResponse);
    payload!("resp_entity_unmerge", EntityUnmergeResponse);
    payload!("resp_entity_tombstone", EntityTombstoneResponse);
    payload!("resp_entity_get_merged", EntityGetResponse);
    payload!("req_relation_get", RelationGetRequest);
    payload!("req_relation_supersede", RelationSupersedeRequest);
    payload!("req_relation_tombstone", RelationTombstoneRequest);
    payload!("req_relation_list_from", RelationListFromRequest);
    payload!("req_relation_list_to", RelationListToRequest);
    payload!("req_relation_traverse", RelationTraverseRequest);
    payload!("resp_relation_get", RelationGetResponse);
    payload!("resp_relation_get_open", RelationGetResponse);
    payload!("resp_relation_supersede", RelationSupersedeResponse);
    payload!("resp_relation_tombstone", RelationTombstoneResponse);
    payload!("resp_relation_list_to", RelationListToResponseFrame);
    payload!("resp_relation_traverse", RelationTraverseResponseFrame);
    payload!("req_statement_get", StatementGetRequest);
    payload!("req_statement_supersede", StatementSupersedeRequest);
    payload!("req_statement_tombstone", StatementTombstoneRequest);
    payload!("req_statement_retract", StatementRetractRequest);
    payload!(
        "req_statement_resolve_conflict",
        StatementResolveConflictRequest
    );
    payload!("req_statement_void", StatementVoidRequest);
    payload!("req_statement_retier", StatementRetierRequest);
    payload!("req_statement_history", StatementHistoryRequest);
    payload!("req_statement_list", StatementListRequest);
    payload!("resp_statement_supersede", StatementSupersedeResponse);
    payload!("resp_statement_tombstone", StatementTombstoneResponse);
    payload!("resp_statement_retract", StatementRetractResponse);
    payload!(
        "resp_statement_resolve_conflict",
        StatementResolveConflictResponse
    );
    payload!("resp_statement_void", StatementVoidResponse);
    payload!("resp_statement_retier", StatementRetierResponse);
    payload!("resp_statement_history", StatementHistoryResponseFrame);
    payload!("req_schema_get", SchemaGetRequest);
    payload!("req_schema_list", SchemaListRequest);
    payload!("req_schema_validate", SchemaValidateRequest);
    payload!("req_schema_replace", SchemaReplaceRequest);
    payload!("req_schema_drop", SchemaDropRequest);
    payload!("req_schema_upload_act_as_grant", SchemaUploadRequest);
    payload!("req_schema_upload_space_scope", SchemaUploadRequest);
    payload!("req_schema_get_act_as", SchemaGetRequest);
    payload!("req_schema_list_act_as", SchemaListRequest);
    payload!("req_schema_validate_act_as", SchemaValidateRequest);
    payload!("req_schema_replace_act_as_grant", SchemaReplaceRequest);
    payload!("req_schema_drop_act_as_grant", SchemaDropRequest);
    payload!("resp_schema_get", SchemaGetResponse);
    payload!("resp_schema_list", SchemaListResponseFrame);
    payload!("resp_schema_validate", SchemaValidateResponse);
    payload!("resp_schema_replace", SchemaReplaceResponse);
    payload!("resp_schema_drop", SchemaDropResponse);
    payload!("req_txn_begin", TxnBeginRequest);
    payload!("req_txn_commit", TxnCommitRequest);
    payload!("req_txn_abort", TxnAbortRequest);
    payload!("req_subscribe", SubscribeRequest);
    payload!("req_unsubscribe", UnsubscribeRequest);
    payload!("resp_unsubscribe", UnsubscribeResponse);
    payload!("req_ping", PingRequest);
    payload!("req_client_pong", ClientPongRequest);
    payload!("req_bye", ByeRequest);
    payload!("req_cancel_stream", CancelStreamRequest);
    payload!("req_get_capabilities", GetCapabilitiesRequest);
    payload!("req_get_capabilities_act_as", GetCapabilitiesRequest);
    payload!("req_link", LinkRequest);
    payload!("req_unlink", UnlinkRequest);
    payload!("resp_unlink", UnlinkResponse);
    payload!("resp_encode_vector_direct", EncodeResponse);
    payload!("resp_cancel_stream_ack", CancelStreamAck);

    payload!(
        "req_admin_list_merge_proposals",
        AdminListMergeProposalsRequest
    );
    payload!(
        "resp_admin_list_merge_proposals",
        AdminListMergeProposalsResponse
    );
    payload!("req_admin_approve_merge", AdminApproveMergeRequest);
    payload!("resp_admin_approve_merge", AdminApproveMergeResponse);
    payload!("req_admin_reject_merge", AdminRejectMergeRequest);
    payload!("resp_admin_reject_merge", AdminRejectMergeResponse);
    payload!(
        "req_admin_list_pending_contradictions",
        AdminListPendingContradictionsRequest
    );
    payload!(
        "resp_admin_list_pending_contradictions",
        AdminListPendingContradictionsResponse
    );

    // One ERROR body per category; all share `ErrorResponse`.
    payload!("resp_error_protocol", ErrorResponse);
    payload!("resp_error_authentication", ErrorResponse);
    payload!("resp_error_authorization", ErrorResponse);
    payload!("resp_error_validation", ErrorResponse);
    payload!("resp_error_not_found", ErrorResponse);
    payload!("resp_error_conflict", ErrorResponse);
    payload!("resp_error_lifecycle_already_superseded", ErrorResponse);
    payload!("resp_error_lifecycle_forgotten", ErrorResponse);
    payload!("resp_error_lifecycle_hard_forgotten", ErrorResponse);
    payload!("resp_error_lifecycle_restore_window_closed", ErrorResponse);
    payload!("resp_error_resource_exhausted", ErrorResponse);
    payload!("resp_error_internal", ErrorResponse);
    payload!("resp_error_unavailable", ErrorResponse);
    payload!("resp_error_operator_intervention", ErrorResponse);
    payload!("resp_error_vector_space_mismatch", ErrorResponse);
    payload!("resp_error_space_required", ErrorResponse);
    payload!("resp_error_exact_space_unsupported", ErrorResponse);
    payload!("resp_error_encode_missing_subject", ErrorResponse);
    payload!(
        "resp_error_llm_credential_base_url_key_required",
        ErrorResponse
    );
    payload!("resp_error_llm_credential_missing", ErrorResponse);

    // Full-frame cases: 31-byte header + payload.
    m.insert("frame_hello", Box::new(check_frame) as Checker);
    m.insert("frame_welcome", Box::new(check_frame) as Checker);
    m.insert("frame_encode", Box::new(check_frame) as Checker);
    m.insert("frame_error", Box::new(check_frame) as Checker);
    m.insert("frame_recall_eos", Box::new(check_frame) as Checker);
    m.insert(
        "frame_encode_vector_direct",
        Box::new(check_frame) as Checker,
    );

    // The two ENCODE_VECTOR_DIRECT cases carry `CBOR map ++ raw LE f32`, so
    // they need the prefix codec plus the trailing-vector seam rather than the
    // whole-buffer decode the others use.
    m.insert(
        "req_encode_vector_direct",
        Box::new(check_vector_payload) as Checker,
    );
    m.insert(
        "frame_encode_vector_direct",
        Box::new(check_vector_frame) as Checker,
    );

    m
}

/// Every case the vendored `index.json` declares.
fn index_cases() -> Vec<String> {
    let text = std::fs::read_to_string(corpus_dir().join("index.json")).expect("read index.json");
    let index: serde_json::Value = serde_json::from_str(&text).expect("parse index.json");
    index
        .as_array()
        .expect("index.json is an array")
        .iter()
        .map(|c| c["name"].as_str().expect("case name").to_string())
        .collect()
}

#[test]
fn req_space_create_extraction_disabled_decodes_disabled() {
    let request: SpaceCreateRequest =
        from_cbor_bytes(&read_bin("req_space_create_extraction_disabled"))
            .expect("decode SPACE_CREATE with extraction disabled");
    assert_eq!(request.extraction, ExtractionMode::Disabled);
}

#[test]
fn every_corpus_case_has_a_handler() {
    let reg = registry();
    let cases = index_cases();
    assert!(!cases.is_empty(), "index.json produced no cases");

    let missing: Vec<&String> = cases
        .iter()
        .filter(|n| !reg.contains_key(n.as_str()))
        .collect();
    assert!(
        missing.is_empty(),
        "corpus cases with no Rust handler — add them to registry(), or they go untested \
         here while Python and TypeScript check them: {missing:#?}"
    );

    // The other direction: a handler for a case the corpus no longer carries is
    // dead weight that reads like coverage.
    let names: std::collections::BTreeSet<&str> = cases.iter().map(String::as_str).collect();
    let stale: Vec<&&str> = reg.keys().filter(|k| !names.contains(*k)).collect();
    assert!(
        stale.is_empty(),
        "handlers for cases not in index.json — delete them: {stale:#?}"
    );
}

#[test]
fn all_corpus_cases_round_trip() {
    let reg = registry();
    let cases = index_cases();
    for required in [
        "req_schema_upload_user_labels",
        "resp_schema_upload_invalid_role",
        "resp_space_status_schema_rederivation",
    ] {
        assert!(
            cases.iter().any(|name| name == required),
            "corpus index lacks {required}"
        );
    }
    for name in cases {
        let check = reg.get(name.as_str()).unwrap_or_else(|| {
            panic!("no handler for {name}; every_corpus_case_has_a_handler should have caught this")
        });
        check(&name);
    }
}

fn recall_space_reads() -> Vec<RecallTraceSpaceRead> {
    vec![
        RecallTraceSpaceRead {
            space: [7; 16],
            tip: Some(RecallTraceSpaceTip {
                frames: u64::MAX,
                rows: (1_u64 << 53) + 1,
            }),
            coverage: RecallTraceCoverage::Behind,
            strategy: RecallTraceReadStrategy::Rescore,
            frames_opened: Some(2),
            rows_visited: Some(300),
            rows_scored: Some(298),
            rows_dropped_dead: Some(2),
            hits: 3,
            latency_micros: u64::MAX,
            planned: Some(RecallTraceVectorPlan {
                path: RecallTraceVectorPath::ExactBounded,
                regime: RecallTraceVectorRegime::OverMatches,
                ef: None,
                rows: Some(300),
                estimate_micros: Some(9000),
                share_micros: Some(4000),
                index_wanted: true,
            }),
            disk_ivf: None,
        },
        RecallTraceSpaceRead {
            space: [8; 16],
            tip: None,
            coverage: RecallTraceCoverage::Covered,
            strategy: RecallTraceReadStrategy::SharedHnsw,
            frames_opened: None,
            rows_visited: None,
            rows_scored: None,
            rows_dropped_dead: None,
            hits: 0,
            latency_micros: 80,
            planned: None,
            disk_ivf: None,
        },
    ]
}

fn cbor_field<'a>(value: &'a ciborium::value::Value, key: &str) -> &'a ciborium::value::Value {
    let (_, field) = value
        .as_map()
        .expect("map")
        .iter()
        .find(|(k, _)| k.as_text() == Some(key))
        .unwrap_or_else(|| panic!("missing CBOR field {key}"));
    field
}

fn cbor_field_mut<'a>(
    value: &'a mut ciborium::value::Value,
    key: &str,
) -> &'a mut ciborium::value::Value {
    value
        .as_map_mut()
        .expect("map")
        .iter_mut()
        .find(|(k, _)| k.as_text() == Some(key))
        .map(|(_, v)| v)
        .expect("field")
}

#[test]
fn recall_space_read_types_round_trip() {
    for read in recall_space_reads() {
        let wire = to_cbor_bytes(&read);
        assert_eq!(
            from_cbor_bytes::<RecallTraceSpaceRead>(&wire).unwrap(),
            read
        );
        let mut raw: ciborium::value::Value = from_cbor_bytes(&wire).unwrap();
        assert_eq!(
            cbor_field_mut(&mut raw, "space")
                .as_bytes()
                .map(Vec::as_slice),
            Some(read.space.as_slice())
        );
        let keys: Vec<_> = raw
            .as_map()
            .unwrap()
            .iter()
            .map(|(k, _)| k.as_text().unwrap())
            .collect();
        assert_eq!(
            keys,
            [
                "space",
                "tip",
                "coverage",
                "strategy",
                "frames_opened",
                "rows_visited",
                "rows_scored",
                "rows_dropped_dead",
                "hits",
                "latency_micros",
                "planned",
            ]
        );
    }
    let tip = RecallTraceSpaceTip {
        frames: u64::MAX,
        rows: (1_u64 << 53) + 1,
    };
    assert_eq!(
        from_cbor_bytes::<RecallTraceSpaceTip>(&to_cbor_bytes(&tip)).unwrap(),
        tip
    );
}

#[test]
fn subscription_cursors_match_the_native_corpus() {
    check_payload::<SubscribeRequest>("req_subscribe");
    check_payload::<UnsubscribeResponse>("resp_unsubscribe");

    let request: SubscribeRequest = from_cbor_bytes(&read_bin("req_subscribe")).unwrap();
    let response: UnsubscribeResponse = from_cbor_bytes(&read_bin("resp_unsubscribe")).unwrap();
    let from = request.from_cursor.expect("resume cursor");
    let final_cursor = response.final_cursor.expect("final cursor");
    assert_eq!(from.generation, [1; 16]);
    assert_eq!(from.position, 4096);
    assert_eq!(final_cursor.generation, from.generation);
    assert_eq!(final_cursor.position, 4211);
}

/// A subscriber that falls behind the live business feed receives one
/// `live_lagged` notice under event type 35: the journal cursor already
/// reached and the count of lost live events, with no memory id. A `lagged`
/// tag is a journal-retention gap and cannot carry the live notice's fields.
#[test]
fn a_live_feed_loss_notice_decodes_with_its_cursor_and_missed_count() {
    use brain_db_sdk::wire::cbor::CborError;
    use ciborium::value::Value;

    let bytes = read_bin("resp_memory_live_lagged_event");
    let event: SubscriptionEvent = from_cbor_bytes(&bytes).unwrap();
    assert_eq!(event.event_type, EventType::Lagged);
    assert_eq!(event.memory_id, None);
    let Some(SubscriptionJournalEvent::LiveLagged(notice)) = event.journal.as_deref() else {
        panic!(
            "expected a live_lagged journal notice, got {:?}",
            event.journal
        );
    };
    assert_eq!(notice.cursor.generation, [34; 16]);
    assert_eq!(notice.cursor.position, 42);
    assert_eq!(notice.missed, 7);
    assert_eq!(to_cbor_bytes(&event), bytes);

    let mut retagged: Value = from_cbor_bytes(&bytes).unwrap();
    let journal = cbor_field_mut(&mut retagged, "journal");
    *cbor_field_mut(journal, "type") = Value::Text("lagged".into());
    assert!(matches!(
        from_cbor_bytes::<SubscriptionEvent>(&to_cbor_bytes(&retagged)),
        Err(CborError::Decode(_))
    ));
}

#[test]
fn encode_creator_matches_the_native_corpus() {
    check_encode_source_context("req_encode");
}

fn check_encode_source_context(name: &str) {
    check_payload::<EncodeRequest>(name);
    let request: EncodeRequest = from_cbor_bytes(&read_bin(name)).unwrap();
    let source = request.source_context.expect("source context");
    assert_eq!(serde_json::to_value(&source.creator).unwrap(), "alice");
    assert_eq!(
        serde_json::to_value(&source.submitter).unwrap(),
        "archive-import"
    );
    let [primary, secondary] = source.audience.as_slice() else {
        panic!("expected two audience members");
    };
    assert_eq!(serde_json::to_value(&primary.agent).unwrap(), "Bo");
    assert!(primary.primary);
    assert_eq!(serde_json::to_value(&secondary.agent).unwrap(), "Chen");
    assert!(!secondary.primary);
    assert_eq!(source.lang.as_deref(), Some("en"));
    assert_eq!(source.region.as_deref(), Some("US"));
    let document = source.source.expect("source document");
    assert_eq!(document.id.as_deref(), Some("note-42"));
    assert_eq!(document.title.as_deref(), Some("Observations"));
    assert_eq!(document.part_of.as_deref(), Some("journal-7"));
    let [attachment] = source.attachments.as_slice() else {
        panic!("expected one attachment");
    };
    assert_eq!(attachment.text, "Observation");
    assert_eq!(attachment.media_type, "image/png");
    let created_at = source.created_at.expect("source creation time");
    let TimePoint::Civil(dt) = created_at.value else {
        panic!("expected a civil creation time");
    };
    assert_eq!(
        (dt.year, dt.month, dt.day, dt.hour, dt.minute),
        (2022, 11, 11, 0, 6)
    );
    assert_eq!(created_at.precision, TimePrecision::Minute);
    assert!(created_at.zone.is_none());
    let [segment] = source.segments.as_slice() else {
        panic!("expected one cited source segment");
    };
    assert_eq!(segment.span, Span { start: 0, end: 15 });
    assert_eq!(segment.creator.as_deref(), Some("Morgan"));
    let segment_time = segment.created_at.as_ref().expect("segment creation time");
    assert_eq!(
        segment_time.value,
        TimePoint::Instant(1_667_000_000_000_000_000)
    );
    assert_eq!(segment_time.precision, TimePrecision::Second);

    let delegated: EncodeRequest = from_cbor_bytes(&read_bin("req_encode_act_as")).unwrap();
    assert!(delegated.source_context.is_none());
}

#[test]
fn recall_exchange_matches_the_native_corpus() {
    check_recall_exchange("resp_recall");
}

fn check_recall_exchange(name: &str) {
    check_payload::<RecallResponseFrame>(name);
    let bytes = read_bin(name);
    let frame: RecallResponseFrame = from_cbor_bytes(&bytes).unwrap();
    let [hit] = frame.memories.as_slice() else {
        panic!("expected one recall hit");
    };
    let [before, matched] = hit.exchange.as_slice() else {
        panic!("expected two exchange turns");
    };
    assert_eq!(hit.speaker.as_deref(), Some("alice"));
    assert_eq!(before.speaker.as_deref(), Some("Bo"));
    assert_eq!(matched.speaker, None);
    assert!(!before.matched);
    assert!(matched.matched);
    assert_eq!(matched.memory_id, hit.memory_id);
    assert!(before.created_at.is_none());
    assert_eq!(hit.created_at, matched.created_at);
    assert_eq!(before.ingested_at, 1_700_000_000_023_000_000);
    assert_eq!(hit.ingested_at, 1_700_000_000_123_000_000);
    assert_eq!(matched.ingested_at, hit.ingested_at);
    assert!(before.promoted_assertion.is_none());
    let promotion = hit
        .promoted_assertion
        .as_ref()
        .expect("promoting assertion");
    assert_eq!(matched.promoted_assertion.as_ref(), Some(promotion));
    assert_eq!(promotion.assertion_id.memory_id, hit.memory_id);
    assert_eq!(promotion.assertion_id.generation, 3);
    assert_eq!(promotion.assertion_id.ordinal, 2);
    let time = promotion.time.as_ref().expect("promoting assertion time");
    assert_eq!(time.precision, TimePrecision::Day);
    assert_eq!(time.text.as_deref(), Some("yesterday"));
    assert_eq!(time.span, Some(Span { start: 23, end: 32 }));
}

fn cbor_has_key(value: &ciborium::value::Value, key: &str) -> bool {
    value
        .as_map()
        .expect("map")
        .iter()
        .any(|(k, _)| k.as_text() == Some(key))
}

fn cbor_attachments(rows: &[(&str, &str)]) -> ciborium::value::Value {
    use ciborium::value::Value;
    Value::Array(
        rows.iter()
            .map(|(text, media_type)| {
                Value::Map(vec![
                    (Value::Text("text".into()), Value::Text((*text).into())),
                    (
                        Value::Text("media_type".into()),
                        Value::Text((*media_type).into()),
                    ),
                ])
            })
            .collect(),
    )
}

/// A recalled memory and each exchange turn carry what their attachments are
/// described as, in the order they were supplied.
#[test]
fn a_recall_hit_and_its_turns_carry_their_attachments_in_order() {
    let mut raw: ciborium::value::Value = from_cbor_bytes(&read_bin("resp_recall")).unwrap();
    let hit = &mut cbor_field_mut(&mut raw, "memories").as_array_mut().unwrap()[0];
    hit.as_map_mut().unwrap().push((
        ciborium::value::Value::Text("attachments".into()),
        cbor_attachments(&[
            ("a red kite over the beach", "image/jpeg"),
            ("ticket stub", "image/png"),
        ]),
    ));
    let turn = &mut cbor_field_mut(hit, "exchange").as_array_mut().unwrap()[0];
    turn.as_map_mut().unwrap().push((
        ciborium::value::Value::Text("attachments".into()),
        cbor_attachments(&[("the agenda", "application/pdf")]),
    ));

    let frame: RecallResponseFrame = from_cbor_bytes(&to_cbor_bytes(&raw)).unwrap();
    let [hit] = frame.memories.as_slice() else {
        panic!("expected one recall hit");
    };
    let described = |rows: &[Attachment]| -> Vec<(String, String)> {
        rows.iter()
            .map(|row| (row.text.clone(), row.media_type.clone()))
            .collect()
    };
    assert_eq!(
        described(&hit.attachments),
        [
            (
                "a red kite over the beach".to_owned(),
                "image/jpeg".to_owned()
            ),
            ("ticket stub".to_owned(), "image/png".to_owned()),
        ]
    );
    let [before, matched] = hit.exchange.as_slice() else {
        panic!("expected two exchange turns");
    };
    assert_eq!(
        described(&before.attachments),
        [("the agenda".to_owned(), "application/pdf".to_owned())]
    );
    assert_eq!(matched.attachments, Vec::<Attachment>::new());
    assert_eq!(
        from_cbor_bytes::<RecallResponseFrame>(&to_cbor_bytes(&frame)).unwrap(),
        frame
    );
}

/// A memory or turn without attachments decodes as empty and is encoded
/// without the key.
#[test]
fn a_recall_hit_without_attachments_omits_the_key() {
    let frame: RecallResponseFrame = from_cbor_bytes(&read_bin("resp_recall")).unwrap();
    let [hit] = frame.memories.as_slice() else {
        panic!("expected one recall hit");
    };
    assert_eq!(hit.attachments, Vec::<Attachment>::new());
    assert!(hit.exchange.iter().all(|turn| turn.attachments.is_empty()));

    let mut encoded: ciborium::value::Value = from_cbor_bytes(&to_cbor_bytes(&frame)).unwrap();
    let hit = &mut cbor_field_mut(&mut encoded, "memories")
        .as_array_mut()
        .unwrap()[0];
    assert!(!cbor_has_key(hit, "attachments"));
    for turn in cbor_field_mut(hit, "exchange").as_array().unwrap() {
        assert!(!cbor_has_key(turn, "attachments"));
    }
}

#[test]
fn native_memory_reads_keep_creation_and_ingestion_clocks_separate() {
    for (name, ingested_at) in [
        ("resp_encode", 1_700_000_000_123_000_000),
        ("resp_encode_vector_direct", 1_700_000_000_200_000_000),
    ] {
        check_payload::<EncodeResponse>(name);
        let ack: EncodeResponse = from_cbor_bytes(&read_bin(name)).expect("write acknowledgment");
        assert_eq!(ack.ingested_at, ingested_at, "{name}");
    }
    check_payload::<MemoryListResponseFrame>("resp_memory_list");
    let page: MemoryListResponseFrame =
        from_cbor_bytes(&read_bin("resp_memory_list")).expect("memory list");
    let item = page.items.first().expect("a listed memory");
    assert_eq!(
        item.memory_id,
        90_741_964_512_250_256_923_566_561_981_804_856_388
    );
    let created_at = item.created_at.as_ref().expect("source creation time");
    assert_eq!(created_at.precision, TimePrecision::Minute);
    let TimePoint::Civil(clock) = created_at.value else {
        panic!("expected a civil creation time");
    };
    assert_eq!(
        (clock.year, clock.month, clock.day, clock.hour, clock.minute),
        (2022, 11, 11, 0, 6)
    );
    assert_eq!(item.ingested_at, 1_700_000_000_123_000_000);
}

fn check_schema_issue(name: &str) {
    check_payload::<SchemaUploadResponse>(name);
    let response: SchemaUploadResponse = from_cbor_bytes(&read_bin(name)).unwrap();
    let [issue] = response.validation_errors.as_slice() else {
        panic!("expected one schema issue");
    };
    assert_eq!(issue.code, "InvalidRoleShape");
    assert_eq!(
        (issue.line, issue.column, issue.length, issue.severity),
        (14, 22, 6, 2)
    );
}

#[test]
fn native_inspect_keeps_exact_assertion_identity_and_settlement() {
    check_inspection_generation("resp_memory_inspect");
    check_inspection_generation("resp_memory_inspect_truncated");
}

fn check_inspection_generation(name: &str) {
    check_payload::<MemoryInspectResponse>(name);
    let raw: ciborium::value::Value = from_cbor_bytes(&read_bin(name)).unwrap();
    let inspect = cbor_field(&raw, "assertion_inspect");
    let receipt = cbor_field(inspect, "receipt");
    let generation = cbor_field(receipt, "schema_generation_id");
    assert_eq!(generation.as_bytes().unwrap().as_slice(), &[0x66; 32]);
    let rows = cbor_field(cbor_field(inspect, "assertions"), "rows")
        .as_array()
        .unwrap();
    let expected_rows = usize::from(name == "resp_memory_inspect");
    assert_eq!(rows.len(), expected_rows);
    for row in rows {
        assert_eq!(cbor_field(row, "schema_generation_id"), generation);
    }

    let decoded: MemoryInspectResponse = from_cbor_bytes(&read_bin(name)).expect("memory inspect");
    let record = decoded.artifact.record.expect("stored memory record");
    assert_eq!(record.ingested_at, 1_700_000_000_123_000_000);
    let source = decoded.source_context.expect("source context");
    assert!(source.created_at.is_some());
    assert_eq!(record.created_at, source.created_at);
    let inspect = decoded.assertion_inspect.expect("traced assertion view");
    assert_eq!(
        inspect.assertions.total(),
        u32::try_from(expected_rows).expect("fixture row count fits the wire field")
    );
    assert!(inspect.assertions.next().is_none());
    if let [row] = inspect.assertions.rows() {
        assert_eq!(
            row.assertion_id.memory_id,
            554_597_137_599_862_185_103_829_696_512
        );
        assert_eq!(row.assertion_id.memory_id, decoded.memory_id);
        assert_eq!(
            (row.assertion_id.generation, row.assertion_id.ordinal),
            (5, 1)
        );
        assert_eq!(row.schema_generation_id, [0x66; 32]);
        assert_eq!(row.fallback, AssertionFallbackView::Open);
        assert_eq!(
            row.predicate.as_ref().unwrap().resolution,
            PredicateResolution::Open
        );
        let [subject] = row.roles() else {
            panic!("expected a cited subject");
        };
        assert_eq!(subject.slot, StructuralSlot::Subject);
        assert_eq!(subject.citation, Citation::Span(Span { start: 0, end: 5 }));
        assert_eq!(
            subject.value,
            AssertionValueView::Entity {
                id: [0x44; 16],
                text: Some("niraj".into()),
            }
        );
        let receipt = inspect.receipt.as_ref().expect("admission receipt");
        let AdmitReceiptView::Completed { outcomes, .. } = &receipt.admit else {
            panic!("expected completed admission");
        };
        assert_eq!(
            outcomes.rows()[0].disposition,
            AdmissionDisposition::Admitted(row.assertion_id)
        );
    }
}

#[test]
fn inspect_cursors_round_trip_as_opaque_bytes_for_each_collection() {
    check_payload::<MemoryInspectRequest>("req_memory_inspect_page");
    check_payload::<MemoryInspectResponse>("resp_memory_inspect_page");
    let request: MemoryInspectRequest =
        from_cbor_bytes(&read_bin("req_memory_inspect_page")).unwrap();
    let response: MemoryInspectResponse =
        from_cbor_bytes(&read_bin("resp_memory_inspect_page")).unwrap();
    let view = response.assertion_inspect.unwrap();
    let cursors = request.cursors.unwrap();
    assert_eq!(request.limit, Some(2));
    assert_eq!(
        view.assertions.next(),
        Some(cursors[&InspectCollectionKey::Assertions])
    );
    let ComposeReceiptView::Completed {
        outcomes, unused, ..
    } = view.receipt.unwrap().compose
    else {
        panic!("expected completed compose");
    };
    assert_eq!(
        outcomes.next(),
        Some(cursors[&InspectCollectionKey::ComposeOutcomes])
    );
    assert!(unused.next().is_none());
}

#[test]
fn inspect_continuation_refuses_a_cbor_array_and_a_short_byte_string() {
    let mut request: ciborium::value::Value =
        from_cbor_bytes(&read_bin("req_memory_inspect_page")).unwrap();
    let cursor = cbor_field_mut(cbor_field_mut(&mut request, "cursors"), "assertions");
    let invalid = [
        ciborium::value::Value::Array(vec![ciborium::value::Value::from(1_u8); 52]),
        ciborium::value::Value::Bytes(vec![1; 51]),
    ];
    for invalid_cursor in invalid {
        *cursor = invalid_cursor;
        assert!(from_cbor_bytes::<InspectCursor>(&to_cbor_bytes(cursor)).is_err());
    }
}

#[test]
fn inspect_error_discriminants_keep_their_category_and_field() {
    for (code, number, category) in [
        (
            ErrorCodeWire::InspectRowTooLarge,
            0x0043,
            ErrorCategoryWire::Validation,
        ),
        (
            ErrorCodeWire::InvalidInspectCursor,
            0x004f,
            ErrorCategoryWire::Validation,
        ),
        (
            ErrorCodeWire::StaleInspectCursor,
            0x0067,
            ErrorCategoryWire::Conflict,
        ),
    ] {
        assert_eq!(code as u16, number);
        let decoded = from_cbor_bytes::<ErrorResponse>(&to_cbor_bytes(&ErrorResponse {
            code,
            category,
            message: "inspect refused".into(),
            details: Some(ErrorDetails {
                field: Some("cursors.assertions".into()),
                expected: None,
                actual: None,
                lifecycle_reason: None,
            }),
            retry_after_ms: None,
        }))
        .unwrap();
        let error = brain_db_sdk::BrainError::from_server(decoded);
        assert!(
            matches!(error, brain_db_sdk::BrainError::Server { code: actual, category: kind, response, .. }
            if actual == code && kind == category && response.details.as_ref().and_then(|details| details.field.as_deref()) == Some("cursors.assertions"))
        );
    }
}

#[test]
fn native_receipts_keep_refusals_and_repeated_repairs_in_inspect_and_derived_encode() {
    let inspected_bytes = include_bytes!("../../../conformance/write-receipt-inspect.bin");
    let encoded_bytes = include_bytes!("../../../conformance/write-receipt-derived-encode.bin");
    let inspected: MemoryInspectResponse = from_cbor_bytes(inspected_bytes).unwrap();
    let encoded: EncodeResponse = from_cbor_bytes(encoded_bytes).unwrap();
    assert_eq!(to_cbor_bytes(&inspected), inspected_bytes);
    assert_eq!(to_cbor_bytes(&encoded), encoded_bytes);
    let inspection = inspected.assertion_inspect.unwrap();
    let receipt = inspection.receipt.as_ref().unwrap();
    let extractor = encoded
        .trace
        .as_ref()
        .unwrap()
        .stages
        .iter()
        .find(|stage| stage.name == "extractor")
        .unwrap();
    let encoded_receipt = extractor
        .artifact
        .as_ref()
        .unwrap()
        .receipt
        .as_ref()
        .unwrap();
    assert_eq!(
        encoded_receipt.schema_generation_id,
        receipt.schema_generation_id
    );
    let AdmitReceiptView::Completed {
        diagnostics: encoded_diagnostics,
        ..
    } = &encoded_receipt.admit
    else {
        panic!("expected a derived encode admission receipt");
    };
    assert_eq!(encoded_diagnostics.returned(), 3);
    assert_eq!(
        receipt.detect,
        DetectReceiptView::Failed(DetectFailure::Deferred)
    );
    let ComposeReceiptView::Completed { outcomes, .. } = &receipt.compose else {
        panic!("expected completed composition");
    };
    let ComposeDisposition::Rejected(refusal) = &outcomes.rows()[1].outcome else {
        panic!("expected a compose refusal");
    };
    assert_eq!(refusal.reason(), ComposeReason::MalformedTime);
    assert_eq!(refusal.path().as_str(), "facts[1].time.value");
    let AdmitReceiptView::Completed { diagnostics, .. } = &receipt.admit else {
        panic!("expected completed admission");
    };
    assert_eq!(diagnostics.rows(), encoded_diagnostics.rows());
    let [owner, repaired, repeated] = diagnostics.rows() else {
        panic!("expected an owner diagnostic and two repairs");
    };
    assert_eq!(owner.path(), None);
    assert_eq!(
        repaired.kind(),
        AdmissionDiagnosticKind::StringifiedFieldRepaired
    );
    assert_eq!(repaired.path().unwrap().as_str(), "facts[1].time");
    assert_eq!(repaired, repeated);
    let assertion = &inspection.assertions.rows()[0];
    assert_eq!(assertion.modality, Modality::Recommended);
    assert_eq!(assertion.attribution()[0].basis, AttributionBasis::Stated);
    let time = assertion.time().unwrap();
    assert_eq!(time.precision, TimePrecision::UnknownWithinRange);
    assert_eq!(time.text.as_deref(), Some("2022"));
    assert_eq!(
        time.explanation.as_ref().unwrap().precision.as_ref(),
        "The quote only bounds the fact to the year."
    );
    assert_eq!(
        time.explanation.as_ref().unwrap().reference,
        Some(ReferenceBasis::SaidAt)
    );
}

#[test]
fn native_receipts_reject_legacy_rows_and_invalid_field_paths() {
    use serde_json::json;

    for invalid in [
        json!({"ordinal": 2, "outcome": {"rejected": "malformed_time"}}),
        json!({"ordinal": 2, "outcome": "decoded", "time_path": null}),
        json!({"ordinal": 2, "outcome": {"rejected": {"reason": "malformed_time", "path": "facts[512].time.value", "detail": null}}}),
        json!({"ordinal": 2, "outcome": {"rejected": {"reason": "malformed_time", "path": "facts[0].roles[65536].quote", "detail": null}}}),
        json!({"ordinal": 2, "outcome": {"rejected": {"reason": "malformed_time", "path": "facts[0].source.quote", "detail": null}}}),
    ] {
        assert!(
            from_cbor_bytes::<ComposeReceiptRowView>(&to_cbor_bytes(&invalid)).is_err(),
            "{invalid}"
        );
    }
    for invalid in [
        json!({"ordinal": 1, "kind": "declared_role_mismatch"}),
        json!({"ordinal": 1, "kind": "quote_normalized", "path": null}),
    ] {
        assert!(
            from_cbor_bytes::<AdmissionDiagnostic>(&to_cbor_bytes(&invalid)).is_err(),
            "{invalid}"
        );
    }
    let path: FactFieldPath = "facts[511].roles[65535].quote".parse().unwrap();
    assert_eq!(path.as_str(), "facts[511].roles[65535].quote");
}

#[test]
fn a_replaced_value_kept_denied_is_reported_at_the_fact_polarity() {
    use ciborium::value::Value;

    let diagnostic_map = |path: Value| {
        to_cbor_bytes(&Value::Map(vec![
            (Value::Text("ordinal".into()), Value::Integer(2.into())),
            (
                Value::Text("kind".into()),
                Value::Text("replaced_value_denied".into()),
            ),
            (Value::Text("path".into()), path),
        ]))
    };
    let diagnostic: AdmissionDiagnostic =
        from_cbor_bytes(&diagnostic_map(Value::Text("facts[1].polarity".into()))).unwrap();
    assert_eq!(
        diagnostic.kind(),
        AdmissionDiagnosticKind::ReplacedValueDenied
    );
    assert_eq!(
        diagnostic.path().map(FactFieldPath::as_str),
        Some("facts[1].polarity")
    );
    assert!(from_cbor_bytes::<AdmissionDiagnostic>(&diagnostic_map(Value::Null)).is_err());
}

#[test]
fn native_assertions_keep_nested_content_ordered_attribution_and_anchored_time() {
    use ciborium::value::Value;

    let raw: Value = from_cbor_bytes(&read_bin("resp_memory_inspect")).expect("inspect body");
    let mut row = cbor_field(
        cbor_field(cbor_field(&raw, "assertion_inspect"), "assertions"),
        "rows",
    )
    .as_array()
    .expect("assertion rows")[0]
        .clone();
    let id: AssertionId = from_cbor_bytes(&to_cbor_bytes(cbor_field(&row, "assertion_id")))
        .expect("corpus assertion ID");
    let target = AssertionId {
        generation: (1_u64 << 53) + 1,
        ordinal: 0,
        ..id
    };
    *cbor_field_mut(&mut row, "assertion_id") = from_cbor_bytes(&to_cbor_bytes(&AssertionId {
        ordinal: 1,
        ..target
    }))
    .expect("nested assertion identity");
    let span = Span { start: 6, end: 11 };
    let anchor = AssertionTimeAnchorView {
        target,
        relation: AnchorRelation::After,
        offset: Some(AnchorOffsetView::Exact("PT30M".into())),
    };
    let time = AssertionTimeView {
        text: Some("works".into()),
        span: Some(span),
        value: None,
        precision: TimePrecision::UnknownWithinRange,
        zone: Zone::Floating,
        approximate: true,
        anchor: Some(anchor),
        explanation: Some(AssertionTimeExplanation {
            precision: "Only a range is stated".into(),
            anchor: Some("Relative to the first fact".into()),
            reference: Some(ReferenceBasis::SaidAt),
        }),
        rule: None,
    };
    let content = AssertionFillerView {
        slot: StructuralSlot::Content,
        value: AssertionValueView::Assertion(target),
        citation: Citation::Span(span),
        schema_role: None,
        reference: None,
        label: None,
        question: Some(QuestionView::Whether),
        purpose: None,
    };
    let circumstances = [AssertionFillerView {
        slot: StructuralSlot::Time,
        value: AssertionValueView::Time(Box::new(time.clone())),
        citation: Citation::Span(span),
        schema_role: None,
        reference: None,
        label: None,
        question: None,
        purpose: None,
    }];
    let attribution = [
        AttributionView {
            agent: AttributionAgent::Entity([0x44; 16]),
            basis: AttributionBasis::Stated,
            span: Some(span),
        },
        AttributionView {
            agent: AttributionAgent::Creator,
            basis: AttributionBasis::Shared,
            span: None,
        },
    ];
    let links = [AssertionLinkView {
        kind: LinkKind::Supports,
        target,
    }];
    cbor_field_mut(&mut row, "roles")
        .as_array_mut()
        .unwrap()
        .push(from_cbor_bytes(&to_cbor_bytes(&content)).expect("content CBOR"));
    *cbor_field_mut(&mut row, "circumstances") =
        from_cbor_bytes(&to_cbor_bytes(&circumstances)).unwrap();
    *cbor_field_mut(&mut row, "attribution") =
        from_cbor_bytes(&to_cbor_bytes(&attribution)).unwrap();
    *cbor_field_mut(&mut row, "links") = from_cbor_bytes(&to_cbor_bytes(&links)).unwrap();
    *cbor_field_mut(&mut row, "nested") = Value::Bool(true);
    let bytes = to_cbor_bytes(&row);
    let decoded: AssertionInspectRow = from_cbor_bytes(&bytes).expect("nested assertion");
    assert!(decoded.nested);
    assert_eq!(decoded.assertion_id.generation, target.generation);
    assert_eq!(decoded.roles().last(), Some(&content));
    assert_eq!(decoded.attribution(), attribution.as_slice());
    assert_eq!(decoded.links(), links.as_slice());
    assert_eq!(decoded.time(), Some(&time));
    assert_eq!(to_cbor_bytes(&decoded), bytes);

    let fallback = Value::Map(vec![(
        Value::Text("unstructured".into()),
        Value::Map(vec![(Value::Text("created_at".into()), Value::Null)]),
    )]);
    let bytes = to_cbor_bytes(&fallback);
    let decoded: AssertionFallbackView = from_cbor_bytes(&bytes).expect("unstructured fallback");
    assert_eq!(
        decoded,
        AssertionFallbackView::Unstructured { created_at: None }
    );
    assert_eq!(to_cbor_bytes(&decoded), bytes);
}

fn check_schema_rederivation(name: &str) {
    check_payload::<SpaceStatusResponse>(name);
    let mut raw: ciborium::value::Value = from_cbor_bytes(&read_bin(name)).unwrap();
    let progress = cbor_field_mut(&mut raw, "schema_rederivation");
    assert_eq!(
        cbor_field(progress, "schema_generation_id")
            .as_bytes()
            .unwrap()
            .len(),
        32
    );
    assert_eq!(cbor_field(progress, "state").as_text(), Some("complete"));
    assert_eq!(cbor_field(progress, "scan_complete").as_bool(), Some(true));
    assert!(
        u64::try_from(cbor_field(progress, "examined").as_integer().unwrap()).unwrap()
            > (1_u64 << 53)
    );

    *cbor_field_mut(progress, "state") = ciborium::value::Value::Text("idle".into());
    *cbor_field_mut(progress, "scan_complete") = ciborium::value::Value::Bool(false);
    for key in ["examined", "replaced", "skipped", "pending", "failed"] {
        *cbor_field_mut(progress, key) = ciborium::value::Value::Integer(0.into());
    }
    let idle = to_cbor_bytes(&raw);
    let decoded: SpaceStatusResponse = from_cbor_bytes(&idle).expect("decode idle baseline");
    assert_eq!(to_cbor_bytes(&decoded), idle);
}

#[test]
fn space_status_carries_unkeyed_references_as_a_required_count() {
    let bytes = read_bin("resp_space_status");
    let status: SpaceStatusResponse = from_cbor_bytes(&bytes).unwrap();
    assert_eq!(
        (
            status.open_references,
            status.ambiguous_references,
            status.unkeyed_references,
            status.refused_facts
        ),
        (5, 1, 3, 4)
    );
    let raw: ciborium::value::Value = from_cbor_bytes(&bytes).unwrap();
    let keys: Vec<&str> = raw
        .as_map()
        .unwrap()
        .iter()
        .filter_map(|(key, _)| key.as_text())
        .collect();
    assert_eq!(keys.len(), 25);
    let at = |name: &str| keys.iter().position(|key| *key == name).unwrap();
    assert_eq!(at("unkeyed_references"), at("ambiguous_references") + 1);
    assert_eq!(at("refused_facts"), at("unkeyed_references") + 1);

    let mut missing = raw.clone();
    missing
        .as_map_mut()
        .unwrap()
        .retain(|(key, _)| key.as_text() != Some("unkeyed_references"));
    assert!(from_cbor_bytes::<SpaceStatusResponse>(&to_cbor_bytes(&missing)).is_err());
    for wrong in [
        ciborium::value::Value::Text("3".into()),
        ciborium::value::Value::Integer((-1).into()),
        ciborium::value::Value::Float(3.5),
        ciborium::value::Value::Null,
    ] {
        let mut retyped = raw.clone();
        *cbor_field_mut(&mut retyped, "unkeyed_references") = wrong.clone();
        assert!(
            from_cbor_bytes::<SpaceStatusResponse>(&to_cbor_bytes(&retyped)).is_err(),
            "{wrong:?}"
        );
    }
}

#[test]
fn recall_trace_keeps_two_spaces() {
    let corpus = read_bin("resp_recall_trace");
    let mut frame: RecallResponseFrame = from_cbor_bytes(&corpus).unwrap();
    assert_eq!(to_cbor_bytes(&frame), corpus);
    assert_eq!(
        frame.trace.as_ref().unwrap().diagnostics.graph_truncations,
        1
    );
    let trace = frame.trace.as_mut().unwrap();
    assert_eq!(trace.occurrence.cap, Some(RecallTraceOccurrenceCap::Peers));
    assert_eq!(trace.occurrence.visited, 9);
    trace.space_reads = recall_space_reads();
    let wire = to_cbor_bytes(&frame);
    let decoded: RecallResponseFrame = from_cbor_bytes(&wire).unwrap();
    let reads = &decoded.trace.as_ref().unwrap().space_reads;
    assert_eq!(*reads, recall_space_reads());
    assert_eq!(
        reads.iter().map(|r| r.space).collect::<Vec<_>>(),
        vec![[7; 16], [8; 16]]
    );
    assert_eq!(to_cbor_bytes(&decoded), wire);
    let mut raw: ciborium::value::Value = from_cbor_bytes(&wire).unwrap();
    let trace = cbor_field_mut(&mut raw, "trace");
    let keys: Vec<_> = trace
        .as_map()
        .unwrap()
        .iter()
        .take(4)
        .map(|(k, _)| k.as_text().unwrap())
        .collect();
    assert_eq!(
        keys,
        ["occurrence", "retrievers", "space_reads", "filter_chain"]
    );
}

#[test]
fn recall_trace_names_every_second_hop_path_it_reached() {
    let frame: RecallResponseFrame = from_cbor_bytes(&read_bin("resp_recall_trace")).unwrap();
    let occurrence = &frame.trace.as_ref().unwrap().occurrence;
    assert_eq!((occurrence.admissions, occurrence.reached), (1, 3));
    let hop = &occurrence.hop;
    assert_eq!(
        (hop.reads, hop.hubs_skipped, hop.steps_rejected_by_witness),
        (4, 0, 1)
    );
    let [path] = hop.paths.as_slice() else {
        panic!("one hop path: {:?}", hop.paths)
    };
    assert_eq!(path.r1, Some([7; 16]));
    assert_eq!(path.entity, [8; 16]);
    assert_eq!(path.r2, None, "a target reached by mention has no r2");
    assert_eq!(path.target, path.seed + 1);
    assert_eq!((path.depth, path.admitted), (2, true));
    assert!((path.path_score - 0.25).abs() < f64::EPSILON);
}

#[test]
fn a_recall_trace_carries_its_statement_relevance_evidence_on_the_wire() {
    let mut frame: RecallResponseFrame = from_cbor_bytes(&read_bin("resp_recall_trace")).unwrap();
    let relevance = RecallTraceRelevance {
        verdict: RecallRelevanceWire::Matched,
        question_scale: Some(RecallTraceCosineScale {
            answering: 1,
            other: 4,
            floor: None,
        }),
        statement_scale: Some(RecallTraceCosineScale {
            answering: 6,
            other: 14,
            floor: Some(0.5),
        }),
        hits: vec![RecallTraceHitEvidence {
            memory_id: 7,
            question_cosine: Some(0.6875),
            question: Some(0.25),
            statement_cosine: Some(0.75),
            statement: Some(0.625),
            confidence: 0.625,
            ..RecallTraceHitEvidence::default()
        }],
        ..RecallTraceRelevance::default()
    };
    frame.trace.as_mut().unwrap().diagnostics.relevance = Some(relevance.clone());
    let bytes = to_cbor_bytes(&frame);
    let raw: ciborium::value::Value = from_cbor_bytes(&bytes).unwrap();
    let wire = cbor_field(
        cbor_field(cbor_field(&raw, "trace"), "diagnostics"),
        "relevance",
    );
    let scale = cbor_field(wire, "statement_scale");
    assert_eq!(cbor_field(scale, "answering").as_integer(), Some(6.into()));
    let hit = &cbor_field(wire, "hits").as_array().unwrap()[0];
    assert_eq!(cbor_field(hit, "statement_cosine").as_float(), Some(0.75));
    let decoded: RecallResponseFrame = from_cbor_bytes(&bytes).unwrap();
    assert_eq!(
        decoded.trace.unwrap().diagnostics.relevance,
        Some(relevance)
    );
}

#[test]
fn a_denied_claim_is_read_with_negative_polarity() {
    let frame: RecallResponseFrame = from_cbor_bytes(&read_bin("resp_recall_contested")).unwrap();
    assert!(frame
        .claims
        .iter()
        .all(|claim| claim.polarity == Polarity::Positive));
    let mut raw: ciborium::value::Value =
        from_cbor_bytes(&read_bin("resp_recall_contested")).unwrap();
    let claim = &mut cbor_field_mut(&mut raw, "claims").as_array_mut().unwrap()[0];
    *cbor_field_mut(claim, "polarity") = ciborium::value::Value::Text("negative".into());
    let denied: RecallResponseFrame = from_cbor_bytes(&to_cbor_bytes(&raw)).unwrap();
    assert_eq!(denied.claims[0].polarity, Polarity::Negative);
    claim_without_polarity_is_refused(raw);
}

fn claim_without_polarity_is_refused(mut raw: ciborium::value::Value) {
    let claim = &mut cbor_field_mut(&mut raw, "claims").as_array_mut().unwrap()[0];
    claim
        .as_map_mut()
        .unwrap()
        .retain(|(k, _)| k.as_text() != Some("polarity"));
    assert!(from_cbor_bytes::<RecallResponseFrame>(&to_cbor_bytes(&raw)).is_err());
}

#[test]
fn a_compose_refusal_names_an_unsourced_denial() {
    let refusal: ComposeRefusal = serde_json::from_value(serde_json::json!({
        "reason": "unsourced_denial",
        "path": "facts[0].polarity",
        "detail": null
    }))
    .unwrap();
    assert_eq!(refusal.reason(), ComposeReason::UnsourcedDenial);
    assert_eq!(refusal.path().as_str(), "facts[0].polarity");
    assert_eq!(refusal.detail(), None);
}

#[test]
fn a_fact_that_is_only_the_turns_speech_act_is_refused_at_its_speech_act() {
    let refusal: ComposeRefusal = serde_json::from_value(serde_json::json!({
        "reason": "speech_act",
        "path": "facts[0].speech_act",
        "detail": null
    }))
    .unwrap();
    assert_eq!(refusal.reason(), ComposeReason::SpeechAct);
    assert_eq!(refusal.path().as_str(), "facts[0].speech_act");
    assert_eq!(refusal.detail(), None);
}

#[test]
fn an_ignored_agent_designation_is_a_repair_reported_at_the_role_field() {
    let diagnostic: AdmissionDiagnostic = serde_json::from_value(serde_json::json!({
        "ordinal": 0, "kind": "agent_designation_ignored", "path": "facts[1].roles[0].name"
    }))
    .unwrap();
    assert_eq!(
        diagnostic.kind(),
        AdmissionDiagnosticKind::AgentDesignationIgnored
    );
    assert_eq!(
        diagnostic.path().unwrap().as_str(),
        "facts[1].roles[0].name"
    );
    assert_eq!(
        serde_json::to_value(&diagnostic).unwrap()["kind"],
        "agent_designation_ignored"
    );
    assert!(
        serde_json::from_value::<AdmissionDiagnostic>(serde_json::json!({
            "ordinal": 0, "kind": "agent_designation_ignored", "path": null
        }))
        .is_err()
    );
}

#[test]
fn a_dropped_same_as_claim_is_a_repair_reported_at_the_role_same_as() {
    for (kind, name) in [
        (
            AdmissionDiagnosticKind::SameAsMalformed,
            "same_as_malformed",
        ),
        (AdmissionDiagnosticKind::SameAsNoEntity, "same_as_no_entity"),
    ] {
        // Ops ticket "db-7, which ops call Bluebird": the claim is dropped.
        let diagnostic: AdmissionDiagnostic = serde_json::from_value(serde_json::json!({
            "ordinal": 2, "kind": name, "path": "facts[0].roles[1].same_as"
        }))
        .unwrap();
        assert_eq!(diagnostic.kind(), kind);
        assert_eq!(
            diagnostic.path().unwrap().as_str(),
            "facts[0].roles[1].same_as"
        );
        assert_eq!(serde_json::to_value(&diagnostic).unwrap()["kind"], name);
        assert!(
            serde_json::from_value::<AdmissionDiagnostic>(serde_json::json!({
                "ordinal": 2, "kind": name, "path": null
            }))
            .is_err(),
            "{name} without a path"
        );
        assert!(AdmissionDiagnostic::new(2, kind, None).is_err());
    }
}

#[test]
fn a_fact_refused_as_a_self_relation_decodes_as_a_dropped_admission() {
    use ciborium::value::Value;

    // Ledger "Halvorsen Freight invoiced Halvorsen Freight", both roles citing
    // the first mention: the fact is dropped as a self relation.
    let dropped =
        |reason: Value| to_cbor_bytes(&Value::Map(vec![(Value::Text("dropped".into()), reason)]));
    let bytes = dropped(Value::Text("self_relation".into()));
    let disposition: AdmissionDisposition = from_cbor_bytes(&bytes).unwrap();
    assert_eq!(
        disposition,
        AdmissionDisposition::Dropped(AdmissionReason::SelfRelation)
    );
    assert_eq!(to_cbor_bytes(&disposition), bytes);
    for unknown in [
        Value::Text("self_reference".into()),
        Value::Text("SelfRelation".into()),
        Value::Text(String::new()),
        Value::Integer(13.into()),
    ] {
        assert!(
            from_cbor_bytes::<AdmissionDisposition>(&dropped(unknown.clone())).is_err(),
            "{unknown:?}"
        );
    }
}

#[test]
fn the_retired_unresolved_reference_diagnostic_is_refused() {
    assert!(
        serde_json::from_value::<AdmissionDiagnostic>(serde_json::json!({
            "ordinal": 0, "kind": "unresolved_reference", "path": "facts[0].roles[1].ref"
        }))
        .is_err()
    );
}

#[test]
fn a_repeating_time_reads_back_with_its_rule_after_the_explanation() {
    use ciborium::value::Value;

    let time = AssertionTimeView {
        text: Some("on the first Monday of each month".into()),
        span: Some(Span { start: 0, end: 33 }),
        value: Some("T09:30".into()),
        precision: TimePrecision::Unknown,
        zone: Zone::Floating,
        approximate: false,
        anchor: None,
        explanation: None,
        rule: Some("FREQ=MONTHLY;BYDAY=1MO".into()),
    };
    let bytes = to_cbor_bytes(&time);
    let raw: Value = from_cbor_bytes(&bytes).unwrap();
    let keys: Vec<_> = raw
        .as_map()
        .unwrap()
        .iter()
        .map(|(key, _)| key.as_text().unwrap().to_owned())
        .collect();
    assert_eq!(keys.last().map(String::as_str), Some("rule"));
    let decoded: AssertionTimeView = from_cbor_bytes(&bytes).unwrap();
    assert_eq!(decoded, time);
    assert_eq!(to_cbor_bytes(&decoded), bytes);

    let once = AssertionTimeView { rule: None, ..time };
    let raw: Value = from_cbor_bytes(&to_cbor_bytes(&once)).unwrap();
    assert!(
        raw.as_map()
            .unwrap()
            .iter()
            .all(|(key, _)| key.as_text() != Some("rule")),
        "a time that does not repeat carries no rule"
    );
}

#[test]
fn recurrence_repairs_are_reported_at_the_time_value() {
    for (kind, expected, path) in [
        (
            "time_invalid_recurrence",
            AdmissionDiagnosticKind::TimeInvalidRecurrence,
            "facts[1].time.value",
        ),
        (
            "time_recurring_point",
            AdmissionDiagnosticKind::TimeRecurringPoint,
            "facts[1].value_time.value",
        ),
    ] {
        let diagnostic: AdmissionDiagnostic = serde_json::from_value(serde_json::json!({
            "ordinal": 2, "kind": kind, "path": path
        }))
        .unwrap();
        assert_eq!(diagnostic.kind(), expected);
        assert_eq!(diagnostic.path().map(FactFieldPath::as_str), Some(path));
        assert!(
            serde_json::from_value::<AdmissionDiagnostic>(serde_json::json!({
                "ordinal": 2, "kind": kind, "path": null
            }))
            .is_err(),
            "{kind} is a repair and names its field"
        );
    }
}

#[test]
fn compose_paths_follow_the_engine_field_grammar() {
    for path in [
        "facts[0].property.known",
        "facts[0].predicate.symmetric",
        "facts[0].predicate.text",
        "facts[0].holding",
        "facts[0].time.rule",
        "facts[0].time.approximate",
        "facts[0].value_time.precision",
        "facts[0].value_time.rule",
        "facts[0].value_time.approximate",
        "facts[0].roles[2].name",
        "facts[0].roles[2].kind",
        "facts[0].roles[2].holder",
        "facts[0].roles[2].class",
        "facts[0].roles[2].quantity",
        "facts[0].roles[2].flag",
        "facts[511].circumstances[65535].quantity",
    ] {
        let encoded = to_cbor_bytes(&path);
        let decoded: FactFieldPath =
            from_cbor_bytes(&encoded).unwrap_or_else(|err| panic!("{path}: {err}"));
        assert_eq!(decoded.as_str(), path);
        assert_eq!(to_cbor_bytes(&decoded), encoded);
    }
    for path in [
        "facts[512].holding",
        "facts[00].holding",
        "facts[0].holding.kind",
        "facts[0].value_time.anchor",
        "facts[0].roles[02].holder",
        "facts[0].roles[65536].quantity",
        "facts[0].roles.quantity",
        "facts[0].circumstances[0].holder",
        "facts[0].predicate[0].text",
    ] {
        assert!(
            from_cbor_bytes::<FactFieldPath>(&to_cbor_bytes(&path)).is_err(),
            "{path}"
        );
    }
}

#[test]
fn a_declared_utterance_round_trips_and_an_undeclared_one_is_omitted() {
    let declared: SourceContext = serde_json::from_value(serde_json::json!({
        "created_at": null, "creator": "HR", "submitter": null, "audience": [],
        "source": null, "attachments": [], "lang": "en", "region": null, "segments": [],
        "source_kind": "document", "creator_kind": "service",
        "participants": ["HR", "Li"], "audience_group": "employees",
        "on_behalf_of": "Acme board", "organization": "Acme"
    }))
    .unwrap();
    assert_eq!(declared.source_kind, Some(SourceKindWire::Document));
    assert_eq!(declared.creator_kind, Some(AgentKindWire::Service));
    assert_eq!(declared.participants, ["HR", "Li"]);
    assert_eq!(declared.organization.as_deref(), Some("Acme"));
    let bytes = to_cbor_bytes(&declared);
    assert_eq!(from_cbor_bytes::<SourceContext>(&bytes).unwrap(), declared);

    let undeclared = serde_json::to_value(SourceContext::default()).unwrap();
    for key in [
        "source_kind",
        "creator_kind",
        "participants",
        "audience_group",
        "on_behalf_of",
        "organization",
    ] {
        assert!(undeclared.get(key).is_none(), "{key}");
    }
}

#[test]
fn a_source_context_refuses_a_65th_participant_and_an_unknown_kind() {
    let with = |extra: serde_json::Value| {
        let mut map = serde_json::json!({
            "created_at": null, "creator": null, "submitter": null, "audience": [],
            "source": null, "attachments": [], "lang": null, "region": null, "segments": []
        });
        map.as_object_mut()
            .unwrap()
            .extend(extra.as_object().unwrap().clone());
        serde_json::from_value::<SourceContext>(map)
    };
    let names = |n: usize| (0..n).map(|i| format!("p{i}")).collect::<Vec<_>>();
    assert!(with(serde_json::json!({ "participants": names(MAX_PARTICIPANTS) })).is_ok());
    assert!(with(serde_json::json!({ "participants": names(MAX_PARTICIPANTS + 1) })).is_err());
    assert!(with(serde_json::json!({ "source_kind": "diary" })).is_err());
    assert!(with(serde_json::json!({ "creator_kind": "robot" })).is_err());
}

#[test]
fn a_recall_premise_decodes_by_entity_id() {
    let mut raw: ciborium::value::Value =
        from_cbor_bytes(&read_bin("resp_recall_contested")).unwrap();
    raw.as_map_mut().unwrap().push((
        ciborium::value::Value::Text("premise".into()),
        ciborium::value::Value::Map(vec![
            (
                ciborium::value::Value::Text("state".into()),
                ciborium::value::Value::Integer(2.into()),
            ),
            (
                ciborium::value::Value::Text("asked".into()),
                ciborium::value::Value::Array(vec![ciborium::value::Value::Bytes(vec![0x11; 16])]),
            ),
            (
                ciborium::value::Value::Text("found".into()),
                ciborium::value::Value::Array(vec![ciborium::value::Value::Bytes(vec![0x22; 16])]),
            ),
            (
                ciborium::value::Value::Text("contradiction".into()),
                ciborium::value::Value::Integer(1.into()),
            ),
            (
                ciborium::value::Value::Text("claims".into()),
                ciborium::value::Value::Array(Vec::new()),
            ),
            (
                ciborium::value::Value::Text("memories".into()),
                ciborium::value::Value::Array(Vec::new()),
            ),
        ]),
    ));
    let frame: RecallResponseFrame = from_cbor_bytes(&to_cbor_bytes(&raw)).unwrap();
    let premise = frame.premise.expect("premise");
    assert_eq!(premise.state, PremiseStateWire::Contradicted);
    assert_eq!(
        premise.contradiction,
        Some(PremiseContradictionWire::OtherSubject)
    );
    assert_eq!(premise.asked, vec![[0x11; 16]]);
    assert_eq!(premise.found, vec![[0x22; 16]]);
}

/// The value at `key` of the CBOR map `value`.
fn premise_field<'a>(value: &'a ciborium::value::Value, key: &str) -> &'a ciborium::value::Value {
    value
        .as_map()
        .and_then(|map| map.iter().find(|(name, _)| name.as_text() == Some(key)))
        .map_or_else(|| panic!("{key} in {value:?}"), |(_, value)| value)
}

/// A premise names each claim it rests on with how its subject was decided:
/// declared by the source context or resolved by the composer.
#[test]
fn a_premise_names_each_claim_with_its_declared_or_model_derived_basis() {
    let premise = PremiseWire {
        state: PremiseStateWire::Supported,
        asked: vec![[1; 16]],
        found: vec![[1; 16]],
        contradiction: None,
        unknown: None,
        claims: vec![
            PremiseClaimWire {
                statement: [7; 16],
                memory: 11,
                subject: [1; 16],
                basis: PremiseBasisWire::Declared {
                    agent: DeclaredAgentView::Creator,
                },
            },
            PremiseClaimWire {
                statement: [8; 16],
                memory: 12,
                subject: [1; 16],
                basis: PremiseBasisWire::Composer {
                    label: Some(ReferenceLabelView::ProForm),
                },
            },
        ],
        memories: vec![PremiseMemoryWire {
            memory: 11,
            extraction: PremiseExtractionWire::Settled,
            unresolved: 0,
        }],
    };
    let bytes = to_cbor_bytes(&premise);
    let decoded: PremiseWire = from_cbor_bytes(&bytes).unwrap();
    assert_eq!(decoded, premise);
    let value: ciborium::value::Value = from_cbor_bytes(&bytes).unwrap();
    let ciborium::value::Value::Array(claims) = premise_field(&value, "claims") else {
        panic!("claims are an array");
    };
    assert_eq!(
        premise_field(&claims[0], "statement"),
        &ciborium::value::Value::Bytes(vec![7; 16])
    );
    let declared = premise_field(&claims[0], "basis");
    assert_eq!(
        premise_field(declared, "basis"),
        &ciborium::value::Value::Text("declared".into())
    );
    assert_eq!(
        premise_field(declared, "agent"),
        &ciborium::value::Value::Text("creator".into())
    );
    let composer = premise_field(&claims[1], "basis");
    assert_eq!(
        premise_field(composer, "label"),
        &ciborium::value::Value::Text("pro_form".into())
    );
    let keys: Vec<_> = value
        .as_map()
        .unwrap()
        .iter()
        .filter_map(|(key, _)| key.as_text())
        .collect();
    assert!(
        !keys.contains(&"contradiction") && !keys.contains(&"unknown"),
        "{keys:?}"
    );
}

/// A premise that cannot be judged is state five with its reason and the
/// memories read; it is neither no-evidence nor contradicted.
#[test]
fn an_unknown_premise_is_state_five_with_its_reason_and_the_memories_read() {
    let premise = PremiseWire {
        state: PremiseStateWire::Unknown,
        asked: vec![[1; 16]],
        found: Vec::new(),
        contradiction: None,
        unknown: Some(PremiseUnknownWire::Unresolved),
        claims: Vec::new(),
        memories: vec![PremiseMemoryWire {
            memory: 3,
            extraction: PremiseExtractionWire::Failed,
            unresolved: 1,
        }],
    };
    let bytes = to_cbor_bytes(&premise);
    let value: ciborium::value::Value = from_cbor_bytes(&bytes).unwrap();
    assert_eq!(
        premise_field(&value, "state"),
        &ciborium::value::Value::Integer(5.into())
    );
    assert_eq!(
        premise_field(&value, "unknown"),
        &ciborium::value::Value::Integer(1.into())
    );
    let ciborium::value::Value::Array(memories) = premise_field(&value, "memories") else {
        panic!("memories are an array");
    };
    assert_eq!(
        premise_field(&memories[0], "extraction"),
        &ciborium::value::Value::Integer(3.into())
    );
    assert_eq!(
        premise_field(&memories[0], "unresolved"),
        &ciborium::value::Value::Integer(1.into())
    );
    let decoded: PremiseWire = from_cbor_bytes(&bytes).unwrap();
    assert_eq!(decoded, premise);
}

/// A named subject holding another value of a one-valued relation
/// contradicts the premise by value, reason two.
#[test]
fn a_value_contradiction_is_reason_two_on_the_wire() {
    let premise = PremiseWire {
        state: PremiseStateWire::Contradicted,
        asked: vec![[1; 16]],
        found: Vec::new(),
        contradiction: Some(PremiseContradictionWire::Value),
        unknown: None,
        claims: Vec::new(),
        memories: Vec::new(),
    };
    let bytes = to_cbor_bytes(&premise);
    let value: ciborium::value::Value = from_cbor_bytes(&bytes).unwrap();
    assert_eq!(
        premise_field(&value, "contradiction"),
        &ciborium::value::Value::Integer(2.into())
    );
    let decoded: PremiseWire = from_cbor_bytes(&bytes).unwrap();
    assert_eq!(decoded, premise);
}

/// The inspect corpus pins a filler's reference record: the cited words, the
/// composer's label and how the referent was decided; an asked assertion
/// reads back as asked.
#[test]
fn an_inspected_filler_carries_its_reference_and_asked_is_a_modality() {
    let reference = RoleReferenceView {
        span: Some(Span { start: 0, end: 5 }),
        label: ReferenceLabelView::Named,
        resolution: ReferenceResolutionView::Composer,
    };
    let json = serde_json::to_value(reference).unwrap();
    assert_eq!(
        json,
        serde_json::json!({"span": {"start": 0, "end": 5}, "label": "named", "resolution": {"basis": "composer"}})
    );
    let short_form: ReferenceResolutionView =
        serde_json::from_value(serde_json::json!({"basis": "identity", "rule": "short_form"}))
            .unwrap();
    assert_eq!(
        short_form,
        ReferenceResolutionView::Identity {
            rule: IdentityRuleView::ShortForm
        }
    );
    let declared: ReferenceResolutionView =
        serde_json::from_value(serde_json::json!({"basis": "declared", "agent": "audience_group"}))
            .unwrap();
    assert_eq!(
        declared,
        ReferenceResolutionView::Declared {
            agent: DeclaredAgentView::AudienceGroup
        }
    );
    let asked: Modality = from_cbor_bytes(&to_cbor_bytes(&Modality::Asked)).unwrap();
    assert_eq!(asked, Modality::Asked);
    assert_eq!(serde_json::to_value(Modality::Asked).unwrap(), "asked");
}

#[test]
fn generic_reference_resolution_uses_the_generic_wire_tag() {
    let wire = serde_json::json!({"basis": "generic"});
    let resolution: ReferenceResolutionView = from_cbor_bytes(&to_cbor_bytes(&wire)).unwrap();
    assert_eq!(resolution, ReferenceResolutionView::Generic);
    let encoded: serde_json::Value = from_cbor_bytes(&to_cbor_bytes(&resolution)).unwrap();
    assert_eq!(encoded, wire);

    let old_wire = serde_json::json!({"basis": "unresolved"});
    assert!(from_cbor_bytes::<ReferenceResolutionView>(&to_cbor_bytes(&old_wire)).is_err());
}

/// An unordered conflict over the premise is state four, and the hits that
/// hold it carry the contested flag, the bit beside stale.
#[test]
fn a_contested_premise_is_state_four_and_its_hits_carry_bit_four() {
    let contested: PremiseStateWire =
        from_cbor_bytes(&to_cbor_bytes(&ciborium::value::Value::Integer(4.into()))).unwrap();
    assert_eq!(contested, PremiseStateWire::Contested);
    assert_eq!(brain_db_sdk::wire::types::recall_hit_flags::STALE, 0x08);
    assert_eq!(brain_db_sdk::wire::types::recall_hit_flags::CONTESTED, 0x10);
}

#[test]
fn recall_trace_requires_space_reads() {
    for present in [false, true] {
        let mut raw: ciborium::value::Value =
            from_cbor_bytes(&read_bin("resp_recall_trace")).unwrap();
        let trace = cbor_field_mut(&mut raw, "trace");
        if present {
            *cbor_field_mut(trace, "space_reads") = ciborium::value::Value::Array(vec![]);
        } else {
            trace
                .as_map_mut()
                .unwrap()
                .retain(|(k, _)| k.as_text() != Some("space_reads"));
        }
        let decoded = from_cbor_bytes::<RecallResponseFrame>(&to_cbor_bytes(&raw));
        if present {
            assert_eq!(
                decoded.unwrap().trace.unwrap().space_reads,
                [] as [RecallTraceSpaceRead; 0]
            );
        } else {
            assert!(decoded.is_err());
        }
    }
}

#[test]
fn recall_space_read_rejects_unknown_enums() {
    for field in ["coverage", "strategy"] {
        let mut frame: RecallResponseFrame =
            from_cbor_bytes(&read_bin("resp_recall_trace")).unwrap();
        frame.trace.as_mut().unwrap().space_reads = recall_space_reads();
        let mut raw: ciborium::value::Value = from_cbor_bytes(&to_cbor_bytes(&frame)).unwrap();
        let trace = cbor_field_mut(&mut raw, "trace");
        let read = &mut cbor_field_mut(trace, "space_reads").as_array_mut().unwrap()[0];
        *cbor_field_mut(read, field) = ciborium::value::Value::Integer(42.into());
        assert!(from_cbor_bytes::<RecallResponseFrame>(&to_cbor_bytes(&raw)).is_err());
    }
}

#[test]
fn recall_space_read_enum_discriminants_round_trip() {
    let manifest: serde_json::Value =
        serde_json::from_str(include_str!("../../../conformance/protocol.json")).unwrap();
    for variant in manifest["enums"]["RecallTraceCoverage"]["variants"]
        .as_array()
        .unwrap()
    {
        let raw = variant["discriminant"].as_u64().unwrap();
        let bytes = to_cbor_bytes(&raw);
        let value: RecallTraceCoverage = from_cbor_bytes(&bytes)
            .unwrap_or_else(|error| panic!("coverage variant {variant}: {error}"));
        assert_eq!(format!("{value:?}"), variant["name"].as_str().unwrap());
        assert_eq!(to_cbor_bytes(&value), bytes);
    }
    for (value, raw) in [
        (RecallTraceReadStrategy::Rescore, 0),
        (RecallTraceReadStrategy::CodesThenRescore, 1),
        (RecallTraceReadStrategy::ResidentHnsw, 2),
        (RecallTraceReadStrategy::SharedHnsw, 3),
        (RecallTraceReadStrategy::Mixed, 4),
        (RecallTraceReadStrategy::DiskIvf, 5),
    ] {
        assert_eq!(
            from_cbor_bytes::<RecallTraceReadStrategy>(&to_cbor_bytes(&raw)).unwrap(),
            value
        );
        assert_eq!(to_cbor_bytes(&value), to_cbor_bytes(&raw));
    }
}

#[test]
fn request_envelope_preserves_deadline() {
    use brain_db_sdk::wire::{cbor::CborError, envelope::CallOptions, opcode::Opcode};

    let body = [0xa0];
    let payload = |deadline: Option<Option<u64>>| {
        let fields: std::collections::BTreeMap<_, _> = deadline
            .into_iter()
            .map(|value| ("timeout_ms", value))
            .collect();
        [to_cbor_bytes(&fields).as_slice(), &body].concat()
    };

    assert_eq!(CallOptions::for_retry().timeout_ms, None);
    assert_eq!(
        CallOptions::default()
            .encode(Opcode::RecallReq, body.to_vec())
            .unwrap(),
        payload(None)
    );
    for deadline in [
        None,
        Some(None),
        Some(Some(1500)),
        Some(Some(1)),
        Some(Some(u64::from(u32::MAX))),
    ] {
        let input = payload(deadline);
        let (options, consumed) = from_cbor_prefix::<CallOptions>(&input).unwrap();
        let remaining = &input[consumed..];
        assert_eq!(remaining, body);
        let expected = deadline.flatten();
        assert_eq!(
            options.timeout_ms.map(|value| u64::from(value.get())),
            expected
        );
        assert_eq!(
            options
                .encode(Opcode::RecallReq, remaining.to_vec())
                .unwrap(),
            payload(expected.map(Some))
        );
    }
    for invalid in [0, 1 << 32] {
        assert!(matches!(
            from_cbor_prefix::<CallOptions>(&payload(Some(Some(invalid)))),
            Err(CborError::Decode(_))
        ));
    }
}

#[test]
fn c1_envelopes_match_the_plan_vectors() {
    use brain_db_sdk::wire::envelope::{RequestEnvelope, ResponseEnvelope, ServerRequestId};
    use brain_db_sdk::wire::opcode::Opcode;

    let vectors: serde_json::Value = serde_json::from_str(include_str!(
        "../../../conformance/c1-envelope-vectors.json"
    ))
    .expect("C1 vectors");
    let golden = |name| hex_to_bytes(vectors[name].as_str().expect("vector hex"));
    let body = [0xa0];

    let request = golden("request");
    let options: RequestEnvelope = from_cbor_bytes(&request).expect("request envelope");
    assert_eq!(
        options.idempotency_key,
        Some(std::array::from_fn(|i| u8::try_from(i).unwrap()))
    );
    assert_eq!(
        options.trace_context.as_ref().unwrap().traceparent,
        *b"00-0af7651916cd43dd8448eb211c80319c-b7ad6b7169203331-01"
    );
    assert_eq!(
        options.encode(Opcode::EncodeReq, body.to_vec()).unwrap(),
        [request.as_slice(), &body].concat()
    );

    for (name, op) in [("success", 32), ("refusal", 33)] {
        let expected = golden(name);
        let payload = [expected.as_slice(), &body].concat();
        let (envelope, remaining) = ResponseEnvelope::decode_prefix(&payload).unwrap();
        assert_eq!(remaining, body);
        assert_eq!(
            envelope.server_request_id,
            ServerRequestId(0x5eed_0001_0003_0000_0000_0000_0000_002a)
        );
        assert_eq!(
            envelope.receipt.server_request_id,
            envelope.server_request_id
        );
        assert_eq!(envelope.receipt.op, op);
        assert_eq!(to_cbor_bytes(&envelope), expected);
    }
}

/// The answered-question (HyPE) lane is its own trace lane, reported over the
/// generated-question bucket in lane, disposition and rank rows.
fn assert_answered_question_lane(trace: &MultihopRecallTrace) {
    let lane = trace
        .lanes
        .as_ref()
        .unwrap()
        .rows
        .iter()
        .find(|row| row.lane == RecallTraceLane::Hype)
        .expect("a hype lane row");
    assert_eq!(
        lane.statement_bucket,
        Some(RecallTraceStatementBucket::GeneratedQuestions)
    );
    assert_eq!((lane.work, lane.consumed), (RecallTraceWork::Candidates, 2));
    let disposition = trace
        .dispositions
        .as_ref()
        .unwrap()
        .rows
        .iter()
        .find(|row| row.lane == RecallTraceLane::Hype)
        .expect("a hype disposition row");
    assert_eq!(disposition.admission, RecallTraceAdmission::Admitted);
    assert_eq!(
        disposition.document_kind,
        Some(TraceDocumentKind::GeneratedQuestion)
    );
    assert!(trace
        .ranks
        .as_ref()
        .unwrap()
        .rows
        .iter()
        .any(|row| row.lane == Some(RecallTraceLane::Hype) && row.raw_rank == Some(1)));
}

/// Body vectors from the engine's `multihop_native_contract_roundtrip`.
#[test]
fn multihop_native_wire_vectors() {
    let vectors: BTreeMap<String, String> =
        serde_json::from_str(include_str!("../../../conformance/multihop-vectors.json")).unwrap();
    for (name, vector) in vectors {
        let bytes: Vec<_> = vector
            .as_bytes()
            .chunks_exact(2)
            .map(|digits| u8::from_str_radix(std::str::from_utf8(digits).unwrap(), 16).unwrap())
            .collect();
        let encoded = if name.starts_with("bad_req_") {
            assert!(from_cbor_bytes::<RecallRequest>(&bytes).is_err(), "{name}");
            continue;
        } else if name.starts_with("bad_resp_inspect_") {
            let error = from_cbor_bytes::<MemoryInspectResponse>(&bytes).unwrap_err();
            assert!(
                error
                    .to_string()
                    .contains("read slice has more rows than its total"),
                "{name}: {error}"
            );
            continue;
        } else if name.starts_with("bad_resp_") {
            assert!(
                from_cbor_bytes::<RecallResponseFrame>(&bytes).is_err(),
                "{name}"
            );
            continue;
        } else if name.starts_with("req_") {
            let request: RecallRequest = from_cbor_bytes(&bytes).unwrap();
            assert!(request.event_operator.is_some(), "{name}");
            to_cbor_bytes(&request)
        } else if name.starts_with("resp_inspect_") {
            let response: MemoryInspectResponse =
                from_cbor_bytes(&bytes).unwrap_or_else(|error| panic!("decode {name}: {error}"));
            let diagnostics = response.diagnostics.as_ref().unwrap();
            assert_eq!(
                diagnostics.occurrences.as_ref().unwrap().rows[0].local_id,
                3
            );
            to_cbor_bytes(&response)
        } else {
            let frame: RecallResponseFrame = from_cbor_bytes(&bytes).unwrap();
            if name == "resp_recall_multihop" {
                let trace = frame
                    .trace
                    .as_ref()
                    .unwrap()
                    .diagnostics
                    .multihop
                    .as_ref()
                    .unwrap();
                assert_eq!(trace.identity.overlay.unwrap().frontier, 79);
                assert!(trace.hydration.as_ref().unwrap().truncated);
            } else if name == "resp_recall_multihop_hype" {
                let trace = frame
                    .trace
                    .as_ref()
                    .unwrap()
                    .diagnostics
                    .multihop
                    .as_ref()
                    .unwrap();
                assert_answered_question_lane(trace);
            } else {
                assert!(frame.event_result.is_some(), "{name}");
            }
            to_cbor_bytes(&frame)
        };
        assert_eq!(encoded, bytes, "{name}");
    }
}
// Arbitrary-precision JSON numbers serialize as marker maps in CBOR.
fn fixture_cbor(json: &serde_json::Value) -> ciborium::value::Value {
    use ciborium::value::Value;
    use serde_json::Value as Json;

    match json {
        Json::Number(number) if number.is_u64() => Value::Integer(number.as_u64().unwrap().into()),
        Json::Number(number) if number.is_i64() => Value::Integer(number.as_i64().unwrap().into()),
        Json::Number(number) if number.is_f64() => Value::Float(number.as_f64().unwrap()),
        Json::Number(number) => panic!("fixture number outside supported range: {number}"),
        Json::Array(items) => Value::Array(items.iter().map(fixture_cbor).collect()),
        Json::Object(fields) => Value::Map(
            fields
                .iter()
                .map(|(key, value)| (Value::Text(key.clone()), fixture_cbor(value)))
                .collect(),
        ),
        scalar => Value::serialized(scalar).unwrap(),
    }
}

#[test]
fn memories_read_wire() {
    use serde_json::json;

    let page = json!({
        "items": [],
        "next_cursor": [17, 42],
        "total": {"exactness": "estimate", "value": 12},
        "scanned_through": 123
    });
    let decoded =
        from_cbor_bytes::<MemoryListResponseFrame>(&to_cbor_bytes(&fixture_cbor(&page))).unwrap();
    assert_eq!(decoded.items, []);
    assert_eq!(decoded.next_cursor, [17, 42]);
    assert_eq!(decoded.total, MemoryListTotalWire::Estimate { value: 12 });
    assert_eq!(decoded.scanned_through, Some(123));
    assert_eq!(serde_json::to_value(&decoded).unwrap(), page);

    let mut request = json!({
        "sort": 0, "dir": 1, "limit": 10, "cursor": [], "kinds": [],
        "q": "kettle", "pipeline": "failed"
    });
    let decoded =
        from_cbor_bytes::<MemoryListRequest>(&to_cbor_bytes(&fixture_cbor(&request))).unwrap();
    assert_eq!(decoded.sort, MemoryListSortWire::Created);
    assert_eq!(decoded.dir, MemoryListDirWire::Desc);
    assert_eq!(decoded.state, MemoryListStateWire::Current);
    assert_eq!(decoded.pipeline, Some(MemoryListPipelineWire::Failed));
    assert_eq!(decoded.q.as_deref(), Some("kettle"));
    request["sort"] = json!(1);
    assert!(from_cbor_bytes::<MemoryListRequest>(&to_cbor_bytes(&fixture_cbor(&request))).is_err());

    let invalid = json!({"memory_id": 7, "include": ["embedding"]});
    assert!(
        from_cbor_bytes::<MemoryInspectRequest>(&to_cbor_bytes(&fixture_cbor(&invalid))).is_err()
    );

    let anatomy = json!({
        "memory_id": 7,
        "text": "the kettle is on",
        "artifact": {},
        "links": {"rows": [], "total": 12, "truncated": true},
        "pending": ["questions"]
    });
    let decoded =
        from_cbor_bytes::<MemoryInspectResponse>(&to_cbor_bytes(&fixture_cbor(&anatomy))).unwrap();
    assert_eq!(decoded.artifact.vector, [0.0_f32; 0]);
    assert!(decoded.links.truncated);
    assert_eq!(decoded.links.total, Some(12));
    assert_eq!(decoded.pending, [MemoryInspectSectionName::Questions]);
    let reencoded = from_cbor_bytes::<serde_json::Value>(&to_cbor_bytes(&decoded)).unwrap();
    assert_eq!(reencoded, anatomy);

    let census = json!({
        "counts": {"state": "exact", "value": {
            "memories": {"state": "exact", "value": 12},
            "entities": {"state": "exact", "value": 0},
            "relations": {"state": "exact", "value": 0},
            "sessions": {"state": "exact", "value": 1},
            "statements": {"state": "exact", "value": 3},
            "forgotten": {"state": "unindexed"}
        }},
        "by_kind": {"state": "exact", "value": {
            "episodic": {"state": "exact", "value": 12},
            "semantic": {"state": "unindexed"},
            "consolidated": {"state": "exact", "value": 0}
        }},
        "stored_bytes": {"state": "unknown", "reason": "rebuilding"},
        "stats_epoch": 9,
        "extraction": "disabled"
    });
    let decoded =
        from_cbor_bytes::<SpaceStateResponse>(&to_cbor_bytes(&fixture_cbor(&census))).unwrap();
    assert_eq!(decoded.extraction, ExtractionMode::Disabled);
    let Known::Exact { value: counts } = decoded.counts else {
        panic!("expected available census");
    };
    assert_eq!(counts.statements, Count::Exact { value: 3 });
    assert_eq!(counts.forgotten, Count::Unindexed);
    let Known::Exact { value: kinds } = decoded.by_kind else {
        panic!("expected available kind counts");
    };
    assert_eq!(kinds.episodic, Count::Exact { value: 12 });
    assert_eq!(kinds.semantic, Count::Unindexed);
    assert_eq!(serde_json::to_value(&decoded).unwrap(), census);

    let skipped = b"\xa2\x65state\x67skipped\x6aobligation\xa3\x65stage\x04\x64item\x50\x00\x01\x02\x03\x04\x05\x06\x07\x08\x09\x0a\x0b\x0c\x0d\x0e\x0f\x65token\x09";
    let decoded = from_cbor_bytes::<LifecycleState>(skipped).unwrap();
    assert_eq!(
        decoded,
        LifecycleState::Skipped {
            obligation: LifecycleObligation {
                stage: LifecycleStage::StatementVectors,
                item: *b"\x00\x01\x02\x03\x04\x05\x06\x07\x08\x09\x0a\x0b\x0c\x0d\x0e\x0f",
                token: 9,
            }
        }
    );
    assert_eq!(to_cbor_bytes(&decoded), skipped);
}

#[test]
fn memories_read_wire_recall_filters() {
    use ciborium::value::Value;

    let request = brain_db_sdk::RecallBuilder::new("museum")
        .kinds(vec![MemoryKindWire::Semantic, MemoryKindWire::Episodic])
        .speaker("Alice")
        .entity([7; 16])
        .state(MemoryListStateWire::Forgotten)
        .build();
    let wire = to_cbor_bytes(&request);
    let mut map: Value = from_cbor_bytes(&wire).unwrap();
    assert_eq!(
        *cbor_field_mut(&mut map, "kinds"),
        Value::Array(vec![Value::Integer(1.into()), Value::Integer(0.into())])
    );
    assert_eq!(cbor_field_mut(&mut map, "speaker").as_text(), Some("Alice"));
    assert_eq!(
        *cbor_field_mut(&mut map, "entity"),
        Value::Bytes(vec![7; 16])
    );
    assert_eq!(
        cbor_field_mut(&mut map, "state").as_text(),
        Some("forgotten")
    );
    assert_eq!(from_cbor_bytes::<RecallRequest>(&wire).unwrap(), request);

    let mut invalid = map.clone();
    cbor_field_mut(&mut invalid, "kinds")
        .as_array_mut()
        .unwrap()[0] = Value::Integer(255.into());
    assert!(from_cbor_bytes::<RecallRequest>(&to_cbor_bytes(&invalid)).is_err());
    *cbor_field_mut(&mut map, "state") = Value::Text("invalid".into());
    assert!(from_cbor_bytes::<RecallRequest>(&to_cbor_bytes(&map)).is_err());

    map.as_map_mut().unwrap().retain(|(key, _)| {
        !matches!(
            key.as_text(),
            Some("kinds" | "speaker" | "entity" | "state")
        )
    });
    let defaults: RecallRequest = from_cbor_bytes(&to_cbor_bytes(&map)).unwrap();
    assert_eq!(defaults, brain_db_sdk::RecallBuilder::new("museum").build());
    assert_eq!(defaults.kinds, []);
    assert_eq!(defaults.state, MemoryListStateWire::Current);

    let row = serde_json::json!({
        "memory_id": 17, "speaker": "Alice", "text": "Visited the museum",
        "claims": [],
        "matched_question": {
            "ordinal": 2, "source": "hyde", "text": "Who visited the museum?",
            "answer_range": {"start": 0, "end": 18}
        },
        "exchange": [{
            "memory_id": 17, "text": "Visited the museum",
            "ingested_at": 11, "speaker": "Alice", "matched": true
        }],
        "similarity_score": 0.75, "confidence": 0.5, "salience_now": 0.25,
        "kind": 1, "space_id": null,
        "session_id": 9, "session_ordinal": 3,
        "lifecycle": {"state": "forgotten", "forgotten_at": 19, "restore_until": 29},
        "counts": {"state": "exact", "value": {
            "statements": 1, "entities": 2, "people": 1, "relations": 3,
            "links_in": 4, "links_out": 5
        }},
        "pipeline": {"state": "failed", "stage": "extraction", "cause": "retry_exhausted"},
        "ingested_at": 11, "edges": null, "contributing_retrievers": [],
        "fused_score": 0.5, "rerank_score": 0.875, "salience_initial": 1.0,
        "lsn": 1, "flags": 0, "consolidated_at_unix_nanos": null,
        "edges_out_count": 5, "edges_in_count": 4, "graph": null
    });
    let mut raw = fixture_cbor(&row);
    *cbor_field_mut(&mut raw, "space_id") = Value::Bytes(vec![8; 16]);
    let hit: MemoryResult = from_cbor_bytes(&to_cbor_bytes(&raw)).unwrap();
    let mut projected = serde_json::to_value(&hit).unwrap();
    projected["space_id"] = serde_json::Value::Null;
    assert_eq!(projected, row);
    assert_eq!(hit.space_id, [8; 16]);
    assert_eq!(
        from_cbor_bytes::<MemoryResult>(&to_cbor_bytes(&hit)).unwrap(),
        hit
    );

    let question = cbor_field_mut(&mut raw, "matched_question");
    *cbor_field_mut(question, "source") = Value::Text("turn".into());
    let hit: MemoryResult = from_cbor_bytes(&to_cbor_bytes(&raw)).unwrap();
    assert_eq!(
        hit.matched_question.unwrap().source,
        MatchedQuestionSourceWire::Turn
    );

    let question = cbor_field_mut(&mut raw, "matched_question");
    *cbor_field_mut(question, "source") = Value::Text("invalid".into());
    assert!(from_cbor_bytes::<MemoryResult>(&to_cbor_bytes(&raw)).is_err());
    *cbor_field_mut(&mut raw, "matched_question") = Value::Null;
    let hit: MemoryResult = from_cbor_bytes(&to_cbor_bytes(&raw)).unwrap();
    assert_eq!(hit.matched_question, None);
}

#[test]
fn memories_read_wire_single_reads() {
    use brain_db_sdk::wire::{cbor::CborError, opcode::Opcode};
    use ciborium::value::Value;

    // Server body fixtures: brain-protocol/src/envelope/response.rs,
    // memories_single_read_response_wire_round_trip.
    const MEMORY_ID: WireMemoryId = (1 << 64) + 1;
    const SESSION_ID: u64 = (1 << 53) + 1;
    const ROW: &[u8] = b"\xad\
        \x69memory_id\xc2\x49\x01\x00\x00\x00\x00\x00\x00\x00\x01\
        \x68space_id\x50\
        \x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\
        \x6asession_id\x1b\x00\x20\x00\x00\x00\x00\x00\x01\
        \x6fsession_ordinal\xf6\x67speaker\xf6\x64text\x64note\x64kind\x01\
        \x69lifecycle\xa1\x65state\x67current\
        \x6bingested_at\x01\
        \x6csalience_now\xf9\x38\x00\x70salience_initial\xf9\x3c\x00\
        \x66counts\xa2\x65state\x67unknown\x66reason\x6arebuilding\
        \x68pipeline\xa3\x65state\x66failed\x65stage\x6aextraction\x65cause\x6fretry_exhausted";

    let detail_bytes = [
        b"\xa5\x66memory".as_slice(),
        ROW,
        b"\x68text_len\x04\x63lsn\x18\x2a\x69stored_at\x01\
          \x68pipeline\xa2\x65state\x65exact\x65value\
          \xa3\x67settled\xf4\x66halted\xf5\x66stages\x82\
          \xbf\x65stage\x6aextraction\x65state\x66failed\x65cause\x6fretry_exhausted\
          \x67attempt\x02\x62at\x19\x01\x2c\xff\
          \xbf\x65stage\x71entity_resolution\x65state\x67skipped\
          \x67attempt\x01\x62at\x19\x01\x2d\xff",
    ]
    .concat();

    let session_bytes = b"\xa4\x6asession_id\x1b\x00\x20\x00\x00\x00\x00\x00\x01\
        \x75created_at_unix_nanos\x01\x76last_active_unix_nanos\x02\x6cmemory_count\x03";

    let similar_bytes = [
        b"\xa2\x65items\x81\xa2\x66memory".as_slice(),
        ROW,
        b"\x65score\xf9\x3a\x00\x6aincomplete\xf5",
    ]
    .concat();

    for (opcode, code) in [
        (Opcode::MemoryGetReq, 0x002B),
        (Opcode::MemoryGetResp, 0x00AB),
        (Opcode::SessionGetReq, 0x002C),
        (Opcode::SessionGetResp, 0x00AC),
        (Opcode::MemorySimilarReq, 0x002D),
        (Opcode::MemorySimilarResp, 0x00AD),
    ] {
        assert_eq!(opcode.as_u16(), code);
    }

    let memory_request = b"\xa1\x69memory_id\xc2\x49\x01\x00\x00\x00\x00\x00\x00\x00\x01";
    let get = from_cbor_bytes::<MemoryGetRequest>(memory_request).unwrap();
    assert_eq!(get.memory_id, MEMORY_ID);
    assert_eq!(get.act_as, None);
    assert_eq!(to_cbor_bytes(&get), memory_request);

    let session_request = b"\xa1\x6asession_id\x1b\x00\x20\x00\x00\x00\x00\x00\x01";
    let get = from_cbor_bytes::<SessionGetRequest>(session_request).unwrap();
    assert_eq!(get.session_id, SESSION_ID);
    assert_eq!(get.act_as, None);
    assert_eq!(to_cbor_bytes(&get), session_request);

    let similar_request = [
        b"\xa2".as_slice(),
        &memory_request[1..],
        b"\x6csame_speaker\xf4",
    ]
    .concat();
    let defaults = from_cbor_bytes::<MemorySimilarRequest>(memory_request).unwrap();
    assert_eq!(defaults.memory_id, MEMORY_ID);
    assert_eq!(defaults.limit, None);
    assert_eq!(defaults.min_score, None);
    assert_eq!(defaults.act_as, None);
    assert!(!defaults.same_speaker);
    assert_eq!(to_cbor_bytes(&defaults), similar_request);

    let detail = from_cbor_bytes::<MemoryGetResponse>(&detail_bytes).unwrap();
    assert_eq!(detail.memory.memory_id, MEMORY_ID);
    assert_eq!(detail.lsn, 42);
    assert_eq!(detail.supersedes, None);
    assert_eq!(detail.superseded_by, None);
    assert_eq!(detail.memory.source, None);
    let Known::Exact { value: pipeline } = &detail.pipeline else {
        panic!("expected durable pipeline detail");
    };
    assert!(!pipeline.settled);
    assert!(pipeline.halted);
    assert_eq!(
        pipeline.stages[0].state,
        MemoryPipelineStageStateWire::Failed {
            cause: MemoryPipelineCauseWire::RetryExhausted,
        }
    );
    assert_eq!(
        pipeline.stages[1].state,
        MemoryPipelineStageStateWire::Skipped
    );
    assert_eq!(to_cbor_bytes(&detail), detail_bytes);

    let source_bytes = b"\xa2\x71client_request_id\x66source\x66key_id\x50\x01\x02\x03\x04\x05\x06\x07\x08\x09\x0a\x0b\x0c\x0d\x0e\x0f\x10";
    let mut detail_map = from_cbor_bytes::<Value>(&detail_bytes).unwrap();
    cbor_field_mut(&mut detail_map, "memory")
        .as_map_mut()
        .unwrap()
        .push((
            Value::Text("source".into()),
            from_cbor_bytes::<Value>(source_bytes).unwrap(),
        ));
    let attributed_bytes = to_cbor_bytes(&detail_map);
    let attributed = from_cbor_bytes::<MemoryGetResponse>(&attributed_bytes).unwrap();
    let source = attributed.memory.source.as_ref().unwrap();
    assert_eq!(
        source
            .client_request_id
            .as_ref()
            .map(ClientRequestId::as_str),
        Some("source")
    );
    assert_eq!(
        source.key_id,
        Some(*b"\x01\x02\x03\x04\x05\x06\x07\x08\x09\x0a\x0b\x0c\x0d\x0e\x0f\x10")
    );
    assert_eq!(to_cbor_bytes(source), source_bytes);

    let session = from_cbor_bytes::<SessionView>(session_bytes).unwrap();
    assert_eq!(session.session_id, SESSION_ID);
    assert_eq!(session.title, None);
    assert_eq!(session.memory_count, 3);
    assert_eq!(to_cbor_bytes(&session), session_bytes);

    let similar = from_cbor_bytes::<MemorySimilarResponse>(&similar_bytes).unwrap();
    assert_eq!(similar.items.len(), 1);
    assert_eq!(similar.items[0].memory.memory_id, MEMORY_ID);
    assert_eq!(similar.items[0].score, 0.75);
    assert!(similar.incomplete);
    assert_eq!(to_cbor_bytes(&similar), similar_bytes);

    let malformed = b"\xa0";
    assert!(matches!(
        from_cbor_bytes::<MemoryGetResponse>(malformed),
        Err(CborError::Decode(_))
    ));
    assert!(matches!(
        from_cbor_bytes::<SessionView>(malformed),
        Err(CborError::Decode(_))
    ));
    assert!(matches!(
        from_cbor_bytes::<MemorySimilarResponse>(malformed),
        Err(CborError::Decode(_))
    ));
}

#[test]
fn a_halted_write_names_its_failure_and_the_detail_reports_it_halted() {
    let event: SubscriptionEvent = from_cbor_bytes(&read_bin("resp_memory_halted_event")).unwrap();
    let Some(SubscriptionJournalEvent::Lifecycle(lifecycle)) = event.journal.as_deref() else {
        panic!("expected a lifecycle event");
    };
    assert_eq!(
        lifecycle.state,
        LifecycleState::Halted {
            stage: LifecycleStage::Extraction,
            cause: LifecycleFailureCause::RetryExhausted,
        }
    );
    let failed = LifecycleState::Failed {
        stage: LifecycleStage::Extraction,
        cause: LifecycleFailureCause::RetryExhausted,
    };
    assert_ne!(lifecycle.state, failed);
    let state: ciborium::value::Value = from_cbor_bytes(&to_cbor_bytes(&lifecycle.state)).unwrap();
    assert_eq!(
        state
            .as_map()
            .unwrap()
            .iter()
            .find(|(key, _)| key.as_text() == Some("state"))
            .and_then(|(_, value)| value.as_text()),
        Some("halted")
    );

    let detail: MemoryGetResponse = from_cbor_bytes(&read_bin("resp_memory_get")).unwrap();
    let Known::Exact { value: pipeline } = detail.pipeline else {
        panic!("fixture carries an exact pipeline");
    };
    assert!(pipeline.halted);
    assert!(!pipeline.settled);
}

#[test]
fn a_recall_read_without_the_semantic_lane_says_so() {
    let frame: RecallResponseFrame =
        from_cbor_bytes(&read_bin("resp_recall_semantic_unavailable")).unwrap();
    assert_eq!(
        frame.degraded,
        Some(RecallDegradedWire::SemanticUnavailable)
    );
    let whole: RecallResponseFrame = from_cbor_bytes(&read_bin("resp_recall_empty")).unwrap();
    assert_eq!(whole.degraded, None);
    let error: ErrorResponse =
        from_cbor_bytes(&read_bin("resp_error_vector_space_mismatch")).unwrap();
    assert_eq!(error.code, ErrorCodeWire::VectorSpaceMismatch);
    assert_eq!(error.category, ErrorCategoryWire::OperatorIntervention);
}

#[test]
fn a_recall_whose_semantic_lane_read_part_of_the_space_says_how() {
    let partial: RecallResponseFrame =
        from_cbor_bytes(&read_bin("resp_recall_semantic_partial")).unwrap();
    assert_eq!(partial.degraded, Some(RecallDegradedWire::SemanticPartial));
    let approximate: RecallResponseFrame =
        from_cbor_bytes(&read_bin("resp_recall_semantic_approximate")).unwrap();
    assert_eq!(
        approximate.degraded,
        Some(RecallDegradedWire::SemanticApproximate)
    );
}

#[test]
fn a_recall_whose_slot_binding_stopped_at_its_share_says_slots_partial() {
    let frame: RecallResponseFrame =
        from_cbor_bytes(&read_bin("resp_recall_slots_partial")).unwrap();
    assert_eq!(frame.degraded, Some(RecallDegradedWire::SlotsPartial));
}

#[test]
fn a_traced_space_read_reports_its_planned_path_beside_what_ran() {
    let frame: RecallResponseFrame =
        from_cbor_bytes(&read_bin("resp_recall_trace_space_reads")).unwrap();
    assert_eq!(frame.degraded, Some(RecallDegradedWire::SemanticPartial));
    let reads = &frame.trace.as_ref().expect("traced frame").space_reads;
    let [probe, bounded] = reads.as_slice() else {
        panic!("two space reads, got {reads:?}");
    };
    assert_eq!(probe.strategy, RecallTraceReadStrategy::ResidentHnsw);
    assert_eq!(probe.coverage, RecallTraceCoverage::Covered);
    assert_eq!(probe.rows_visited, Some(96));
    assert_eq!(
        probe.planned,
        Some(RecallTraceVectorPlan {
            path: RecallTraceVectorPath::Ann,
            regime: RecallTraceVectorRegime::Deepened,
            ef: Some(64),
            rows: Some(9_000),
            estimate_micros: Some(700),
            share_micros: Some(2_000),
            index_wanted: false,
        })
    );
    assert_eq!(bounded.strategy, RecallTraceReadStrategy::Rescore);
    assert_eq!(bounded.coverage, RecallTraceCoverage::Behind);
    assert_eq!(
        (bounded.rows_visited, bounded.rows_scored),
        (Some(3_100), Some(3_096))
    );
    let plan = bounded.planned.expect("planned exact-bounded read");
    assert_eq!(plan.path, RecallTraceVectorPath::ExactBounded);
    assert_eq!(plan.regime, RecallTraceVectorRegime::Unfiltered);
    assert_eq!(plan.ef, None);
    assert!(plan.index_wanted);
}

#[test]
fn a_recall_answer_says_which_part_of_the_read_it_ran_without() {
    let degraded: RecallResponseFrame =
        from_cbor_bytes(&read_bin("resp_recall_semantic_unavailable")).unwrap();
    let whole: RecallResponseFrame = from_cbor_bytes(&read_bin("resp_recall_empty")).unwrap();
    assert_eq!(
        brain_db_sdk::RecallAnswer::from_frames(vec![whole.clone(), degraded]).degraded,
        Some(RecallDegradedWire::SemanticUnavailable)
    );
    assert_eq!(
        brain_db_sdk::RecallAnswer::from_frames(vec![whole]).degraded,
        None
    );
    assert_eq!(
        brain_db_sdk::RecallAnswer::from_frames(Vec::new()).degraded,
        None
    );
}

#[test]
fn memories_lifecycle_wire() {
    use brain_db_sdk::wire::cbor::CborError;
    use brain_db_sdk::wire::opcode::Opcode;
    use ciborium::value::Value;

    let cases = registry();
    let index: serde_json::Value =
        serde_json::from_slice(&std::fs::read(corpus_dir().join("index.json")).unwrap()).unwrap();
    for (opcode, name) in [
        (Opcode::MemoryHistoryReq, "req_memory_history"),
        (Opcode::MemoryHistoryResp, "resp_memory_history"),
        (Opcode::MemoryRelatedReq, "req_memory_related"),
        (Opcode::MemoryRelatedResp, "resp_memory_related"),
        (Opcode::MemorySupersedeReq, "req_memory_supersede"),
        (Opcode::MemorySupersedeResp, "resp_memory_supersede"),
        (Opcode::RestoreReq, "req_memory_restore"),
        (Opcode::RestoreResp, "resp_memory_restore"),
        (Opcode::ReextractReq, "req_memory_reextract"),
        (Opcode::ReextractResp, "resp_memory_reextract"),
        (Opcode::ForgetResp, "resp_forget"),
        (Opcode::SubscribeEvent, "resp_memory_lifecycle_event"),
    ] {
        cases[name](name);
        let entry = index
            .as_array()
            .unwrap()
            .iter()
            .find(|entry| entry["name"] == name)
            .unwrap_or_else(|| panic!("missing index entry for {name}"));
        assert_eq!(entry["opcode"], format!("0x{:04X}", opcode.as_u16()));
    }

    for (name, reason) in [
        (
            "resp_error_lifecycle_already_superseded",
            MemoryLifecycleReason::AlreadySuperseded,
        ),
        (
            "resp_error_lifecycle_forgotten",
            MemoryLifecycleReason::Forgotten,
        ),
        (
            "resp_error_lifecycle_hard_forgotten",
            MemoryLifecycleReason::HardForgotten,
        ),
        (
            "resp_error_lifecycle_restore_window_closed",
            MemoryLifecycleReason::RestoreWindowClosed,
        ),
    ] {
        cases[name](name);
        let bytes = read_bin(name);
        let response: ErrorResponse = from_cbor_bytes(&bytes).unwrap();
        assert_eq!(response.code, ErrorCodeWire::TransactionConflict, "{name}");
        assert_eq!(response.category, ErrorCategoryWire::Conflict, "{name}");
        assert_eq!(response.retry_after_ms, None, "{name}");
        assert_eq!(
            response.details.unwrap().lifecycle_reason,
            Some(reason),
            "{name}"
        );

        let mut malformed: Value = from_cbor_bytes(&bytes).unwrap();
        let details = cbor_field_mut(&mut malformed, "details");
        *cbor_field_mut(details, "lifecycle_reason") = Value::Text("future".into());
        assert!(
            matches!(
                from_cbor_bytes::<ErrorResponse>(&to_cbor_bytes(&malformed)),
                Err(CborError::Decode(_))
            ),
            "{name}"
        );
    }

    let fixture = read_bin("resp_memory_lifecycle_event");
    let mut event: SubscriptionEvent = from_cbor_bytes(&fixture).unwrap();
    let Some(SubscriptionJournalEvent::Superseded(superseded)) = event.journal.as_deref() else {
        panic!("expected superseded event");
    };
    let cursor = superseded.cursor;
    let memory_id = superseded.memory_id;
    assert_eq!(event.event_type, EventType::Superseded);
    assert_eq!(event.memory_id, Some(memory_id));
    assert_ne!(superseded.superseded_by, memory_id);

    event.event_type = EventType::Restored;
    event.journal = Some(Box::new(SubscriptionJournalEvent::Restored(
        RestoredEvent { cursor, memory_id },
    )));
    assert_eq!(
        from_cbor_bytes::<SubscriptionEvent>(&to_cbor_bytes(&event)).unwrap(),
        event
    );

    event.event_type = EventType::Lifecycle;
    event.memory_id = None;
    let lifecycle = LifecycleEvent {
        cursor,
        memory_id: None,
        write_lsn: 43,
        member: 0,
        attempt: 1,
        state: LifecycleState::HistoryChanged { ordinal: 2 },
    };
    event.journal = Some(Box::new(SubscriptionJournalEvent::Lifecycle(lifecycle)));
    let bytes = to_cbor_bytes(&event);
    let envelope: Value = from_cbor_bytes(&bytes).unwrap();
    assert!(!envelope
        .as_map()
        .unwrap()
        .iter()
        .any(|(key, _)| key.as_text() == Some("memory_id")));
    let payload: Value = from_cbor_bytes(&to_cbor_bytes(&lifecycle)).unwrap();
    assert!(!payload
        .as_map()
        .unwrap()
        .iter()
        .any(|(key, _)| key.as_text() == Some("memory_id")));
    assert_eq!(from_cbor_bytes::<SubscriptionEvent>(&bytes).unwrap(), event);

    event.event_type = EventType::Lagged;
    event.journal = Some(Box::new(SubscriptionJournalEvent::Lagged(LaggedEvent {
        cursor,
        first_missed: cursor.position - 1,
        last_missed: cursor.position,
    })));
    assert_eq!(
        from_cbor_bytes::<SubscriptionEvent>(&to_cbor_bytes(&event)).unwrap(),
        event
    );

    let restore = RestoreRequest::new(memory_id);
    let reextract = ReextractRequest::new(memory_id);
    assert_eq!(
        from_cbor_bytes::<RestoreRequest>(&to_cbor_bytes(&restore)).unwrap(),
        restore
    );
    assert_eq!(
        from_cbor_bytes::<ReextractRequest>(&to_cbor_bytes(&reextract)).unwrap(),
        reextract
    );

    let mut invalid: Value = from_cbor_bytes(&read_bin("resp_memory_restore")).unwrap();
    *cbor_field_mut(&mut invalid, "outcome") = Value::Text("queued".into());
    assert!(matches!(
        from_cbor_bytes::<RestoreResponse>(&to_cbor_bytes(&invalid)),
        Err(CborError::Decode(_))
    ));

    let mut invalid: Value = from_cbor_bytes(&read_bin("req_memory_history")).unwrap();
    *cbor_field_mut(&mut invalid, "limit") = Value::Integer(101.into());
    assert!(matches!(
        from_cbor_bytes::<MemoryHistoryRequest>(&to_cbor_bytes(&invalid)),
        Err(CborError::Decode(_))
    ));

    let detail: MemoryGetResponse = from_cbor_bytes(&read_bin("resp_memory_get")).unwrap();
    let source = detail
        .memory
        .source
        .expect("fixture carries source attribution");
    assert_eq!(
        source.client_request_id.as_ref().unwrap().as_str(),
        "encode-clouds"
    );
    assert_eq!(source.key_id, Some([51; 16]));
    assert!(!format!("{source:?}").contains("key_id"));
    assert!(ClientRequestId::try_from("é".repeat(64)).is_ok());
    assert_eq!(
        ClientRequestId::try_from("é".repeat(65)),
        Err(ClientRequestIdError::TooLong { len: 130 }),
    );
}

#[test]
fn a_recall_said_at_window_carries_only_the_bounds_it_names() {
    use ciborium::value::Value;

    let window_of = |request: &RecallRequest| -> Option<Value> {
        let map: Value = from_cbor_bytes(&to_cbor_bytes(request)).unwrap();
        map.as_map()
            .unwrap()
            .iter()
            .find(|(key, _)| key.as_text() == Some("time_window"))
            .map(|(_, value)| value.clone())
    };
    let plain = brain_db_sdk::RecallBuilder::new("museum").build();
    assert_eq!(window_of(&plain), None, "no window is omitted");

    let ranged = brain_db_sdk::RecallBuilder::new("museum")
        .time_window(RecallTimeWindowWire::range(Some(-1), Some(i64::MAX)))
        .build();
    assert_eq!(
        window_of(&ranged),
        Some(Value::Map(vec![
            (
                Value::Text("from_unix_nanos".into()),
                Value::Integer((-1).into())
            ),
            (
                Value::Text("until_unix_nanos".into()),
                Value::Integer(i64::MAX.into())
            ),
        ]))
    );
    let wire = to_cbor_bytes(&ranged);
    assert_eq!(from_cbor_bytes::<RecallRequest>(&wire).unwrap(), ranged);

    let referenced = brain_db_sdk::RecallBuilder::new("museum")
        .time_window(RecallTimeWindowWire::reference(i64::MIN))
        .build();
    assert_eq!(
        window_of(&referenced),
        Some(Value::Map(vec![(
            Value::Text("reference_unix_nanos".into()),
            Value::Integer(i64::MIN.into())
        )]))
    );

    let unknown = Value::Map(vec![(Value::Text("at".into()), Value::Integer(1.into()))]);
    assert!(from_cbor_bytes::<RecallTimeWindowWire>(&to_cbor_bytes(&unknown)).is_err());
}

#[test]
fn a_quantity_names_how_its_amount_bounds_the_value() {
    use ciborium::value::Value;

    for (text, bound) in [
        ("exact", QuantityBoundView::Exact),
        ("approximate", QuantityBoundView::Approximate),
        ("at_least", QuantityBoundView::AtLeast),
        ("at_most", QuantityBoundView::AtMost),
    ] {
        let quantity = QuantityView {
            value: QuantityValue::Value("3".into()),
            unit: QuantityUnit {
                text: "doses".into(),
                code: None,
            },
            property: "count".into(),
            of: None,
            bound,
            subset_of: None,
            inferred: false,
            derived: false,
            spans: QuantitySpans {
                value: Some(Span { start: 9, end: 10 }),
                unit: None,
                of: None,
            },
        };
        let bytes = to_cbor_bytes(&quantity);
        let raw: Value = from_cbor_bytes(&bytes).unwrap();
        assert_eq!(cbor_field(&raw, "bound").as_text(), Some(text));
        assert_eq!(from_cbor_bytes::<QuantityView>(&bytes).unwrap(), quantity);
    }
    let shared: AttributionBasis = from_cbor_bytes(&to_cbor_bytes(&"shared")).unwrap();
    assert_eq!(shared, AttributionBasis::Shared);
}

fn http_recall_fixture() -> serde_json::Value {
    use serde_json::json;

    let ada =
        json!({"id": "11111111-1111-1111-1111-111111111111", "name": "Ada", "kind": "person"});
    let value = json!({"type": "literal", "text": "clinic"});
    let relation = json!({"class": "sense", "label": "sees"});
    let edge = json!({
        "evidence": {"type": "claim", "statement_id": "22222222-2222-2222-2222-222222222222"},
        "relation": relation, "direction": "forward", "from": ada, "to": value, "memories": []
    });
    let time = json!({
        "state": "stated", "axis": "valid", "start": {"known": {"instant": "-5"}},
        "end": "open", "precision": "day", "approximate": true, "anchor": {"type": "absolute"}
    });
    let mut assertion_edge = edge.clone();
    assertion_edge["evidence"] = json!({
        "type": "assertion_relation", "relation_id": "33333333-3333-3333-3333-333333333333",
        "from_role": {"slot": "subject"}, "to_role": {"slot": "qualifier", "name": "employer"},
        "time": time
    });
    let mut hit_claim = json!({
        "holder": ada, "subject_text": "Ada", "relation": relation, "value": value,
        "polarity": "positive", "modality": "actual", "kind": "state", "event_at_unix_nanos": null,
        "currency": "current", "sources": {"count": 0, "first": []}, "assertion_times": []
    });
    let cited = json!({
        "assertion_id": {"memory_id": u128::MAX.to_string(), "generation": "2", "ordinal": 1},
        "citation": {"start": 4, "end": 21},
        "recorded_at_unix_nanos": 1_700_000_000_000_000_001_u64,
        "time": {"state": "unknown", "axis": "occurred"}
    });
    hit_claim["assertion_times"] = json!([cited, cited, cited]);

    json!({
        "shape": "passages", "evidence_complete": true, "shape_disposition": "not_declared",
        "relevance": "matched", "claims": [], "sets": [], "checked_answer": null,
        "paths": [{
            "anchor": {"entity": ada, "operand": 0, "ambiguous": false},
            "edges": [edge, assertion_edge], "answer": value, "completion": {"state": "complete"},
            "score": 0.5, "truncated_steps": 0
        }],
        "memories": [{
            "memory_id": "42", "creator": null, "text": "Ada sees a clinic",
            "similarity_score": 0.5, "fused_score": 0.5, "confidence": 1.0, "salience_now": 0.5,
            "kind": "semantic", "ingested_at": "1", "session_id": null, "contributing_retrievers": [],
            "claims": [hit_claim], "exchange": [], "salience_initial": 0.5, "lsn": "1",
            "flags": 0, "edges_out_count": 0, "edges_in_count": 0
        }],
        "is_final": true, "cumulative_count": 1, "settled_through_lsn": "0", "accepted_write_lsn": "0"
    })
}

#[test]
fn http_recall_decodes_typed_evidence_and_checked_answers() {
    use brain_db_sdk::http::{
        AssertionTimeAxis, CheckedStopWire, GenericRelationSlot, RecallAssertionTime,
        RecallCheckedAnswer as Answer, RecallCheckedValue as CheckedValue, RecallPathEdgeEvidence,
        RecallResult, RecallTimeAnchor, StatementObject, TimeBound, TimePoint, TimePrecision,
    };
    use serde_json::json;

    let mut fixture = http_recall_fixture();
    let decode =
        |body: &serde_json::Value| serde_json::from_value::<RecallResult>(body.clone()).unwrap();
    let result = decode(&fixture);
    assert!(result.checked_answer.is_none());
    let edges = result.paths[0].edges();
    assert!(
        matches!(&edges[0].evidence, RecallPathEdgeEvidence::Claim { statement_id }
        if statement_id == "22222222-2222-2222-2222-222222222222")
    );
    let RecallPathEdgeEvidence::AssertionRelation(edge) = &edges[1].evidence else {
        panic!("expected assertion relation evidence");
    };
    assert_eq!(edge.relation_id, "33333333-3333-3333-3333-333333333333");
    assert_eq!(edge.from_role.slot, GenericRelationSlot::Subject);
    assert_eq!(edge.to_role.slot, GenericRelationSlot::Qualifier);
    assert_eq!(edge.to_role.name.as_deref(), Some("employer"));
    assert_eq!(
        edge.time,
        RecallAssertionTime::Stated {
            axis: AssertionTimeAxis::Valid,
            start: TimeBound::Known(TimePoint::Instant(-5)),
            end: TimeBound::Open,
            precision: TimePrecision::Day,
            approximate: true,
            anchor: RecallTimeAnchor::Absolute {},
        }
    );
    let times = &result.memories[0].claims[0].assertion_times;
    assert_eq!(times.len(), 3);
    assert_eq!(times[0].assertion_id.memory_id, u128::MAX.to_string());
    assert_eq!(times[0].assertion_id.generation, 2);
    assert_eq!((times[0].citation.start, times[0].citation.end), (4, 21));
    assert_eq!(times[0].recorded_at_unix_nanos, 1_700_000_000_000_000_001);
    assert_eq!(
        times[0].time,
        RecallAssertionTime::Unknown {
            axis: AssertionTimeAxis::Occurred
        }
    );
    fixture["memories"][0]["claims"][0]["assertion_times"] = json!([]);
    assert_eq!(decode(&fixture).memories[0].claims[0].assertion_times, []);

    for (anchor, expected) in [
        (
            json!({"type":"source_created","at":null}),
            RecallTimeAnchor::SourceCreated { at: None },
        ),
        (
            json!({"type":"source_recorded","at":{"instant":"-5"}}),
            RecallTimeAnchor::SourceRecorded {
                at: Some(TimePoint::Instant(-5)),
            },
        ),
        (
            json!({"type":"assertion","ordinal":3,"relation":"until"}),
            RecallTimeAnchor::Assertion {
                ordinal: 3,
                relation: brain_db_sdk::http::AnchorRelation::Until,
            },
        ),
    ] {
        fixture["paths"][0]["edges"][1]["evidence"]["time"]["anchor"] = anchor;
        let result = decode(&fixture);
        assert!(matches!(&result.paths[0].edges()[1].evidence,
            RecallPathEdgeEvidence::AssertionRelation(edge)
                if matches!(edge.time, RecallAssertionTime::Stated { anchor, .. } if anchor == expected)));
    }

    let civil = brain_db_sdk::http::CivilDateTime {
        year: 2024,
        month: 2,
        day: 29,
        hour: 9,
        minute: 30,
        second: 0,
        nanosecond: 0,
    };
    for (start, end, expected) in [
        (
            json!({"uncertain":{"civil":civil}}),
            json!("unknown"),
            (
                TimeBound::Uncertain(TimePoint::Civil(civil)),
                TimeBound::Unknown,
            ),
        ),
        (
            json!("unresolved"),
            json!("open"),
            (TimeBound::Unresolved, TimeBound::Open),
        ),
    ] {
        let time = &mut fixture["paths"][0]["edges"][1]["evidence"]["time"];
        time["start"] = start;
        time["end"] = end;
        let result = decode(&fixture);
        assert!(matches!(&result.paths[0].edges()[1].evidence,
            RecallPathEdgeEvidence::AssertionRelation(edge)
                if matches!(edge.time, RecallAssertionTime::Stated { start, end, .. } if (start, end) == expected)));
    }

    let source = u128::MAX.to_string();
    let row = json!({"value":{"type":"claim","value":{"type":"literal","text":"clinic"}},"sources":[source]});
    fixture["checked_answer"] = json!({"state":"value","row":row});
    assert!(
        matches!(decode(&fixture).checked_answer, Some(Answer::Value { row })
        if matches!(&row.value, CheckedValue::Claim { value: brain_db_sdk::http::RecallClaimValue::Literal { text } } if text == "clinic")
        && row.sources == [source.clone()])
    );
    fixture["checked_answer"] = json!({"state":"list","rows":[row,
        {"value":{"type":"boolean","value":false},"sources":[]},
        {"value":{"type":"statement","value":{"kind":"entity","id":"entity"}},"sources":[]}
    ]});
    assert!(
        matches!(decode(&fixture).checked_answer, Some(Answer::List { rows })
        if matches!(rows.as_slice(), [_, boolean, statement]
            if matches!(boolean.value, CheckedValue::Boolean { value: false })
            && matches!(&statement.value, CheckedValue::Statement { value: StatementObject::Entity { id } } if id == "entity")))
    );
    fixture["checked_answer"] =
        json!({"state":"count","count":u64::MAX.to_string(),"sources":[source]});
    assert!(
        matches!(decode(&fixture).checked_answer, Some(Answer::Count { count: u64::MAX, sources }) if sources == [source])
    );

    fixture["checked_answer"] = json!({"state":"absent"});
    assert!(matches!(
        decode(&fixture).checked_answer,
        Some(Answer::Absent {})
    ));
    fixture["checked_answer"] = json!({"state":"ambiguous"});
    assert!(matches!(
        decode(&fixture).checked_answer,
        Some(Answer::Ambiguous {})
    ));
    for reason in [
        CheckedStopWire::Unbound,
        CheckedStopWire::BindingBudget,
        CheckedStopWire::Unavailable,
        CheckedStopWire::Deadline,
        CheckedStopWire::RowBudget,
        CheckedStopWire::WorkBudget,
        CheckedStopWire::FrontierBudget,
        CheckedStopWire::PageBudget,
        CheckedStopWire::SourceUnavailable,
        CheckedStopWire::UnsupportedProjection,
        CheckedStopWire::PremiseUnproven,
        CheckedStopWire::Execution,
    ] {
        fixture["checked_answer"] = json!({"state":"incomplete","reason":reason});
        assert!(
            matches!(decode(&fixture).checked_answer, Some(Answer::Incomplete { reason: actual }) if actual == reason)
        );
    }
}

#[tokio::test]
async fn http_recall_refuses_malformed_contract_fields() {
    use brain_db_sdk::http::{BrainHttpClient, RecallInput};
    use serde_json::json;
    use tokio::io::{AsyncBufReadExt as _, AsyncWriteExt as _, BufReader};
    use tokio::net::TcpListener;

    let fixture = http_recall_fixture();
    let times_path = "/memories/0/claims/0/assertion_times";
    let cited = &fixture.pointer(times_path).unwrap()[0];
    let mut cases = [
        (
            "/paths/0/edges/0/evidence/type",
            json!("future"),
            "unknown variant",
        ),
        (
            "/paths/0/edges/1/evidence/time/state",
            json!("future"),
            "unknown variant",
        ),
        (
            "/paths/0/edges/1/evidence/time/anchor/type",
            json!("future"),
            "unknown variant",
        ),
        (
            "/paths/0/edges/1/evidence/time/start",
            json!({"known":{"instant":5}}),
            "expected a string",
        ),
        (
            "/paths/0/edges/1/evidence/to_role/slot",
            json!("future"),
            "unknown variant",
        ),
        (
            "/checked_answer",
            json!({"state":"future"}),
            "unknown variant",
        ),
        (
            "/checked_answer",
            json!({"state":"value","row":{"value":{"type":"future"},"sources":[]}}),
            "unknown variant",
        ),
        (
            "/checked_answer",
            json!({"state":"incomplete","reason":"future"}),
            "unknown variant",
        ),
        (
            "/checked_answer",
            json!({"state":"absent","count":"1"}),
            "unknown field",
        ),
        (times_path, json!(null), "invalid type: null"),
        (
            times_path,
            json!([cited, cited, cited, cited]),
            "list of at most 3 rows",
        ),
    ]
    .map(|(path, value, message)| {
        let mut body = fixture.clone();
        *body.pointer_mut(path).unwrap() = value;
        (body, message)
    })
    .to_vec();
    let mut missing_times = fixture.clone();
    missing_times["memories"][0]["claims"][0]
        .as_object_mut()
        .unwrap()
        .remove("assertion_times");
    cases.push((missing_times, "missing field `assertion_times`"));
    let mut missing_answer = fixture.clone();
    missing_answer
        .as_object_mut()
        .unwrap()
        .remove("checked_answer");
    cases.push((missing_answer, "missing field `checked_answer`"));
    let mut old_edge = fixture;
    let edge = old_edge["paths"][0]["edges"][0].as_object_mut().unwrap();
    edge.remove("evidence");
    edge.insert(
        "statement".into(),
        json!("22222222-2222-2222-2222-222222222222"),
    );
    cases.push((old_edge, "missing field `evidence`"));

    let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
    let client = BrainHttpClient::new(
        "brain_test",
        format!("http://{}", listener.local_addr().unwrap()),
    );
    for (body, message) in cases {
        let body = body.to_string();
        let serve = async {
            let (socket, _) = listener.accept().await.unwrap();
            let mut socket = BufReader::new(socket);
            let mut line = String::new();
            assert_ne!(socket.read_line(&mut line).await.unwrap(), 0);
            assert!(line.starts_with("POST /v1/recall "));
            while line != "\r\n" {
                line.clear();
                assert_ne!(socket.read_line(&mut line).await.unwrap(), 0);
            }
            socket.write_all(format!(
                "HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: {}\r\nx-request-id: 0123456789abcdef0123456789abcdef\r\nConnection: close\r\n\r\n{body}",
                body.len()
            ).as_bytes()).await.unwrap();
        };
        let request = RecallInput {
            query: "clinic".into(),
            ..RecallInput::default()
        };
        let (response, ()) = tokio::join!(client.recall(&request), serve);
        let error = response.expect_err("malformed recall must fail");
        assert_eq!(error.code, "protocol");
        assert!(
            error.message.contains(message),
            "{} for {body}",
            error.message
        );
    }
}

#[tokio::test]
async fn http_statement_relation_and_inspect_projection_contract() {
    use brain_db_sdk::http::{
        BrainHttpClient, GenericRelationSlot, GetStatementQuery, InspectRelation, InspectStatement,
        Modality, ReferenceResolutionView, RelationDetail,
    };
    use serde_json::json;
    use tokio::io::{AsyncBufReadExt as _, AsyncWriteExt as _, BufReader};
    use tokio::net::TcpListener;

    let recall = http_recall_fixture();
    let cited = &recall["memories"][0]["claims"][0]["assertion_times"][0];
    let statement = json!({
        "statement_id": "s1", "kind": "event", "subject": "e1", "predicate": "met",
        "object": {"kind": "entity", "id": "e2"}, "polarity": "positive",
        "confidence": 0.9, "state": "current", "event_at_unix_nanos": null,
        "valid_from_unix_nanos": null, "valid_to_unix_nanos": null,
        "assertion_times": [cited], "tombstoned": false, "evidence": ["42"],
        "version": 1, "chain_root": "s1", "extractor_id": 0, "extracted_at_unix_nanos": 0,
        "schema_version": 0, "tombstoned_at_unix_nanos": 0, "tombstone_reason": "none"
    });
    let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
    let client = BrainHttpClient::new(
        "brain_test",
        format!("http://{}", listener.local_addr().unwrap()),
    );
    let serve = async {
        let (socket, _) = listener.accept().await.unwrap();
        let mut socket = BufReader::new(socket);
        let mut line = String::new();
        assert_ne!(socket.read_line(&mut line).await.unwrap(), 0);
        assert!(line.starts_with("GET /v1/statements/s1"));
        while line != "\r\n" {
            line.clear();
            assert_ne!(socket.read_line(&mut line).await.unwrap(), 0);
        }
        let body = statement.to_string();
        socket
            .write_all(
                format!(
                    "HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: {}\r\nx-request-id: 0123456789abcdef0123456789abcdef\r\nConnection: close\r\n\r\n{body}",
                    body.len()
                )
                .as_bytes(),
            )
            .await
            .unwrap();
    };
    let query = GetStatementQuery::default();
    let (response, ()) = tokio::join!(client.get_statement("s1", &query), serve);
    let detail = response.unwrap();
    assert_eq!(detail.event_at_unix_nanos, None);
    assert_eq!(detail.valid_from_unix_nanos, None);
    assert_eq!(detail.valid_to_unix_nanos, None);
    let times = detail.assertion_times;
    assert_eq!(times.len(), 1);
    assert_eq!(times[0].recorded_at_unix_nanos, 1_700_000_000_000_000_001);
    assert_eq!(times[0].citation.start, 4);

    let inspected_statement: InspectStatement = serde_json::from_value(json!({
        "id": "s1", "kind": "event", "subject": "e1", "predicate": "met",
        "object": {"kind": "entity", "id": "e2"}, "polarity": "positive",
        "confidence": 0.9, "state": "current", "valid_from": null,
        "valid_to": null, "assertion_times": [cited], "templated_questions": []
    }))
    .unwrap();
    assert_eq!(inspected_statement.valid_from, None);
    assert_eq!(inspected_statement.assertion_times, times);

    let inspected_relation: InspectRelation = serde_json::from_value(json!({
        "id": "r1", "subject": "e1", "predicate": "met", "object": "e2",
        "polarity": "positive", "state": "active", "valid_from": null,
        "valid_to": null, "assertion_times": [cited]
    }))
    .unwrap();
    assert_eq!(inspected_relation.valid_from, None);
    assert_eq!(inspected_relation.assertion_times, times);

    let relation: RelationDetail = serde_json::from_value(json!({
        "relation_id": "r1", "relation_type": "brain:related_to", "symmetric": false,
        "open_label": {"text": "met", "definition": "encountered",
                       "source_role": {"slot": "qualifier", "name": "participant"}},
        "evidence": {"count": 1, "sources": [{"memory_id": "42"}], "assertion_times": [cited]},
        "from_entity": "e1", "to_entity": "e2", "polarity": "positive",
        "modality": "asked", "recurrence": "single",
        "record": {"confidence": 0.9, "valid_from_unix_nanos": 0, "valid_to_unix_nanos": 0,
                   "version": 1, "chain_root": "r1", "extractor_id": 0,
                   "extracted_at_unix_nanos": 0, "tombstoned_at_unix_nanos": 0, "tombstoned": false}
    }))
    .unwrap();
    let role = relation.identity.open_label.unwrap().source_role.unwrap();
    assert_eq!(role.slot, GenericRelationSlot::Qualifier);
    assert_eq!(role.name.as_deref(), Some("participant"));
    assert_eq!(relation.modality, Modality::Asked);
    assert_eq!(relation.identity.evidence.assertion_times, times);

    let generic = serde_json::from_value::<ReferenceResolutionView>(json!({"basis": "generic"}));
    assert_eq!(generic.unwrap(), ReferenceResolutionView::Generic);
    for basis in ["unresolved", "future_basis"] {
        let error =
            serde_json::from_value::<ReferenceResolutionView>(json!({"basis": basis})).unwrap_err();
        assert!(error.is_data());
        assert!(error.to_string().contains("unknown variant"));
    }
}
