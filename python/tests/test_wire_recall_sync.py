"""A recall frame names every degradation brain-db reports, and a space read in
its trace carries the rows it visited and the access path its plan chose.

``RecallDegradedWire`` is closed at ``SLOTS_PARTIAL`` (4),
``RecallTraceVectorPath`` at ``IVF`` (3) and
``RecallTraceVectorRegime`` at ``DEEPENED`` (4); a larger discriminant is
refused. Space reads keep brain-db's field order, with measured disk IVF work
following ``planned`` when the probe runs."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from corpus_fixtures import read_body_fixture

from brain_db_sdk.errors import ProtocolError
from brain_db_sdk.wire import types as t
from brain_db_sdk.wire.cbor import from_cbor, to_cbor
from brain_db_sdk.wire.types import decode_payload, encode_payload

CORPUS = Path(__file__).resolve().parents[2] / "conformance" / "corpus"


def _recall_frame(name: str = "resp_recall") -> dict[str, Any]:
    frame = decode_payload(t.RecallResponseFrame, read_body_fixture(CORPUS, name))
    value = from_cbor(encode_payload(frame))
    assert isinstance(value, dict)
    return value


def _traced_frame(read: dict[str, Any]) -> dict[str, Any]:
    value = _recall_frame("resp_recall_trace")
    value["trace"]["space_reads"] = [read]
    return value


def _read_refusal(read: dict[str, Any]) -> str:
    return _refusal(t.RecallResponseFrame, _traced_frame(read))


def _refusal(payload: type, value: object) -> str:
    with pytest.raises(ProtocolError) as refused:
        decode_payload(payload, to_cbor(value))
    return str(refused.value.__cause__)


@pytest.mark.parametrize(
    ("code", "member"),
    [
        (2, t.RecallDegradedWire.SEMANTIC_PARTIAL),
        (3, t.RecallDegradedWire.SEMANTIC_APPROXIMATE),
        (4, t.RecallDegradedWire.SLOTS_PARTIAL),
    ],
)
def test_a_partial_or_approximate_read_decodes_with_its_code(code: int, member: int) -> None:
    assert member == code
    value = _recall_frame()
    value["degraded"] = code
    frame = decode_payload(t.RecallResponseFrame, to_cbor(value))
    assert frame.degraded == code
    assert from_cbor(encode_payload(frame))["degraded"] == code
    assert t.RecallAnswer.from_frames([frame]).degraded == code


def test_a_degradation_past_slots_partial_is_refused() -> None:
    value = _recall_frame()
    value["degraded"] = 5
    assert "RecallDegradedWire" in _refusal(t.RecallResponseFrame, value)


def _plan(path: int, regime: int = t.RecallTraceVectorRegime.UNFILTERED) -> t.RecallTraceVectorPlan:
    return t.RecallTraceVectorPlan(
        path,
        regime,
        64 if path == t.RecallTraceVectorPath.ANN else None,
        300,
        9000,
        4000,
        True,
    )


def _read(planned: t.RecallTraceVectorPlan | None) -> t.RecallTraceSpaceRead:
    return t.RecallTraceSpaceRead(
        bytes([7] * 16),
        t.RecallTraceSpaceTip(2, 300),
        t.RecallTraceCoverage.BEHIND,
        t.RecallTraceReadStrategy.RESCORE,
        2,
        300,
        298,
        2,
        3,
        80,
        planned,
    )


SPACE_READ_KEYS = [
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
PLAN_KEYS = ["path", "regime", "ef", "rows", "estimate_micros", "share_micros", "index_wanted"]


@pytest.mark.parametrize(
    ("code", "path"),
    [
        (0, t.RecallTraceVectorPath.EXACT),
        (1, t.RecallTraceVectorPath.ANN),
        (2, t.RecallTraceVectorPath.EXACT_BOUNDED),
    ],
)
def test_a_planned_space_read_decodes_for_each_path(code: int, path: int) -> None:
    assert path == code
    read = _read(_plan(path))
    wire = encode_payload(read)
    raw = from_cbor(wire)
    assert list(raw) == SPACE_READ_KEYS
    assert raw["rows_visited"] == 300
    assert list(raw["planned"]) == PLAN_KEYS
    assert raw["planned"]["path"] == code
    assert raw["planned"]["index_wanted"] is True
    decoded = decode_payload(t.RecallTraceSpaceRead, wire)
    assert decoded == read
    assert decoded.planned is not None
    assert decoded.planned.path == code
    frame = decode_payload(t.RecallResponseFrame, to_cbor(_traced_frame(raw)))
    assert frame.trace is not None
    assert frame.trace.space_reads == [read]


def test_an_unplanned_space_read_keeps_planned_and_rows_visited_null() -> None:
    read = _read(None)
    read.rows_visited = None
    raw = from_cbor(encode_payload(read))
    assert list(raw) == SPACE_READ_KEYS
    assert raw["planned"] is None
    assert raw["rows_visited"] is None
    assert decode_payload(t.RecallTraceSpaceRead, to_cbor(raw)) == read


def test_absent_planned_and_rows_visited_keys_decode_as_none() -> None:
    raw = from_cbor(encode_payload(_read(None)))
    del raw["planned"]
    del raw["rows_visited"]
    decoded = decode_payload(t.RecallTraceSpaceRead, to_cbor(raw))
    assert decoded.planned is None
    assert decoded.rows_visited is None


def _ivf_body() -> bytes:
    return read_body_fixture(CORPUS.parent / "recall-ivf", "resp_recall_trace_ivf")


def _ivf_read() -> dict[str, Any]:
    return from_cbor(_ivf_body())["trace"]["space_reads"][0]


def test_a_traced_recall_carries_disk_ivf_work_and_the_plan_without_a_probe_beam() -> None:
    body = _ivf_body()
    frame = decode_payload(t.RecallResponseFrame, body)
    assert frame.trace is not None
    (read,) = frame.trace.space_reads
    assert read.planned is not None
    assert read.planned.path == t.RecallTraceVectorPath.IVF
    assert read.planned.ef is None
    assert read.strategy == t.RecallTraceReadStrategy.DISK_IVF
    work = read.disk_ivf
    assert work is not None
    assert work.chunks_erased == 1
    assert work.cache_temperature == t.RecallTraceIvfCacheTemperature.MIXED
    assert work.bytes_read == (1 << 64) - 1
    assert work.io_wait_us == (1 << 53) + 1
    assert work.hop_us == 0
    assert work.complete is False
    assert encode_payload(frame) == body


def test_disk_ivf_work_must_accompany_the_executed_disk_ivf_strategy() -> None:
    missing = _ivf_read()
    del missing["disk_ivf"]
    assert "disk_ivf" in _read_refusal(missing)
    assert "disk_ivf" in _read_refusal({**_ivf_read(), "strategy": 0})
    assert "RecallTraceReadStrategy" in _read_refusal({**missing, "strategy": 6})


def test_disk_ivf_work_requires_typed_counters_cache_temperature_and_completion() -> None:
    for key, value, refusal in (
        ("bytes_read", -1, "bytes_read"),
        ("bytes_read", 0.5, "bytes_read"),
        ("bytes_read", 1 << 64, "bytes_read"),
        ("cache_temperature", 4, "RecallTraceIvfCacheTemperature"),
        ("complete", 1, "complete"),
    ):
        read = _ivf_read()
        read["disk_ivf"][key] = value
        assert refusal in _read_refusal(read)
    read = _ivf_read()
    del read["disk_ivf"]["lists_read"]
    assert "lists_read" in _read_refusal(read)

    for code, temperature in (
        (0, t.RecallTraceIvfCacheTemperature.UNOBSERVED),
        (1, t.RecallTraceIvfCacheTemperature.COLD),
        (2, t.RecallTraceIvfCacheTemperature.MIXED),
        (3, t.RecallTraceIvfCacheTemperature.WARM),
    ):
        read = _ivf_read()
        read["disk_ivf"].update(cache_temperature=code, complete=True)
        wire = to_cbor(read)
        decoded = decode_payload(t.RecallTraceSpaceRead, wire)
        assert decoded.disk_ivf is not None
        assert decoded.disk_ivf.cache_temperature == temperature
        assert decoded.disk_ivf.complete is True
        assert decoded.disk_ivf.chunks_erased == 1
        assert encode_payload(decoded) == wire


@pytest.mark.parametrize("code", [4, 42])
def test_an_unknown_vector_path_is_refused(code: int) -> None:
    raw = from_cbor(encode_payload(_read(_plan(t.RecallTraceVectorPath.EXACT))))
    raw["planned"]["path"] = code
    assert "RecallTraceVectorPath" in _read_refusal(raw)


@pytest.mark.parametrize(
    ("key", "value", "refusal"),
    [
        ("ef", 1 << 32, "ef"),
        ("rows", -1, "rows"),
        ("index_wanted", 1, "index_wanted"),
    ],
)
def test_a_plan_field_of_the_wrong_type_is_refused(key: str, value: object, refusal: str) -> None:
    raw = from_cbor(encode_payload(_read(_plan(t.RecallTraceVectorPath.ANN))))
    raw["planned"][key] = value
    assert refusal in _read_refusal(raw)


@pytest.mark.parametrize(
    ("code", "regime"),
    [
        (0, t.RecallTraceVectorRegime.UNFILTERED),
        (1, t.RecallTraceVectorRegime.SCAN_FILTERED),
        (2, t.RecallTraceVectorRegime.OVER_MATCHES),
        (3, t.RecallTraceVectorRegime.MATCH_AWARE),
        (4, t.RecallTraceVectorRegime.DEEPENED),
    ],
)
def test_a_planned_space_read_decodes_for_each_regime(code: int, regime: int) -> None:
    assert regime == code
    read = _read(_plan(t.RecallTraceVectorPath.EXACT, regime))
    wire = encode_payload(read)
    assert from_cbor(wire)["planned"]["regime"] == code
    decoded = decode_payload(t.RecallTraceSpaceRead, wire)
    assert decoded == read
    assert decoded.planned is not None
    assert decoded.planned.regime == code


@pytest.mark.parametrize("code", [5, 42])
def test_an_unknown_vector_regime_is_refused(code: int) -> None:
    raw = from_cbor(encode_payload(_read(_plan(t.RecallTraceVectorPath.EXACT))))
    raw["planned"]["regime"] = code
    assert "RecallTraceVectorRegime" in _read_refusal(raw)


def test_a_plan_without_its_regime_is_refused() -> None:
    raw = from_cbor(encode_payload(_read(_plan(t.RecallTraceVectorPath.ANN))))
    del raw["planned"]["regime"]
    assert "regime" in _read_refusal(raw)


def test_a_plan_without_index_wanted_is_refused() -> None:
    raw = from_cbor(encode_payload(_read(_plan(t.RecallTraceVectorPath.ANN))))
    del raw["planned"]["index_wanted"]
    assert "index_wanted" in _read_refusal(raw)


def test_rows_visited_of_the_wrong_type_is_refused() -> None:
    raw = from_cbor(encode_payload(_read(None)))
    raw["rows_visited"] = -1
    assert "rows_visited" in _read_refusal(raw)
