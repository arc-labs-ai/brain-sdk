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
from collections.abc import Callable
from pathlib import Path
from typing import Any, cast, get_args

import pytest
from corpus_fixtures import frame_body, read_body_fixture, read_mirror

from brain_db_sdk import http
from brain_db_sdk.client import BrainClient
from brain_db_sdk.errors import ProtocolError, ServerError
from brain_db_sdk.mux import MuxConnection
from brain_db_sdk.retry import RetryPolicy
from brain_db_sdk.verbs import RecallBuilder
from brain_db_sdk.wire import types as t
from brain_db_sdk.wire.cbor import (
    CborError,
    _FloatField,
    from_cbor,
    from_cbor_prefix,
    round_f32,
    to_cbor,
)
from brain_db_sdk.wire.envelope import Receipt, ReceiptOutcome, ResponseEnvelope
from brain_db_sdk.wire.frame import FLAG_EOS, decode_frame, encode_frame
from brain_db_sdk.wire.opcode import Opcode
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
    "resp_recall_semantic_unavailable": t.RecallResponseFrame,
    "resp_recall_semantic_partial": t.RecallResponseFrame,
    "resp_recall_semantic_approximate": t.RecallResponseFrame,
    "resp_recall_slots_partial": t.RecallResponseFrame,
    "resp_recall_trace_space_reads": t.RecallResponseFrame,
    "req_memory_history": t.MemoryHistoryRequest,
    "resp_memory_history": t.MemoryHistoryResponse,
    "req_memory_related": t.MemoryRelatedRequest,
    "resp_memory_related": t.MemoryRelatedResponse,
    "req_memory_supersede": t.MemorySupersedeRequest,
    "resp_memory_supersede": t.MemorySupersedeResponse,
    "req_memory_restore": t.RestoreRequest,
    "resp_memory_restore": t.RestoreResponse,
    "req_memory_reextract": t.ReextractRequest,
    "resp_memory_reextract": t.ReextractResponse,
    "resp_memory_lifecycle_event": t.SubscriptionEvent,
    "resp_memory_halted_event": t.SubscriptionEvent,
    "resp_memory_lagged_event": t.SubscriptionEvent,
    "resp_memory_live_lagged_event": t.SubscriptionEvent,
    "resp_memory_forgotten_event": t.SubscriptionEvent,
    "resp_memory_superseded_event": t.SubscriptionEvent,
    "resp_memory_restored_event": t.SubscriptionEvent,
    "req_memory_list": t.MemoryListRequest,
    "resp_memory_list": t.MemoryListResponseFrame,
    "req_memory_get": t.MemoryGetRequest,
    "resp_memory_get": t.MemoryGetResponse,
    "req_memory_similar": t.MemorySimilarRequest,
    "resp_memory_similar": t.MemorySimilarResponse,
    "req_memory_speakers": t.MemorySpeakersRequest,
    "resp_memory_speakers": t.MemorySpeakersResponse,
    "req_session_get": t.SessionGetRequest,
    "resp_session_get": t.SessionView,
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
    "resp_error_vector_space_mismatch": t.ErrorResponse,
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
    # Extractor introspection (read-only; empty request).
    "req_entity_type_list": t.EntityTypeListRequest,
    "resp_entity_type_list": t.EntityTypeListResponseFrame,
    "req_extractor_list": t.ExtractorListRequest,
    "resp_extractor_list": t.ExtractorListResponseFrame,
    # Space registry.
    "req_space_create": t.SpaceCreateRequest,
    "req_space_create_extraction_disabled": t.SpaceCreateRequest,
    "resp_space_create": t.SpaceCreateResponse,
    "req_space_list": t.SpaceListRequest,
    "resp_space_list": t.SpaceListResponse,
    "req_space_delete": t.SpaceDeleteRequest,
    "resp_space_delete": t.SpaceDeleteResponse,
    "req_space_state": t.SpaceStateRequest,
    "resp_space_state": t.SpaceStateResponse,
    "resp_space_state_bytes": t.SpaceStateResponse,
    "resp_space_status_schema_rederivation": t.SpaceStatusResponse,
    "req_space_status": t.SpaceStatusRequest,
    "resp_space_status": t.SpaceStatusResponse,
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
    "resp_error_lifecycle_already_superseded": t.ErrorResponse,
    "resp_error_lifecycle_forgotten": t.ErrorResponse,
    "resp_error_lifecycle_hard_forgotten": t.ErrorResponse,
    "resp_error_lifecycle_restore_window_closed": t.ErrorResponse,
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
    _assert_payload_round_trip(name)


def test_a_halted_write_names_its_failure_and_the_detail_reports_it_halted():
    event = decode_payload(t.SubscriptionEvent, _read_bin("resp_memory_halted_event"))
    assert isinstance(event.journal, t.LifecycleEvent)
    assert event.journal.state == t.LifecycleState(
        "halted",
        stage=t.LifecycleStage.EXTRACTION,
        cause=t.LifecycleFailureCause.RETRY_EXHAUSTED,
    )
    assert event.journal.state.to_map() == {"state": "halted", "stage": 0, "cause": 1}
    detail = decode_payload(t.MemoryGetResponse, _read_bin("resp_memory_get"))
    assert (detail.pipeline.value.settled, detail.pipeline.value.halted) == (False, True)


def test_a_live_feed_loss_notice_decodes_with_its_cursor_and_missed_count():
    """One `live_lagged` notice under event type 35 reports live business
    events lost; it carries the journal cursor already reached and the
    missed count, and no memory id. A `lagged` tag cannot carry its fields."""
    raw = _read_bin("resp_memory_live_lagged_event")
    event = decode_payload(t.SubscriptionEvent, raw)
    assert event.event_type == t.EventType.LAGGED
    assert event.memory_id is None
    assert event.journal == t.LiveLaggedEvent(t.SubscriptionCursor(bytes([34]) * 16, 42), missed=7)
    assert encode_payload(event) == raw

    retagged = from_cbor(raw)
    retagged["journal"]["type"] = "lagged"
    with pytest.raises(ProtocolError, match="invalid SubscriptionEvent body"):
        decode_payload(t.SubscriptionEvent, to_cbor(retagged))


def test_a_recall_read_without_the_semantic_lane_says_so():
    frame = decode_payload(t.RecallResponseFrame, _read_bin("resp_recall_semantic_unavailable"))
    assert frame.degraded == t.RecallDegradedWire.SEMANTIC_UNAVAILABLE
    whole = decode_payload(t.RecallResponseFrame, _read_bin("resp_recall_empty"))
    assert whole.degraded is None
    assert "degraded" not in whole.to_map()
    error = decode_payload(t.ErrorResponse, _read_bin("resp_error_vector_space_mismatch"))
    assert error.code == t.ErrorCode.VECTOR_SPACE_MISMATCH
    assert error.category == t.ErrorCategory.OPERATOR_INTERVENTION


def test_a_recall_whose_semantic_lane_read_part_of_the_space_says_how():
    partial = decode_payload(t.RecallResponseFrame, _read_bin("resp_recall_semantic_partial"))
    assert partial.degraded == t.RecallDegradedWire.SEMANTIC_PARTIAL
    approximate = decode_payload(
        t.RecallResponseFrame, _read_bin("resp_recall_semantic_approximate")
    )
    assert approximate.degraded == t.RecallDegradedWire.SEMANTIC_APPROXIMATE


def test_a_recall_whose_slot_binding_stopped_at_its_share_says_slots_partial():
    frame = decode_payload(t.RecallResponseFrame, _read_bin("resp_recall_slots_partial"))
    assert frame.degraded == t.RecallDegradedWire.SLOTS_PARTIAL


def test_a_traced_space_read_reports_its_planned_path_beside_what_ran():
    frame = decode_payload(t.RecallResponseFrame, _read_bin("resp_recall_trace_space_reads"))
    assert frame.degraded == t.RecallDegradedWire.SEMANTIC_PARTIAL
    probe, bounded = frame.trace.space_reads
    assert probe.strategy == t.RecallTraceReadStrategy.RESIDENT_HNSW
    assert probe.coverage == t.RecallTraceCoverage.COVERED
    assert probe.rows_visited == 96
    assert probe.planned.to_map() == {
        "path": t.RecallTraceVectorPath.ANN,
        "regime": t.RecallTraceVectorRegime.DEEPENED,
        "ef": 64,
        "rows": 9_000,
        "estimate_micros": 700,
        "share_micros": 2_000,
        "index_wanted": False,
    }
    assert bounded.strategy == t.RecallTraceReadStrategy.RESCORE
    assert bounded.coverage == t.RecallTraceCoverage.BEHIND
    assert (bounded.rows_visited, bounded.rows_scored) == (3_100, 3_096)
    assert bounded.planned.path == t.RecallTraceVectorPath.EXACT_BOUNDED
    assert bounded.planned.regime == t.RecallTraceVectorRegime.UNFILTERED
    assert bounded.planned.ef is None
    assert bounded.planned.index_wanted is True


def test_a_recall_answer_says_which_part_of_the_read_it_ran_without():
    degraded = decode_payload(t.RecallResponseFrame, _read_bin("resp_recall_semantic_unavailable"))
    whole = decode_payload(t.RecallResponseFrame, _read_bin("resp_recall_empty"))
    answer = t.RecallAnswer.from_frames([whole, degraded])
    assert answer.degraded == t.RecallDegradedWire.SEMANTIC_UNAVAILABLE
    assert t.RecallAnswer.from_frames([whole]).degraded is None
    assert t.RecallAnswer.from_frames([]).degraded is None


def test_forgotten_event_rejects_unknown_mode():
    payload = _read_bin("resp_memory_forgotten_event")
    assert payload.endswith(b"\x64mode\x00")
    with pytest.raises(ProtocolError, match="invalid SubscriptionEvent body") as refusal:
        decode_payload(t.SubscriptionEvent, payload[:-1] + b"\x02")
    assert isinstance(refusal.value.__cause__, ValueError)
    assert "2 is not a valid ForgetMode" in str(refusal.value.__cause__)


def _assert_payload_round_trip(name):
    payload_type = PAYLOAD_TYPES[name]
    bin_ = _read_bin(name)

    value = decode_payload(payload_type, bin_)
    if name == "req_space_create_extraction_disabled":
        assert value.extraction is t.ExtractionMode.DISABLED

    mirror = _read_json(name)
    got = _to_mirror(value)
    assert _json_equal(got, mirror), (
        f"{name}: decoded value != .json mirror\n got: {got}\n exp: {mirror}"
    )

    reencoded = encode_payload(value)
    assert reencoded == bin_, (
        f"{name}: re-encoded bytes != .bin\n got: {reencoded.hex()}\n exp: {bin_.hex()}"
    )


