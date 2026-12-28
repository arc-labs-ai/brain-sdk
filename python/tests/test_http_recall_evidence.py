"""HTTP recall response contracts for hit claims, sets and graph paths in JSON."""

import json
from dataclasses import replace
from typing import Any

import pytest
from http_responses import memory_hit, recall_response

from brain_db_sdk.http import (
    RecallMemberHit,
    RecallMemberQuote,
    RecallSetOccurrences,
    RecallUnknownEvidence,
)
from brain_db_sdk.http.types import (
    Modality,
    Polarity,
    RecallClaimRelation,
    RecallEntityRef,
    RecallEntityValue,
    RecallLiteralValue,
    RecallPathAnchor,
    RecallPathClaimEvidence,
    RecallPathMemory,
    RecallPathPartial,
    RecallPremiseClaim,
    RecallPremiseMemory,
    RecallQuantityValue,
    RecallResult,
    RecallSet,
    RecallUnknownValue,
)

LARGE_MEMORY_ID = "340282366920938463463374607431768211455"
EVENT_TIME = 1_800_000_000_000_000_001
ADA = {"id": "11111111-1111-1111-1111-111111111111", "name": "Ada", "kind": "person"}


def entity_claim() -> dict[str, Any]:
    return {
        "holder": ADA,
        "subject_text": "Ada",
        "relation": {"class": "property", "label": "pet", "cardinality": "one"},
        "value": {
            "type": "entity",
            "entity": {"id": "22222222-2222-2222-2222-222222222222", "name": "Rex", "kind": None},
            "classes": ["dog"],
        },
        "polarity": "positive",
        "modality": "actual",
        "kind": "state",
        "event_at_unix_nanos": EVENT_TIME,
        "assertion_times": [],
        "currency": "current",
        "sources": {"count": 1, "first": [{"memory_id": "1", "session_ordinal": 4}]},
    }


def literal_claim() -> dict[str, Any]:
    return {
        "holder": None,
        "subject_text": "Dark mode",
        "relation": {"class": "sense", "label": "reduces"},
        "value": {"type": "literal", "text": "glare"},
        "polarity": "negative",
        "modality": "possible",
        "kind": "event",
        "event_at_unix_nanos": None,
        "assertion_times": [],
        "currency": "superseded",
        "sources": {
            "count": 4,
            "first": [
                {"memory_id": "1", "session_ordinal": None},
                {"memory_id": "2", "session_ordinal": None},
                {"memory_id": "3", "session_ordinal": 2},
            ],
        },
    }


def recall_set() -> dict[str, Any]:
    return {
        "holder": ADA,
        "spans": [
            {
                "readings": [{"label": "pet", "kind": "relation_of"}],
                "relaxed": False,
                "occurrences": {"occurrences": 4, "open_ended": 1, "possibly_restated": 2},
            },
            {"readings": [{"label": "has", "kind": "holds"}], "relaxed": True},
        ],
        "members": [
            {
                "claim": {
                    **entity_claim(),
                    "relation": {"class": "holding", "label": "has"},
                    "value": {"type": "quantity", "value": "2.5", "high": "3", "unit": "kg"},
                    "currency": "ended",
                },
                "role": "subject",
                "occurrence_total": 2,
                "evidence": {"type": "quote", "memory_id": LARGE_MEMORY_ID, "text": None},
                "occurrences": [
                    {
                        "memory_id": LARGE_MEMORY_ID,
                        "session_ordinal": 3,
                        "at_unix_nanos": 1_700_000_000_000_000_000,
                    }
                ],
            }
        ],
        "total": 2,
        "truncation": "budget",
    }


def body(**overrides: Any) -> dict[str, Any]:
    return recall_response(
        memories=[
            memory_hit(
                claims=[entity_claim(), literal_claim()],
                contributing_retrievers=["semantic", "lexical", "graph", "statement", "future"],
            ),
            memory_hit(claims=[]),
        ],
        sets=[recall_set()],
        cumulative_count=2,
        **overrides,
    )


def decode(fixture: dict[str, Any]) -> RecallResult:
    return RecallResult.from_dict(json.loads(json.dumps(fixture)))


