"""Native wire field types: every decoder checks each scalar field's CBOR type.

brain-db decodes a body with ciborium and serde derive, which refuse a float
for an integer, a negative or too-wide value for an unsigned field, an integer
for a float, a non-text value for a string and a non-boolean for a ``bool``,
and read a field name only from a definite-length string. The SDK refuses the
same bodies instead of building a payload the server would never send.

Enum fields accept only the variants brain-db declares (no brain-db wire enum
is open), and byte fields follow the serde codec each field uses: a byte
string or an array of bytes, except the 16-byte id codecs (``byte_array16``
and its optional and list forms), which take a 16-byte byte string only.
"""

from __future__ import annotations

import json
import re
import struct
from pathlib import Path
from typing import Any

import pytest
from corpus_fixtures import read_body_fixture

from brain_db_sdk.wire import types as t
from brain_db_sdk.wire.cbor import F32, CborError, round_f32
from brain_db_sdk.wire.types import (
    EdgeRequest,
    ForgetResponse,
    MtlsClaim,
    decode_payload,
)

# --- CBOR built by hand, so each case is exactly the bytes on the wire ------


def _head(major: int, n: int) -> bytes:
    if n < 24:
        return bytes([major << 5 | n])
    for ai, size in ((24, 1), (25, 2), (26, 4), (27, 8)):
        if n < 1 << (8 * size):
            return bytes([major << 5 | ai]) + n.to_bytes(size, "big")
    raise AssertionError(n)


def _text(s: str) -> bytes:
    raw = s.encode()
    return _head(3, len(raw)) + raw


def _uint(n: int) -> bytes:
    return _head(0, n)


def _forget_body(
    edges_removed: bytes = b"\x03",
    restore_until: bytes = b"\xf6",
    memory_id: bytes = b"\x07",
    edges_key: bytes = _text("edges_removed"),
) -> bytes:
    return (
        b"\xa4"
        + _text("memory_id")
        + memory_id
        + _text("was_already_forgotten")
        + b"\xf4"
        + edges_key
        + edges_removed
        + _text("restore_until")
        + restore_until
    )


def _f64(x: float) -> bytes:
    return b"\xfb" + struct.pack(">d", x)


# --- the probe cases, on FORGET_RESP ------------------------------------------


def test_forget_response_accepts_a_valid_body() -> None:
    assert decode_payload(ForgetResponse, _forget_body()) == ForgetResponse(7, False, 3, None)
    restore = _uint(1 << 60)
    assert decode_payload(ForgetResponse, _forget_body(restore_until=restore)).restore_until == (
        1 << 60
    )


@pytest.mark.parametrize(
    ("body", "field"),
    [
        pytest.param(_forget_body(edges_removed=_f64(3.0)), "edges_removed", id="whole-float"),
        pytest.param(_forget_body(edges_removed=b"\xf9\x42\x00"), "edges_removed", id="whole-f16"),
        pytest.param(_forget_body(memory_id=_f64(7.0)), "memory_id", id="whole-float-u128"),
        pytest.param(_forget_body(edges_removed=_f64(3.5)), "edges_removed", id="non-whole-float"),
        pytest.param(_forget_body(edges_removed=b"\x20"), "edges_removed", id="negative"),
        pytest.param(_forget_body(edges_removed=_uint(1 << 32)), "edges_removed", id="above-u32"),
        pytest.param(
            _forget_body(restore_until=b"\xc2\x49\x01" + bytes(8)),
            "restore_until",
            id="tag2-bignum-above-u64",
        ),
    ],
)
def test_forget_response_refuses_a_mistyped_integer(body: bytes, field: str) -> None:
    with pytest.raises(ValueError, match=f"{field} must be an unsigned"):
        decode_payload(ForgetResponse, body)


def test_forget_response_accepts_a_tag2_bignum_inside_u64() -> None:
    small = b"\xc2\x41\x05"  # tag 2, bytes 0x05: ciborium reads it as the integer 5
    assert decode_payload(ForgetResponse, _forget_body(restore_until=small)).restore_until == 5


def test_forget_response_refuses_a_non_boolean_flag() -> None:
    with pytest.raises(ValueError, match="was_already_forgotten must be a boolean"):
        ForgetResponse.from_map(
            {"memory_id": 7, "was_already_forgotten": 0, "edges_removed": 3, "restore_until": None}
        )


# --- indefinite-length map keys -------------------------------------------------


