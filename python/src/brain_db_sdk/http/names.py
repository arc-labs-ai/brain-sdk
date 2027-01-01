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
#: ``semantic_unavailable``: the cue has no eligible cached query vector, so
#: recall uses local term, entity and structured matches.
#: ``graph_walk``: the walk of the query's chain of relations
#: stopped at the deadline before its last relation, so ``paths`` includes
#: partial ones stopped at ``deadline``; a recall that also lost semantic
#: information reports that value instead. ``semantic_partial``: the semantic
#: lane stopped at the end of its share of the deadline after scoring part of
#: the space, so a memory it did not reach can be missing from the answer;
#: every returned memory's rank and score are exact. Reported over
#: ``semantic_approximate`` and ``graph_walk``. ``semantic_approximate``: the
#: semantic lane's candidates came from the space's approximate index, so a
#: memory the index did not offer can be missing from the answer; every
#: returned memory was re-read and re-scored exactly. Reported over
#: ``graph_walk``. ``slots_partial``: binding the query's subject slots against
#: the space's inventory stopped at its share of the deadline or its work
#: allowance before every slot was bound, so a memory reached only through an
#: unbound slot can be missing from the answer; every returned memory's rank
#: and score are exact. Reported over ``semantic_approximate`` and
#: ``graph_walk``.
RecallDegraded = Literal[
    "semantic_unavailable",
    "graph_walk",
    "semantic_partial",
    "semantic_approximate",
    "slots_partial",
    "unknown",
]
#: The outcome of a recall's premise check. ``unknown`` is a real state: the
#: premise could not be judged, and the premise's ``unknown`` field says why;
#: it is not ``no_evidence`` and not ``contradicted``. A state this build
#: cannot name also decodes to ``unknown``, with no reason.
PremiseState = Literal["supported", "contradicted", "no_evidence", "contested", "unknown"]
#: What contradicts a premise: ``other_subject``, another subject and no named
#: one holds the thing asked about under a relation the schema declares to hold
#: for one subject per object; ``value``, the named subject holds the asked
#: relation with another value and the relation holds one value at a time;
#: ``denied``, the named subjects' own claims deny it in more memories than
#: affirm it.
PremiseContradiction = Literal["other_subject", "value", "denied", "unknown"]
#: Why a premise could not be judged: ``unresolved``, a memory read states a
#: matching fact whose subject no reference resolved; ``extraction_pending``,
#: ``extraction_failed`` and ``read_fault``, a memory read ranking above every
#: settled one has not finished extraction, failed it, or could not be read;
#: ``other_holder``, no named subject holds a matching fact and other subjects
#: do, under no relation that excludes the named one, so ``found`` names them
#: and ``claims`` lists their claims.
PremiseUnknownReason = Literal[
    "unresolved",
    "extraction_pending",
    "extraction_failed",
    "read_fault",
    "other_holder",
    "unknown",
]
#: Whether a memory's claims could be read as complete.
PremiseExtraction = Literal["settled", "pending", "failed", "read_fault", "unknown"]
#: What kind of words refer to an assertion filler.
ReferenceLabel = Literal[
    "speaker",
    "addressee",
    "reader",
    "speaker_group",
    "narrator",
    "named",
    "pro_form",
    "described",
    "unknown",
]
#: The source-context agent a deictic reference denotes.
DeclaredAgent = Literal[
    "creator",
    "segment_creator",
    "audience",
    "audience_group",
    "organization",
    "source",
    "unknown",
]
#: The rule that bound a filler's words to an entity named otherwise:
#: ``short_form`` is a one-word person name beginning the name of one declared
#: individual.
IdentityRule = Literal["short_form", "unknown"]
RetrieverName = Literal["semantic", "lexical", "graph", "statement", "unknown"]
AssertionTimeAxis = Literal["occurred", "valid", "recorded"]
AssertionAnchorRelation = Literal["before", "after", "during", "starts", "ends", "until"]
RecallCheckedStop = Literal[
    "unbound",
    "binding_budget",
    "unavailable",
    "deadline",
    "row_budget",
    "work_budget",
    "frontier_budget",
    "page_budget",
    "source_unavailable",
    "unsupported_projection",
    "premise_unproven",
    "execution",
]