def test_http_recall_hit_carries_its_claims() -> None:
    response = decode(body())
    populated, empty = response.memories
    entity, literal = populated.claims
    assert entity.holder == RecallEntityRef(ADA["id"], "Ada", "person")
    assert entity.relation == RecallClaimRelation("property", "pet", "one")
    assert entity.value == RecallEntityValue(
        RecallEntityRef("22222222-2222-2222-2222-222222222222", "Rex", None), ("dog",)
    )
    assert (entity.polarity, entity.modality, entity.kind, entity.currency) == (
        Polarity.POSITIVE,
        Modality.ACTUAL,
        "state",
        "current",
    )
    assert type(entity.event_at_unix_nanos) is int
    assert entity.event_at_unix_nanos == EVENT_TIME
    assert (entity.sources.count, entity.sources.first[0].session_ordinal) == (1, 4)

    assert literal.holder is None
    assert literal.relation == RecallClaimRelation("sense", "reduces")
    assert literal.value == RecallLiteralValue("glare")
    assert literal.polarity is Polarity.NEGATIVE
    assert literal.currency == "superseded"
    assert literal.sources.count == 4
    assert [source.memory_id for source in literal.sources.first] == ["1", "2", "3"]

    assert populated.contributing_retrievers == [
        "semantic",
        "lexical",
        "graph",
        "statement",
        "unknown",
    ]
    assert empty.claims == []


@pytest.mark.parametrize("truncation", ["budget", "deadline", None])
def test_http_recall_carries_sets_with_member_evidence(truncation: str | None) -> None:
    fixture = body()
    payload = fixture["sets"][0]
    payload["truncation"] = truncation
    if truncation is None:
        payload["total"] = 1
        payload["members"][0]["occurrence_total"] = 1

    (only,) = decode(fixture).sets
    assert only.holder.name == "Ada"
    span, relaxed = only.spans
    (reading,) = span.readings
    assert (reading.label, reading.kind) == ("pet", "relation_of")
    assert span.relaxed is False
    assert span.occurrences == RecallSetOccurrences(4, 1, 2)
    assert relaxed.relaxed is True
    assert relaxed.occurrences is None
    assert (only.total, only.truncation) == (payload["total"], truncation)
    (member,) = only.members
    assert member.claim.value == RecallQuantityValue("2.5", "3", "kg")
    assert member.claim.currency == "ended"
    assert (member.role, member.occurrence_total) == (
        "subject",
        payload["members"][0]["occurrence_total"],
    )
    (occurrence,) = member.occurrences
    assert occurrence.memory_id == LARGE_MEMORY_ID
    assert occurrence.at_unix_nanos == 1_700_000_000_000_000_000
    assert member.evidence == RecallMemberQuote(LARGE_MEMORY_ID, None)

    for evidence, expected in (
        ({"type": "hit", "rank": 0}, RecallMemberHit(0)),
        (
            {"type": "quote", "memory_id": LARGE_MEMORY_ID, "text": "Two kilos"},
            RecallMemberQuote(LARGE_MEMORY_ID, "Two kilos"),
        ),
    ):
        payload["members"][0]["evidence"] = evidence
        assert decode(fixture).sets[0].members[0].evidence == expected


def test_http_recall_accepts_seven_sets() -> None:
    fixture = body()
    fixture["sets"] = [recall_set() for _ in range(7)]
    assert len(decode(fixture).sets) == 7


def test_http_recall_refuses_a_set_quote_from_an_unlisted_memory() -> None:
    fixture = body()
    fixture["sets"][0]["members"][0]["evidence"]["memory_id"] = "1"
    with pytest.raises(ValueError, match="quote memory_id must name a listed occurrence"):
        decode(fixture)


def test_http_recall_refuses_an_untruncated_set_missing_a_member() -> None:
    fixture = body()
    payload = fixture["sets"][0]
    payload["truncation"] = None
    payload["members"][0]["occurrence_total"] = 1
    with pytest.raises(ValueError, match=r"recall set totals.*total=2, listed members=1"):
        decode(fixture)