def _indefinite_text(*chunks: str) -> bytes:
    return b"\x7f" + b"".join(_text(chunk) for chunk in chunks) + b"\xff"


def test_an_indefinite_text_key_is_refused() -> None:
    body = _forget_body(edges_key=_indefinite_text("edges_", "removed"))
    with pytest.raises(CborError, match="indefinite-length map key"):
        decode_payload(ForgetResponse, body)


def test_an_indefinite_byte_string_key_is_refused() -> None:
    key = b"\x5f" + _head(2, 5) + b"edges" + _head(2, 8) + b"_removed" + b"\xff"
    with pytest.raises(CborError, match="indefinite-length map key"):
        decode_payload(ForgetResponse, _forget_body(edges_key=key))


def test_a_tagged_indefinite_key_is_refused() -> None:
    key = b"\xd8\x20" + _indefinite_text("edges_removed")  # tag 32, then the key
    with pytest.raises(CborError, match="indefinite-length map key"):
        decode_payload(ForgetResponse, _forget_body(edges_key=key))


def test_an_indefinite_map_and_indefinite_values_are_accepted() -> None:
    definite = _forget_body()
    indefinite_map = b"\xbf" + definite[1:] + b"\xff"
    assert decode_payload(ForgetResponse, indefinite_map) == ForgetResponse(7, False, 3, None)
    subject = _indefinite_text("ali", "ce")
    body = (
        b"\xa2"
        + _text("cert_fingerprint")
        + _head(2, 32)
        + bytes(32)
        + _text("asserted_subject")
        + subject
    )
    assert decode_payload(MtlsClaim, body).asserted_subject == "alice"


# --- each helper: refusal and acceptance ---------------------------------------


@pytest.mark.parametrize("bits", [8, 16, 32, 64, 128])
def test_wire_uint_accepts_its_whole_range(bits: int) -> None:
    assert t._wire_uint(0, "n", bits) == 0
    assert t._wire_uint((1 << bits) - 1, "n", bits) == (1 << bits) - 1


@pytest.mark.parametrize("bits", [8, 16, 32, 64, 128])
@pytest.mark.parametrize("bad", [-1, "1", 1.0, True, None])
def test_wire_uint_refuses_out_of_range_and_non_integers(bits: int, bad: object) -> None:
    for value in (bad, 1 << bits):
        with pytest.raises(ValueError, match=f"n must be an unsigned {bits}-bit integer"):
            t._wire_uint(value, "n", bits)


def test_wire_signed_accepts_its_range_and_refuses_the_rest() -> None:
    assert t._wire_signed(-(1 << 31), "n", 32) == -(1 << 31)
    assert t._wire_signed((1 << 31) - 1, "n", 32) == (1 << 31) - 1
    for bad in (1 << 31, -(1 << 31) - 1, 1.0, True):
        with pytest.raises(ValueError, match="n must be a signed 32-bit integer"):
            t._wire_signed(bad, "n", 32)


def test_wire_str_accepts_text_only() -> None:
    assert t._wire_str("", "s") == ""
    assert t._wire_str("ada", "s") == "ada"
    for bad in (b"ada", 7, None, ["a"]):
        with pytest.raises(ValueError, match="s must be a text string"):
            t._wire_str(bad, "s")


def test_wire_bool_accepts_booleans_only() -> None:
    assert t._wire_bool(True, "b") is True
    assert t._wire_bool(False) is False
    for bad in (0, 1, "true", None):
        with pytest.raises(ValueError, match="b must be a boolean"):
            t._wire_bool(bad, "b")


def test_wire_float_accepts_floats_and_markers_and_refuses_integers() -> None:
    assert t._wire_float(0.5, "f") == 0.5
    assert t._wire_float(round_f32(0.5), "f") == F32(0.5)
    for bad in (1, 0, True, "0.5", None):
        with pytest.raises(ValueError, match="f must be a float"):
            t._wire_float(bad, "f")


def test_wire_list_checks_every_element() -> None:
    assert t._wire_list([], "xs", t._wire_str) == []
    assert t._wire_list([1, 2], "xs", t._wire_uint, 8) == [1, 2]
    with pytest.raises(ValueError, match="xs must be an unsigned 8-bit integer"):
        t._wire_list([1, 256], "xs", t._wire_uint, 8)
    for bad in ((1, 2), "ab", {"a": 1}, None):
        with pytest.raises(ValueError, match="xs must be an array"):
            t._wire_list(bad, "xs", t._wire_uint, 8)


