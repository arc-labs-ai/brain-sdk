"""A recall hit carries its claims attributed to a holder, a frame carries
per-holder sets, and the trace names the evidence a read fault left out.

Decoding refuses a hit over six claims, claim sources listing more than the
first three citing memories or disagreeing with their count, an entity value
over two classes, a member quote over 160 bytes or from an unlisted
occurrence, a member total below its listed occurrences, and a set total that
disagrees with its members."""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

import pytest
from corpus_fixtures import read_body_fixture

from brain_db_sdk.errors import ProtocolError
from brain_db_sdk.wire import types as t
from brain_db_sdk.wire.cbor import from_cbor, to_cbor
from brain_db_sdk.wire.types import decode_payload, encode_payload

CORPUS = Path(__file__).resolve().parents[3] / "conformance" / "corpus"

ANA = t.EntityRef(bytes([10]) * 16, "Ana", "person")


def _read_bin(name: str) -> bytes:
    return read_body_fixture(CORPUS, name)


def _recall_frame() -> dict[str, Any]:
    frame = from_cbor(_read_bin("resp_recall"))
    assert isinstance(frame, dict)
    return frame


def _hit(frame: dict[str, Any]) -> dict[str, Any]:
    return frame["memories"][0]


def _first_set_view(frame: dict[str, Any]) -> dict[str, Any]:
    return frame["sets"][0]


def _first_member(frame: dict[str, Any]) -> dict[str, Any]:
    return _first_set_view(frame)["members"][0]


def _decodes(frame: dict[str, Any]) -> t.RecallResponseFrame:
    return decode_payload(t.RecallResponseFrame, to_cbor(frame))


def _decode_error(frame: dict[str, Any], bound: type[t.EvidenceBoundError] | None = None) -> str:
    with pytest.raises(ProtocolError) as refused:
        _decodes(frame)
    cause = refused.value.__cause__
    if bound is not None:
        assert isinstance(cause, bound)
    return str(cause)


def test_a_recall_hit_carries_its_claims_attributed_to_a_holder() -> None:
    frame = decode_payload(t.RecallResponseFrame, _read_bin("resp_recall"))
    (hit,) = frame.memories
    (claim,) = hit.claims
    assert claim.holder == ANA
    assert claim.subject_text == "Ana"
    assert claim.relation == t.ClaimRelation("likes", t.PropertyRelation("many"))
    assert claim.value == t.ClaimLiteralValue("coffee")
    assert claim.polarity == "negative"
    assert claim.modality == "actual"
    assert claim.kind == "state"
    assert claim.event_at_unix_nanos == 7
    assert claim.currency == "current"
    assert claim.sources.count == 1
    assert claim.sources.first == [t.ClaimSource(hit.memory_id, None)]


def test_a_recall_frame_carries_a_holders_sets() -> None:
    frame = decode_payload(t.RecallResponseFrame, _read_bin("resp_recall"))
    (set_view,) = frame.sets
    assert set_view.holder == ANA
    assert set_view.spans == [t.SetSpanWire([t.SetReadingWire("drink", "class")], False)]
    assert (set_view.total, set_view.truncation) == (3, "budget")
    (member,) = set_view.members
    claim = member.claim
    assert claim.relation.class_ == "holding"
    assert isinstance(claim.value, t.ClaimEntityValue)
    assert claim.value.entity.name == "coffee"
    assert claim.value.classes == ["drink"]
    assert claim.modality == "intended"
    assert claim.currency == "ended"
    assert claim.event_at_unix_nanos is None
    assert claim.sources.count == 4
    assert [(s.memory_id, s.session_ordinal) for s in claim.sources.first] == [
        (11, 2),
        (12, 2),
        (13, 2),
    ]
    (occurrence,) = member.occurrences
    assert occurrence.session_ordinal == 2
    assert occurrence.at_unix_nanos == 1_700_000_000_123_000_000
    assert member.role == "object"
    assert member.occurrence_total == 2
    assert member.evidence == t.MemberEvidenceQuote(occurrence.memory_id, "Ana likes coffee")

    assert t.RecallAnswer.from_frames([frame]).sets == frame.sets


