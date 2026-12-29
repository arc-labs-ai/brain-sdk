"""A recall frame carries the graph paths a cue's chain of relations walked:
a complete path answers with its last edge's far end, a partial one answers
nothing and says why the walk stopped. Decoding refuses a path whose
completion disagrees with its edges, answer or order, and every path list is
capped."""

from __future__ import annotations

import copy
import dataclasses
import math
from pathlib import Path
from typing import Any

import pytest
from corpus_fixtures import read_body_fixture

from brain_db_sdk.errors import ProtocolError
from brain_db_sdk.wire import types as t
from brain_db_sdk.wire.cbor import from_cbor, to_cbor
from brain_db_sdk.wire.types import decode_payload, encode_payload

CORPUS = Path(__file__).resolve().parents[3] / "conformance" / "corpus"

MARIA = t.EntityRef(bytes([1]) * 16, "Maria", "person")
BRANDT = t.EntityRef(bytes([2]) * 16, "Dr. Lena Brandt", "person")
APIXABAN = t.EntityRef(bytes([3]) * 16, "apixaban", "drug")


def _read_bin(name: str) -> bytes:
    return read_body_fixture(CORPUS, name)


def _entity_value(entity: t.EntityRef) -> t.ClaimEntityValue:
    return t.ClaimEntityValue(entity, [])


def _edge(from_: t.EntityRef, to: t.ClaimValue, memory_id: int) -> t.PathEdge:
    return t.PathEdge(
        evidence=t.PathEdgeClaimEvidence(bytes([0x5A]) * 16),
        relation=t.ClaimRelation("prescribes", "sense"),
        direction="forward",
        from_=from_,
        to=to,
        memories=[t.PathMemory(memory_id, "Dr. Lena Brandt prescribes apixaban.")],
    )


def _anchor() -> t.PathAnchor:
    return t.PathAnchor(MARIA, 0, ambiguous=False)


def _chain_edges() -> tuple[t.PathEdge, t.PathEdge]:
    return (
        _edge(MARIA, _entity_value(BRANDT), 7),
        _edge(BRANDT, _entity_value(APIXABAN), 8),
    )


def _chain_paths() -> list[t.PathView]:
    seen, prescribes = _chain_edges()
    complete = t.PathView(
        _anchor(), [seen, prescribes], prescribes.to, "complete", 0.375, truncated_steps=0
    )
    partial = t.PathView(
        _anchor(), [seen], None, t.PathPartial(1, 2, "no_edge"), 0.625, truncated_steps=1
    )
    return [complete, partial]


def _frame_with_paths() -> t.RecallResponseFrame:
    frame = decode_payload(t.RecallResponseFrame, _read_bin("resp_recall"))
    frame.paths = _chain_paths()
    return frame


def _encoded(frame: t.RecallResponseFrame) -> dict[str, Any]:
    value = from_cbor(encode_payload(frame))
    assert isinstance(value, dict)
    return value


def _decodes(frame: dict[str, Any]) -> t.RecallResponseFrame:
    return decode_payload(t.RecallResponseFrame, to_cbor(frame))


def _decode_error(frame: dict[str, Any], bound: type[t.EvidenceBoundError] | None = None) -> str:
    with pytest.raises(ProtocolError) as refused:
        _decodes(frame)
    cause = refused.value.__cause__
    if bound is not None:
        assert isinstance(cause, bound)
    return str(cause)


def test_recall_paths_round_trip_and_the_answer_is_the_last_edges_far_end() -> None:
    frame = _frame_with_paths()
    complete, partial = frame.paths
    assert complete.answer == _entity_value(APIXABAN)
    assert complete.is_complete
    assert partial.answer is None
    assert not partial.is_complete
    assert partial.completion == t.PathPartial(1, 2, "no_edge")

    value = _encoded(frame)
    keys = list(value)
    assert keys[keys.index("sets") + 1] == "paths"
    wire_complete, wire_partial = value["paths"]
    assert wire_complete["completion"] == "complete"
    assert wire_partial["completion"] == {"partial": {"reached": 1, "of": 2, "stop": "no_edge"}}
    assert "answer" not in wire_partial, "a partial path omits its answer"
    assert wire_complete["edges"][0]["from"] == MARIA.to_map()
    assert _decodes(value) == frame
    assert encode_payload(_decodes(value)) == encode_payload(frame)

    assert t.RecallAnswer.from_frames([frame]).paths == frame.paths


def test_a_frame_without_paths_omits_the_key_and_reads_as_empty() -> None:
    frame = decode_payload(t.RecallResponseFrame, _read_bin("resp_recall"))
    assert frame.paths == []
    assert "paths" not in _encoded(frame)
    assert t.RecallAnswer.from_frames([frame]).paths == []
    assert t.RecallAnswer.from_frames([]).paths == []