def test_wire_optional_passes_null_and_checks_the_rest() -> None:
    assert t._wire_optional(None, "o", t._wire_uint, 64) is None
    assert t._wire_optional(5, "o", t._wire_uint, 64) == 5
    with pytest.raises(ValueError, match="o must be an unsigned 64-bit integer"):
        t._wire_optional(5.0, "o", t._wire_uint, 64)


# --- the sweep reaches each field type through real decoders -------------------


def test_a_float_field_refuses_an_integer() -> None:
    assert EdgeRequest.from_map({"target": 9, "kind": 0, "weight": 0.25}).weight == 0.25
    with pytest.raises(ValueError, match="weight must be a float"):
        EdgeRequest.from_map({"target": 9, "kind": 0, "weight": 1})


def test_a_text_field_refuses_bytes() -> None:
    m: dict[str, Any] = {"cert_fingerprint": bytes(32), "asserted_subject": b"alice"}
    with pytest.raises(ValueError, match="asserted_subject must be a text string"):
        MtlsClaim.from_map(m)


def test_a_list_of_text_refuses_a_non_text_element() -> None:
    request = t.EntityCreateRequest.from_map(
        t.EntityCreateRequest(
            entity_type_id=1, canonical_name="Ada", aliases=["A"], attributes_blob=[], session_id=2
        ).to_map()
    )
    assert request.aliases == ["A"]
    with pytest.raises(ValueError, match="aliases must be a text string"):
        t.EntityCreateRequest.from_map({**request.to_map(), "aliases": ["A", 7]})


# --- enum fields ----------------------------------------------------------------

_PROTOCOL = json.loads(
    (Path(__file__).resolve().parents[2] / "conformance" / "protocol.json").read_text()
)["enums"]

# brain-db int enum -> the SDK class whose constants _wire_enum checks it against.
_INT_ENUMS = {
    "EdgeKindWire": t.EdgeKind,
    "EncodeTraceStageStatus": t.EncodeTraceStageStatus,
    "ClaimStateWire": t.ClaimStateWire,
    "WantWire": t.WantWire,
    "EmptyReasonWire": t.EmptyReasonWire,
    "RecallCandidateKind": t.RankedItemKindWire,
    "RecallTraceProjectorDropCause": t.RecallTraceProjectorDropCause,
    "RecallTraceDropReason": t.RecallTraceDropReason,
    "RecallTraceResolutionOutcome": t.RecallTraceResolutionOutcome,
    "ForgetMode": t.ForgetMode,
    "SchemaScope": t.SchemaScope,
    "PlanStrategy": t.PlanStrategy,
    "PlanStatus": t.PlanStatus,
    "PlanTraceDirection": t.PlanTraceDirection,
    "ReasonStatus": t.ReasonStatus,
    "MemoryKindWire": t.MemoryKind,
    "StageKind": t.StageKind,
    "ResolutionOutcomeWire": t.ResolutionOutcome,
}

# brain-db text enum -> the variants the SDK checks a value against.
_TEXT_ENUMS = {
    "RecallScopeWire": t._RECALL_SCOPES,
    "RecallTraceOccurrenceCap": t._RECALL_OCCURRENCE_CAPS,
    "VerifyOutcome": t._VERIFY_OUTCOMES,
    "EmbedCredentialProbeOutcome": t._EMBED_PROBE_OUTCOMES,
}


def _snake(name: str) -> str:
    return re.sub(r"(?<!^)(?=[A-Z])", "_", name).lower()


@pytest.mark.parametrize("rust", sorted(_INT_ENUMS))
def test_an_int_enum_accepts_exactly_the_server_discriminants(rust: str) -> None:
    declared = {variant["discriminant"] for variant in _PROTOCOL[rust]["variants"]}
    accepted = set()
    for value in range(1 << 16):
        try:
            t._wire_enum(value, _INT_ENUMS[rust])
            accepted.add(value)
        except ValueError:
            pass
    assert accepted == declared


@pytest.mark.parametrize("rust", sorted(_TEXT_ENUMS))
def test_a_text_enum_holds_exactly_the_server_variants(rust: str) -> None:
    spec = _PROTOCOL[rust]
    names = [variant["name"] for variant in spec["variants"]]
    if spec["serde"].get("rename_all") == "snake_case":
        names = [_snake(name) for name in names]
    assert sorted(_TEXT_ENUMS[rust]) == sorted(names)