RecallClaimKind = Literal["event", "state", "unknown"]
RecallClaimCurrency = Literal["current", "ended", "superseded", "contested", "unknown"]
RecallPropertyCardinality = Literal["one", "many", "unknown"]
RecallMemberRole = Literal["object", "subject", "unknown"]
RecallSetReadingKind = Literal["relation", "relation_of", "class", "holds", "unknown"]
RecallSetTruncation = Literal["budget", "deadline", "unknown"]
RecallTraceEvidencePart = Literal["claims", "sets", "unknown"]
#: Which end of a path edge's claim the path entered from: ``forward`` when
#: ``from_`` is the claim's subject and ``to`` its object, ``backward`` when
#: ``from_`` is the claim's object and ``to`` its subject.
RecallPathDirection = Literal["forward", "backward", "unknown"]
#: Why a graph walk stopped before a path took every relation of the chain:
#: ``deadline``, the request's deadline came before the next read; ``rows``,
#: the recall's graph row allowance was spent; ``no_edge``, no live claim
#: continues the path; ``kind_mismatch``, the path's last entity is not of the
#: class the query asks for.
RecallPathStop = Literal["deadline", "rows", "no_edge", "kind_mismatch", "unknown"]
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
    "continued_by",
]
#: The kind of a memory-graph edge event: a memory-to-memory link kind,
#: ``mentions`` for a memory's mention of an entity, or ``relation`` for a typed
#: relation between entities whose type is the event's ``relation_type_id``.
EdgeEventKind = Literal[
    "caused",
    "followed_by",
    "derived_from",
    "similar_to",
    "contradicts",
    "supports",
    "references",
    "part_of",
    "supersedes",
    "continued_by",
    "mentions",
    "relation",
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
EdgeEndKind = Literal["memory", "entity"]
EdgeOrigin = Literal["explicit", "auto_derived"]
UnknownReason = Literal["rebuilding", "unavailable", "unknown"]
TraceStatus = Literal["ok", "skipped", "failed", "timeout", "unknown"]
TraceItemKind = Literal["memory", "statement", "entity", "relation", "unknown"]
RetrieverStatus = Literal["success", "skipped", "timeout", "failure", "unknown"]
Coverage = Literal["empty", "covered", "behind", "diverged", "unavailable"]
ReadStrategy = Literal[
    "rescore", "codes_then_rescore", "resident_hnsw", "shared_hnsw", "mixed", "disk_ivf", "unknown"
]
IvfCacheTemperature = Literal["unobserved", "cold", "mixed", "warm"]
#: How a planned memory-vector read takes rows from the space: ``exact``
#: scores every row exactly (the estimate fits the share, or no cost is
#: measured yet); ``ann`` probes the approximate index and re-scores every
#: candidate exactly; ``exact_bounded`` scores rows exactly until the share
#: ends, because the estimate does not fit it and no index is ready;
#: ``ivf`` probes the disk IVF index and re-ranks candidates exactly.
VectorPath = Literal["exact", "ann", "exact_bounded", "ivf"]
#: Which rows feed a planned memory-vector read and how its filter is applied:
#: ``unfiltered`` admits every row of the path; ``scan_filtered`` is an exact
#: scan whose filter drops excluded rows; ``over_matches`` reads and scores
#: only the counted matches; ``match_aware`` probes only index lists holding
#: admitted rows; ``deepened`` deepens the index probe by the filter's inverse
#: selectivity and post-filters its re-read.
VectorRegime = Literal["unfiltered", "scan_filtered", "over_matches", "match_aware", "deepened"]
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
DropReason = Literal[
    "filter", "exclude", "budget", "diversity", "lane_declined", "set_incomplete", "unknown"
]
SchemaDeclKind = Literal["entity_type", "predicate", "relation_type", "unknown"]


def decode(alias: object, value: object) -> Any:  # noqa: ANN401 - each caller's field states the alias
    """Decode a response name against its declared Literal values."""
    declared = get_args(alias)
    if isinstance(value, str) and value in declared:
        return value
    if "unknown" in declared:
        return "unknown"
    raise ValueError(f"invalid response name: {value!r}")
