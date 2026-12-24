"""Space state and per-space recall attribution."""

import json
import re
from pathlib import Path

import pytest
from corpus_fixtures import read_body_fixture

from brain_db_sdk.errors import ProtocolError
from brain_db_sdk.wire.cbor import from_cbor, to_cbor
from brain_db_sdk.wire.types import (
    Count,
    ExtractionMode,
    Known,
    RecallResponseFrame,
    RecallTraceCoverage,
    RecallTraceReadStrategy,
    RecallTraceSpaceRead,
    RecallTraceSpaceTip,
    SpaceCounts,
    SpaceStateResponse,
    decode_payload,
    encode_payload,
)

CORPUS = Path(__file__).resolve().parents[3] / "conformance" / "corpus"


def test_space_state_distinguishes_zero_unindexed_and_unknown() -> None:
    zero = Count("exact", 0)
    unindexed = Count("unindexed")
    response = SpaceStateResponse(
        counts=Known.exact(SpaceCounts(zero, unindexed, zero, zero, zero, zero)),
        by_kind=Known.unknown("rebuilding"),
        stored_bytes=Known.unknown("unavailable"),
        stats_epoch=7,
        extraction=ExtractionMode.DISABLED,
    )

    wire = encode_payload(response)
    raw = from_cbor(wire)
    assert raw["counts"]["value"]["memories"] == {"state": "exact", "value": 0}
    assert raw["counts"]["value"]["entities"] == {"state": "unindexed"}
    assert raw["by_kind"] == {"state": "unknown", "reason": "rebuilding"}
    assert raw["extraction"] == "disabled"
    decoded = decode_payload(SpaceStateResponse, wire)
    assert decoded.extraction is ExtractionMode.DISABLED
    assert decoded == response


def space_reads() -> list[RecallTraceSpaceRead]:
    return [
        RecallTraceSpaceRead(
            bytes([7] * 16),
            RecallTraceSpaceTip(2, 300),
            RecallTraceCoverage.BEHIND,
            RecallTraceReadStrategy.RESCORE,
            2,
            300,
            298,
            2,
            3,
            (1 << 64) - 1,
            None,
        ),
        RecallTraceSpaceRead(
            bytes([8] * 16),
            None,
            RecallTraceCoverage.COVERED,
            RecallTraceReadStrategy.SHARED_HNSW,
            None,
            None,
            None,
            None,
            0,
            80,
            None,
        ),
    ]


def test_space_read_types_round_trip() -> None:
    for read in space_reads():
        wire = encode_payload(read)
        assert decode_payload(RecallTraceSpaceRead, wire) == read
        raw = from_cbor(wire)
        assert raw["space"] == list(read.space)
        assert list(raw) == [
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
    tip = RecallTraceSpaceTip((1 << 64) - 1, (1 << 53) + 1)
    assert decode_payload(RecallTraceSpaceTip, encode_payload(tip)) == tip


def test_trace_keeps_two_spaces() -> None:
    frame = decode_payload(RecallResponseFrame, read_body_fixture(CORPUS, "resp_recall_trace"))
    assert frame.trace is not None
    frame.trace.space_reads = space_reads()
    wire = encode_payload(frame)
    decoded = decode_payload(RecallResponseFrame, wire)
    assert decoded.trace is not None
    assert decoded.trace.space_reads == space_reads()
    assert [r.space for r in decoded.trace.space_reads] == [bytes([7] * 16), bytes([8] * 16)]
    assert encode_payload(decoded) == wire
    assert list(from_cbor(wire)["trace"])[:4] == [
        "occurrence",
        "retrievers",
        "space_reads",
        "filter_chain",
    ]


@pytest.mark.parametrize("present", [False, True])
def test_trace_requires_space_reads(present: bool) -> None:
    raw = from_cbor(read_body_fixture(CORPUS, "resp_recall_trace"))
    trace = raw["trace"]
    if present:
        trace["space_reads"] = []
        assert decode_payload(RecallResponseFrame, to_cbor(raw)).trace.space_reads == []
    else:
        del trace["space_reads"]
        with pytest.raises(ProtocolError, match="invalid RecallResponseFrame body") as refusal:
            decode_payload(RecallResponseFrame, to_cbor(raw))
        cause = refusal.value.__cause__
        assert isinstance(cause, KeyError)
        assert cause.args == ("space_reads",)


@pytest.mark.parametrize(
    ("field", "enum_name"),
    [("coverage", "RecallTraceCoverage"), ("strategy", "RecallTraceReadStrategy")],
    ids=["coverage", "strategy"],
)
def test_space_read_rejects_unknown_enum(field: str, enum_name: str) -> None:
    raw = from_cbor(read_body_fixture(CORPUS, "resp_recall_trace"))
    read = space_reads()[0].to_map()
    read[field] = 42
    raw["trace"]["space_reads"] = [read]
    with pytest.raises(ProtocolError, match="invalid RecallResponseFrame body") as refusal:
        decode_payload(RecallResponseFrame, to_cbor(raw))
    cause = refusal.value.__cause__
    assert isinstance(cause, ValueError)
    assert str(cause) == f"unknown {enum_name} discriminant: 42"


def test_coverage_discriminants_round_trip() -> None:
    manifest = json.loads((CORPUS.parent / "protocol.json").read_text())
    variants = manifest["enums"]["RecallTraceCoverage"]["variants"]
    for variant in variants:
        name = re.sub(r"(?<!^)(?=[A-Z])", "_", variant["name"]).upper()
        value = variant["discriminant"]
        assert getattr(RecallTraceCoverage, name) == value
        read = space_reads()[0].to_map()
        read["coverage"] = value
        decoded = decode_payload(RecallTraceSpaceRead, to_cbor(read))
        assert decoded.coverage == value
        assert from_cbor(encode_payload(decoded))["coverage"] == value


@pytest.mark.parametrize("value", [0, 1, 2, 3, 4])
def test_strategy_discriminants_round_trip(value: int) -> None:
    read = space_reads()[0]
    read.strategy = value
    assert decode_payload(RecallTraceSpaceRead, encode_payload(read)).strategy == value