def test_wire_enum_refuses_a_bool_a_float_and_text() -> None:
    assert t._wire_enum(1, t.ForgetMode) == 1
    for bad in (True, 1.0, "1", None):
        with pytest.raises(ValueError, match="unknown ForgetMode discriminant"):
            t._wire_enum(bad, t.ForgetMode)


def test_an_int_enum_field_refuses_an_undeclared_discriminant() -> None:
    link = {"source": 1, "target": 2, "kind": 8, "weight": 0.5, "txn_id": None}
    assert t.LinkRequest.from_map(link).kind == 8
    with pytest.raises(ValueError, match="unknown EdgeKind discriminant: 10"):
        t.LinkRequest.from_map({**link, "kind": 10})
    forget = {"memory_id": 1, "mode": 1, "txn_id": None}
    assert t.ForgetRequest.from_map(forget).mode == 1
    with pytest.raises(ValueError, match="unknown ForgetMode discriminant: 2"):
        t.ForgetRequest.from_map({**forget, "mode": 2})


def test_a_memory_edge_kind_past_continued_by_is_refused() -> None:
    link = {"source": 1, "target": 2, "kind": 9, "weight": 0.5, "txn_id": None}
    assert t.LinkRequest.from_map(link).kind == t.EdgeKind.CONTINUED_BY
    for kind in (10, 11, 255):
        with pytest.raises(ValueError, match=f"unknown EdgeKind discriminant: {kind}"):
            t.LinkRequest.from_map({**link, "kind": kind})


def test_a_graph_edge_kind_past_continued_by_is_refused() -> None:
    edge = {"from_id": bytes(16), "to_id": bytes([1] * 16), "kind": 13, "label": "continued_by"}
    assert t.GraphEdge.from_map(edge).kind == t.GraphEdgeKindWire.CONTINUED_BY
    with pytest.raises(ValueError, match="unknown GraphEdgeKindWire discriminant: 14"):
        t.GraphEdge.from_map({**edge, "kind": 14, "label": "next"})


def test_an_optional_int_enum_field_passes_null_and_checks_the_rest() -> None:
    item = {"kind": 0, "id": 5}
    assert t.RecallTraceGap.from_map({"item": item, "reason": None}).reason is None
    assert t.RecallTraceGap.from_map({"item": item, "reason": 4}).reason == 4
    with pytest.raises(ValueError, match="unknown RecallTraceDropReason discriminant: 6"):
        t.RecallTraceGap.from_map({"item": item, "reason": 6})


def test_an_incomplete_set_gap_names_the_sets_holder_entity() -> None:
    holder = 0x2222_2222_2222_2222_2222_2222_2222_2222
    wire = {"item": {"kind": 2, "id": holder}, "reason": 5}
    gap = t.RecallTraceGap.from_map(wire)
    assert gap.reason == t.RecallTraceDropReason.SET_INCOMPLETE
    assert gap.item.kind == t.RankedItemKindWire.ENTITY
    assert gap.item.id == holder
    assert gap.to_map() == wire


def test_a_text_enum_field_refuses_an_undeclared_variant() -> None:
    body = {"outcome": "tls_error", "provider": "p", "model": "m"}
    assert t.LlmCredentialVerifyResponse.from_map(body).outcome == "tls_error"
    for bad in ("TlsError", "busy", 0):
        with pytest.raises(ValueError, match="unknown variant"):
            t.LlmCredentialVerifyResponse.from_map({**body, "outcome": bad})


def test_wire_tagged_reads_a_name_or_a_one_entry_map() -> None:
    payloads = {"Other": t._wire_str}
    units = ("ClientUnneeded", "Timeout")
    assert t._wire_tagged("Timeout", "r", units, payloads) == "Timeout"
    assert t._wire_tagged({"Other": "x"}, "r", units, payloads) == {"Other": "x"}
    for bad in ("Other", {"Timeout": None}, {"Other": "x", "Timeout": None}, {}, 0, "Gone"):
        with pytest.raises(ValueError, match="unknown r variant"):
            t._wire_tagged(bad, "r", units, payloads)
    with pytest.raises(ValueError, match="r must be a text string"):
        t._wire_tagged({"Other": 1}, "r", units, payloads)