def test_a_path_without_truncated_steps_reads_as_none_truncated() -> None:
    value = _encoded(_frame_with_paths())
    del value["paths"][0]["truncated_steps"]
    assert _decodes(value).paths[0].truncated_steps == 0


def test_every_path_completion_direction_and_stop_round_trips() -> None:
    seen, _ = _chain_edges()
    backward = dataclasses.replace(
        seen, direction="backward", memories=[t.PathMemory((1 << 128) - 1, None)]
    )
    for stop in ("deadline", "rows", "no_edge"):
        path = t.PathView(_anchor(), [backward], None, t.PathPartial(1, 3, stop), 0.0)
        wire = from_cbor(to_cbor(path.to_map()))
        assert isinstance(wire, dict)
        assert wire["completion"]["partial"]["stop"] == stop
        assert wire["edges"][0]["direction"] == "backward"
        assert wire["edges"][0]["memories"] == [{"memory_id": (1 << 128) - 1, "quote": None}]
        assert t.PathView.from_map(wire) == path

    kind_mismatch = t.PathView(
        t.PathAnchor(MARIA, 1, ambiguous=True),
        [seen],
        None,
        t.PathPartial(1, 1, "kind_mismatch"),
        0.5,
    )
    wire = from_cbor(to_cbor(kind_mismatch.to_map()))
    assert isinstance(wire, dict)
    assert wire["completion"] == {"partial": {"reached": 1, "of": 1, "stop": "kind_mismatch"}}
    assert wire["anchor"] == {"entity": MARIA.to_map(), "operand": 1, "ambiguous": True}
    assert t.PathView.from_map(wire) == kind_mismatch


def test_a_path_whose_completion_disagrees_with_its_edges_is_refused() -> None:
    seen, prescribes = _chain_edges()
    edges = [seen, prescribes]
    refused: list[tuple[str, dict[str, Any]]] = [
        (
            "partial claiming more relations than it reached",
            {"edges": edges, "answer": None, "completion": t.PathPartial(1, 3, "deadline")},
        ),
        (
            "complete without edges",
            {"edges": [], "answer": None, "completion": "complete"},
        ),
        (
            "complete without an answer",
            {"edges": edges, "answer": None, "completion": "complete"},
        ),
        (
            "complete answering other than its far end",
            {"edges": edges, "answer": t.ClaimLiteralValue("warfarin"), "completion": "complete"},
        ),
        (
            "partial with an answer",
            {"edges": [seen], "answer": seen.to, "completion": t.PathPartial(1, 2, "rows")},
        ),
        (
            "every relation reached without a kind mismatch",
            {"edges": [seen], "answer": None, "completion": t.PathPartial(1, 1, "no_edge")},
        ),
        (
            "not finite score",
            {"edges": edges, "answer": prescribes.to, "completion": "complete", "score": math.nan},
        ),
        (
            "more truncated steps than edges",
            {
                "edges": edges,
                "answer": prescribes.to,
                "completion": "complete",
                "truncated_steps": 3,
            },
        ),
    ]
    for case, fields in refused:
        args: dict[str, Any] = {"anchor": _anchor(), "score": 0.25, **fields}
        with pytest.raises(t.PathShape, match="completion disagrees"):
            t.PathView(**args)
        wire = {
            "anchor": _anchor().to_map(),
            "edges": [edge.to_map() for edge in args["edges"]],
            "completion": (
                args["completion"].to_map()
                if isinstance(args["completion"], t.PathPartial)
                else args["completion"]
            ),
            "score": args["score"],
            "truncated_steps": args.get("truncated_steps", 0),
        }
        if args["answer"] is not None:
            wire["answer"] = args["answer"].to_map()
        value = _encoded(_frame_with_paths())
        value["paths"] = [wire]
        assert "completion disagrees" in _decode_error(value, t.PathShape), case


def test_a_frame_refuses_paths_out_of_order() -> None:
    reversed_groups = _encoded(_frame_with_paths())
    reversed_groups["paths"].reverse()
    assert "complete paths before partial ones" in _decode_error(reversed_groups, t.PathShape)

    complete, _ = _chain_paths()
    weaker = dataclasses.replace(complete, score=0.25)
    rising = _encoded(_frame_with_paths())
    rising["paths"] = [weaker.to_map(), complete.to_map()]
    assert "descending score" in _decode_error(rising, t.PathShape)
    rising["paths"].reverse()
    assert [path.score for path in _decodes(rising).paths] == [0.375, 0.25]


