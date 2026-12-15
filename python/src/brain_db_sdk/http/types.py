"""The Brain HTTP contract — request and response types for :class:`BrainHttpClient`.

Field names are the JSON wire names (snake_case), identical across the Rust,
Python, and TypeScript SDKs. Each type parses from the edge's JSON via
``from_dict``.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from enum import Enum
from typing import Any, Generic, Literal, Optional, TypedDict, TypeVar, Union, cast, get_args

from brain_db_sdk._assertion_receipt import (
    AdmissionDiagnosticKind,
    ComposeReason as ComposeReason,
    ComposeRefusal,
    FactFieldPath,
    decode_diagnostic_path,
    decode_fact_field_path,
)
from brain_db_sdk.wire.types import LifecycleFailureCause, LifecycleStage

from .metadata import HttpMetadata, result_metadata
from .names import (
    ClaimState,
    Coverage,
    DropReason,
    EdgeKind,
    EmptyReason,
    ExtractorKind,
    MemoryKind,
    MemoryState,
    ProjectorDropCause,
    ReadStrategy,
    ResolutionOutcome,
    ResolutionTier,
    RetrieverName,
    RetrieverStatus,
    SchemaDropTarget,
    SchemaSeverity,
    ShapeDisposition,
    StageKind,
    TombstoneReason,
    TraceItemKind,
    TraceStatus,
    TrustTier,
    UnknownReason,
    decode,
)

_Value = TypeVar("_Value")


def _optional(d: dict[str, Any], key: str, read: Callable[[Any], _Value]) -> _Value | None:
    value = d.get(key)
    return None if value is None else read(value)


def _present_fields(**fields: object) -> dict[str, object]:
    return {key: value for key, value in fields.items() if value is not None}


def _signed_nanos(value: object) -> int:
    if not isinstance(value, str):
        raise TypeError("instant nanoseconds must be a signed decimal string")
    digits = value.removeprefix("-")
    if not digits.isascii() or not digits.isdecimal() or len(digits) > 39:
        raise ValueError("instant nanoseconds must be a signed 128-bit decimal string")
    nanos = int(value)
    if not -(1 << 127) <= nanos < 1 << 127:
        raise ValueError("instant nanoseconds exceed their signed 128-bit range")
    return nanos


def _schema_generation_id(value: object) -> bytes:
    if (
        not isinstance(value, str)
        or len(value) != 64
        or any(char not in "0123456789abcdef" for char in value)
    ):
        raise ValueError("schema_generation_id must contain 64 lowercase hex characters")
    return bytes.fromhex(value)


class TimePrecision(str, Enum):
    YEAR = "year"
    SEASON = "season"
    MONTH = "month"
    WEEK = "week"
    DAY = "day"
    PART_OF_DAY = "part_of_day"
    HOUR = "hour"
    MINUTE = "minute"
    SECOND = "second"
    NANOS = "nanos"
    UNKNOWN = "unknown"
    UNKNOWN_WITHIN_RANGE = "unknown_within_range"


@dataclass(frozen=True)
class CivilDateTime:
    year: int
    month: int
    day: int
    hour: int = 0
    minute: int = 0
    second: int = 0
    nanosecond: int = 0

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> CivilDateTime:
        return cls(
            d["year"], d["month"], d["day"], d["hour"], d["minute"], d["second"], d["nanosecond"]
        )


@dataclass(frozen=True)
class InstantTimePoint:
    nanos: int


TimePoint = CivilDateTime | InstantTimePoint


def _time_point(d: dict[str, Any]) -> TimePoint:
    if d.keys() == {"civil"}:
        return CivilDateTime.from_dict(d["civil"])
    if d.keys() == {"instant"}:
        return InstantTimePoint(_signed_nanos(d["instant"]))
    raise ValueError("time point requires one civil or instant variant")


class IanaZone(TypedDict):
    iana: str


class OffsetZone(TypedDict):
    offset: int


Zone = Literal["floating"] | IanaZone | OffsetZone


def _zone(value: object) -> Zone:
    if value == "floating":
        return "floating"
    if (
        isinstance(value, dict)
        and value.keys() == {"iana"}
        and isinstance(value["iana"], str)
        and value["iana"]
    ):
        return {"iana": value["iana"]}
    if isinstance(value, dict) and value.keys() == {"offset"}:
        offset = value["offset"]
        if type(offset) is int and -86399 <= offset <= 86399:
            return {"offset": offset}
    raise ValueError("zone requires a floating, IANA or UTC offset value")


@dataclass(frozen=True)
class CreatedAt:
    value: TimePoint
    precision: TimePrecision
    zone: Zone | None = None

    def __post_init__(self) -> None:
        if self.precision in (TimePrecision.UNKNOWN, TimePrecision.UNKNOWN_WITHIN_RANGE):
            raise ValueError("created_at requires a definite precision")

    def to_dict(self) -> dict[str, Any]:
        value = self.value
        point: dict[str, object]
        if isinstance(value, InstantTimePoint):
            nanos = str(value.nanos)
            _signed_nanos(nanos)
            point = {"instant": nanos}
        elif isinstance(value, CivilDateTime):
            point = {"civil": asdict(value)}
        else:
            raise TypeError("created_at.value requires a civil or instant time point")
        return _present_fields(
            value=point,
            precision=self.precision,
            zone=None if self.zone is None else _zone(self.zone),
        )

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> CreatedAt:
        return cls(
            _time_point(d["value"]), TimePrecision(d["precision"]), _optional(d, "zone", _zone)
        )


@dataclass(frozen=True)
class Source:
    id: str | None = None
    title: str | None = None
    part_of: str | None = None


@dataclass(frozen=True)
class SourceAttachment:
    text: str
    media_type: str


@dataclass(frozen=True)
class AudienceMember:
    agent: str
    primary: bool


@dataclass(frozen=True)
class SourceSegment:
    span: Span
    created_at: CreatedAt | None = None
    creator: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return _present_fields(
            span=asdict(self.span),
            created_at=None if self.created_at is None else self.created_at.to_dict(),
            creator=self.creator,
        )

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> SourceSegment:
        return cls(
            Span(**d["span"]), _optional(d, "created_at", CreatedAt.from_dict), d.get("creator")
        )


@dataclass(frozen=True)
class SourceContext:
    """Source metadata carried separately from the memory text."""

    created_at: CreatedAt | None = None
    creator: str | None = None
    submitter: str | None = None
    audience: tuple[AudienceMember, ...] = ()
    source: Source | None = None
    attachments: tuple[SourceAttachment, ...] = ()
    lang: str | None = None
    region: str | None = None
    segments: tuple[SourceSegment, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return _present_fields(
            created_at=None if self.created_at is None else self.created_at.to_dict(),
            creator=self.creator,
            submitter=self.submitter,
            audience=[asdict(member) for member in self.audience] or None,
            source=None if self.source is None else _present_fields(**asdict(self.source)),
            attachments=[asdict(item) for item in self.attachments] or None,
            lang=self.lang,
            region=self.region,
            segments=[segment.to_dict() for segment in self.segments] or None,
        )

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> SourceContext:
        unknown = d.keys() - {
            "created_at",
            "creator",
            "submitter",
            "audience",
            "source",
            "attachments",
            "lang",
            "region",
            "segments",
        }
        if unknown:
            raise ValueError(f"unknown source context fields: {', '.join(sorted(unknown))}")
        return cls(
            created_at=_optional(d, "created_at", CreatedAt.from_dict),
            creator=d.get("creator"),
            submitter=d.get("submitter"),
            audience=tuple(AudienceMember(**item) for item in d.get("audience", ())),
            source=_optional(d, "source", lambda item: Source(**item)),
            attachments=tuple(SourceAttachment(**item) for item in d.get("attachments", ())),
            lang=d.get("lang"),
            region=d.get("region"),
            segments=tuple(SourceSegment.from_dict(item) for item in d.get("segments", ())),
        )


class Polarity(str, Enum):
    POSITIVE = "positive"
    NEGATIVE = "negative"


class Modality(str, Enum):
    ACTUAL = "actual"
    POSSIBLE = "possible"
    EXPECTED = "expected"
    INTENDED = "intended"
    SCHEDULED = "scheduled"
    DESIRED = "desired"
    REQUIRED = "required"
    PERMITTED = "permitted"
    COUNTERFACTUAL = "counterfactual"
    RECOMMENDED = "recommended"


class Recurrence(str, Enum):
    SINGLE = "single"
    RECURRING = "recurring"


def _graph_qualifiers(d: dict[str, Any]) -> tuple[Polarity | None, Modality | None]:
    if d["kind"] == "relation":
        return Polarity(d["polarity"]), Modality(d["modality"])
    if d.get("polarity") is not None or d.get("modality") is not None:
        raise ValueError("only relation graph edges can carry polarity or modality")
    return None, None


@dataclass(frozen=True)
class Span:
    """A half-open UTF-8 byte range in the source text."""

    start: int
    end: int


@dataclass(frozen=True)
class AssertionId:
    memory_id: str
    generation: int
    ordinal: int

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> AssertionId:
        memory_id = d["memory_id"]
        if (
            not isinstance(memory_id, str)
            or not memory_id.isascii()
            or not memory_id.isdecimal()
            or len(memory_id) > 39
            or (len(memory_id) > 1 and memory_id.startswith("0"))
            or int(memory_id) >= 1 << 128
        ):
            raise ValueError("assertion memory_id must be an unsigned 128-bit decimal string")
        generation = _decimal_uint(d["generation"], "generation")
        if not generation or d["generation"] != str(generation):
            raise ValueError("assertion generation must be a positive canonical decimal string")
        return cls(memory_id, generation, _uint(d["ordinal"], 32, "assertion ordinal"))


def _uint(value: object, bits: int, field_name: str) -> int:
    if type(value) is not int or not 0 <= value < 1 << bits:
        raise ValueError(f"{field_name} must be an unsigned {bits}-bit integer")
    return value


class ExactAnchorOffset(TypedDict):
    exact: str


class AtMostAnchorOffset(TypedDict):
    at_most: str


AnchorOffset = ExactAnchorOffset | AtMostAnchorOffset


@dataclass(frozen=True)
class TimeAnchor:
    target: AssertionId
    relation: Literal["before", "after", "during", "starts", "ends", "until"]
    offset: AnchorOffset | None

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> TimeAnchor:
        offset = d.get("offset")
        if offset is not None and offset.keys() not in ({"exact"}, {"at_most"}):
            raise ValueError("anchor offset requires one exact or at_most duration")
        return cls(AssertionId.from_dict(d["target"]), d["relation"], offset)


class KnownTimeBound(TypedDict):
    known: TimePoint


class UncertainTimeBound(TypedDict):
    uncertain: TimePoint


TimeBound = Literal["open", "unknown", "unresolved"] | KnownTimeBound | UncertainTimeBound


def _time_bound(value: object) -> TimeBound:
    if isinstance(value, str) and value in ("open", "unknown", "unresolved"):
        return cast("TimeBound", value)
    if isinstance(value, dict):
        if value.keys() == {"known"}:
            return {"known": _time_point(value["known"])}
        if value.keys() == {"uncertain"}:
            return {"uncertain": _time_point(value["uncertain"])}
    raise ValueError("invalid assertion time bound")


@dataclass(frozen=True)
class PromotedTime:
    start: TimeBound
    end: TimeBound
    precision: TimePrecision
    approximate: bool
    span: Span | None
    anchor: TimeAnchor | None
    text: str | None

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> PromotedTime:
        return cls(
            start=_time_bound(d["start"]),
            end=_time_bound(d["end"]),
            precision=TimePrecision(d["precision"]),
            approximate=d["approximate"],
            span=_optional(d, "span", lambda value: Span(**value)),
            anchor=_optional(d, "anchor", TimeAnchor.from_dict),
            text=d.get("text"),
        )


@dataclass(frozen=True)
class PromotedAssertion:
    id: AssertionId
    time: PromotedTime | None

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> PromotedAssertion:
        time = d["time"]
        return cls(
            AssertionId.from_dict(d["id"]), None if time is None else PromotedTime.from_dict(time)
        )


@dataclass
class EncodeResult(HttpMetadata):
    memory_id: str
    was_deduplicated: bool
    salience: float
    kind: MemoryKind
    ingested_at: int
    auto_edges_added: int
    #: The log position the write committed at.
    lsn: int
    #: The id the deployment names the space the memory landed in by, as
    #: ``Whoami.space_id``.
    space_id: str
    session_id: int
    edges_out_count: int
    #: Fingerprint of the embedding model that embedded the text, lowercase hex.
    embedding_model_fp: str
    #: Derivation stages still to run for this memory.
    pending_stages: list[StageKind]
    #: Whether the space had an active schema for extraction at write time.
    has_active_schema: bool
    #: The derivation trace; present only when the write was sent with
    #: ``wait="derived"``.
    trace: Optional[EncodeTrace] = None

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> EncodeResult:
        trace = d.get("trace")
        return cls(
            **result_metadata(d),
            memory_id=d["memory_id"],
            was_deduplicated=d["was_deduplicated"],
            salience=d["salience"],
            kind=decode(MemoryKind, d["kind"]),
            ingested_at=_decimal_uint(d["ingested_at"], "ingested_at"),
            auto_edges_added=d["auto_edges_added"],
            lsn=d["lsn"],
            space_id=d["space_id"],
            session_id=d["session_id"],
            edges_out_count=d["edges_out_count"],
            embedding_model_fp=d["embedding_model_fp"],
            pending_stages=[decode(StageKind, k) for k in d["pending_stages"]],
            has_active_schema=d["has_active_schema"],
            trace=None if trace is None else EncodeTrace.from_dict(trace),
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
    state: ClaimState
    tier: TrustTier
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
            state=decode(ClaimState, d["state"]),
            tier=decode(TrustTier, d["tier"]),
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
    kind: EdgeKind
    weight: float

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> RecallEdge:
        return cls(target=d["target"], kind=decode(EdgeKind, d["kind"]), weight=d["weight"])


@dataclass
class ExchangeMember:
    """One source turn in a recalled exchange."""

    memory_id: str
    text: str | None
    created_at: CreatedAt | None
    assertion: PromotedAssertion | None
    ingested_at: int
    creator: str | None
    matched: bool

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> ExchangeMember:
        return cls(
            memory_id=d["memory_id"],
            text=d["text"],
            created_at=_optional(d, "created_at", CreatedAt.from_dict),
            assertion=_optional(d, "assertion", PromotedAssertion.from_dict),
            ingested_at=_decimal_uint(d["ingested_at"], "ingested_at"),
            creator=d["creator"],
            matched=d["matched"],
        )


@dataclass
class MatchedStatement:
    """A rendered statement that matched a recalled memory."""

    text: str
    subject: str
    event_at_unix_nanos: Optional[int]

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> MatchedStatement:
        return cls(d["text"], d["subject"], d.get("event_at_unix_nanos"))


class RecallRelation(TypedDict):
    from_name: str | None
    predicate: str
    to_name: str | None
    polarity: Polarity
    modality: Modality


class RecallGraph(TypedDict):
    entities: list[dict[str, Any]]
    statements: list[dict[str, Any]]
    relations: list[RecallRelation]


def _recall_graph(d: dict[str, Any]) -> RecallGraph:
    return {
        "entities": d["entities"],
        "statements": d["statements"],
        "relations": [
            {
                "from_name": relation["from_name"],
                "predicate": relation["predicate"],
                "to_name": relation["to_name"],
                "polarity": Polarity(relation["polarity"]),
                "modality": Modality(relation["modality"]),
            }
            for relation in d["relations"]
        ],
    }


@dataclass
class MemoryResult:
    """One recalled memory. :attr:`RecallResult.memories` keeps Brain's
    order: :attr:`fused_score` descending leads it, but the reranker, a
    diversity pass for list questions and off-topic graph-only hits can
    reorder it, so :attr:`fused_score` is not monotonic down the list."""

    memory_id: str
    text: str
    #: Cosine similarity between the query and this memory from the semantic
    #: lane. ``0`` for a hit found without the semantic lane. It never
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
    kind: MemoryKind
    ingested_at: int
    #: The id the deployment names the memory's space by, as
    #: ``Whoami.space_id``; ``None`` for a namespace-scoped hit whose space has
    #: no name the edge can report.
    space_id: Optional[str]
    session_id: int
    last_accessed_at_unix_nanos: int
    #: Memory-to-memory links; ``None`` unless ``include_edges`` was asked for.
    edges: Optional[list[RecallEdge]]
    #: The retriever lanes that found this hit.
    contributing_retrievers: list[RetrieverName]
    salience_initial: float
    access_count: int
    lsn: int
    flags: int
    #: ``None`` until the memory is consolidated.
    consolidated_at_unix_nanos: Optional[int]
    created_at: CreatedAt | None
    assertion: PromotedAssertion | None
    edges_out_count: int
    edges_in_count: int

    #: Rendered statements that matched this memory.
    matched_statements: list[MatchedStatement]
    exchange: list[ExchangeMember]

    #: What this memory is connected to — the entities, statements and
    #: relations the extractor tied to it. Present only when
    #: ``include_graph`` was asked for.
    graph: RecallGraph | None = None
    creator: Optional[str] = None

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> MemoryResult:
        edges = d["edges"]
        return cls(
            memory_id=d["memory_id"],
            creator=d["creator"],
            text=d["text"],
            similarity_score=d["similarity_score"],
            fused_score=d["fused_score"],
            rerank_score=d["rerank_score"],
            confidence=d["confidence"],
            salience=d["salience"],
            kind=decode(MemoryKind, d["kind"]),
            ingested_at=_decimal_uint(d["ingested_at"], "ingested_at"),
            space_id=d.get("space_id"),
            session_id=d["session_id"],
            last_accessed_at_unix_nanos=d["last_accessed_at_unix_nanos"],
            edges=None if edges is None else [RecallEdge.from_dict(e) for e in edges],
            contributing_retrievers=[
                decode(RetrieverName, r) for r in d["contributing_retrievers"]
            ],
            salience_initial=d["salience_initial"],
            access_count=d["access_count"],
            lsn=d["lsn"],
            flags=d["flags"],
            consolidated_at_unix_nanos=d["consolidated_at_unix_nanos"],
            created_at=_optional(d, "created_at", CreatedAt.from_dict),
            assertion=_optional(d, "assertion", PromotedAssertion.from_dict),
            edges_out_count=d["edges_out_count"],
            edges_in_count=d["edges_in_count"],
            graph=_optional(d, "graph", _recall_graph),
            exchange=[ExchangeMember.from_dict(member) for member in d["exchange"]],
            matched_statements=[
                MatchedStatement.from_dict(statement) for statement in d["matched_statements"]
            ],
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
    memories: list[MemoryResult]
    #: Whether a requested shape was honoured, displaced by the truth state,
    #: or never declared.
    shape_disposition: ShapeDisposition
    #: The claims read from the declared cell.
    claims: list[RecallClaim]
    is_final: bool
    cumulative_count: int
    #: Opaque hex cursor for the next page of claims; ``None`` on the last
    #: page. Pass it back verbatim as ``claims_cursor``.
    claims_next_cursor: Optional[str] = None
    #: Why a declared cell answered ``empty``.
    empty_reason: Optional[EmptyReason] = None
    #: The claim state that emptied the cell; absent when time, not a state,
    #: emptied it.
    emptied_by_state: Optional[ClaimState] = None
    #: The cell the answer was read from.
    cell: Optional[RecallCell] = None
    estimated_remaining: Optional[int] = None
    #: The read-pipeline trace, present when ``include_trace`` was requested.
    trace: Optional[RecallTrace] = None

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> RecallResult:
        trace = d.get("trace")
        cell = d.get("cell")
        empty_reason = d.get("empty_reason")
        emptied_by_state = d.get("emptied_by_state")
        return cls(
            **result_metadata(d),
            shape=d["shape"],
            evidence_complete=d["evidence_complete"],
            memories=[MemoryResult.from_dict(m) for m in d["memories"]],
            shape_disposition=decode(ShapeDisposition, d["shape_disposition"]),
            claims=[RecallClaim.from_dict(c) for c in d["claims"]],
            claims_next_cursor=d.get("claims_next_cursor"),
            is_final=d["is_final"],
            cumulative_count=d["cumulative_count"],
            empty_reason=None if empty_reason is None else decode(EmptyReason, empty_reason),
            emptied_by_state=(
                None if emptied_by_state is None else decode(ClaimState, emptied_by_state)
            ),
            cell=None if cell is None else RecallCell.from_dict(cell),
            estimated_remaining=d.get("estimated_remaining"),
            trace=None if trace is None else RecallTrace.from_dict(trace),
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
    #: The space's human-readable name: its slug where the deployment has
    #: slugs, otherwise equal to ``space_id``. It addresses the space as well.
    space: str
    permissions: Permissions

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> Whoami:
        return cls(
            **result_metadata(d),
            namespace=d["namespace"],
            space_id=d["space_id"],
            space=d["space"],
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
    #: Which resolver tier decided the outcome; ``none`` when no tier matched.
    tier: ResolutionTier
    confidence: float
    entity_id: Optional[str]
    candidate_ids: list[str]

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> ResolveEntityResult:
        return cls(
            **result_metadata(d),
            outcome=d["outcome"],
            tier=decode(ResolutionTier, d["tier"]),
            confidence=d["confidence"],
            entity_id=d.get("entity_id"),
            candidate_ids=list(d.get("candidate_ids", [])),
        )


# --- traversal -------------------------------------------------------------


@dataclass
class TraversalStep:
    """One hop of a traversal path.

    ``from_`` carries the JSON key ``"from"``.
    """

    label: RelationLabel
    relation_id: str | None
    assertion_id: AssertionId | None
    ordinal: int | None
    from_: str
    to: str
    depth: int
    polarity: Polarity
    modality: Modality
    recurrence: Recurrence

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> TraversalStep:
        return cls(
            **_relation_identity(d),
            from_=d["from"],
            to=d["to"],
            depth=d["depth"],
            polarity=Polarity(d["polarity"]),
            modality=Modality(d["modality"]),
            recurrence=Recurrence(d["recurrence"]),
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


@dataclass(frozen=True)
class OpenRelationLabel:
    text: str
    definition: str


@dataclass(frozen=True)
class TypedRelationLabel:
    relation_type: str
    open_label: OpenRelationLabel | None


@dataclass(frozen=True)
class GenericRelationLabel:
    slot: str
    base_form: str
    definition: str
    lang: str


class TypedLabel(TypedDict):
    typed: TypedRelationLabel


class GenericLabel(TypedDict):
    generic: GenericRelationLabel


RelationLabel = TypedLabel | GenericLabel


class RelationIdentity(TypedDict):
    label: RelationLabel
    relation_id: str | None
    assertion_id: AssertionId | None
    ordinal: int | None


def _relation_identity(d: dict[str, Any]) -> RelationIdentity:
    label = d["label"]
    if isinstance(label, dict) and label.keys() == {"typed"}:
        typed = label["typed"]
        if d.get("ordinal") is not None or not isinstance(d["relation_id"], str):
            raise ValueError("typed relation requires a relation id and no projection ordinal")
        return {
            "label": {
                "typed": TypedRelationLabel(
                    typed["relation_type"],
                    _optional(typed, "open_label", lambda item: OpenRelationLabel(**item)),
                )
            },
            "relation_id": d["relation_id"],
            "assertion_id": _optional(d, "assertion_id", AssertionId.from_dict),
            "ordinal": None,
        }
    if isinstance(label, dict) and label.keys() == {"generic"}:
        if d.get("relation_id") is not None:
            raise ValueError("generic relation uses its assertion id and projection ordinal")
        return {
            "label": {"generic": GenericRelationLabel(**label["generic"])},
            "relation_id": None,
            "assertion_id": AssertionId.from_dict(d["assertion_id"]),
            "ordinal": _uint(d["ordinal"], 32, "projection ordinal"),
        }
    raise ValueError("relation label requires one typed or generic variant")


@dataclass
class RelationDetail(HttpMetadata):
    label: RelationLabel
    relation_id: str | None
    assertion_id: AssertionId | None
    ordinal: int | None
    from_entity: str
    to_entity: str
    polarity: Polarity
    modality: Modality
    recurrence: Recurrence

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> RelationDetail:
        identity = _relation_identity(d)
        fields = {
            **result_metadata(d),
            **identity,
            "from_entity": d["from_entity"],
            "to_entity": d["to_entity"],
            "polarity": Polarity(d["polarity"]),
            "modality": Modality(d["modality"]),
            "recurrence": Recurrence(d["recurrence"]),
        }
        if "generic" in identity["label"]:
            return cls(**fields)
        return TypedRelationDetail(
            **fields,
            confidence=d["confidence"],
            valid_from_unix_nanos=d["valid_from_unix_nanos"],
            valid_to_unix_nanos=d["valid_to_unix_nanos"],
            is_symmetric=d["is_symmetric"],
            tombstoned=d["tombstoned"],
            properties=d.get("properties"),
            version=d["version"],
            superseded_by=d.get("superseded_by"),
            supersedes=d.get("supersedes"),
            chain_root=d["chain_root"],
            extractor_id=d["extractor_id"],
            extracted_at_unix_nanos=d["extracted_at_unix_nanos"],
            tombstoned_at_unix_nanos=d["tombstoned_at_unix_nanos"],
        )


@dataclass
class TypedRelationDetail(RelationDetail):
    confidence: float
    valid_from_unix_nanos: int
    valid_to_unix_nanos: int
    is_symmetric: bool
    tombstoned: bool
    version: int
    chain_root: str
    extractor_id: int
    extracted_at_unix_nanos: int
    tombstoned_at_unix_nanos: int
    properties: str | None = None
    superseded_by: str | None = None
    supersedes: str | None = None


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
    ``bool``, and ``blob`` is a lowercase hex ``str``. Left as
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
    #: Why it was retired, where ``tombstoned`` only says that it was;
    #: ``none`` while it is live.
    tombstone_reason: TombstoneReason = "none"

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
            tombstone_reason=decode(TombstoneReason, d.get("tombstone_reason", "none")),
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
    label: str | RelationLabel
    polarity: Polarity | None
    modality: Modality | None
    recurrence: Recurrence | None = None
    relation_id: str | None = None
    assertion_id: AssertionId | None = None
    ordinal: int | None = None

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> GraphEdge:
        polarity, modality = _graph_qualifiers(d)
        if d["kind"] == "relation":
            return cls(
                from_id=d["from_id"],
                to_id=d["to_id"],
                kind=d["kind"],
                polarity=polarity,
                modality=modality,
                recurrence=Recurrence(d["recurrence"]),
                **_relation_identity(d),
            )
        return cls(
            from_id=d["from_id"],
            to_id=d["to_id"],
            kind=d["kind"],
            label=d["label"],
            polarity=None,
            modality=None,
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
    kind: MemoryKind
    state: MemoryState
    ingested_at: int
    created_at: CreatedAt | None
    last_accessed_at_unix_nanos: int
    salience: float
    access_count: int
    statement_count: int
    entity_count: int
    relation_count: int
    #: The id the deployment names the memory's space by, as
    #: ``Whoami.space_id``.
    space_id: str
    session_id: int
    #: The request that wrote the memory, lowercase hex.
    source_request_id: str

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> MemoryListItem:
        return cls(
            memory_id=d["memory_id"],
            text=d["text"],
            kind=decode(MemoryKind, d["kind"]),
            state=decode(MemoryState, d["state"]),
            ingested_at=_decimal_uint(d["ingested_at"], "ingested_at"),
            created_at=_optional(d, "created_at", CreatedAt.from_dict),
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


class AssertionKind(str, Enum):
    EVENT = "event"
    STATE = "state"


class DeclaredPredicate(TypedDict):
    declared: int


PredicateResolution = Literal["open"] | DeclaredPredicate


@dataclass(frozen=True)
class AssertionPredicate:
    base_form: str
    definition: str
    text: str | None
    span: Span | None
    lang: str
    resolution: PredicateResolution

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> AssertionPredicate:
        raw_resolution = d["resolution"]
        if raw_resolution == "open":
            resolution: PredicateResolution = "open"
        else:
            if not isinstance(raw_resolution, dict) or raw_resolution.keys() != {"declared"}:
                raise ValueError("predicate resolution requires open or declared")
            resolution = DeclaredPredicate(
                declared=_uint(raw_resolution["declared"], 32, "predicate id")
            )
        return cls(
            base_form=d["base_form"],
            definition=d["definition"],
            text=d.get("text"),
            span=_optional(d, "span", lambda span: Span(**span)),
            lang=d["lang"],
            resolution=resolution,
        )


@dataclass(frozen=True)
class AssertionTimeExplanation:
    precision: str
    anchor: str | None


@dataclass(frozen=True)
class AssertionTime:
    text: str | None
    span: Span | None
    value: str | None
    precision: TimePrecision
    zone: Zone
    approximate: bool
    anchor: TimeAnchor | None
    explanation: AssertionTimeExplanation | None = None

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> AssertionTime:
        return cls(
            text=d.get("text"),
            span=_optional(d, "span", lambda value: Span(**value)),
            value=d.get("value"),
            precision=TimePrecision(d["precision"]),
            zone=_zone(d["zone"]),
            approximate=d["approximate"],
            anchor=_optional(d, "anchor", TimeAnchor.from_dict),
            explanation=_optional(
                d, "explanation", lambda value: AssertionTimeExplanation(**value)
            ),
        )


class EntityReference(TypedDict):
    entity: str


class RoleReference(TypedDict):
    role: str


QuantityOf = EntityReference | RoleReference


@dataclass(frozen=True)
class QuantityReference:
    assertion: AssertionId
    ordinal: int

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> QuantityReference:
        return cls(
            AssertionId.from_dict(d["assertion"]), _uint(d["ordinal"], 16, "quantity ordinal")
        )


@dataclass(frozen=True)
class QuantityUnit:
    text: str
    code: str | None = None


@dataclass(frozen=True)
class QuantitySpans:
    value: Span | None
    unit: Span | None
    of: Span | None

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> QuantitySpans:
        return cls(
            value=_optional(d, "value", lambda span: Span(**span)),
            unit=_optional(d, "unit", lambda span: Span(**span)),
            of=_optional(d, "of", lambda span: Span(**span)),
        )


class QuantityScalar(TypedDict):
    value: str


class DecimalRange(TypedDict):
    low: str
    high: str


class QuantityRange(TypedDict):
    range: DecimalRange


QuantityValue = QuantityScalar | QuantityRange


def _quantity_decimal(value: object) -> str:
    if (
        not isinstance(value, str)
        or len(value) > 64
        or re.fullmatch(r"[+-]?[0-9]+(?:\.[0-9]+)?", value) is None
    ):
        raise ValueError("quantity requires an exact decimal string")
    return value


def _quantity_value(d: dict[str, Any]) -> QuantityValue:
    if d.keys() == {"value"}:
        return {"value": _quantity_decimal(d["value"])}
    if d.keys() == {"range"}:
        bounds = d["range"]
        return {
            "range": {
                "low": _quantity_decimal(bounds["low"]),
                "high": _quantity_decimal(bounds["high"]),
            }
        }
    raise ValueError("quantity value requires one scalar or range variant")


@dataclass(frozen=True)
class Quantity:
    value: QuantityValue
    unit: QuantityUnit
    property: str
    of: QuantityOf | None
    approximate: bool
    subset_of: QuantityReference | None
    inferred: bool
    derived: bool
    spans: QuantitySpans

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> Quantity:
        of = d.get("of")
        if of is not None and of.keys() not in ({"entity"}, {"role"}):
            raise ValueError("quantity reference requires an entity or role")
        return cls(
            value=_quantity_value(d["value"]),
            unit=QuantityUnit(**d["unit"]),
            property=d["property"],
            of=of,
            approximate=d["approximate"],
            subset_of=_optional(d, "subset_of", QuantityReference.from_dict),
            inferred=d["inferred"],
            derived=d["derived"],
            spans=QuantitySpans.from_dict(d["spans"]),
        )


@dataclass(frozen=True)
class AssertionEntity:
    id: str
    text: str | None = None


class EntityValue(TypedDict):
    entity: AssertionEntity


class LiteralValue(TypedDict):
    literal: str


class QuantityFillerValue(TypedDict):
    quantity: Quantity


class TimeValue(TypedDict):
    time: AssertionTime


class AssertionReference(TypedDict):
    assertion: AssertionId


AssertionValue = EntityValue | LiteralValue | QuantityFillerValue | TimeValue | AssertionReference


def _assertion_value(d: dict[str, Any]) -> AssertionValue:
    if d.keys() == {"entity"}:
        return {"entity": AssertionEntity(**d["entity"])}
    if d.keys() == {"literal"}:
        return {"literal": d["literal"]}
    if d.keys() == {"quantity"}:
        return {"quantity": Quantity.from_dict(d["quantity"])}
    if d.keys() == {"time"}:
        return {"time": AssertionTime.from_dict(d["time"])}
    if d.keys() == {"assertion"}:
        return {"assertion": AssertionId.from_dict(d["assertion"])}
    raise ValueError("invalid assertion value variant")


class SpanCitation(TypedDict):
    span: Span


AssertionCitation = Literal["creator", "primary_audience", "inferred"] | SpanCitation


class WhichQuestion(TypedDict):
    which: str


AssertionQuestion = Literal["whether"] | WhichQuestion


@dataclass(frozen=True)
class AssertionFiller:
    slot: str
    value: AssertionValue
    citation: AssertionCitation
    schema_role: str | None
    label: str | None
    question: AssertionQuestion | None
    purpose: bool | None

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> AssertionFiller:
        raw_citation = d["citation"]
        if isinstance(raw_citation, dict) and raw_citation.keys() == {"span"}:
            citation: AssertionCitation = SpanCitation(span=Span(**raw_citation["span"]))
        elif raw_citation in ("creator", "primary_audience", "inferred"):
            citation = raw_citation
        else:
            raise ValueError("invalid assertion citation variant")
        return cls(
            slot=d["slot"],
            value=_assertion_value(d["value"]),
            citation=citation,
            schema_role=d.get("schema_role"),
            label=d.get("label"),
            question=d.get("question"),
            purpose=d.get("purpose"),
        )


@dataclass(frozen=True)
class UnstructuredAssertion:
    created_at: CreatedAt | None


class UnstructuredFallback(TypedDict):
    unstructured: UnstructuredAssertion


AssertionFallback = Literal["declared", "open"] | UnstructuredFallback


def _assertion_fallback(value: object) -> AssertionFallback:
    if isinstance(value, str) and value in ("declared", "open"):
        return cast("AssertionFallback", value)
    if isinstance(value, dict) and value.keys() == {"unstructured"}:
        created_at = _optional(value["unstructured"], "created_at", CreatedAt.from_dict)
        return {"unstructured": UnstructuredAssertion(created_at)}
    raise ValueError("invalid assertion fallback variant")


AttributionAgent = (
    Literal["creator", "audience", "source", "segment_creator"] | EntityReference | LiteralValue
)


@dataclass(frozen=True)
class Attribution:
    agent: AttributionAgent
    basis: Literal["stated", "observed", "reported", "recorded", "inferred"]
    span: Span | None

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> Attribution:
        return cls(d["agent"], d["basis"], _optional(d, "span", lambda value: Span(**value)))


@dataclass(frozen=True)
class AssertionLink:
    kind: Literal["corrects", "exception_to", "instead_of", "part_of", "supports"]
    target: AssertionId

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> AssertionLink:
        return cls(d["kind"], AssertionId.from_dict(d["target"]))


@dataclass(frozen=True)
class AssertionInspectRow:
    assertion_id: AssertionId
    schema_generation_id: bytes
    text: str
    span: Span
    kind: AssertionKind
    predicate: AssertionPredicate | None
    roles: list[AssertionFiller]
    circumstances: list[AssertionFiller]
    polarity: Polarity
    modality: Modality
    recurrence: Recurrence
    attribution: list[Attribution]
    links: list[AssertionLink]
    nested: bool
    fallback: AssertionFallback
    time: AssertionTime | None

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> AssertionInspectRow:
        return cls(
            assertion_id=AssertionId.from_dict(d["assertion_id"]),
            schema_generation_id=_schema_generation_id(d["schema_generation_id"]),
            text=d["text"],
            span=Span(**d["span"]),
            kind=AssertionKind(d["kind"]),
            predicate=_optional(d, "predicate", AssertionPredicate.from_dict),
            roles=[AssertionFiller.from_dict(role) for role in d["roles"]],
            circumstances=[AssertionFiller.from_dict(item) for item in d["circumstances"]],
            polarity=Polarity(d["polarity"]),
            modality=Modality(d["modality"]),
            recurrence=Recurrence(d["recurrence"]),
            attribution=[Attribution.from_dict(item) for item in d["attribution"]],
            links=[AssertionLink.from_dict(link) for link in d["links"]],
            nested=d["nested"],
            fallback=_assertion_fallback(d["fallback"]),
            time=_optional(d, "time", AssertionTime.from_dict),
        )


@dataclass(frozen=True)
class ReceiptRows(Generic[_Value]):
    rows: list[_Value]
    total: int
    returned: int

    @classmethod
    def from_dict(cls, d: dict[str, Any], read: Callable[[Any], _Value]) -> ReceiptRows[_Value]:
        rows = d["rows"]
        returned = _uint(d["returned"], 32, "receipt returned")
        total = _uint(d["total"], 32, "receipt total")
        if not isinstance(rows, list) or len(rows) != returned or not returned <= min(total, 64):
            raise ValueError("receipt rows and their bounded counts disagree")
        return cls([read(row) for row in rows], total, returned)


@dataclass(frozen=True)
class DetectedSpan:
    id: int
    label: int
    span: Span
    score: float

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> DetectedSpan:
        return cls(d["id"], d["label"], Span(**d["span"]), d["score"])


class ComposeRejected(TypedDict):
    rejected: ComposeRefusal


@dataclass(frozen=True)
class ComposeReceiptRow:
    ordinal: int
    outcome: Literal["decoded"] | ComposeRejected

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> ComposeReceiptRow:
        if d.keys() != {"ordinal", "outcome"}:
            raise ValueError("invalid compose receipt row fields")
        ordinal = _uint(d["ordinal"], 32, "candidate ordinal")
        outcome = d["outcome"]
        if outcome == "decoded":
            return cls(ordinal, "decoded")
        if not isinstance(outcome, dict) or outcome.keys() != {"rejected"}:
            raise ValueError("invalid compose outcome")
        refusal = outcome["rejected"]
        if not isinstance(refusal, dict) or refusal.keys() != {"reason", "path"}:
            raise ValueError("invalid compose refusal fields")
        reason = refusal["reason"]
        if reason not in get_args(ComposeReason):
            raise ValueError("invalid compose refusal reason")
        return cls(
            ordinal,
            {
                "rejected": {
                    "reason": reason,
                    "path": decode_fact_field_path(refusal["path"]),
                }
            },
        )


class ComposeRejection(TypedDict):
    compose_rejected: ComposeReason


AdmissionReason = (
    Literal[
        "invalid_citation",
        "invalid_reference",
        "cyclic_reference",
        "invalid_role_shape",
        "incompatible_value",
        "invalid_assertion",
        "duplicate_identity",
        "out_of_scope_reference",
        "stale_reference",
        "invalid_link",
        "invalid_time_anchor",
        "invalid_quantity_reference",
    ]
    | ComposeRejection
)


class AdmittedAssertion(TypedDict):
    admitted: AssertionId


class DroppedAssertion(TypedDict):
    dropped: AdmissionReason


@dataclass(frozen=True)
class AdmitReceiptRow:
    ordinal: int
    disposition: AdmittedAssertion | DroppedAssertion

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> AdmitReceiptRow:
        outcome = d["disposition"]
        if outcome.keys() == {"admitted"}:
            return cls(d["ordinal"], {"admitted": AssertionId.from_dict(outcome["admitted"])})
        if outcome.keys() == {"dropped"}:
            reason = outcome["dropped"]
            if isinstance(reason, dict) and (
                reason.keys() != {"compose_rejected"}
                or reason["compose_rejected"] not in get_args(ComposeReason)
            ):
                raise ValueError("invalid compose rejection in admission receipt")
            return cls(d["ordinal"], {"dropped": reason})
        raise ValueError("admit disposition requires one admitted or dropped variant")


@dataclass(frozen=True)
class SlotDowngrade:
    ordinal: int
    slot: str
    filler: int
    reason: Literal["missing_entity_evidence", "incompatible_entity_evidence", "unresolved_entity"]


@dataclass(frozen=True)
class AdmissionDiagnostic:
    ordinal: int
    kind: AdmissionDiagnosticKind
    path: FactFieldPath | None

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> AdmissionDiagnostic:
        if d.keys() != {"ordinal", "kind", "path"}:
            raise ValueError("invalid admission diagnostic fields")
        kind = d["kind"]
        if kind not in get_args(AdmissionDiagnosticKind):
            raise ValueError("invalid admission diagnostic kind")
        return cls(
            _uint(d["ordinal"], 32, "candidate ordinal"),
            kind,
            decode_diagnostic_path(kind, d["path"]),
        )


@dataclass(frozen=True)
class DetectReceipt:
    findings: ReceiptRows[DetectedSpan]

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> DetectReceipt:
        return cls(ReceiptRows.from_dict(d["findings"], DetectedSpan.from_dict))


@dataclass(frozen=True)
class ComposeReceipt:
    used: ReceiptRows[int]
    unused: ReceiptRows[int]
    outcomes: ReceiptRows[ComposeReceiptRow]

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> ComposeReceipt:
        return cls(
            used=ReceiptRows.from_dict(d["used"], lambda id_: _uint(id_, 32, "finding id")),
            unused=ReceiptRows.from_dict(d["unused"], lambda id_: _uint(id_, 32, "finding id")),
            outcomes=ReceiptRows.from_dict(d["outcomes"], ComposeReceiptRow.from_dict),
        )


@dataclass(frozen=True)
class AdmitReceipt:
    outcomes: ReceiptRows[AdmitReceiptRow]
    downgrades: ReceiptRows[SlotDowngrade]
    diagnostics: ReceiptRows[AdmissionDiagnostic]

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> AdmitReceipt:
        return cls(
            outcomes=ReceiptRows.from_dict(d["outcomes"], AdmitReceiptRow.from_dict),
            downgrades=ReceiptRows.from_dict(d["downgrades"], lambda row: SlotDowngrade(**row)),
            diagnostics=ReceiptRows.from_dict(d["diagnostics"], AdmissionDiagnostic.from_dict),
        )


DetectionFailure = Literal["deferred", "deadline", "provider", "invalid_output", "limit_exceeded"]
AdmitFailure = Literal["deferred", "deadline", "stale_attempt", "owner_refused"]


class ExtractionStageFailed(TypedDict):
    failed: DetectionFailure


class AdmitStageFailed(TypedDict):
    failed: AdmitFailure


class DetectStageCompleted(TypedDict):
    completed: DetectReceipt


class ComposeStageCompleted(TypedDict):
    completed: ComposeReceipt


class AdmitStageCompleted(TypedDict):
    completed: AdmitReceipt


DetectReceiptView = Literal["not_run"] | ExtractionStageFailed | DetectStageCompleted
ComposeReceiptView = Literal["not_run"] | ExtractionStageFailed | ComposeStageCompleted
AdmitReceiptView = Literal["not_run"] | AdmitStageFailed | AdmitStageCompleted


def _receipt_stage(
    value: Literal["not_run"] | dict[str, Any], read: Callable[[dict[str, Any]], _Value]
) -> Literal["not_run"] | dict[str, str | _Value]:
    if value == "not_run":
        return "not_run"
    if isinstance(value, dict):
        if value.keys() == {"failed"}:
            return {"failed": value["failed"]}
        if value.keys() == {"completed"}:
            return {"completed": read(value["completed"])}
    raise ValueError("invalid receipt stage variant")


@dataclass(frozen=True)
class DerivationReceiptView:
    schema_generation_id: bytes
    detect: DetectReceiptView
    compose: ComposeReceiptView
    admit: AdmitReceiptView

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> DerivationReceiptView:
        return cls(
            schema_generation_id=_schema_generation_id(d["schema_generation_id"]),
            detect=cast("DetectReceiptView", _receipt_stage(d["detect"], DetectReceipt.from_dict)),
            compose=cast(
                "ComposeReceiptView", _receipt_stage(d["compose"], ComposeReceipt.from_dict)
            ),
            admit=cast("AdmitReceiptView", _receipt_stage(d["admit"], AdmitReceipt.from_dict)),
        )


@dataclass(frozen=True)
class InspectPage(Generic[_Value]):
    rows: list[_Value]
    total: int
    next: str | None

    @classmethod
    def from_dict(cls, d: dict[str, Any], read: Callable[[Any], _Value]) -> InspectPage[_Value]:
        rows = d["rows"]
        total = _uint(d["total"], 32, "inspect total")
        next_cursor = d.get("next")
        if (
            set(d) - {"rows", "total", "next"}
            or not isinstance(rows, list)
            or len(rows) > min(total, 64)
            or (not rows and total)
            or ("next" in d and (
                len(rows) == total or not isinstance(next_cursor, str)
                or re.fullmatch(r"[A-Za-z0-9_-]+", next_cursor) is None
            ))
        ):
            raise ValueError("invalid HTTP inspect page")
        return cls([read(row) for row in rows], total, next_cursor)


@dataclass(frozen=True)
class InspectDetectReceipt:
    findings: InspectPage[DetectedSpan]

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> InspectDetectReceipt:
        return cls(InspectPage.from_dict(d["findings"], DetectedSpan.from_dict))


@dataclass(frozen=True)
class InspectComposeReceipt:
    used: InspectPage[int]
    unused: InspectPage[int]
    outcomes: InspectPage[ComposeReceiptRow]

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> InspectComposeReceipt:
        return cls(
            used=InspectPage.from_dict(d["used"], lambda id_: _uint(id_, 32, "finding id")),
            unused=InspectPage.from_dict(d["unused"], lambda id_: _uint(id_, 32, "finding id")),
            outcomes=InspectPage.from_dict(d["outcomes"], ComposeReceiptRow.from_dict),
        )


@dataclass(frozen=True)
class InspectAdmitReceipt:
    outcomes: InspectPage[AdmitReceiptRow]
    downgrades: InspectPage[SlotDowngrade]
    diagnostics: InspectPage[AdmissionDiagnostic]

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> InspectAdmitReceipt:
        return cls(
            outcomes=InspectPage.from_dict(d["outcomes"], AdmitReceiptRow.from_dict),
            downgrades=InspectPage.from_dict(d["downgrades"], lambda row: SlotDowngrade(**row)),
            diagnostics=InspectPage.from_dict(d["diagnostics"], AdmissionDiagnostic.from_dict),
        )


class InspectDetectStageCompleted(TypedDict):
    completed: InspectDetectReceipt


class InspectComposeStageCompleted(TypedDict):
    completed: InspectComposeReceipt


class InspectAdmitStageCompleted(TypedDict):
    completed: InspectAdmitReceipt


InspectDetectReceiptView = Literal["not_run"] | ExtractionStageFailed | InspectDetectStageCompleted
InspectComposeReceiptView = Literal["not_run"] | ExtractionStageFailed | InspectComposeStageCompleted
InspectAdmitReceiptView = Literal["not_run"] | AdmitStageFailed | InspectAdmitStageCompleted


@dataclass(frozen=True)
class InspectReceiptView:
    schema_generation_id: bytes
    detect: InspectDetectReceiptView
    compose: InspectComposeReceiptView
    admit: InspectAdmitReceiptView

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> InspectReceiptView:
        return cls(
            schema_generation_id=_schema_generation_id(d["schema_generation_id"]),
            detect=cast("InspectDetectReceiptView", _receipt_stage(d["detect"], InspectDetectReceipt.from_dict)),
            compose=cast(
                "InspectComposeReceiptView", _receipt_stage(d["compose"], InspectComposeReceipt.from_dict)
            ),
            admit=cast("InspectAdmitReceiptView", _receipt_stage(d["admit"], InspectAdmitReceipt.from_dict)),
        )


@dataclass(frozen=True)
class AssertionInspectView:
    assertions: InspectPage[AssertionInspectRow]
    receipt: InspectReceiptView | None

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> AssertionInspectView:
        return cls(
            assertions=InspectPage.from_dict(d["assertions"], AssertionInspectRow.from_dict),
            receipt=_optional(d, "receipt", InspectReceiptView.from_dict),
        )


@dataclass
class StageRecord:
    memory_id: str
    kind: MemoryKind
    salience: float
    ingested_at: int
    created_at: CreatedAt | None
    vector_dim: int
    text_len: int
    lsn: int

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> StageRecord:
        return cls(
            memory_id=d["memory_id"],
            kind=decode(MemoryKind, d["kind"]),
            salience=d["salience"],
            ingested_at=_decimal_uint(d["ingested_at"], "ingested_at"),
            created_at=_optional(d, "created_at", CreatedAt.from_dict),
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
    polarity: Polarity | None
    modality: Modality | None

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> StageGraphEdge:
        polarity, modality = _graph_qualifiers(d)
        return cls(
            source=d["source"],
            target=d["target"],
            predicate=d["predicate"],
            kind=d["kind"],
            confidence=d["confidence"],
            event_at_unix_nanos=d.get("event_at_unix_nanos"),
            polarity=polarity,
            modality=modality,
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
    receipt: DerivationReceiptView | None = None

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> StageArtifact:
        record = d.get("record")
        graph = d.get("graph")
        return cls(
            vector=list(d.get("vector", [])),
            record=StageRecord.from_dict(record) if record is not None else None,
            keyword_fields=[StageKeywordField.from_dict(k) for k in d.get("keyword_fields", [])],
            graph=StageGraph.from_dict(graph) if graph is not None else None,
            receipt=_optional(d, "receipt", DerivationReceiptView.from_dict),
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
    source_context: SourceContext | None = None
    assertion_inspect: AssertionInspectView | None = None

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
            source_context=_optional(d, "source_context", SourceContext.from_dict),
            assertion_inspect=_optional(d, "assertion_inspect", AssertionInspectView.from_dict),
        )


# --- schema ----------------------------------------------------------------


@dataclass
class SchemaError:
    """A schema diagnostic carrying the server's issue code and source location."""

    code: str
    message: str
    line: int
    column: int
    length: int
    severity: SchemaSeverity

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> SchemaError:
        return cls(
            code=d["code"],
            message=d["message"],
            line=d["line"],
            column=d["column"],
            length=d["length"],
            severity=decode(SchemaSeverity, d["severity"]),
        )


