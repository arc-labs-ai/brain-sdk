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
        "lsn": 7,
        "space_id": "00000000-0000-0000-0000-000000000001",
        "session_id": 0,
        "edges_out_count": 0,
        "embedding_model_fp": "00" * 16,
        "pending_stages": ["extractor"],
        "has_active_schema": False,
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
        "salience": 0.5,
        "kind": "episodic",
        "ingested_at": ingested_at,
        "space_id": "00000000-0000-0000-0000-000000000001",
        "session_id": 0,
        "last_accessed_at_unix_nanos": 1,
        "edges": None,
        "contributing_retrievers": ["semantic"],
        "matched_statements": [],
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
        "access_count": 0,
        "lsn": 7,
        "flags": 0,
        "consolidated_at_unix_nanos": None,
        "edges_out_count": 0,
        "edges_in_count": 0,
        **overrides,
    }


def memory_inspect_response(
    memory_id: str, text: str, source_context: dict[str, Any], **overrides: Any
) -> dict[str, Any]:
    """A traced memory with an independent ingest clock and optional source time."""
    record = {
        "memory_id": memory_id,
        "kind": 0,
        "salience": 0.5,
        "ingested_at": str(INGESTED_AT),
        "vector_dim": 0,
        "text_len": len(text.encode()),
        "lsn": 7,
    }
    if "created_at" in source_context:
        record["created_at"] = source_context["created_at"]
    return {
        "memory_id": memory_id,
        "text": text,
        "source_context": source_context,
        "artifact": {"vector": [], "record": record, "keyword_fields": [], "graph": None},
        "edges": [],
        "edge_total_count": 0,
        "edges_truncated": False,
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


def space_status_response(**schema_rederivation: Any) -> dict[str, Any]:
    """A settled write frontier with independent schema re-derivation progress."""
    return {
        "accepted_write_lsn": "7",
        "settled_through_lsn": "7",
        "settled": True,
        "extraction_pending": "0",
        "entity_resolution_pending": "0",
        "statement_indexing_pending": "0",
        "lexical_publication_pending": "0",
        "statement_vectors_queued": "0",
        "statement_vectors_in_flight": "0",
        "auto_edges_pending": "0",
        "temporal_edges_pending": "0",
        "failed_writes": "0",
        "first_failure": None,
        "latest_failure": None,
        "schema_rederivation": schema_rederivation,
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
