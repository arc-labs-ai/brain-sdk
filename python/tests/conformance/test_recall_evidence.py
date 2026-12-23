"""A recall hit carries its claims attributed to a holder, a frame carries
per-holder facets, and the trace names the evidence a read fault left out.
Every evidence list is capped, and decoding refuses a frame over a cap."""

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


def _first_facet(frame: dict[str, Any]) -> dict[str, Any]:
    return frame["facets"][0]


def _first_member(frame: dict[str, Any]) -> dict[str, Any]:
    return _first_facet(frame)["members"][0]


def _decodes(frame: dict[str, Any]) -> t.RecallResponseFrame:
    return decode_payload(t.RecallResponseFrame, to_cbor(frame))


def _decode_error(frame: dict[str, Any]) -> str:
    with pytest.raises(ProtocolError) as refused:
        _decodes(frame)
    return str(refused.value.__cause__)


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


def test_a_recall_frame_carries_what_a_holder_has_under_a_key() -> None:
    frame = decode_payload(t.RecallResponseFrame, _read_bin("resp_recall"))
    (facet,) = frame.facets
    assert facet.holder == ANA
    assert facet.key == t.FacetKey("drink", "class")
    assert (facet.total, facet.truncated) == (3, True)
    (member,) = facet.members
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
    assert occurrence.quote == "Ana likes coffee"

    assert t.RecallAnswer.from_frames([frame]).facets == frame.facets


def test_an_occurrence_with_no_known_date_reads_as_null_and_round_trips() -> None:
    frame = _recall_frame()
    (occurrence,) = _first_member(frame)["occurrences"]
    occurrence["at_unix_nanos"] = None
    undated = to_cbor(frame)
    decoded = decode_payload(t.RecallResponseFrame, undated)
    (decoded_occurrence,) = decoded.facets[0].members[0].occurrences
    assert decoded_occurrence.at_unix_nanos is None
    assert decoded_occurrence.quote == "Ana likes coffee"
    assert decode_payload(t.RecallResponseFrame, encode_payload(decoded)) == decoded
    encoded = decoded_occurrence.to_map()
    assert "at_unix_nanos" in encoded
    assert encoded["at_unix_nanos"] is None


def test_a_frame_without_facets_omits_the_key_and_reads_as_empty() -> None:
    frame = decode_payload(t.RecallResponseFrame, _read_bin("resp_recall_trace"))
    assert frame.facets == []
    encoded = from_cbor(encode_payload(frame))
    assert isinstance(encoded, dict)
    assert "facets" not in encoded
    assert t.RecallAnswer.from_frames([frame]).facets == []
    assert t.RecallAnswer.from_frames([]).facets == []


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
    assert "at most 6" in _decode_error(frame)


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

    for count, listed, refusal in [
        (9, 4, "at most 3"),
        (9, 2, "do not match a count of 9"),
        (1, 0, "do not match a count of 1"),
        (0, 1, "do not match a count of 0"),
    ]:
        assert refusal in _decode_error(_with_sources(count, listed)), (count, listed)
    with pytest.raises(ValueError, match="0 listed sources do not match a count of 2"):
        t.ClaimSources(2, [])


def test_an_entity_value_over_two_classes_is_refused() -> None:
    frame = _recall_frame()
    entity_value = _first_member(frame)["claim"]["value"]["entity"]
    entity_value["classes"] = ["drink", "food"]
    assert _decodes(frame).facets[0].members[0].claim.value == t.ClaimEntityValue(
        t.EntityRef(bytes([11]) * 16, "coffee", "thing"), ["drink", "food"]
    )
    entity_value["classes"] = ["drink", "food", "gift"]
    assert "at most 2" in _decode_error(frame)