@pytest.mark.parametrize("location", ["occurrence", "quote"])
@pytest.mark.parametrize(
    "memory_id",
    [
        pytest.param(str(int(LARGE_MEMORY_ID) + 1), id="overflow"),
        pytest.param(1, id="json-number"),
    ],
)
def test_http_recall_refuses_invalid_set_memory_ids(location: str, memory_id: str | int) -> None:
    fixture = body()
    member = fixture["sets"][0]["members"][0]
    if location == "occurrence":
        member["evidence"] = {"type": "hit", "rank": 0}
        member["occurrences"][0]["memory_id"] = memory_id
    else:
        member["evidence"]["memory_id"] = memory_id
    with pytest.raises(ValueError, match=f"{location} memory_id must be an unsigned 128-bit"):
        decode(fixture)


@pytest.mark.parametrize(
    ("field", "path", "invalid"),
    [
        pytest.param("total", (), True, id="total"),
        pytest.param("occurrence_total", ("members", 0), "2", id="occurrence-total"),
        pytest.param("occurrences", ("spans", 0, "occurrences"), -1, id="occurrences"),
        pytest.param("open_ended", ("spans", 0, "occurrences"), "1", id="open-ended"),
        pytest.param("possibly_restated", ("spans", 0, "occurrences"), 1.5, id="restated"),
        pytest.param("relaxed", ("spans", 0), "no", id="relaxed"),
        pytest.param("rank", ("members", 0, "evidence"), -1, id="rank"),
        pytest.param(
            "session_ordinal", ("members", 0, "occurrences", 0), -1, id="ordinal-negative"
        ),
        pytest.param("session_ordinal", ("members", 0, "occurrences", 0), "3", id="ordinal-string"),
        pytest.param(
            "at_unix_nanos", ("members", 0, "occurrences", 0), 1 << 64, id="nanos-overflow"
        ),
        pytest.param("at_unix_nanos", ("members", 0, "occurrences", 0), "x", id="nanos-string"),
        pytest.param("at_unix_nanos", ("members", 0, "occurrences", 0), True, id="nanos-bool"),
        pytest.param("label", ("spans", 0, "readings", 0), 3, id="reading-label"),
    ],
)
def test_http_recall_refuses_invalid_set_scalars(
    field: str, path: tuple[str | int, ...], invalid: object
) -> None:
    fixture = body()
    data = fixture["sets"][0]
    data["members"][0]["evidence"] = {"type": "hit", "rank": 0}
    for key in path:
        data = data[key]
    data[field] = invalid
    with pytest.raises(ValueError, match=rf"\b{field} must be"):
        decode(fixture)


@pytest.mark.parametrize(
    "text",
    [
        pytest.param("a" + "é" * 80, id="161-bytes"),
        pytest.param(5, id="number"),
        pytest.param("\ud800", id="invalid-utf8"),
    ],
)
def test_http_recall_refuses_invalid_set_quote_text(text: object) -> None:
    fixture = body()
    fixture["sets"][0]["members"][0]["evidence"]["text"] = text
    with pytest.raises(ValueError, match="recall set quote text must be"):
        decode(fixture)


def test_http_recall_accepts_set_quote_and_optional_occurrence_boundaries() -> None:
    fixture = body()
    member = fixture["sets"][0]["members"][0]
    member["evidence"]["text"] = "é" * 80
    member["occurrences"][0].update(session_ordinal=None, at_unix_nanos=None)
    decoded = decode(fixture).sets[0].members[0]
    assert isinstance(decoded.evidence, RecallMemberQuote)
    assert decoded.evidence.text == "é" * 80
    assert decoded.occurrences[0].session_ordinal is None
    assert decoded.occurrences[0].at_unix_nanos is None


