"""A memory inspect body carries the engine's assertion evidence: the time and
citation of each assertion behind a stored claim or relation, a claim with no
stated validity, a filler that names no individual (``generic``), a compose
refusal located at any fact field the engine can name (a role's identity or
members, a predicate's known sense, a time rule), and a compose stage the
model declined.

The ``conformance/brain-encoded`` fixtures are bodies Brain's own serde accepted and
re-encoded (brain-protocol ``MemoryInspectResponse``, brain-db b3c808b7), so
these tests decode the bytes the engine sends."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from brain_db_sdk.errors import ProtocolError
from brain_db_sdk.wire import types as t
from brain_db_sdk.wire.cbor import from_cbor, to_cbor
from brain_db_sdk.wire.types import decode_payload, encode_payload

ENCODED = Path(__file__).resolve().parents[3] / "conformance" / "brain-encoded"


def _bytes(name: str) -> bytes:
    return (ENCODED / f"{name.replace('_', '-')}.cbor").read_bytes()


def _decode(body: bytes) -> t.MemoryInspectResponse:
    inspected = decode_payload(t.MemoryInspectResponse, body)
    assert from_cbor(encode_payload(inspected)) == from_cbor(body)
    return inspected


def _refused(raw: dict[str, Any]) -> str:
    with pytest.raises(ProtocolError, match="invalid MemoryInspectResponse body") as refused:
        decode_payload(t.MemoryInspectResponse, to_cbor(raw))
    return repr(refused.value.__cause__)


def test_a_stored_claim_and_relation_carry_each_supporting_assertions_time() -> None:
    inspected = _decode(_bytes("memory_inspect_assertion_evidence"))
    assert inspected.statements is not None and inspected.relations is not None
    dated, undated = inspected.statements.rows
    projected, superseded = inspected.relations.rows
    assert dated.valid_from is None and dated.valid_to is None
    assert undated.valid_from == 1700000000000000000 and undated.assertion_times == []
    assert superseded.valid_to == 1700000000000000001 and superseded.assertion_times == []
    assert dated.assertion_times == projected.assertion_times

    times = dated.assertion_times
    assert [time.assertion_id["ordinal"] for time in times] == [1, 2, 3, 4, 5]
    assert all(time.citation == {"start": 0, "end": 5} for time in times)
    stated = [time.time for time in times[:4]]
    assert all(isinstance(time, t.StatedAssertionTime) for time in stated)
    assert [time.axis for time in stated] == ["occurred", "valid", "recorded", "occurred"]
    anchors = [time.anchor for time in stated if isinstance(time, t.StatedAssertionTime)]
    assert anchors[0] == "absolute"
    assert "source_created" in anchors[1] and anchors[2] == {"source_recorded": None}
    assert anchors[3] == {"assertion": {"ordinal": 1, "relation": "after"}}
    assert times[4].time == t.UnknownAssertionTime("valid")


def test_a_filler_that_names_no_individual_reads_as_generic() -> None:
    inspected = _decode(_bytes("memory_inspect_assertion_evidence"))
    assert inspected.assertion_inspect is not None
    subject = inspected.assertion_inspect.assertions.rows[0].roles[0]
    assert subject["reference"] == {
        "span": {"start": 0, "end": 5},
        "label": "described",
        "resolution": {"basis": "generic"},
    }


def test_a_compose_refusal_names_any_field_the_engine_locates() -> None:
    inspected = _decode(_bytes("memory_inspect_assertion_evidence"))
    assert inspected.assertion_inspect is not None
    compose = inspected.assertion_inspect.receipt.compose
    assert isinstance(compose, dict) and "completed" in compose
    rows = compose["completed"]["outcomes"].rows
    paths = [row["outcome"]["rejected"]["path"] for row in rows[1:]]
    assert paths == [
        "facts[0].roles[1].identity",
        "facts[0].roles[0].members",
        "facts[0].roles[2].known",
        "facts[1].predicate.known",
        "facts[1].predicate.text",
        "facts[2].holding",
        "facts[2].time.rule",
        "facts[2].time.approximate",
        "facts[2].value_time.rule",
        "facts[2].value_time.approximate",
        "facts[3].roles[0].holder",
        "facts[3].roles[0].class",
        "facts[3].roles[0].quantity",
        "facts[3].roles[0].flag",
        "facts[4].circumstances[0].quantity",
        "facts[511].circumstances[65535].quantity",
    ]


def test_a_declined_composition_reads_as_a_failed_compose_stage() -> None:
    inspected = _decode(_bytes("memory_inspect_compose_declined"))
    assert inspected.assertion_inspect is not None
    assert inspected.assertion_inspect.receipt.compose == {"failed": "declined"}
    assert inspected.assertion_inspect.receipt.admit == "not_run"


@pytest.mark.parametrize(
    "path",
    [
        "facts[0].identity",
        "facts[0].members",
        "facts[0].circumstances[0].identity",
        "facts[0].property.identity",
        "facts[0].roles[0].holder.members",
        "facts[512].roles[0].identity",
    ],
)
def test_a_compose_refusal_outside_the_engines_field_grammar_is_refused(path: str) -> None:
    raw = from_cbor(_bytes("memory_inspect_assertion_evidence"))
    rows = raw["assertion_inspect"]["receipt"]["compose"]["completed"]["outcomes"]["rows"]
    rows[1]["outcome"]["rejected"]["path"] = path
    assert "invalid compose fact field path" in _refused(raw)


def test_the_retired_unresolved_basis_is_refused() -> None:
    raw = from_cbor(_bytes("memory_inspect_assertion_evidence"))
    role = raw["assertion_inspect"]["assertions"]["rows"][0]["roles"][0]
    role["reference"]["resolution"] = {"basis": "unresolved"}
    assert "unresolved" in _refused(raw)


@pytest.mark.parametrize(
    ("stage", "failure"),
    [("detect", "declined"), ("detect", "unavailable"), ("compose", "refused")],
)
def test_a_stage_failure_the_stage_cannot_report_is_refused(stage: str, failure: str) -> None:
    raw = from_cbor(_bytes("memory_inspect_compose_declined"))
    raw["assertion_inspect"]["receipt"][stage] = {"failed": failure}
    assert failure in _refused(raw)


def test_an_assertion_time_outside_its_shape_is_refused() -> None:
    raw = from_cbor(_bytes("memory_inspect_assertion_evidence"))
    row = raw["statements"]["rows"][0]
    row["assertion_times"][0]["time"]["stated"]["axis"] = "event"
    assert "event" in _refused(raw)