def test_a_statement_kind_is_a_variant_name_or_a_custom_byte() -> None:
    assert t._wire_statement_kind("Directive") == "Directive"
    assert t._wire_statement_kind({"Custom": 255}) == {"Custom": 255}
    with pytest.raises(ValueError, match="kind must be an unsigned 8-bit integer"):
        t._wire_statement_kind({"Custom": 256})
    for bad in ("Custom", "fact", {"Fact": None}, 0):
        with pytest.raises(ValueError, match="unknown kind variant"):
            t._wire_statement_kind(bad)


def test_a_cancellation_reason_checks_its_other_text() -> None:
    assert t.CancelStreamRequest.from_map({"target_stream_id": 3}).reason == "ClientUnneeded"
    other = t.CancelStreamRequest.from_map({"target_stream_id": 3, "reason": {"Other": "x"}})
    assert other.reason == {"Other": "x"}
    with pytest.raises(ValueError, match="reason must be a text string"):
        t.CancelStreamRequest.from_map({"target_stream_id": 3, "reason": {"Other": 1}})


def test_inspect_index_holds_is_one_variant_with_exactly_its_counts() -> None:
    base = {"index": "text", "state": {"state": "settled"}}
    holds = {"text": {"terms": 4, "fields": 2}}
    assert t.InspectIndex.from_map({**base, "holds": holds}).holds == holds
    assert t.InspectIndex.from_map(base).holds is None
    for bad in (
        {"text": {"terms": 4}},
        {"text": {"terms": 4, "fields": 2, "extra": 1}},
        {"text": {"terms": 4, "fields": 1 << 32}},
        {"meaning": {"dims": 3}, "graph": {"entities": 1, "relations": 1}},
        {"lexical": {"terms": 4, "fields": 2}},
        "text",
    ):
        with pytest.raises(
            ValueError, match=r"holds must hold exactly|unknown holds variant|fields must be"
        ):
            t.InspectIndex.from_map({**base, "holds": bad})


def test_an_unknown_statistic_names_a_declared_reason() -> None:
    def count(value: object) -> object:
        return value

    assert t.Known.from_map({"state": "unknown", "reason": "rebuilding"}, count).reason == (
        "rebuilding"
    )
    with pytest.raises(ValueError, match="unknown wire discriminant 'busy'"):
        t.Known.from_map({"state": "unknown", "reason": "busy"}, count)


# --- byte fields, one rule per serde codec ---------------------------------------

_ID = bytes(range(16))


def test_wire_bytes_reads_a_byte_string_or_an_array_of_bytes() -> None:
    assert t._wire_bytes(b"", "b") == b""
    assert t._wire_bytes([0, 255], "b") == b"\x00\xff"
    assert t._wire_bytes(list(_ID), "b", 16) == _ID
    for bad in ([256], [-1], [True], [1.0], "ab", None, 7, (1, 2)):
        with pytest.raises(ValueError, match="b must be a byte string or an array of bytes"):
            t._wire_bytes(bad, "b")
    for short in (_ID[:15], [*_ID, 0]):
        with pytest.raises(ValueError, match="b must be 16 bytes"):
            t._wire_bytes(short, "b", 16)


def test_a_merge_trail_id_is_a_16_byte_byte_string_only() -> None:
    corpus = Path(__file__).resolve().parents[2] / "conformance/corpus"
    body = read_body_fixture(corpus, "resp_entity_get")
    entity = decode_payload(t.EntityGetResponse, body).entity.to_map()
    body = {"entity": entity, "resolved_from": [_ID], "duplicate_candidates": [_ID, _ID]}
    decoded = t.EntityGetResponse.from_map(body)
    assert (decoded.resolved_from, decoded.duplicate_candidates) == ([_ID], [_ID, _ID])
    assert decoded.to_map()["resolved_from"] == [_ID]
    assert decoded.to_map()["duplicate_candidates"] == [_ID, _ID]
    for field in ("resolved_from", "duplicate_candidates"):
        for bad in ([list(_ID)], [_ID[:15]], b"", None):
            with pytest.raises(ValueError, match=field):
                t.EntityGetResponse.from_map({**body, field: bad})


def test_a_16_byte_id_is_a_byte_string_only() -> None:
    body = {"txn_id": _ID, "timeout_seconds": 5}
    assert t.TxnBeginRequest.from_map(body).txn_id == _ID
    for bad in (list(_ID), _ID[:15], _ID + b"\x00", list(_ID[:15]), "0" * 16):
        with pytest.raises(ValueError, match="txn_id must be a 16-byte identifier"):
            t.TxnBeginRequest.from_map({**body, "txn_id": bad})


