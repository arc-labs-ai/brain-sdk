"""HTTP recall response contracts for hit claims and facets in JSON."""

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


@pytest.mark.parametrize("field", ["claims", "facets"])
def test_http_recall_requires_claims_and_facets(field: str) -> None:
    fixture = body()
    if field == "claims":
        del fixture["memories"][1]["claims"]
    else:
        del fixture["facets"]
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
