"""Corpus drift-guard: every vendored ``.bin`` must

  (a) decode to a value whose structural projection matches its ``.json``
      mirror, and
  (b) re-encode to the exact same bytes.

The re-encode == bytes check (b) is the load-bearing proof that this
SDK's codec puts the same bytes on the wire as the server and the Rust
reference SDK.

Two case shapes (per ``index.json`` ``kind``):
  * ``frame`` cases mirror a full ``Frame`` (header + payload); the
    ``.json`` carries ``opcode_hex / flags / stream_id / payload_len /
    payload_hex``.
  * every other case is a payload-only ``.bin``; the ``.json`` is the
    serde mirror of the decoded payload struct.

The ``.json`` mirror represents byte-string ids as JSON arrays of ints and
``u128`` ids as big integers, and it omits the ``vector`` field (the
server skips it from CBOR). The structural comparison normalizes this
SDK's value the same way and compares floats with a tolerance, since an
``f32`` round-trip is not bit-identical to the JSON decimal. Byte-exact
re-encoding is the precise check.
"""

from __future__ import annotations

import json
import struct
from pathlib import Path

import pytest
from corpus_fixtures import frame_body, read_body_fixture, read_mirror

from brain_db_sdk.errors import ProtocolError
from brain_db_sdk.wire import types as t
from brain_db_sdk.wire.cbor import _FloatField, from_cbor, to_cbor
from brain_db_sdk.wire.frame import decode_frame, encode_frame
from brain_db_sdk.wire.types import decode_payload, encode_payload

CORPUS = Path(__file__).resolve().parents[3] / "conformance" / "corpus"