@dataclass
class Schema(HttpMetadata):
    namespace: str
    schema_version: int
    schema_document: str
    uploaded_at_unix_nanos: int

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> Schema:
        return cls(
            **result_metadata(d),
            namespace=d["namespace"],
            schema_version=d["schema_version"],
            schema_document=d["schema_document"],
            uploaded_at_unix_nanos=d["uploaded_at_unix_nanos"],
        )


@dataclass
class SchemaUpload(HttpMetadata):
    namespace: str
    schema_version: int
    validation_errors: list[SchemaError]

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> SchemaUpload:
        return cls(
            **result_metadata(d),
            namespace=d["namespace"],
            schema_version=d["schema_version"],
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
    #: The id the deployment names the space by, as ``Whoami.space_id``.
    space_id: str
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
            space_id=d["space_id"],
            created=d["created"],
            created_at_unix_nanos=d["created_at_unix_nanos"],
            last_active_unix_nanos=d["last_active_unix_nanos"],
            memory_count=d["memory_count"],
            session_count=d["session_count"],
        )


@dataclass
class SpaceSummary:
    #: The id the deployment names the space by, as ``Whoami.space_id``.
    space_id: str
    created_at_unix_nanos: int
    last_active_unix_nanos: int
    memory_count: int
    session_count: int

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> SpaceSummary:
        return cls(
            space_id=d["space_id"],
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

    reason: UnknownReason


#: A figure the engine reports exactly, or says it cannot report now. On the
#: wire: ``{"state": "exact", "value": ...}`` or
#: ``{"state": "unknown", "reason": ...}``.
Known = Union[KnownExact[T], KnownUnknown]


def _known(d: dict[str, Any], value: Callable[[dict[str, Any]], T]) -> Known[T]:
    state = d["state"]
    if state == "exact":
        return KnownExact(value(d["value"]))
    if state == "unknown":
        return KnownUnknown(decode(UnknownReason, d["reason"]))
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


def _decimal_uint(value: object, field_name: str) -> int:
    if not isinstance(value, str) or not value.isascii() or not value.isdecimal():
        raise ValueError(f"{field_name} must be an unsigned decimal string")
    if len(value) > 20 or (number := int(value)) >= 1 << 64:
        raise ValueError(f"{field_name} exceeds its unsigned 64-bit range")
    return number


def _enum_code(value: object) -> int:
    if type(value) is not int:
        raise ValueError("lifecycle enum code must be an integer")
    return value


def _member(value: object) -> int:
    if type(value) is not int or not 0 <= value < 1 << 32:
        raise ValueError("member must be an unsigned 32-bit integer")
    return value


@dataclass(frozen=True)
class SpaceStatusFailure:
    """An accepted write that blocks settlement until repaired."""

    write_lsn: int
    member: int
    stage: LifecycleStage
    cause: LifecycleFailureCause

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> SpaceStatusFailure:
        return cls(
            write_lsn=_decimal_uint(d["write_lsn"], "write_lsn"),
            member=_member(d["member"]),
            stage=LifecycleStage(_enum_code(d["stage"])),
            cause=LifecycleFailureCause(_enum_code(d["cause"])),
        )


class SchemaRederivationState(str, Enum):
    IDLE = "idle"
    RUNNING = "running"
    COMPLETE = "complete"
    FAILED = "failed"


@dataclass(frozen=True)
class SchemaRederivationStatus:
    """Progress for the active schema generation of this space."""

    schema_generation_id: bytes
    state: SchemaRederivationState
    scan_complete: bool
    examined: int
    replaced: int
    skipped: int
    pending: int
    failed: int

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> SchemaRederivationStatus:
        scan_complete = d["scan_complete"]
        if type(scan_complete) is not bool:
            raise ValueError("scan_complete must be a boolean")
        return cls(
            schema_generation_id=_schema_generation_id(d["schema_generation_id"]),
            state=SchemaRederivationState(d["state"]),
            scan_complete=scan_complete,
            examined=_decimal_uint(d["examined"], "examined"),
            replaced=_decimal_uint(d["replaced"], "replaced"),
            skipped=_decimal_uint(d["skipped"], "skipped"),
            pending=_decimal_uint(d["pending"], "pending"),
            failed=_decimal_uint(d["failed"], "failed"),
        )


@dataclass
class SpaceStatus(HttpMetadata):
    """Settlement snapshot for the addressed space."""

    accepted_write_lsn: int
    settled_through_lsn: int
    settled: bool
    extraction_pending: int
    entity_resolution_pending: int
    statement_indexing_pending: int
    lexical_publication_pending: int
    statement_vectors_queued: int
    statement_vectors_in_flight: int
    auto_edges_pending: int
    temporal_edges_pending: int
    failed_writes: int
    first_failure: SpaceStatusFailure | None
    latest_failure: SpaceStatusFailure | None
    schema_rederivation: SchemaRederivationStatus

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> SpaceStatus:
        settled = d["settled"]
        if type(settled) is not bool:
            raise ValueError("settled must be a boolean")
        first = d["first_failure"]
        latest = d["latest_failure"]
        return cls(
            **result_metadata(d),
            accepted_write_lsn=_decimal_uint(d["accepted_write_lsn"], "accepted_write_lsn"),
            settled_through_lsn=_decimal_uint(d["settled_through_lsn"], "settled_through_lsn"),
            settled=settled,
            extraction_pending=_decimal_uint(d["extraction_pending"], "extraction_pending"),
            entity_resolution_pending=_decimal_uint(
                d["entity_resolution_pending"], "entity_resolution_pending"
            ),
            statement_indexing_pending=_decimal_uint(
                d["statement_indexing_pending"], "statement_indexing_pending"
            ),
            lexical_publication_pending=_decimal_uint(
                d["lexical_publication_pending"], "lexical_publication_pending"
            ),
            statement_vectors_queued=_decimal_uint(
                d["statement_vectors_queued"], "statement_vectors_queued"
            ),
            statement_vectors_in_flight=_decimal_uint(
                d["statement_vectors_in_flight"], "statement_vectors_in_flight"
            ),
            auto_edges_pending=_decimal_uint(d["auto_edges_pending"], "auto_edges_pending"),
            temporal_edges_pending=_decimal_uint(
                d["temporal_edges_pending"], "temporal_edges_pending"
            ),
            failed_writes=_decimal_uint(d["failed_writes"], "failed_writes"),
            first_failure=None if first is None else SpaceStatusFailure.from_dict(first),
            latest_failure=None if latest is None else SpaceStatusFailure.from_dict(latest),
            schema_rederivation=SchemaRederivationStatus.from_dict(d["schema_rederivation"]),
        )


@dataclass
class SpaceErased(HttpMetadata):
    #: The id the deployment names the space by, as ``Whoami.space_id``.
    space_id: str
    #: ``False`` when there was no registry row — already erased, or never
    #: written to.
    existed: bool
    memories_forgotten: int

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> SpaceErased:
        return cls(
            **result_metadata(d),
            space_id=d["space_id"],
            existed=d["existed"],
            memories_forgotten=d["memories_forgotten"],
        )


# --- session lifecycle -----------------------------------------------------


@dataclass
class SessionProvision(HttpMetadata):
    #: The id the deployment names the space by, as ``Whoami.space_id``.
    space_id: str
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
    sessions: list[SessionSummary]

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> ListSessionsResult:
        return cls(
            **result_metadata(d),
            space_id=d["space_id"],
            sessions=[SessionSummary.from_dict(s) for s in d.get("sessions", [])],
        )


@dataclass
class SessionErased(HttpMetadata):
    #: The id the deployment names the space by, as ``Whoami.space_id``.
    space_id: str
    session_id: int
    existed: bool
    memories_forgotten: int

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> SessionErased:
        return cls(
            **result_metadata(d),
            space_id=d["space_id"],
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
    has_source_text: bool

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> SchemaVersion:
        return cls(
            schema_version=d["schema_version"],
            uploaded_at_unix_nanos=d["uploaded_at_unix_nanos"],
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
    kind: ExtractorKind
    schema_version: int
    created_at_unix_nanos: int

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> Extractor:
        return cls(
            extractor_id=d["extractor_id"],
            namespace=d["namespace"],
            name=d["name"],
            kind=decode(ExtractorKind, d["kind"]),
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
    target_kind: SchemaDropTarget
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
            target_kind=decode(SchemaDropTarget, d["target_kind"]),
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
    #: Registration time, unix nanoseconds.
    created_at_unix_nanos: int

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> LlmCredential:
        return cls(
            **result_metadata(d),
            provider=d["provider"],
            model=d["model"],
            base_url=d["base_url"],
            fingerprint=d["fingerprint"],
            created_at_unix_nanos=d["created_at_unix_nanos"],
        )


@dataclass
class LlmProviderDefaults:
    """Resolved deployment model names for provider registration."""

    openai: str
    anthropic: str

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> LlmProviderDefaults:
        return cls(openai=d["openai"], anthropic=d["anthropic"])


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
    #: Registration time, unix nanoseconds.
    created_at_unix_nanos: int

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> PutLlmCredentialResult:
        return cls(
            **result_metadata(d),
            provider=d["provider"],
            model=d["model"],
            base_url=d["base_url"],
            fingerprint=d["fingerprint"],
            created_at_unix_nanos=d["created_at_unix_nanos"],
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
    kind: MemoryKind
    salience: float
    timestamp_unix_nanos: int
    #: The write LSN for this business event.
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
            kind=decode(MemoryKind, d["kind"]),
            salience=d["salience"],
            timestamp_unix_nanos=d["timestamp_unix_nanos"],
            lsn=d["lsn"],
            graph=d.get("graph"),
            edge=d.get("edge"),
            stage_kind=d.get("stage_kind"),
            stage_outcome=d.get("stage_outcome"),
            stage=d.get("stage"),
        )


class LifecycleStateKind(str, Enum):
    ACCEPTED = "accepted"
    REPAIR_STARTED = "repair_started"
    QUEUED = "queued"
    STARTED = "started"
    RETRYING = "retrying"
    COMPLETED = "completed"
    REPLACED = "replaced"
    FAILED = "failed"
    SETTLED = "settled"


@dataclass(frozen=True)
class LifecycleObligation:
    stage: LifecycleStage
    item: str
    token: int

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> LifecycleObligation:
        item = d["item"]
        if not isinstance(item, str) or not item:
            raise ValueError("invalid lifecycle obligation item")
        return cls(LifecycleStage(_enum_code(d["stage"])), item, _decimal_uint(d["token"], "token"))


@dataclass(frozen=True)
class LifecycleState:
    state: LifecycleStateKind
    obligation: LifecycleObligation | None = None
    count: int | None = None
    replacement: LifecycleObligation | None = None
    stage: LifecycleStage | None = None
    cause: LifecycleFailureCause | None = None

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> LifecycleState:
        state = LifecycleStateKind(d["state"])
        if state in (
            LifecycleStateKind.ACCEPTED,
            LifecycleStateKind.REPAIR_STARTED,
            LifecycleStateKind.SETTLED,
        ):
            return cls(state)
        if state is LifecycleStateKind.FAILED:
            return cls(
                state,
                stage=LifecycleStage(_enum_code(d["stage"])),
                cause=LifecycleFailureCause(_enum_code(d["cause"])),
            )
        obligation = LifecycleObligation.from_dict(d["obligation"])
        if state is LifecycleStateKind.COMPLETED:
            return cls(state, obligation, count=_decimal_uint(d["count"], "count"))
        if state is LifecycleStateKind.REPLACED:
            return cls(
                state, obligation, replacement=LifecycleObligation.from_dict(d["replacement"])
            )
        return cls(state, obligation)


@dataclass(frozen=True)
class LifecycleEvent:
    cursor: str
    position: int
    write_lsn: int
    member: int
    attempt: int
    state: LifecycleState

    @classmethod
    def from_dict(cls, d: dict[str, Any], cursor: str) -> LifecycleEvent:
        return cls(
            cursor,
            _decimal_uint(d["position"], "position"),
            _decimal_uint(d["write_lsn"], "write_lsn"),
            _member(d["member"]),
            _decimal_uint(d["attempt"], "attempt"),
            LifecycleState.from_dict(d["state"]),
        )


@dataclass(frozen=True)
class LaggedEvent:
    cursor: str
    first_missed: int
    last_missed: int

    @classmethod
    def from_dict(cls, d: dict[str, Any], cursor: str) -> LaggedEvent:
        first = _decimal_uint(d["first_missed"], "first_missed")
        last = _decimal_uint(d["last_missed"], "last_missed")
        if not 0 < first <= last:
            raise ValueError("invalid missed subscription positions")
        return cls(cursor, first, last)


@dataclass
class SubscriptionClosed:
    """The terminal item on a feed, with its last delivered cursor."""

    final_cursor: str | None
    reason: str

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> SubscriptionClosed:
        cursor = d["final_cursor"]
        reason = d["reason"]
        if cursor is not None and (not isinstance(cursor, str) or not cursor):
            raise ValueError("invalid final subscription cursor")
        if reason not in ("unsubscribed", "ended", "error"):
            raise ValueError("invalid subscription close reason")
        return cls(final_cursor=cursor, reason=reason)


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


# --- traces ----------------------------------------------------------------
#
# The read- and write-pipeline traces as the edge reports them: every
# enumeration a name, every id a string (decimal memory ids, UUIDs for
# entities, statements and relations), and no Brain-internal space id.


@dataclass
class TraceItem:
    """An item a trace names: what it is, and its id."""

    kind: TraceItemKind
    id: str

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> TraceItem:
        return cls(kind=decode(TraceItemKind, d["kind"]), id=d["id"])


@dataclass
class RecallTraceCandidate:
    kind: TraceItemKind
    id: str
    text: str
    score: float

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> RecallTraceCandidate:
        return cls(
            kind=decode(TraceItemKind, d["kind"]),
            id=d["id"],
            text=d["text"],
            score=d["score"],
        )


@dataclass
class RecallTraceRetriever:
    """One retriever lane: how it ran and every candidate it considered."""

    name: RetrieverName
    status: RetrieverStatus
    status_detail: str
    latency_ms: float
    candidate_count: int
    candidates: list[RecallTraceCandidate]

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> RecallTraceRetriever:
        return cls(
            name=decode(RetrieverName, d["name"]),
            status=decode(RetrieverStatus, d["status"]),
            status_detail=d["status_detail"],
            latency_ms=d["latency_ms"],
            candidate_count=d["candidate_count"],
            candidates=[RecallTraceCandidate.from_dict(c) for c in d.get("candidates", [])],
        )


@dataclass
class RecallTraceSpaceTip:
    frames: int
    rows: int

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> RecallTraceSpaceTip:
        return cls(frames=d["frames"], rows=d["rows"])


@dataclass
class RecallTraceSpaceRead:
    """One space the recall read."""

    #: The id the deployment names the space by; ``None`` for a space with no
    #: name the edge can report.
    space_id: Optional[str]
    tip: Optional[RecallTraceSpaceTip]
    coverage: Coverage
    strategy: ReadStrategy
    frames_opened: Optional[int]
    rows_scored: Optional[int]
    rows_dropped_dead: Optional[int]
    hits: int
    latency_micros: int

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> RecallTraceSpaceRead:
        tip = d.get("tip")
        return cls(
            space_id=d.get("space_id"),
            tip=None if tip is None else RecallTraceSpaceTip.from_dict(tip),
            coverage=decode(Coverage, d["coverage"]),
            strategy=decode(ReadStrategy, d["strategy"]),
            frames_opened=d.get("frames_opened"),
            rows_scored=d.get("rows_scored"),
            rows_dropped_dead=d.get("rows_dropped_dead"),
            hits=d["hits"],
            latency_micros=d["latency_micros"],
        )


@dataclass
class RecallTraceFilterChain:
    """Candidate counts after each filter, and what each one dropped."""

    before: int
    after_type: int
    after_temporal: int
    after_confidence: int
    after_tombstone: int
    after_supersession: int
    after_as_of: int
    after_limit: int
    dropped_by_type: list[str]
    dropped_by_temporal: list[str]
    dropped_by_confidence: list[str]
    dropped_by_tombstone: list[str]
    dropped_by_supersession: list[TraceItem]
    dropped_by_as_of: list[TraceItem]
    dropped_by_limit: list[TraceItem]

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> RecallTraceFilterChain:
        def items(key: str) -> list[TraceItem]:
            return [TraceItem.from_dict(i) for i in d.get(key, [])]

        return cls(
            before=d["before"],
            after_type=d["after_type"],
            after_temporal=d["after_temporal"],
            after_confidence=d["after_confidence"],
            after_tombstone=d["after_tombstone"],
            after_supersession=d["after_supersession"],
            after_as_of=d["after_as_of"],
            after_limit=d["after_limit"],
            dropped_by_type=list(d.get("dropped_by_type", [])),
            dropped_by_temporal=list(d.get("dropped_by_temporal", [])),
            dropped_by_confidence=list(d.get("dropped_by_confidence", [])),
            dropped_by_tombstone=list(d.get("dropped_by_tombstone", [])),
            dropped_by_supersession=items("dropped_by_supersession"),
            dropped_by_as_of=items("dropped_by_as_of"),
            dropped_by_limit=items("dropped_by_limit"),
        )


@dataclass
class RecallTraceRerank:
    applied: bool
    candidates: int
    latency_ms: float
    before_order: list[str]
    after_order: list[str]

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> RecallTraceRerank:
        return cls(
            applied=d["applied"],
            candidates=d["candidates"],
            latency_ms=d["latency_ms"],
            before_order=list(d.get("before_order", [])),
            after_order=list(d.get("after_order", [])),
        )


@dataclass
class LaneScore:
    retriever: RetrieverName
    score: float

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> LaneScore:
        return cls(retriever=decode(RetrieverName, d["retriever"]), score=d["score"])


@dataclass
class RecallTraceFusionItem:
    memory_id: str
    rrf_score: float
    lane_scores: list[LaneScore]

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> RecallTraceFusionItem:
        return cls(
            memory_id=d["memory_id"],
            rrf_score=d["rrf_score"],
            lane_scores=[LaneScore.from_dict(s) for s in d.get("lane_scores", [])],
        )


@dataclass
class RecallTraceFusion:
    items: list[RecallTraceFusionItem]

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> RecallTraceFusion:
        return cls(items=[RecallTraceFusionItem.from_dict(i) for i in d.get("items", [])])


@dataclass
class RecallTraceStatementSource:
    memory_id: str
    statement_id: str
    fused_rank: int
    fused_score: float

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> RecallTraceStatementSource:
        return cls(
            memory_id=d["memory_id"],
            statement_id=d["statement_id"],
            fused_rank=d["fused_rank"],
            fused_score=d["fused_score"],
        )


@dataclass
class RecallTraceProjectorDrop:
    item: TraceItem
    cause: ProjectorDropCause

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> RecallTraceProjectorDrop:
        return cls(
            item=TraceItem.from_dict(d["item"]),
            cause=decode(ProjectorDropCause, d["cause"]),
        )


@dataclass
class RecallTraceAssembly:
    """What happened between the fused order and the rows handed to resolution."""

    graph_only: list[str]
    statement_sourced: list[RecallTraceStatementSource]
    projector_dropped: list[RecallTraceProjectorDrop]
    order_into_resolution: list[str]

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> RecallTraceAssembly:
        return cls(
            graph_only=list(d.get("graph_only", [])),
            statement_sourced=[
                RecallTraceStatementSource.from_dict(s) for s in d.get("statement_sourced", [])
            ],
            projector_dropped=[
                RecallTraceProjectorDrop.from_dict(p) for p in d.get("projector_dropped", [])
            ],
            order_into_resolution=list(d.get("order_into_resolution", [])),
        )


@dataclass
class RecallTraceGap:
    item: TraceItem
    reason: Optional[DropReason]

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> RecallTraceGap:
        reason = d.get("reason")
        return cls(
            item=TraceItem.from_dict(d["item"]),
            reason=None if reason is None else decode(DropReason, reason),
        )


@dataclass
class RecallTraceResolution:
    outcome: ResolutionOutcome
    gaps: list[RecallTraceGap]

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> RecallTraceResolution:
        return cls(
            outcome=decode(ResolutionOutcome, d["outcome"]),
            gaps=[RecallTraceGap.from_dict(g) for g in d.get("gaps", [])],
        )


@dataclass
class RecallTraceEmbed:
    cue_latency_ms: float
    query_latency_ms: float
    #: The query vector is the cue vector, so the query side embedded nothing.
    query_reused_cue: bool
    #: The query embed was still open at the deployment's hedge delay and sent
    #: its one duplicate request; ``query_latency_ms`` covers both.
    query_hedge_fired: bool
    #: The query vector came from the hedge rather than the first request.
    query_hedge_won: bool

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> RecallTraceEmbed:
        return cls(
            cue_latency_ms=d["cue_latency_ms"],
            query_latency_ms=d["query_latency_ms"],
            query_reused_cue=d["query_reused_cue"],
            query_hedge_fired=d.get("query_hedge_fired", False),
            query_hedge_won=d.get("query_hedge_won", False),
        )


@dataclass
class RecallTraceScorerPromotion:
    scorer: str
    memory_ids: list[str]


@dataclass
class RecallTraceScore:
    memory_id: str
    before_weight: float
    after_weight: Optional[float]
    rank_before_diversity: Optional[int]
    rank_after_diversity: Optional[int]


@dataclass
class RecallTraceDiagnostics:
    lexical_terms: list[str]
    scorer_promotions: list[RecallTraceScorerPromotion]
    scores: list[RecallTraceScore]
    graph_seed_ids: list[str]
    graph_peer_ids: list[str]
    graph_truncations: int

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> RecallTraceDiagnostics:
        return cls(
            lexical_terms=list(data["lexical_terms"]),
            scorer_promotions=[
                RecallTraceScorerPromotion(**item) for item in data["scorer_promotions"]
            ],
            scores=[RecallTraceScore(**item) for item in data["scores"]],
            graph_seed_ids=list(data["graph_seed_ids"]),
            graph_peer_ids=list(data["graph_peer_ids"]),
            graph_truncations=data["graph_truncations"],
        )


@dataclass
class RecallTraceOccurrence:
    seeds: int
    admissions: int
    visited: int
    cap: Optional[str]

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> RecallTraceOccurrence:
        return cls(data["seeds"], data["admissions"], data["visited"], data["cap"])


@dataclass
class RecallTrace:
    """Brain's read-pipeline trace for one recall."""

    retrievers: list[RecallTraceRetriever]
    space_reads: list[RecallTraceSpaceRead]
    filter_chain: RecallTraceFilterChain
    rerank: Optional[RecallTraceRerank]
    total_latency_ms: float
    fusion: Optional[RecallTraceFusion]
    assembly: RecallTraceAssembly
    resolution: RecallTraceResolution
    embed: RecallTraceEmbed
    diagnostics: RecallTraceDiagnostics
    occurrence: RecallTraceOccurrence

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> RecallTrace:
        rerank = d.get("rerank")
        fusion = d.get("fusion")
        return cls(
            retrievers=[RecallTraceRetriever.from_dict(r) for r in d.get("retrievers", [])],
            space_reads=[RecallTraceSpaceRead.from_dict(r) for r in d.get("space_reads", [])],
            filter_chain=RecallTraceFilterChain.from_dict(d["filter_chain"]),
            rerank=None if rerank is None else RecallTraceRerank.from_dict(rerank),
            total_latency_ms=d["total_latency_ms"],
            fusion=None if fusion is None else RecallTraceFusion.from_dict(fusion),
            assembly=RecallTraceAssembly.from_dict(d["assembly"]),
            resolution=RecallTraceResolution.from_dict(d["resolution"]),
            embed=RecallTraceEmbed.from_dict(d["embed"]),
            occurrence=RecallTraceOccurrence.from_dict(d["occurrence"]),
            diagnostics=RecallTraceDiagnostics.from_dict(d["diagnostics"]),
        )


@dataclass
class EncodeTraceStage:
    name: str
    status: TraceStatus
    latency_us: int
    detail: str
    artifact: Optional[StageArtifact] = None

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> EncodeTraceStage:
        artifact = d.get("artifact")
        return cls(
            name=d["name"],
            status=decode(TraceStatus, d["status"]),
            latency_us=d["latency_us"],
            detail=d["detail"],
            artifact=None if artifact is None else StageArtifact.from_dict(artifact),
        )


@dataclass
class EncodeTraceEntity:
    id: str
    name: Optional[str]
    type_qname: str

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> EncodeTraceEntity:
        return cls(id=d["id"], name=d.get("name"), type_qname=d["type_qname"])


@dataclass
class EncodeTraceStatement:
    id: str
    subject_name: Optional[str]
    predicate: str
    object_name: Optional[str]
    confidence: float
    event_at_unix_nanos: Optional[int] = None

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> EncodeTraceStatement:
        return cls(
            id=d["id"],
            subject_name=d.get("subject_name"),
            predicate=d["predicate"],
            object_name=d.get("object_name"),
            confidence=d["confidence"],
            event_at_unix_nanos=d.get("event_at_unix_nanos"),
        )


@dataclass
class EncodeTraceRelation:
    source_name: Optional[str]
    predicate: str
    target_name: Optional[str]
    polarity: Polarity
    modality: Modality

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> EncodeTraceRelation:
        return cls(
            source_name=d.get("source_name"),
            predicate=d["predicate"],
            target_name=d.get("target_name"),
            polarity=Polarity(d["polarity"]),
            modality=Modality(d["modality"]),
        )


@dataclass
class EncodeTraceIndex:
    name: str
    status: TraceStatus

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> EncodeTraceIndex:
        return cls(name=d["name"], status=decode(TraceStatus, d["status"]))


@dataclass
class EncodeTraceDedup:
    was_deduplicated: bool
    matched_memory_id: Optional[str]

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> EncodeTraceDedup:
        return cls(
            was_deduplicated=d["was_deduplicated"],
            matched_memory_id=d.get("matched_memory_id"),
        )


@dataclass
class EncodeTraceArtifacts:
    entities: list[EncodeTraceEntity]
    statements: list[EncodeTraceStatement]
    relations: list[EncodeTraceRelation]
    indexes: list[EncodeTraceIndex]
    dedup: EncodeTraceDedup

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> EncodeTraceArtifacts:
        return cls(
            entities=[EncodeTraceEntity.from_dict(e) for e in d.get("entities", [])],
            statements=[EncodeTraceStatement.from_dict(s) for s in d.get("statements", [])],
            relations=[EncodeTraceRelation.from_dict(r) for r in d.get("relations", [])],
            indexes=[EncodeTraceIndex.from_dict(i) for i in d.get("indexes", [])],
            dedup=EncodeTraceDedup.from_dict(d["dedup"]),
        )


@dataclass
class EncodeTrace:
    """Brain's derivation trace for one write, returned when ``wait="derived"``."""

    stages: list[EncodeTraceStage]
    artifacts: EncodeTraceArtifacts
    total_latency_us: int

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> EncodeTrace:
        return cls(
            stages=[EncodeTraceStage.from_dict(s) for s in d.get("stages", [])],
            artifacts=EncodeTraceArtifacts.from_dict(d["artifacts"]),
            total_latency_us=d["total_latency_us"],
        )