def _id_paths(value: object, path: tuple = ()) -> list[tuple]:
    """Where a decoded CBOR value holds a 16-byte byte string. A bignum (a
    wide memory id) decodes to an int, so every such string is a 16-byte id."""
    if isinstance(value, bytes):
        return [path] if len(value) == 16 else []
    if isinstance(value, list):
        return [p for at, item in enumerate(value) for p in _id_paths(item, (*path, at))]
    if isinstance(value, dict):
        return [p for key, item in value.items() for p in _id_paths(item, (*path, key))]
    return []


def _replaced(value: Any, path: tuple, new: object) -> Any:
    if not path:
        return new
    head, rest = path[0], path[1:]
    if isinstance(value, list):
        return [_replaced(item, rest, new) if at == head else item for at, item in enumerate(value)]
    return {key: _replaced(item, rest, new) if key == head else item for key, item in value.items()}


@pytest.mark.parametrize("name", _payload_cases())
def test_every_16_byte_id_is_a_byte_string_only(name):
    """The engine reads every 16-byte id as a CBOR byte string of exactly 16
    bytes; the same id sent as an array of 16 integers is refused, and so is
    it here."""
    payload_type = PAYLOAD_TYPES[name]
    bin_ = _read_bin(name)
    raw, consumed = from_cbor_prefix(bin_)
    trailer = bin_[consumed:]
    for path in _id_paths(raw):
        id_ = raw
        for step in path:
            id_ = id_[step]
        mutated = to_cbor(_replaced(raw, path, list(id_))) + trailer
        with pytest.raises((CborError, KeyError, TypeError, ValueError, ProtocolError)):
            decode_payload(payload_type, mutated)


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
    assert subject["reference"] == {
        "span": {"start": 0, "end": 5},
        "label": "named",
        "resolution": {"basis": "composer"},
    }
    receipt = view["receipt"]
    assert receipt["schema_generation_id"] == row["schema_generation_id"]
    assert receipt["admit"]["completed"]["outcomes"] == {
        "rows": [{"ordinal": 1, "disposition": {"admitted": assertion_id}}],
        "total": 1,
    }
    empty = decode_payload(
        t.MemoryInspectResponse, _read_bin("resp_memory_inspect_truncated")
    ).to_map()
    assert empty["links"]["truncated"] is True
    assert empty["links"]["total"] == 517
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
        "rejected": {"reason": "malformed_time", "path": "facts[1].time.value", "detail": None}
    }
    assert isinstance(receipt.admit, dict) and "completed" in receipt.admit
    diagnostics = receipt.admit["completed"]["diagnostics"]
    assert encoded_receipt.admit["completed"]["diagnostics"] == {
        **diagnostics.to_map(),
        "returned": 3,
    }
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
    assert time["explanation"]["reference"] == "said_at"