# Map each payload-only corpus case name to its payload type.
PAYLOAD_TYPES = {
    # Handshake.
    "req_hello": t.HelloPayload,
    "req_auth": t.AuthPayload,
    "resp_welcome": t.WelcomePayload,
    "resp_auth_ok": t.AuthOkPayload,
    # v1 verbs.
    "req_encode": t.EncodeRequest,
    "req_encode_trace": t.EncodeRequest,
    "req_encode_allow_duplicates": t.EncodeRequest,
    "req_recall": t.RecallRequest,
    "req_forget": t.ForgetRequest,
    "resp_encode": t.EncodeResponse,
    "resp_encode_trace": t.EncodeResponse,
    "resp_recall": t.RecallResponseFrame,
    "resp_recall_trace": t.RecallResponseFrame,
    "resp_recall_contested": t.RecallResponseFrame,
    "resp_recall_empty": t.RecallResponseFrame,
    "req_memory_list": t.MemoryListRequest,
    "resp_memory_list": t.MemoryListResponseFrame,
    "req_memory_inspect": t.MemoryInspectRequest,
    "req_memory_inspect_page": t.MemoryInspectRequest,
    "resp_memory_inspect_page": t.MemoryInspectResponse,
    "resp_memory_inspect": t.MemoryInspectResponse,
    "resp_memory_inspect_truncated": t.MemoryInspectResponse,
    "req_graph_fetch": t.GraphFetchRequest,
    "resp_graph_fetch": t.GraphFetchResponseFrame,
    "resp_forget": t.ForgetResponse,
    # Per-request effective identity (act_as) variants.
    "req_encode_act_as": t.EncodeRequest,
    "req_recall_act_as": t.RecallRequest,
    "req_forget_act_as": t.ForgetRequest,
    "req_plan_act_as": t.PlanRequest,
    "req_reason_act_as": t.ReasonRequest,
    "req_entity_create_act_as": t.EntityCreateRequest,
    "req_get_capabilities_act_as": t.GetCapabilitiesRequest,
    "req_schema_upload_act_as_grant": t.SchemaUploadRequest,
    "req_schema_upload_space_scope": t.SchemaUploadRequest,
    "req_schema_drop_act_as_grant": t.SchemaDropRequest,
    "req_schema_get_act_as": t.SchemaGetRequest,
    "req_schema_list_act_as": t.SchemaListRequest,
    "req_schema_replace_act_as_grant": t.SchemaReplaceRequest,
    "req_schema_validate_act_as": t.SchemaValidateRequest,
    "resp_auth_ok_act_as": t.AuthOkPayload,
    "resp_error_act_as_denied": t.ErrorResponse,
    "resp_error_operator_intervention": t.ErrorResponse,
    "resp_error_space_required": t.ErrorResponse,
    "resp_error_exact_space_unsupported": t.ErrorResponse,
    "resp_error_encode_missing_subject": t.ErrorResponse,
    "resp_error_llm_credential_base_url_key_required": t.ErrorResponse,
    "resp_error_llm_credential_missing": t.ErrorResponse,
    # Typed-graph ops.
    "req_entity_create": t.EntityCreateRequest,
    "resp_entity_create": t.EntityCreateResponse,
    "req_statement_create": t.StatementCreateRequest,
    "resp_statement_create": t.StatementCreateResponse,
    "req_relation_create": t.RelationCreateRequest,
    "req_relation_create_open": t.RelationCreateRequest,
    "resp_relation_create": t.RelationCreateResponse,
    "req_schema_upload": t.SchemaUploadRequest,
    "req_schema_upload_user_labels": t.SchemaUploadRequest,
    "resp_schema_upload": t.SchemaUploadResponse,
    "resp_schema_upload_invalid_role": t.SchemaUploadResponse,
    "req_materialize_procedural": t.MaterializeProceduralRequest,
    "req_entity_get": t.EntityGetRequest,
    "req_entity_update": t.EntityUpdateRequest,
    "req_entity_rename": t.EntityRenameRequest,
    "req_entity_merge": t.EntityMergeRequest,
    "req_entity_unmerge": t.EntityUnmergeRequest,
    "req_entity_resolve": t.EntityResolveRequest,
    "req_entity_list": t.EntityListRequest,
    "req_entity_tombstone": t.EntityTombstoneRequest,
    "resp_entity_update": t.EntityUpdateResponse,
    "resp_entity_rename": t.EntityRenameResponse,
    "resp_entity_merge": t.EntityMergeResponse,
    "resp_entity_unmerge": t.EntityUnmergeResponse,
    "resp_entity_tombstone": t.EntityTombstoneResponse,
    "resp_entity_get_merged": t.EntityGetResponse,
    "req_relation_get": t.RelationGetRequest,
    "req_relation_supersede": t.RelationSupersedeRequest,
    "req_relation_tombstone": t.RelationTombstoneRequest,
    "req_relation_list_from": t.RelationListFromRequest,
    "req_relation_list_to": t.RelationListToRequest,
    "req_relation_traverse": t.RelationTraverseRequest,
    "resp_relation_get": t.RelationGetResponse,
    "resp_relation_get_open": t.RelationGetResponse,
    "resp_relation_supersede": t.RelationSupersedeResponse,
    "resp_relation_tombstone": t.RelationTombstoneResponse,
    "resp_relation_list_to": t.RelationListToResponseFrame,
    "resp_relation_traverse": t.RelationTraverseResponseFrame,
    "req_statement_get": t.StatementGetRequest,
    "req_statement_supersede": t.StatementSupersedeRequest,
    "req_statement_tombstone": t.StatementTombstoneRequest,
    "req_statement_retract": t.StatementRetractRequest,
    "req_statement_history": t.StatementHistoryRequest,
    "req_statement_list": t.StatementListRequest,
    "resp_statement_supersede": t.StatementSupersedeResponse,
    "resp_statement_tombstone": t.StatementTombstoneResponse,
    "resp_statement_retract": t.StatementRetractResponse,
    "resp_statement_history": t.StatementHistoryResponseFrame,
    # The currency-moving statement ops.
    "req_statement_resolve_conflict": t.StatementResolveConflictRequest,
    "resp_statement_resolve_conflict": t.StatementResolveConflictResponse,
    "req_statement_void": t.StatementVoidRequest,
    "resp_statement_void": t.StatementVoidResponse,
    "req_statement_retier": t.StatementRetierRequest,
    "resp_statement_retier": t.StatementRetierResponse,
    "req_schema_get": t.SchemaGetRequest,
    "req_schema_list": t.SchemaListRequest,
    "req_schema_validate": t.SchemaValidateRequest,
    "req_schema_replace": t.SchemaReplaceRequest,
    "req_schema_drop": t.SchemaDropRequest,
    "resp_schema_get": t.SchemaGetResponse,
    "resp_schema_list": t.SchemaListResponseFrame,
    "resp_schema_validate": t.SchemaValidateResponse,
    "resp_schema_replace": t.SchemaReplaceResponse,
    "resp_schema_drop": t.SchemaDropResponse,
    "req_txn_begin": t.TxnBeginRequest,
    "req_txn_commit": t.TxnCommitRequest,
    "req_txn_abort": t.TxnAbortRequest,
    "req_subscribe": t.SubscribeRequest,
    "req_unsubscribe": t.UnsubscribeRequest,
    "resp_unsubscribe": t.UnsubscribeResponse,
    "req_ping": t.PingRequest,
    "req_client_pong": t.ClientPongRequest,
    "req_bye": t.ByeRequest,
    "req_cancel_stream": t.CancelStreamRequest,
    "req_get_capabilities": t.GetCapabilitiesRequest,
    "req_link": t.LinkRequest,
    "req_unlink": t.UnlinkRequest,
    "resp_unlink": t.UnlinkResponse,
    "resp_encode_vector_direct": t.EncodeResponse,
    "resp_cancel_stream_ack": t.CancelStreamAck,
    "req_query_explain": t.QueryExplainRequest,
    "req_query_trace": t.QueryTraceRequest,
    "resp_query_explain": t.QueryExplainResponse,
    "resp_query_trace": t.QueryTraceResponse,
    "resp_materialize_procedural": t.MaterializeProceduralResponse,
    # Read-side typed-graph responses.
    "resp_entity_get": t.EntityGetResponse,
    "resp_entity_list": t.EntityListResponseFrame,
    "resp_entity_resolve": t.EntityResolveResponse,
    "resp_statement_get": t.StatementGetResponse,
    "resp_statement_list": t.StatementListResponseFrame,
    "resp_relation_list": t.RelationListFromResponseFrame,
    # Cognitive read-side responses.
    "resp_plan": t.PlanResponseFrame,
    "resp_plan_trace": t.PlanResponseFrame,
    "resp_reason": t.ReasonResponseFrame,
    "resp_reason_trace": t.ReasonResponseFrame,
    "resp_link": t.LinkResponse,
    # Transaction responses.
    "resp_txn_begin": t.TxnBeginResponse,
    "resp_txn_commit": t.TxnCommitResponse,
    "resp_txn_abort": t.TxnAbortResponse,
    # Capabilities + subscription event.
    "resp_get_capabilities": t.GetCapabilitiesResponse,
    "resp_subscribe_event": t.SubscriptionEvent,
    # The populated StageCompleted form. Same payload type; the case exists so
    # the extractor detail's own keys are pinned, not just the event's.
    "resp_subscribe_event_stage": t.SubscriptionEvent,
    # Extractor introspection (read-only; empty request).
    "req_entity_type_list": t.EntityTypeListRequest,
    "resp_entity_type_list": t.EntityTypeListResponseFrame,
    "req_extractor_list": t.ExtractorListRequest,
    "resp_extractor_list": t.ExtractorListResponseFrame,
    # Space registry.
    "req_space_create": t.SpaceCreateRequest,
    "resp_space_create": t.SpaceCreateResponse,
    "req_space_list": t.SpaceListRequest,
    "resp_space_list": t.SpaceListResponse,
    "req_space_delete": t.SpaceDeleteRequest,
    "resp_space_delete": t.SpaceDeleteResponse,
    "req_space_state": t.SpaceStateRequest,
    "resp_space_state": t.SpaceStateResponse,
    "resp_space_state_bytes": t.SpaceStateResponse,
    "resp_space_status_schema_rederivation": t.SpaceStatusResponse,
    "req_receipt_lookup": t.ReceiptLookupRequest,
    "req_receipt_lookup_by_request_id": t.ReceiptLookupRequest,
    "resp_receipt_lookup_found": t.ReceiptLookupResponse,
    "resp_receipt_lookup_in_flight": t.ReceiptLookupResponse,
    "resp_receipt_lookup_not_found": t.ReceiptLookupResponse,
    # Session registry.
    "req_session_create": t.SessionCreateRequest,
    "resp_session_create": t.SessionCreateResponse,
    "req_session_list": t.SessionListRequest,
    "resp_session_list": t.SessionListResponse,
    "req_session_delete": t.SessionDeleteRequest,
    "resp_session_delete": t.SessionDeleteResponse,
    "req_llm_credential_put": t.LlmCredentialPutRequest,
    "req_llm_credential_put_model": t.LlmCredentialPutRequest,
    "resp_llm_credential_put": t.LlmCredentialPutResponse,
    "req_llm_credential_get": t.LlmCredentialGetRequest,
    "resp_llm_credential_get": t.LlmCredentialGetResponse,
    # The absent arm is pinned separately: `None` is the state a namespace
    # sits in before it registers anything, so its encoding is contract.
    "resp_llm_credential_get_absent": t.LlmCredentialGetResponse,
    "req_llm_credential_delete": t.LlmCredentialDeleteRequest,
    "resp_llm_credential_delete": t.LlmCredentialDeleteResponse,
    "req_llm_credential_verify": t.LlmCredentialVerifyRequest,
    "resp_llm_credential_verify": t.LlmCredentialVerifyResponse,
    "resp_llm_credential_verify_ok": t.LlmCredentialVerifyResponse,
    "resp_llm_credential_verify_not_found": t.LlmCredentialVerifyResponse,
    "resp_llm_credential_verify_unreachable": t.LlmCredentialVerifyResponse,
    "resp_llm_credential_verify_refused_by_policy": t.LlmCredentialVerifyResponse,
    "resp_llm_credential_verify_tls_error": t.LlmCredentialVerifyResponse,
    "resp_llm_credential_verify_timeout": t.LlmCredentialVerifyResponse,
    "resp_llm_credential_verify_rate_limited": t.LlmCredentialVerifyResponse,
    "req_embed_credential_put": t.EmbedCredentialPutRequest,
    "resp_embed_credential_put": t.EmbedCredentialPutResponse,
    "req_embed_credential_get": t.EmbedCredentialGetRequest,
    "resp_embed_credential_get": t.EmbedCredentialGetResponse,
    # The absent arm is pinned separately, on the same opcode: a namespace
    # with no embedding key encodes `credential` as an explicit CBOR null, not
    # as an omitted key, so a client that drops the key puts different bytes
    # on the wire.
    "resp_embed_credential_get_absent": t.EmbedCredentialGetResponse,
    "req_embed_credential_delete": t.EmbedCredentialDeleteRequest,
    "resp_embed_credential_delete": t.EmbedCredentialDeleteResponse,
    # Operator review queues.
    "req_admin_list_merge_proposals": t.AdminListMergeProposalsRequest,
    "resp_admin_list_merge_proposals": t.AdminListMergeProposalsResponse,
    "req_admin_approve_merge": t.AdminApproveMergeRequest,
    "resp_admin_approve_merge": t.AdminApproveMergeResponse,
    "req_admin_reject_merge": t.AdminRejectMergeRequest,
    "resp_admin_reject_merge": t.AdminRejectMergeResponse,
    "req_admin_list_pending_contradictions": t.AdminListPendingContradictionsRequest,
    "resp_admin_list_pending_contradictions": t.AdminListPendingContradictionsResponse,
    # Keepalive responses.
    "resp_pong": t.PongResponse,
    "resp_server_ping": t.ServerPingResponse,
    # ERROR body, one per category.
    "resp_error_protocol": t.ErrorResponse,
    "resp_error_authentication": t.ErrorResponse,
    "resp_error_authorization": t.ErrorResponse,
    "resp_error_validation": t.ErrorResponse,
    "resp_error_not_found": t.ErrorResponse,
    "resp_error_conflict": t.ErrorResponse,
    "resp_error_resource_exhausted": t.ErrorResponse,
    "resp_error_internal": t.ErrorResponse,
    "resp_error_unavailable": t.ErrorResponse,
    # Vector-bearing payload (CBOR prefix + raw f32 trailer).
    "req_encode_vector_direct": t.EncodeVectorDirectRequest,
}