def test_an_occurrence_with_no_known_date_reads_as_null_and_round_trips() -> None:
    frame = _recall_frame()
    (occurrence,) = _first_member(frame)["occurrences"]
    occurrence["at_unix_nanos"] = None
    undated = to_cbor(frame)
    decoded = decode_payload(t.RecallResponseFrame, undated)
    (decoded_occurrence,) = decoded.sets[0].members[0].occurrences
    assert decoded_occurrence.at_unix_nanos is None
    assert decode_payload(t.RecallResponseFrame, encode_payload(decoded)) == decoded
    encoded = decoded_occurrence.to_map()
    assert "at_unix_nanos" in encoded
    assert encoded["at_unix_nanos"] is None


def test_a_frame_without_sets_omits_the_key_and_reads_as_empty() -> None:
    frame = decode_payload(t.RecallResponseFrame, _read_bin("resp_recall_trace"))
    assert frame.sets == []
    encoded = from_cbor(encode_payload(frame))
    assert isinstance(encoded, dict)
    assert "sets" not in encoded
    assert t.RecallAnswer.from_frames([frame]).sets == []
    assert t.RecallAnswer.from_frames([]).sets == []


def test_a_recall_hit_lists_its_claims_between_its_attachments_and_matched_question() -> None:
    encoded = decode_payload(t.RecallResponseFrame, _read_bin("resp_recall")).to_map()
    keys = list(encoded["memories"][0])
    assert keys[keys.index("text") + 1] == "claims"
    assert keys[keys.index("claims") + 1] == "matched_question"


def test_every_claim_value_and_relation_class_round_trips() -> None:
    def claim(relation: t.RelationClass, value: t.ClaimValue) -> t.HitClaim:
        return t.HitClaim(
            holder=None,
            subject_text="the team",
            relation=t.ClaimRelation("rel", relation),
            value=value,
            polarity="positive",
            modality="possible",
            kind="event",
            event_at_unix_nanos=None,
            currency="superseded",
            sources=t.ClaimSources(1, [t.ClaimSource(5, 1)]),
        )

    claims = [
        claim(t.PropertyRelation("one"), t.ClaimQuantityValue("2.5", "3", "km")),
        claim("sense", t.ClaimTimeValue("2026-05")),
        claim("declared", t.ClaimQuantityValue("4", None, None)),
        claim("holding", t.ClaimEntityValue(ANA, ["person", "friend"])),
    ]
    rows = from_cbor(to_cbor([c.to_map() for c in claims]))
    assert isinstance(rows, list)
    assert rows[0]["relation"]["class"] == {"property": "one"}
    assert rows[0]["value"] == {"quantity": {"value": "2.5", "high": "3", "unit": "km"}}
    assert rows[1]["value"] == {"time": {"stated": "2026-05"}}
    assert rows[1]["relation"]["class"] == "sense"
    assert rows[2]["relation"]["class"] == "declared"
    assert rows[2]["value"] == {"quantity": {"value": "4", "high": None, "unit": None}}
    assert rows[3]["value"]["entity"]["entity"]["id"] == bytes([10]) * 16
    assert rows[0]["currency"] == "superseded"
    assert rows[0]["modality"] == "possible"
    assert [t.HitClaim.from_map(row) for row in rows] == claims


@pytest.mark.parametrize(
    ("path", "value", "refusal"),
    [
        (("relation", "class"), {"property": "few"}, "'few'"),
        (("relation", "class"), {"sense": "one"}, "'sense'"),
        (("relation", "class"), "property", "'property'"),
        (("value",), {"number": {"value": "1"}}, "'number'"),
        (("value",), {"literal": {"text": "x", "lang": "en"}}, "'lang'"),
        (("currency",), "stale", "'stale'"),
        (("kind",), "fact", "'fact'"),
    ],
)
def test_an_unknown_claim_variant_or_field_is_refused(
    path: tuple[str, ...], value: object, refusal: str
) -> None:
    frame = _recall_frame()
    target = _hit(frame)["claims"][0]
    for key in path[:-1]:
        target = target[key]
    target[path[-1]] = value
    assert refusal in _decode_error(frame)


