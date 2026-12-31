"""HTTP recall entity references and member evidence refuse shapes brain-edge never sends."""

from dataclasses import replace
from typing import Any

import pytest

from brain_db_sdk.http import RecallUnknownEvidence
from brain_db_sdk.http.types import (
    RecallClaimRelation,
    RecallEntityRef,
    RecallEntityValue,
    RecallHitClaim,
    RecallLiteralValue,
    RecallMemberHit,
    RecallMemberQuote,
    RecallPathAnchor,
    RecallPathClaimEvidence,
    RecallPathEdge,
    RecallSetMember,
)

ADA_ID = "11111111-1111-1111-1111-111111111111"
ADA = {"id": ADA_ID, "name": "Ada", "kind": "person"}


def hit_claim() -> dict[str, Any]:
    return {
        "holder": ADA,
        "subject_text": "Ada",
        "relation": {"class": "sense", "label": "likes"},
        "value": {"type": "literal", "text": "tea"},
        "polarity": "positive",
        "modality": "actual",
        "kind": "state",
        "event_at_unix_nanos": None,
        "assertion_times": [],
        "currency": "current",
        "sources": {"count": 1, "first": [{"memory_id": "1", "session_ordinal": None}]},
    }


def member(evidence: dict[str, Any]) -> dict[str, Any]:
    return {
        "claim": hit_claim(),
        "role": "subject",
        "occurrences": [{"memory_id": "1", "session_ordinal": None, "at_unix_nanos": 5}],
        "occurrence_total": 1,
        "evidence": evidence,
    }


def test_entity_refs_and_evidence_the_edge_sends_are_accepted() -> None:
    ada = RecallEntityRef.from_dict(ADA)
    assert ada == RecallEntityRef(ADA_ID, "Ada", "person")
    unnamed = RecallEntityRef.from_dict({"id": ADA_ID, "name": None, "kind": None})
    assert (unnamed.name, unnamed.kind) == (None, None)
    assert RecallPathAnchor(ada, 0, False).entity is ada
    assert RecallEntityValue(ada, ("dog",)).entity is ada
    assert RecallUnknownEvidence("future").type == "future"
    decoded = RecallSetMember.from_dict(member({"type": "future_evidence", "rank": 0}))
    assert decoded.evidence == RecallUnknownEvidence("future_evidence")
    assert RecallSetMember.from_dict(member({"type": "hit", "rank": 2})).evidence == (
        RecallMemberHit(2)
    )
    quote = RecallSetMember.from_dict(member({"type": "quote", "memory_id": "1", "text": "hi"}))
    assert quote.evidence == RecallMemberQuote("1", "hi")


@pytest.mark.parametrize(
    ("fields", "message"),
    [
        ({"id": 7, "name": "Ada", "kind": "person"}, "recall entity id must be a string"),
        ({"id": ADA_ID, "name": 7, "kind": "person"}, "recall entity name must be a string"),
        ({"id": ADA_ID, "name": "Ada", "kind": 7}, "recall entity kind must be a string"),
    ],
)
def test_entity_ref_refuses_a_number_field(fields: dict[str, Any], message: str) -> None:
    with pytest.raises(ValueError, match=message):
        RecallEntityRef(**fields)
    with pytest.raises(ValueError, match=message):
        RecallEntityRef.from_dict(fields)


@pytest.mark.parametrize("key", ["id", "name", "kind"])
def test_entity_ref_decode_refuses_a_missing_key(key: str) -> None:
    body = {k: v for k, v in ADA.items() if k != key}
    with pytest.raises(ValueError, match=f"recall entity is missing {key}"):
        RecallEntityRef.from_dict(body)


def test_entity_ref_decode_refuses_a_non_object() -> None:
    with pytest.raises(ValueError, match="recall entity must be an object"):
        RecallEntityRef.from_dict(7)  # type: ignore[arg-type]


@pytest.mark.parametrize("tag", ["hit", "quote"])
def test_unknown_evidence_refuses_a_declared_tag(tag: str) -> None:
    with pytest.raises(ValueError, match=f"recall set evidence type '{tag}' is declared"):
        RecallUnknownEvidence(tag)


def test_claim_holder_must_be_an_entity_ref() -> None:
    claim = RecallHitClaim.from_dict(hit_claim())
    assert claim.holder == RecallEntityRef(ADA_ID, "Ada", "person")
    with pytest.raises(ValueError, match="recall claim holder has the wrong type"):
        replace(claim, holder=ADA)


def test_entity_value_must_hold_an_entity_ref() -> None:
    with pytest.raises(ValueError, match="recall entity value entity has the wrong type"):
        RecallEntityValue(ADA, ("dog",))  # type: ignore[arg-type]


def entity_value_claim(classes: object) -> dict[str, Any]:
    return {**hit_claim(), "value": {"type": "entity", "entity": ADA, "classes": classes}}


@pytest.mark.parametrize("classes", [[], ["dog"], ["dog", "tournament"]])
def test_entity_value_accepts_a_list_of_class_strings(classes: list[str]) -> None:
    value = RecallHitClaim.from_dict(entity_value_claim(classes)).value
    assert value == RecallEntityValue(RecallEntityRef(ADA_ID, "Ada", "person"), tuple(classes))


@pytest.mark.parametrize("classes", [{}, {"dog": 1}, "dog", 7])
def test_entity_value_decode_refuses_classes_that_are_not_a_list(classes: object) -> None:
    with pytest.raises(ValueError, match="recall entity value classes must be a list"):
        RecallHitClaim.from_dict(entity_value_claim(classes))


@pytest.mark.parametrize("classes", [[7], ["dog", 7], [None], [["dog"]]])
def test_entity_value_refuses_a_class_that_is_not_a_string(classes: list[object]) -> None:
    with pytest.raises(ValueError, match="recall entity value class must be a string"):
        RecallHitClaim.from_dict(entity_value_claim(classes))
    with pytest.raises(ValueError, match="recall entity value class must be a string"):
        RecallEntityValue(RecallEntityRef.from_dict(ADA), tuple(classes))  # type: ignore[arg-type]


def test_path_anchor_must_hold_an_entity_ref() -> None:
    with pytest.raises(ValueError, match="recall path anchor entity has the wrong type"):
        RecallPathAnchor(ADA, 0, False)  # type: ignore[arg-type]


def test_path_edge_from_must_be_an_entity_ref() -> None:
    edge = {
        "evidence": RecallPathClaimEvidence("44444444-4444-4444-4444-444444444444"),
        "relation": RecallClaimRelation("sense", "likes"),
        "direction": "forward",
        "to": RecallLiteralValue("tea"),
        "memories": (),
    }
    assert RecallPathEdge(from_=RecallEntityRef.from_dict(ADA), **edge).from_.id == ADA_ID
    with pytest.raises(ValueError, match="recall path edge from has the wrong type"):
        RecallPathEdge(from_=ADA, **edge)  # type: ignore[arg-type]