@pytest.mark.parametrize(
    ("stage", "section", "index", "row"),
    [
        ("compose", "outcomes", 1, {"ordinal": 2, "outcome": {"rejected": "malformed_time"}}),
        ("compose", "outcomes", 1, {"ordinal": 2, "outcome": "decoded", "time_path": None}),
        (
            "compose",
            "outcomes",
            1,
            {
                "ordinal": 2,
                "outcome": {"rejected": {"reason": "malformed_time", "path": "facts[00].time"}},
            },
        ),
        ("admit", "diagnostics", 0, {"ordinal": 1, "kind": "declared_role_mismatch"}),
        ("admit", "diagnostics", 1, {"ordinal": 2, "kind": "quote_normalized", "path": None}),
        ("admit", "diagnostics", 1, {"ordinal": 2, "kind": "replaced_value_denied", "path": None}),
    ],
    ids=[
        "old-reason",
        "old-field",
        "invalid-index",
        "missing-path",
        "null-repair-path",
        "null-replaced-value-path",
    ],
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


def test_a_fact_refused_as_a_self_relation_decodes_as_a_dropped_admission() -> None:
    # Ledger "Halvorsen Freight invoiced Halvorsen Freight", both roles citing
    # the first mention: the fact is dropped as a self relation.
    corpus = (CORPUS.parent / "write-receipt-inspect.bin").read_bytes()
    raw = from_cbor(corpus)
    row = raw["assertion_inspect"]["receipt"]["admit"]["completed"]["outcomes"]["rows"][0]
    admitted = to_cbor(row)
    assert corpus.count(admitted) == 1
    row["disposition"] = {"dropped": "self_relation"}
    encoded = corpus.replace(admitted, to_cbor(row))
    inspected = decode_payload(t.MemoryInspectResponse, encoded)
    receipt = inspected.assertion_inspect.receipt
    assert receipt.admit["completed"]["outcomes"].rows[0]["disposition"] == {
        "dropped": "self_relation"
    }
    assert encode_payload(inspected) == encoded


@pytest.mark.parametrize("reason", ["self_reference", "SelfRelation", "", 13])
def test_an_admission_dropped_for_an_unknown_reason_is_refused(reason: object) -> None:
    payload = from_cbor((CORPUS.parent / "write-receipt-inspect.bin").read_bytes())
    outcomes = payload["assertion_inspect"]["receipt"]["admit"]["completed"]["outcomes"]
    outcomes["rows"][0]["disposition"] = {"dropped": reason}
    with pytest.raises(ProtocolError, match="invalid MemoryInspectResponse body"):
        decode_payload(t.MemoryInspectResponse, to_cbor(payload))


def test_a_replaced_value_kept_denied_is_reported_at_the_fact_polarity() -> None:
    payload = from_cbor((CORPUS.parent / "write-receipt-inspect.bin").read_bytes())
    diagnostics = payload["assertion_inspect"]["receipt"]["admit"]["completed"]["diagnostics"]
    reported = {"ordinal": 2, "kind": "replaced_value_denied", "path": "facts[1].polarity"}
    diagnostics["rows"][1] = reported
    inspected = decode_payload(t.MemoryInspectResponse, to_cbor(payload))
    receipt = inspected.assertion_inspect.receipt
    assert receipt.admit["completed"]["diagnostics"].rows[1] == reported


def test_recall_trace_names_every_second_hop_path_it_reached() -> None:
    frame = decode_payload(t.RecallResponseFrame, _read_bin("resp_recall_trace"))
    occurrence = frame.trace.occurrence
    assert (occurrence.admissions, occurrence.reached) == (1, 3)
    hop = occurrence.hop
    assert (hop.reads, hop.hubs_skipped, hop.steps_rejected_by_witness) == (4, 0, 1)
    (path,) = hop.paths
    assert path.r1 == bytes([7] * 16)
    assert path.entity == bytes([8] * 16)
    assert path.r2 is None, "a target reached by mention has no r2"
    assert path.target == path.seed + 1
    assert (path.path_score, path.depth, path.admitted) == (0.25, 2, True)
    assert encode_payload(frame) == _read_bin("resp_recall_trace")


def test_a_denied_claim_is_read_with_negative_polarity() -> None:
    payload = from_cbor(_read_bin("resp_recall_contested"))
    assert [c.polarity for c in decode_payload(t.RecallResponseFrame, to_cbor(payload)).claims] == [
        "positive",
        "positive",
    ]
    payload["claims"][0]["polarity"] = "negative"
    assert decode_payload(t.RecallResponseFrame, to_cbor(payload)).claims[0].polarity == "negative"
    del payload["claims"][0]["polarity"]
    with pytest.raises(ProtocolError):
        decode_payload(t.RecallResponseFrame, to_cbor(payload))


def test_a_compose_refusal_names_an_unsourced_denial() -> None:
    from brain_db_sdk._assertion_receipt import ComposeReason

    assert "unsourced_denial" in get_args(ComposeReason)


def test_a_repeating_time_reads_back_with_its_rule_and_reencodes_byte_for_byte() -> None:
    corpus = (CORPUS.parent / "write-receipt-inspect.bin").read_bytes()
    raw = from_cbor(corpus)
    row = raw["assertion_inspect"]["assertions"]["rows"][0]
    time = row["circumstances"][0]["value"]["time"]
    once_time = to_cbor(time)
    assert corpus.count(once_time) == 1
    time["value"] = None
    time["rule"] = "FREQ=MONTHLY;BYDAY=1MO"
    repeating = corpus.replace(once_time, to_cbor(time))
    inspected = decode_payload(t.MemoryInspectResponse, repeating)
    assert encode_payload(inspected) == repeating
    assert inspected.assertion_inspect is not None
    [filler] = inspected.assertion_inspect.assertions.rows[0].circumstances
    assert filler["value"]["time"]["rule"] == "FREQ=MONTHLY;BYDAY=1MO"
    assert filler["value"]["time"]["value"] is None

    del time["rule"]
    once = decode_payload(t.MemoryInspectResponse, to_cbor(raw))
    assert once.assertion_inspect is not None
    [filler] = once.assertion_inspect.assertions.rows[0].circumstances
    assert "rule" not in filler["value"]["time"]

    time["rule"] = 5
    with pytest.raises((ProtocolError, ValueError, TypeError)):
        decode_payload(t.MemoryInspectResponse, to_cbor(raw))


@pytest.mark.parametrize(
    ("kind", "path"),
    [
        ("time_invalid_recurrence", "facts[1].time.value"),
        ("time_recurring_point", "facts[1].value_time.value"),
    ],
)
def test_recurrence_repairs_require_their_time_path(kind: str, path: str) -> None:
    from brain_db_sdk._assertion_receipt import AdmissionDiagnosticKind, decode_diagnostic_path

    assert kind in get_args(AdmissionDiagnosticKind)
    assert decode_diagnostic_path(kind, path) == path
    with pytest.raises(ValueError, match="invalid compose fact field path"):
        decode_diagnostic_path(kind, None)


def test_a_speech_act_refusal_and_an_ignored_agent_designation_carry_their_paths() -> None:
    from brain_db_sdk._assertion_receipt import (
        AdmissionDiagnosticKind,
        ComposeReason,
        decode_diagnostic_path,
        decode_fact_field_path,
    )

    assert "speech_act" in get_args(ComposeReason)
    assert "agent_designation_ignored" in get_args(AdmissionDiagnosticKind)
    assert "unresolved_reference" not in get_args(AdmissionDiagnosticKind)
    assert decode_fact_field_path("facts[0].speech_act") == "facts[0].speech_act"
    # Chat "I moved to Lisbon" by Velk, `I` labelled speaker and named `Velk`.
    assert decode_diagnostic_path("agent_designation_ignored", "facts[1].roles[0].name") == (
        "facts[1].roles[0].name"
    )
    with pytest.raises(ValueError, match="invalid compose fact field path"):
        decode_diagnostic_path("agent_designation_ignored", None)


def _inspect_receipt_with_compose_path(path: str) -> bytes:
    raw = from_cbor((CORPUS.parent / "write-receipt-inspect.bin").read_bytes())
    compose = raw["assertion_inspect"]["receipt"]["compose"]["completed"]
    compose["outcomes"]["rows"][1]["outcome"]["rejected"]["path"] = path
    return to_cbor(raw)


@pytest.mark.parametrize(
    "path",
    [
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
    ],
)
def test_compose_paths_follow_the_engine_field_grammar(path: str) -> None:
    encoded = _inspect_receipt_with_compose_path(path)
    inspected = decode_payload(t.MemoryInspectResponse, encoded)
    view = inspected.assertion_inspect
    assert view is not None and view.receipt is not None
    compose = view.receipt.compose
    assert isinstance(compose, dict) and "completed" in compose
    assert compose["completed"]["outcomes"].rows[1]["outcome"] == {
        "rejected": {"reason": "malformed_time", "path": path, "detail": None}
    }
    reencoded = encode_payload(inspected)
    assert from_cbor(reencoded) == from_cbor(encoded)
    assert decode_payload(t.MemoryInspectResponse, reencoded) == inspected


@pytest.mark.parametrize(
    "path",
    [
        "facts[512].holding",
        "facts[00].holding",
        "facts[0].holding.kind",
        "facts[0].value_time.anchor",
        "facts[0].roles[02].holder",
        "facts[0].roles[65536].quantity",
        "facts[0].roles.quantity",
        "facts[0].circumstances[0].holder",
        "facts[0].predicate[0].text",
        "facts[0].holding\n",
        "facts[０].holding",  # noqa: RUF001
    ],
)
def test_compose_paths_refuse_invalid_locations_in_inspect_receipts(path: str) -> None:
    with pytest.raises(ProtocolError, match="invalid MemoryInspectResponse body") as error:
        decode_payload(t.MemoryInspectResponse, _inspect_receipt_with_compose_path(path))
    assert str(error.value.__cause__) == "invalid compose fact field path"


def test_a_declared_utterance_round_trips_and_an_undeclared_one_is_omitted() -> None:
    declared = t.SourceContext(
        creator="HR",
        lang="en",
        source_kind="document",
        creator_kind="service",
        participants=["HR", "Li"],
        audience_group="employees",
        on_behalf_of="Acme board",
        organization="Acme",
    )
    m = declared.to_map()
    assert list(m)[-6:] == [
        "source_kind",
        "creator_kind",
        "participants",
        "audience_group",
        "on_behalf_of",
        "organization",
    ]
    assert t.SourceContext.from_map(from_cbor(to_cbor(m))) == declared
    undeclared = t.SourceContext().to_map()
    for key in ("source_kind", "creator_kind", "participants", "audience_group"):
        assert key not in undeclared


def test_a_source_context_refuses_a_65th_participant_and_an_unknown_kind() -> None:
    base = t.SourceContext().to_map()
    names = [f"p{i}" for i in range(t.MAX_PARTICIPANTS + 1)]
    assert t.SourceContext.from_map({**base, "participants": names[:-1]}).participants == names[:-1]
    refusals = (
        ({"participants": names}, f"expected at most {t.MAX_PARTICIPANTS} participants"),
        ({"source_kind": "diary"}, "unknown wire discriminant 'diary'"),
        ({"creator_kind": "robot"}, "unknown wire discriminant 'robot'"),
    )
    for extra, message in refusals:
        with pytest.raises(ValueError, match=message):
            t.SourceContext.from_map({**base, **extra})


def test_a_recall_premise_decodes_by_entity_id() -> None:
    payload = from_cbor(_read_bin("resp_recall_contested"))
    payload["premise"] = {
        "state": 2,
        "asked": [bytes([0x11] * 16)],
        "found": [bytes([0x22] * 16)],
        "contradiction": 1,
        "claims": [],
        "memories": [],
    }
    frame = decode_payload(t.RecallResponseFrame, to_cbor(payload))
    assert frame.premise == t.PremiseWire(
        t.PremiseStateWire.CONTRADICTED,
        [bytes([0x11] * 16)],
        [bytes([0x22] * 16)],
        t.PremiseContradictionWire.OTHER_SUBJECT,
        None,
        [],
        [],
    )
    assert decode_payload(t.RecallResponseFrame, _read_bin("resp_recall_contested")).premise is None


def test_a_contested_premise_is_state_four_and_its_hits_carry_bit_four() -> None:
    payload = from_cbor(_read_bin("resp_recall_contested"))
    payload["premise"] = {
        "state": 4,
        "asked": [bytes([0x11] * 16)],
        "found": [bytes([0x11] * 16)],
        "claims": [],
        "memories": [],
    }
    frame = decode_payload(t.RecallResponseFrame, to_cbor(payload))
    assert frame.premise is not None
    assert frame.premise.state == t.PremiseStateWire.CONTESTED
    assert (t.RecallHitFlags.STALE, t.RecallHitFlags.CONTESTED) == (0x08, 0x10)


def _premise_frame(premise: dict[str, Any]) -> t.PremiseWire:
    payload = from_cbor(_read_bin("resp_recall_contested"))
    payload["premise"] = premise
    encoded = to_cbor(payload)
    frame = decode_payload(t.RecallResponseFrame, encoded)
    assert frame.premise is not None
    assert decode_payload(t.RecallResponseFrame, encode_payload(frame)) == frame
    return frame.premise


def test_an_unknown_premise_names_why_and_the_memories_it_read_and_is_not_no_evidence() -> None:
    premise = _premise_frame(
        {
            "state": 5,
            "asked": [bytes([0x11] * 16)],
            "found": [],
            "unknown": 1,
            "claims": [],
            "memories": [
                {"memory": 2**100 + 7, "extraction": 1, "unresolved": 2},
                {"memory": 9, "extraction": 2, "unresolved": 0},
            ],
        }
    )
    assert premise.state == t.PremiseStateWire.UNKNOWN == 5
    assert premise.state not in (t.PremiseStateWire.NO_EVIDENCE, t.PremiseStateWire.CONTRADICTED)
    assert premise.unknown == t.PremiseUnknownWire.UNRESOLVED
    assert premise.contradiction is None
    assert premise.claims == []
    assert premise.memories == [
        t.PremiseMemoryWire(2**100 + 7, t.PremiseExtractionWire.SETTLED, 2),
        t.PremiseMemoryWire(9, t.PremiseExtractionWire.PENDING, 0),
    ]
    assert "contradiction" not in premise.to_map()


def test_a_premise_contradicted_by_another_value_cites_claims_with_how_each_subject_was_decided() -> (
    None
):
    maria = bytes([0x11] * 16)
    premise = _premise_frame(
        {
            "state": 2,
            "asked": [maria],
            "found": [],
            "contradiction": 2,
            "claims": [
                {
                    "statement": bytes([0x31] * 16),
                    "memory": 41,
                    "subject": maria,
                    "basis": {"basis": "declared", "agent": "creator"},
                },
                {
                    "statement": bytes([0x32] * 16),
                    "memory": 42,
                    "subject": maria,
                    "basis": {"basis": "composer", "label": "pro_form"},
                },
                {
                    "statement": bytes([0x33] * 16),
                    "memory": 43,
                    "subject": maria,
                    "basis": {"basis": "composer", "label": None},
                },
                {
                    "statement": bytes([0x34] * 16),
                    "memory": 44,
                    "subject": maria,
                    "basis": {"basis": "unrecorded"},
                },
            ],
            "memories": [{"memory": 41, "extraction": 1, "unresolved": 0}],
        }
    )
    assert premise.state == t.PremiseStateWire.CONTRADICTED
    assert premise.contradiction == t.PremiseContradictionWire.VALUE
    assert premise.unknown is None
    assert [claim.basis for claim in premise.claims] == [
        {"basis": "declared", "agent": "creator"},
        {"basis": "composer", "label": "pro_form"},
        {"basis": "composer", "label": None},
        {"basis": "unrecorded"},
    ]
    assert [(claim.memory, claim.subject) for claim in premise.claims] == [
        (41, maria),
        (42, maria),
        (43, maria),
        (44, maria),
    ]
    assert "unknown" not in premise.to_map()


@pytest.mark.parametrize(
    ("mutate", "refusal"),
    [
        (lambda p: p.update(state=6), "PremiseStateWire"),
        (lambda p: p.update(unknown=6), "PremiseUnknownWire"),
        (lambda p: p.update(contradiction=4), "PremiseContradictionWire"),
        (lambda p: p["memories"][0].update(extraction=5), "PremiseExtractionWire"),
        (lambda p: p["claims"][0].update(basis={"basis": "inferred"}), "premise basis"),
        (lambda p: p["claims"][0]["basis"].update(label="pronoun"), "unknown variant"),
        (lambda p: p.pop("memories"), "memories"),
        (lambda p: p.update(reason=1), "unknown field"),
    ],
)
def test_a_premise_refuses_an_unknown_discriminant_basis_or_field(
    mutate: Callable[[dict[str, Any]], object], refusal: str
) -> None:
    premise: dict[str, Any] = {
        "state": 2,
        "asked": [],
        "found": [],
        "contradiction": 3,
        "claims": [
            {
                "statement": bytes(16),
                "memory": 1,
                "subject": bytes(16),
                "basis": {"basis": "composer", "label": "named"},
            }
        ],
        "memories": [{"memory": 1, "extraction": 3, "unresolved": 0}],
    }
    mutate(premise)
    payload = from_cbor(_read_bin("resp_recall_contested"))
    payload["premise"] = premise
    with pytest.raises(ProtocolError) as refused:
        decode_payload(t.RecallResponseFrame, to_cbor(payload))
    assert refusal in repr(refused.value.__cause__)


def _inspect_with_subject_reference(reference: object) -> dict[str, Any]:
    raw = from_cbor(_read_bin("resp_memory_inspect"))
    (row,) = raw["assertion_inspect"]["assertions"]["rows"]
    row["roles"][0]["reference"] = reference
    encoded = to_cbor(raw)
    inspected = decode_payload(t.MemoryInspectResponse, encoded)
    assert decode_payload(t.MemoryInspectResponse, encode_payload(inspected)) == inspected
    view = inspected.assertion_inspect
    assert view is not None
    (decoded_row,) = view.assertions.rows
    (subject,) = decoded_row.roles
    return cast("dict[str, Any]", subject)


@pytest.mark.parametrize(
    "reference",
    [
        None,
        {
            "span": {"start": 0, "end": 1},
            "label": "speaker",
            "resolution": {"basis": "declared", "agent": "segment_creator"},
        },
        {
            "span": None,
            "label": "speaker_group",
            "resolution": {"basis": "declared", "agent": "audience_group"},
        },
        {
            "span": {"start": 0, "end": 3},
            "label": "named",
            "resolution": {"basis": "identity", "rule": "short_form"},
        },
        {
            "span": {"start": 0, "end": 2},
            "label": "pro_form",
            "resolution": {"basis": "generic"},
        },
    ],
)
def test_an_inspected_filler_carries_how_its_referent_was_decided(reference: object) -> None:
    subject = _inspect_with_subject_reference(reference)
    assert subject["reference"] == reference
    keys = list(subject)
    assert keys[keys.index("schema_role") + 1] == "reference"


@pytest.mark.parametrize(
    ("reference", "refusal"),
    [
        ({"span": None, "label": "pronoun", "resolution": {"basis": "composer"}}, "pronoun"),
        ({"span": None, "label": "named", "resolution": {"basis": "guessed"}}, "guessed"),
        (
            {"span": None, "label": "named", "resolution": {"basis": "composer", "agent": "x"}},
            "unknown field",
        ),
        (
            {"span": None, "label": "named", "resolution": {"basis": "composer"}, "x": 1},
            "unknown field",
        ),
    ],
)
def test_an_inspected_filler_refuses_an_unknown_reference_shape(
    reference: object, refusal: str
) -> None:
    raw = from_cbor(_read_bin("resp_memory_inspect"))
    raw["assertion_inspect"]["assertions"]["rows"][0]["roles"][0]["reference"] = reference
    with pytest.raises(ProtocolError) as refused:
        decode_payload(t.MemoryInspectResponse, to_cbor(raw))
    assert refusal in repr(refused.value.__cause__)


def test_an_inspected_question_reads_back_with_the_asked_modality() -> None:
    raw = from_cbor(_read_bin("resp_memory_inspect"))
    raw["assertion_inspect"]["assertions"]["rows"][0]["modality"] = "asked"
    encoded = to_cbor(raw)
    inspected = decode_payload(t.MemoryInspectResponse, encoded)
    assert inspected.assertion_inspect is not None
    assert inspected.assertion_inspect.assertions.rows[0].modality == "asked"
    assert decode_payload(t.MemoryInspectResponse, encode_payload(inspected)) == inspected


def test_a_recall_hit_and_its_turns_carry_their_attachments_in_order() -> None:
    payload = from_cbor(_read_bin("resp_recall"))
    hit = payload["memories"][0]
    hit["attachments"] = [
        {"text": "a red kite over the beach", "media_type": "image/jpeg"},
        {"text": "ticket stub", "media_type": "image/png"},
    ]
    hit["exchange"][0]["attachments"] = [{"text": "the agenda", "media_type": "application/pdf"}]
    frame = decode_payload(t.RecallResponseFrame, to_cbor(payload))
    decoded = frame.memories[0]
    assert [(a.text, a.media_type) for a in decoded.attachments] == [
        ("a red kite over the beach", "image/jpeg"),
        ("ticket stub", "image/png"),
    ]
    before, matched = decoded.exchange
    assert [(a.text, a.media_type) for a in before.attachments] == [
        ("the agenda", "application/pdf")
    ]
    assert matched.attachments == []
    assert frame.to_map()["memories"][0]["attachments"] == hit["attachments"]


def test_a_recall_hit_without_attachments_omits_the_key() -> None:
    frame = decode_payload(t.RecallResponseFrame, _read_bin("resp_recall"))
    hit = frame.memories[0]
    assert hit.attachments == []
    assert all(turn.attachments == [] for turn in hit.exchange)
    encoded = frame.to_map()["memories"][0]
    assert "attachments" not in encoded
    assert all("attachments" not in turn for turn in encoded["exchange"])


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
            "quiescent": True,
            "embedding_pending": 0,
            "extraction_pending": 0,
            "entity_resolution_pending": 0,
            "statement_indexing_pending": 0,
            "lexical_publication_pending": 0,
            "statement_vectors_queued": 0,
            "statement_vectors_in_flight": 0,
            "links_pending": 0,
            "auto_edges_pending": 0,
            "temporal_edges_pending": 0,
            "consolidation_pending": 0,
            "failed_writes": 0,
            "open_references": 0,
            "ambiguous_references": 0,
            "unkeyed_references": 0,
            "refused_facts": 0,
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
            "processing_lag": 0,
            "processing_lag_budget": 1_024,
        }
    )
    status = decode_payload(t.SpaceStatusResponse, wire)
    assert status.settled is True
    assert status.quiescent is True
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


