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
    // A stage-completion event. The vector existed upstream for ten cases'
    // worth of vendoring without reaching this registry, so the shape the
    // server actually emits for a derivation stage went unverified here.
    payload!("resp_subscribe_event_stage", SubscriptionEvent);
    payload!("req_space_create", SpaceCreateRequest);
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
    payload!("req_receipt_lookup", ReceiptLookupRequest);
    payload!("req_receipt_lookup_by_request_id", ReceiptLookupRequest);
    payload!("resp_receipt_lookup_found", ReceiptLookupResponse);
    payload!("resp_receipt_lookup_in_flight", ReceiptLookupResponse);
    payload!("resp_receipt_lookup_not_found", ReceiptLookupResponse);
    payload!("req_session_create", SessionCreateRequest);
    payload!("req_session_list", SessionListRequest);
    payload!("req_session_delete", SessionDeleteRequest);
    payload!("resp_session_create", SessionCreateResponse);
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
    payload!("resp_error_resource_exhausted", ErrorResponse);
    payload!("resp_error_internal", ErrorResponse);
    payload!("resp_error_unavailable", ErrorResponse);
    payload!("resp_error_operator_intervention", ErrorResponse);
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
    let [item] = page.items.as_slice() else {
        panic!("expected one listed memory");
    };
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
    assert_eq!(refusal.reason, ComposeReason::InvalidEdtf);
    assert_eq!(refusal.path.as_str(), "facts[1].time.value");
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
}

#[test]
fn native_receipts_reject_legacy_rows_and_invalid_field_paths() {
    use serde_json::json;

    for invalid in [
        json!({"ordinal": 2, "outcome": {"rejected": "invalid_edtf"}}),
        json!({"ordinal": 2, "outcome": "decoded", "time_path": null}),
        json!({"ordinal": 2, "outcome": {"rejected": {"reason": "invalid_edtf", "path": "facts[512].time.value"}}}),
        json!({"ordinal": 2, "outcome": {"rejected": {"reason": "invalid_edtf", "path": "facts[0].roles[65536].quote"}}}),
        json!({"ordinal": 2, "outcome": {"rejected": {"reason": "invalid_edtf", "path": "facts[0].source.quote"}}}),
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
        }),
    };
    let content = AssertionFillerView {
        slot: StructuralSlot::Content,
        value: AssertionValueView::Assertion(target),
        citation: Citation::Span(span),
        schema_role: None,
        label: None,
        question: Some(QuestionView::Whether),
        purpose: None,
    };
    let circumstances = [AssertionFillerView {
        slot: StructuralSlot::Time,
        value: AssertionValueView::Time(Box::new(time.clone())),
        citation: Citation::Span(span),
        schema_role: None,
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
            basis: AttributionBasis::Reported,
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
