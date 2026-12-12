"""The Brain HTTP contract — response types for :class:`BrainHttpClient`.

Field names are the JSON wire names (snake_case), identical across the Rust,
Python, and TypeScript SDKs. Each type parses from the edge's JSON via
``from_dict``.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Generic, Optional, TypeVar, Union

from brain_db_sdk.wire.types import EncodeTrace, RecallTrace

from .metadata import HttpMetadata, result_metadata


@dataclass
class EncodeResult(HttpMetadata):
    memory_id: str
    was_deduplicated: bool
    salience: float
    kind: int
    created_at_unix_nanos: int
    auto_edges_added: int
    #: The log position the write committed at.
    lsn: int
    #: Brain's storage id for the space the memory landed in.
    space_id: str
    session_id: int
    edges_out_count: int
    #: Fingerprint of the embedding model that embedded the text, lowercase hex.
    embedding_model_fp: str
    #: Derivation stages still to run for this memory, as
    #: :class:`~brain_db_sdk.wire.types.StageKind` discriminants.
    pending_stages: list[int]
    #: Whether the space had an active schema for extraction at write time.
    has_active_schema: bool
    #: The derivation trace; present only when the write was sent with
    #: ``wait=WaitMode.DERIVED``.
    trace: Optional[EncodeTrace] = None

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> EncodeResult:
        trace = d.get("trace")
        return cls(
            **result_metadata(d),
            memory_id=d["memory_id"],
            was_deduplicated=d["was_deduplicated"],
            salience=d["salience"],
            kind=d["kind"],
            created_at_unix_nanos=d["created_at_unix_nanos"],
            auto_edges_added=d["auto_edges_added"],
            lsn=d["lsn"],
            space_id=d["space_id"],
            session_id=d["session_id"],
            edges_out_count=d["edges_out_count"],
            embedding_model_fp=d["embedding_model_fp"],
            pending_stages=list(d["pending_stages"]),
            has_active_schema=d["has_active_schema"],
            trace=None if trace is None else EncodeTrace.from_map(trace),
        )


@dataclass
class RecallCell:
    """The ``(subject, predicate)`` cell a recall declares its question to be
    about, and the cell a claim-shaped answer was read from.

    Declaring one is what makes a claim shape (``singular``, ``set``,
    ``scalar``, ``empty``) reachable; without one the answer is ``passages``.
    """

    #: The subject entity's id, hyphenated UUID.
    subject: str
    predicate: str

    def to_dict(self) -> dict[str, str]:
        return {"subject": self.subject, "predicate": self.predicate}

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> RecallCell:
        return cls(subject=d["subject"], predicate=d["predicate"])


@dataclass
class RecallClaim:
    """A claim read from the declared cell."""

    statement_id: str
    object_label: str
    #: The object's entity id when the object is an entity; ``None`` for a
    #: literal.
    object_entity_id: Optional[str]
    #: A :class:`~brain_db_sdk.wire.types.ClaimStateWire` discriminant.
    state: int
    tier: int
    confidence: float
    valid_from_unix_nanos: int
    valid_to_unix_nanos: int
    #: Memory ids the claim rests on, 128-bit decimal strings.
    evidence: list[str]

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> RecallClaim:
        return cls(
            statement_id=d["statement_id"],
            object_label=d["object_label"],
            object_entity_id=d.get("object_entity_id"),
            state=d["state"],
            tier=d["tier"],
            confidence=d["confidence"],
            valid_from_unix_nanos=d["valid_from_unix_nanos"],
            valid_to_unix_nanos=d["valid_to_unix_nanos"],
            evidence=list(d["evidence"]),
        )


@dataclass
class RecallEdge:
    """A memory-to-memory link on a recalled hit."""

    #: The linked memory's id, a 128-bit decimal string.
    target: str
    #: A :class:`~brain_db_sdk.wire.types.EdgeKind` discriminant.
    kind: int
    weight: float

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> RecallEdge:
        return cls(target=d["target"], kind=d["kind"], weight=d["weight"])


@dataclass
class MemoryHit:
    """One recalled memory. :attr:`RecallResult.memories` keeps Brain's
    order: :attr:`fused_score` descending leads it, but the reranker, a
    diversity pass for list questions and off-topic graph-only hits can
    reorder it, so :attr:`fused_score` is not monotonic down the list."""

    memory_id: str
    text: str
    #: Cosine similarity between the query and this memory from the semantic
    #: lane. ``0`` for a hit only the lexical or graph lane found. It never
    #: decides the order.
    similarity_score: float
    #: Reciprocal-rank fusion of every retriever lane that found the hit: the
    #: primary ranking score, higher first. An unbounded sum, not a
    #: probability. Always present.
    fused_score: float
    #: The cross-encoder reranker's raw score for this hit; ``None`` when the
    #: reranker did not score it (it did not run, or the hit was outside its
    #: window).
    rerank_score: Optional[float]
    confidence: float
    salience: float
    kind: int
    created_at_unix_nanos: int
    #: Brain's storage id for the space the memory lives in.
    space_id: str
    session_id: int
    last_accessed_at_unix_nanos: int
    #: Memory-to-memory links; ``None`` unless ``include_edges`` was asked for.
    edges: Optional[list[RecallEdge]]
    #: The retriever lanes that found this hit, as
    #: :class:`~brain_db_sdk.wire.types.RetrieverName` discriminants.
    contributing_retrievers: list[int]
    salience_initial: float
    access_count: int
    lsn: int
    flags: int
    #: ``None`` until the memory is consolidated.
    consolidated_at_unix_nanos: Optional[int]
    #: ``None`` when the write carried no event time.
    occurred_at_unix_nanos: Optional[int]
    edges_out_count: int
    edges_in_count: int

    #: What this memory is connected to — the entities, statements and
    #: relations the extractor tied to it. Present only when
    #: ``include_graph`` was asked for.
    graph: Optional[dict[str, Any]] = None

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> MemoryHit:
        edges = d["edges"]
        return cls(
            memory_id=d["memory_id"],
            text=d["text"],
            similarity_score=d["similarity_score"],
            fused_score=d["fused_score"],
            rerank_score=d["rerank_score"],
            confidence=d["confidence"],
            salience=d["salience"],
            kind=d["kind"],
            created_at_unix_nanos=d["created_at_unix_nanos"],
            space_id=d["space_id"],
            session_id=d["session_id"],
            last_accessed_at_unix_nanos=d["last_accessed_at_unix_nanos"],
            edges=None if edges is None else [RecallEdge.from_dict(e) for e in edges],
            contributing_retrievers=list(d["contributing_retrievers"]),
            salience_initial=d["salience_initial"],
            access_count=d["access_count"],
            lsn=d["lsn"],
            flags=d["flags"],
            consolidated_at_unix_nanos=d["consolidated_at_unix_nanos"],
            occurred_at_unix_nanos=d["occurred_at_unix_nanos"],
            edges_out_count=d["edges_out_count"],
            edges_in_count=d["edges_in_count"],
            graph=d.get("graph"),
        )


@dataclass
class RecallResult(HttpMetadata):
    #: The shape of the answer: ``singular``, ``set``, ``contested``,
    #: ``scalar``, ``empty``, ``passages``, or ``unknown`` from a server this
    #: build cannot name.
    #:
    #: A claim shape is reachable only when the caller declares the
    #: ``(subject, predicate)`` cell the question is about
    #: (``resolved_cell``); without one the answer is ``passages``. ``empty``
    #: means a declared cell held no claim in force, which is a different
    #: answer from ``passages`` with no memories — that one is a question the
    #: engine could not place.
    shape: str
    #: Whether every memory the answer rests on is in :attr:`memories`.
    #:
    #: ``False`` means *this is the answer and I could not show you all of
    #: it*: a filter, the result bound, the token budget or a declining
    #: retriever lane removed evidence. For a ``passages`` answer the returned
    #: set IS the evidence, so any drop makes it false — most often because
    #: ``max_results`` cut a longer list. It never changes :attr:`shape`.
    evidence_complete: bool
    memories: list[MemoryHit]
    #: Whether a requested shape was honoured, displaced by the truth state,
    #: or never declared: a
    #: :class:`~brain_db_sdk.wire.types.ShapeDispositionWire` discriminant.
    shape_disposition: int
    #: The claims read from the declared cell.
    claims: list[RecallClaim]
    #: Cursor bytes for the next page of claims; empty on the last page. Pass
    #: it back as ``claims_cursor``.
    claims_next_cursor: list[int]
    is_final: bool
    cumulative_count: int
    #: Why a declared cell answered ``empty``: an
    #: :class:`~brain_db_sdk.wire.types.EmptyReasonWire` discriminant.
    empty_reason: Optional[int] = None
    #: The :class:`~brain_db_sdk.wire.types.ClaimStateWire` that emptied the
    #: cell; absent when time, not a state, emptied it.
    emptied_by_state: Optional[int] = None
    #: The cell the answer was read from.
    cell: Optional[RecallCell] = None
    estimated_remaining: Optional[int] = None
    #: The read-pipeline trace, present when ``include_trace`` was requested.
    trace: Optional[RecallTrace] = None

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> RecallResult:
        trace = d.get("trace")
        cell = d.get("cell")
        return cls(
            **result_metadata(d),
            shape=d["shape"],
            evidence_complete=d["evidence_complete"],
            memories=[MemoryHit.from_dict(m) for m in d["memories"]],
            shape_disposition=d["shape_disposition"],
            claims=[RecallClaim.from_dict(c) for c in d["claims"]],
            claims_next_cursor=list(d["claims_next_cursor"]),
            is_final=d["is_final"],
            cumulative_count=d["cumulative_count"],
            empty_reason=d.get("empty_reason"),
            emptied_by_state=d.get("emptied_by_state"),
            cell=None if cell is None else RecallCell.from_dict(cell),
            estimated_remaining=d.get("estimated_remaining"),
            trace=None if trace is None else RecallTrace.from_map(trace),
        )


@dataclass
class ForgetResult(HttpMetadata):
    memory_id: str
    was_already_forgotten: bool
    edges_removed: int

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> ForgetResult:
        return cls(
            **result_metadata(d),
            memory_id=d["memory_id"],
            was_already_forgotten=d["was_already_forgotten"],
            edges_removed=d["edges_removed"],
        )


@dataclass
class LinkResult(HttpMetadata):
    source: str
    target: str
    kind: str
    weight: float
    created_at_unix_nanos: int
    already_existed: bool

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> LinkResult:
        return cls(
            **result_metadata(d),
            source=d["source"],
            target=d["target"],
            kind=d["kind"],
            weight=d["weight"],
            created_at_unix_nanos=d["created_at_unix_nanos"],
            already_existed=d["already_existed"],
        )


@dataclass
class UnlinkResult(HttpMetadata):
    source: str
    target: str
    kind: str
    removed: bool

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> UnlinkResult:
        return cls(
            **result_metadata(d),
            source=d["source"],
            target=d["target"],
            kind=d["kind"],
            removed=d["removed"],
        )


@dataclass
class PlanStep:
    step_index: int
    memory_id: str
    text: str
    transition_kind: str
    confidence: float
    estimated_distance_to_goal: float

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> PlanStep:
        return cls(
            step_index=d["step_index"],
            memory_id=d["memory_id"],
            text=d["text"],
            transition_kind=d["transition_kind"],
            confidence=d["confidence"],
            estimated_distance_to_goal=d["estimated_distance_to_goal"],
        )


@dataclass
class PlanResult(HttpMetadata):
    steps: list[PlanStep]
    #: How the search ended — goal reached, a budget exhausted, or nothing
    #: found. A budget-limited result is a real answer rather than an error,
    #: so this is the only place the difference shows.
    status: Optional[str] = None
    #: The search trace as a JSON **string**, present only when
    #: ``include_trace`` was asked for. A string rather than a parsed object
    #: because its ids are 128-bit integers that a JSON number would round.
    trace: Optional[str] = None

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> PlanResult:
        return cls(
            **result_metadata(d),
            steps=[PlanStep.from_dict(s) for s in d.get("steps", [])],
            status=d.get("status"),
            trace=d.get("trace"),
        )


@dataclass
class InferenceStep:
    step_index: int
    claim: str
    supporting_memories: list[str]
    contradicting_memories: list[str]
    confidence: float
    inference_kind: str

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> InferenceStep:
        return cls(
            step_index=d["step_index"],
            claim=d["claim"],
            supporting_memories=list(d.get("supporting_memories", [])),
            contradicting_memories=list(d.get("contradicting_memories", [])),
            confidence=d["confidence"],
            inference_kind=d["inference_kind"],
        )


@dataclass
class ReasonResult(HttpMetadata):
    inferences: list[InferenceStep]
    #: How the search ended — goal reached, a budget exhausted, or nothing
    #: found. A budget-limited result is a real answer rather than an error,
    #: so this is the only place the difference shows.
    status: Optional[str] = None
    #: The search trace as a JSON **string**, present only when
    #: ``include_trace`` was asked for. A string rather than a parsed object
    #: because its ids are 128-bit integers that a JSON number would round.
    trace: Optional[str] = None

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> ReasonResult:
        return cls(
            **result_metadata(d),
            inferences=[InferenceStep.from_dict(s) for s in d.get("inferences", [])],
            status=d.get("status"),
            trace=d.get("trace"),
        )


@dataclass
class Permissions:
    can_encode: bool
    can_recall: bool
    can_plan: bool
    can_reason: bool
    can_forget: bool
    can_admin: bool
    #: Authorizes the operations that move a claim's currency — on this
    #: surface, :meth:`BrainHttpClient.retract_statement`.
    #:
    #: Necessary and not sufficient: each such operation also requires the
    #: acting identity's trust tier to be at least the highest tier present in
    #: the contest, which a connection-level flag cannot express. A caller
    #: holding it can still be refused a particular statement.
    can_resolve: bool

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> Permissions:
        return cls(
            can_encode=d["can_encode"],
            can_recall=d["can_recall"],
            can_plan=d["can_plan"],
            can_reason=d["can_reason"],
            can_forget=d["can_forget"],
            can_admin=d["can_admin"],
            can_resolve=d["can_resolve"],
        )


@dataclass
class Whoami(HttpMetadata):
    namespace: str
    #: The id the deployment names the space by; a request may send it back
    #: to address the same space.
    space_id: str
    #: The space's slug, which addresses it as well; ``None`` where the
    #: deployment names spaces by id only.
    space: Optional[str]
    #: Brain's storage id for the space. Equal to ``space_id`` on a self-host
    #: edge; not an address any request accepts.
    brain_space_id: str
    permissions: Permissions

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> Whoami:
        return cls(
            **result_metadata(d),
            namespace=d["namespace"],
            space_id=d["space_id"],
            space=d.get("space"),
            brain_space_id=d["brain_space_id"],
            permissions=Permissions.from_dict(d["permissions"]),
        )


@dataclass
class Capabilities(HttpMetadata):
    rerank: bool
    llm_extractor: bool
    classifier_extractor: bool
    pattern_extractor: bool
    schema_namespaces: list[str]
    vector_dim: int

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> Capabilities:
        return cls(
            **result_metadata(d),
            rerank=d["rerank"],
            llm_extractor=d["llm_extractor"],
            classifier_extractor=d["classifier_extractor"],
            pattern_extractor=d["pattern_extractor"],
            schema_namespaces=list(d.get("schema_namespaces", [])),
            vector_dim=d["vector_dim"],
        )


# --- entities --------------------------------------------------------------


@dataclass
class EntityDetail(HttpMetadata):
    entity_id: str
    entity_type_id: int
    #: Canonical display name, or ``None`` when no readable spelling is left.
    #:
    #: An entity row holds no name of its own: the spelling lives on the
    #: mentions that supplied it, sealed under each contributing subject's
    #: key. Erase every one of those subjects and the name is unrecoverable
    #: while the entity itself remains — it keeps its type, its aliases, its
    #: edges and this id.
    #:
    #: ``None`` is an erased name, never an empty one. Do not substitute
    #: ``""``: the two are different facts, and only one of them is
    #: recoverable by renaming.
    canonical_name: Optional[str]
    aliases: list[str]
    mention_count: int
    #: First-mention time (unix nanos), or ``None`` when none is readable.
    #:
    #: An entity row carries no time of its own; this is read from a readable
    #: mention, so it is gone for the same reason the name is. **Never render
    #: ``None`` as ``0``** — the entity was not first mentioned at the epoch,
    #: and a client that substitutes one will sort it to the beginning of
    #: every list it appears in.
    created_at_unix_nanos: Optional[int]
    #: Last-mention time (unix nanos), or ``None`` when none is readable. Same
    #: rule as :attr:`created_at_unix_nanos`.
    updated_at_unix_nanos: Optional[int]
    merged_into: Optional[str]

    #: The merge redirects :meth:`BrainHttpClient.get_entity` followed to
    #: reach this entity, oldest first and excluding the entity itself. Empty
    #: on a direct hit, and always empty on list/create, which do no
    #: redirecting.
    #:
    #: Non-empty means the row returned is not the one asked for: with
    #: ``A -> B -> C``, ``get_entity("A")`` answers with ``C``. Nothing else
    #: in the response says the id changed, so a caller that ignores this
    #: silently attributes ``C``'s name, aliases and mentions to ``A``.
    resolved_from: list[str] = field(default_factory=list)

    #: Live entities in the same space that a merge proposal pairs with this
    #: one, on either side: at most 8, distinct, never this entity. A
    #: non-empty list invites :meth:`BrainHttpClient.merge_entities`; merging or
    #: deleting either side removes the pair. Filled only by
    #: :meth:`BrainHttpClient.get_entity`; always empty on list, update and
    #: rename.
    duplicate_candidates: list[str] = field(default_factory=list)

    #: The opaque attribute blob as lowercase hex; ``None`` when empty.
    #:
    #: :meth:`BrainHttpClient.update_entity` replaces the blob rather than
    #: merging into it, so an update that only meant to change a name wipes
    #: attributes the caller never saw. Reading it here is the only way to
    #: write it back.
    attributes: Optional[str] = None

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> EntityDetail:
        return cls(
            **result_metadata(d),
            entity_id=d["entity_id"],
            entity_type_id=d["entity_type_id"],
            canonical_name=d["canonical_name"],
            aliases=list(d.get("aliases", [])),
            mention_count=d["mention_count"],
            created_at_unix_nanos=d["created_at_unix_nanos"],
            updated_at_unix_nanos=d["updated_at_unix_nanos"],
            merged_into=d.get("merged_into"),
            resolved_from=list(d.get("resolved_from", [])),
            duplicate_candidates=list(d.get("duplicate_candidates", [])),
            attributes=d.get("attributes"),
        )


@dataclass
class ListEntitiesResult(HttpMetadata):
    entities: list[EntityDetail]
    count: int

    #: Present when more rows follow; pass it back as ``cursor``. Absent (not
    #: null) once the enumeration is exhausted, so ``None`` means "last page",
    #: never "this server does not paginate".
    next_cursor: Optional[str] = None

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> ListEntitiesResult:
        return cls(
            **result_metadata(d),
            entities=[EntityDetail.from_dict(e) for e in d.get("entities", [])],
            count=d["count"],
            next_cursor=d.get("next_cursor"),
        )


@dataclass
class CreateEntityResult(HttpMetadata):
    entity_id: str

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> CreateEntityResult:
        return cls(**result_metadata(d), entity_id=d["entity_id"])


@dataclass
class ResolveEntityResult(HttpMetadata):
    #: ``"resolved"``, ``"created"``, ``"ambiguous"`` or ``"not_found"``. Any
    #: other value comes from a server newer than this build.
    outcome: str
    tier: int
    confidence: float
    entity_id: Optional[str]
    candidate_ids: list[str]

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> ResolveEntityResult:
        return cls(
            **result_metadata(d),
            outcome=d["outcome"],
            tier=d["tier"],
            confidence=d["confidence"],
            entity_id=d.get("entity_id"),
            candidate_ids=list(d.get("candidate_ids", [])),
        )


# --- traversal -------------------------------------------------------------


@dataclass
class TraversalStep:
    """One hop of a traversal path.

    ``from_`` carries the JSON key ``"from"`` — ``from`` is a Python keyword, so
    it is the one field name on the HTTP contract that cannot be spelled
    literally. Every other field here is the wire name verbatim.
    """

    relation_id: str
    from_: str
    to: str
    relation_type: str
    depth: int

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> TraversalStep:
        return cls(
            relation_id=d["relation_id"],
            from_=d["from"],
            to=d["to"],
            relation_type=d["relation_type"],
            depth=d["depth"],
        )


@dataclass
class TraversalPath:
    steps: list[TraversalStep]

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> TraversalPath:
        return cls(steps=[TraversalStep.from_dict(s) for s in d.get("steps", [])])


@dataclass
class TraverseResult(HttpMetadata):
    paths: list[TraversalPath]
    total_paths: int
    truncated: bool

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> TraverseResult:
        return cls(
            **result_metadata(d),
            paths=[TraversalPath.from_dict(p) for p in d.get("paths", [])],
            total_paths=d["total_paths"],
            truncated=d["truncated"],
        )


# --- relations -------------------------------------------------------------


@dataclass
class RelationDetail(HttpMetadata):
    relation_id: str
    relation_type: str
    from_entity: str
    to_entity: str
    confidence: float
    valid_from_unix_nanos: int
    valid_to_unix_nanos: int
    is_symmetric: bool
    tombstoned: bool

    #: The opaque property blob as lowercase hex; ``None`` when empty.
    #:
    #: A supersede replaces the blob, so revising only a relation's validity
    #: drops its properties unless the caller read them back first.
    properties: Optional[str] = None

    # --- supersession + provenance -----------------------------------------
    #
    # A relation's history was invisible from here: the read returned the head
    # of a chain with nothing to say it was a head, what it replaced, or what
    # replaced it. ``follow_supersession`` defaults to true, so a caller asking
    # for one id could silently be handed another, and ``supersede_relation``
    # lets a client build a chain it could not then read.
    #
    # Defaulted rather than required: a current edge always sends these, one
    # predating them sends none of them, and a field the server omits must not
    # fail the whole decode.

    #: Position in the supersession chain, 1-based.
    version: int = 0
    #: The relation that replaced this one; ``None`` while it is current.
    superseded_by: Optional[str] = None
    #: The relation this one replaced; ``None`` if it is the first.
    supersedes: Optional[str] = None
    #: First relation in the chain — the edge's stable identity across every
    #: revision of it, and so the key to group revisions by. ``relation_id``
    #: changes on each supersede; this does not.
    chain_root: str = ""
    #: Which extractor produced it (``0`` = written directly).
    extractor_id: int = 0
    #: When the extractor produced it (unix nanos) — distinct from
    #: ``valid_from_unix_nanos``, which is when the fact it asserts began.
    extracted_at_unix_nanos: int = 0
    #: When it was tombstoned (unix nanos; ``0`` = not tombstoned).
    #: ``tombstoned`` says whether; this says when.
    tombstoned_at_unix_nanos: int = 0

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> RelationDetail:
        return cls(
            **result_metadata(d),
            relation_id=d["relation_id"],
            relation_type=d["relation_type"],
            from_entity=d["from_entity"],
            to_entity=d["to_entity"],
            confidence=d["confidence"],
            valid_from_unix_nanos=d["valid_from_unix_nanos"],
            valid_to_unix_nanos=d["valid_to_unix_nanos"],
            is_symmetric=d["is_symmetric"],
            tombstoned=d["tombstoned"],
            properties=d.get("properties"),
            version=d.get("version", 0),
            superseded_by=d.get("superseded_by"),
            supersedes=d.get("supersedes"),
            chain_root=d.get("chain_root", ""),
            extractor_id=d.get("extractor_id", 0),
            extracted_at_unix_nanos=d.get("extracted_at_unix_nanos", 0),
            tombstoned_at_unix_nanos=d.get("tombstoned_at_unix_nanos", 0),
        )


@dataclass
class ListRelationsResult(HttpMetadata):
    relations: list[RelationDetail]
    count: int

    #: Present when more rows follow; pass it back as ``cursor``. Absent (not
    #: null) once the enumeration is exhausted, so ``None`` means "last page",
    #: never "this server does not paginate".
    next_cursor: Optional[str] = None

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> ListRelationsResult:
        return cls(
            **result_metadata(d),
            relations=[RelationDetail.from_dict(r) for r in d.get("relations", [])],
            count=d["count"],
            next_cursor=d.get("next_cursor"),
        )


# --- statements ------------------------------------------------------------


@dataclass
class StatementValue:
    """A literal statement object.

    Internally tagged: the discriminant rides in ``type`` alongside ``value`` in
    one flat object, e.g. ``{"type": "integer", "value": 1815}``. Tag spellings
    are snake_case per the container's ``rename_all`` — note ``unix_nanos``,
    which is the one that does not fall out of lowercasing the variant name.

    ``value``'s Python type follows the tag: ``text`` is ``str``, ``integer``
    and ``unix_nanos`` are ``int``, ``float`` is ``float``, ``bool`` is
    ``bool``, and ``blob`` is a ``list`` of byte-valued ``int``. Left as
    :data:`~typing.Any` because the contract genuinely varies it — ``type`` is
    what tells you which you have.
    """

    type: str
    value: Any

    #: Every tag the edge can emit, in contract order.
    TYPES = ("text", "integer", "float", "bool", "unix_nanos", "blob")

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> StatementValue:
        return cls(type=d["type"], value=d["value"])


@dataclass
class StatementObject:
    """The object slot of a statement — a reference, or a literal.

    Internally tagged on ``kind`` with snake_case spellings: ``entity``,
    ``memory`` and ``statement`` each carry an ``id``, while ``value`` carries a
    :class:`StatementValue`. Exactly one of ``id`` / ``value`` is populated, and
    ``kind`` says which.

    This is *not* the same encoding as the wire tier's
    :class:`brain_db_sdk.wire.types.StatementObject`, which is externally tagged
    CBOR (``{"Value": ...}``). Same concept, different wire shape — the HTTP
    contract is the authority here.
    """

    kind: str
    id: Optional[str]
    value: Optional[StatementValue]

    #: Every tag the edge can emit, in contract order.
    KINDS = ("entity", "value", "memory", "statement")

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> StatementObject:
        value = d.get("value")
        return cls(
            kind=d["kind"],
            id=d.get("id"),
            # Only the `value` variant nests a StatementValue; for the three
            # reference variants the key is absent.
            value=StatementValue.from_dict(value) if value is not None else None,
        )


@dataclass
class StatementDetail(HttpMetadata):
    statement_id: str
    kind: str
    subject: str
    predicate: str
    object: StatementObject
    confidence: float
    #: The claim's stored state: ``current``, ``superseded``, ``contested``,
    #: ``stale``, ``unsupported``, ``retracted``, ``voided``, or
    #: ``unspecified``.
    #:
    #: ``contested`` is the one that asks something of a caller: the cell's
    #: value is disputed, no claim in it is current, and every contesting
    #: claim carries it. Closing a contest means naming one of them as the
    #: survivor — never a choice the engine makes for you.
    #:
    #: Distinct from :attr:`tombstoned`, which is whether the row is deleted,
    #: and from :attr:`superseded_by`, which is one claim's link to its
    #: replacement. Read ``unspecified`` as "this server said nothing", never
    #: as ``current``.
    state: str
    event_at_unix_nanos: int
    valid_from_unix_nanos: int
    valid_to_unix_nanos: int
    tombstoned: bool

    # --- supersession + provenance -----------------------------------------
    #
    # A statement's history was invisible from here: the read returned the head
    # of a chain with nothing to say it was a head, what it replaced, or what
    # replaced it. ``follow_supersession`` defaults to true, so a caller asking
    # for one id could silently be handed another, and ``supersede_statement``
    # lets a client build a chain it could not read.
    #
    # Defaulted rather than required: a current edge always sends these, one
    # predating them sends none of them, and a field the server omits must not
    # fail the whole decode.

    #: Position in the supersession chain, 1-based.
    version: int = 0
    #: The statement that replaced this one; ``None`` while it is current.
    superseded_by: Optional[str] = None
    #: The statement this one replaced; ``None`` if it is the first.
    supersedes: Optional[str] = None
    #: First statement in the chain — the claim's stable identity across every
    #: revision of it, and so the key to group revisions by. ``statement_id``
    #: changes on each supersede; this does not.
    chain_root: str = ""
    #: Which extractor produced it (``0`` = written directly).
    extractor_id: int = 0
    #: When the extractor produced it (unix nanos) — distinct from
    #: ``event_at_unix_nanos``, which is when the content happened.
    extracted_at_unix_nanos: int = 0
    #: Schema version it was written against, for reading a predicate whose
    #: meaning moved between versions.
    schema_version: int = 0
    #: When it was tombstoned (unix nanos; ``0`` = not tombstoned).
    #: ``tombstoned`` says whether; this says when.
    tombstoned_at_unix_nanos: int = 0
    #: Tombstone reason code (``0`` = none) — why it was retired, where
    #: ``tombstoned`` only says that it was.
    tombstone_reason: int = 0

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> StatementDetail:
        return cls(
            **result_metadata(d),
            statement_id=d["statement_id"],
            kind=d["kind"],
            subject=d["subject"],
            predicate=d["predicate"],
            object=StatementObject.from_dict(d["object"]),
            confidence=d["confidence"],
            state=d["state"],
            event_at_unix_nanos=d["event_at_unix_nanos"],
            valid_from_unix_nanos=d["valid_from_unix_nanos"],
            valid_to_unix_nanos=d["valid_to_unix_nanos"],
            tombstoned=d["tombstoned"],
            version=d.get("version", 0),
            superseded_by=d.get("superseded_by"),
            supersedes=d.get("supersedes"),
            chain_root=d.get("chain_root", ""),
            extractor_id=d.get("extractor_id", 0),
            extracted_at_unix_nanos=d.get("extracted_at_unix_nanos", 0),
            schema_version=d.get("schema_version", 0),
            tombstoned_at_unix_nanos=d.get("tombstoned_at_unix_nanos", 0),
            tombstone_reason=d.get("tombstone_reason", 0),
        )


@dataclass
class ListStatementsResult(HttpMetadata):
    statements: list[StatementDetail]
    count: int

    #: Present when more rows follow; pass it back as ``cursor``. Absent (not
    #: null) once the enumeration is exhausted, so ``None`` means "last page",
    #: never "this server does not paginate".
    next_cursor: Optional[str] = None

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> ListStatementsResult:
        return cls(
            **result_metadata(d),
            statements=[StatementDetail.from_dict(s) for s in d.get("statements", [])],
            count=d["count"],
            next_cursor=d.get("next_cursor"),
        )


# --- graph -----------------------------------------------------------------


@dataclass
class GraphNode:
    id: str
    kind: str
    label: str
    type_qname: str

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> GraphNode:
        return cls(
            id=d["id"],
            kind=d["kind"],
            label=d["label"],
            type_qname=d["type_qname"],
        )


@dataclass
class GraphEdge:
    from_id: str
    to_id: str
    kind: str
    label: str

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> GraphEdge:
        return cls(
            from_id=d["from_id"],
            to_id=d["to_id"],
            kind=d["kind"],
            label=d["label"],
        )


@dataclass
class GraphPage(HttpMetadata):
    nodes: list[GraphNode]
    edges: list[GraphEdge]
    next_cursor: Optional[str]

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> GraphPage:
        return cls(
            **result_metadata(d),
            nodes=[GraphNode.from_dict(n) for n in d.get("nodes", [])],
            edges=[GraphEdge.from_dict(e) for e in d.get("edges", [])],
            # ``skip_serializing_if = Option::is_none`` — absent, not null, on
            # the last page.
            next_cursor=d.get("next_cursor"),
        )


# --- memory listing --------------------------------------------------------


@dataclass
class MemoryListItem:
    memory_id: str
    text: str
    kind: int
    state: int
    created_at_unix_nanos: int
    occurred_at_unix_nanos: int
    last_accessed_at_unix_nanos: int
    salience: float
    access_count: int
    statement_count: int
    entity_count: int
    relation_count: int
    #: Brain's storage id for the space the memory lives in.
    space_id: str
    session_id: int
    #: The request that wrote the memory, lowercase hex.
    source_request_id: str

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> MemoryListItem:
        return cls(
            memory_id=d["memory_id"],
            text=d["text"],
            kind=d["kind"],
            state=d["state"],
            created_at_unix_nanos=d["created_at_unix_nanos"],
            occurred_at_unix_nanos=d["occurred_at_unix_nanos"],
            last_accessed_at_unix_nanos=d["last_accessed_at_unix_nanos"],
            salience=d["salience"],
            access_count=d["access_count"],
            statement_count=d["statement_count"],
            entity_count=d["entity_count"],
            relation_count=d["relation_count"],
            space_id=d["space_id"],
            session_id=d["session_id"],
            source_request_id=d["source_request_id"],
        )


@dataclass
class MemoryListPage(HttpMetadata):
    items: list[MemoryListItem]
    #: Memories enumerated so far across every page of this listing.
    cumulative_count: int
    #: ``True`` on the page that ends the enumeration.
    is_final: bool
    next_cursor: Optional[str]

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> MemoryListPage:
        return cls(
            **result_metadata(d),
            items=[MemoryListItem.from_dict(i) for i in d.get("items", [])],
            cumulative_count=d["cumulative_count"],
            is_final=d["is_final"],
            # ``skip_serializing_if = Option::is_none`` — absent, not null, on
            # the last page.
            next_cursor=d.get("next_cursor"),
        )


# --- memory inspection -----------------------------------------------------


@dataclass
class StageRecord:
    memory_id: str
    kind: int
    salience: float
    created_at_unix_nanos: int
    occurred_at_unix_nanos: int
    vector_dim: int
    text_len: int
    lsn: int

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> StageRecord:
        return cls(
            memory_id=d["memory_id"],
            kind=d["kind"],
            salience=d["salience"],
            created_at_unix_nanos=d["created_at_unix_nanos"],
            occurred_at_unix_nanos=d["occurred_at_unix_nanos"],
            vector_dim=d["vector_dim"],
            text_len=d["text_len"],
            lsn=d["lsn"],
        )


@dataclass
class StageKeywordField:
    field: str
    terms: list[str]

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> StageKeywordField:
        return cls(field=d["field"], terms=list(d.get("terms", [])))


@dataclass
class StageGraphNode:
    id: str
    #: The node's display name, or ``None`` when every subject who named it
    #: has been erased — a name that is gone, never a name that is empty. The
    #: node is still addressable by :attr:`id` and still carries its edges.
    name: Optional[str]
    kind: str
    type_qname: str

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> StageGraphNode:
        return cls(
            id=d["id"],
            name=d["name"],
            kind=d["kind"],
            type_qname=d["type_qname"],
        )


@dataclass
class StageGraphEdge:
    source: str
    target: str
    predicate: str
    kind: str
    confidence: float
    event_at_unix_nanos: Optional[int]

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> StageGraphEdge:
        return cls(
            source=d["source"],
            target=d["target"],
            predicate=d["predicate"],
            kind=d["kind"],
            confidence=d["confidence"],
            event_at_unix_nanos=d.get("event_at_unix_nanos"),
        )


@dataclass
class StageGraph:
    nodes: list[StageGraphNode]
    edges: list[StageGraphEdge]

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> StageGraph:
        return cls(
            nodes=[StageGraphNode.from_dict(n) for n in d.get("nodes", [])],
            edges=[StageGraphEdge.from_dict(e) for e in d.get("edges", [])],
        )


@dataclass
class StageArtifact:
    vector: list[float]
    record: Optional[StageRecord]
    keyword_fields: list[StageKeywordField]
    graph: Optional[StageGraph]

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> StageArtifact:
        record = d.get("record")
        graph = d.get("graph")
        return cls(
            vector=list(d.get("vector", [])),
            record=StageRecord.from_dict(record) if record is not None else None,
            keyword_fields=[StageKeywordField.from_dict(k) for k in d.get("keyword_fields", [])],
            graph=StageGraph.from_dict(graph) if graph is not None else None,
        )


@dataclass
class MemoryEdge:
    """One memory<->memory edge, as returned by ``memory_inspect``."""

    #: Snake-case kind name -- the same vocabulary ``link`` accepts.
    kind: str
    #: ``"outgoing"`` when this memory is the edge's source, else ``"incoming"``.
    direction: str
    #: Decimal string of the memory at the other end.
    peer: str
    weight: float
    created_at_unix_nanos: int
    annotation: Optional[str] = None

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> MemoryEdge:
        return cls(
            kind=d["kind"],
            direction=d["direction"],
            peer=d["peer"],
            weight=d["weight"],
            created_at_unix_nanos=d["created_at_unix_nanos"],
            annotation=d.get("annotation"),
        )


@dataclass
class MemoryInspect(HttpMetadata):
    """``memory_inspect`` result.

    There is no ``found`` flag: the edge answers an unknown (or another
    tenant's) id with ``404``, which surfaces here as a ``BrainHttpError``.
    """

    memory_id: str
    text: str
    artifact: StageArtifact
    #: Memory<->memory edges anchored at this memory, both directions.
    #:
    #: The read side of ``link``. Distinct from ``artifact.graph``, which is
    #: the extractor's write-time knowledge graph and never contains an edge
    #: asserted through ``link``.
    edges: list[MemoryEdge] = field(default_factory=list)
    #: Total edges anchored at this memory before the per-direction cap; use
    #: this value for the user-visible total instead of ``len(edges)``.
    edge_total_count: int | None = None
    #: True when ``edges`` is only part of the set; treating it as complete is
    #: incorrect when this flag is set.
    edges_truncated: bool = False

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> MemoryInspect:
        return cls(
            **result_metadata(d),
            memory_id=d["memory_id"],
            text=d["text"],
            artifact=StageArtifact.from_dict(d["artifact"]),
            edges=[MemoryEdge.from_dict(e) for e in d.get("edges", [])],
            edge_total_count=d.get("edge_total_count"),
            edges_truncated=d.get("edges_truncated", False),
        )


# --- schema ----------------------------------------------------------------


@dataclass
class SchemaError:
    code: str
    message: str
    line: int
    column: int
    length: int
    severity: int

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> SchemaError:
        return cls(
            code=d["code"],
            message=d["message"],
            line=d["line"],
            column=d["column"],
            length=d["length"],
            severity=d["severity"],
        )


@dataclass
class Schema(HttpMetadata):
    namespace: str
    schema_version: int
    schema_document: str
    uploaded_at_unix_nanos: int
    validator_version: int

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> Schema:
        return cls(
            **result_metadata(d),
            namespace=d["namespace"],
            schema_version=d["schema_version"],
            schema_document=d["schema_document"],
            uploaded_at_unix_nanos=d["uploaded_at_unix_nanos"],
            validator_version=d["validator_version"],
        )


@dataclass
class SchemaUpload(HttpMetadata):
    namespace: str
    schema_version: int
    backward_compatible: bool
    validation_errors: list[SchemaError]

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> SchemaUpload:
        return cls(
            **result_metadata(d),
            namespace=d["namespace"],
            schema_version=d["schema_version"],
            backward_compatible=d["backward_compatible"],
            validation_errors=[SchemaError.from_dict(e) for e in d.get("validation_errors", [])],
        )


@dataclass
class SchemaValidate(HttpMetadata):
    namespace: str
    would_be_version: int
    validation_errors: list[SchemaError]

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> SchemaValidate:
        return cls(
            **result_metadata(d),
            namespace=d["namespace"],
            would_be_version=d["would_be_version"],
            validation_errors=[SchemaError.from_dict(e) for e in d.get("validation_errors", [])],
        )


@dataclass
class SchemaReplace(HttpMetadata):
    namespace: str
    schema_version: int
    dropped_count: int
    validation_errors: list[SchemaError]

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> SchemaReplace:
        return cls(
            **result_metadata(d),
            namespace=d["namespace"],
            schema_version=d["schema_version"],
            dropped_count=d["dropped_count"],
            validation_errors=[SchemaError.from_dict(e) for e in d.get("validation_errors", [])],
        )


# --- space lifecycle -------------------------------------------------------
#
# All three act on the caller's effective space: Brain resolves it from the
# credential and never takes it from the request, so none of them names one.


@dataclass
class SpaceProvision(HttpMetadata):
    space: str
    #: Whether THIS call created it. The op is idempotent, so the rest of the
    #: body is identical either way and this is the only thing that tells
    #: "made it" from "it was already there".
    created: bool
    created_at_unix_nanos: int
    last_active_unix_nanos: int
    memory_count: int
    session_count: int

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> SpaceProvision:
        return cls(
            **result_metadata(d),
            space=d["space"],
            created=d["created"],
            created_at_unix_nanos=d["created_at_unix_nanos"],
            last_active_unix_nanos=d["last_active_unix_nanos"],
            memory_count=d["memory_count"],
            session_count=d["session_count"],
        )


@dataclass
class SpaceSummary:
    space: str
    created_at_unix_nanos: int
    last_active_unix_nanos: int
    memory_count: int
    session_count: int

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> SpaceSummary:
        return cls(
            space=d["space"],
            created_at_unix_nanos=d["created_at_unix_nanos"],
            last_active_unix_nanos=d["last_active_unix_nanos"],
            memory_count=d["memory_count"],
            session_count=d["session_count"],
        )


@dataclass
class ListSpacesResult(HttpMetadata):
    spaces: list[SpaceSummary]
    #: ``False`` when the listing covered only the caller's shard. Treat a
    #: ``False`` as partial: concluding a space is gone from an incomplete
    #: listing is the failure this field exists to prevent.
    cross_shard_complete: bool

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> ListSpacesResult:
        return cls(
            **result_metadata(d),
            spaces=[SpaceSummary.from_dict(s) for s in d.get("spaces", [])],
            cross_shard_complete=d["cross_shard_complete"],
        )


T = TypeVar("T")


@dataclass
class KnownExact(Generic[T]):
    """A figure the engine reports exactly."""

    value: T


@dataclass
class KnownUnknown:
    """A figure the engine cannot report now.

    ``reason`` is ``rebuilding`` (the statistics are being recomputed and
    will return) or ``unavailable`` (the engine cannot produce them). Neither
    is zero: a caller must not read an unknown count as an empty space.
    """

    reason: str


#: A figure the engine reports exactly, or says it cannot report now. On the
#: wire: ``{"state": "exact", "value": ...}`` or
#: ``{"state": "unknown", "reason": ...}``.
Known = Union[KnownExact[T], KnownUnknown]


def _known(d: dict[str, Any], value: Callable[[dict[str, Any]], T]) -> Known[T]:
    state = d["state"]
    if state == "exact":
        return KnownExact(value(d["value"]))
    if state == "unknown":
        return KnownUnknown(d["reason"])
    raise ValueError(f"unknown Known state {state!r}")


@dataclass
class SpaceCounts:
    memories: int
    entities: int
    relations: int
    sessions: int

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> SpaceCounts:
        return cls(
            memories=d["memories"],
            entities=d["entities"],
            relations=d["relations"],
            sessions=d["sessions"],
        )


@dataclass
class StoreClassBytes:
    """Logical bytes stored per store class."""

    records: int
    vectors: int
    lexical: int
    graph: int

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> StoreClassBytes:
        return cls(
            records=d["records"],
            vectors=d["vectors"],
            lexical=d["lexical"],
            graph=d["graph"],
        )


@dataclass
class SpaceState(HttpMetadata):
    """A space's current counts and logical bytes."""

    counts: Known[SpaceCounts]
    stored_bytes: Known[StoreClassBytes]
    #: Advances whenever the space's statistics are recomputed.
    stats_epoch: int

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> SpaceState:
        return cls(
            **result_metadata(d),
            counts=_known(d["counts"], SpaceCounts.from_dict),
            stored_bytes=_known(d["stored_bytes"], StoreClassBytes.from_dict),
            stats_epoch=d["stats_epoch"],
        )


@dataclass
class SpaceErased(HttpMetadata):
    space: str
    #: ``False`` when there was no registry row — already erased, or never
    #: written to.
    existed: bool
    memories_forgotten: int

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> SpaceErased:
        return cls(
            **result_metadata(d),
            space=d["space"],
            existed=d["existed"],
            memories_forgotten=d["memories_forgotten"],
        )


# --- session lifecycle -----------------------------------------------------


@dataclass
class SessionProvision(HttpMetadata):
    #: The id the deployment names the space by, as ``Whoami.space_id``.
    space_id: str
    #: Brain's storage id for the space, as ``Whoami.brain_space_id``.
    brain_space_id: str
    session_id: int
    #: Whether THIS call created it; the op is idempotent.
    created: bool
    created_at_unix_nanos: int
    last_active_unix_nanos: int
    memory_count: int

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> SessionProvision:
        return cls(
            **result_metadata(d),
            space_id=d["space_id"],
            brain_space_id=d["brain_space_id"],
            session_id=d["session_id"],
            created=d["created"],
            created_at_unix_nanos=d["created_at_unix_nanos"],
            last_active_unix_nanos=d["last_active_unix_nanos"],
            memory_count=d["memory_count"],
        )


@dataclass
class SessionSummary:
    session_id: int
    created_at_unix_nanos: int
    last_active_unix_nanos: int
    title: Optional[str]
    memory_count: int

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> SessionSummary:
        return cls(
            session_id=d["session_id"],
            created_at_unix_nanos=d["created_at_unix_nanos"],
            last_active_unix_nanos=d["last_active_unix_nanos"],
            title=d.get("title"),
            memory_count=d["memory_count"],
        )


@dataclass
class ListSessionsResult(HttpMetadata):
    #: The id the deployment names the space by, as ``Whoami.space_id``.
    space_id: str
    #: Brain's storage id for the space, as ``Whoami.brain_space_id``.
    brain_space_id: str
    sessions: list[SessionSummary]

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> ListSessionsResult:
        return cls(
            **result_metadata(d),
            space_id=d["space_id"],
            brain_space_id=d["brain_space_id"],
            sessions=[SessionSummary.from_dict(s) for s in d.get("sessions", [])],
        )


@dataclass
class SessionErased(HttpMetadata):
    #: The id the deployment names the space by, as ``Whoami.space_id``.
    space_id: str
    #: Brain's storage id for the space, as ``Whoami.brain_space_id``.
    brain_space_id: str
    session_id: int
    existed: bool
    memories_forgotten: int

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> SessionErased:
        return cls(
            **result_metadata(d),
            space_id=d["space_id"],
            brain_space_id=d["brain_space_id"],
            session_id=d["session_id"],
            existed=d["existed"],
            memories_forgotten=d["memories_forgotten"],
        )


# --- authoring results -----------------------------------------------------


@dataclass
class MergeEntitiesResult(HttpMetadata):
    audit_id: str
    #: How long the merge stays reversible.
    grace_period_seconds: int

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> MergeEntitiesResult:
        return cls(
            **result_metadata(d),
            audit_id=d["audit_id"],
            grace_period_seconds=d["grace_period_seconds"],
        )


@dataclass
class UnmergeEntityResult(HttpMetadata):
    restored_entity_id: str

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> UnmergeEntityResult:
        return cls(**result_metadata(d), restored_entity_id=d["restored_entity_id"])


@dataclass
class TombstoneResult(HttpMetadata):
    tombstoned_at_unix_nanos: int

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> TombstoneResult:
        return cls(**result_metadata(d), tombstoned_at_unix_nanos=d["tombstoned_at_unix_nanos"])


@dataclass
class CreateStatementResult(HttpMetadata):
    statement_id: str
    #: A statement this one automatically superseded, when Brain recognised it
    #: as a revision of an existing claim.
    auto_superseded: Optional[str]
    #: The chain this claim belongs to — its identity across revisions.
    chain_root: str

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> CreateStatementResult:
        return cls(
            **result_metadata(d),
            statement_id=d["statement_id"],
            auto_superseded=d.get("auto_superseded"),
            chain_root=d["chain_root"],
        )


@dataclass
class SupersedeStatementResult(HttpMetadata):
    new_statement_id: str
    chain_root: str
    version: int

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> SupersedeStatementResult:
        return cls(
            **result_metadata(d),
            new_statement_id=d["new_statement_id"],
            chain_root=d["chain_root"],
            version=d["version"],
        )


@dataclass
class RetractStatementResult(HttpMetadata):
    retracted_at_unix_nanos: int
    #: When the content itself is scheduled to be zeroed. A retraction is
    #: stronger than a tombstone for exactly this reason.
    will_zero_at_unix_nanos: int

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> RetractStatementResult:
        return cls(
            **result_metadata(d),
            retracted_at_unix_nanos=d["retracted_at_unix_nanos"],
            will_zero_at_unix_nanos=d["will_zero_at_unix_nanos"],
        )


@dataclass
class StatementHistoryResult(HttpMetadata):
    items: list[StatementDetail]
    chain_root: str
    total_versions: int
    next_cursor: Optional[str]

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> StatementHistoryResult:
        return cls(
            **result_metadata(d),
            items=[StatementDetail.from_dict(i) for i in d.get("items", [])],
            chain_root=d["chain_root"],
            total_versions=d["total_versions"],
            next_cursor=d.get("next_cursor"),
        )


@dataclass
class CreateRelationResult(HttpMetadata):
    relation_id: str

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> CreateRelationResult:
        return cls(**result_metadata(d), relation_id=d["relation_id"])


@dataclass
class SupersedeRelationResult(HttpMetadata):
    new_relation_id: str
    version: int

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> SupersedeRelationResult:
        return cls(**result_metadata(d), new_relation_id=d["new_relation_id"], version=d["version"])


# --- schema introspection + drop -------------------------------------------


@dataclass
class SchemaVersion:
    schema_version: int
    uploaded_at_unix_nanos: int
    #: Which validator accepted it — a document an older validator passed is
    #: not necessarily one the current validator would.
    validator_version: int
    has_source_text: bool

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> SchemaVersion:
        return cls(
            schema_version=d["schema_version"],
            uploaded_at_unix_nanos=d["uploaded_at_unix_nanos"],
            validator_version=d["validator_version"],
            has_source_text=d["has_source_text"],
        )


@dataclass
class ListSchemasResult(HttpMetadata):
    namespace: str
    items: list[SchemaVersion]
    total: int
    next_cursor: Optional[str]

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> ListSchemasResult:
        return cls(
            **result_metadata(d),
            namespace=d["namespace"],
            items=[SchemaVersion.from_dict(i) for i in d.get("items", [])],
            total=d["total"],
            next_cursor=d.get("next_cursor"),
        )


@dataclass
class Extractor:
    #: The id statements carry as ``extractor_id``.
    extractor_id: int
    namespace: str
    name: str
    #: ``0`` = pattern, ``1`` = classifier, ``2`` = llm.
    kind: int
    schema_version: int
    created_at_unix_nanos: int

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> Extractor:
        return cls(
            extractor_id=d["extractor_id"],
            namespace=d["namespace"],
            name=d["name"],
            kind=d["kind"],
            schema_version=d["schema_version"],
            created_at_unix_nanos=d["created_at_unix_nanos"],
        )


@dataclass
class ListExtractorsResult(HttpMetadata):
    items: list[Extractor]
    total: int

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> ListExtractorsResult:
        return cls(
            **result_metadata(d),
            items=[Extractor.from_dict(i) for i in d.get("items", [])],
            total=d["total"],
        )


@dataclass
class DropSchemaResult(HttpMetadata):
    namespace: str
    #: The new active version, or ``0`` when nothing was dropped.
    schema_version: int
    target_kind: int
    target_name: str
    #: ``False`` with ``live_rows > 0`` means the type is still in use and
    #: ``force`` was not set — nothing changed.
    dropped: bool
    live_rows: int
    validation_errors: list[SchemaError]

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> DropSchemaResult:
        return cls(
            **result_metadata(d),
            namespace=d["namespace"],
            schema_version=d["schema_version"],
            target_kind=d["target_kind"],
            target_name=d["target_name"],
            dropped=d["dropped"],
            live_rows=d["live_rows"],
            validation_errors=[SchemaError.from_dict(e) for e in d.get("validation_errors", [])],
        )


# --- procedural + query introspection --------------------------------------


@dataclass
class MaterializeProceduralResult(HttpMetadata):
    system_block: str
    #: The statements it was rendered from, so a caller can show its work.
    statement_ids: list[str]
    total_candidates: int
    #: ``True`` means directives did not make it in — do not read the block as
    #: the whole set.
    trimmed_by_budget: bool

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> MaterializeProceduralResult:
        return cls(
            **result_metadata(d),
            system_block=d["system_block"],
            statement_ids=list(d.get("statement_ids", [])),
            total_candidates=d["total_candidates"],
            trimmed_by_budget=d["trimmed_by_budget"],
        )


@dataclass
class QueryExplainResult(HttpMetadata):
    plan_text: str
    #: An estimate — nothing ran. For the real figure, trace it.
    estimated_cost_ms: float

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> QueryExplainResult:
        return cls(
            **result_metadata(d), plan_text=d["plan_text"], estimated_cost_ms=d["estimated_cost_ms"]
        )


@dataclass
class QueryTraceResult(HttpMetadata):
    trace_text: str
    #: A measurement — the query RAN to produce this.
    total_latency_ms: float

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> QueryTraceResult:
        return cls(
            **result_metadata(d), trace_text=d["trace_text"], total_latency_ms=d["total_latency_ms"]
        )


# --- BYOK provider credentials ---------------------------------------------


@dataclass
class LlmCredential(HttpMetadata):
    provider: str
    model: str
    #: The endpoint this key is sent to, as registered — the host root, with
    #: Brain appending the provider's own request path.
    #:
    #: Reported because a credential names its host and this surface does not
    #: let a caller choose one: registration uses the provider's public
    #: endpoint, which is also the one the key was probed against. Reading it
    #: back is how a caller confirms which host a write will bill.
    base_url: str
    #: The ``…`` plus last four characters of the provider key. This is a small
    #: amount of key material, not an opaque identifier, and must be treated as
    #: sensitive even though it cannot reconstruct the full key.
    fingerprint: str
    created_at_unix_secs: int

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> LlmCredential:
        return cls(
            **result_metadata(d),
            provider=d["provider"],
            model=d["model"],
            base_url=d["base_url"],
            fingerprint=d["fingerprint"],
            created_at_unix_secs=d["created_at_unix_secs"],
        )


@dataclass
class PutLlmCredentialResult(HttpMetadata):
    """The credential ``PUT /v1/llm-credential`` registered."""

    provider: str
    #: The model writes use: the override the request named, or the
    #: deployment's model for the provider.
    model: str
    #: The endpoint this key is sent to, as registered.
    base_url: str
    #: The ``…`` plus last four characters of the provider key; treat it as
    #: sensitive.
    fingerprint: str
    #: Registration time, unix seconds.
    created_at: int

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> PutLlmCredentialResult:
        return cls(
            **result_metadata(d),
            provider=d["provider"],
            model=d["model"],
            base_url=d["base_url"],
            fingerprint=d["fingerprint"],
            created_at=d["created_at"],
        )


@dataclass
class LlmCredentialDeleted(HttpMetadata):
    #: ``False`` when there was nothing to remove — which matters when the
    #: call is part of an incident response.
    deleted: bool

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> LlmCredentialDeleted:
        return cls(**result_metadata(d), deleted=d["deleted"])


@dataclass
class LlmCredentialCheck(HttpMetadata):
    """What a provider said about a key.

    Three outcomes, not a boolean: "the provider rejected this key" and "I
    could not reach the provider" demand opposite responses. On
    ``unreachable``, :attr:`valid` is ``None`` — the probe learned nothing
    about the key, and reporting ``False`` would read as a rejection.
    """

    #: ``valid`` | ``rejected`` | ``unreachable``.
    status: str
    valid: Optional[bool]
    reason: Optional[str]
    provider: str

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> LlmCredentialCheck:
        return cls(
            **result_metadata(d),
            status=d["status"],
            valid=d.get("valid"),
            reason=d.get("reason"),
            provider=d["provider"],
        )


# --- change feed (SSE) -----------------------------------------------------


@dataclass
class SubscriptionEvent:
    event_type: str
    #: A 128-bit decimal string.
    memory_id: str
    session_id: int
    text: str
    kind: int
    salience: float
    timestamp_unix_nanos: int
    #: The feed position. Pass the last one back as ``from_lsn`` to resume.
    lsn: int
    #: Typed-graph detail, tagged by ``type``. Left as a mapping: the 13
    #: variants are a closed set on the edge but an open one here, and a
    #: client that pattern-matches on ``type`` reads the same either way.
    graph: Optional[dict[str, Any]]
    edge: Optional[dict[str, Any]]
    stage_kind: Optional[str]
    stage_outcome: Optional[str]
    stage: Optional[dict[str, Any]]

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> SubscriptionEvent:
        return cls(
            event_type=d["event_type"],
            memory_id=d["memory_id"],
            session_id=d["session_id"],
            text=d["text"],
            kind=d["kind"],
            salience=d["salience"],
            timestamp_unix_nanos=d["timestamp_unix_nanos"],
            lsn=d["lsn"],
            graph=d.get("graph"),
            edge=d.get("edge"),
            stage_kind=d.get("stage_kind"),
            stage_outcome=d.get("stage_outcome"),
            stage=d.get("stage"),
        )


@dataclass
class SubscriptionClosed:
    """The terminal item on a feed.

    Carries where the feed got to, so the next connection resumes exactly
    rather than replaying or skipping.
    """

    final_lsn: int
    #: ``unsubscribed`` | ``ended`` | ``error``.
    reason: str

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> SubscriptionClosed:
        return cls(final_lsn=d["final_lsn"], reason=d["reason"])


@dataclass
class EntityType:
    """One entity type: its id, its ``<namespace>:<Name>`` qname, and whether
    a schema document declared it (``False`` when the extractor coined it from
    a write)."""

    #: The type's id: ``entity_type_id`` on :meth:`BrainHttpClient.create_entity`,
    #: ``type_id`` on :meth:`BrainHttpClient.list_entities`.
    entity_type_id: int
    type_qname: str
    declared: bool
    created_at_unix_nanos: int

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> EntityType:
        return cls(
            entity_type_id=d["entity_type_id"],
            type_qname=d["type_qname"],
            declared=d["declared"],
            created_at_unix_nanos=d["created_at_unix_nanos"],
        )


@dataclass
class ListEntityTypesResult(HttpMetadata):
    items: list[EntityType]
    total: int

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> ListEntityTypesResult:
        return cls(
            **result_metadata(d),
            items=[EntityType.from_dict(i) for i in d.get("items", [])],
            total=d["total"],
        )
