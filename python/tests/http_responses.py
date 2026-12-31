"""Complete edge JSON bodies for the HTTP tier's canned responses.

Each builder returns every field the edge's DTO always serializes, so a test
overrides only the fields it is about.
"""

from __future__ import annotations

from typing import Any

INGESTED_AT = 1_760_000_000_000_000_003


def encode_response(**overrides: Any) -> dict[str, Any]:
    """An `EncodeResponseDto` body."""
    return {
        "memory_id": "1",
        "was_deduplicated": False,
        "salience": 0.5,
        "kind": "episodic",
        "ingested_at": str(INGESTED_AT),
        "auto_edges_added": 0,
        "lsn": "7",
        "space_id": "00000000-0000-0000-0000-000000000001",
        "session_id": None,
        "edges_out_count": 0,
        "embedding_model_fp": "00" * 16,
        "pending_stages": ["extractor"],
        "has_active_schema": False,
        "processing_lag": 0,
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
    ingested_at = overrides.get("ingested_at", str(INGESTED_AT))
    creator = overrides.get("creator")
    return {
        "creator": creator,
        "memory_id": "1",
        "text": "t",
        "similarity_score": 0.9,
        "fused_score": 0.03,
        "rerank_score": None,
        "confidence": 1.0,
        "salience_now": 0.5,
        "kind": "episodic",
        "ingested_at": ingested_at,
        "space_id": "00000000-0000-0000-0000-000000000001",
        "session_id": None,
        "edges": None,
        "contributing_retrievers": ["semantic"],
        "claims": [],
        "exchange": [
            {
                "memory_id": overrides.get("memory_id", "1"),
                "text": overrides.get("text", "t"),
                "ingested_at": ingested_at,
                "creator": creator,
                "matched": True,
                **{key: overrides[key] for key in ("created_at", "assertion") if key in overrides},
            }
        ],
        "salience_initial": 0.5,
        "lsn": "7",
        "flags": 0,
        "consolidated_at_unix_nanos": None,
        "edges_out_count": 0,
        "edges_in_count": 0,
        **overrides,
    }


def memory_inspect_response(
    memory_id: str, text: str, source_context: dict[str, Any], **overrides: Any
) -> dict[str, Any]:
    """A traced memory: its anatomy sections and its source context."""
    return {
        "memory_id": memory_id,
        "text": text,
        "sections": {"links": {"items": [], "total": 0, "truncated": False}},
        "pending": [],
        "source_context": source_context,
        **overrides,
    }


def recall_response(**overrides: Any) -> dict[str, Any]:
    """A `RecallResponseDto` body for a `passages` answer."""
    return {
        "shape": "passages",
        "evidence_complete": True,
        "memories": [],
        "shape_disposition": "not_declared",
        "relevance": "unjudged",
        "claims": [],
        "sets": [],
        "paths": [],
        "is_final": True,
        "cumulative_count": 0,
        "settled_through_lsn": "0",
        "accepted_write_lsn": "0",
        "checked_answer": None,
        **overrides,
    }


def space_status_response(**schema_rederivation: Any) -> dict[str, Any]:
    """A settled write frontier with independent schema re-derivation progress."""
    return {
        "accepted_write_lsn": "7",
        "settled_through_lsn": "7",
        "settled": True,
        "quiescent": True,
        "embedding_pending": 0,
        "extraction_pending": 0,
        "entity_resolution_pending": 0,
        "statement_indexing_pending": 0,
        "lexical_publication_pending": 0,
        "statement_vectors_queued": 0,
        "statement_vectors_in_flight": 0,
        "links_pending": 0,
        "auto_edges_pending": 0,
        "temporal_edges_pending": 0,
        "consolidation_pending": 0,
        "failed_writes": 0,
        "open_references": 0,
        "ambiguous_references": 0,
        "unkeyed_references": 0,
        "refused_facts": 0,
        "first_failure": None,
        "latest_failure": None,
        "schema_rederivation": schema_rederivation,
        "processing_lag": 0,
        "processing_lag_budget": 1_024,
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
        "stored_at": 1,
        "restore_until": 30,
        "source": {"client_request_id": "request-1", "key_id": "key-1"},
        "pipeline": {
            "settled": False,
            "halted": True,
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
                "count_exact": True,
                "items": [{**row, "via": ["entity-1", "pair-2"]}],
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