def test_a_serde_bytes_fingerprint_is_32_bytes() -> None:
    body = {"cert_fingerprint": list(bytes(32)), "asserted_subject": "alice"}
    assert MtlsClaim.from_map(body).cert_fingerprint == bytes(32)
    with pytest.raises(ValueError, match="cert_fingerprint must be 32 bytes"):
        MtlsClaim.from_map({**body, "cert_fingerprint": bytes(31)})


def test_a_byte_array16_id_is_a_byte_string_only() -> None:
    by_id = t.ReceiptLookupBy.from_map({"server_request_id": _ID})
    assert by_id.server_request_id == int.from_bytes(_ID, "big")
    with pytest.raises(ValueError, match="a server request id is 16 bytes"):
        t.ReceiptLookupBy.from_map({"server_request_id": list(_ID)})


def test_a_strict_optional_id_is_absent_or_a_byte_string() -> None:
    assert t.ReceiptLookupBy.from_map({"idempotency_key": _ID}).idempotency_key == _ID
    for bad in (None, list(_ID), _ID[:15]):
        with pytest.raises(ValueError, match="idempotency_key must be a 16-byte identifier"):
            t.ReceiptLookupBy.from_map({"idempotency_key": bad})


def test_an_optional_id_is_null_or_a_16_byte_byte_string() -> None:
    item = {"memory_id": 1, "verdict": 0}
    assert t.MemoryFeedbackItem.from_map(item).statement_id is None
    assert t.MemoryFeedbackItem.from_map({**item, "statement_id": _ID}).statement_id == _ID
    for bad in (list(_ID), _ID + b"\x00"):
        with pytest.raises(ValueError, match="statement_id must be a 16-byte identifier"):
            t.MemoryFeedbackItem.from_map({**item, "statement_id": bad})
    request = {"memory_id": 1, "mode": 0, "txn_id": _ID}
    assert t.ForgetRequest.from_map(request).txn_id == _ID
    assert t.ForgetRequest.from_map({**request, "txn_id": None}).txn_id is None
    for bad in ("id", list(_ID)):
        with pytest.raises(ValueError, match="txn_id must be a 16-byte identifier"):
            t.ForgetRequest.from_map({**request, "txn_id": bad})


def test_a_hop_path_id_is_a_16_byte_byte_string_only() -> None:
    hop = {
        "seed": 1,
        "r1": _ID,
        "entity": _ID,
        "r2": None,
        "target": 2,
        "path_score": 0.5,
        "depth": 2,
        "admitted": True,
    }
    decoded = t.RecallTraceHopPath.from_map(hop)
    assert (decoded.r1, decoded.entity, decoded.r2) == (_ID, _ID, None)
    assert (decoded.to_map()["r1"], decoded.to_map()["entity"]) == (_ID, _ID)
    for field in ("r1", "r2", "entity"):
        for bad in (list(_ID), _ID[:15], _ID + b"\x00"):
            with pytest.raises(ValueError, match=f"{field} must be a 16-byte identifier"):
                t.RecallTraceHopPath.from_map({**hop, field: bad})


def test_a_space_read_and_a_list_filter_carry_their_id_as_a_16_byte_byte_string() -> None:
    read = {
        "space": _ID,
        "tip": None,
        "coverage": 0,
        "strategy": 0,
        "frames_opened": None,
        "rows_visited": None,
        "rows_scored": None,
        "rows_dropped_dead": None,
        "hits": 0,
        "latency_micros": 0,
        "planned": None,
    }
    decoded = t.RecallTraceSpaceRead.from_map(read)
    assert decoded.space == _ID
    assert decoded.to_map()["space"] == _ID
    for bad in (list(_ID), _ID[:15]):
        with pytest.raises(ValueError, match="space must be a 16-byte identifier"):
            t.RecallTraceSpaceRead.from_map({**read, "space": bad})

    request = t.MemoryListRequest(0, 1, 10, b"", [], entity=_ID).to_map()
    assert request["entity"] == _ID
    assert t.MemoryListRequest.from_map(request).entity == _ID
    for bad in (list(_ID), _ID[:15]):
        with pytest.raises(ValueError, match="entity must be a 16-byte identifier"):
            t.MemoryListRequest.from_map({**request, "entity": bad})