def test_request_envelope_preserves_deadline():
    from brain_db_sdk.wire.cbor import CborError
    from brain_db_sdk.wire.envelope import CallOptions, decode_request, encode_request
    from brain_db_sdk.wire.opcode import Opcode

    body = b"\xa0"
    for fields in ({}, {"timeout_ms": None}, *({"timeout_ms": n} for n in (1500, 1, 2**32 - 1))):
        options, remaining = decode_request(to_cbor(fields) + body)
        expected = fields.get("timeout_ms")
        assert remaining == body
        assert options.timeout_ms == expected
        canonical = {} if expected is None else fields
        assert encode_request(Opcode.RECALL_REQ, remaining, options) == to_cbor(canonical) + body

    assert encode_request(Opcode.RECALL_REQ, body, CallOptions()) == to_cbor({}) + body
    assert encode_request(Opcode.RECALL_REQ, body, CallOptions(timeout_ms=1500)) == (
        to_cbor({"timeout_ms": 1500}) + body
    )
    for invalid in (0, 2**32, -1, 1.5, True, "1500"):
        with pytest.raises(CborError, match="timeout_ms"):
            decode_request(to_cbor({"timeout_ms": invalid}) + body)
        with pytest.raises(CborError, match="timeout_ms"):
            encode_request(Opcode.RECALL_REQ, body, CallOptions(timeout_ms=invalid))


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
        with pytest.raises(ProtocolError, match="invalid RecallRequest body") as error:
            decode_payload(t.RecallRequest, raw)
        cause = error.value.__cause__
        assert isinstance(cause, TypeError) and "CBOR byte string" in str(cause)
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


@pytest.mark.parametrize(
    ("code", "number", "category"),
    [
        (t.ErrorCode.INSPECT_ROW_TOO_LARGE, 0x0043, t.ErrorCategory.VALIDATION),
        (t.ErrorCode.INVALID_INSPECT_CURSOR, 0x004F, t.ErrorCategory.VALIDATION),
        (t.ErrorCode.STALE_INSPECT_CURSOR, 0x0067, t.ErrorCategory.CONFLICT),
    ],
)
def test_inspect_error_keeps_its_code_and_field(code, number, category) -> None:
    from brain_db_sdk.errors import ServerError

    assert code == number
    error = t.ErrorResponse(
        code, category, "inspect refused", t.ErrorDetails("cursors.assertions", None, None), None
    )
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
        receipt = replace(
            view.receipt,
            compose={
                "completed": {
                    "used": used,
                    "unused": t.InspectPage([], 0),
                    "outcomes": t.InspectPage([], 0),
                    "opened": {"rows": [], "total": 0, "returned": 0},
                }
            },
        )
        yield SimpleNamespace(
            value=replace(
                initial,
                assertion_inspect=replace(
                    view,
                    assertions=t.InspectPage([row], 3, next_cursor),
                    receipt=receipt,
                ),
            )
        )


def test_read_all_keeps_assertions_and_receipts_separate_as_they_finish() -> None:
    from unittest.mock import Mock

    from brain_db_sdk import BrainClient

    sequence = list(_inspect_page_sequence())
    memory_id = sequence[0].value.memory_id
    client = Mock()
    client.memory_inspect.side_effect = sequence
    read = BrainClient.memory_inspect_all(
        client,
        t.MemoryInspectRequest(memory_id, limit=1),
        collections=("assertions", "compose_used"),
    )
    assert len(read.rows["assertions"]) == 3
    assert read.rows["compose_used"] == [0, 1]
    requests = [call.args[0] for call in client.memory_inspect.call_args_list]
    assert all(request.trace and request.limit == 1 for request in requests)
    assert [request.cursors for request in requests] == [
        None,
        {"assertions": bytes(52), "compose_used": b"r" * 52},
        {"assertions": b"\x01" * 52},
    ]


@pytest.mark.asyncio
async def test_async_read_all_refuses_a_repeated_cursor_without_requesting_more() -> None:
    from unittest.mock import AsyncMock, Mock

    from brain_db_sdk.aio import AsyncBrainClient

    first, repeated, _ = _inspect_page_sequence(repeat=True)
    client = Mock(memory_inspect=AsyncMock(side_effect=[first, repeated]))
    with pytest.raises(ProtocolError, match="no progress"):
        await AsyncBrainClient.memory_inspect_all(
            client, t.MemoryInspectRequest(first.value.memory_id)
        )
    assert client.memory_inspect.await_count == 2


@pytest.mark.parametrize(
    "name",
    [
        "req_memory_list",
        "resp_memory_list",
        "req_memory_get",
        "resp_memory_get",
        "req_memory_inspect",
        "resp_memory_inspect",
        "resp_memory_inspect_truncated",
        "req_memory_similar",
        "resp_memory_similar",
        "req_session_get",
        "resp_session_get",
        "req_recall",
        "req_recall_act_as",
        "resp_recall",
        "resp_recall_trace",
        "resp_recall_contested",
        "resp_recall_empty",
        "req_space_state",
        "resp_space_state",
        "resp_space_state_bytes",
    ],
)
def test_memories_read_wire_corpus(name):
    _assert_payload_round_trip(name)


def test_memories_read_wire_partial_page(monkeypatch):
    body = to_cbor(
        {
            "items": [],
            "next_cursor": [1, 255],
            "total": {"exactness": "unknown"},
            "scanned_through": 37,
        }
    )
    request = t.MemoryListRequest(t.MemoryListSort.CREATED, t.MemoryListDir.DESC, 2, b"", [])

    def read(_client, req_op, resp_op, payload_type, payload, _options):
        assert req_op == Opcode.MEMORY_LIST_REQ
        assert resp_op == Opcode.MEMORY_LIST_RESP
        assert payload is request
        receipt = Receipt(int(req_op), 1, False, {}, 0, ReceiptOutcome("ok"))
        return ResponseEnvelope(1, receipt).answer(decode_payload(payload_type, body))

    monkeypatch.setattr(BrainClient, "_unary", read)
    page = BrainClient.__new__(BrainClient).memory_list(request).value
    assert page.items == []
    assert page.next_cursor == b"\x01\xff"
    assert page.total.exactness == "unknown"
    assert page.scanned_through == 37
    assert encode_payload(page) == body


@pytest.mark.parametrize(
    ("payload_type", "body"),
    [
        (t.MemoryListRequest, {"sort": 3, "dir": 1, "limit": 2, "cursor": [], "kinds": []}),
        (
            t.MemoryListResponseFrame,
            {"items": [], "next_cursor": [], "total": {"exactness": "exact"}},
        ),
        (
            t.MemoryListResponseFrame,
            {"items": [], "next_cursor": [], "total": {"exactness": "invalid"}},
        ),
        (t.MemoryGetRequest, {}),
        (t.SessionGetRequest, {}),
        (t.MemorySimilarResponse, {"items": []}),
    ],
)
def test_memories_read_wire_invalid(payload_type, body):
    with pytest.raises(ProtocolError, match=f"invalid {payload_type.__name__} body"):
        decode_payload(payload_type, to_cbor(body))


