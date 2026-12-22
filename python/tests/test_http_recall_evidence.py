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