def test_a_byte_vector_takes_either_form_and_any_length() -> None:
    request = t.EntityCreateRequest(
        entity_type_id=1, canonical_name="Ada", aliases=[], attributes_blob=[], session_id=2
    ).to_map()
    for blob in (b"\x01\x02", [1, 2]):
        assert t.EntityCreateRequest.from_map(
            {**request, "attributes_blob": blob}
        ).attributes_blob == [1, 2]
    with pytest.raises(ValueError, match="attributes_blob must be a byte string or an array"):
        t.EntityCreateRequest.from_map({**request, "attributes_blob": [1, 256]})
    assert t.SpaceCreateRequest.from_map({"metadata": b"\x05"}).metadata == [5]
    assert t.SpaceCreateRequest.from_map({}).metadata is None
    with pytest.raises(ValueError, match="metadata must be a byte string"):
        t.SpaceCreateRequest.from_map({"metadata": "x"})


def test_an_id_array_refuses_a_short_id_after_its_cap() -> None:
    body = {"recorded": 0, "unknown": [], "recorded_at_unix_nanos": 0}
    decoded = t.MemoryFeedbackResponse.from_map({**body, "wrong_claims": [_ID, _ID]})
    assert decoded.wrong_claims == [_ID, _ID]
    for bad in (_ID[:15], list(_ID)):
        with pytest.raises(ValueError, match="wrong_claims must be a 16-byte identifier"):
            t.MemoryFeedbackResponse.from_map({**body, "wrong_claims": [_ID, bad]})


def test_an_optional_id_array_is_null_or_an_id_array() -> None:
    body = {"session_filter": None, "kinds": None, "similar_to": None, "spaces": None}
    assert t.SubscriptionFilter.from_map(body).spaces is None
    assert t.SubscriptionFilter.from_map({**body, "spaces": [_ID]}).spaces == [_ID]
    with pytest.raises(ValueError, match="spaces must be a 16-byte identifier"):
        t.SubscriptionFilter.from_map({**body, "spaces": [list(_ID)]})
    with pytest.raises(ValueError, match="spaces must be an array"):
        t.SubscriptionFilter.from_map({**body, "spaces": _ID})
    with pytest.raises(ValueError, match="unknown MemoryKind discriminant: 3"):
        t.SubscriptionFilter.from_map({**body, "kinds": [0, 3]})


# --- statement and relation evidence --------------------------------------------


def test_evidence_is_inline_memory_ids_each_a_16_byte_byte_string() -> None:
    evidence = t.EvidenceRef.inline([_ID, bytes(16)])
    assert evidence.to_cbor_value() == {"Inline": [_ID, bytes(16)]}
    assert t.EvidenceRef.from_cbor_value({"Inline": [_ID]}) == t.EvidenceRef.inline([_ID])
    for bad in ([_ID[:15]], [list(_ID)], [_ID.hex()]):
        with pytest.raises(ValueError, match="must be a 16-byte identifier"):
            t.EvidenceRef.inline(bad)
        with pytest.raises(ValueError, match="must be a 16-byte identifier"):
            t.EvidenceRef.from_cbor_value({"Inline": bad})


def test_evidence_refuses_a_flat_byte_buffer_and_any_form_but_inline() -> None:
    with pytest.raises(TypeError, match="Inline evidence must be a list"):
        t.EvidenceRef("Inline", _ID)
    with pytest.raises(ValueError, match="evidence is Inline"):
        t.EvidenceRef("Overflow", [_ID])
    for bad in ({"Overflow": _ID}, {"Inline": [_ID], "Overflow": _ID}, [_ID]):
        with pytest.raises(ValueError, match="evidence must be a map holding only Inline"):
            t.EvidenceRef.from_cbor_value(bad)


def test_a_statement_object_reference_is_a_16_byte_byte_string() -> None:
    for variant in ("EntityRef", "MemoryRef", "StatementRef"):
        assert t.StatementObject.from_cbor_value({variant: _ID}) == t.StatementObject(variant, _ID)
        for bad in (list(_ID), _ID[:15]):
            with pytest.raises(ValueError, match=f"{variant} must be a 16-byte identifier"):
                t.StatementObject.from_cbor_value({variant: bad})
    with pytest.raises(ValueError, match="unknown statement object variant"):
        t.StatementObject.from_cbor_value({"Overflow": _ID})