def test_a_hit_whose_claims_key_is_unknown_is_refused() -> None:
    frame = _recall_frame()
    hit = _hit(frame)
    frame["memories"][0] = {
        ("unknown_evidence" if key == "claims" else key): ([] if key == "claims" else value)
        for key, value in hit.items()
    }
    assert "unknown_evidence" in _decode_error(frame)


@pytest.mark.parametrize("field", ["claims", "exchange"])
def test_a_hit_without_its_claims_or_exchange_is_refused(field: str) -> None:
    frame = _recall_frame()
    del _hit(frame)[field]
    with pytest.raises(ProtocolError) as refused:
        _decodes(frame)
    assert isinstance(refused.value.__cause__, KeyError)
    assert refused.value.__cause__.args == (field,)


def test_a_hit_over_six_claims_is_refused() -> None:
    frame = _recall_frame()
    claim = _hit(frame)["claims"][0]
    _hit(frame)["claims"] = [copy.deepcopy(claim) for _ in range(t.MAX_HIT_CLAIMS)]
    assert len(_decodes(frame).memories[0].claims) == t.MAX_HIT_CLAIMS == 6
    _hit(frame)["claims"] = [copy.deepcopy(claim) for _ in range(7)]
    assert "at most 6" in _decode_error(frame, t.TooMany)


def _with_sources(count: int, listed: int) -> dict[str, Any]:
    frame = _recall_frame()
    claim = _hit(frame)["claims"][0]
    claim["sources"] = {
        "count": count,
        "first": [{"memory_id": i, "session_ordinal": None} for i in range(listed)],
    }
    return frame


def test_claim_sources_list_exactly_the_first_three_citing_memories() -> None:
    many = _decodes(_with_sources(9, 3)).memories[0].claims[0].sources
    assert (many.count, len(many.first)) == (9, t.MAX_LISTED_CLAIM_SOURCES)
    assert _decodes(_with_sources(0, 0)).memories[0].claims[0].sources.first == []

    for count, listed, refusal, bound in [
        (9, 4, "at most 3", t.TooMany),
        (9, 2, "do not match a count of 9", t.SourcesMismatch),
        (1, 0, "do not match a count of 1", t.SourcesMismatch),
        (0, 1, "do not match a count of 0", t.SourcesMismatch),
    ]:
        assert refusal in _decode_error(_with_sources(count, listed), bound), (count, listed)
    with pytest.raises(t.SourcesMismatch, match="0 listed sources do not match a count of 2"):
        t.ClaimSources(2, [])


def test_an_entity_value_over_two_classes_is_refused() -> None:
    frame = _recall_frame()
    entity_value = _first_member(frame)["claim"]["value"]["entity"]
    entity_value["classes"] = ["drink", "food"]
    assert _decodes(frame).sets[0].members[0].claim.value == t.ClaimEntityValue(
        t.EntityRef(bytes([11]) * 16, "coffee", "thing"), ["drink", "food"]
    )
    entity_value["classes"] = ["drink", "food", "gift"]
    assert "at most 2" in _decode_error(frame)


def test_set_spans_and_members_round_trip_event_counts_and_hit_evidence() -> None:
    frame = _recall_frame()
    set_view = _first_set_view(frame)
    span = {
        "readings": [{"label": "visits", "kind": "relation_of"}],
        "relaxed": True,
        "occurrences": {"occurrences": 10, "open_ended": 4, "possibly_restated": 2},
    }
    set_view["spans"].append(span)
    member = _first_member(frame)
    member["role"] = "subject"
    member["occurrences"] *= 9
    member["occurrence_total"] = 9
    member["evidence"] = {"hit": {"rank": 0}}
    set_view["truncation"] = "deadline"

    decoded = _decodes(frame)
    assert decoded.sets[0].spans[-1].occurrences == t.SetOccurrencesWire(10, 4, 2)
    assert decoded.sets[0].members[0].evidence == t.MemberEvidenceHit(0)
    assert decoded.to_map()["sets"] == frame["sets"]