def test_memories_read_wire_skipped():
    obligation = {"stage": int(t.LifecycleStage.EXTRACTION), "item": bytes(16), "token": 7}
    body = {
        "cursor": {"generation": bytes(16), "position": 9},
        "write_lsn": 7,
        "member": 0,
        "attempt": 1,
        "state": {"state": "skipped", "obligation": obligation},
    }
    event = t.LifecycleEvent.from_map(body)
    assert event.state.obligation == t.LifecycleObligation.from_map(obligation)
    assert to_cbor(event.to_map()) == to_cbor(body)
    with pytest.raises(ProtocolError, match="invalid LifecycleEvent body"):
        decode_payload(t.LifecycleEvent, to_cbor({**body, "state": {"state": "skipped"}}))


def test_memories_read_wire_recall_builder():
    entity = bytes(range(16))
    request = (
        RecallBuilder("cue")
        .kinds([t.MemoryKind.EPISODIC])
        .speaker("Ada")
        .entity(entity)
        .state(t.MemoryLifecycleState.FORGOTTEN)
        .build()
    )
    body = encode_payload(request)
    decoded = decode_payload(t.RecallRequest, body)
    assert decoded.kinds == [t.MemoryKind.EPISODIC]
    assert decoded.speaker == "Ada"
    assert decoded.entity == entity
    assert decoded.state is t.MemoryLifecycleState.FORGOTTEN
    assert encode_payload(decoded) == body


def test_a_recall_said_at_window_carries_only_the_bounds_it_names() -> None:
    plain = RecallBuilder("museum").build()
    assert "time_window" not in plain.to_map()

    ranged = (
        RecallBuilder("museum").time_window(t.RecallTimeWindow.range(-1, (1 << 63) - 1)).build()
    )
    assert ranged.to_map()["time_window"] == {
        "from_unix_nanos": -1,
        "until_unix_nanos": (1 << 63) - 1,
    }
    body = encode_payload(ranged)
    assert decode_payload(t.RecallRequest, body) == ranged

    referenced = (
        RecallBuilder("museum").time_window(t.RecallTimeWindow.reference(-(1 << 63))).build()
    )
    assert referenced.to_map()["time_window"] == {"reference_unix_nanos": -(1 << 63)}
    assert decode_payload(t.RecallRequest, encode_payload(referenced)) == referenced


def test_a_recall_said_at_window_refuses_an_unknown_key_or_an_out_of_range_bound() -> None:
    with pytest.raises(ValueError, match="unknown field"):
        t.RecallTimeWindow.from_map({"at": 1})
    with pytest.raises(ValueError, match="signed 64-bit"):
        t.RecallTimeWindow.from_map({"from_unix_nanos": 1 << 63})
    with pytest.raises(ValueError, match="signed 64-bit"):
        t.RecallTimeWindow.range(until_unix_nanos=1 << 63).to_map()


@pytest.mark.parametrize("bound", ["exact", "approximate", "at_least", "at_most"])
def test_a_quantity_names_how_its_amount_bounds_the_value(bound) -> None:
    quantity = {
        "value": {"value": "3"},
        "unit": {"text": "doses", "code": None},
        "property": "count",
        "of": None,
        "bound": bound,
        "subset_of": None,
        "inferred": False,
        "derived": False,
        "spans": {"value": None, "unit": None, "of": None},
    }
    assert t._decode_quantity(quantity)["bound"] == bound
    with pytest.raises(ValueError, match="unknown"):
        t._decode_quantity({**quantity, "bound": "roughly"})
    with pytest.raises(ValueError, match="unknown field"):
        t._decode_quantity({**quantity, "approximate": False})


def test_a_fact_quoted_from_a_shared_source_is_attributed_shared() -> None:
    attribution = t._decode_assertion_attribution(
        {"agent": "creator", "basis": "shared", "span": None}
    )
    assert attribution["basis"] == "shared"


def _lifecycle_round_trip(payload_type, body):
    encoded = to_cbor(body)
    payload = payload_type.from_map(body)
    assert payload.to_map() == body
    assert decode_payload(payload_type, encoded) == payload
    assert encode_payload(payload) == encoded
    return payload


def test_memories_lifecycle_wire():
    memory_id = (7 << 96) | (5 << 48) | (1 << 16)
    replacement = memory_id + (1 << 48)
    ident = bytes(range(16))
    act_as = {"namespace": "example", "space": "notes"}
    request = {"memory_id": memory_id}
    memory = {
        "memory_id": memory_id,
        "space_id": ident,
        "session_id": 1,
        "session_ordinal": None,
        "speaker": None,
        "text": "Clouds scatter light",
        "kind": 0,
        "lifecycle": {"state": "current"},
        "ingested_at": 20,
        "salience_now": round_f32(0.5),
        "salience_initial": round_f32(0.5),
        "counts": {
            "state": "exact",
            "value": {
                "statements": 0,
                "entities": 0,
                "people": 2,
                "relations": 0,
                "links_in": 0,
                "links_out": 0,
            },
        },
        "pipeline": {"state": "settled"},
    }
    source = {"client_request_id": "write-1", "key_id": ident}
    sourced_memory = {**memory, "source": source}
    _lifecycle_round_trip(t.MemorySourceWire, {})
    _lifecycle_round_trip(t.MemoryListItem, memory)
    row = _lifecycle_round_trip(t.MemoryListItem, sourced_memory)
    assert row.counts.value.people == 2
    assert row.source == t.MemorySourceWire("write-1", ident)
    assert "key_id" not in repr(row.source)

    _lifecycle_round_trip(t.MemoryHistoryRequest, {**request, "limit": 50})
    _lifecycle_round_trip(
        t.MemoryHistoryRequest, {**request, "limit": 3, "cursor": [0, 255], "act_as": act_as}
    )
    history_entry = {
        "at": 34,
        "change": "superseded",
        "object_id": ident,
        "by_memory": replacement,
        "actor": ident,
    }
    page = _lifecycle_round_trip(
        t.MemoryHistoryResponse,
        {"items": [history_entry], "next_cursor": [42], "truncated_before": 8},
    )
    assert page.items[0].change is t.MemoryHistoryKind.SUPERSEDED
    _lifecycle_round_trip(t.MemoryHistoryResponse, {"items": [{"at": 20, "change": "stored"}]})
    assert t.MemoryHistoryRequest.from_map(request).limit == 50

    _lifecycle_round_trip(t.MemoryRelatedRequest, {**request, "limit": 5})
    _lifecycle_round_trip(
        t.MemoryRelatedRequest,
        {**request, "limit": 1, "group": "shared_entity", "cursor": [42]},
    )
    related = _lifecycle_round_trip(
        t.MemoryRelatedResponse,
        {
            "groups": [
                {
                    "group": "shared_entity",
                    "count": 2,
                    "count_exact": True,
                    "items": [{"memory": sourced_memory, "via": [ident, ident]}],
                    "next_cursor": [42],
                },
                {
                    "group": "same_exchange",
                    "count": 1,
                    "count_exact": False,
                    "items": [{"memory": memory}],
                },
            ]
        },
    )
    assert related.groups[0].group is t.MemoryRelatedGroupKind.SHARED_ENTITY
    assert t.MemoryRelatedRequest.from_map(request).limit == 5
    with pytest.raises(ValueError, match="cursor requires a related group"):
        t.MemoryRelatedRequest(memory_id, cursor=b"\x2a")
    with pytest.raises(ValueError, match="cursor requires a related group"):
        t.MemoryRelatedRequest.from_map({**request, "cursor": [42]})

    _lifecycle_round_trip(
        t.MemorySupersedeRequest,
        {
            **request,
            "text": "Clouds scatter sunlight",
            "session_id": 1,
            "act_as": act_as,
        },
    )
    _lifecycle_round_trip(
        t.MemorySupersedeResponse,
        {"memory_id": replacement, "superseded_id": memory_id, "lsn": 11, "pending_stages": [2]},
    )
    _lifecycle_round_trip(t.RestoreRequest, request)
    _lifecycle_round_trip(t.ReextractRequest, {**request, "act_as": act_as})
    for outcome in t.RestoreOutcome:
        restored = _lifecycle_round_trip(t.RestoreResponse, {**request, "outcome": outcome.value})
        assert restored.outcome is outcome
    for outcome in t.ReextractOutcome:
        reextracted = _lifecycle_round_trip(
            t.ReextractResponse, {**request, "outcome": outcome.value, "write_lsn": 12}
        )
        assert reextracted.outcome is outcome
    for deadline in (100, None):
        _lifecycle_round_trip(
            t.ForgetResponse,
            {
                **request,
                "was_already_forgotten": False,
                "edges_removed": 0,
                "restore_until": deadline,
            },
        )

    for payload_type, bad_body in (
        (t.MemoryHistoryResponse, {"items": [{**history_entry, "change": "future"}]}),
        (t.MemoryRelatedRequest, {**request, "group": "future"}),
        (t.RestoreResponse, {**request, "outcome": "future"}),
        (t.ReextractResponse, {**request, "outcome": "future", "write_lsn": 12}),
    ):
        with pytest.raises(ValueError, match="future"):
            decode_payload(payload_type, to_cbor(bad_body))


def test_memories_lifecycle_wire_events():
    memory_id = (7 << 96) | (5 << 48) | (1 << 16)
    replacement = memory_id + (1 << 48)
    cursor = {"generation": bytes(16), "position": 9}
    lifecycle_tail = {
        "write_lsn": 7,
        "member": 0,
        "attempt": 1,
        "state": {"state": "history_changed", "ordinal": 0},
    }
    lifecycle = {"cursor": cursor, "memory_id": memory_id, **lifecycle_tail}
    unknown_memory = {"cursor": cursor, **lifecycle_tail}
    superseded = {"cursor": cursor, "memory_id": memory_id, "superseded_by": replacement}
    restored = {"cursor": cursor, "memory_id": memory_id}
    lagged = {"cursor": cursor, "first_missed": 8, "last_missed": 9}
    for payload_type, body in (
        (t.LifecycleEvent, lifecycle),
        (t.LifecycleEvent, unknown_memory),
        (t.SupersededEvent, superseded),
        (t.RestoredEvent, restored),
        (t.LaggedEvent, lagged),
    ):
        _lifecycle_round_trip(payload_type, body)

    envelope_fields = {
        "session_id": 0,
        "text": "",
        "kind": 0,
        "salience": round_f32(0.0),
        "timestamp_unix_nanos": 0,
        "lsn": 0,
        "graph_payload": None,
        "edge_payload": None,
    }
    for event_type, tag, data in (
        (34, "lifecycle", lifecycle),
        (34, "lifecycle", unknown_memory),
        (35, "lagged", lagged),
        (36, "superseded", superseded),
        (37, "restored", restored),
    ):
        body: dict[str, object] = {"event_type": event_type}
        if "memory_id" in data:
            body["memory_id"] = data["memory_id"]
        body.update(envelope_fields)
        body["journal"] = {"type": tag, "data": data}
        _lifecycle_round_trip(t.SubscriptionEvent, body)

    with pytest.raises(ProtocolError, match="invalid SubscriptionEvent body") as refusal:
        decode_payload(t.SubscriptionEvent, to_cbor({"event_type": 255, **envelope_fields}))
    assert isinstance(refusal.value.__cause__, ValueError)
    bad_journal = {"event_type": 37, **envelope_fields, "journal": {"type": "future", "data": {}}}
    with pytest.raises(ProtocolError, match="invalid SubscriptionEvent body") as refusal:
        decode_payload(t.SubscriptionEvent, to_cbor(bad_journal))
    assert isinstance(refusal.value.__cause__, ValueError)


