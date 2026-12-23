"""Recall response contract for the answer-level relevance verdict in CBOR."""

import pytest

from brain_db_sdk.errors import ProtocolError
from brain_db_sdk.wire.cbor import from_cbor, to_cbor
from brain_db_sdk.wire.types import (
    RecallRelevanceWire,
    RecallResponseFrame,
    RecallTraceDiagnostics,
    decode_payload,
)


def frame(**fields: object) -> dict[str, object]:
    return {
        "shape": 5,
        "shape_disposition": 0,
        "claims": [],
        "claims_next_cursor": [],
        "evidence_complete": True,
        "memories": [],
        "is_final": True,
        "cumulative_count": 0,
        "estimated_remaining": None,
        **fields,
    }


def test_a_no_match_answer_decodes_with_its_verdict_and_judged_hits() -> None:
    judged = {
        "verdict": 2,
        "memory_scale": {"answering": 40, "other": 900, "floor": 0.41},
        "question_scale": None,
        "statement_scale": {"answering": 6, "other": 14, "floor": None},
        "hits": [
            {
                "memory_id": 7,
                "cosine": 0.08,
                "memory": 0.02,
                "question_cosine": None,
                "question": None,
                "statement_cosine": 0.2,
                "statement": 0.0003,
                "terms": 0.1,
                "structured": False,
                "confidence": 0.1,
            }
        ],
    }
    trace_diagnostics = {
        "lexical_terms": [],
        "scorer_promotions": [],
        "scores": [],
        "graph_seed_ids": [],
        "graph_peer_ids": [],
        "graph_truncations": 0,
        "relevance": judged,
    }
    response = decode_payload(RecallResponseFrame, to_cbor(frame(relevance=2)))
    assert response.relevance == RecallRelevanceWire.NO_MATCH
    assert response.memories == []
    assert from_cbor(to_cbor(response.to_map()))["relevance"] == 2

    diagnostics = RecallTraceDiagnostics.from_map(trace_diagnostics)
    assert diagnostics.relevance is not None
    assert diagnostics.relevance.verdict == RecallRelevanceWire.NO_MATCH
    assert diagnostics.relevance.memory_scale is not None
    assert diagnostics.relevance.memory_scale.answering == 40
    assert diagnostics.relevance.question_scale is None
    assert diagnostics.relevance.statement_scale is not None
    assert diagnostics.relevance.statement_scale.answering == 6
    assert diagnostics.relevance.statement_scale.floor is None
    assert diagnostics.relevance.hits[0].statement_cosine == 0.2
    round_trip = from_cbor(to_cbor(diagnostics.to_map()))["relevance"]
    assert round_trip["statement_scale"] == {"answering": 6, "other": 14, "floor": None}
    assert round_trip["hits"][0]["statement"] is not None
    assert diagnostics.relevance.hits[0].memory_id == 7
    assert diagnostics.relevance.hits[0].question is None
    assert from_cbor(to_cbor(diagnostics.to_map()))["relevance"]["hits"][0]["structured"] is False


def test_a_frame_without_a_verdict_is_unjudged_and_an_unknown_verdict_is_refused() -> None:
    assert decode_payload(RecallResponseFrame, to_cbor(frame())).relevance == (
        RecallRelevanceWire.UNJUDGED
    )
    with pytest.raises(ProtocolError):
        decode_payload(RecallResponseFrame, to_cbor(frame(relevance=9)))


def test_an_http_no_match_answer_differs_from_an_empty_space() -> None:
    from http_responses import recall_response

    from brain_db_sdk.http.types import RecallResult

    no_match = RecallResult.from_dict(recall_response(relevance="no_match"))
    empty = RecallResult.from_dict(recall_response())
    assert (no_match.relevance, no_match.memories) == ("no_match", [])
    assert (empty.relevance, empty.memories) == ("unjudged", [])


def test_an_http_recall_reports_its_premise_check_by_entity_id() -> None:
    from http_responses import recall_response

    from brain_db_sdk.http.types import RecallResult

    checked = RecallResult.from_dict(
        recall_response(
            premise={
                "state": "contradicted",
                "asked": ["11111111-1111-1111-1111-111111111111"],
                "found": ["22222222-2222-2222-2222-222222222222"],
                "contradiction": "other_subject",
                "claims": [],
                "memories": [],
            }
        )
    )
    assert checked.premise is not None
    assert checked.premise.state == "contradicted"
    assert checked.premise.found == ["22222222-2222-2222-2222-222222222222"]
    assert checked.premise.contradiction == "other_subject"
    assert RecallResult.from_dict(recall_response()).premise is None
    future = RecallResult.from_dict(
        recall_response(
            premise={
                "state": "a_future_state",
                "asked": [],
                "found": [],
                "claims": [],
                "memories": [],
            }
        )
    )
    assert future.premise is not None and future.premise.state == "unknown"
    assert future.premise.unknown is None
    contested = RecallResult.from_dict(
        recall_response(
            premise={"state": "contested", "asked": [], "found": [], "claims": [], "memories": []}
        )
    )
    assert contested.premise is not None and contested.premise.state == "contested"
