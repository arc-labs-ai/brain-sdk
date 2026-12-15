"""Complete edge JSON bodies for the HTTP tier's canned responses.

Each builder returns every field the edge's DTO always serializes, so a test
overrides only the fields it is about.
"""

from __future__ import annotations

from typing import Any


def encode_response(**overrides: Any) -> dict[str, Any]:
    """An `EncodeResponseDto` body."""
    return {
        "memory_id": "1",
        "was_deduplicated": False,
        "salience": 0.5,
        "kind": "episodic",
        "created_at_unix_nanos": 1,
        "auto_edges_added": 0,
        "lsn": "7",
        "space_id": "00000000-0000-0000-0000-000000000001",
        "session_id": "0",
        "edges_out_count": 0,
        "embedding_model_fp": "00" * 16,
        "pending_stages": ["extractor"],
        "has_active_schema": False,
        **overrides,
    }


def forget_response(**overrides: Any) -> dict[str, Any]:
    """A `ForgetResponseDto` body."""
    return {
        "memory_id": "1",
        "was_already_forgotten": False,
        "edges_removed": 0,
        "restore_until": None,
        **overrides,
    }


def memory_reextract_response(**overrides: Any) -> dict[str, Any]:
    return {"memory_id": "42", "outcome": "queued", "write_lsn": "7", **overrides}


def memory_restore_response(**overrides: Any) -> dict[str, Any]:
    return {"memory_id": "42", "outcome": "restored", **overrides}


def memory_supersede_response(**overrides: Any) -> dict[str, Any]:
    return {
        "memory_id": "43",
        "superseded_id": "42",
        "lsn": "9007199254740993",
        "pending_stages": ["extractor"],
        **overrides,
    }


def memory_hit(**overrides: Any) -> dict[str, Any]:
    """A `MemoryHit` body."""
    return {
        "speaker": None,
        "memory_id": "1",
        "text": "t",
        "similarity_score": 0.9,
        "fused_score": 0.03,
        "rerank_score": None,
        "confidence": 1.0,
        "salience": 0.5,
        "kind": "episodic",
        "created_at_unix_nanos": 1,
        "space_id": "00000000-0000-0000-0000-000000000001",
        "session_id": "0",
        "last_accessed_at_unix_nanos": 1,
        "edges": None,
        "contributing_retrievers": ["semantic"],
        "matched_statements": [],
        "exchange": [
            {
                "memory_id": overrides.get("memory_id", "1"),
                "text": overrides.get("text", "t"),
                "occurred_at_unix_nanos": None,
                "created_at_unix_nanos": 1,
                "speaker": None,
                "matched": True,
            }
        ],
        "salience_initial": 0.5,
        "access_count": 0,
        "lsn": "7",
        "flags": 0,
        "consolidated_at_unix_nanos": None,
        "occurred_at_unix_nanos": None,
        "edges_out_count": 0,
        "edges_in_count": 0,
        **overrides,
    }


def recall_response(**overrides: Any) -> dict[str, Any]:
    """A `RecallResponseDto` body for a `passages` answer."""
    return {
        "shape": "passages",
        "evidence_complete": True,
        "memories": [],
        "shape_disposition": "not_declared",
        "claims": [],
        "is_final": True,
        "cumulative_count": 0,
        **overrides,
    }


def put_llm_credential_response(**overrides: Any) -> dict[str, Any]:
    """A `PutLlmCredentialDto` body."""
    return {
        "provider": "openai",
        "model": "gpt-4o-mini",
        "base_url": "https://api.openai.com/v1",
        "fingerprint": "…abcd",
        "created_at_unix_nanos": 1,
        **overrides,
    }


def memory_detail_response(row: dict[str, Any], **overrides: Any) -> dict[str, Any]:
    return {
        **row,
        "text_len": len(row["text"]),
        "lsn": "18446744073709551615",
        "occurred_at": None,
        "stored_at": 1,
        "restore_until": 30,
        "source": {"client_request_id": "request-1", "key_id": "key-1"},
        "pipeline": {
            "settled": False,
            "stages": [
                {
                    "stage": "extraction",
                    "state": "failed",
                    "cause": "retry_exhausted",
                    "attempt": 2,
                    "at": 10,
                }
            ],
        },
        **overrides,
    }


def memory_similar_response(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "data": [{**row, "score": 0.9}, {**row, "memory_id": "43", "score": 0.8}],
        "meta": {"incomplete": True},
    }


def memory_history_response(change: str = "fact_retracted") -> dict[str, Any]:
    return {
        "data": [{"at": 10, "change": change, "object_id": "fact-1", "by_memory": "42"}],
        "meta": {"next_cursor": "next/history+", "truncated_before": 1},
    }


def memory_related_response(row: dict[str, Any], group: str = "shared_entity") -> dict[str, Any]:
    return {
        "data": [
            {
                "group": group,
                "count": 2,
                "items": [{**row, "via": "entity-1"}],
                "next_cursor": "next/related+",
            }
        ],
        "meta": {},
    }


def session_detail_response(**overrides: Any) -> dict[str, Any]:
    return {
        "session_id": "9007199254740993",
        "title": "Example",
        "memory_count": 2,
        "created_at": 1,
        "last_active": 10,
        **overrides,
    }