@pytest.mark.parametrize("reason", list(t.MemoryLifecycleReason))
def test_memories_lifecycle_wire_error(monkeypatch, reason):
    name = f"resp_error_lifecycle_{reason.value}"
    body = _read_bin(name)
    response = decode_payload(t.ErrorResponse, body)
    assert response.code == t.ErrorCode.TRANSACTION_CONFLICT
    assert response.category == t.ErrorCategory.CONFLICT
    assert response.message == "memory lifecycle conflict"
    assert response.retry_after_ms is None
    assert response.details is not None
    assert response.details.lifecycle_reason is reason
    assert encode_payload(response) == body

    error = response.to_map()
    malformed = {**error, "details": {**error["details"], "lifecycle_reason": "future"}}
    with pytest.raises(ValueError, match="future"):
        decode_payload(t.ErrorResponse, to_cbor(malformed))

    raw = (CORPUS / f"{name}.bin").read_bytes()
    frame, rest = decode_frame(encode_frame(Opcode.ERROR, 1, FLAG_EOS, raw))
    assert rest == b""
    conn = MuxConnection.__new__(MuxConnection)
    conn._retry = RetryPolicy()
    writes = []
    monkeypatch.setattr(conn, "_take_stream_id", lambda: 1)
    monkeypatch.setattr(conn, "_register", lambda _stream_id: None)
    monkeypatch.setattr(conn, "_write", lambda op, _stream_id, _payload: writes.append(op))
    monkeypatch.setattr(conn, "_next", lambda _queue, _timeout: frame)
    monkeypatch.setattr(conn, "_deregister", lambda _stream_id: None)
    client = BrainClient.__new__(BrainClient)
    client._conn = conn

    with pytest.raises(ServerError) as refusal:
        client.restore(t.RestoreRequest((7 << 96) | (5 << 48) | (1 << 16)))
    assert writes == [0x0038]
    assert refusal.value.response == response


def test_statement_and_relation_reads_carry_endpoint_captions() -> None:
    statement = decode_payload(t.StatementGetResponse, _read_bin("resp_statement_get")).statement
    assert statement.subject_caption == t.EntityCaptionWire(None, None)
    assert statement.object_caption == t.EntityCaptionWire(None, None)
    relation = decode_payload(t.RelationGetResponse, _read_bin("resp_relation_get")).relation
    assert (relation.from_caption, relation.to_caption) == (t.EntityCaptionWire(),) * 2

    named = statement.to_map() | {
        "subject_caption": {"name": "Ada Lovelace", "kind": "person"},
        "object_caption": {"name": "London", "kind": None},
    }
    view = t.StatementView.from_map(from_cbor(to_cbor(named)))
    assert view.subject_caption == t.EntityCaptionWire("Ada Lovelace", "person")
    assert view.object_caption == t.EntityCaptionWire("London", None)
    assert t.StatementView.from_map(from_cbor(to_cbor(view.to_map()))) == view

    edge = relation.to_map() | {"from_caption": {"name": "Ada Lovelace", "kind": "person"}}
    back = t.RelationView.from_map(from_cbor(to_cbor(edge)))
    assert back.from_caption.name == "Ada Lovelace" and back.to_caption.name is None
    with pytest.raises(ValueError, match="unknown field"):
        t.EntityCaptionWire.from_map({"name": None, "kind": None, "label": "x"})


def test_entity_resolve_round_trips_the_resolution_and_audit_fields() -> None:
    raw = _read_bin("resp_entity_resolve")
    resolved = decode_payload(t.EntityResolveResponse, raw)
    assert (resolved.outcome, resolved.tier) == (t.ResolutionOutcome.RESOLVED, 2)
    assert resolved.confidence == pytest.approx(0.95)
    assert (resolved.resolved_entity, resolved.candidate_ids) == (b"\x44" * 16, [])
    assert resolved.audit_id == bytes(16)
    assert encode_payload(resolved) == raw


def test_relation_evidence_sources_name_memories_by_packed_u128_id() -> None:
    frame = decode_payload(t.RelationListFromResponseFrame, _read_bin("resp_relation_list"))
    ids = [s.memory_id for item in frame.items for s in item.identity.evidence.sources]
    assert 554_597_137_599_862_185_103_829_696_512 in ids
    assert all(type(memory_id) is int for memory_id in ids)
    with pytest.raises(ValueError, match="memory_id"):
        t.RelationSource.from_map({"memory_id": b"\x44" * 16})


def test_event_count_witnesses_keep_full_width_u128_memory_ids() -> None:
    raw = bytes.fromhex(_MULTIHOP_VECTORS["resp_event_count_18446744073709551615"])
    frame = decode_payload(t.RecallResponseFrame, raw)
    assert frame.event_result is not None
    witnesses = frame.event_result["witnesses"]
    assert any(witness.memory_id >= 1 << 64 for witness in witnesses)
    assert encode_payload(frame) == raw
    with pytest.raises(ValueError, match="memory_id"):
        t.EventWitness.from_map({"memory_id": b"\x01" * 16, "span": {"start": 0, "end": 1}})


def test_local_recall_wire_preserves_sparse_and_checked_selectors() -> None:
    request = RecallBuilder("scope membership").build()
    raw = encode_payload(request)
    assert "want" not in from_cbor(raw)
    assert decode_payload(t.RecallRequest, raw).want is None

    selected = RecallBuilder("scope membership").want(t.WantWire.CHECKED_COUNT).build()
    raw_selected = encode_payload(selected)
    assert from_cbor(raw_selected)["want"] == 6
    assert decode_payload(t.RecallRequest, raw_selected).want == t.WantWire.CHECKED_COUNT

    with pytest.raises(ProtocolError, match="invalid RecallRequest body") as removed:
        decode_payload(t.RecallRequest, to_cbor(from_cbor(raw) | {"want": 7}))
    assert "unknown WantWire discriminant: 7" in str(removed.value.__cause__)


def test_checked_recall_sdk() -> None:
    request = RecallBuilder("scope membership").want(t.WantWire.CHECKED_COUNT).build()
    assert decode_payload(t.RecallRequest, encode_payload(request)).want == 6
    source_id = (1 << 100) | 0x1234
    count = (1 << 54) | 1
    first = t.RecallResponseFrame(is_final=False)
    final = t.RecallResponseFrame(
        is_final=True,
        checked_answer={"status": "count", "count": count, "sources": [source_id]},
    )
    raw = encode_payload(final)
    assert from_cbor(raw)["checked_answer"] == final.checked_answer
    reply = decode_payload(t.RecallResponseFrame, raw)
    assert encode_payload(reply) == raw
    assembled = t.RecallAnswer.from_frames([first, reply])
    assert assembled.checked_answer == final.checked_answer
    assert not assembled.is_empty
    assert "checked_answer" not in from_cbor(encode_payload(first))
    assert t.RecallAnswer.from_frames([first]).is_empty

    reply.checked_answer = {
        "status": "list",
        "rows": [t.CheckedRow({"kind": "boolean", "value": True}, [source_id])],
    }
    assert decode_payload(t.RecallResponseFrame, encode_payload(reply)) == reply
    reply.checked_answer = {"status": "incomplete", "reason": "page_budget"}
    assert decode_payload(t.RecallResponseFrame, encode_payload(reply)) == reply

    over_limit = {"status": "count", "count": 1, "sources": [source_id] * 11}
    with pytest.raises(ProtocolError, match="invalid RecallResponseFrame body") as oversized:
        decode_payload(
            t.RecallResponseFrame, to_cbor(final.to_map() | {"checked_answer": over_limit})
        )
    assert "checked sources" in str(oversized.value.__cause__)
    with pytest.raises(ProtocolError, match="invalid RecallResponseFrame body") as early:
        decode_payload(t.RecallResponseFrame, to_cbor(final.to_map() | {"is_final": False}))
    assert "final non-event" in str(early.value.__cause__)


def test_a_transient_provider_failure_reads_as_unavailable() -> None:
    payload = from_cbor((CORPUS.parent / "write-receipt-inspect.bin").read_bytes())
    payload["assertion_inspect"]["receipt"]["compose"] = {"failed": "unavailable"}
    inspected = decode_payload(t.MemoryInspectResponse, to_cbor(payload))
    assert inspected.assertion_inspect is not None
    assert inspected.assertion_inspect.receipt is not None
    assert inspected.assertion_inspect.receipt.compose == {"failed": "unavailable"}
    assert decode_payload(t.MemoryInspectResponse, encode_payload(inspected)) == inspected


def _completed_lifecycle(**extra: object) -> dict:
    return {
        "state": "completed",
        "obligation": {"stage": 0, "item": bytes(range(16)), "token": 3},
        "count": 2,
        **extra,
    }


def test_completed_lifecycle_state_decodes_with_and_without_extraction_yield() -> None:
    bare = t.LifecycleState.from_map(_completed_lifecycle())
    assert bare.extracted is None
    assert "extracted" not in bare.to_map()
    assert to_cbor(bare.to_map()) == to_cbor(_completed_lifecycle())

    usage = {
        "prompt_tokens": 1200,
        "cached_tokens": 800,
        "completion_tokens": 90,
        "reasoning_tokens": 0,
    }
    with_usage = _completed_lifecycle(
        extracted={"entities": 2, "statements": 3, "relations": 1, "dropped": 0, "usage": usage}
    )
    state = t.LifecycleState.from_map(from_cbor(to_cbor(with_usage)))
    assert state.count == 2
    assert state.extracted == t.ExtractionYield(2, 3, 1, 0, t.DerivationUsage(1200, 800, 90, 0))
    assert to_cbor(state.to_map()) == to_cbor(with_usage)

    no_usage = _completed_lifecycle(
        extracted={"entities": 0, "statements": 0, "relations": 0, "dropped": 4}
    )
    state = t.LifecycleState.from_map(no_usage)
    assert state.extracted == t.ExtractionYield(0, 0, 0, 4)
    assert "usage" not in state.to_map()["extracted"]
    assert to_cbor(state.to_map()) == to_cbor(no_usage)

    event = {
        "cursor": {"generation": bytes(16), "position": 9},
        "write_lsn": 7,
        "member": 0,
        "attempt": 1,
        "state": with_usage,
    }
    _lifecycle_round_trip(t.LifecycleEvent, event)


