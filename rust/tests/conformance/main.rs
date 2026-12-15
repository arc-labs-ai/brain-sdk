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
    payload!("req_encode", EncodeRequest);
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
    payload!("resp_recall", RecallResponseFrame);
    payload!("resp_recall_trace", RecallResponseFrame);
    // The two shapes a top-K response structurally cannot carry: a cell whose
    // value is disputed, and the explicit "there is no such fact".
    payload!("resp_recall_contested", RecallResponseFrame);
    payload!("resp_recall_empty", RecallResponseFrame);
    payload!("req_memory_get", MemoryGetRequest);
    payload!("resp_memory_get", MemoryGetResponse);
    payload!("req_memory_similar", MemorySimilarRequest);
    payload!("resp_memory_similar", MemorySimilarResponse);
    payload!("req_memory_list", MemoryListRequest);
    payload!("resp_memory_list", MemoryListResponseFrame);
    payload!("req_memory_inspect", MemoryInspectRequest);
    payload!("resp_memory_inspect", MemoryInspectResponse);
    payload!("resp_memory_inspect_truncated", MemoryInspectResponse);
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
    payload!("resp_memory_forgotten_event", SubscriptionEvent);
    payload!("resp_memory_superseded_event", SubscriptionEvent);
    payload!("resp_memory_restored_event", SubscriptionEvent);
    payload!("resp_memory_lifecycle_event", SubscriptionEvent);
    payload!("req_entity_create", EntityCreateRequest);
    payload!("resp_entity_create", EntityCreateResponse);
    payload!("req_statement_create", StatementCreateRequest);
    payload!("resp_statement_create", StatementCreateResponse);
    payload!("req_relation_create", RelationCreateRequest);
    payload!("resp_relation_create", RelationCreateResponse);
    payload!("req_schema_upload", SchemaUploadRequest);
    payload!("resp_schema_upload", SchemaUploadResponse);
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
    // A stage-completion event. The vector existed upstream for ten cases'
    // worth of vendoring without reaching this registry, so the shape the
    // server actually emits for a derivation stage went unverified here.
    payload!("resp_subscribe_event_stage", SubscriptionEvent);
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
    payload!("resp_error_space_required", ErrorResponse);
    payload!("resp_error_exact_space_unsupported", ErrorResponse);
    payload!("resp_error_encode_missing_subject", ErrorResponse);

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
    for name in index_cases() {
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
            rows_scored: Some(298),
            rows_dropped_dead: Some(2),
            hits: 3,
            latency_micros: u64::MAX,
        },
        RecallTraceSpaceRead {
            space: [8; 16],
            tip: None,
            coverage: RecallTraceCoverage::Covered,
            strategy: RecallTraceReadStrategy::SharedHnsw,
            frames_opened: None,
            rows_scored: None,
            rows_dropped_dead: None,
            hits: 0,
            latency_micros: 80,
        },
    ]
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
            cbor_field_mut(&mut raw, "space").as_array().unwrap().len(),
            16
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
                "rows_scored",
                "rows_dropped_dead",
                "hits",
                "latency_micros",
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

#[test]
fn encode_speaker_matches_the_native_corpus() {
    check_payload::<EncodeRequest>("req_encode");
    let request: EncodeRequest = from_cbor_bytes(&read_bin("req_encode")).unwrap();
    assert_eq!(request.speaker.as_deref(), Some("alice"));
}

#[test]
fn recall_exchange_matches_the_native_corpus() {
    let bytes = read_bin("resp_recall");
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
    assert_eq!(to_cbor_bytes(&frame), bytes);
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
    ] {
        assert_eq!(
            from_cbor_bytes::<RecallTraceReadStrategy>(&to_cbor_bytes(&raw)).unwrap(),
            value
        );
        assert_eq!(to_cbor_bytes(&value), to_cbor_bytes(&raw));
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
        "matched_statements": [],
        "matched_question": {"ordinal": 2, "source": "hyde", "text": "Who visited the museum?"},
        "exchange": [{
            "memory_id": 17, "text": "Visited the museum", "occurred_at_unix_nanos": null,
            "created_at_unix_nanos": 11, "speaker": "Alice", "matched": true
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
        "created_at_unix_nanos": 11, "edges": null, "contributing_retrievers": [],
        "fused_score": 0.5, "rerank_score": 0.875, "salience_initial": 1.0,
        "lsn": 1, "flags": 0, "consolidated_at_unix_nanos": null,
        "occurred_at_unix_nanos": null, "edges_out_count": 5, "edges_in_count": 4, "graph": null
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
    const ROW: &[u8] = b"\xae\
        \x69memory_id\xc2\x49\x01\x00\x00\x00\x00\x00\x00\x00\x01\
        \x68space_id\x50\
        \x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\
        \x6asession_id\x1b\x00\x20\x00\x00\x00\x00\x00\x01\
        \x6fsession_ordinal\xf6\x67speaker\xf6\x64text\x64note\x64kind\x01\
        \x69lifecycle\xa1\x65state\x67current\
        \x75created_at_unix_nanos\x01\x76occurred_at_unix_nanos\x00\
        \x6csalience_now\xf9\x38\x00\x70salience_initial\xf9\x3c\x00\
        \x66counts\xa2\x65state\x67unknown\x66reason\x6arebuilding\
        \x68pipeline\xa3\x65state\x66failed\x65stage\x6aextraction\x65cause\x6fretry_exhausted";

    let detail_bytes = [
        b"\xa5\x66memory".as_slice(),
        ROW,
        b"\x68text_len\x04\x63lsn\x18\x2a\x69stored_at\x01\
          \x68pipeline\xa2\x65state\x65exact\x65value\
          \xa2\x67settled\xf4\x66stages\x82\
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
    assert_eq!(detail.occurred_at, None);
    assert_eq!(detail.supersedes, None);
    assert_eq!(detail.superseded_by, None);
    assert_eq!(detail.memory.source, None);
    let Known::Exact { value: pipeline } = &detail.pipeline else {
        panic!("expected durable pipeline detail");
    };
    assert!(!pipeline.settled);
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