def test_a_member_total_must_cover_its_listed_occurrences() -> None:
    frame = _recall_frame()
    _first_member(frame)["occurrence_total"] = 0
    assert "an occurrence total of 0 is below the 1 occurrences listed" in _decode_error(
        frame, t.OccurrenceTotal
    )


def test_a_member_quote_must_cite_a_listed_occurrence() -> None:
    frame = _recall_frame()
    _first_member(frame)["evidence"]["quote"]["memory_id"] = 0
    assert "quote must come from one of its listed occurrences" in _decode_error(
        frame, t.QuoteSource
    )


def _with_quote(quote: str) -> dict[str, Any]:
    frame = _recall_frame()
    _first_member(frame)["evidence"]["quote"]["text"] = quote
    return frame


def test_a_quote_over_160_bytes_is_refused() -> None:
    exact = "é" * 80
    assert len(exact.encode("utf-8")) == t.MAX_OCCURRENCE_QUOTE_BYTES == 160
    evidence = _decodes(_with_quote(exact)).sets[0].members[0].evidence
    assert isinstance(evidence, t.MemberEvidenceQuote)
    assert evidence.text == exact
    assert "161-byte quote exceeds 160 bytes" in _decode_error(
        _with_quote(exact + "a"), t.QuoteTooLong
    )


def _with_total(total: int, truncated: bool) -> dict[str, Any]:
    frame = _recall_frame()
    set_view = _first_set_view(frame)
    set_view["total"] = total
    set_view["truncation"] = "budget" if truncated else None
    return frame


def test_a_set_total_must_agree_with_its_members() -> None:
    assert _decodes(_with_total(1, False)).sets[0].total == 1
    assert _decodes(_with_total(1, True)).sets[0].total == 1
    for total, truncated in [(3, False), (0, False), (0, True)]:
        assert f"a set total of {total} disagrees" in _decode_error(
            _with_total(total, truncated), t.SetTotal
        ), (total, truncated)


def test_a_recall_trace_names_the_evidence_a_read_fault_left_out() -> None:
    frame = from_cbor(_read_bin("resp_recall_trace"))
    assert isinstance(frame, dict)
    decoded = _decodes(frame)
    assert decoded.trace is not None
    assert decoded.trace.diagnostics.omitted_evidence == []
    encoded = from_cbor(encode_payload(decoded))
    assert isinstance(encoded, dict)
    assert "omitted_evidence" not in encoded["trace"]["diagnostics"]

    diagnostics = frame["trace"]["diagnostics"]
    diagnostics["omitted_evidence"] = ["claims", "sets"]
    decoded = _decodes(frame)
    assert decoded.trace is not None
    assert decoded.trace.diagnostics.omitted_evidence == ["claims", "sets"]
    wire = encode_payload(decoded)
    reencoded = from_cbor(wire)
    assert isinstance(reencoded, dict)
    assert list(reencoded["trace"]["diagnostics"].items())[-1] == (
        "omitted_evidence",
        ["claims", "sets"],
    )
    assert encode_payload(decode_payload(t.RecallResponseFrame, wire)) == wire

    diagnostics["omitted_evidence"] = ["statements"]
    assert "statements" in _decode_error(frame)


def test_omitted_evidence_follows_relevance_in_the_trace_diagnostics() -> None:
    diagnostics = t.RecallTraceDiagnostics(
        lexical_terms=[],
        scorer_promotions=[],
        scores=[],
        graph_seed_ids=[],
        graph_peer_ids=[],
        graph_truncations=0,
        relevance=t.RecallTraceRelevance(t.RecallRelevanceWire.UNJUDGED, None, None, None, []),
        omitted_evidence=["sets"],
    )
    keys = list(diagnostics.to_map())
    assert keys[-2:] == ["relevance", "omitted_evidence"]


def _hit_claim(frame: dict[str, Any]) -> dict[str, Any]:
    return _hit(frame)["claims"][0]