# frame_* cases map to the payload type carried in their frame body.
FRAME_PAYLOAD_TYPES = {
    "frame_hello": t.HelloPayload,
    "frame_welcome": t.WelcomePayload,
    "frame_encode": t.EncodeRequest,
    "frame_error": t.ErrorResponse,
    "frame_recall_eos": t.RecallResponseFrame,
    "frame_encode_vector_direct": t.EncodeVectorDirectRequest,
}


def _read_bin(name: str) -> bytes:
    return read_body_fixture(CORPUS, name)


def _read_json(name: str):
    return read_mirror(CORPUS, name)


def _load_index():
    return _read_json("index")


# --- structural normalization for the .json-mirror comparison --------------


def _normalize(value):
    """Project a decoded value's map to the shape the .json mirror uses.

    ``bytes`` -> list of ints, matching the mirror. f32 wire
    markers collapse to plain floats; floats are compared with a tolerance
    by ``_json_equal``.
    """
    if isinstance(value, _FloatField):
        return float(value)
    if isinstance(value, (bytes, bytearray)):
        return list(value)
    if isinstance(value, dict):
        return {k: _normalize(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_normalize(v) for v in value]
    return value


def _to_mirror(value):
    """Normalize a typed payload to a JSON-mirror-shaped structure."""
    return _normalize(value.to_map())


def _json_equal(a, b) -> bool:
    """Deep equality with f32 tolerance for floats.

    The .json mirror carries decimal floats; an f32 round-trip differs in
    the low bits, so floats are compared by 32-bit-rounded value.
    """
    if type(a) is not type(b):
        return False
    if isinstance(a, float):
        return struct.pack("<f", a) == struct.pack("<f", b)
    if isinstance(a, dict) and isinstance(b, dict):
        if a.keys() != b.keys():
            return False
        return all(_json_equal(a[k], b[k]) for k in a)
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(_json_equal(x, y) for x, y in zip(a, b, strict=True))
    return a == b


# --- cases ----------------------------------------------------------------


def _payload_cases():
    return [
        c["name"]
        for c in _load_index()
        if c["kind"] in ("request", "response") and c["name"] in PAYLOAD_TYPES
    ]


def _frame_cases():
    return [c["name"] for c in _load_index() if c["kind"] == "frame"]


@pytest.mark.parametrize("name", _payload_cases())
def test_payload_round_trip(name):
    payload_type = PAYLOAD_TYPES[name]
    bin_ = _read_bin(name)

    value = decode_payload(payload_type, bin_)

    mirror = _read_json(name)
    got = _to_mirror(value)
    assert _json_equal(got, mirror), (
        f"{name}: decoded value != .json mirror\n got: {got}\n exp: {mirror}"
    )

    reencoded = encode_payload(value)
    assert reencoded == bin_, (
        f"{name}: re-encoded bytes != .bin\n got: {reencoded.hex()}\n exp: {bin_.hex()}"
    )


@pytest.mark.parametrize("name", _frame_cases())
def test_frame_round_trip(name):
    bin_ = _read_bin(name)
    expected = _read_json(name)

    frame, rest = decode_frame(bin_)
    assert rest == b"", f"{name}: trailing bytes after frame"

    expected_opcode = int(expected["opcode_hex"], 16)
    assert frame.opcode == expected_opcode, f"{name}: opcode"
    assert frame.flags == expected["flags"], f"{name}: flags"
    assert frame.stream_id == expected["stream_id"], f"{name}: stream_id"
    assert len(frame.payload) == expected["payload_len"], f"{name}: payload_len"
    assert frame.payload == bytes.fromhex(expected["payload_hex"]), f"{name}: frame payload bytes"

    # The decoded payload must itself round-trip to the same payload bytes,
    # then the whole frame must re-encode byte-exact.
    payload_type = FRAME_PAYLOAD_TYPES[name]
    body = frame_body(frame.opcode, frame.payload)
    value = decode_payload(payload_type, body)
    payload = encode_payload(value)
    assert payload == body, f"{name}: re-encoded payload != frame body"

    rebuilt = encode_frame(frame.opcode, frame.stream_id, frame.flags, frame.payload)
    assert rebuilt == bin_, f"{name}: re-encoded frame != .bin"


def test_all_cases_present():
    """Every .bin/.json pair in the corpus must be covered by this test."""
    index = _load_index()
    assert len(index) > 50, f"index.json produced only {len(index)} cases — is it truncated?"
    covered = set(PAYLOAD_TYPES) | set(FRAME_PAYLOAD_TYPES)
    names = {c["name"] for c in index}
    missing = names - covered
    assert not missing, f"corpus cases not covered by the test: {sorted(missing)}"
    schema_cases = {
        "req_schema_upload_user_labels",
        "resp_schema_upload_invalid_role",
        "resp_space_status_schema_rederivation",
    }
    assert schema_cases <= names, f"missing schema corpus cases: {sorted(schema_cases - names)}"


@pytest.mark.parametrize("name", ["req_encode", "req_encode_trace", "req_encode_vector_direct"])
def test_conformance_encode_source_context(name: str) -> None:
    request = decode_payload(PAYLOAD_TYPES[name], _read_bin(name))
    body = request.to_map()
    source = body["source_context"]
    assert "ingested_at" not in body and "ingested_at" not in source
    created = source["created_at"]
    assert set(created["value"]) == {"Civil"}
    assert (created["precision"], created["zone"]) == ("Minute", None)
    assert created["value"]["Civil"]["minute"] == 6
    assert source["audience"] == [
        {"agent": "Bo", "primary": True},
        {"agent": "Chen", "primary": False},
    ]
    assert source["source"]["part_of"] == "journal-7"
    assert source["attachments"] == [{"text": "Observation", "media_type": "image/png"}]
    (segment,) = source["segments"]
    assert segment["created_at"]["value"] == {"Instant": 1_667_000_000_000_000_000}
    assert segment["created_at"]["zone"] == {"offset": 0}


def test_conformance_inspect_assertion_ids_and_receipt() -> None:
    full = decode_payload(t.MemoryInspectResponse, _read_bin("resp_memory_inspect")).to_map()
    view = full["assertion_inspect"]
    (row,) = view["assertions"]["rows"]
    memory_id = 554_597_137_599_862_185_103_829_696_512
    assertion_id = {"memory_id": memory_id, "generation": 5, "ordinal": 1}
    assert full["memory_id"] == memory_id
    assert row["assertion_id"] == assertion_id
    assert row["schema_generation_id"] == b"\x66" * 32
    assert (row["kind"], row["polarity"], row["recurrence"], row["fallback"]) == (
        "state",
        "positive",
        "single",
        "open",
    )
    assert row["predicate"]["resolution"] == "open"
    (subject,) = row["roles"]
    assert subject["value"]["entity"]["id"] == b"\x44" * 16
    assert subject["schema_role"] is None
    receipt = view["receipt"]
    assert receipt["schema_generation_id"] == row["schema_generation_id"]
    assert receipt["admit"]["completed"]["outcomes"] == {
        "rows": [{"ordinal": 1, "disposition": {"admitted": assertion_id}}],
        "total": 1,
    }
    empty = decode_payload(
        t.MemoryInspectResponse, _read_bin("resp_memory_inspect_truncated")
    ).to_map()
    assert empty["edges_truncated"] is True
    view = empty["assertion_inspect"]
    assert view["assertions"] == {"rows": [], "total": 0}
    assert view["receipt"]["schema_generation_id"] == row["schema_generation_id"]


def test_write_receipts_keep_refusals_and_repeated_repairs_in_inspect_and_derived_encode() -> None:
    inspected_bytes = (CORPUS.parent / "write-receipt-inspect.bin").read_bytes()
    encoded_bytes = (CORPUS.parent / "write-receipt-derived-encode.bin").read_bytes()
    inspected = decode_payload(t.MemoryInspectResponse, inspected_bytes)
    encoded = decode_payload(t.EncodeResponse, encoded_bytes)
    assert encode_payload(inspected) == inspected_bytes
    assert encode_payload(encoded) == encoded_bytes
    view = inspected.assertion_inspect
    assert view is not None and view.receipt is not None and encoded.trace is not None
    extractor = next(stage for stage in encoded.trace.stages if stage.name == "extractor")
    assert extractor.artifact is not None and extractor.artifact.receipt is not None
    encoded_receipt = extractor.artifact.receipt
    assert encoded_receipt.schema_generation_id == view.receipt.schema_generation_id
    assert isinstance(encoded_receipt.admit, dict) and "completed" in encoded_receipt.admit
    receipt = view.receipt
    assert receipt.detect == {"failed": "deferred"}
    assert isinstance(receipt.compose, dict) and "completed" in receipt.compose
    assert receipt.compose["completed"]["outcomes"].rows[1]["outcome"] == {
        "rejected": {"reason": "invalid_edtf", "path": "facts[1].time.value"}
    }
    assert isinstance(receipt.admit, dict) and "completed" in receipt.admit
    diagnostics = receipt.admit["completed"]["diagnostics"]
    assert encoded_receipt.admit["completed"]["diagnostics"] == {**diagnostics.to_map(), "returned": 3}
    owner, *repairs = diagnostics.rows
    assert owner["path"] is None
    assert (
        repairs
        == [{"ordinal": 2, "kind": "stringified_field_repaired", "path": "facts[1].time"}] * 2
    )
    [assertion] = view.assertions.rows
    assert assertion.modality == "recommended"
    assert assertion.attribution[0]["basis"] == "stated"
    [filler] = assertion.circumstances
    time = filler["value"]["time"]
    assert time["precision"] == "UnknownWithinRange"
    assert time["text"] == "2022"
    assert time["explanation"]["precision"] == "The quote only bounds the fact to the year."


@pytest.mark.parametrize(
    ("stage", "section", "index", "row"),
    [
        ("compose", "outcomes", 1, {"ordinal": 2, "outcome": {"rejected": "invalid_edtf"}}),
        ("compose", "outcomes", 1, {"ordinal": 2, "outcome": "decoded", "time_path": None}),
        (
            "compose",
            "outcomes",
            1,
            {
                "ordinal": 2,
                "outcome": {"rejected": {"reason": "invalid_edtf", "path": "facts[00].time"}},
            },
        ),
        ("admit", "diagnostics", 0, {"ordinal": 1, "kind": "declared_role_mismatch"}),
        ("admit", "diagnostics", 1, {"ordinal": 2, "kind": "quote_normalized", "path": None}),
    ],
    ids=["old-reason", "old-field", "invalid-index", "missing-path", "null-repair-path"],
)
def test_write_receipts_refuse_old_rows_and_invalid_paths(
    stage: str,
    section: str,
    index: int,
    row: dict,
) -> None:
    payload = from_cbor((CORPUS.parent / "write-receipt-inspect.bin").read_bytes())
    receipt = payload["assertion_inspect"]["receipt"]
    receipt[stage]["completed"][section]["rows"][index] = row
    with pytest.raises(ProtocolError, match="invalid MemoryInspectResponse body"):
        decode_payload(t.MemoryInspectResponse, to_cbor(payload))


def test_conformance_recall_preserves_independent_clocks() -> None:
    frame = decode_payload(t.RecallResponseFrame, _read_bin("resp_recall"))
    hit = frame.to_map()["memories"][0]
    earlier, matched = hit["exchange"]
    assert earlier.get("created_at") is None and earlier.get("promoted_assertion") is None
    assert earlier["ingested_at"] == 1_700_000_000_023_000_000
    assert matched["ingested_at"] == hit["ingested_at"] == 1_700_000_000_123_000_000
    assert matched["created_at"] == hit["created_at"]
    promotion = hit["promoted_assertion"]
    assert matched["promoted_assertion"] == promotion
    assert promotion["assertion_id"] == {
        "memory_id": 554_597_137_599_862_466_578_806_341_632,
        "generation": 3,
        "ordinal": 2,
    }
    assert promotion["time"]["anchor"] is None
    assert promotion["time"]["text"] == "yesterday"


@pytest.mark.parametrize(
    ("state", "scan_complete", "examined", "replaced", "skipped"),
    [
        ("idle", False, 0, 0, 0),
        ("complete", True, 2**53 + 5, 2**53 + 3, 2),
    ],
)
def test_schema_rederivation_status_round_trip(
    state: str,
    scan_complete: bool,
    examined: int,
    replaced: int,
    skipped: int,
) -> None:
    generation = bytes(range(32))
    wire = to_cbor(
        {
            "accepted_write_lsn": 7,
            "settled_through_lsn": 7,
            "settled": True,
            "extraction_pending": 0,
            "entity_resolution_pending": 0,
            "statement_indexing_pending": 0,
            "lexical_publication_pending": 0,
            "statement_vectors_queued": 0,
            "statement_vectors_in_flight": 0,
            "auto_edges_pending": 0,
            "temporal_edges_pending": 0,
            "failed_writes": 0,
            "first_failure": None,
            "latest_failure": None,
            "schema_rederivation": {
                "schema_generation_id": generation,
                "state": state,
                "scan_complete": scan_complete,
                "examined": examined,
                "replaced": replaced,
                "skipped": skipped,
                "pending": 0,
                "failed": 0,
            },
        }
    )
    status = decode_payload(t.SpaceStatusResponse, wire)
    assert status.settled is True
    rebuild = status.schema_rederivation
    assert rebuild.schema_generation_id == generation
    assert (rebuild.state, rebuild.scan_complete) == (state, scan_complete)
    assert (rebuild.examined, rebuild.replaced, rebuild.skipped) == (examined, replaced, skipped)
    assert (rebuild.pending, rebuild.failed) == (0, 0)
    assert encode_payload(status) == wire


def test_c1_request_envelope():
    from brain_db_sdk.wire.envelope import decode_request, encode_request
    from brain_db_sdk.wire.opcode import Opcode

    vectors = json.loads((CORPUS.parent / "c1-envelope-vectors.json").read_text())
    golden = bytes.fromhex(vectors["request"])
    body = b"\xa0"
    options, decoded = decode_request(golden + body)
    assert decoded == body
    assert options.idempotency_key == bytes(range(16))
    assert options.trace_context is not None
    assert (
        options.trace_context.traceparent
        == "00-0af7651916cd43dd8448eb211c80319c-b7ad6b7169203331-01"
    )
    assert encode_request(Opcode.ENCODE_REQ, body, options) == golden + body


@pytest.mark.parametrize(
    ("name", "op", "outcome"), [("success", 32, "ok"), ("refusal", 33, "refused")]
)
def test_c1_response_envelope(name, op, outcome):
    from brain_db_sdk.wire.envelope import decode_response, encode_response

    vectors = json.loads((CORPUS.parent / "c1-envelope-vectors.json").read_text())
    golden = bytes.fromhex(vectors[name])
    envelope, body = decode_response(golden + b"\xa0")
    assert body == b"\xa0"
    assert envelope.server_request_id == 0x5EED000100030000000000000000002A
    assert envelope.receipt.server_request_id == envelope.server_request_id
    assert envelope.receipt.op == op
    assert envelope.receipt.outcome.kind == outcome
    assert encode_response(envelope, body) == golden + body


_MULTIHOP_VECTORS = json.loads((CORPUS.parent / "multihop-vectors.json").read_text())


def _assert_answered_question_lane(trace: t.MultihopRecallTrace) -> None:
    """The answered-question (HyPE) lane is its own trace lane over the
    generated-question bucket in lane, disposition and rank rows."""
    assert trace.lanes is not None and trace.dispositions is not None
    assert trace.ranks is not None
    lane = next(row for row in trace.lanes.rows if row.lane == "hype")
    assert lane.statement_bucket == "generated_questions"
    assert (lane.work, lane.consumed) == ("candidates", 2)
    disposition = next(row for row in trace.dispositions.rows if row.lane == "hype")
    assert disposition.admission == {"status": "admitted"}
    assert disposition.document_kind == "generated_question"
    assert any(row.lane == "hype" and row.raw_rank == 1 for row in trace.ranks.rows)


@pytest.mark.parametrize("name", _MULTIHOP_VECTORS)
def test_multihop_native_wire_vectors(name: str) -> None:
    """Exercise the committed engine's multihop native contract vectors."""
    raw = bytes.fromhex(_MULTIHOP_VECTORS[name])
    if name.startswith("bad_resp_inspect_"):
        with pytest.raises(ProtocolError, match="invalid MemoryInspectResponse body") as error:
            decode_payload(t.MemoryInspectResponse, raw)
        cause = error.value.__cause__
        assert isinstance(cause, ValueError) and "invalid inspect page counts" in str(cause)
        return
    if name.startswith("bad_resp_"):
        with pytest.raises(ProtocolError, match="invalid RecallResponseFrame body") as error:
            decode_payload(t.RecallResponseFrame, raw)
        cause = error.value.__cause__
        assert isinstance(cause, TypeError) and "CBOR byte string" in str(cause)
        return
    if name.startswith("bad_req_"):
        with pytest.raises(TypeError, match="CBOR byte string"):
            decode_payload(t.RecallRequest, raw)
        return
    if name.startswith("req_"):
        request = decode_payload(t.RecallRequest, raw)
        assert request.event_operator is not None
        assert encode_payload(request) == raw
    elif name.startswith("resp_inspect_"):
        inspected = decode_payload(t.MemoryInspectResponse, raw)
        assert inspected.diagnostics is not None
        assert inspected.diagnostics.occurrences is not None
        assert inspected.diagnostics.occurrences.rows[0].local_id == 3
        assert encode_payload(inspected) == raw
    else:
        frame = decode_payload(t.RecallResponseFrame, raw)
        if name == "resp_recall_multihop":
            assert frame.trace is not None
            trace = frame.trace.diagnostics.multihop
            assert trace is not None
            assert trace.identity.overlay is not None
            assert trace.identity.overlay.frontier == 79
            assert trace.hydration is not None and trace.hydration.truncated
        elif name == "resp_recall_multihop_hype":
            assert frame.trace is not None and frame.trace.diagnostics.multihop is not None
            _assert_answered_question_lane(frame.trace.diagnostics.multihop)
        else:
            assert frame.event_result is not None
        assert encode_payload(frame) == raw


def test_inspect_pages_roundtrip_opaque_cursors_for_two_collections() -> None:
    request = decode_payload(t.MemoryInspectRequest, _read_bin("req_memory_inspect_page"))
    response = decode_payload(t.MemoryInspectResponse, _read_bin("resp_memory_inspect_page"))
    assert request.limit == 2 and request.cursors is not None
    view = response.to_map()["assertion_inspect"]
    assert view["assertions"]["next"] == request.cursors["assertions"]
    compose = view["receipt"]["compose"]["completed"]
    assert compose["outcomes"]["next"] == request.cursors["compose_outcomes"]
    assert "next" not in compose["unused"]


@pytest.mark.parametrize(("code", "number", "category"), [
    (t.ErrorCode.INSPECT_ROW_TOO_LARGE, 0x0043, t.ErrorCategory.VALIDATION),
    (t.ErrorCode.INVALID_INSPECT_CURSOR, 0x004F, t.ErrorCategory.VALIDATION),
    (t.ErrorCode.STALE_INSPECT_CURSOR, 0x0067, t.ErrorCategory.CONFLICT),
])
def test_inspect_error_keeps_its_code_and_field(code, number, category) -> None:
    from brain_db_sdk.errors import ServerError

    assert code == number
    error = t.ErrorResponse(code, category, "inspect refused", t.ErrorDetails("cursors.assertions", None, None), None)
    refusal = ServerError.from_response(decode_payload(t.ErrorResponse, encode_payload(error)))
    assert refusal.code == code and refusal.category == category
    assert refusal.response.details.field == "cursors.assertions"


def _inspect_page_sequence(repeat=False):
    from dataclasses import replace
    from types import SimpleNamespace

    initial = decode_payload(t.MemoryInspectResponse, _read_bin("resp_memory_inspect_page"))
    view = initial.assertion_inspect
    assert view is not None and view.receipt is not None
    row = view.assertions.rows[0]
    receipt_pages = (
        t.InspectPage([0], 2, b"r" * 52),
        t.InspectPage([1], 2),
        t.InspectPage([0], 2, b"r" * 52),
    )
    for position, used in enumerate(receipt_pages):
        next_cursor = bytes([0 if repeat else position]) * 52 if position < 2 else None
        receipt = replace(view.receipt, compose={"completed": {
            "used": used, "unused": t.InspectPage([], 0), "outcomes": t.InspectPage([], 0),
        }})
        yield SimpleNamespace(value=replace(initial, assertion_inspect=replace(
            view, assertions=t.InspectPage([row], 3, next_cursor), receipt=receipt,
        )))


def test_read_all_keeps_assertions_and_receipts_separate_as_they_finish() -> None:
    from unittest.mock import Mock
    from brain_db_sdk import BrainClient

    sequence = list(_inspect_page_sequence())
    memory_id = sequence[0].value.memory_id
    client = Mock()
    client.memory_inspect.side_effect = sequence
    read = BrainClient.memory_inspect_all(
        client, t.MemoryInspectRequest(memory_id, limit=1), collections=("assertions", "compose_used"),
    )
    assert len(read.rows["assertions"]) == 3
    assert read.rows["compose_used"] == [0, 1]
    requests = [call.args[0] for call in client.memory_inspect.call_args_list]
    assert all(request.trace and request.limit == 1 for request in requests)
    assert [request.cursors for request in requests] == [
        None, {"assertions": bytes(52), "compose_used": b"r" * 52}, {"assertions": b"\x01" * 52},
    ]


@pytest.mark.asyncio
async def test_async_read_all_refuses_a_repeated_cursor_without_requesting_more() -> None:
    from unittest.mock import AsyncMock, Mock
    from brain_db_sdk.aio import AsyncBrainClient

    first, repeated, _ = _inspect_page_sequence(repeat=True)
    client = Mock(memory_inspect=AsyncMock(side_effect=[first, repeated]))
    with pytest.raises(ProtocolError, match="no progress"):
        await AsyncBrainClient.memory_inspect_all(client, t.MemoryInspectRequest(first.value.memory_id))
    assert client.memory_inspect.await_count == 2