@pytest.mark.parametrize(
    ("location", "value", "refusal"),
    [
        (("completion",), "partial", "'partial'"),
        (("completion",), {"finished": {}}, "'finished'"),
        (("completion",), {"partial": {"reached": 1, "of": 2, "stop": "timeout"}}, "'timeout'"),
        (("edges", 0, "direction"), "sideways", "'sideways'"),
        (("weight",), 1, "'weight'"),
        (("anchor", "rank"), 1, "'rank'"),
        (("edges", 0, "memories", 0, "score"), 1, "'score'"),
    ],
)
def test_an_unknown_path_variant_or_field_is_refused(
    location: tuple[Any, ...], value: object, refusal: str
) -> None:
    frame = _encoded(_frame_with_paths())
    target: Any = frame["paths"][0]
    for key in location[:-1]:
        target = target[key]
    target[location[-1]] = value
    assert refusal in _decode_error(frame)


def test_path_lists_are_capped_per_frame_path_and_edge() -> None:
    base = _encoded(_frame_with_paths())
    partial = base["paths"][1]

    at_cap = copy.deepcopy(base)
    at_cap["paths"] = [copy.deepcopy(partial) for _ in range(t.MAX_PATHS)]
    assert len(_decodes(at_cap).paths) == t.MAX_PATHS == 6
    over = copy.deepcopy(base)
    over["paths"] = [copy.deepcopy(partial) for _ in range(t.MAX_PATHS + 1)]
    assert "at most 6" in _decode_error(over)

    seen, _ = _chain_edges()
    eight = t.PathView(_anchor(), [seen] * t.MAX_PATH_EDGES, seen.to, "complete", 0.5)
    assert len(eight.edges) == t.MAX_PATH_EDGES == 8
    with pytest.raises(ValueError, match="at most 8"):
        t.PathView(_anchor(), [seen] * 9, seen.to, "complete", 0.5)
    nine_edges = copy.deepcopy(base)
    nine_edges["paths"][0]["edges"] = [seen.to_map()] * 9
    assert "at most 8" in _decode_error(nine_edges)

    memory = t.PathMemory(1, None)
    assert len(dataclasses.replace(seen, memories=[memory] * 2).memories) == t.MAX_EDGE_MEMORIES
    with pytest.raises(ValueError, match="at most 2"):
        dataclasses.replace(seen, memories=[memory] * 3)
    three_memories = copy.deepcopy(base)
    three_memories["paths"][0]["edges"][0]["memories"] = [memory.to_map()] * 3
    assert "at most 2" in _decode_error(three_memories)


def test_a_path_memory_quote_over_160_bytes_is_refused() -> None:
    exact = "é" * 80
    assert t.PathMemory(1, exact).quote == exact
    frame = _encoded(_frame_with_paths())
    frame["paths"][0]["edges"][0]["memories"][0]["quote"] = exact + "a"
    assert "161-byte quote exceeds 160 bytes" in _decode_error(frame)


def _walk() -> t.RecallTraceWalk:
    return t.RecallTraceWalk(
        depths=[t.RecallTraceWalkDepth(64, 12, 3, 1, 0)],
        refused=t.RecallTraceWalkRefusals(1, 2, 3, 4, 5, 6),
        cycles_skipped=1,
        witness_rejects=2,
        stop=t.RecallTraceWalkStop("deadline", 2),
        reads=9,
        elapsed_us=1_250,
        slowest_read_us=400,
        paths=[t.RecallTraceWalkPath(complete=True, reserved=2), t.RecallTraceWalkPath(False, 0)],
    )


def test_a_traced_recall_records_its_graph_walk() -> None:
    frame = decode_payload(t.RecallResponseFrame, _read_bin("resp_recall_trace"))
    assert frame.trace is not None
    assert frame.trace.walk is None, "a recall that planned no chain carries no walk"
    assert "walk" not in _encoded(frame)["trace"]

    frame.trace.walk = _walk()
    frame.degraded = t.RecallDegradedWire.GRAPH_WALK
    value = _encoded(frame)
    assert list(value["trace"])[-1] == "walk"
    assert value["trace"]["walk"]["stop"] == {"reason": "deadline", "depth": 2}
    assert value["trace"]["walk"]["refused"]["out_of_window"] == 6
    assert value["degraded"] == 1
    decoded = _decodes(value)
    assert decoded.trace is not None
    assert decoded.trace.walk == _walk()
    assert decoded.degraded == t.RecallDegradedWire.GRAPH_WALK

    value["trace"]["walk"]["stop"] = None
    stopless = _decodes(value)
    assert stopless.trace is not None
    assert stopless.trace.walk is not None
    assert stopless.trace.walk.stop is None


@pytest.mark.parametrize(
    ("location", "value", "refusal"),
    [
        (("stop", "reason"), "timeout", "'timeout'"),
        (("depths", 0, "skipped"), 1, "'skipped'"),
        (("refused", "expired"), 1, "'expired'"),
        (("paths", 0, "score"), 1, "'score'"),
        (("budget",), 1, "'budget'"),
    ],
)
def test_a_graph_walk_refuses_an_unknown_stop_or_field(
    location: tuple[Any, ...], value: object, refusal: str
) -> None:
    frame = decode_payload(t.RecallResponseFrame, _read_bin("resp_recall_trace"))
    assert frame.trace is not None
    frame.trace.walk = _walk()
    encoded = _encoded(frame)
    target: Any = encoded["trace"]["walk"]
    for key in location[:-1]:
        target = target[key]
    target[location[-1]] = value
    assert refusal in _decode_error(encoded)