def test_a_hit_claim_carries_the_cited_times_of_its_supporting_assertions() -> None:
    def assertion_id(ordinal: int) -> dict[str, Any]:
        return {"memory_id": 1 << 16, "generation": 2, "ordinal": ordinal}

    stated = {
        "stated": {
            "axis": "occurred",
            "bounds": {"start": {"known": {"Instant": 10}}, "end": "open"},
            "precision": "Day",
            "approximate": False,
            "anchor": {"assertion": {"ordinal": 0, "relation": "after"}},
        }
    }
    unknown = {"unknown": {"axis": "valid"}}

    def cited(ordinal: int, time: dict[str, Any]) -> dict[str, Any]:
        return {
            "assertion_id": assertion_id(ordinal),
            "citation": {"start": 0, "end": 12},
            "time": time,
            "recorded_at_unix_nanos": 99,
        }

    frame = _recall_frame()
    _hit_claim(frame)["assertion_times"] = [cited(1, stated), cited(2, unknown)]
    decoded = _decodes(frame)
    times = decoded.memories[0].claims[0].assertion_times
    assert times is not None, "the claim's assertion times decode"
    assert len(times) == 2
    assert times[0].assertion_id["ordinal"] == 1
    assert times[0].citation == {"start": 0, "end": 12}
    assert times[0].recorded_at_unix_nanos == 99
    assert times[0].time == t.StatedAssertionTime(
        axis="occurred",
        bounds=t.AssertionTimeBounds(start={"known": {"Instant": 10}}, end="open"),
        precision="Day",
        approximate=False,
        anchor={"assertion": {"ordinal": 0, "relation": "after"}},
    )
    assert times[1].time == t.UnknownAssertionTime("valid")
    back = from_cbor(encode_payload(decoded))
    assert isinstance(back, dict)
    assert _hit_claim(back)["assertion_times"] == _hit_claim(frame)["assertion_times"]


def test_a_hit_claim_without_assertion_times_omits_the_key() -> None:
    frame = _recall_frame()
    assert "assertion_times" not in _hit_claim(frame)
    decoded = _decodes(frame)
    assert decoded.memories[0].claims[0].assertion_times is None
    back = from_cbor(encode_payload(decoded))
    assert isinstance(back, dict)
    assert "assertion_times" not in _hit_claim(back)


@pytest.mark.parametrize(
    "anchor",
    [
        "absolute",
        {"source_created": None},
        {"source_created": {"Instant": -5}},
        {"source_recorded": {"Instant": 3}},
    ],
)
def test_every_projected_time_anchor_round_trips(anchor: object) -> None:
    frame = _recall_frame()
    _hit_claim(frame)["assertion_times"] = [
        {
            "assertion_id": {"memory_id": 1 << 16, "generation": 2, "ordinal": 0},
            "citation": {"start": 0, "end": 4},
            "time": {
                "stated": {
                    "axis": "recorded",
                    "bounds": {"start": "unknown", "end": {"uncertain": {"Instant": 20}}},
                    "precision": "Hour",
                    "approximate": True,
                    "anchor": anchor,
                }
            },
            "recorded_at_unix_nanos": 1,
        }
    ]
    decoded = _decodes(frame)
    (cited,) = decoded.memories[0].claims[0].assertion_times or []
    assert isinstance(cited.time, t.StatedAssertionTime)
    assert cited.time.anchor == anchor
    back = from_cbor(encode_payload(decoded))
    assert isinstance(back, dict)
    assert _hit_claim(back)["assertion_times"] == _hit_claim(frame)["assertion_times"]


def test_assertion_times_over_the_listed_source_cap_or_with_an_unknown_axis_are_refused() -> None:
    row = {
        "assertion_id": {"memory_id": 1 << 16, "generation": 2, "ordinal": 0},
        "citation": {"start": 0, "end": 4},
        "time": {"unknown": {"axis": "valid"}},
        "recorded_at_unix_nanos": 1,
    }
    frame = _recall_frame()
    _hit_claim(frame)["assertion_times"] = [row] * (t.MAX_LISTED_CLAIM_SOURCES + 1)
    _decode_error(frame, t.TooMany)
    frame = _recall_frame()
    bad = copy.deepcopy(row)
    bad["time"] = {"unknown": {"axis": "imagined"}}
    _hit_claim(frame)["assertion_times"] = [bad]
    assert "imagined" in _decode_error(frame)
