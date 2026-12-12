"""Per-space recall attribution, using the engine corpus as a frame template."""

from pathlib import Path

import pytest
from corpus_fixtures import read_body_fixture

from brain_db_sdk.wire.cbor import from_cbor, to_cbor
from brain_db_sdk.wire.types import (
    RecallResponseFrame,
    RecallTraceCoverage,
    RecallTraceReadStrategy,
    RecallTraceSpaceRead,
    RecallTraceSpaceTip,
    decode_payload,
    encode_payload,
)

CORPUS = Path(__file__).resolve().parents[3] / "conformance" / "corpus"


def space_reads() -> list[RecallTraceSpaceRead]:
    return [
        RecallTraceSpaceRead(
            bytes([7] * 16),
            RecallTraceSpaceTip(2, 300),
            RecallTraceCoverage.BEHIND,
            RecallTraceReadStrategy.RESCORE,
            2,
            298,
            2,
            3,
            (1 << 64) - 1,
        ),
        RecallTraceSpaceRead(
            bytes([8] * 16),
            None,
            RecallTraceCoverage.COVERED,
            RecallTraceReadStrategy.SHARED_HNSW,
            None,
            None,
            None,
            0,
            80,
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
            "rows_scored",
            "rows_dropped_dead",
            "hits",
            "latency_micros",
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
    assert list(from_cbor(wire)["trace"])[0:3] == ["retrievers", "space_reads", "filter_chain"]


@pytest.mark.parametrize("present", [False, True])
def test_trace_absent_or_empty_space_reads(present: bool) -> None:
    raw = from_cbor(read_body_fixture(CORPUS, "resp_recall_trace"))
    if present:
        raw["trace"]["space_reads"] = []
    else:
        del raw["trace"]["space_reads"]
    frame = decode_payload(RecallResponseFrame, to_cbor(raw))
    assert frame.trace is not None
    assert frame.trace.space_reads == []


@pytest.mark.parametrize("field", ["coverage", "strategy"])
def test_space_read_preserves_unknown_enum(field: str) -> None:
    raw = from_cbor(read_body_fixture(CORPUS, "resp_recall_trace"))
    read = space_reads()[0].to_map()
    read[field] = 42
    raw["trace"]["space_reads"] = [read]
    # Retriever status is an existing example of Python's raw-int policy.
    raw["trace"]["retrievers"][0]["status"] = 42
    frame = decode_payload(RecallResponseFrame, to_cbor(raw))
    assert frame.trace is not None
    assert getattr(frame.trace.space_reads[0], field) == frame.trace.retrievers[0].status == 42
    redecoded = decode_payload(RecallResponseFrame, encode_payload(frame))
    assert getattr(redecoded.trace.space_reads[0], field) == 42


@pytest.mark.parametrize("value", [0, 1, 2, 3, 255])
def test_coverage_discriminants_round_trip(value: int) -> None:
    read = space_reads()[0]
    read.coverage = value
    assert decode_payload(RecallTraceSpaceRead, encode_payload(read)).coverage == value


@pytest.mark.parametrize("value", [0, 1, 2, 3, 4, 255])
def test_strategy_discriminants_round_trip(value: int) -> None:
    read = space_reads()[0]
    read.strategy = value
    assert decode_payload(RecallTraceSpaceRead, encode_payload(read)).strategy == value