# The Rust SDK pins the same bytes in `memory_feedback_tests`.
_FEEDBACK_REQUEST_HEX = (
    "a271726563616c6c5f726571756573745f69645007070707070707070707070707070707656974656d7382"
    "a2696d656d6f72795f69640b677665726469637400a3696d656d6f72795f69640c6776657264696374026c"
    "73746174656d656e745f69645009090909090909090909090909090909"
)
_FEEDBACK_RESPONSE_HEX = (
    "a4687265636f726465640167756e6b6e6f776e8118636c77726f6e675f636c61696d7381500303030303"
    "0303030303030303030303767265636f726465645f61745f756e69785f6e616e6f731906a4"
)
_SPEAKERS_REQUEST_HEX = "a2656c696d6974183266637572736f72820102"
_SPEAKERS_RESPONSE_HEX = "a268737065616b65727381634164616b6e6578745f637572736f7280"


def _feedback_items(count: int) -> list[t.MemoryFeedbackItem]:
    return [t.MemoryFeedbackItem(1000 + i, t.FeedbackVerdict.USED) for i in range(count)]


def test_memory_feedback_wire():
    request = t.MemoryFeedbackRequest(
        items=[
            t.MemoryFeedbackItem(11, t.FeedbackVerdict.USED),
            t.MemoryFeedbackItem(12, t.FeedbackVerdict.WRONG, bytes([9]) * 16),
        ],
        recall_request_id=bytes([7]) * 16,
    )
    assert encode_payload(request).hex() == _FEEDBACK_REQUEST_HEX
    assert decode_payload(t.MemoryFeedbackRequest, bytes.fromhex(_FEEDBACK_REQUEST_HEX)) == request
    response = t.MemoryFeedbackResponse(1, [99], [bytes([3]) * 16], 1700)
    assert encode_payload(response).hex() == _FEEDBACK_RESPONSE_HEX
    decoded = decode_payload(t.MemoryFeedbackResponse, bytes.fromhex(_FEEDBACK_RESPONSE_HEX))
    assert decoded == response

    act_as = {"namespace": "tenant", "space": "main"}
    scoped = _lifecycle_round_trip(
        t.MemoryFeedbackRequest,
        {"items": [{"memory_id": 1 << 100, "verdict": 1}], "act_as": act_as},
    )
    assert scoped.items[0].verdict is t.FeedbackVerdict.NOT_USED
    assert Opcode.MEMORY_FEEDBACK_REQ == 0x0029
    assert Opcode.MEMORY_FEEDBACK_RESP == 0x00A9


def test_memory_feedback_bounds():
    t.MemoryFeedbackRequest(items=_feedback_items(t.MEMORY_FEEDBACK_MAX_ITEMS))
    with pytest.raises(t.NoItems):
        t.MemoryFeedbackRequest(items=[])
    with pytest.raises(t.TooManyItems):
        t.MemoryFeedbackRequest(items=_feedback_items(t.MEMORY_FEEDBACK_MAX_ITEMS + 1))
    duplicate = [
        t.MemoryFeedbackItem(5, t.FeedbackVerdict.USED),
        t.MemoryFeedbackItem(5, t.FeedbackVerdict.WRONG),
    ]
    with pytest.raises(t.DuplicateMemory):
        t.MemoryFeedbackRequest(items=duplicate)
    with pytest.raises(t.TooManyOutcomes):
        t.MemoryFeedbackResponse(64, [1], [], 0)
    with pytest.raises(t.TooManyWrongClaims):
        t.MemoryFeedbackResponse(0, [], [bytes(16)] * 33, 0)

    item = {"memory_id": 5, "verdict": 0}
    for body, refusal in (
        ({"items": []}, "at least one memory"),
        ({"items": [item, {**item, "verdict": 2}]}, "more than once"),
        ({"items": [item], "future": True}, "unknown field"),
        ({"items": [{**item, "verdict": 3}]}, "FeedbackVerdict"),
    ):
        with pytest.raises(ValueError, match=refusal):
            decode_payload(t.MemoryFeedbackRequest, to_cbor(body))


@pytest.mark.parametrize(
    ("field", "count", "refusal", "message"),
    [
        ("items", 65, t.TooManyItems, "items carries 65 entries"),
        ("unknown", 65, t.TooManyOutcomes, "recorded plus unknown is 65"),
        ("wrong_claims", 33, t.TooManyWrongClaims, "wrong_claims carries 33 claims"),
    ],
)
def test_memory_feedback_decode_caps(field, count, refusal, message):
    # Oversized arrays must be refused before decoding their malformed entries.
    if field == "items":
        payload_type = t.MemoryFeedbackRequest
        body = {"items": [None] * count}
    else:
        payload_type = t.MemoryFeedbackResponse
        body = {"recorded": 0, "unknown": [], "wrong_claims": [], "recorded_at_unix_nanos": 0}
        body[field] = [None] * count
    with pytest.raises(ValueError, match="at most") as error:
        decode_payload(payload_type, to_cbor(body))
    assert isinstance(error.value, refusal)
    assert not isinstance(error.value, t.EvidenceBoundError)
    assert message in str(error.value)


def test_memory_speakers_wire():
    request = t.MemorySpeakersRequest(50, b"\x01\x02")
    assert encode_payload(request).hex() == _SPEAKERS_REQUEST_HEX
    assert decode_payload(t.MemorySpeakersRequest, bytes.fromhex(_SPEAKERS_REQUEST_HEX)) == request
    page = t.MemorySpeakersResponse(["Ada"], b"")
    assert encode_payload(page).hex() == _SPEAKERS_RESPONSE_HEX
    assert decode_payload(t.MemorySpeakersResponse, bytes.fromhex(_SPEAKERS_RESPONSE_HEX)) == page
    _lifecycle_round_trip(
        t.MemorySpeakersRequest,
        {
            "limit": t.MEMORY_SPEAKERS_MAX_LIMIT,
            "cursor": [],
            "act_as": {"namespace": "n", "space": "s"},
        },
    )
    with pytest.raises(ValueError, match="unknown field"):
        decode_payload(t.MemorySpeakersRequest, to_cbor({"limit": 1, "cursor": [], "page": 2}))
    assert Opcode.MEMORY_SPEAKERS_REQ == 0x002E
    assert Opcode.MEMORY_SPEAKERS_RESP == 0x00AE


def _http_recall(monkeypatch: pytest.MonkeyPatch, **fields: Any) -> http.RecallResult:
    body = {
        "shape": "passages",
        "evidence_complete": True,
        "relevance": "unjudged",
        "memories": [],
        "shape_disposition": "not_declared",
        "claims": [],
        "sets": [],
        "paths": [],
        "checked_answer": None,
        "is_final": True,
        "cumulative_count": 0,
        "settled_through_lsn": "0",
        "accepted_write_lsn": "0",
        **fields,
    }
    client = http.BrainHttpClient("fixture-key", base_url="http://localhost")
    monkeypatch.setattr(client, "_request", lambda *_args, **_kwargs: body)
    return client.recall("Ada")


def test_http_recall_checked_answer(monkeypatch: pytest.MonkeyPatch) -> None:
    source = str(2**128 - 1)
    count = 2**64 - 1
    boolean = {"value": {"type": "boolean", "value": False}, "sources": [source]}
    claim = {"value": {"type": "claim", "value": {"type": "literal", "text": "tea"}}, "sources": []}
    statement = {
        "value": {"type": "statement", "value": {"kind": "entity", "id": "entity-id"}},
        "sources": ["1", source],
    }
    cases = [
        (None, None),
        (
            {"state": "value", "row": boolean},
            http.RecallCheckedSingle(
                http.RecallCheckedRow(http.RecallCheckedBoolean(False), (source,))
            ),
        ),
        (
            {"state": "list", "rows": [claim, statement]},
            http.RecallCheckedList(
                (
                    http.RecallCheckedRow(
                        http.RecallCheckedClaim(http.RecallLiteralValue("tea")), ()
                    ),
                    http.RecallCheckedRow(
                        http.RecallCheckedStatement(
                            http.StatementObject("entity", "entity-id", None)
                        ),
                        ("1", source),
                    ),
                )
            ),
        ),
        (
            {"state": "count", "count": str(count), "sources": [source]},
            http.RecallCheckedCount(count, (source,)),
        ),
        ({"state": "absent"}, "absent"),
        ({"state": "ambiguous"}, "ambiguous"),
        *[
            ({"state": "incomplete", "reason": reason}, http.RecallCheckedIncomplete(reason))
            for reason in get_args(http.RecallCheckedStop)
        ],
    ]
    for raw, expected in cases:
        assert _http_recall(monkeypatch, checked_answer=raw).checked_answer == expected


def test_http_recall_refuses_invalid_checked_answer(monkeypatch: pytest.MonkeyPatch) -> None:
    for raw, error in (
        ({"state": "future"}, "invalid checked answer"),
        ({"state": "incomplete", "reason": "future"}, "invalid response name"),
        (
            {"state": "value", "row": {"value": {"type": "future"}, "sources": []}},
            "invalid checked value",
        ),
        (
            {"state": "value", "row": {"value": {"type": "boolean", "value": 1}, "sources": []}},
            "checked boolean",
        ),
        ({"state": "count", "count": 1, "sources": []}, "checked count"),
        ({"state": "count", "count": "1", "sources": "1"}, "checked sources"),
    ):
        with pytest.raises(ValueError, match=error):
            _http_recall(monkeypatch, checked_answer=raw)


_HTTP_ENTITY = {"id": "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa", "name": "Ada", "kind": "person"}
_HTTP_RELATION = {"class": "sense", "label": "likes"}
_HTTP_VALUE = {"type": "literal", "text": "tea"}
_HTTP_ROLE = {"slot": "qualifier", "name": "with"}
_HTTP_CIVIL = {
    "year": 2026,
    "month": 12,
    "day": 28,
    "hour": 0,
    "minute": 0,
    "second": 0,
    "nanosecond": 0,
}
_HTTP_STATED_TIME = {
    "state": "stated",
    "axis": "valid",
    "start": {"known": {"instant": "-2"}},
    "end": {"uncertain": {"civil": _HTTP_CIVIL}},
    "precision": "day",
    "approximate": True,
    "anchor": {"type": "absolute"},
}