def test_http_recall_names_unknown_claim_classes_and_values() -> None:
    fixture = body()
    claim = fixture["memories"][0]["claims"][0]
    claim["relation"] = {"class": "future_class", "label": "x"}
    claim["value"] = {"type": "future_value", "x": 1}
    claim["currency"] = "future_currency"
    recall = fixture["sets"][0]
    recall["spans"][0]["readings"][0]["kind"] = "future_reading"
    recall["truncation"] = "future_cut"
    recall["members"][0]["role"] = "future_role"
    decoded = decode(fixture)
    first = decoded.memories[0].claims[0]
    assert first.relation == RecallClaimRelation("unknown", "x")
    assert first.value == RecallUnknownValue("future_value")
    assert first.currency == "unknown"
    assert decoded.sets[0].spans[0].readings[0].kind == "unknown"
    assert decoded.sets[0].truncation == "unknown"
    assert decoded.sets[0].members[0].role == "unknown"


def test_http_recall_preserves_unknown_member_evidence_tag() -> None:
    fixture = body()
    fixture["sets"][0]["members"][0]["evidence"] = {"type": "future_evidence"}
    assert decode(fixture).sets[0].members[0].evidence == RecallUnknownEvidence("future_evidence")


@pytest.mark.parametrize(
    ("mutate", "refusal"),
    [
        (lambda f: f["memories"][1].update(claims=[literal_claim()] * 7), "claims"),
        (
            lambda f: f["memories"][0]["claims"][1]["sources"].update(count=2),
            "listed claim sources",
        ),
        (
            lambda f: f["sets"][0].update(truncation=None, total=1),
            r"recall set totals.*total=1, listed members=1, truncation=None",
        ),
        (
            lambda f: f["sets"][0].update(truncation="budget", total=0),
            r"recall set totals.*total=0, listed members=1, truncation='budget'",
        ),
        (
            lambda f: f["sets"][0]["members"][0].update(occurrence_total=0),
            r"recall set occurrence total.*occurrence_total=0, listed occurrences=1",
        ),
        (
            lambda f: f["memories"][0]["claims"][0]["value"].update(classes=["a", "b", "c"]),
            "classes",
        ),
    ],
)
def test_http_recall_refuses_evidence_past_its_bounds(mutate: Any, refusal: str) -> None:
    fixture = body()
    mutate(fixture)
    with pytest.raises(ValueError, match=refusal):
        decode(fixture)


@pytest.mark.parametrize("field", ["claims", "sets", "paths", "truncation"])
def test_http_recall_requires_evidence_fields(field: str) -> None:
    fixture = body()
    if field == "claims":
        del fixture["memories"][1]["claims"]
    elif field == "truncation":
        del fixture["sets"][0]["truncation"]
    else:
        del fixture[field]
    with pytest.raises(KeyError, match=rf"^'{field}'$"):
        decode(fixture)


def test_http_recall_occurrence_with_no_known_date_reads_as_none() -> None:
    fixture = body()
    fixture["sets"][0]["members"][0]["occurrences"][0]["at_unix_nanos"] = None
    (occurrence,) = decode(fixture).sets[0].members[0].occurrences
    assert occurrence.at_unix_nanos is None
    assert occurrence.memory_id == LARGE_MEMORY_ID


@pytest.mark.parametrize(
    ("path", "field", "name"),
    [
        pytest.param((), "sets", "recall sets", id="sets"),
        pytest.param(("sets", 0), "spans", "recall set spans", id="spans"),
        pytest.param(("sets", 0), "members", "recall set members", id="members"),
        pytest.param(
            ("sets", 0, "spans", 0), "readings", "recall set span readings", id="readings"
        ),
        pytest.param(
            ("sets", 0, "members", 0),
            "occurrences",
            "recall set member occurrences",
            id="occurrences",
        ),
    ],
)
def test_http_recall_refuses_an_object_for_a_set_array(
    path: tuple[str | int, ...], field: str, name: str
) -> None:
    fixture = body()
    data: Any = fixture
    for key in path:
        data = data[key]
    data[field] = {}
    with pytest.raises(ValueError, match=f"^{name} must be a list$"):
        decode(fixture)