def _with_members(base: dict[str, Any], count: int, occurrences: int) -> dict[str, Any]:
    frame = copy.deepcopy(base)
    facet = _first_facet(frame)
    member = facet["members"][0]
    occurrence = member["occurrences"][0]
    row = {**member, "occurrences": [dict(occurrence) for _ in range(occurrences)]}
    facet["members"] = [copy.deepcopy(row) for _ in range(count)]
    facet["total"] = count
    facet["truncated"] = False
    return frame


def test_facet_lists_are_capped_per_frame_facet_and_member() -> None:
    base = _recall_frame()
    facet = _first_facet(base)

    six_facets = copy.deepcopy(base)
    six_facets["facets"] = [copy.deepcopy(facet) for _ in range(t.MAX_FACETS)]
    assert len(_decodes(six_facets).facets) == t.MAX_FACETS == 6
    seven_facets = copy.deepcopy(base)
    seven_facets["facets"] = [copy.deepcopy(facet) for _ in range(7)]
    assert "at most 6" in _decode_error(seven_facets)

    assert len(_decodes(_with_members(base, 32, 2)).facets[0].members) == t.MAX_FACET_MEMBERS
    assert "at most 32" in _decode_error(_with_members(base, 33, 1))
    decoded = _decodes(_with_members(base, 8, 8))
    assert len(decoded.facets[0].members[0].occurrences) == t.MAX_MEMBER_OCCURRENCES == 8
    assert sum(f.occurrence_count() for f in decoded.facets) == t.MAX_FRAME_OCCURRENCES == 64
    assert "at most 8" in _decode_error(_with_members(base, 1, 9))
    assert "72 occurrences exceed the frame cap of 64" in _decode_error(_with_members(base, 9, 8))


def test_frame_occurrences_are_summed_across_facets() -> None:
    base = _with_members(_recall_frame(), 4, 8)
    facet = _first_facet(base)
    at_cap = copy.deepcopy(base)
    at_cap["facets"] = [copy.deepcopy(facet) for _ in range(2)]
    assert len(_decodes(at_cap).facets) == 2
    over_cap = copy.deepcopy(base)
    over_cap["facets"] = [copy.deepcopy(facet) for _ in range(3)]
    assert "96 occurrences exceed the frame cap of 64" in _decode_error(over_cap)


def _with_quote(quote: str) -> dict[str, Any]:
    frame = _recall_frame()
    _first_member(frame)["occurrences"][0]["quote"] = quote
    return frame


def test_a_quote_over_160_bytes_is_refused() -> None:
    exact = "é" * 80
    assert len(exact.encode("utf-8")) == t.MAX_OCCURRENCE_QUOTE_BYTES == 160
    assert _decodes(_with_quote(exact)).facets[0].members[0].occurrences[0].quote == exact
    assert "161-byte quote exceeds 160 bytes" in _decode_error(_with_quote(exact + "a"))


def _with_total(total: int, truncated: bool) -> dict[str, Any]:
    frame = _recall_frame()
    facet = _first_facet(frame)
    facet["total"] = total
    facet["truncated"] = truncated
    return frame


def test_a_facet_total_must_agree_with_its_members() -> None:
    assert _decodes(_with_total(1, False)).facets[0].total == 1
    assert _decodes(_with_total(1, True)).facets[0].total == 1
    for total, truncated in [(3, False), (0, False), (0, True)]:
        assert f"a facet total of {total} disagrees" in _decode_error(
            _with_total(total, truncated)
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
    diagnostics["omitted_evidence"] = ["claims", "facets"]
    decoded = _decodes(frame)
    assert decoded.trace is not None
    assert decoded.trace.diagnostics.omitted_evidence == ["claims", "facets"]
    wire = encode_payload(decoded)
    reencoded = from_cbor(wire)
    assert isinstance(reencoded, dict)
    assert list(reencoded["trace"]["diagnostics"].items())[-1] == (
        "omitted_evidence",
        ["claims", "facets"],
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
        omitted_evidence=["facets"],
    )
    keys = list(diagnostics.to_map())
    assert keys[-2:] == ["relevance", "omitted_evidence"]
