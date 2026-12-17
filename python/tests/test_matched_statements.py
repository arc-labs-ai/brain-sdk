"""Recall response contracts for matched statements in CBOR and JSON."""

import json
from pathlib import Path

import pytest
from corpus_fixtures import read_body_fixture
from http_responses import memory_hit, recall_response

from brain_db_sdk.http.types import MatchedStatement as HttpMatchedStatement
from brain_db_sdk.http.types import Polarity, RecallResult
from brain_db_sdk.wire.cbor import from_cbor, to_cbor
from brain_db_sdk.wire.types import (
    MatchedStatement,
    RecallResponseFrame,
    RetrieverName,
    decode_payload,
)

EVENT_TIME = 1_800_000_000_000_000_001
FACTS = [
    {
        "text": "Ana likes tea",
        "subject": "Ana",
        "event_at_unix_nanos": EVENT_TIME,
        "polarity": "positive",
    },
    {
        "text": "Ana does not like coffee",
        "subject": "Ana",
        "event_at_unix_nanos": None,
        "polarity": "negative",
    },
]


def test_wire_recall_matched_statements() -> None:
    corpus = Path(__file__).resolve().parents[2] / "conformance" / "corpus"
    fixture = from_cbor(read_body_fixture(corpus, "resp_recall"))
    hit = {**fixture["memories"][0], "memory_id": 1}
    hit["exchange"] = [
        {
            "memory_id": 2**100,
            "text": "",
            "created_at_unix_nanos": 1,
            "speaker": None,
            "matched": False,
        },
        {
            "memory_id": 1,
            "text": "Tea",
            "said_at": {"Instant": {"nanos": EVENT_TIME, "precision": "Nanos", "zone": None}},
            "created_at_unix_nanos": 2,
            "speaker": None,
            "matched": True,
        },
    ]
    body = {
        "shape": 5,
        "shape_disposition": 0,
        "claims": [],
        "claims_next_cursor": [],
        "evidence_complete": False,
        "memories": [
            {**hit, "matched_statements": FACTS, "contributing_retrievers": [0, 1, 2, 3]},
            {**hit, "matched_statements": [], "contributing_retrievers": [0]},
        ],
        "is_final": True,
        "cumulative_count": 2,
        "estimated_remaining": None,
    }
    response = decode_payload(RecallResponseFrame, to_cbor(body))
    matched, empty = response.memories
    assert matched.matched_statements == [
        MatchedStatement("Ana likes tea", "Ana", EVENT_TIME, "positive"),
        MatchedStatement("Ana does not like coffee", "Ana", None, "negative"),
    ]
    assert type(matched.matched_statements[0].event_at_unix_nanos) is int
    assert RetrieverName.STATEMENT == 3
    assert matched.contributing_retrievers == [0, 1, 2, 3]
    assert empty.matched_statements == []

    payload = from_cbor(to_cbor(response.to_map()))
    assert isinstance(payload, dict)
    encoded = payload["memories"]
    assert encoded[0]["matched_statements"] == FACTS
    assert encoded[0]["contributing_retrievers"] == [0, 1, 2, 3]
    assert encoded[1]["matched_statements"] == []
    keys = list(encoded[0])
    assert keys[keys.index("text") + 1] == "matched_statements"
    assert keys[keys.index("matched_question") + 1] == "exchange"
    assert [turn.matched for turn in matched.exchange] == [False, True]
    assert matched.exchange[1].memory_id == matched.memory_id
    assert matched.exchange[0].said_at is None
    assert encoded[0]["exchange"] == hit["exchange"]


def test_http_recall_matched_statements() -> None:
    body = recall_response(
        memories=[
            memory_hit(
                matched_statements=FACTS,
                contributing_retrievers=["semantic", "lexical", "graph", "statement", "future"],
            ),
            memory_hit(matched_statements=[]),
        ],
        cumulative_count=2,
    )
    response = RecallResult.from_dict(json.loads(json.dumps(body)))
    matched, empty = response.memories
    assert matched.matched_statements == [
        HttpMatchedStatement("Ana likes tea", "Ana", EVENT_TIME, Polarity.POSITIVE),
        HttpMatchedStatement("Ana does not like coffee", "Ana", None, Polarity.NEGATIVE),
    ]
    assert type(matched.matched_statements[0].event_at_unix_nanos) is int
    assert matched.contributing_retrievers == [
        "semantic",
        "lexical",
        "graph",
        "statement",
        "unknown",
    ]
    assert empty.matched_statements == []


@pytest.mark.parametrize("field", ["matched_statements", "exchange"])
def test_wire_recall_requires_hit_arrays(field: str) -> None:
    hit = memory_hit(
        memory_id=1,
        kind=0,
        space_id=bytes(16),
        graph=None,
        contributing_retrievers=[0],
        matched_statements=[],
    )
    del hit[field]
    body = {
        "shape": 5,
        "shape_disposition": 0,
        "claims": [],
        "claims_next_cursor": [],
        "evidence_complete": False,
        "memories": [hit],
        "is_final": True,
        "cumulative_count": 1,
        "estimated_remaining": None,
    }

    with pytest.raises(KeyError, match=rf"^'{field}'$"):
        decode_payload(RecallResponseFrame, to_cbor(body))


def test_http_recall_requires_matched_statements() -> None:
    hit = memory_hit(matched_statements=[])
    del hit["matched_statements"]
    body = recall_response(memories=[hit], cumulative_count=1)

    with pytest.raises(KeyError, match=r"^'matched_statements'$"):
        RecallResult.from_dict(json.loads(json.dumps(body)))