@pytest.mark.parametrize(
    ("path", "field", "name"),
    [
        pytest.param(
            ("spans", 0, "readings", 0), "kind", "recall set reading kind", id="reading-kind"
        ),
        pytest.param(("members", 0), "role", "recall set member role", id="member-role"),
        pytest.param((), "truncation", "recall set truncation", id="truncation"),
        pytest.param(
            ("members", 0, "evidence"), "type", "recall set evidence type", id="evidence-type"
        ),
    ],
)
def test_http_recall_refuses_a_set_name_that_is_not_a_string(
    path: tuple[str | int, ...], field: str, name: str
) -> None:
    fixture = body()
    data: Any = fixture["sets"][0]
    for key in path:
        data = data[key]
    data[field] = 3
    with pytest.raises(ValueError, match=f"^{name} must be a string$"):
        decode(fixture)


def test_http_recall_refuses_null_span_occurrences_and_accepts_them_omitted() -> None:
    fixture = body()
    spans = fixture["sets"][0]["spans"]
    assert "occurrences" not in spans[1]
    assert decode(fixture).sets[0].spans[1].occurrences is None
    spans[1]["occurrences"] = None
    with pytest.raises(ValueError, match=r"^recall set span occurrences must be an object$"):
        decode(fixture)


@pytest.mark.parametrize(
    ("build", "refusal"),
    [
        pytest.param(
            lambda s: replace(s, total=-1), "recall set total must be an unsigned", id="total"
        ),
        pytest.param(
            lambda s: replace(s, truncation=None, total=len(s.members)),
            r"recall set totals.*truncation=None",
            id="uncut-occurrence-gap",
        ),
        pytest.param(
            lambda s: replace(s, truncation=None),
            r"recall set totals.*total=2, listed members=1",
            id="uncut-member-gap",
        ),
        pytest.param(
            lambda s: replace(s, spans={}), "recall set spans must be a tuple", id="spans"
        ),
        pytest.param(
            lambda s: replace(s, members={}), "recall set members must be a tuple", id="members"
        ),
        pytest.param(
            lambda s: replace(s.spans[0], readings={}),
            "recall set span readings must be a tuple",
            id="readings",
        ),
        pytest.param(
            lambda s: replace(s.spans[0], occurrences={}),
            "recall set span occurrences must be RecallSetOccurrences",
            id="span-occurrences",
        ),
        pytest.param(
            lambda s: replace(s.members[0], occurrences={}, evidence=RecallMemberHit(0)),
            "recall set member occurrences must be a tuple",
            id="member-occurrences",
        ),
    ],
)
def test_http_recall_set_values_refuse_invalid_direct_construction(
    build: Any, refusal: str
) -> None:
    (decoded,) = decode(body()).sets
    assert isinstance(decoded, RecallSet)
    with pytest.raises(ValueError, match=refusal):
        build(decoded)


@pytest.mark.parametrize(
    ("build", "refusal"),
    [
        pytest.param(
            lambda s: replace(s, truncation=0),
            r"^recall set truncation must be one of .*: 0$",
            id="truncation-number",
        ),
        pytest.param(
            lambda s: replace(s, truncation="boguz"),
            r"^recall set truncation must be one of .*: 'boguz'$",
            id="truncation-undeclared",
        ),
        pytest.param(
            lambda s: replace(s, holder={}),
            r"^recall set holder has the wrong type: dict$",
            id="holder",
        ),
        pytest.param(
            lambda s: replace(s.members[0], role=0),
            r"^recall set member role must be one of .*: 0$",
            id="role",
        ),
        pytest.param(
            lambda s: replace(s.members[0], claim={}),
            r"^recall set member claim has the wrong type: dict$",
            id="claim",
        ),
        pytest.param(
            lambda s: replace(s.members[0], evidence={}),
            r"^recall set member evidence has the wrong type: dict$",
            id="evidence",
        ),
        pytest.param(
            lambda s: replace(s.members[0], evidence=RecallUnknownEvidence(0)),
            r"^recall set evidence type must be a string$",
            id="evidence-tag",
        ),
        pytest.param(
            lambda s: replace(s.spans[0].readings[0], kind=0),
            r"^recall set reading kind must be one of .*: 0$",
            id="reading-kind",
        ),
    ],
)
def test_http_recall_set_values_refuse_invalid_names_and_children(build: Any, refusal: str) -> None:
    (decoded,) = decode(body()).sets
    with pytest.raises(ValueError, match=refusal):
        build(decoded)


