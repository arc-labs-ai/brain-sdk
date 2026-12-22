"""HTTP recall response contracts for matched statements in JSON."""

import json

import pytest
from http_responses import memory_hit, recall_response

from brain_db_sdk.http.types import MatchedStatement, Polarity, RecallResult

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
        MatchedStatement("Ana likes tea", "Ana", EVENT_TIME, Polarity.POSITIVE),
        MatchedStatement("Ana does not like coffee", "Ana", None, Polarity.NEGATIVE),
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


def test_http_recall_requires_matched_statements() -> None:
    hit = memory_hit(matched_statements=[])
    del hit["matched_statements"]
    body = recall_response(memories=[hit], cumulative_count=1)

    with pytest.raises(KeyError, match=r"^'matched_statements'$"):
        RecallResult.from_dict(json.loads(json.dumps(body)))