def test_a_degraded_discriminant_past_slots_partial_is_refused() -> None:
    value = _encoded(_frame_with_paths())
    value["degraded"] = 5
    assert "RecallDegradedWire" in _decode_error(value)


def test_a_premise_held_only_by_another_subject_is_unknown_with_other_holder() -> None:
    assert t.PremiseUnknownWire.OTHER_HOLDER == 5
    premise = {
        "state": t.PremiseStateWire.UNKNOWN,
        "asked": [MARIA.id],
        "found": [BRANDT.id],
        "unknown": t.PremiseUnknownWire.OTHER_HOLDER,
        "claims": [],
        "memories": [],
    }
    value = _encoded(_frame_with_paths())
    value["premise"] = premise
    decoded = _decodes(value).premise
    assert decoded is not None
    assert decoded.unknown == t.PremiseUnknownWire.OTHER_HOLDER
    assert decoded.found == [BRANDT.id]
    value["premise"] = {**premise, "unknown": 6}
    assert "PremiseUnknownWire" in _decode_error(value)


def test_a_path_edge_names_the_claim_or_the_projected_relation_it_crossed() -> None:
    def role(slot: str) -> dict[str, Any]:
        return {"slot": slot}

    relation = {
        "assertion_relation": {
            "relation_id": bytes([0x3C]) * 16,
            "from_role": role("subject"),
            "to_role": role("object"),
            "time": {"unknown": {"axis": "occurred"}},
        }
    }
    frame = _encoded(_frame_with_paths())
    frame["paths"][0]["edges"][0]["evidence"] = relation
    decoded = _decodes(frame)
    projected = decoded.paths[0].edges[0].evidence
    assert isinstance(projected, t.AssertionPathEdge), projected
    assert projected.relation_id == bytes([0x3C]) * 16
    assert projected.from_role.slot == "subject"
    assert projected.to_role.slot == "object"
    assert projected.time == t.UnknownAssertionTime("occurred")
    claim = decoded.paths[0].edges[1].evidence
    assert claim == t.PathEdgeClaimEvidence(bytes([0x5A]) * 16)
    assert _encoded(decoded) == frame


def test_a_path_edge_without_evidence_or_with_a_bare_statement_is_refused() -> None:
    frame = _encoded(_frame_with_paths())
    edge = frame["paths"][0]["edges"][0]
    edge["statement"] = edge.pop("evidence")["claim"]["statement_id"]
    assert "statement" in _decode_error(frame)


@pytest.mark.parametrize(
    "slot",
    [
        "object",
        "recipient",
        "participant",
        "destination",
        "location",
        "origin",
        "subject",
        "content",
        "about",
        "time",
        "reason",
        "manner",
        "condition",
        "quantity",
    ],
)
def test_a_projected_relation_end_decodes_every_participant_slot(slot: str) -> None:
    stated = {
        "stated": {
            "axis": "valid",
            "bounds": {"start": {"known": {"Instant": 10}}, "end": "open"},
            "precision": "Day",
            "approximate": True,
            "anchor": {"source_recorded": None},
        }
    }
    frame = _encoded(_frame_with_paths())
    frame["paths"][0]["edges"][0]["evidence"] = {
        "assertion_relation": {
            "relation_id": bytes([0x3C]) * 16,
            "from_role": {"slot": slot},
            "to_role": {"slot": "qualifier", "name": "dosage"},
            "time": stated,
        }
    }
    decoded = _decodes(frame)
    projected = decoded.paths[0].edges[0].evidence
    assert isinstance(projected, t.AssertionPathEdge)
    assert projected.from_role == t.RelationRole(slot)  # type: ignore[arg-type]
    assert projected.to_role == t.RelationRole("qualifier", "dosage")
    assert projected.time == t.StatedAssertionTime(
        "valid",
        t.AssertionTimeBounds({"known": {"Instant": 10}}, "open"),
        "Day",
        True,
        {"source_recorded": None},
    )
    assert _encoded(decoded) == frame


def test_an_unknown_relation_slot_is_refused() -> None:
    frame = _encoded(_frame_with_paths())
    frame["paths"][0]["edges"][0]["evidence"] = {
        "assertion_relation": {
            "relation_id": bytes([0x3C]) * 16,
            "from_role": {"slot": "instrument"},
            "to_role": {"slot": "object"},
            "time": {"unknown": {"axis": "occurred"}},
        }
    }
    assert "instrument" in _decode_error(frame)