def test_http_recall_set_values_accept_every_declared_name_on_construction() -> None:
    (decoded,) = decode(body()).sets
    member = decoded.members[0]
    reading = decoded.spans[0].readings[0]
    for truncation in ("budget", "deadline", "unknown"):
        assert replace(decoded, truncation=truncation).truncation == truncation
    for role in ("object", "subject", "unknown"):
        assert replace(member, role=role).role == role
    for kind in ("relation", "relation_of", "class", "holds", "unknown"):
        assert replace(reading, kind=kind).kind == kind
    assert replace(member, evidence=RecallUnknownEvidence("future")).evidence.type == "future"
    assert replace(decoded, holder=RecallEntityRef(MARIA, None, None)).holder.id == MARIA


def test_http_recall_set_names_decode_to_values_construction_accepts() -> None:
    fixture = body()
    wire_set = fixture["sets"][0]
    wire_set["truncation"] = "a_future_reason"
    wire_set["members"][0]["role"] = "a_future_role"
    wire_set["spans"][0]["readings"][0]["kind"] = "a_future_kind"
    (decoded,) = decode(fixture).sets
    assert decoded.truncation == "unknown"
    assert decoded.members[0].role == "unknown"
    assert decoded.spans[0].readings[0].kind == "unknown"
    assert replace(decoded) == decoded


MARIA = "33333333-3333-3333-3333-333333333333"


def test_http_recall_unknown_premise_names_why_and_the_memories_it_read() -> None:
    premise = decode(
        body(
            premise={
                "state": "unknown",
                "asked": [MARIA],
                "found": [],
                "unknown": "extraction_pending",
                "claims": [],
                "memories": [
                    {
                        "memory": "340282366920938463463374607431768211455",
                        "extraction": "pending",
                        "unresolved": 0,
                    },
                    {"memory": "7", "extraction": "settled", "unresolved": 2},
                ],
            }
        )
    ).premise
    assert premise is not None
    assert premise.state == "unknown"
    assert premise.unknown == "extraction_pending"
    assert premise.contradiction is None
    assert premise.claims == []
    assert premise.memories == [
        RecallPremiseMemory("340282366920938463463374607431768211455", "pending", 0),
        RecallPremiseMemory("7", "settled", 2),
    ]


def test_http_recall_contradicted_premise_cites_claims_with_how_each_subject_was_decided() -> None:
    def claim(statement: str, basis: dict[str, Any]) -> dict[str, Any]:
        return {"statement": statement, "memory": "41", "subject": MARIA, "basis": basis}

    premise = decode(
        body(
            premise={
                "state": "contradicted",
                "asked": [MARIA],
                "found": [],
                "contradiction": "value",
                "claims": [
                    claim(ADA["id"], {"basis": "declared", "agent": "creator"}),
                    claim(ADA["id"], {"basis": "composer", "label": "pro_form"}),
                    claim(ADA["id"], {"basis": "composer", "label": None}),
                    claim(ADA["id"], {"basis": "unrecorded"}),
                    claim(ADA["id"], {"basis": "a_future_basis"}),
                ],
                "memories": [{"memory": "41", "extraction": "a_future_state", "unresolved": 0}],
            }
        )
    ).premise
    assert premise is not None
    assert (premise.state, premise.contradiction, premise.unknown) == (
        "contradicted",
        "value",
        None,
    )
    assert [c.basis for c in premise.claims] == [
        {"basis": "declared", "agent": "creator"},
        {"basis": "composer", "label": "pro_form"},
        {"basis": "composer", "label": None},
        {"basis": "unrecorded"},
        {"basis": "unknown"},
    ]
    assert premise.claims[0] == RecallPremiseClaim(
        ADA["id"], "41", MARIA, {"basis": "declared", "agent": "creator"}
    )
    assert premise.memories[0].extraction == "unknown"


@pytest.mark.parametrize("field", ["claims", "memories"])
def test_http_recall_premise_requires_claims_and_memories(field: str) -> None:
    premise: dict[str, Any] = {
        "state": "no_evidence",
        "asked": [],
        "found": [],
        "claims": [],
        "memories": [],
    }
    del premise[field]
    with pytest.raises(KeyError, match=rf"^'{field}'$"):
        decode(body(premise=premise))


