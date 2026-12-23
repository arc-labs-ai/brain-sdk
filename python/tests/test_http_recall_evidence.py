"""HTTP recall response contracts for hit claims, facets and graph paths in JSON."""

import json
from typing import Any

import pytest
from http_responses import memory_hit, recall_response

from brain_db_sdk.http.types import (
    Modality,
    Polarity,
    RecallClaimRelation,
    RecallEntityRef,
    RecallEntityValue,
    RecallLiteralValue,
    RecallPathAnchor,
    RecallPathMemory,
    RecallPathPartial,
    RecallPremiseClaim,
    RecallPremiseMemory,
    RecallQuantityValue,
    RecallResult,
    RecallUnknownValue,
)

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


def facet() -> dict[str, Any]:
    return {
        "holder": ADA,
        "key": {"label": "pet", "kind": "relation"},
        "members": [
            {
                "claim": {
                    **entity_claim(),
                    "relation": {"class": "holding", "label": "has"},
                    "value": {"type": "quantity", "value": "2.5", "high": "3", "unit": "kg"},
                    "currency": "ended",
                },
                "occurrences": [
                    {
                        "memory_id": "2",
                        "session_ordinal": 3,
                        "at_unix_nanos": 1_700_000_000_000_000_000,
                        "quote": None,
                    }
                ],
            }
        ],
        "total": 2,
        "truncated": True,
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
        facets=[facet()],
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


def test_http_recall_carries_facets_with_a_withheld_quote() -> None:
    (only,) = decode(body()).facets
    assert only.holder.name == "Ada"
    assert (only.key.label, only.key.kind) == ("pet", "relation")
    assert (only.total, only.truncated) == (2, True)
    (member,) = only.members
    assert member.claim.value == RecallQuantityValue("2.5", "3", "kg")
    assert member.claim.currency == "ended"
    (occurrence,) = member.occurrences
    assert occurrence.quote is None
    assert occurrence.at_unix_nanos == 1_700_000_000_000_000_000


def test_http_recall_names_unknown_claim_classes_and_values() -> None:
    fixture = body()
    claim = fixture["memories"][0]["claims"][0]
    claim["relation"] = {"class": "future_class", "label": "x"}
    claim["value"] = {"type": "future_value", "x": 1}
    claim["currency"] = "future_currency"
    fixture["facets"][0]["key"]["kind"] = "future_key"
    decoded = decode(fixture)
    first = decoded.memories[0].claims[0]
    assert first.relation == RecallClaimRelation("unknown", "x")
    assert first.value == RecallUnknownValue("future_value")
    assert first.currency == "unknown"
    assert decoded.facets[0].key.kind == "unknown"


@pytest.mark.parametrize(
    ("mutate", "refusal"),
    [
        (lambda f: f["memories"][1].update(claims=[literal_claim()] * 7), "claims"),
        (
            lambda f: f["memories"][0]["claims"][1]["sources"].update(count=2),
            "listed claim sources",
        ),
        (lambda f: f["facets"][0].update(truncated=False), "facet total"),
        (lambda f: f.update(facets=[facet()] * 7), "facets"),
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


@pytest.mark.parametrize("field", ["claims", "facets", "paths"])
def test_http_recall_requires_claims_facets_and_paths(field: str) -> None:
    fixture = body()
    if field == "claims":
        del fixture["memories"][1]["claims"]
    else:
        del fixture[field]
    with pytest.raises(KeyError, match=rf"^'{field}'$"):
        decode(fixture)


def test_http_recall_occurrence_with_no_known_date_reads_as_none() -> None:
    fixture = body()
    fixture["facets"][0]["members"][0]["occurrences"][0]["at_unix_nanos"] = None
    (occurrence,) = decode(fixture).facets[0].members[0].occurrences
    assert occurrence.at_unix_nanos is None
    assert occurrence.memory_id == "2"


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
        "statement": "33333333-3333-3333-3333-333333333333",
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
    assert (edge.statement, edge.direction) == ("33333333-3333-3333-3333-333333333333", "forward")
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
