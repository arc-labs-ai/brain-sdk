"""The enumerated values of the HTTP contract, as the names the edge sends.

Every enumeration on the JSON surface is a lowercase ``snake_case`` name. A
request sends one of the names listed here. A response may carry a name this
build was not made with — Brain gains kinds, stages and states over time, and
the edge itself sends ``"unknown"`` for a value it does not recognise — so a
response field typed with one of these aliases holds ``"unknown"`` for any
name outside its set when the alias declares that value.
"""

from __future__ import annotations

from typing import Any, Literal, get_args

MemoryKind = Literal["episodic", "semantic", "consolidated", "unknown"]
MemoryState = Literal["active", "tombstoned", "unknown"]
StageKind = Literal["auto_edge", "temporal_edge", "extractor", "embedding", "unknown"]
WaitMode = Literal["ack", "derived"]
Want = Literal["singular", "set", "scalar", "passages"]
RecallScope = Literal["space", "namespace"]
MemoryListSort = Literal["created"]
MemoryPipelineFilter = Literal["settled", "processing", "failed"]
MemoryStateFilter = Literal["current", "superseded", "forgotten"]
MemoryListTimeAxis = Literal["created", "occurred"]
RetireReason = Literal[
    "source_memory_forgotten", "user_request", "schema_invalidation", "extractor_retraction"
]
ClaimState = Literal[
    "current",
    "superseded",
    "contested",
    "stale",
    "unsupported",
    "retracted",
    "voided",
    "unspecified",
]
TrustTier = Literal["reported", "observed", "asserted", "curated", "unknown"]
EmptyReason = Literal["no_cell", "no_current_claim", "not_in_force", "unknown"]
ShapeDisposition = Literal["not_declared", "honoured", "displaced", "unknown"]
Relevance = Literal["unjudged", "matched", "no_match", "unknown"]
#: The part of the read pipeline a recall answered without.
#: ``semantic_unavailable``: the embedding endpoint has not verified the
#: deployment's vector space or is unreachable, so the query was not embedded
#: and the answer was read without the semantic lane — term, entity and
#: structured matches only. A later recall reads the full pipeline once the
#: endpoint answers.
RecallDegraded = Literal["semantic_unavailable", "unknown"]
PremiseState = Literal["supported", "contradicted", "no_evidence", "contested", "unknown"]
RetrieverName = Literal["semantic", "lexical", "graph", "statement", "unknown"]
RecallClaimKind = Literal["event", "state", "unknown"]
RecallClaimCurrency = Literal["current", "ended", "superseded", "contested", "unknown"]
RecallPropertyCardinality = Literal["one", "many", "unknown"]
RecallFacetKeyKind = Literal["relation", "class", "holds", "unknown"]
RecallTraceEvidencePart = Literal["claims", "facets", "unknown"]
EdgeKind = Literal[
    "caused",
    "followed_by",
    "derived_from",
    "similar_to",
    "contradicts",
    "supports",
    "references",
    "part_of",
    "supersedes",
    "unknown",
]
ResolutionTier = Literal[
    "none", "exact", "fuzzy", "embedding", "disambiguated", "created", "unknown"
]
SchemaSeverity = Literal["info", "warning", "error"]
ExtractorKind = Literal["pattern", "classifier", "llm"]
SchemaDropTarget = Literal["predicate", "relation_type"]
TombstoneReason = Literal[
    "none",
    "source_memory_forgotten",
    "user_request",
    "schema_invalidation",
    "extractor_retraction",
    "retract",
    "retention_expired",
    "unknown",
]
EdgeEndKind = Literal["memory", "entity", "unknown"]
EdgeOrigin = Literal["explicit", "auto_derived", "unknown"]
UnknownReason = Literal["rebuilding", "unavailable", "unknown"]
TraceStatus = Literal["ok", "skipped", "failed", "timeout", "unknown"]
TraceItemKind = Literal["memory", "statement", "entity", "relation", "unknown"]
RetrieverStatus = Literal["success", "skipped", "timeout", "failure", "unknown"]
Coverage = Literal["empty", "covered", "behind", "diverged", "unavailable"]
ReadStrategy = Literal[
    "rescore", "codes_then_rescore", "resident_hnsw", "shared_hnsw", "mixed", "unknown"
]
ProjectorDropCause = Literal[
    "not_memory_backed",
    "statement_has_no_evidence_memory",
    "duplicate_memory",
    "memory_row_missing",
    "memory_tombstoned",
    "out_of_caller_scope",
    "unknown",
]
ResolutionOutcome = Literal[
    "not_declared",
    "honoured",
    "displaced_contested",
    "displaced_empty_no_cell",
    "displaced_empty_no_current_claim",
    "displaced_empty_not_in_force",
    "displaced_one_current_claim",
    "displaced_multi_valued",
    "unknown",
]
DropReason = Literal["filter", "exclude", "budget", "diversity", "lane_declined", "unknown"]
SchemaDeclKind = Literal["entity_type", "predicate", "relation_type", "unknown"]


def decode(alias: object, value: object) -> Any:  # noqa: ANN401 - each caller's field states the alias
    """Decode a response name against its declared Literal values."""
    declared = get_args(alias)
    if isinstance(value, str) and value in declared:
        return value
    if "unknown" in declared:
        return "unknown"
    raise ValueError(f"invalid response name: {value!r}")