CLINIC = {"type": "literal", "text": "Northside Clinic"}


def sees_edge(**overrides: Any) -> dict[str, Any]:
    return {
        "evidence": {"type": "claim", "statement_id": "33333333-3333-3333-3333-333333333333"},
        "relation": {"class": "sense", "label": "sees"},
        "direction": "forward",
        "from": ADA,
        "to": CLINIC,
        "memories": [{"memory_id": "170", "quote": "Ada sees Dr. Lee"}],
        **overrides,
    }


def path(**overrides: Any) -> dict[str, Any]:
    return {
        "anchor": {"entity": ADA, "operand": 0, "ambiguous": False},
        "edges": [sees_edge()],
        "answer": CLINIC,
        "completion": {"state": "complete"},
        "score": 0.5,
        "truncated_steps": 1,
        **overrides,
    }


def test_http_recall_paths_decode_with_their_completion_and_answer() -> None:
    partial = path(
        anchor={"entity": ADA, "operand": 1, "ambiguous": True},
        edges=[
            sees_edge(
                direction="backward",
                memories=[{"memory_id": "340282366920938463463374607431768211455", "quote": None}],
            )
        ],
        answer=None,
        completion={"state": "partial", "reached": 1, "of": 2, "stop": "a_future_stop"},
        score=0.25,
        truncated_steps=0,
    )
    complete, stopped = decode(body(paths=[path(), partial])).paths
    assert complete.is_complete
    assert complete.completion == "complete"
    assert complete.answer == RecallLiteralValue("Northside Clinic")
    assert complete.anchor == RecallPathAnchor(
        RecallEntityRef(ADA["id"], "Ada", "person"), 0, False
    )
    (edge,) = complete.edges
    assert edge.evidence == RecallPathClaimEvidence("33333333-3333-3333-3333-333333333333")
    assert edge.direction == "forward"
    assert edge.relation == RecallClaimRelation("sense", "sees")
    assert edge.from_ == RecallEntityRef(ADA["id"], "Ada", "person")
    assert edge.to == RecallLiteralValue("Northside Clinic")
    assert edge.memories == (RecallPathMemory("170", "Ada sees Dr. Lee"),)
    assert (complete.score, complete.truncated_steps) == (0.5, 1)

    assert not stopped.is_complete
    assert stopped.completion == RecallPathPartial(1, 2, "unknown")
    assert stopped.answer is None
    assert stopped.anchor.operand == 1
    assert stopped.anchor.ambiguous
    assert stopped.edges[0].direction == "backward"
    assert stopped.edges[0].memories[0].quote is None

    assert decode(body()).paths == []


@pytest.mark.parametrize(
    ("stop", "of"), [("deadline", 2), ("rows", 3), ("no_edge", 2), ("kind_mismatch", 1)]
)
def test_http_recall_partial_paths_name_why_the_walk_stopped(stop: str, of: int) -> None:
    partial = path(
        answer=None, completion={"state": "partial", "reached": 1, "of": of, "stop": stop}
    )
    (only,) = decode(body(paths=[partial])).paths
    assert only.completion == RecallPathPartial(1, of, stop)


def test_http_recall_names_unknown_path_completions_and_directions() -> None:
    future = path(
        edges=[sees_edge(direction="sideways")],
        answer=None,
        completion={"state": "a_future_state"},
    )
    (only,) = decode(body(paths=[future])).paths
    assert only.completion == "unknown"
    assert only.edges[0].direction == "unknown"


@pytest.mark.parametrize(
    "overrides",
    [
        {"answer": None},
        {"answer": {"type": "literal", "text": "Eastside Clinic"}},
        {"edges": [], "truncated_steps": 0},
        {"completion": {"state": "partial", "reached": 1, "of": 2, "stop": "no_edge"}},
        {
            "answer": None,
            "completion": {"state": "partial", "reached": 2, "of": 3, "stop": "no_edge"},
        },
        {
            "answer": None,
            "completion": {"state": "partial", "reached": 1, "of": 1, "stop": "rows"},
        },
        {"truncated_steps": 2},
    ],
)
def test_http_recall_refuses_a_path_whose_completion_disagrees_with_its_edges(
    overrides: dict[str, Any],
) -> None:
    with pytest.raises(ValueError, match="completion disagrees"):
        decode(body(paths=[path(**overrides)]))