def _http_path(evidence: dict[str, Any]) -> dict[str, Any]:
    return {
        "anchor": {"entity": _HTTP_ENTITY, "operand": 0, "ambiguous": False},
        "edges": [
            {
                "from": _HTTP_ENTITY,
                "to": _HTTP_VALUE,
                "relation": _HTTP_RELATION,
                "direction": "forward",
                "memories": [],
                **evidence,
            }
        ],
        "completion": {"state": "complete"},
        "answer": _HTTP_VALUE,
        "score": 0.0,
        "truncated_steps": 0,
    }


def _http_relation_evidence(time: dict[str, Any]) -> dict[str, Any]:
    return {
        "type": "assertion_relation",
        "relation_id": "relation-id",
        "from_role": {"slot": "subject"},
        "to_role": _HTTP_ROLE,
        "time": time,
    }


def test_http_recall_path_evidence_and_time(monkeypatch: pytest.MonkeyPatch) -> None:
    claim = (
        _http_recall(
            monkeypatch,
            paths=[_http_path({"evidence": {"type": "claim", "statement_id": "statement-id"}})],
        )
        .paths[0]
        .edges[0]
    )
    assert claim.evidence == http.RecallPathClaimEvidence("statement-id")
    unknown = (
        _http_recall(
            monkeypatch,
            paths=[
                _http_path(
                    {"evidence": _http_relation_evidence({"state": "unknown", "axis": "occurred"})}
                )
            ],
        )
        .paths[0]
        .edges[0]
        .evidence
    )
    assert unknown == http.RecallPathAssertionRelationEvidence(
        "relation-id",
        http.RelationRole("subject"),
        http.RelationRole("qualifier", "with"),
        http.UnknownAssertionTime("occurred"),
    )
    instant = http.InstantTimePoint(-2)
    civil = http.CivilDateTime(2026, 12, 28)
    for raw, expected in (
        ({"type": "absolute"}, "absolute"),
        (
            {"type": "source_created", "at": {"civil": _HTTP_CIVIL}},
            http.AssertionSourceAnchor("source_created", civil),
        ),
        (
            {"type": "source_recorded", "at": {"instant": "-2"}},
            http.AssertionSourceAnchor("source_recorded", instant),
        ),
        (
            {"type": "source_recorded", "at": None},
            http.AssertionSourceAnchor("source_recorded", None),
        ),
        (
            {"type": "assertion", "ordinal": 2, "relation": "before"},
            http.AssertionOrdinalAnchor(2, "before"),
        ),
    ):
        evidence = (
            _http_recall(
                monkeypatch,
                paths=[
                    _http_path(
                        {"evidence": _http_relation_evidence(_HTTP_STATED_TIME | {"anchor": raw})}
                    )
                ],
            )
            .paths[0]
            .edges[0]
            .evidence
        )
        assert isinstance(evidence, http.RecallPathAssertionRelationEvidence)
        assert evidence.time == http.StatedAssertionTime(
            "valid",
            {"known": instant},
            {"uncertain": civil},
            http.TimePrecision.DAY,
            True,
            expected,
        )


def test_http_recall_refuses_invalid_path_tags(monkeypatch: pytest.MonkeyPatch) -> None:
    for evidence, error in (
        ({"type": "future"}, "invalid recall path evidence"),
        (
            _http_relation_evidence({"state": "future", "axis": "valid"}),
            "invalid projected assertion time",
        ),
        (
            _http_relation_evidence(_HTTP_STATED_TIME | {"anchor": {"type": "future"}}),
            "invalid assertion time anchor",
        ),
        (
            _http_relation_evidence(_HTTP_STATED_TIME | {"start": {"future": {}}}),
            "invalid assertion time bound",
        ),
        (
            _http_relation_evidence(_HTTP_STATED_TIME | {"start": {"known": {"future": 0}}}),
            "time point requires",
        ),
        (
            _http_relation_evidence(_HTTP_STATED_TIME) | {"from_role": {"slot": "future"}},
            "invalid response name",
        ),
    ):
        with pytest.raises(ValueError, match=error):
            _http_recall(monkeypatch, paths=[_http_path({"evidence": evidence})])
    with pytest.raises(KeyError, match="evidence"):
        _http_recall(monkeypatch, paths=[_http_path({"statement": "statement-id"})])


def _http_hit_claim(**fields: Any) -> dict[str, Any]:
    return {
        "holder": _HTTP_ENTITY,
        "subject_text": "Ada",
        "relation": _HTTP_RELATION,
        "value": _HTTP_VALUE,
        "polarity": "positive",
        "modality": "actual",
        "kind": "state",
        "event_at_unix_nanos": None,
        "currency": "current",
        "sources": {"count": 0, "first": []},
        **fields,
    }


_HTTP_CITED_TIME = {
    "assertion_id": {"memory_id": "1", "generation": "2", "ordinal": 3},
    "citation": {"start": 4, "end": 5},
    "recorded_at_unix_nanos": 6,
    "time": {"state": "unknown", "axis": "recorded"},
}


def test_http_recall_claim_assertion_times() -> None:
    empty = http.RecallHitClaim.from_dict(_http_hit_claim(assertion_times=[]))
    assert empty.assertion_times == ()
    times = [_HTTP_CITED_TIME] + [
        _HTTP_CITED_TIME | {"time": _HTTP_STATED_TIME | {"start": bound, "end": "open"}}
        for bound in ("unknown", "unresolved")
    ]
    claim = http.RecallHitClaim.from_dict(_http_hit_claim(assertion_times=times))
    assert claim.assertion_times == (
        http.RecallCitedAssertionTime(
            http.AssertionId("1", 2, 3), http.Span(4, 5), http.UnknownAssertionTime("recorded"), 6
        ),
        *(
            http.RecallCitedAssertionTime(
                http.AssertionId("1", 2, 3),
                http.Span(4, 5),
                http.StatedAssertionTime(
                    "valid", bound, "open", http.TimePrecision.DAY, True, "absolute"
                ),
                6,
            )
            for bound in ("unknown", "unresolved")
        ),
    )


def test_http_recall_refuses_invalid_assertion_times() -> None:
    for raw, message in (
        (None, "must be a list"),
        ({}, "must be a list"),
        ([_HTTP_CITED_TIME] * 4, "exceed the cap of 3"),
    ):
        with pytest.raises(ValueError, match=message):
            http.RecallHitClaim.from_dict(_http_hit_claim(assertion_times=raw))
    with pytest.raises(KeyError, match="assertion_times"):
        http.RecallHitClaim.from_dict(_http_hit_claim())


def test_http_statement_decodes_null_instants_and_cited_time(monkeypatch) -> None:
    body = {
        "statement_id": "statement-id",
        "kind": "event",
        "subject": "entity-id",
        "subject_name": None,
        "subject_kind": None,
        "predicate": "arrived",
        "object": {"kind": "entity", "id": "destination-id"},
        "object_name": None,
        "object_kind": None,
        "polarity": "positive",
        "confidence": 1.0,
        "state": "current",
        "event_at_unix_nanos": None,
        "valid_from_unix_nanos": None,
        "valid_to_unix_nanos": None,
        "assertion_times": [_HTTP_CITED_TIME],
        "tombstoned": False,
        "evidence": ["1"],
    }
    client = http.BrainHttpClient("fixture-key", base_url="http://localhost")
    monkeypatch.setattr(client, "_request", lambda *_args, **_kwargs: body)
    statement = client.get_statement("statement-id")
    assert statement.event_at_unix_nanos is None
    assert statement.valid_from_unix_nanos is None
    assert statement.valid_to_unix_nanos is None
    assert statement.assertion_times == (http.RecallCitedAssertionTime.from_dict(_HTTP_CITED_TIME),)


def test_http_relation_decodes_source_role_asked_and_cited_time(monkeypatch) -> None:
    body = {
        "relation_id": "relation-id",
        "relation_type": "brain:related_to",
        "open_label": {
            "text": "arrived at",
            "definition": "reached a destination",
            "role": {"slot": "qualifier", "name": "destination"},
            "source_role": {"slot": "subject"},
        },
        "symmetric": False,
        "evidence": {"count": 1, "sources": [], "assertion_times": [_HTTP_CITED_TIME]},
        "from_entity": "source-id",
        "from_name": None,
        "from_kind": None,
        "to_entity": "target-id",
        "to_name": None,
        "to_kind": None,
        "polarity": "positive",
        "modality": "asked",
        "recurrence": "single",
        "record": {
            "confidence": 1.0,
            "valid_from_unix_nanos": 0,
            "valid_to_unix_nanos": 0,
            "tombstoned": False,
            "version": 1,
            "chain_root": "relation-id",
            "extractor_id": 0,
            "extracted_at_unix_nanos": 6,
            "tombstoned_at_unix_nanos": 0,
        },
    }
    client = http.BrainHttpClient("fixture-key", base_url="http://localhost")
    monkeypatch.setattr(client, "_request", lambda *_args, **_kwargs: body)
    relation = client.get_relation("relation-id")
    assert relation.modality is http.Modality.ASKED
    assert relation.open_label is not None
    assert relation.open_label.source_role == http.RelationRole("subject")
    assert relation.evidence.assertion_times == (
        http.RecallCitedAssertionTime.from_dict(_HTTP_CITED_TIME),
    )


def test_http_inspect_rows_decode_nullable_validity_and_cited_time() -> None:
    fields = {
        "id": "row-id",
        "subject": "source-id",
        "predicate": "arrived",
        "polarity": "positive",
        "valid_from": None,
        "valid_to": None,
        "assertion_times": [_HTTP_CITED_TIME],
    }
    statement = http.InspectStatement.from_dict(
        fields
        | {
            "object": {"kind": "entity", "id": "target-id"},
            "kind": "event",
            "confidence": 1.0,
            "state": "current",
            "superseded_by": None,
            "templated_questions": [],
        }
    )
    relation = http.InspectRelation.from_dict(fields | {"object": "target-id", "state": "active"})
    for row in (statement, relation):
        assert row.valid_from is None
        assert row.valid_to is None
        assert row.assertion_times == (http.RecallCitedAssertionTime.from_dict(_HTTP_CITED_TIME),)


def test_http_inspect_reference_decodes_generic() -> None:
    reference = http.FillerReference.from_dict(
        {"span": None, "label": "pro_form", "resolution": {"basis": "generic"}}
    )
    assert reference.resolution == {"basis": "generic"}


@pytest.mark.parametrize("basis", ["future", "unresolved"])
def test_http_inspect_reference_refuses_unknown_basis(basis: str) -> None:
    with pytest.raises(ValueError, match=f"unknown reference basis: '{basis}'"):
        http.FillerReference.from_dict(
            {"span": None, "label": "pro_form", "resolution": {"basis": basis}}
        )