@pytest.mark.parametrize(
    ("mutate", "refusal"),
    [
        (lambda f: f.update(paths=[path()] * 7), "paths"),
        (
            lambda f: f.update(
                paths=[path(edges=[sees_edge()] * 9, completion={"state": "a_future_state"})]
            ),
            "edges",
        ),
        (
            lambda f: f.update(
                paths=[path(edges=[sees_edge(memories=[{"memory_id": "1", "quote": None}] * 3)])]
            ),
            "memories",
        ),
    ],
)
def test_http_recall_refuses_paths_past_their_bounds(mutate: Any, refusal: str) -> None:
    fixture = body()
    mutate(fixture)
    with pytest.raises(ValueError, match=refusal):
        decode(fixture)
    assert len(decode(body(paths=[path()] * 6)).paths) == 6


@pytest.mark.parametrize(
    "memory_id",
    [
        pytest.param(str(int(LARGE_MEMORY_ID) + 1), id="overflow"),
        pytest.param("0x1", id="non-decimal"),
        pytest.param(1, id="json-number"),
    ],
)
def test_http_recall_refuses_invalid_claim_source_memory_ids(memory_id: object) -> None:
    fixture = body()
    fixture["memories"][0]["claims"][0]["sources"]["first"][0]["memory_id"] = memory_id
    with pytest.raises(ValueError, match="claim source memory_id must be an unsigned 128-bit"):
        decode(fixture)


@pytest.mark.parametrize("ordinal", [-1, 1 << 64, "4", True])
def test_http_recall_refuses_invalid_claim_source_session_ordinals(ordinal: object) -> None:
    fixture = body()
    fixture["memories"][0]["claims"][0]["sources"]["first"][0]["session_ordinal"] = ordinal
    with pytest.raises(ValueError, match="claim source session_ordinal must be an unsigned 64-bit"):
        decode(fixture)


@pytest.mark.parametrize(
    "memory_id",
    [
        pytest.param(str(int(LARGE_MEMORY_ID) + 1), id="overflow"),
        pytest.param("0x1", id="non-decimal"),
        pytest.param(1, id="json-number"),
    ],
)
def test_http_recall_refuses_invalid_path_memory_ids(memory_id: object) -> None:
    edge = sees_edge(memories=[{"memory_id": memory_id, "quote": None}])
    with pytest.raises(ValueError, match="path memory_id must be an unsigned 128-bit"):
        decode(body(paths=[path(edges=[edge])]))


def test_http_recall_caps_path_quotes_at_160_utf8_bytes() -> None:
    at_cap = sees_edge(memories=[{"memory_id": "170", "quote": "é" * 80}])
    assert decode(body(paths=[path(edges=[at_cap])])).paths[0].edges[0].memories[0].quote == (
        "é" * 80
    )
    over = sees_edge(memories=[{"memory_id": "170", "quote": "a" + "é" * 80}])
    with pytest.raises(ValueError, match="path quote must be at most 160 UTF-8 bytes"):
        decode(body(paths=[path(edges=[over])]))


def test_http_recall_premise_held_only_by_another_subject_is_unknown_with_other_holder() -> None:
    premise = decode(
        body(
            premise={
                "state": "unknown",
                "asked": [MARIA],
                "found": [ADA["id"]],
                "unknown": "other_holder",
                "claims": [
                    {
                        "statement": ADA["id"],
                        "memory": "41",
                        "subject": ADA["id"],
                        "basis": {"basis": "unrecorded"},
                    }
                ],
                "memories": [{"memory": "41", "extraction": "settled", "unresolved": 0}],
            }
        )
    ).premise
    assert premise is not None
    assert (premise.state, premise.unknown, premise.contradiction) == (
        "unknown",
        "other_holder",
        None,
    )
    assert premise.found == [ADA["id"]]
    assert premise.claims[0].subject == ADA["id"]
