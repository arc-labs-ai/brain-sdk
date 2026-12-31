"""The Brain HTTP contract — request and response types for :class:`BrainHttpClient`.

Field names are the JSON wire names (snake_case), identical across the Rust,
Python, and TypeScript SDKs. Each type parses from the edge's JSON via
``from_dict``.
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from enum import Enum
from sys import float_info
from typing import Any, Generic, Literal, Optional, TypedDict, TypeVar, Union, cast, get_args

from brain_db_sdk._assertion_receipt import (
    AdmissionDiagnosticKind,
    ComposeReason,
    ComposeRefusal,
    FactFieldPath,
    OpenedRoleView,
    decode_compose_refusal,
    decode_diagnostic_path,
    decode_opened_role,
)
from brain_db_sdk.wire.types import (
    MAX_PARTICIPANTS,
    AgentKindWire,
    AmbiguousTraceSlot,
    AssertionProperty,
    ExtractionMode,
    GenericRelationSlot,
    LifecycleFailureCause,
    LifecycleStage,
    QuantityBound,
    RecallTraceAdmission,
    RecallTraceClause,
    RecallTraceCoverageDecision,
    RecallTraceHydrationOutcome,
    RecallTraceLane,
    RecallTraceLaneBudget,
    RecallTraceSlotResolution,
    ReferenceBasis,
    ResolvedTraceSlot,
    SourceKindWire,
    TraceDocumentKind,
    TraceReadBackend,
    TraceSpan,
    TraceTimeBounds,
    UnknownTraceSlot,
)

from .metadata import HttpMetadata, result_metadata
from .names import (
    AssertionAnchorRelation,
    AssertionTimeAxis,
    ClaimState,
    Coverage,
    DeclaredAgent,
    DropReason,
    EdgeEndKind,
    EdgeEventKind,
    EdgeKind,
    EdgeOrigin,
    EmptyReason,
    ExtractorKind,
    IdentityRule,
    IvfCacheTemperature,
    MemoryKind,
    PremiseContradiction,
    PremiseExtraction,
    PremiseState,
    PremiseUnknownReason,
    ProjectorDropCause,
    ReadStrategy,
    RecallCheckedStop,
    RecallClaimCurrency,
    RecallClaimKind,
    RecallDegraded,
    RecallMemberRole,
    RecallPathDirection,
    RecallPathStop,
    RecallPropertyCardinality,
    RecallSetReadingKind,
    RecallSetTruncation,
    RecallTraceEvidencePart,
    ReferenceLabel,
    Relevance,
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
    VectorPath,
    VectorRegime,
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


def _attachments(d: dict[str, Any]) -> tuple[SourceAttachment, ...]:
    return tuple(SourceAttachment(**item) for item in d.get("attachments", ()))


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
    #: What kind of content the memory is.
    source_kind: SourceKindWire | None = None
    #: What kind of agent ``creator`` is.
    creator_kind: AgentKindWire | None = None
    #: Everyone taking part in the content, at most ``MAX_PARTICIPANTS``. With
    #: no primary ``audience`` member, the single participant other than the
    #: speaker is the addressee.
    participants: tuple[str, ...] = ()
    #: A group the content addresses as its reader, such as ``"employees"``.
    audience_group: str | None = None
    #: The principal an agent creator acts for.
    on_behalf_of: str | None = None
    #: The organization the creator speaks for.
    organization: str | None = None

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
            source_kind=self.source_kind,
            creator_kind=self.creator_kind,
            participants=list(self.participants) or None,
            audience_group=self.audience_group,
            on_behalf_of=self.on_behalf_of,
            organization=self.organization,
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
            "source_kind",
            "creator_kind",
            "participants",
            "audience_group",
            "on_behalf_of",
            "organization",
        }
        if unknown:
            raise ValueError(f"unknown source context fields: {', '.join(sorted(unknown))}")
        participants = tuple(d.get("participants", ()))
        if len(participants) > MAX_PARTICIPANTS:
            raise ValueError(f"expected at most {MAX_PARTICIPANTS} participants")
        source_kind = d.get("source_kind")
        if source_kind is not None and source_kind not in get_args(SourceKindWire):
            raise ValueError(f"unknown source kind: {source_kind!r}")
        creator_kind = d.get("creator_kind")
        if creator_kind is not None and creator_kind not in get_args(AgentKindWire):
            raise ValueError(f"unknown creator kind: {creator_kind!r}")
        return cls(
            created_at=_optional(d, "created_at", CreatedAt.from_dict),
            creator=d.get("creator"),
            submitter=d.get("submitter"),
            audience=tuple(AudienceMember(**item) for item in d.get("audience", ())),
            source=_optional(d, "source", lambda item: Source(**item)),
            attachments=_attachments(d),
            lang=d.get("lang"),
            region=d.get("region"),
            segments=tuple(SourceSegment.from_dict(item) for item in d.get("segments", ())),
            source_kind=source_kind,
            creator_kind=creator_kind,
            participants=participants,
            audience_group=d.get("audience_group"),
            on_behalf_of=d.get("on_behalf_of"),
            organization=d.get("organization"),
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
    #: The source asks whether the proposition holds and states nothing about it.
    ASKED = "asked"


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
    relation: AssertionAnchorRelation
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
    #: ``None`` for a sessionless memory.
    session_id: Optional[int]
    edges_out_count: int
    #: Fingerprint of the embedding model that embedded the text, lowercase hex.
    embedding_model_fp: str
    #: Derivation stages still to run for this memory.
    pending_stages: list[StageKind]
    #: Whether the space had an active schema for extraction at write time.
    has_active_schema: bool
    #: Memories of the space still queued for embedding and extraction when the
    #: write was acknowledged.
    processing_lag: int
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
            lsn=_decimal_uint(d.get("lsn"), "lsn"),
            space_id=d["space_id"],
            session_id=_optional_decimal_uint(d.get("session_id"), "session_id"),
            edges_out_count=d["edges_out_count"],
            embedding_model_fp=d["embedding_model_fp"],
            pending_stages=[decode(StageKind, k) for k in d["pending_stages"]],
            has_active_schema=d["has_active_schema"],
            processing_lag=_status_count(d["processing_lag"], "processing_lag"),
            trace=None if trace is None else EncodeTrace.from_dict(trace),
        )


class MemoryReextractOutcome(str, Enum):
    QUEUED = "queued"
    ALREADY_EXTRACTED = "already_extracted"


@dataclass
class MemoryReextractResult(HttpMetadata):
    memory_id: str
    outcome: MemoryReextractOutcome
    write_lsn: int

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> MemoryReextractResult:
        return cls(
            **result_metadata(d),
            memory_id=d["memory_id"],
            outcome=MemoryReextractOutcome(d["outcome"]),
            write_lsn=_decimal_uint(d["write_lsn"], "write_lsn"),
        )


class MemoryRestoreOutcome(str, Enum):
    RESTORED = "restored"
    ALREADY_ACTIVE = "already_active"


@dataclass
class MemoryRestoreResult(HttpMetadata):
    memory_id: str
    outcome: MemoryRestoreOutcome

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> MemoryRestoreResult:
        return cls(
            **result_metadata(d),
            memory_id=d["memory_id"],
            outcome=MemoryRestoreOutcome(d["outcome"]),
        )


class MemoryFeedbackVerdict(str, Enum):
    """What the caller did with one recalled memory.

    ``WRONG`` is a ranking signal, not a correction: a claim changes only by an
    explicit supersede or retract.
    """

    #: The memory contributed to the caller's answer.
    USED = "used"
    #: The memory was recalled and not used.
    NOT_USED = "not_used"
    #: The memory states something the caller found to be false.
    WRONG = "wrong"


@dataclass(frozen=True)
class MemoryFeedbackItem:
    """One memory's verdict for :meth:`BrainHttpClient.memory_feedback`."""

    #: Canonical decimal memory id.
    memory_id: str
    verdict: MemoryFeedbackVerdict
    #: The claim (statement UUID) the verdict is about, when the caller can name one.
    statement_id: Optional[str] = None

    def to_dict(self) -> dict[str, Any]:
        return _present_fields(
            memory_id=self.memory_id,
            verdict=MemoryFeedbackVerdict(self.verdict).value,
            statement_id=self.statement_id,
        )


@dataclass
class MemoryFeedbackResult(HttpMetadata):
    """What one feedback request recorded."""

    #: Verdicts applied to memories the space holds.
    recorded: int
    #: Memories named in the request that the space does not hold, as
    #: canonical decimal strings; their verdicts were not recorded.
    unknown: list[str]
    #: Statement UUIDs the ``wrong`` memories evidence.
    wrong_claims: list[str]
    recorded_at_unix_nanos: int

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> MemoryFeedbackResult:
        recorded = d.get("recorded")
        if type(recorded) is not int or not 0 <= recorded < 1 << 32:
            raise ValueError("recorded must be an unsigned 32-bit integer")
        return cls(
            **result_metadata(d),
            recorded=recorded,
            unknown=[
                _memory_id_decimal(item, "unknown")
                for item in _memory_read_items(d.get("unknown"), "unknown")
            ],
            wrong_claims=[
                _list_string(item, "wrong_claims")
                for item in _memory_read_items(d.get("wrong_claims"), "wrong_claims")
            ],
            recorded_at_unix_nanos=_list_uint(
                d.get("recorded_at_unix_nanos"), "recorded_at_unix_nanos"
            ),
        )


@dataclass(frozen=True)
class MemorySpeaker:
    """One speaker named by at least one current memory."""

    #: The name :meth:`BrainHttpClient.memory_list`'s ``speaker`` filter accepts.
    name: str

    @classmethod
    def from_dict(cls, value: object) -> MemorySpeaker:
        d = _list_object(value, "speaker")
        return cls(name=_list_string(d.get("name"), "speaker name"))


@dataclass
class MemorySpeakersMeta:
    #: Absent on the last page.
    next_cursor: Optional[str]

    @classmethod
    def from_dict(cls, value: object) -> MemorySpeakersMeta:
        meta = _list_object(value, "meta")
        return cls(
            next_cursor=_list_string(meta["next_cursor"], "meta.next_cursor")
            if "next_cursor" in meta
            else None,
        )


def _page_next_cursor(meta: dict[str, Any]) -> Optional[str]:
    """A page's hex continuation; ``None`` on the last page."""
    if "next_cursor" not in meta:
        return None
    return _list_string(meta["next_cursor"], "meta.next_cursor")


@dataclass
class MemorySpeakersPage(HttpMetadata):
    """One cursor page of speakers, in an order that is stable but carries no meaning."""

    data: list[MemorySpeaker]
    meta: MemorySpeakersMeta

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> MemorySpeakersPage:
        meta = MemorySpeakersMeta.from_dict(d.get("meta"))
        return cls(
            **result_metadata(d),
            data=[
                MemorySpeaker.from_dict(item) for item in _memory_read_items(d.get("data"), "data")
            ],
            meta=meta,
        )


@dataclass
class MemorySupersedeResult(HttpMetadata):
    memory_id: str
    superseded_id: str
    lsn: int
    pending_stages: list[StageKind]

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> MemorySupersedeResult:
        return cls(
            **result_metadata(d),
            memory_id=d["memory_id"],
            superseded_id=d["superseded_id"],
            lsn=_decimal_uint(d["lsn"], "lsn"),
            pending_stages=[decode(StageKind, k) for k in d["pending_stages"]],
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
    #: The typed literal the claim states (a ``time`` such as ``"T09:30"``,
    #: text, an amount), so a caller compares values by type, never by the
    #: label; ``None`` for an entity object.
    object_value: Optional[StatementValue]
    state: ClaimState
    #: ``NEGATIVE``: the subject does not hold the value. A denied claim is
    #: never a member of a singular, set or contested answer, so render it as
    #: "not X" or hide it, never as the value held.
    polarity: Polarity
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
            object_value=StatementValue.from_dict(d["object_value"])
            if d.get("object_value") is not None
            else None,
            state=decode(ClaimState, d["state"]),
            polarity=Polarity(d["polarity"]),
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
    #: What the turn's attachments are described as, in the order they were
    #: supplied; empty when it has none or its text was withheld.
    attachments: tuple[SourceAttachment, ...] = ()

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
            attachments=_attachments(d),
        )


#: Most claims one recall hit carries.
MAX_RECALL_HIT_CLAIMS = 6
#: Most citing memories a claim lists.
MAX_RECALL_CLAIM_SOURCES = 3
#: Most entity classes a claim's entity value carries.
MAX_RECALL_VALUE_CLASSES = 2
#: Most graph paths one recall response carries.
MAX_RECALL_PATHS = 6
#: Most relations one graph path crosses.
MAX_RECALL_PATH_EDGES = 8
#: Most evidence memories one path edge lists.
MAX_RECALL_EDGE_MEMORIES = 2
#: Most UTF-8 bytes one recall set quote contains.
MAX_RECALL_OCCURRENCE_QUOTE_BYTES = 160


def _recall_quote_text(text: object, field_name: str) -> None:
    if text is None:
        return
    if type(text) is not str:
        raise ValueError(f"{field_name} must be a string or null")
    try:
        byte_count = len(text.encode("utf-8"))
    except UnicodeEncodeError as exc:
        raise ValueError(f"{field_name} must be valid UTF-8") from exc
    if byte_count > MAX_RECALL_OCCURRENCE_QUOTE_BYTES:
        raise ValueError(
            f"{field_name} must be at most {MAX_RECALL_OCCURRENCE_QUOTE_BYTES} UTF-8 bytes"
        )


def _json_array(value: object, name: str) -> list[Any]:
    if not isinstance(value, list):
        raise ValueError(f"{name} must be a list")  # noqa: TRY004 - malformed response field
    return value


def _bounded(rows: list[Any], limit: int, name: str) -> list[Any]:
    if len(rows) > limit:
        raise ValueError(f"{name}: {len(rows)} items exceed the cap of {limit}")
    return rows


@dataclass(frozen=True)
class RecallEntityRef:
    """An entity a recall claim or set names."""

    #: The entity's UUID.
    id: str
    #: The entity's canonical name; ``None`` when it is unnamed.
    name: str | None
    #: The entity's open, coarse kind (``person``, ``place``, ``thing`` or a
    #: user label); ``None`` when no labelled evidence created it.
    kind: str | None

    def __post_init__(self) -> None:
        _list_string(self.id, "recall entity id")
        if self.name is not None:
            _list_string(self.name, "recall entity name")
        if self.kind is not None:
            _list_string(self.kind, "recall entity kind")

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> RecallEntityRef:
        entity = _list_object(d, "recall entity")
        missing = [key for key in ("id", "name", "kind") if key not in entity]
        if missing:
            raise ValueError(f"recall entity is missing {', '.join(missing)}")
        return cls(id=entity["id"], name=entity["name"], kind=entity["kind"])


def _recall_entity(value: object, name: str) -> None:
    _instance_of(value, RecallEntityRef, name)


@dataclass(frozen=True)
class RecallClaimRelation:
    """The relation a claim states: ``class_`` is ``holding``, ``property``
    (with :attr:`cardinality`), ``sense``, ``declared``, or ``unknown`` from a
    server this build cannot name."""

    class_: Literal["holding", "property", "sense", "declared", "unknown"]
    label: str
    #: ``one`` or ``many`` for a ``property``; ``None`` for every other class.
    cardinality: RecallPropertyCardinality | None = None

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> RecallClaimRelation:
        class_ = decode(Literal["holding", "property", "sense", "declared", "unknown"], d["class"])
        cardinality = (
            decode(RecallPropertyCardinality, d["cardinality"]) if class_ == "property" else None
        )
        return cls(class_=class_, label=d.get("label", ""), cardinality=cardinality)


@dataclass(frozen=True)
class RecallEntityValue:
    """A resolved entity and at most two of its classes (warfarin has class
    ``anticoagulant``)."""

    entity: RecallEntityRef
    classes: tuple[str, ...]

    def __post_init__(self) -> None:
        _recall_entity(self.entity, "recall entity value entity")
        for class_ in self.classes:
            _list_string(class_, "recall entity value class")


@dataclass(frozen=True)
class RecallLiteralValue:
    """Text the claim states as written."""

    text: str


@dataclass(frozen=True)
class RecallQuantityValue:
    """An exact decimal amount, or the range ``value..=high``, in ``unit``."""

    value: str
    high: str | None
    unit: str | None


@dataclass(frozen=True)
class RecallTimeValue:
    """A stated time in its ISO 8601 / EDTF form."""

    stated: str


@dataclass(frozen=True)
class RecallUnknownValue:
    """A value type this build cannot name."""

    type: str


#: The value a claim states, by its ``type``.
RecallClaimValue = Union[
    RecallEntityValue, RecallLiteralValue, RecallQuantityValue, RecallTimeValue, RecallUnknownValue
]


def _recall_claim_value(d: dict[str, Any]) -> RecallClaimValue:
    kind = d["type"]
    if kind == "entity":
        classes = _bounded(
            _json_array(d["classes"], "recall entity value classes"),
            MAX_RECALL_VALUE_CLASSES,
            "classes",
        )
        return RecallEntityValue(RecallEntityRef.from_dict(d["entity"]), tuple(classes))
    if kind == "literal":
        return RecallLiteralValue(d["text"])
    if kind == "quantity":
        return RecallQuantityValue(d["value"], d["high"], d["unit"])
    if kind == "time":
        return RecallTimeValue(d["stated"])
    return RecallUnknownValue(kind)


@dataclass(frozen=True)
class RecallClaimSource:
    """One memory that cites a claim."""

    #: Decimal memory id.
    memory_id: str
    session_ordinal: int | None

    def __post_init__(self) -> None:
        _memory_id_decimal(self.memory_id, "recall claim source memory_id")
        if self.session_ordinal is not None:
            _uint(self.session_ordinal, 64, "recall claim source session_ordinal")


@dataclass(frozen=True)
class RecallClaimSources:
    """How many memories cite a claim, with the first of them listed.

    Lists exactly ``min(count, MAX_RECALL_CLAIM_SOURCES)`` sources; decoding
    refuses any other number."""

    count: int
    first: tuple[RecallClaimSource, ...]

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> RecallClaimSources:
        first = _bounded(list(d["first"]), MAX_RECALL_CLAIM_SOURCES, "first")
        count = d["count"]
        if len(first) != min(count, MAX_RECALL_CLAIM_SOURCES):
            raise ValueError(f"{len(first)} listed claim sources do not match a count of {count}")
        return cls(
            count=count,
            first=tuple(
                RecallClaimSource(source["memory_id"], source["session_ordinal"])
                for source in first
            ),
        )


@dataclass(frozen=True)
class AssertionSourceAnchor:
    type: Literal["source_created", "source_recorded"]
    at: TimePoint | None


@dataclass(frozen=True)
class AssertionOrdinalAnchor:
    ordinal: int
    relation: AssertionAnchorRelation


ProjectedAssertionTimeAnchor = Literal["absolute"] | AssertionSourceAnchor | AssertionOrdinalAnchor


def _projected_assertion_time_anchor(d: dict[str, Any]) -> ProjectedAssertionTimeAnchor:
    kind = d["type"]
    if kind == "absolute":
        return "absolute"
    if kind in ("source_created", "source_recorded"):
        at = d["at"]
        return AssertionSourceAnchor(
            cast('Literal["source_created", "source_recorded"]', kind),
            None if at is None else _time_point(at),
        )
    if kind == "assertion":
        return AssertionOrdinalAnchor(
            _uint(d["ordinal"], 32, "anchor ordinal"),
            decode(AssertionAnchorRelation, d["relation"]),
        )
    raise ValueError(f"invalid assertion time anchor: {kind!r}")


@dataclass(frozen=True)
class UnknownAssertionTime:
    axis: AssertionTimeAxis


@dataclass(frozen=True)
class StatedAssertionTime:
    axis: AssertionTimeAxis
    start: TimeBound
    end: TimeBound
    precision: TimePrecision
    approximate: bool
    anchor: ProjectedAssertionTimeAnchor


ProjectedAssertionTime = UnknownAssertionTime | StatedAssertionTime


def _projected_assertion_time(d: dict[str, Any]) -> ProjectedAssertionTime:
    state = d["state"]
    axis = decode(AssertionTimeAxis, d["axis"])
    if state == "unknown":
        return UnknownAssertionTime(axis)
    if state == "stated":
        return StatedAssertionTime(
            axis,
            _time_bound(d["start"]),
            _time_bound(d["end"]),
            TimePrecision(d["precision"]),
            _list_bool(d["approximate"], "assertion time approximate"),
            _projected_assertion_time_anchor(d["anchor"]),
        )
    raise ValueError(f"invalid projected assertion time: {state!r}")


@dataclass(frozen=True)
class RecallCitedAssertionTime:
    assertion_id: AssertionId
    citation: Span
    time: ProjectedAssertionTime
    recorded_at_unix_nanos: int

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> RecallCitedAssertionTime:
        citation = d["citation"]
        return cls(
            AssertionId.from_dict(d["assertion_id"]),
            Span(
                _uint(citation["start"], 32, "citation start"),
                _uint(citation["end"], 32, "citation end"),
            ),
            _projected_assertion_time(d["time"]),
            _uint(d["recorded_at_unix_nanos"], 64, "recorded_at_unix_nanos"),
        )


def _cited_assertion_times(d: dict[str, Any]) -> tuple[RecallCitedAssertionTime, ...]:
    return tuple(
        RecallCitedAssertionTime.from_dict(item)
        for item in _json_array(d["assertion_times"], "assertion_times")
    )


@dataclass(frozen=True)
class RecallHitClaim:
    """One claim a recalled memory evidences, attributed to its holder."""

    #: The entity the claim is about or that holds the value; ``None`` when
    #: the subject is not a resolved entity.
    holder: RecallEntityRef | None
    #: The subject as the citing memory spells it.
    subject_text: str
    relation: RecallClaimRelation
    value: RecallClaimValue
    #: Whether the source affirms the claim or denies it.
    polarity: Polarity
    #: Whether the claim is actual or qualified (intended, possible, ...).
    modality: Modality
    kind: RecallClaimKind
    #: The claim's absolute event time; ``None`` when it states none.
    event_at_unix_nanos: int | None
    assertion_times: tuple[RecallCitedAssertionTime, ...]
    currency: RecallClaimCurrency
    sources: RecallClaimSources

    def __post_init__(self) -> None:
        if self.holder is not None:
            _recall_entity(self.holder, "recall claim holder")

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> RecallHitClaim:
        event_at = d["event_at_unix_nanos"]
        if event_at is not None and (type(event_at) is not int or event_at < 0):
            raise ValueError(f"invalid event_at_unix_nanos: {event_at!r}")
        return cls(
            holder=_optional(d, "holder", RecallEntityRef.from_dict),
            subject_text=d["subject_text"],
            relation=RecallClaimRelation.from_dict(d["relation"]),
            value=_recall_claim_value(d["value"]),
            polarity=Polarity(d["polarity"]),
            modality=Modality(d["modality"]),
            kind=decode(RecallClaimKind, d["kind"]),
            event_at_unix_nanos=event_at,
            assertion_times=tuple(
                RecallCitedAssertionTime.from_dict(item)
                for item in _bounded(
                    _json_array(d["assertion_times"], "assertion_times"), 3, "assertion_times"
                )
            ),
            currency=decode(RecallClaimCurrency, d["currency"]),
            sources=RecallClaimSources.from_dict(d["sources"]),
        )


def _recall_hit_claims(rows: list[Any]) -> list[RecallHitClaim]:
    return [
        RecallHitClaim.from_dict(claim)
        for claim in _bounded(list(rows), MAX_RECALL_HIT_CLAIMS, "claims")
    ]


def _tuple_of(value: object, item: type, name: str) -> None:
    if not isinstance(value, tuple) or not all(isinstance(v, item) for v in value):
        raise ValueError(f"{name} must be a tuple of {item.__name__}")


def _instance_of(value: object, item: type | tuple[type, ...], name: str) -> None:
    if not isinstance(value, item):
        raise ValueError(f"{name} has the wrong type: {type(value).__name__}")  # noqa: TRY004 - set rule


def _declared_name(alias: object, value: object, name: str) -> None:
    """Refuse a value outside an open name's declared strings; a decoded name
    this build cannot spell arrives as ``unknown``, which is declared."""
    if type(value) is not str or value not in get_args(alias):
        raise ValueError(f"{name} must be one of {get_args(alias)}: {value!r}")


@dataclass(frozen=True)
class RecallSetReading:
    """One way the words of a cue span bound."""

    label: str
    kind: RecallSetReadingKind

    def __post_init__(self) -> None:
        if type(self.label) is not str:
            raise ValueError("recall set reading label must be a string")
        _declared_name(RecallSetReadingKind, self.kind, "recall set reading kind")


@dataclass(frozen=True)
class RecallSetOccurrences:
    """The holder's occurrence counts under a cue span."""

    occurrences: int
    open_ended: int
    possibly_restated: int

    def __post_init__(self) -> None:
        _uint(self.occurrences, 32, "recall set span occurrences")
        _uint(self.open_ended, 32, "recall set span open_ended")
        _uint(self.possibly_restated, 32, "recall set span possibly_restated")


@dataclass(frozen=True)
class RecallSetSpan:
    """A cue span and its bound readings."""

    readings: tuple[RecallSetReading, ...]
    # True only after a complete check finds no admitted member satisfying
    # this span together with the kept spans.
    relaxed: bool
    occurrences: RecallSetOccurrences | None

    def __post_init__(self) -> None:
        _tuple_of(self.readings, RecallSetReading, "recall set span readings")
        if type(self.relaxed) is not bool:
            raise ValueError("recall set span relaxed must be a boolean")
        if self.occurrences is not None and not isinstance(self.occurrences, RecallSetOccurrences):
            raise ValueError("recall set span occurrences must be RecallSetOccurrences or None")

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> RecallSetSpan:
        occurrences = (
            _list_object(d["occurrences"], "recall set span occurrences")
            if "occurrences" in d
            else None
        )
        return cls(
            readings=tuple(
                RecallSetReading(
                    r["label"],
                    decode(
                        RecallSetReadingKind, _list_string(r["kind"], "recall set reading kind")
                    ),
                )
                for r in _json_array(d["readings"], "recall set span readings")
            ),
            relaxed=d["relaxed"],
            occurrences=(
                RecallSetOccurrences(
                    occurrences["occurrences"],
                    occurrences["open_ended"],
                    occurrences["possibly_restated"],
                )
                if occurrences is not None
                else None
            ),
        )


@dataclass(frozen=True)
class RecallSetOccurrence:
    """One occurrence of a set member in a citing memory."""

    #: Decimal memory id.
    memory_id: str
    session_ordinal: int | None
    #: Event or citing memory time in Unix nanoseconds, when known.
    at_unix_nanos: int | None

    def __post_init__(self) -> None:
        _memory_id_decimal(self.memory_id, "recall set occurrence memory_id")
        if self.session_ordinal is not None:
            _uint(self.session_ordinal, 64, "recall set occurrence session_ordinal")
        if self.at_unix_nanos is not None:
            _uint(self.at_unix_nanos, 64, "recall set occurrence at_unix_nanos")


@dataclass(frozen=True)
class RecallMemberHit:
    """The zero-based rank of the page hit that tells the member."""

    rank: int
    type: Literal["hit"] = field(default="hit", init=False)

    def __post_init__(self) -> None:
        _uint(self.rank, 32, "recall set hit rank")


@dataclass(frozen=True)
class RecallMemberQuote:
    """A citing memory's text, which may be withheld."""

    memory_id: str
    text: str | None
    type: Literal["quote"] = field(default="quote", init=False)

    def __post_init__(self) -> None:
        _memory_id_decimal(self.memory_id, "recall set quote memory_id")
        _recall_quote_text(self.text, "recall set quote text")


@dataclass(frozen=True)
class RecallUnknownEvidence:
    """A member evidence type this build cannot name."""

    type: str

    def __post_init__(self) -> None:
        if type(self.type) is not str:
            raise ValueError("recall set evidence type must be a string")
        if self.type in ("hit", "quote"):
            raise ValueError(
                f"recall set evidence type {self.type!r} is declared; "
                "use RecallMemberHit or RecallMemberQuote"
            )


RecallMemberEvidence = Union[RecallMemberHit, RecallMemberQuote, RecallUnknownEvidence]


def _recall_member_evidence(d: dict[str, Any]) -> RecallMemberEvidence:
    kind = _list_string(d["type"], "recall set evidence type")
    if kind == "hit":
        return RecallMemberHit(d["rank"])
    if kind == "quote":
        return RecallMemberQuote(d["memory_id"], d["text"])
    return RecallUnknownEvidence(kind)


@dataclass(frozen=True)
class RecallSetMember:
    """One member, the side of its claim it holds, and where it occurred."""

    claim: RecallHitClaim
    role: RecallMemberRole
    occurrences: tuple[RecallSetOccurrence, ...]
    occurrence_total: int
    evidence: RecallMemberEvidence

    def __post_init__(self) -> None:
        _instance_of(self.claim, RecallHitClaim, "recall set member claim")
        _declared_name(RecallMemberRole, self.role, "recall set member role")
        _instance_of(
            self.evidence,
            (RecallMemberHit, RecallMemberQuote, RecallUnknownEvidence),
            "recall set member evidence",
        )
        _tuple_of(self.occurrences, RecallSetOccurrence, "recall set member occurrences")
        _uint(self.occurrence_total, 32, "recall set occurrence_total")
        if self.occurrence_total < len(self.occurrences):
            raise ValueError(
                "recall set occurrence total is smaller than the listed occurrences "
                f"(occurrence_total={self.occurrence_total}, "
                f"listed occurrences={len(self.occurrences)})"
            )
        evidence = self.evidence
        if isinstance(evidence, RecallMemberQuote) and all(
            occurrence.memory_id != evidence.memory_id for occurrence in self.occurrences
        ):
            raise ValueError("recall set quote memory_id must name a listed occurrence")

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> RecallSetMember:
        return cls(
            claim=RecallHitClaim.from_dict(d["claim"]),
            role=decode(RecallMemberRole, _list_string(d["role"], "recall set member role")),
            occurrences=tuple(
                RecallSetOccurrence(o["memory_id"], o["session_ordinal"], o["at_unix_nanos"])
                for o in _json_array(d["occurrences"], "recall set member occurrences")
            ),
            occurrence_total=d["occurrence_total"],
            evidence=_recall_member_evidence(d["evidence"]),
        )


@dataclass(frozen=True)
class RecallSet:
    """The members one holder has under the spans its cue bound."""

    holder: RecallEntityRef
    spans: tuple[RecallSetSpan, ...]
    members: tuple[RecallSetMember, ...]
    total: int
    truncation: RecallSetTruncation | None

    def __post_init__(self) -> None:
        _recall_entity(self.holder, "recall set holder")
        if self.truncation is not None:
            _declared_name(RecallSetTruncation, self.truncation, "recall set truncation")
        _tuple_of(self.spans, RecallSetSpan, "recall set spans")
        _tuple_of(self.members, RecallSetMember, "recall set members")
        total = _uint(self.total, 32, "recall set total")
        members = self.members
        if total < len(members) or (
            self.truncation is None
            and (
                total != len(members)
                or any(m.occurrence_total != len(m.occurrences) for m in members)
            )
        ):
            raise ValueError(
                "recall set totals disagree with the listed members or occurrences "
                f"(total={total}, listed members={len(members)}, "
                f"truncation={self.truncation!r})"
            )

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> RecallSet:
        truncation = d["truncation"]
        return cls(
            holder=RecallEntityRef.from_dict(d["holder"]),
            spans=tuple(
                RecallSetSpan.from_dict(span)
                for span in _json_array(d["spans"], "recall set spans")
            ),
            members=tuple(
                RecallSetMember.from_dict(member)
                for member in _json_array(d["members"], "recall set members")
            ),
            total=d["total"],
            truncation=(
                None
                if truncation is None
                else decode(RecallSetTruncation, _list_string(truncation, "recall set truncation"))
            ),
        )


@dataclass(frozen=True)
class RecallPathAnchor:
    """The subject a graph path starts from."""

    entity: RecallEntityRef
    #: The position of the query's subject operand the anchor binds.
    operand: int
    #: The query's subject named several entities and this is one of them; an
    #: answer reached from it is not certain.
    ambiguous: bool

    def __post_init__(self) -> None:
        _recall_entity(self.entity, "recall path anchor entity")


@dataclass(frozen=True)
class RecallPathMemory:
    """A memory that evidences a path edge."""

    #: Decimal memory id.
    memory_id: str
    #: The cited text, at most 160 UTF-8 bytes; ``None`` when the memory's
    #: text could not be read or the request set ``include_text`` to false.
    quote: str | None

    def __post_init__(self) -> None:
        _memory_id_decimal(self.memory_id, "recall path memory_id")
        _recall_quote_text(self.quote, "recall path quote")


@dataclass(frozen=True)
class RecallPathClaimEvidence:
    statement_id: str


@dataclass(frozen=True)
class RecallPathAssertionRelationEvidence:
    relation_id: str
    from_role: RelationRole
    to_role: RelationRole
    time: ProjectedAssertionTime


RecallPathEdgeEvidence = RecallPathClaimEvidence | RecallPathAssertionRelationEvidence


def _projected_relation_role(d: dict[str, Any]) -> RelationRole:
    decode(GenericRelationSlot, d["slot"])
    if d.get("name") is not None:
        _list_string(d["name"], "relation role name")
    return RelationRole.from_dict(d)


def _recall_path_edge_evidence(d: dict[str, Any]) -> RecallPathEdgeEvidence:
    kind = d["type"]
    if kind == "claim":
        return RecallPathClaimEvidence(_list_string(d["statement_id"], "statement_id"))
    if kind == "assertion_relation":
        return RecallPathAssertionRelationEvidence(
            _list_string(d["relation_id"], "relation_id"),
            _projected_relation_role(d["from_role"]),
            _projected_relation_role(d["to_role"]),
            _projected_assertion_time(d["time"]),
        )
    raise ValueError(f"invalid recall path evidence: {kind!r}")


@dataclass(frozen=True)
class RecallPathEdge:
    """One edge a path crossed from ``from_`` to ``to``."""

    evidence: RecallPathEdgeEvidence
    relation: RecallClaimRelation
    direction: RecallPathDirection
    #: Carried under the JSON key ``from``.
    from_: RecallEntityRef
    to: RecallClaimValue
    #: The first admitted memories citing the edge, in source order; at most
    #: ``MAX_RECALL_EDGE_MEMORIES``.
    memories: tuple[RecallPathMemory, ...]

    def __post_init__(self) -> None:
        _recall_entity(self.from_, "recall path edge from")

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> RecallPathEdge:
        memories = _bounded(list(d["memories"]), MAX_RECALL_EDGE_MEMORIES, "memories")
        return cls(
            evidence=_recall_path_edge_evidence(d["evidence"]),
            relation=RecallClaimRelation.from_dict(d["relation"]),
            direction=decode(RecallPathDirection, d["direction"]),
            from_=RecallEntityRef.from_dict(d["from"]),
            to=_recall_claim_value(d["to"]),
            memories=tuple(RecallPathMemory(m["memory_id"], m["quote"]) for m in memories),
        )


@dataclass(frozen=True)
class RecallPathPartial:
    """A path that took ``reached`` of the chain's ``of`` relations, then
    stopped for ``stop``."""

    reached: int
    of: int
    stop: RecallPathStop


#: Whether a path took every relation of the chain: ``"complete"``, a
#: :class:`RecallPathPartial`, or ``"unknown"`` for a completion this build
#: cannot name.
RecallPathCompletion = Union[Literal["complete", "unknown"], RecallPathPartial]


def _recall_path_completion(d: dict[str, Any]) -> RecallPathCompletion:
    state = d["state"]
    if state == "complete":
        return "complete"
    if state == "partial":
        return RecallPathPartial(d["reached"], d["of"], decode(RecallPathStop, d["stop"]))
    return "unknown"


@dataclass(frozen=True)
class RecallPath:
    """One discovery or checked path through a chain of relations from a bound
    subject. A checked path carries one admitted source from the response per edge.

    A complete path answers with the far end of its last edge. A partial path
    answers nothing and lists exactly the ``reached`` edges it crossed; only a
    path stopped by ``kind_mismatch`` reaches every relation and still answers
    nothing. Decoding refuses a path whose completion disagrees with its edges
    or answer, or that counts more truncated steps than edges."""

    anchor: RecallPathAnchor
    #: The claims the path crossed, in order; at most
    #: ``MAX_RECALL_PATH_EDGES``.
    edges: tuple[RecallPathEdge, ...]
    #: The far end of the last edge of a complete path; ``None`` for a
    #: partial one.
    answer: RecallClaimValue | None
    completion: RecallPathCompletion
    #: For discovery, the product of edge weights measures evidence support.
    #: A checked path has score zero because its proof is unranked.
    score: float
    #: Edges read from a relation range with more rows than the walk's share.
    truncated_steps: int

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> RecallPath:
        edges = tuple(
            RecallPathEdge.from_dict(edge)
            for edge in _bounded(list(d["edges"]), MAX_RECALL_PATH_EDGES, "edges")
        )
        answer = _optional(d, "answer", _recall_claim_value)
        completion = _recall_path_completion(d["completion"])
        truncated_steps = d["truncated_steps"]
        if isinstance(completion, RecallPathPartial):
            reached, of = completion.reached, completion.of
            short = reached < of or (reached == of and completion.stop == "kind_mismatch")
            consistent = answer is None and reached == len(edges) and short
        elif completion == "complete":
            consistent = answer is not None and bool(edges) and edges[-1].to == answer
        else:
            consistent = True
        if not consistent or truncated_steps > len(edges):
            raise ValueError("a path's completion disagrees with its edges or answer")
        return cls(
            anchor=RecallPathAnchor(
                RecallEntityRef.from_dict(d["anchor"]["entity"]),
                d["anchor"]["operand"],
                d["anchor"]["ambiguous"],
            ),
            edges=edges,
            answer=answer,
            completion=completion,
            score=d["score"],
            truncated_steps=truncated_steps,
        )

    @property
    def is_complete(self) -> bool:
        """Whether the path took every relation of the chain."""
        return self.completion == "complete"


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
    #: The memory's salience at the read time.
    salience_now: float
    kind: MemoryKind
    ingested_at: int
    #: The id the deployment names the memory's space by, as
    #: ``Whoami.space_id``; ``None`` for a namespace-scoped hit whose space has
    #: no name the edge can report.
    space_id: Optional[str]
    #: ``None`` for a sessionless memory.
    session_id: Optional[int]
    #: Memory-to-memory links; ``None`` unless ``include_edges`` was asked for.
    edges: Optional[list[RecallEdge]]
    #: The retriever lanes that found this hit.
    contributing_retrievers: list[RetrieverName]
    salience_initial: float
    lsn: int
    flags: int
    #: ``None`` until the memory is consolidated.
    consolidated_at_unix_nanos: Optional[int]
    created_at: CreatedAt | None
    assertion: PromotedAssertion | None
    edges_out_count: int
    edges_in_count: int

    #: The claims this memory evidences that helped retrieve it, each
    #: attributed to its holder; at most ``MAX_RECALL_HIT_CLAIMS``, empty when
    #: none did.
    claims: list[RecallHitClaim]
    exchange: list[ExchangeMember]

    #: What this memory is connected to — the entities, statements and
    #: relations the extractor tied to it. Present only when
    #: ``include_graph`` was asked for.
    graph: RecallGraph | None = None
    creator: Optional[str] = None
    #: What the memory's attachments are described as, in the order they were
    #: supplied; recall searches them with the text. Empty when it has none.
    attachments: tuple[SourceAttachment, ...] = ()

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> MemoryResult:
        edges = d["edges"]
        return cls(
            memory_id=d["memory_id"],
            creator=d["creator"],
            text=d["text"],
            attachments=_attachments(d),
            similarity_score=d["similarity_score"],
            fused_score=d["fused_score"],
            rerank_score=d["rerank_score"],
            confidence=d["confidence"],
            salience_now=d["salience_now"],
            kind=decode(MemoryKind, d["kind"]),
            ingested_at=_decimal_uint(d["ingested_at"], "ingested_at"),
            space_id=d.get("space_id"),
            session_id=_optional_decimal_uint(d.get("session_id"), "session_id"),
            edges=None if edges is None else [RecallEdge.from_dict(e) for e in edges],
            contributing_retrievers=[
                decode(RetrieverName, r) for r in d["contributing_retrievers"]
            ],
            salience_initial=d["salience_initial"],
            lsn=_decimal_uint(d.get("lsn"), "lsn"),
            flags=d["flags"],
            consolidated_at_unix_nanos=d["consolidated_at_unix_nanos"],
            created_at=_optional(d, "created_at", CreatedAt.from_dict),
            assertion=_optional(d, "assertion", PromotedAssertion.from_dict),
            edges_out_count=d["edges_out_count"],
            edges_in_count=d["edges_in_count"],
            graph=_optional(d, "graph", _recall_graph),
            exchange=[ExchangeMember.from_dict(member) for member in d["exchange"]],
            claims=_recall_hit_claims(d["claims"]),
        )


class DeclaredBasis(TypedDict):
    """The source context declares the agent the words denote."""

    basis: Literal["declared"]
    agent: DeclaredAgent


class UnknownBasis(TypedDict):
    """A basis this build cannot name."""

    basis: Literal["unknown"]


class ComposerClaimBasis(TypedDict):
    """The composer named or resolved the claim's subject: model-derived.
    ``label`` is ``None`` when the role carries no reference label."""

    basis: Literal["composer"]
    label: ReferenceLabel | None


class UnrecordedBasis(TypedDict):
    """No assertion of the memory records how the subject was decided: the
    claim was written directly or projected from another memory."""

    basis: Literal["unrecorded"]


#: How a premise claim's subject was decided, tagged by ``basis``.
PremiseClaimBasis = Union[DeclaredBasis, ComposerClaimBasis, UnrecordedBasis, UnknownBasis]


def _premise_claim_basis(d: dict[str, Any]) -> PremiseClaimBasis:
    basis = d["basis"]
    if basis == "declared":
        return DeclaredBasis(basis="declared", agent=decode(DeclaredAgent, d["agent"]))
    if basis == "composer":
        label = d["label"]
        return ComposerClaimBasis(
            basis="composer", label=None if label is None else decode(ReferenceLabel, label)
        )
    if basis == "unrecorded":
        return UnrecordedBasis(basis="unrecorded")
    return UnknownBasis(basis="unknown")


@dataclass(frozen=True)
class RecallPremiseClaim:
    """One claim a premise judgement rests on."""

    #: The claim's statement id.
    statement: str
    #: Decimal id of the memory evidencing the claim.
    memory: str
    #: The entity id the claim binds as its subject.
    subject: str
    basis: PremiseClaimBasis

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> RecallPremiseClaim:
        return cls(
            statement=d["statement"],
            memory=d["memory"],
            subject=d["subject"],
            basis=_premise_claim_basis(d["basis"]),
        )


@dataclass(frozen=True)
class RecallPremiseMemory:
    """One memory a premise judgement read."""

    #: Decimal memory id.
    memory: str
    extraction: PremiseExtraction
    #: The memory's facts bearing on the premise whose subject no reference
    #: resolved; never evidence.
    unresolved: int

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> RecallPremiseMemory:
        return cls(
            memory=d["memory"],
            extraction=decode(PremiseExtraction, d["extraction"]),
            unresolved=d["unresolved"],
        )


@dataclass(frozen=True)
class RecallPremise:
    """Whether the entities a recall query names hold the facts that answer
    it, judged by entity id against the subjects of the matching facts."""

    state: PremiseState
    #: The entity ids the query names, as the recall resolved them.
    asked: list[str]
    #: For ``supported``, the named entities that hold a matching fact; for
    #: ``contradicted`` by another subject, the other subjects that hold the
    #: fact the query asks about; for ``contested``, the entities whose facts
    #: disagree; empty otherwise.
    found: list[str]
    #: What contradicts the premise; set exactly when ``state`` is
    #: ``contradicted``.
    contradiction: PremiseContradiction | None
    #: Why the premise could not be judged; set when ``state`` is ``unknown``
    #: and the edge named a reason.
    unknown: PremiseUnknownReason | None
    #: The claims the judgement rests on, each with how its subject was
    #: decided. Empty for ``no_evidence`` and ``unknown``.
    claims: list[RecallPremiseClaim]
    #: Each memory the judgement read, strongest first.
    memories: list[RecallPremiseMemory]

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> RecallPremise:
        return cls(
            state=decode(PremiseState, d["state"]),
            asked=list(d["asked"]),
            found=list(d["found"]),
            contradiction=_optional(
                d, "contradiction", lambda value: decode(PremiseContradiction, value)
            ),
            unknown=_optional(d, "unknown", lambda value: decode(PremiseUnknownReason, value)),
            claims=[RecallPremiseClaim.from_dict(claim) for claim in d["claims"]],
            memories=[RecallPremiseMemory.from_dict(memory) for memory in d["memories"]],
        )


@dataclass(frozen=True)
class RecallCheckedClaim:
    value: RecallClaimValue


@dataclass(frozen=True)
class RecallCheckedBoolean:
    value: bool


@dataclass(frozen=True)
class RecallCheckedStatement:
    value: StatementObject


RecallCheckedValue = RecallCheckedClaim | RecallCheckedBoolean | RecallCheckedStatement


def _recall_checked_value(d: dict[str, Any]) -> RecallCheckedValue:
    kind = d["type"]
    if kind == "claim":
        value = _recall_claim_value(d["value"])
        if isinstance(value, RecallUnknownValue):
            raise ValueError(f"invalid checked claim value: {value.type!r}")
        return RecallCheckedClaim(value)
    if kind == "boolean":
        return RecallCheckedBoolean(_list_bool(d["value"], "checked boolean"))
    if kind == "statement":
        obj = d["value"]
        if obj["kind"] not in StatementObject.KINDS:
            raise ValueError(f"invalid checked statement object: {obj['kind']!r}")
        if obj["kind"] == "value":
            literal = obj["value"]
            if literal["type"] not in StatementValue.TYPES:
                raise ValueError(f"invalid checked statement literal: {literal['type']!r}")
            return RecallCheckedStatement(
                StatementObject("value", None, StatementValue.from_dict(literal))
            )
        return RecallCheckedStatement(
            StatementObject(obj["kind"], _list_string(obj["id"], "checked statement id"), None)
        )
    raise ValueError(f"invalid checked value: {kind!r}")


def _recall_checked_sources(value: object) -> tuple[str, ...]:
    return tuple(
        _memory_id_decimal(source, "checked source")
        for source in _json_array(value, "checked sources")
    )


@dataclass(frozen=True)
class RecallCheckedRow:
    value: RecallCheckedValue
    sources: tuple[str, ...]

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> RecallCheckedRow:
        return cls(_recall_checked_value(d["value"]), _recall_checked_sources(d["sources"]))


@dataclass(frozen=True)
class RecallCheckedSingle:
    row: RecallCheckedRow


@dataclass(frozen=True)
class RecallCheckedList:
    rows: tuple[RecallCheckedRow, ...]


@dataclass(frozen=True)
class RecallCheckedCount:
    count: int
    sources: tuple[str, ...]


@dataclass(frozen=True)
class RecallCheckedIncomplete:
    reason: RecallCheckedStop


RecallCheckedAnswer = (
    RecallCheckedSingle
    | RecallCheckedList
    | RecallCheckedCount
    | Literal["absent", "ambiguous"]
    | RecallCheckedIncomplete
)


def _recall_checked_answer(d: dict[str, Any]) -> RecallCheckedAnswer:
    state = d["state"]
    if state == "value":
        return RecallCheckedSingle(RecallCheckedRow.from_dict(d["row"]))
    if state == "list":
        return RecallCheckedList(
            tuple(RecallCheckedRow.from_dict(row) for row in _json_array(d["rows"], "checked rows"))
        )
    if state == "count":
        return RecallCheckedCount(
            _decimal_uint(d["count"], "checked count"), _recall_checked_sources(d["sources"])
        )
    if state in ("absent", "ambiguous"):
        return cast('Literal["absent", "ambiguous"]', state)
    if state == "incomplete":
        return RecallCheckedIncomplete(decode(RecallCheckedStop, d["reason"]))
    raise ValueError(f"invalid checked answer: {state!r}")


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
    #: Whether a ``passages`` answer found anything that answers the query:
    #: ``no_match`` (no memories) is a different answer from an empty space,
    #: which is ``unjudged``.
    relevance: Relevance
    memories: list[MemoryResult]
    #: Whether a requested shape was honoured, displaced by the truth state,
    #: or never declared.
    shape_disposition: ShapeDisposition
    #: The claims read from the declared cell.
    claims: list[RecallClaim]
    #: The members each holder has under the spans its cue bound, from the final frame.
    sets: list[RecallSet]
    #: Discovery paths or one complete checked path from the final frame,
    #: at most ``MAX_RECALL_PATHS``. Discovery lists complete paths before
    #: partial ones, each group by descending score.
    paths: list[RecallPath]
    checked_answer: RecallCheckedAnswer | None
    is_final: bool
    cumulative_count: int
    #: The space's settled watermark when the read started: every write at or
    #: below it is fully visible to this read (meaning, links, facts). A memory
    #: matched by text can be newer.
    settled_through_lsn: int
    #: The space's newest accepted write when the read started.
    accepted_write_lsn: int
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
    #: Whether the entities the query names hold the facts that answer it;
    #: ``None`` when the recall did not check: a cell, event or scalar answer,
    #: or a query that names no known entity.
    premise: Optional[RecallPremise] = None
    #: The part of the read pipeline this answer was read without; ``None``
    #: when the recall ran whole.
    degraded: Optional[RecallDegraded] = None

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> RecallResult:
        checked_answer = d["checked_answer"]
        trace = d.get("trace")
        cell = d.get("cell")
        empty_reason = d.get("empty_reason")
        emptied_by_state = d.get("emptied_by_state")
        return cls(
            **result_metadata(d),
            shape=d["shape"],
            evidence_complete=d["evidence_complete"],
            relevance=decode(Relevance, d["relevance"]),
            premise=_optional(d, "premise", RecallPremise.from_dict),
            memories=[MemoryResult.from_dict(m) for m in d["memories"]],
            shape_disposition=decode(ShapeDisposition, d["shape_disposition"]),
            claims=[RecallClaim.from_dict(c) for c in d["claims"]],
            sets=[RecallSet.from_dict(item) for item in _json_array(d["sets"], "recall sets")],
            paths=[
                RecallPath.from_dict(p)
                for p in _bounded(list(d["paths"]), MAX_RECALL_PATHS, "paths")
            ],
            checked_answer=None
            if checked_answer is None
            else _recall_checked_answer(checked_answer),
            claims_next_cursor=d.get("claims_next_cursor"),
            is_final=d["is_final"],
            cumulative_count=d["cumulative_count"],
            settled_through_lsn=_decimal_uint(d["settled_through_lsn"], "settled_through_lsn"),
            accepted_write_lsn=_decimal_uint(d["accepted_write_lsn"], "accepted_write_lsn"),
            empty_reason=None if empty_reason is None else decode(EmptyReason, empty_reason),
            emptied_by_state=(
                None if emptied_by_state is None else decode(ClaimState, emptied_by_state)
            ),
            cell=None if cell is None else RecallCell.from_dict(cell),
            estimated_remaining=d.get("estimated_remaining"),
            trace=None if trace is None else RecallTrace.from_dict(trace),
            degraded=_optional(d, "degraded", lambda v: decode(RecallDegraded, v)),
        )


@dataclass
class ForgetResult(HttpMetadata):
    memory_id: str
    was_already_forgotten: bool
    edges_removed: int
    restore_until: Optional[int]

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> ForgetResult:
        restore_until = d.get("restore_until")
        if restore_until is not None and (type(restore_until) is not int or restore_until < 0):
            raise ValueError("restore_until must be a non-negative integer or null")
        return cls(
            **result_metadata(d),
            memory_id=d["memory_id"],
            was_already_forgotten=d["was_already_forgotten"],
            edges_removed=d["edges_removed"],
            restore_until=restore_until,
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
    #: The entity's open, coarse kind (``person``, ``organization``, ``place``,
    #: ``thing`` or a user detection label), taken from the labelled evidence
    #: that created it; ``None`` when no labelled evidence created it.
    kind: Optional[str]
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
            kind=d.get("kind"),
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


# --- relations -------------------------------------------------------------


@dataclass(frozen=True)
class RelationRole:
    """The participant slot an edge's target fills and, when one names it, the
    role's name. A ``qualifier`` role always carries its name."""

    slot: GenericRelationSlot
    name: str | None = None

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> RelationRole:
        slot = d["slot"]
        name = d.get("name")
        if slot == "qualifier" and name is None:
            raise ValueError("a qualifier role must be named")
        return cls(slot, name)


@dataclass(frozen=True)
class OpenRelationLabel:
    """The open label of a ``brain:related_to`` relation."""

    text: str
    definition: str
    #: The part the target entity plays in the fact that projected the
    #: relation; ``None`` on a directly written relation.
    role: RelationRole | None = None
    #: The canonical predicate the relation states; projected relations
    #: between the same endpoints stating the same predicate in the same role
    #: are one relation. ``None`` on a directly written relation.
    predicate_id: int | None = None
    #: The part the source entity plays in the fact that projected the relation.
    source_role: RelationRole | None = None

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> OpenRelationLabel:
        predicate_id = d.get("predicate_id")
        return cls(
            d["text"],
            d["definition"],
            _optional(d, "role", RelationRole.from_dict),
            None if predicate_id is None else _uint(predicate_id, 32, "predicate_id"),
            _optional(d, "source_role", _projected_relation_role),
        )


@dataclass(frozen=True)
class RelationSource:
    """One evidencing memory and, when one projected the relation, the
    assertion of it that did; ``assertion_id`` is ``None`` for a directly
    written relation."""

    memory_id: str
    assertion_id: AssertionId | None = None

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> RelationSource:
        return cls(d["memory_id"], _optional(d, "assertion_id", AssertionId.from_dict))


#: The most sources one relation read lists; ``evidence.count`` still counts
#: every memory behind the relation.
MAX_RELATION_EVIDENCE_SOURCES = 32


@dataclass(frozen=True)
class RelationEvidence:
    """The memories behind a relation: ``count`` distinct memories, of which
    the first 32 in evidence order are listed in ``sources``."""

    count: int
    sources: list[RelationSource]
    assertion_times: tuple[RecallCitedAssertionTime, ...]

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> RelationEvidence:
        sources = d["sources"]
        if not isinstance(sources, list) or len(sources) > MAX_RELATION_EVIDENCE_SOURCES:
            raise ValueError("relation evidence lists at most 32 sources")
        return cls(
            _uint(d["count"], 32, "evidence count"),
            [RelationSource.from_dict(source) for source in sources],
            _cited_assertion_times(d),
        )


@dataclass(frozen=True)
class RelationIdentity:
    """What every relation read names a relation by: list rows, detail,
    traversal steps and graph-export relation edges.

    A ``symmetric`` relation reads the same from either endpoint: it is listed
    from both and traversed either way. A directed relation is listed from its
    ``from_entity`` and arrives at its ``to_entity``.
    """

    relation_id: str
    #: Canonical relation type, ``namespace:name``.
    relation_type: str
    #: ``None`` on a declared relation type.
    open_label: OpenRelationLabel | None
    symmetric: bool
    evidence: RelationEvidence

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> RelationIdentity:
        symmetric = d["symmetric"]
        if not isinstance(symmetric, bool):
            raise ValueError("symmetric must be a boolean")  # noqa: TRY004 - malformed response field
        return cls(
            relation_id=d["relation_id"],
            relation_type=d["relation_type"],
            open_label=_optional(d, "open_label", OpenRelationLabel.from_dict),
            symmetric=symmetric,
            evidence=RelationEvidence.from_dict(d["evidence"]),
        )


def _relation_identity(d: dict[str, Any]) -> dict[str, Any]:
    return vars(RelationIdentity.from_dict(d))


# --- traversal -------------------------------------------------------------

#: How a traversal step walked its relation: ``forward`` from the relation's
#: ``from`` endpoint to its ``to``, ``reverse`` against it.
StepDirection = Literal["forward", "reverse"]


@dataclass
class TraversalStep:
    """One hop of a traversal path, in walk order: ``from_`` is the entity the
    walk left and ``to`` the entity it reached, so each step's ``to`` is the
    next step's ``from_``. ``direction`` says whether the walk followed the
    relation as it reads (``forward``) or against it (``reverse``).

    ``from_`` carries the JSON key ``"from"``.
    """

    relation_id: str
    relation_type: str
    open_label: OpenRelationLabel | None
    symmetric: bool
    evidence: RelationEvidence
    from_: str
    to: str
    direction: StepDirection
    depth: int
    polarity: Polarity
    modality: Modality
    recurrence: Recurrence

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> TraversalStep:
        direction = d["direction"]
        if direction not in get_args(StepDirection):
            raise ValueError(f"unknown traversal step direction: {direction!r}")
        return cls(
            **_relation_identity(d),
            from_=d["from"],
            to=d["to"],
            direction=direction,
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


@dataclass(frozen=True)
class TraversalNode:
    """One entity a traversal touched: the start or the end of a path."""

    entity_id: str
    #: Readable name; ``None`` when no readable mention names it.
    name: str | None
    #: Open kind (``person``, ``organization``, …); ``None`` when no labelled
    #: evidence created the entity.
    kind: str | None

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> TraversalNode:
        return cls(d["entity_id"], d.get("name"), d.get("kind"))


@dataclass
class TraverseResult(HttpMetadata):
    """Paths from the start entity; each reached entity ends exactly one path.

    ``nodes`` holds the start and every entity a path touches. ``truncated``
    is true when a bound cut the walk short; ``total_paths`` is then a lower
    bound.
    """

    paths: list[TraversalPath]
    nodes: list[TraversalNode]
    total_paths: int
    truncated: bool

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> TraverseResult:
        return cls(
            **result_metadata(d),
            paths=[TraversalPath.from_dict(p) for p in d.get("paths", [])],
            nodes=[TraversalNode.from_dict(n) for n in d["nodes"]],
            total_paths=d["total_paths"],
            truncated=d["truncated"],
        )


@dataclass
class RelationRecord:
    """The validity, version chain and lifecycle of a relation."""

    confidence: float
    valid_from_unix_nanos: int
    valid_to_unix_nanos: int
    tombstoned: bool
    version: int
    chain_root: str
    extractor_id: int
    extracted_at_unix_nanos: int
    tombstoned_at_unix_nanos: int
    properties: str | None
    superseded_by: str | None
    supersedes: str | None

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> RelationRecord:
        return cls(
            confidence=d["confidence"],
            valid_from_unix_nanos=d["valid_from_unix_nanos"],
            valid_to_unix_nanos=d["valid_to_unix_nanos"],
            tombstoned=d["tombstoned"],
            version=d["version"],
            chain_root=d["chain_root"],
            extractor_id=d["extractor_id"],
            extracted_at_unix_nanos=d["extracted_at_unix_nanos"],
            tombstoned_at_unix_nanos=d["tombstoned_at_unix_nanos"],
            properties=d.get("properties"),
            superseded_by=d.get("superseded_by"),
            supersedes=d.get("supersedes"),
        )


@dataclass
class RelationDetail(HttpMetadata):
    """One relation: its identity, qualification, endpoints in the direction
    the fact reads, and ``record``, its validity and history."""

    relation_id: str
    relation_type: str
    open_label: OpenRelationLabel | None
    symmetric: bool
    evidence: RelationEvidence
    from_entity: str
    #: ``from_entity``'s canonical name; ``None`` when unknown.
    from_name: Optional[str]
    #: ``from_entity``'s open kind (``person``, ``organization``, ...);
    #: ``None`` when unknown.
    from_kind: Optional[str]
    to_entity: str
    #: ``to_entity``'s canonical name; ``None`` when unknown.
    to_name: Optional[str]
    #: ``to_entity``'s open kind; ``None`` when unknown.
    to_kind: Optional[str]
    polarity: Polarity
    modality: Modality
    recurrence: Recurrence
    record: RelationRecord

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> RelationDetail:
        record = RelationRecord.from_dict(d["record"])
        return cls(
            **result_metadata(d),
            **_relation_identity(d),
            from_entity=d["from_entity"],
            from_name=d["from_name"],
            from_kind=d["from_kind"],
            to_entity=d["to_entity"],
            to_name=d["to_name"],
            to_kind=d["to_kind"],
            polarity=Polarity(d["polarity"]),
            modality=Modality(d["modality"]),
            recurrence=Recurrence(d["recurrence"]),
            record=record,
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
    ``bool``, ``blob`` is a lowercase hex ``str``, and ``time`` is a stated
    time in its single ISO 8601 / EDTF form (``"T09:30"``, ``"2026-12-21"``,
    ``"T10:05/T10:19"``) or a repeating time's canonical RFC 5545 rule
    (``"FREQ=MONTHLY;BYDAY=1MO"``), never one of its occurrences. Left as
    :data:`~typing.Any` because the contract genuinely varies it — ``type`` is
    what tells you which you have.
    """

    type: str
    value: Any

    #: Every tag the edge can emit, in contract order.
    TYPES = ("text", "integer", "float", "bool", "unix_nanos", "blob", "time")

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
    #: The entity subject's canonical name; ``None`` for a pending or memory
    #: subject, or when unknown.
    subject_name: Optional[str]
    #: The entity subject's open kind; ``None`` when unknown.
    subject_kind: Optional[str]
    predicate: str
    object: StatementObject
    #: The entity object's canonical name; ``None`` for an object that is not
    #: an entity, or when unknown.
    object_name: Optional[str]
    #: The entity object's open kind; ``None`` when unknown.
    object_kind: Optional[str]
    #: ``positive`` when the claim affirms its object; ``negative`` when it
    #: denies it: a value the subject does not hold (a replaced or ruled-out
    #: value), never to be read as the value the subject has.
    polarity: Polarity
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
    event_at_unix_nanos: int | None
    #: When an event happened as its source states it (``"T10:05"``,
    #: ``"T10:05/T10:19"``, ``"2026-12-21"``), whether or not it names an
    #: instant; ``None`` for a claim that is no event or states no time.
    event_time: Optional[str]
    valid_from_unix_nanos: int | None
    valid_to_unix_nanos: int | None
    assertion_times: tuple[RecallCitedAssertionTime, ...]
    tombstoned: bool
    evidence: list[str]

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
        evidence = d.get("evidence")
        if not isinstance(evidence, list) or any(
            not isinstance(item, str) or not item.isascii() or not item.isdecimal()
            for item in evidence
        ):
            raise ValueError("evidence must be a list of decimal memory ID strings")
        return cls(
            **result_metadata(d),
            statement_id=d["statement_id"],
            kind=d["kind"],
            subject=d["subject"],
            subject_name=d["subject_name"],
            subject_kind=d["subject_kind"],
            predicate=d["predicate"],
            object=StatementObject.from_dict(d["object"]),
            object_name=d["object_name"],
            object_kind=d["object_kind"],
            polarity=Polarity(d["polarity"]),
            confidence=d["confidence"],
            state=d["state"],
            event_at_unix_nanos=d["event_at_unix_nanos"],
            event_time=d.get("event_time"),
            valid_from_unix_nanos=d["valid_from_unix_nanos"],
            valid_to_unix_nanos=d["valid_to_unix_nanos"],
            tombstoned=d["tombstoned"],
            evidence=evidence,
            assertion_times=_cited_assertion_times(d),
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
    """One graph node. ``type_qname`` is an entity's declared type and
    ``entity_kind`` its open kind, each ``None`` where it has none and on every
    other node; ``state`` is a statement node's claim state and ``None`` on
    every other node."""

    id: str
    kind: str
    label: str
    type_qname: str | None
    entity_kind: str | None
    state: ClaimState | None = None

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> GraphNode:
        return cls(
            id=d["id"],
            kind=d["kind"],
            label=d["label"],
            type_qname=d.get("type_qname"),
            entity_kind=d.get("entity_kind"),
            state=_optional(d, "state", lambda state: decode(ClaimState, state)),
        )


@dataclass(frozen=True)
class GraphStatement:
    """The statement a ``fact`` or ``has_statement`` edge projects."""

    statement_id: str
    #: The predicate's registry qname.
    predicate: str
    state: ClaimState
    #: ``NEGATIVE``: the source denies the claim; it is never a value of its
    #: subject.
    polarity: Polarity

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> GraphStatement:
        return cls(
            d["statement_id"],
            d["predicate"],
            decode(ClaimState, d["state"]),
            Polarity(d["polarity"]),
        )


@dataclass
class GraphEdge:
    """One graph edge. A ``relation`` edge carries the relation's identity
    (``relation_id`` … ``evidence``) and its three qualifiers; every other edge
    carries a display ``label``. ``fact`` and ``has_statement`` edges also name
    their ``statement``."""

    from_id: str
    to_id: str
    kind: str
    label: str | None = None
    relation_id: str | None = None
    relation_type: str | None = None
    open_label: OpenRelationLabel | None = None
    symmetric: bool | None = None
    evidence: RelationEvidence | None = None
    statement: GraphStatement | None = None
    polarity: Polarity | None = None
    modality: Modality | None = None
    recurrence: Recurrence | None = None

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> GraphEdge:
        polarity, modality = _graph_qualifiers(d)
        statement = _optional(d, "statement", GraphStatement.from_dict)
        if (d["kind"] in ("fact", "has_statement")) != (statement is not None):
            raise ValueError(
                "fact and has_statement graph edges carry their statement, and only they do"
            )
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
            statement=statement,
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


def _list_object(value: object, name: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ValueError(f"{name} must be an object")  # noqa: TRY004 - malformed response field
    return value


def _list_string(value: object, name: str) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{name} must be a string")  # noqa: TRY004 - malformed response field
    return value


def _list_bool(value: object, name: str) -> bool:
    if not isinstance(value, bool):
        raise ValueError(f"{name} must be a boolean")  # noqa: TRY004 - malformed response field
    return value


def _list_uint(value: object, name: str) -> int:
    if type(value) is not int or not 0 <= value < 1 << 64:
        raise ValueError(f"{name} must be an unsigned 64-bit integer")
    return value


def _list_salience(value: object, name: str) -> float:
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not -float_info.max <= value <= float_info.max
    ):
        raise ValueError(f"{name} must be a finite number")
    return float(value)


def _list_choice(value: object, name: str, choices: tuple[str, ...]) -> str:
    if not isinstance(value, str) or value not in choices:
        raise ValueError(f"{name} must be one of {', '.join(choices)}")
    return value


@dataclass(frozen=True)
class MemoryListLifecycle:
    state: str
    superseded_by: Optional[str] = None
    forgotten_at: Optional[int] = None
    restore_until: Optional[int] = None

    @classmethod
    def from_dict(cls, value: object) -> MemoryListLifecycle:
        d = _list_object(value, "lifecycle")
        state = _list_choice(
            d.get("state"), "lifecycle.state", ("current", "superseded", "forgotten")
        )
        if state == "superseded":
            return cls(
                state, superseded_by=_list_string(d.get("superseded_by"), "lifecycle.superseded_by")
            )
        if state == "forgotten":
            return cls(
                state,
                forgotten_at=_list_uint(d.get("forgotten_at"), "lifecycle.forgotten_at"),
                restore_until=_list_uint(d["restore_until"], "lifecycle.restore_until")
                if "restore_until" in d
                else None,
            )
        return cls(state)


@dataclass(frozen=True)
class MemoryRowCounts:
    statements: int
    entities: int
    people: int
    relations: int
    links_in: int
    links_out: int

    @classmethod
    def from_dict(cls, value: object) -> MemoryRowCounts:
        d = _list_object(value, "counts.value")
        return cls(
            statements=_list_uint(d.get("statements"), "counts.value.statements"),
            entities=_list_uint(d.get("entities"), "counts.value.entities"),
            people=_list_uint(d.get("people"), "counts.value.people"),
            relations=_list_uint(d.get("relations"), "counts.value.relations"),
            links_in=_list_uint(d.get("links_in"), "counts.value.links_in"),
            links_out=_list_uint(d.get("links_out"), "counts.value.links_out"),
        )


_MEMORY_LIST_PIPELINE_STAGES = (
    "embedding",
    "extraction",
    "entity_resolution",
    "statement_indexing",
    "lexical_publication",
    "statement_vectors",
    "auto_edges",
    "temporal_edges",
)


_MEMORY_LIST_PIPELINE_CAUSES = (
    "permanent_provider_failure",
    "retry_exhausted",
    "publication_failed",
    "invalid_data",
)


@dataclass(frozen=True)
class MemoryListPipeline:
    state: str
    stage: Optional[str] = None
    cause: Optional[str] = None
    reason: Optional[UnknownReason] = None

    @classmethod
    def from_dict(cls, value: object) -> MemoryListPipeline:
        d = _list_object(value, "pipeline")
        state = _list_choice(
            d.get("state"), "pipeline.state", ("settled", "processing", "failed", "unknown")
        )
        if state == "unknown":
            return cls(state, reason=_list_unknown_reason(d.get("reason"), "pipeline.reason"))
        stage = None
        if state == "failed" or (state == "processing" and "stage" in d):
            stage = _list_choice(d.get("stage"), "pipeline.stage", _MEMORY_LIST_PIPELINE_STAGES)
        if state == "failed":
            return cls(
                state,
                stage,
                _list_choice(d.get("cause"), "pipeline.cause", _MEMORY_LIST_PIPELINE_CAUSES),
            )
        return cls(state, stage)


def _list_unknown_reason(value: object, name: str) -> UnknownReason:
    if value == "rebuilding":
        return "rebuilding"
    if value == "unavailable":
        return "unavailable"
    raise ValueError(f"{name} must be rebuilding or unavailable")


@dataclass(frozen=True)
class MemoryListSource:
    client_request_id: Optional[str]
    key_id: Optional[str]

    @classmethod
    def from_dict(cls, value: object) -> MemoryListSource:
        d = _list_object(value, "source")
        return cls(
            client_request_id=_list_string(d["client_request_id"], "source.client_request_id")
            if "client_request_id" in d
            else None,
            key_id=_list_string(d["key_id"], "source.key_id") if "key_id" in d else None,
        )


def _memory_row_counts(value: object) -> Known[MemoryRowCounts]:
    counts = _list_object(value, "counts")
    counts_state = _list_choice(counts.get("state"), "counts.state", ("exact", "unknown"))
    return (
        KnownExact(MemoryRowCounts.from_dict(counts.get("value")))
        if counts_state == "exact"
        else KnownUnknown(_list_unknown_reason(counts.get("reason"), "counts.reason"))
    )


# --- memory listing --------------------------------------------------------


@dataclass
class MemoryListItem:
    memory_id: str
    text: str
    kind: MemoryKind
    speaker: Optional[str]
    space_id: str
    #: ``None`` for a sessionless memory.
    session_id: Optional[int]
    session_ordinal: Optional[int]
    lifecycle: MemoryListLifecycle
    #: Brain ingestion time in Unix nanoseconds.
    ingested_at: int
    #: Source creation time at its stated precision, when known.
    created_at: CreatedAt | None
    salience_now: float
    salience_initial: float
    counts: Known[MemoryRowCounts]
    pipeline: MemoryListPipeline
    source: Optional[MemoryListSource] = None

    @classmethod
    def from_dict(cls, value: object) -> MemoryListItem:
        d = _list_object(value, "data item")
        speaker = d.get("speaker")
        ordinal = d.get("session_ordinal")
        return cls(
            memory_id=_list_string(d.get("memory_id"), "memory_id"),
            text=_list_string(d.get("text"), "text"),
            kind=decode(MemoryKind, _list_string(d.get("kind"), "kind")),
            speaker=None if speaker is None else _list_string(speaker, "speaker"),
            space_id=_list_string(d.get("space_id"), "space_id"),
            session_id=_optional_decimal_uint(d.get("session_id"), "session_id"),
            session_ordinal=None if ordinal is None else _list_uint(ordinal, "session_ordinal"),
            lifecycle=MemoryListLifecycle.from_dict(d.get("lifecycle")),
            ingested_at=_decimal_uint(d.get("ingested_at"), "ingested_at"),
            created_at=_optional(d, "created_at", CreatedAt.from_dict),
            salience_now=_list_salience(d.get("salience_now"), "salience_now"),
            salience_initial=_list_salience(d.get("salience_initial"), "salience_initial"),
            counts=_memory_row_counts(d.get("counts")),
            pipeline=MemoryListPipeline.from_dict(d.get("pipeline")),
            source=MemoryListSource.from_dict(d["source"]) if "source" in d else None,
        )


class MemoryListTotalExactness(str, Enum):
    EXACT = "exact"
    ESTIMATE = "estimate"
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class MemoryListTotal:
    exactness: MemoryListTotalExactness
    value: Optional[int]

    @classmethod
    def from_dict(cls, d: object) -> MemoryListTotal:
        if not isinstance(d, dict):
            raise ValueError("meta.total must be an object")  # noqa: TRY004 - malformed response field
        try:
            exactness = MemoryListTotalExactness(d.get("exactness"))
        except ValueError as exc:
            raise ValueError("meta.total.exactness must be exact, estimate, or unknown") from exc
        if exactness is MemoryListTotalExactness.UNKNOWN:
            if "value" in d:
                raise ValueError("meta.total.value must be absent for an unknown total")
            return cls(exactness, None)

        value = d.get("value")
        if type(value) is not int or value < 0:
            raise ValueError("meta.total.value must be a non-negative integer")
        return cls(exactness, value)


@dataclass
class MemoryListMeta:
    next_cursor: Optional[str]
    total: MemoryListTotal
    scanned_through: Optional[int]

    @classmethod
    def from_dict(cls, value: object) -> MemoryListMeta:
        meta = _list_object(value, "meta")
        return cls(
            next_cursor=_list_string(meta["next_cursor"], "meta.next_cursor")
            if "next_cursor" in meta
            else None,
            total=MemoryListTotal.from_dict(meta.get("total")),
            scanned_through=_list_uint(meta["scanned_through"], "meta.scanned_through")
            if "scanned_through" in meta
            else None,
        )


@dataclass
class MemoryListPage(HttpMetadata):
    data: list[MemoryListItem]
    meta: MemoryListMeta

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> MemoryListPage:
        data = d.get("data")
        if not isinstance(data, list):
            raise ValueError("data must be a list")  # noqa: TRY004 - malformed response field
        meta = MemoryListMeta.from_dict(d.get("meta"))
        return cls(
            **result_metadata(d),
            data=[MemoryListItem.from_dict(item) for item in data],
            meta=meta,
        )


def _memory_read_items(value: object, name: str) -> list[Any]:
    if not isinstance(value, list):
        raise ValueError(f"{name} must be a list")  # noqa: TRY004 - malformed response field
    return value


@dataclass
class MemoryPipelineStageRecord:
    stage: str
    state: str
    attempt: int
    at: Optional[int]
    cause: Optional[str]
    #: When the stage became runnable in this attempt; ``at - queued_at`` is its
    #: span, waiting included. ``None`` when no queue time was recorded.
    queued_at: Optional[int] = None

    @classmethod
    def from_dict(cls, value: object) -> MemoryPipelineStageRecord:
        d = _list_object(value, "pipeline stage")
        state = _list_choice(
            d.get("state"),
            "pipeline stage state",
            ("queued", "started", "retrying", "completed", "failed", "skipped"),
        )
        at = d.get("at")
        return cls(
            stage=_list_choice(d.get("stage"), "pipeline stage", _MEMORY_LIST_PIPELINE_STAGES),
            state=state,
            attempt=_list_uint(d.get("attempt"), "pipeline stage attempt"),
            at=None if at is None else _list_uint(at, "pipeline stage at"),
            cause=_list_choice(d.get("cause"), "pipeline stage cause", _MEMORY_LIST_PIPELINE_CAUSES)
            if state == "failed"
            else None,
            queued_at=_optional(
                d, "queued_at", lambda v: _list_uint(v, "pipeline stage queued_at")
            ),
        )


@dataclass
class MemoryPipelineDetail:
    #: The attempt ended with all required work complete.
    settled: bool
    #: The attempt ended with nothing outstanding and a failed stage; only an
    #: operator repair continues the write.
    halted: bool
    stages: list[MemoryPipelineStageRecord]

    @classmethod
    def from_dict(cls, value: object) -> MemoryPipelineDetail:
        d = _list_object(value, "pipeline")
        settled = d.get("settled")
        if not isinstance(settled, bool):
            raise ValueError("pipeline.settled must be a boolean")  # noqa: TRY004 - malformed response field
        halted = d.get("halted")
        if not isinstance(halted, bool):
            raise ValueError("pipeline.halted must be a boolean")  # noqa: TRY004 - malformed response field
        return cls(
            settled=settled,
            halted=halted,
            stages=[
                MemoryPipelineStageRecord.from_dict(stage)
                for stage in _memory_read_items(d.get("stages"), "pipeline.stages")
            ],
        )


@dataclass
class MemoryDetail:
    memory_id: str
    text: str
    kind: MemoryKind
    speaker: Optional[str]
    space_id: str
    #: ``None`` for a sessionless memory.
    session_id: Optional[int]
    session_ordinal: Optional[int]
    lifecycle: MemoryListLifecycle
    #: Brain ingestion time in Unix nanoseconds.
    ingested_at: int
    #: Source creation time at its stated precision, when known.
    created_at: CreatedAt | None
    salience_now: float
    salience_initial: float
    counts: Known[MemoryRowCounts]
    text_len: int
    lsn: int
    stored_at: int
    supersedes: Optional[str]
    superseded_by: Optional[str]
    restore_until: Optional[int]
    pipeline: Optional[MemoryPipelineDetail]
    source: Optional[MemoryListSource]

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> MemoryDetail:
        speaker = d.get("speaker")
        ordinal = d.get("session_ordinal")
        pipeline = d.get("pipeline")
        return cls(
            memory_id=_list_string(d.get("memory_id"), "memory_id"),
            text=_list_string(d.get("text"), "text"),
            kind=decode(MemoryKind, _list_string(d.get("kind"), "kind")),
            speaker=None if speaker is None else _list_string(speaker, "speaker"),
            space_id=_list_string(d.get("space_id"), "space_id"),
            session_id=_optional_decimal_uint(d.get("session_id"), "session_id"),
            session_ordinal=None if ordinal is None else _list_uint(ordinal, "session_ordinal"),
            lifecycle=MemoryListLifecycle.from_dict(d.get("lifecycle")),
            ingested_at=_decimal_uint(d.get("ingested_at"), "ingested_at"),
            created_at=_optional(d, "created_at", CreatedAt.from_dict),
            salience_now=_list_salience(d.get("salience_now"), "salience_now"),
            salience_initial=_list_salience(d.get("salience_initial"), "salience_initial"),
            counts=_memory_row_counts(d.get("counts")),
            text_len=_list_uint(d.get("text_len"), "text_len"),
            lsn=_decimal_uint(d["lsn"], "lsn"),
            stored_at=_list_uint(d.get("stored_at"), "stored_at"),
            supersedes=_list_string(d["supersedes"], "supersedes") if "supersedes" in d else None,
            superseded_by=_list_string(d["superseded_by"], "superseded_by")
            if "superseded_by" in d
            else None,
            restore_until=_list_uint(d["restore_until"], "restore_until")
            if "restore_until" in d
            else None,
            pipeline=None if pipeline is None else MemoryPipelineDetail.from_dict(pipeline),
            source=MemoryListSource.from_dict(d["source"]) if "source" in d else None,
        )


@dataclass(kw_only=True)
class MemorySimilarItem(MemoryListItem):
    score: float

    @classmethod
    def from_dict(cls, value: object) -> MemorySimilarItem:
        d = _list_object(value, "similar item")
        return cls(
            **vars(MemoryListItem.from_dict(d)), score=_list_salience(d.get("score"), "score")
        )


@dataclass
class MemorySimilarMeta:
    incomplete: bool

    @classmethod
    def from_dict(cls, value: object) -> MemorySimilarMeta:
        meta = _list_object(value, "meta")
        incomplete = meta.get("incomplete")
        if not isinstance(incomplete, bool):
            raise ValueError("meta.incomplete must be a boolean")  # noqa: TRY004 - malformed response field
        return cls(incomplete=incomplete)


@dataclass
class MemorySimilarResult(HttpMetadata):
    data: list[MemorySimilarItem]
    meta: MemorySimilarMeta

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> MemorySimilarResult:
        meta = MemorySimilarMeta.from_dict(d.get("meta"))
        return cls(
            **result_metadata(d),
            data=[
                MemorySimilarItem.from_dict(item)
                for item in _memory_read_items(d.get("data"), "data")
            ],
            meta=meta,
        )


class MemoryHistoryChange(str, Enum):
    STORED = "stored"
    FACT_ADDED = "fact_added"
    FACT_SUPERSEDED = "fact_superseded"
    FACT_RETRACTED = "fact_retracted"
    RELATION_ADDED = "relation_added"
    RELATION_SUPERSEDED = "relation_superseded"
    LINKED = "linked"
    UNLINKED = "unlinked"
    SUPERSEDED = "superseded"
    FORGOTTEN = "forgotten"
    RESTORED = "restored"
    REEXTRACTED = "reextracted"


@dataclass
class MemoryHistoryEntry:
    at: int
    change: MemoryHistoryChange
    object_id: Optional[str]
    by_memory: Optional[str]
    #: The subject a ``subject`` change acted as.
    actor: Optional[str]
    #: ``extraction`` or ``subject``; ``None`` when no actor was recorded.
    actor_kind: Optional[str] = None

    @classmethod
    def from_dict(cls, value: object) -> MemoryHistoryEntry:
        d = _list_object(value, "history entry")
        return cls(
            at=_list_uint(d.get("at"), "history entry at"),
            change=MemoryHistoryChange(d.get("change")),
            object_id=_list_string(d["object_id"], "object_id") if "object_id" in d else None,
            by_memory=_list_string(d["by_memory"], "by_memory") if "by_memory" in d else None,
            actor=_list_string(d["actor"], "actor") if "actor" in d else None,
            actor_kind=_optional(
                d,
                "actor_kind",
                lambda v: _list_choice(v, "history actor_kind", ("extraction", "subject")),
            ),
        )


@dataclass
class MemoryHistoryMeta:
    next_cursor: Optional[str]
    truncated_before: Optional[int]

    @classmethod
    def from_dict(cls, value: object) -> MemoryHistoryMeta:
        meta = _list_object(value, "meta")
        return cls(
            next_cursor=_list_string(meta["next_cursor"], "meta.next_cursor")
            if "next_cursor" in meta
            else None,
            truncated_before=_list_uint(meta["truncated_before"], "meta.truncated_before")
            if "truncated_before" in meta
            else None,
        )


@dataclass
class MemoryHistoryResult(HttpMetadata):
    data: list[MemoryHistoryEntry]
    meta: MemoryHistoryMeta

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> MemoryHistoryResult:
        meta = MemoryHistoryMeta.from_dict(d.get("meta"))
        return cls(
            **result_metadata(d),
            data=[
                MemoryHistoryEntry.from_dict(item)
                for item in _memory_read_items(d.get("data"), "data")
            ],
            meta=meta,
        )


class MemoryRelatedGroupKind(str, Enum):
    SHARED_ENTITY = "shared_entity"
    SHARED_RELATION = "shared_relation"
    CONTRADICTS = "contradicts"
    SUPERSEDES = "supersedes"
    SUPERSEDED_BY = "superseded_by"
    SAME_EXCHANGE = "same_exchange"


@dataclass
class MemoryRelatedItem(MemoryListItem):
    """One related memory, listed once per group. ``via`` holds every entity or
    relation-pair id the memory shares with the anchor memory in a shared
    group; it is empty in the other groups."""

    via: list[str] = field(default_factory=list)

    @classmethod
    def from_dict(cls, value: object) -> MemoryRelatedItem:
        d = _list_object(value, "related item")
        via = d.get("via")
        if not isinstance(via, list):
            raise ValueError("via must be a list")  # noqa: TRY004 - malformed response field
        return cls(
            **vars(MemoryListItem.from_dict(d)),
            via=[_list_string(shared, "via") for shared in via],
        )


@dataclass
class MemoryRelatedGroup:
    """One related group. ``count`` counts distinct related memories when
    ``count_exact``; otherwise it is the group's evidence pair count, an upper
    bound on them."""

    group: MemoryRelatedGroupKind
    count: int
    count_exact: bool
    items: list[MemoryRelatedItem]
    next_cursor: Optional[str]

    @classmethod
    def from_dict(cls, value: object) -> MemoryRelatedGroup:
        d = _list_object(value, "related group")
        return cls(
            group=MemoryRelatedGroupKind(d.get("group")),
            count=_list_uint(d.get("count"), "count"),
            count_exact=_list_bool(d.get("count_exact"), "count_exact"),
            items=[
                MemoryRelatedItem.from_dict(item)
                for item in _memory_read_items(d.get("items"), "items")
            ],
            next_cursor=_list_string(d["next_cursor"], "next_cursor")
            if "next_cursor" in d
            else None,
        )


@dataclass
class MemoryRelatedMeta:
    @classmethod
    def from_dict(cls, value: object) -> MemoryRelatedMeta:
        _list_object(value, "meta")
        return cls()


@dataclass
class MemoryRelatedResult(HttpMetadata):
    data: list[MemoryRelatedGroup]
    meta: MemoryRelatedMeta

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> MemoryRelatedResult:
        meta = MemoryRelatedMeta.from_dict(d.get("meta"))
        return cls(
            **result_metadata(d),
            data=[
                MemoryRelatedGroup.from_dict(group)
                for group in _memory_read_items(d.get("data"), "data")
            ],
            meta=meta,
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
    #: Whether the relation holds the same with its participants swapped.
    symmetric: bool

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
            symmetric=_list_bool(d["symmetric"], "symmetric"),
        )


@dataclass(frozen=True)
class AssertionTimeExplanation:
    precision: str
    anchor: str | None
    #: The clock relative expressions resolved against; ``None`` when the
    #: cited segments state different said-at times.
    reference: ReferenceBasis | None = None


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
    #: How the time repeats, as a canonical RFC 5545 recurrence rule
    #: (``FREQ=MONTHLY;BYDAY=1MO``). A repeating time names no single calendar
    #: date: its value is absent, a time of day, a month or year, or the period
    #: the rule holds over. ``None`` for a time that does not repeat.
    rule: str | None = None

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
            rule=d.get("rule"),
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


def _quantity_bound(value: object) -> QuantityBound:
    for bound in get_args(QuantityBound):
        if value == bound:
            return cast("QuantityBound", bound)
    raise ValueError(f"unknown quantity bound: {value!r}")


@dataclass(frozen=True)
class Quantity:
    value: QuantityValue
    unit: QuantityUnit
    property: str
    of: QuantityOf | None
    bound: QuantityBound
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
            bound=_quantity_bound(d["bound"]),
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


class ComposerResolution(TypedDict):
    """The composer named the referent and the filler is its entity."""

    basis: Literal["composer"]


class IdentityResolution(TypedDict):
    """An identity rule bound the words to an entity the composer named otherwise."""

    basis: Literal["identity"]
    rule: IdentityRule


class UnresolvedResolution(TypedDict):
    """The filler denotes the cited words, a kind, or a generic mention."""

    basis: Literal["generic"]


#: How a filler's referent was decided, tagged by ``basis``.
ReferenceResolution = Union[
    DeclaredBasis, ComposerResolution, IdentityResolution, UnresolvedResolution
]


def _reference_resolution(d: dict[str, Any]) -> ReferenceResolution:
    basis = d["basis"]
    if basis == "declared":
        return DeclaredBasis(basis="declared", agent=decode(DeclaredAgent, d["agent"]))
    if basis == "composer":
        return ComposerResolution(basis="composer")
    if basis == "identity":
        return IdentityResolution(basis="identity", rule=decode(IdentityRule, d["rule"]))
    if basis == "generic":
        return UnresolvedResolution(basis="generic")
    raise ValueError(f"unknown reference basis: {basis!r}")


@dataclass(frozen=True)
class FillerReference:
    """A filler's reference record: the words it cites, the composer's label
    for them, and how their referent was decided."""

    #: The cited words; ``None`` when the composer cites none (an implied
    #: subject).
    span: Span | None
    label: ReferenceLabel
    resolution: ReferenceResolution

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> FillerReference:
        return cls(
            span=_optional(d, "span", lambda span: Span(**span)),
            label=decode(ReferenceLabel, d["label"]),
            resolution=_reference_resolution(d["resolution"]),
        )


@dataclass(frozen=True)
class AssertionFiller:
    slot: str
    value: AssertionValue
    citation: AssertionCitation
    schema_role: str | None
    #: The composer's label for the filler's words and how their referent was
    #: decided; ``None`` when the composer labels no words for it.
    reference: FillerReference | None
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
            reference=_optional(d, "reference", FillerReference.from_dict),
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
    basis: Literal["stated", "observed", "reported", "recorded", "inferred", "shared"]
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


def _assertion_property(d: dict[str, Any]) -> AssertionProperty:
    return AssertionProperty(name=d["name"], values=d["values"])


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
    #: The property of the subject whose value the object states; ``None``
    #: when the assertion states none.
    property: AssertionProperty | None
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
            property=_optional(d, "property", _assertion_property),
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
        return cls(ordinal, {"rejected": decode_compose_refusal(outcome["rejected"])})


class ComposeRejection(TypedDict):
    compose_rejected: ComposeReason


PlainAdmissionReason = Literal[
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
    "self_relation",
]
"""Why admission dropped a decoded fact. ``self_relation`` refuses a fact whose
two entity-valued roles bind the same entity from the same cited words; it
counts with the facts refused."""
AdmissionReason = PlainAdmissionReason | ComposeRejection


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
            reason: AdmissionReason = outcome["dropped"]
            if isinstance(reason, str):
                if reason not in get_args(PlainAdmissionReason):
                    raise ValueError(f"unknown admission reason: {reason!r}")
            elif not isinstance(reason, dict) or (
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
    #: The referring roles decoded facts kept open, by ordinal and path.
    opened: ReceiptRows[OpenedRoleView]

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> ComposeReceipt:
        return cls(
            used=ReceiptRows.from_dict(d["used"], lambda id_: _uint(id_, 32, "finding id")),
            unused=ReceiptRows.from_dict(d["unused"], lambda id_: _uint(id_, 32, "finding id")),
            outcomes=ReceiptRows.from_dict(d["outcomes"], ComposeReceiptRow.from_dict),
            opened=ReceiptRows.from_dict(d["opened"], decode_opened_role),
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
#: ``declined``: the provider served the call but the model's reply holds no
#: composition; the memory settles with no facts from that window.
ComposeFailure = Literal[
    "deferred",
    "deadline",
    "provider",
    "unavailable",
    "invalid_output",
    "limit_exceeded",
    "declined",
]
AdmitFailure = Literal["deferred", "deadline", "stale_attempt", "owner_refused"]


class ExtractionStageFailed(TypedDict):
    failed: DetectionFailure


class ComposeStageFailed(TypedDict):
    failed: ComposeFailure


class AdmitStageFailed(TypedDict):
    failed: AdmitFailure


class DetectStageCompleted(TypedDict):
    completed: DetectReceipt


class ComposeStageCompleted(TypedDict):
    completed: ComposeReceipt


class AdmitStageCompleted(TypedDict):
    completed: AdmitReceipt


DetectReceiptView = Literal["not_run"] | ExtractionStageFailed | DetectStageCompleted
ComposeReceiptView = Literal["not_run"] | ComposeStageFailed | ComposeStageCompleted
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
            or (
                "next" in d
                and (
                    len(rows) == total
                    or not isinstance(next_cursor, str)
                    or re.fullmatch(r"[A-Za-z0-9_-]+", next_cursor) is None
                )
            )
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
    #: The referring roles decoded facts kept open: bounded receipt rows, not
    #: an inspect page.
    opened: ReceiptRows[OpenedRoleView]

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> InspectComposeReceipt:
        return cls(
            used=InspectPage.from_dict(d["used"], lambda id_: _uint(id_, 32, "finding id")),
            unused=InspectPage.from_dict(d["unused"], lambda id_: _uint(id_, 32, "finding id")),
            outcomes=InspectPage.from_dict(d["outcomes"], ComposeReceiptRow.from_dict),
            opened=ReceiptRows.from_dict(d["opened"], decode_opened_role),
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
InspectComposeReceiptView = Literal["not_run"] | ComposeStageFailed | InspectComposeStageCompleted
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
            detect=cast(
                "InspectDetectReceiptView",
                _receipt_stage(d["detect"], InspectDetectReceipt.from_dict),
            ),
            compose=cast(
                "InspectComposeReceiptView",
                _receipt_stage(d["compose"], InspectComposeReceipt.from_dict),
            ),
            admit=cast(
                "InspectAdmitReceiptView", _receipt_stage(d["admit"], InspectAdmitReceipt.from_dict)
            ),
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
            lsn=_decimal_uint(d.get("lsn"), "lsn"),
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
    direction: Literal["incoming", "outgoing"]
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


InspectSectionName = Literal[
    "statements", "entities", "relations", "links", "questions", "keywords", "indexing", "exchange"
]


InspectItem = TypeVar("InspectItem")


@dataclass
class InspectSection(Generic[InspectItem]):
    items: list[InspectItem]
    total: int | None
    truncated: bool

    @classmethod
    def from_dict(
        cls, d: object, name: InspectSectionName, decode_item: Callable[[Any], InspectItem]
    ) -> InspectSection[InspectItem]:
        path = f"sections.{name}"
        if not isinstance(d, dict):
            raise ValueError(f"{path} must be an object")  # noqa: TRY004 - malformed response field
        items = d.get("items")
        if not isinstance(items, list):
            raise ValueError(f"{path}.items must be an array")  # noqa: TRY004 - malformed response field
        total = d.get("total")
        if "total" not in d or (total is not None and (type(total) is not int or total < 0)):
            raise ValueError(f"{path}.total must be an unsigned integer or null")
        truncated = d.get("truncated")
        if not isinstance(truncated, bool):
            raise ValueError(f"{path}.truncated must be a boolean")  # noqa: TRY004 - malformed response field
        return cls(items=[decode_item(item) for item in items], total=total, truncated=truncated)


@dataclass
class InspectTextRange:
    start: int
    end: int


@dataclass
class InspectStatement:
    id: str
    subject: str
    predicate: str
    object: StatementObject
    #: ``negative`` for a value the memory denies or replaces: the subject
    #: does not hold it.
    polarity: Polarity
    kind: str
    confidence: float
    state: ClaimState
    valid_from: int | None
    valid_to: int | None
    assertion_times: tuple[RecallCitedAssertionTime, ...]
    superseded_by: str | None
    templated_questions: list[str]

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> InspectStatement:
        return cls(
            id=d["id"],
            subject=d["subject"],
            predicate=d["predicate"],
            object=StatementObject.from_dict(d["object"]),
            polarity=Polarity(d["polarity"]),
            kind=d["kind"],
            confidence=d["confidence"],
            state=decode(ClaimState, d["state"]),
            valid_from=d["valid_from"],
            valid_to=d["valid_to"],
            assertion_times=_cited_assertion_times(d),
            superseded_by=d["superseded_by"],
            templated_questions=d["templated_questions"],
        )


@dataclass
class InspectEntity:
    id: str
    name: str | None
    type_qname: str
    #: The entity's open kind (``person``, ``organization``, ``place``,
    #: ``thing`` or a user detection label); ``None`` when no labelled
    #: evidence named it.
    kind: str | None
    aliases: list[str]


@dataclass
class InspectRelation:
    id: str
    subject: str
    predicate: str
    object: str
    valid_from: int | None
    valid_to: int | None
    assertion_times: tuple[RecallCitedAssertionTime, ...]
    state: Literal["active", "superseded", "tombstoned"]
    #: ``NEGATIVE``: the source denies the relation.
    polarity: Polarity

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> InspectRelation:
        return cls(
            **{
                **d,
                "polarity": Polarity(d["polarity"]),
                "assertion_times": _cited_assertion_times(d),
            }
        )


@dataclass
class InspectQuestion:
    ordinal: int
    text: str
    source: Literal["hyde", "turn"]
    answer_range: InspectTextRange | None

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> InspectQuestion:
        answer_range = d.get("answer_range")
        return cls(
            ordinal=d["ordinal"],
            text=d["text"],
            source=d["source"],
            answer_range=None if answer_range is None else InspectTextRange(**answer_range),
        )


@dataclass
class InspectKeyword:
    field: str
    term: str
    ranges: list[InspectTextRange]

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> InspectKeyword:
        return cls(
            field=d["field"],
            term=d["term"],
            ranges=[InspectTextRange(**span) for span in d["ranges"]],
        )


@dataclass
class InspectIndex:
    index: Literal["text", "meaning", "question", "graph", "relationship_search"]
    state: Literal["settled", "processing", "failed", "unknown"]
    at: int | None
    #: What the index holds for this memory, shaped by ``index`` (``terms`` and
    #: ``fields``, ``dims``, ``questions``, ``entities`` and ``relations``, or
    #: ``links``); present once the index is settled.
    holds: dict[str, int] | None = None


@dataclass
class MemoryInspectSections:
    links: InspectSection[MemoryEdge]
    statements: InspectSection[InspectStatement] | None = None
    entities: InspectSection[InspectEntity] | None = None
    relations: InspectSection[InspectRelation] | None = None
    questions: InspectSection[InspectQuestion] | None = None
    keywords: InspectSection[InspectKeyword] | None = None
    indexing: InspectSection[InspectIndex] | None = None
    exchange: InspectSection[ExchangeMember] | None = None

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> MemoryInspectSections:
        def optional_section(
            name: InspectSectionName, decode_item: Callable[[Any], InspectItem]
        ) -> InspectSection[InspectItem] | None:
            if name not in d:
                return None
            return InspectSection.from_dict(d[name], name, decode_item)

        return cls(
            links=InspectSection.from_dict(d.get("links"), "links", MemoryEdge.from_dict),
            statements=optional_section("statements", InspectStatement.from_dict),
            entities=optional_section("entities", lambda row: InspectEntity(**row)),
            relations=optional_section("relations", InspectRelation.from_dict),
            questions=optional_section("questions", InspectQuestion.from_dict),
            keywords=optional_section("keywords", InspectKeyword.from_dict),
            indexing=optional_section("indexing", lambda row: InspectIndex(**row)),
            exchange=optional_section("exchange", ExchangeMember.from_dict),
        )


@dataclass
class MemoryInspect(HttpMetadata):
    """``memory_inspect`` result: the memory's available anatomy, the sections
    still pending and, on traced reads, its source context and one page per
    assertion and receipt collection.

    There is no ``found`` flag: the edge answers an unknown (or another
    tenant's) id with ``404``, which surfaces here as a ``BrainHttpError``.
    """

    memory_id: str
    text: str
    sections: MemoryInspectSections
    pending: list[InspectSectionName]
    vector: list[float] | None = None
    source_context: SourceContext | None = None
    assertion_inspect: AssertionInspectView | None = None

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> MemoryInspect:
        return cls(
            **result_metadata(d),
            memory_id=d["memory_id"],
            text=d["text"],
            sections=MemoryInspectSections.from_dict(d["sections"]),
            pending=d["pending"],
            vector=d.get("vector"),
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
class ListSpacesMeta:
    #: Absent on the last page; a page can be short, even empty, and still carry one.
    next_cursor: Optional[str]
    #: ``False`` when the listing covered only the caller's shard. Treat a
    #: ``False`` as partial: concluding a space is gone from an incomplete
    #: listing is the failure this field exists to prevent.
    cross_shard_complete: bool

    @classmethod
    def from_dict(cls, value: object) -> ListSpacesMeta:
        meta = _list_object(value, "meta")
        return cls(
            next_cursor=_page_next_cursor(meta),
            cross_shard_complete=_list_bool(
                meta.get("cross_shard_complete"), "meta.cross_shard_complete"
            ),
        )


@dataclass
class ListSpacesResult(HttpMetadata):
    """One cursor page of the caller's namespace's spaces, in its stable space order."""

    data: list[SpaceSummary]
    meta: ListSpacesMeta

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> ListSpacesResult:
        meta = ListSpacesMeta.from_dict(d.get("meta"))
        return cls(
            **result_metadata(d),
            data=[SpaceSummary.from_dict(s) for s in _memory_read_items(d.get("data"), "data")],
            meta=meta,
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


@dataclass(frozen=True)
class CountUnindexed:
    """A count for which the space has no index."""


Count = Union[KnownExact[int], CountUnindexed]


def _census_uint(value: object, field: str) -> int:
    if type(value) is not int or value < 0:
        raise ValueError(f"{field} must be a non-negative integer")
    return value


def _count(data: dict[str, Any], key: str, group: str) -> Count:
    count = data.get(key)
    field = f"{group}.{key}"
    if isinstance(count, dict):
        if count.keys() == {"exactness", "value"} and count["exactness"] == "exact":
            return KnownExact(_census_uint(count["value"], f"{field}.value"))
        if count == {"exactness": "unindexed"}:
            return CountUnindexed()
    raise ValueError(f"{field}.exactness must be exact with a value or unindexed")


@dataclass
class SpaceCounts:
    memories: Count
    entities: Count
    relations: Count
    sessions: Count
    statements: Count
    forgotten: Count

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> SpaceCounts:
        return cls(
            memories=_count(d, "memories", "counts"),
            entities=_count(d, "entities", "counts"),
            relations=_count(d, "relations", "counts"),
            sessions=_count(d, "sessions", "counts"),
            statements=_count(d, "statements", "counts"),
            forgotten=_count(d, "forgotten", "counts"),
        )


@dataclass
class MemoryKindCounts:
    episodic: Count
    semantic: Count
    consolidated: Count

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> MemoryKindCounts:
        return cls(
            episodic=_count(d, "episodic", "by_kind"),
            semantic=_count(d, "semantic", "by_kind"),
            consolidated=_count(d, "consolidated", "by_kind"),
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
            records=_census_uint(d.get("records"), "stored_bytes.records"),
            vectors=_census_uint(d.get("vectors"), "stored_bytes.vectors"),
            lexical=_census_uint(d.get("lexical"), "stored_bytes.lexical"),
            graph=_census_uint(d.get("graph"), "stored_bytes.graph"),
        )


@dataclass
class SpaceState(HttpMetadata):
    """A space's counts, logical bytes, and extraction mode."""

    counts: Known[SpaceCounts]
    by_kind: Known[MemoryKindCounts]
    stored_bytes: Known[StoreClassBytes]
    #: Advances whenever the space's statistics are recomputed.
    stats_epoch: int
    extraction: ExtractionMode

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> SpaceState:
        try:
            extraction = ExtractionMode(d.get("extraction"))
        except ValueError as exc:
            raise ValueError("extraction must be enabled or disabled") from exc
        return cls(
            **result_metadata(d),
            counts=_known(d["counts"], SpaceCounts.from_dict),
            by_kind=_known(d["by_kind"], MemoryKindCounts.from_dict),
            stored_bytes=_known(d["stored_bytes"], StoreClassBytes.from_dict),
            stats_epoch=_census_uint(d.get("stats_epoch"), "stats_epoch"),
            extraction=extraction,
        )


def _status_count(value: object, field_name: str) -> int:
    if type(value) is not int or not 0 <= value < 1 << 64:
        raise ValueError(f"{field_name} must be an unsigned 64-bit integer")
    return value


def _decimal_uint(value: object, field_name: str) -> int:
    if not isinstance(value, str) or not value.isascii() or not value.isdecimal():
        raise ValueError(f"{field_name} must be an unsigned decimal string")
    if len(value) > 1 and value.startswith("0"):
        raise ValueError(f"{field_name} must be a canonical decimal string")
    if len(value) > 20 or (number := int(value)) >= 1 << 64:
        raise ValueError(f"{field_name} exceeds its unsigned 64-bit range")
    return number


def _optional_decimal_uint(value: object, field_name: str) -> Optional[int]:
    return None if value is None else _decimal_uint(value, field_name)


def _decimal_out(value: int, field: str) -> str:
    return str(_status_count(value, field))


def _enum_code(value: object) -> int:
    if type(value) is not int:
        raise ValueError("lifecycle enum code must be an integer")
    return value


def _member(value: object) -> int:
    if type(value) is not int or not 0 <= value < 1 << 32:
        raise ValueError("member must be an unsigned 32-bit integer")
    return value


_LifecycleEnum = TypeVar("_LifecycleEnum", LifecycleStage, LifecycleFailureCause)


_STATUS_STAGES = {stage.name.lower(): stage for stage in LifecycleStage}


_STATUS_CAUSES = {cause.name.lower(): cause for cause in LifecycleFailureCause}


def _lifecycle_name(names: dict[str, _LifecycleEnum], value: object, field: str) -> _LifecycleEnum:
    if not isinstance(value, str) or value not in names:
        raise ValueError(f"{field} must be a known lifecycle name")
    return names[value]


@dataclass(frozen=True)
class SpaceStatusFailure:
    """An accepted write that blocks settlement until repaired."""

    write_lsn: int
    member: int
    stage: LifecycleStage
    cause: LifecycleFailureCause
    #: When the derivation failed, in Unix nanoseconds, when Brain recorded it.
    at_unix_nanos: int | None = None
    #: The memory the failed derivation was deriving, as a decimal string.
    memory_id: str | None = None

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> SpaceStatusFailure:
        at = d.get("at_unix_nanos")
        memory_id = d.get("memory_id")
        return cls(
            write_lsn=_decimal_uint(d["write_lsn"], "write_lsn"),
            member=_member(d["member"]),
            stage=_lifecycle_name(_STATUS_STAGES, d["stage"], "stage"),
            cause=_lifecycle_name(_STATUS_CAUSES, d["cause"], "cause"),
            at_unix_nanos=None if at is None else _status_count(at, "at_unix_nanos"),
            memory_id=None if memory_id is None else _list_string(memory_id, "memory_id"),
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
    #: Every write is settled and no derivation stage has work queued or in
    #: flight, consolidation and schema re-derivation included. Only work started
    #: by a later write or schema change makes it false again.
    quiescent: bool
    #: Writes whose memory still waits for its embedding.
    embedding_pending: int
    extraction_pending: int
    entity_resolution_pending: int
    statement_indexing_pending: int
    lexical_publication_pending: int
    statement_vectors_queued: int
    statement_vectors_in_flight: int
    #: Memories queued for their similarity and temporal links.
    links_pending: int
    auto_edges_pending: int
    temporal_edges_pending: int
    #: Memories queued for consolidation, including those a running pass holds
    #: until it commits.
    consolidation_pending: int
    failed_writes: int
    #: Open entities waiting under the identity keys their referring roles
    #: carried; each resolves whenever identity arrives for one of its keys.
    #: Neither verdict waits for them.
    open_references: int
    #: Open references with a review proposal pending against the confirmed
    #: entities holding their key. Neither verdict waits for them.
    ambiguous_references: int
    #: Referring roles the space's current publications keep as their words
    #: because they carry no key any identity could resolve. They never become
    #: entities and close only when the memory publishes again without them or
    #: is forgotten. Neither verdict waits for them.
    unkeyed_references: int
    #: Facts refused when they were composed, such as a malformed extraction.
    #: They are not failed writes.
    refused_facts: int
    first_failure: SpaceStatusFailure | None
    latest_failure: SpaceStatusFailure | None
    schema_rederivation: SchemaRederivationStatus
    #: Memories queued for embedding and extraction, as the space last measured
    #: them.
    processing_lag: int
    #: The lag the space may reach before new writes wait for it to drain.
    processing_lag_budget: int

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> SpaceStatus:
        settled = d["settled"]
        if type(settled) is not bool:
            raise ValueError("settled must be a boolean")
        quiescent = d["quiescent"]
        if type(quiescent) is not bool:
            raise ValueError("quiescent must be a boolean")
        first = d["first_failure"]
        latest = d["latest_failure"]
        return cls(
            **result_metadata(d),
            accepted_write_lsn=_decimal_uint(d["accepted_write_lsn"], "accepted_write_lsn"),
            settled_through_lsn=_decimal_uint(d["settled_through_lsn"], "settled_through_lsn"),
            settled=settled,
            quiescent=quiescent,
            embedding_pending=_status_count(d["embedding_pending"], "embedding_pending"),
            extraction_pending=_status_count(d["extraction_pending"], "extraction_pending"),
            entity_resolution_pending=_status_count(
                d["entity_resolution_pending"], "entity_resolution_pending"
            ),
            statement_indexing_pending=_status_count(
                d["statement_indexing_pending"], "statement_indexing_pending"
            ),
            lexical_publication_pending=_status_count(
                d["lexical_publication_pending"], "lexical_publication_pending"
            ),
            statement_vectors_queued=_status_count(
                d["statement_vectors_queued"], "statement_vectors_queued"
            ),
            statement_vectors_in_flight=_status_count(
                d["statement_vectors_in_flight"], "statement_vectors_in_flight"
            ),
            links_pending=_status_count(d["links_pending"], "links_pending"),
            auto_edges_pending=_status_count(d["auto_edges_pending"], "auto_edges_pending"),
            temporal_edges_pending=_status_count(
                d["temporal_edges_pending"], "temporal_edges_pending"
            ),
            consolidation_pending=_status_count(
                d["consolidation_pending"], "consolidation_pending"
            ),
            failed_writes=_status_count(d["failed_writes"], "failed_writes"),
            open_references=_status_count(d["open_references"], "open_references"),
            ambiguous_references=_status_count(d["ambiguous_references"], "ambiguous_references"),
            unkeyed_references=_status_count(d["unkeyed_references"], "unkeyed_references"),
            refused_facts=_status_count(d["refused_facts"], "refused_facts"),
            first_failure=None if first is None else SpaceStatusFailure.from_dict(first),
            latest_failure=None if latest is None else SpaceStatusFailure.from_dict(latest),
            schema_rederivation=SchemaRederivationStatus.from_dict(d["schema_rederivation"]),
            processing_lag=_status_count(d["processing_lag"], "processing_lag"),
            processing_lag_budget=_status_count(
                d["processing_lag_budget"], "processing_lag_budget"
            ),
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
            session_id=_decimal_uint(d.get("session_id"), "session_id"),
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
            session_id=_decimal_uint(d.get("session_id"), "session_id"),
            created_at_unix_nanos=d["created_at_unix_nanos"],
            last_active_unix_nanos=d["last_active_unix_nanos"],
            title=d.get("title"),
            memory_count=d["memory_count"],
        )


@dataclass
class ListSessionsMeta:
    #: The id the deployment names the space by, as ``Whoami.space_id``.
    space_id: str
    #: Absent on the last page; a page can be short, even empty, and still carry one.
    next_cursor: Optional[str]

    @classmethod
    def from_dict(cls, value: object) -> ListSessionsMeta:
        meta = _list_object(value, "meta")
        return cls(
            space_id=_list_string(meta.get("space_id"), "meta.space_id"),
            next_cursor=_page_next_cursor(meta),
        )


@dataclass
class ListSessionsResult(HttpMetadata):
    """One cursor page of the caller's space's sessions, most recently active first."""

    data: list[SessionSummary]
    meta: ListSessionsMeta

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> ListSessionsResult:
        meta = ListSessionsMeta.from_dict(d.get("meta"))
        return cls(
            **result_metadata(d),
            data=[SessionSummary.from_dict(s) for s in _memory_read_items(d.get("data"), "data")],
            meta=meta,
        )


@dataclass
class SessionDetail:
    session_id: int
    title: Optional[str]
    memory_count: int
    created_at: int
    last_active: int

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> SessionDetail:
        return cls(
            session_id=_decimal_uint(d["session_id"], "session_id"),
            title=_list_string(d["title"], "title") if "title" in d else None,
            memory_count=_list_uint(d.get("memory_count"), "memory_count"),
            created_at=_list_uint(d.get("created_at"), "created_at"),
            last_active=_list_uint(d.get("last_active"), "last_active"),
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
            session_id=_decimal_uint(d.get("session_id"), "session_id"),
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
class ListExtractorsMeta:
    #: Absent on the last page; a page can be short, even empty, and still carry one.
    next_cursor: Optional[str]

    @classmethod
    def from_dict(cls, value: object) -> ListExtractorsMeta:
        return cls(next_cursor=_page_next_cursor(_list_object(value, "meta")))


@dataclass
class ListExtractorsResult(HttpMetadata):
    """One cursor page of the extractors the caller's scope resolves, by qualified name."""

    data: list[Extractor]
    meta: ListExtractorsMeta

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> ListExtractorsResult:
        meta = ListExtractorsMeta.from_dict(d.get("meta"))
        return cls(
            **result_metadata(d),
            data=[Extractor.from_dict(i) for i in _memory_read_items(d.get("data"), "data")],
            meta=meta,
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
    #: Effective provider API prefix.
    base_url: str
    #: Whether the stored URL passes the deployment's current policy.
    base_url_allowed: bool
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
            base_url_allowed=d["base_url_allowed"],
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


class LlmCredentialVerifyOutcome(str, Enum):
    """Outcome of the provider check."""

    OK = "ok"
    UNAUTHORIZED = "unauthorized"
    NOT_FOUND = "not_found"
    UNREACHABLE = "unreachable"
    REFUSED_BY_POLICY = "refused_by_policy"
    TLS_ERROR = "tls_error"
    TIMEOUT = "timeout"
    RATE_LIMITED = "rate_limited"


@dataclass
class LlmCredentialCheck(HttpMetadata):
    """Result of checking a provider credential."""

    status: LlmCredentialVerifyOutcome
    valid: Optional[bool]
    reason: Optional[str]
    provider: str

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> LlmCredentialCheck:
        return cls(
            **result_metadata(d),
            status=LlmCredentialVerifyOutcome(d["status"]),
            valid=d.get("valid"),
            reason=d.get("reason"),
            provider=d["provider"],
        )


# --- change feed (SSE) -----------------------------------------------------


def _uuid_text(value: object, field: str) -> str:
    try:
        canonical = str(uuid.UUID(value)) if isinstance(value, str) else None
    except ValueError:
        canonical = None
    if canonical is None or canonical != value:
        raise ValueError(f"{field} must be a lowercase hyphenated UUID")
    return canonical


def _edge_end_id(kind: EdgeEndKind, value: object, field: str) -> str:
    """A memory end's id is a 128-bit decimal string; an entity end's a UUID."""
    if kind == "memory":
        return _memory_id_decimal(value, field)
    return _uuid_text(value, field)


@dataclass
class EdgeEvent:
    """A memory-graph edge change on the change feed."""

    from_kind: EdgeEndKind
    #: A 128-bit decimal string for a memory end, a UUID for an entity end.
    from_id: str
    to_kind: EdgeEndKind
    to_id: str
    kind: EdgeEventKind
    #: The relation type of a ``relation`` edge.
    relation_type_id: Optional[int]
    weight: float
    relation_id: Optional[str]
    superseded_relation_id: Optional[str]
    origin: EdgeOrigin

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> EdgeEvent:
        from_kind: EdgeEndKind = decode(EdgeEndKind, d["from_kind"])
        to_kind: EdgeEndKind = decode(EdgeEndKind, d["to_kind"])
        relation_type_id = d.get("relation_type_id")
        return cls(
            from_kind=from_kind,
            from_id=_edge_end_id(from_kind, d["from_id"], "edge from_id"),
            to_kind=to_kind,
            to_id=_edge_end_id(to_kind, d["to_id"], "edge to_id"),
            kind=decode(EdgeEventKind, d["kind"]),
            relation_type_id=(
                None
                if relation_type_id is None
                else _uint(relation_type_id, 32, "edge relation_type_id")
            ),
            weight=_list_salience(d["weight"], "edge weight"),
            relation_id=d.get("relation_id"),
            superseded_relation_id=d.get("superseded_relation_id"),
            origin=decode(EdgeOrigin, d["origin"]),
        )


@dataclass
class SubscriptionEvent:
    event_type: str
    #: A 128-bit decimal string.
    memory_id: str
    #: ``None`` for a sessionless memory.
    session_id: Optional[int]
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
    edge: Optional[EdgeEvent]

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> SubscriptionEvent:
        return cls(
            event_type=d["event_type"],
            memory_id=d["memory_id"],
            session_id=_optional_decimal_uint(d.get("session_id"), "session_id"),
            text=d["text"],
            kind=decode(MemoryKind, d["kind"]),
            salience=d["salience"],
            timestamp_unix_nanos=d["timestamp_unix_nanos"],
            lsn=_decimal_uint(d.get("lsn"), "lsn"),
            graph=d.get("graph"),
            edge=None if d.get("edge") is None else EdgeEvent.from_dict(d["edge"]),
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
    SKIPPED = "skipped"
    SETTLED = "settled"
    HALTED = "halted"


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
        if state in (LifecycleStateKind.FAILED, LifecycleStateKind.HALTED):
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


@dataclass(frozen=True)
class LiveLaggedEvent:
    """Live business events lost because the reader fell behind the live
    feed. The live feed has no replay: refetch the affected state. The
    frame's cursor is the journal position already reached."""

    cursor: str
    missed: int

    @classmethod
    def from_dict(cls, d: dict[str, Any], cursor: str) -> LiveLaggedEvent:
        return cls(cursor, _decimal_uint(d["missed"], "missed"))


def _memory_id_decimal(value: object, field: str) -> str:
    if (
        not isinstance(value, str)
        or len(value) > 39
        or not value.isascii()
        or not value.isdecimal()
        or (len(value) > 1 and value.startswith("0"))
        or int(value) >= 1 << 128
    ):
        raise ValueError(f"{field} must be an unsigned 128-bit decimal string")
    return value


@dataclass(frozen=True)
class SupersededEvent:
    cursor: str
    memory_id: str
    superseded_by: str

    @classmethod
    def from_dict(cls, d: dict[str, Any], cursor: str) -> SupersededEvent:
        return cls(
            cursor,
            _memory_id_decimal(d.get("memory_id"), "memory_id"),
            _memory_id_decimal(d.get("superseded_by"), "superseded_by"),
        )


@dataclass(frozen=True)
class RestoredEvent:
    cursor: str
    memory_id: str

    @classmethod
    def from_dict(cls, d: dict[str, Any], cursor: str) -> RestoredEvent:
        return cls(cursor, _memory_id_decimal(d.get("memory_id"), "memory_id"))


@dataclass(frozen=True)
class ForgottenEvent:
    cursor: str
    memory_id: str
    mode: Literal["soft", "hard"]

    @classmethod
    def from_dict(cls, d: dict[str, Any], cursor: str) -> ForgottenEvent:
        mode = d.get("mode")
        if mode not in ("soft", "hard"):
            raise ValueError("mode must be soft or hard")
        return cls(cursor, _memory_id_decimal(d.get("memory_id"), "memory_id"), mode)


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
class ListEntityTypesMeta:
    #: Absent on the last page; a page can be short, even empty, and still carry one.
    next_cursor: Optional[str]

    @classmethod
    def from_dict(cls, value: object) -> ListEntityTypesMeta:
        return cls(next_cursor=_page_next_cursor(_list_object(value, "meta")))


@dataclass
class ListEntityTypesResult(HttpMetadata):
    """One cursor page of the entity types the caller's scope resolves, by type name."""

    data: list[EntityType]
    meta: ListEntityTypesMeta

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> ListEntityTypesResult:
        meta = ListEntityTypesMeta.from_dict(d.get("meta"))
        return cls(
            **result_metadata(d),
            data=[EntityType.from_dict(i) for i in _memory_read_items(d.get("data"), "data")],
            meta=meta,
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
    #: The lane this entry reports: several statement lanes share the
    #: ``statement`` name, and ``hype`` is the answered-question lane.
    lane: RecallTraceLane
    status: RetrieverStatus
    status_detail: str
    latency_ms: float
    candidate_count: int
    candidates: list[RecallTraceCandidate]

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> RecallTraceRetriever:
        return cls(
            name=decode(RetrieverName, d["name"]),
            lane=d["lane"],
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


@dataclass(frozen=True)
class RecallTraceDiskIvf:
    """Measured list and rerank work of a disk IVF probe."""

    planned_lists: int
    lists_read: int
    chunks_opened: int
    chunks_erased: int
    codes_scored: int
    rows_opened: int
    rows_reranked: int
    bytes_read: int
    cache_hits: int
    cache_temperature: IvfCacheTemperature
    io_wait_us: int
    hop_us: int
    complete: bool

    @classmethod
    def from_dict(cls, value: object) -> RecallTraceDiskIvf:
        d = _list_object(value, "disk_ivf")
        return cls(
            planned_lists=_uint(d["planned_lists"], 64, "disk_ivf planned_lists"),
            lists_read=_uint(d["lists_read"], 64, "disk_ivf lists_read"),
            chunks_opened=_uint(d["chunks_opened"], 64, "disk_ivf chunks_opened"),
            chunks_erased=_uint(d["chunks_erased"], 64, "disk_ivf chunks_erased"),
            codes_scored=_uint(d["codes_scored"], 64, "disk_ivf codes_scored"),
            rows_opened=_uint(d["rows_opened"], 64, "disk_ivf rows_opened"),
            rows_reranked=_uint(d["rows_reranked"], 64, "disk_ivf rows_reranked"),
            bytes_read=_uint(d["bytes_read"], 64, "disk_ivf bytes_read"),
            cache_hits=_uint(d["cache_hits"], 64, "disk_ivf cache_hits"),
            cache_temperature=decode(IvfCacheTemperature, d["cache_temperature"]),
            io_wait_us=_uint(d["io_wait_us"], 64, "disk_ivf io_wait_us"),
            hop_us=_uint(d["hop_us"], 64, "disk_ivf hop_us"),
            complete=_list_bool(d["complete"], "disk_ivf complete"),
        )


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
    #: Rows the read took from the space: every row an exact scan visited, or
    #: every candidate an index probe re-read; ``None`` without a scan report.
    rows_visited: Optional[int]
    rows_scored: Optional[int]
    rows_dropped_dead: Optional[int]
    hits: int
    latency_micros: int
    #: The access path the plan chose for this read before it ran, beside what
    #: ``strategy``, ``coverage`` and the counters report it carried out;
    #: ``None`` when the read was not planned from the space's statistics.
    planned: Optional[RecallTraceVectorPlan]
    #: Measured work of an executed disk IVF probe.
    disk_ivf: Optional[RecallTraceDiskIvf]

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> RecallTraceSpaceRead:
        strategy = decode(ReadStrategy, d["strategy"])
        has_work = "disk_ivf" in d
        if (strategy == "disk_ivf") != has_work:
            raise ValueError("disk_ivf work must accompany exactly the disk IVF read strategy")
        disk_ivf = RecallTraceDiskIvf.from_dict(d["disk_ivf"]) if has_work else None
        tip = d.get("tip")
        return cls(
            space_id=d.get("space_id"),
            tip=None if tip is None else RecallTraceSpaceTip.from_dict(tip),
            coverage=decode(Coverage, d["coverage"]),
            strategy=strategy,
            frames_opened=d.get("frames_opened"),
            rows_visited=_optional(
                d, "rows_visited", lambda v: _uint(v, 64, "space read rows_visited")
            ),
            rows_scored=d.get("rows_scored"),
            rows_dropped_dead=d.get("rows_dropped_dead"),
            hits=d["hits"],
            latency_micros=d["latency_micros"],
            planned=_optional(d, "planned", RecallTraceVectorPlan.from_dict),
            disk_ivf=disk_ivf,
        )


@dataclass(frozen=True)
class RecallTraceVectorPlan:
    """The memory-vector access path a recall planned for one space."""

    path: VectorPath
    #: Which rows feed the path and how the read's filter is applied.
    regime: VectorRegime
    #: The probe beam of an ``ann`` path; ``None`` on every other path.
    ef: Optional[int]
    #: Committed memory rows the plan counted: the counted matches for an
    #: ``over_matches`` or ``match_aware`` regime, else the space's rows. A
    #: transaction's own pending writes are scored beside them and not
    #: counted. ``None`` when the plan had no row count.
    rows: Optional[int]
    #: The planned cost of the path in microseconds: the whole exact scan for
    #: ``exact`` and ``exact_bounded``, one probe with its re-scores for
    #: ``ann``; ``None`` while the shard has not measured that cost.
    estimate_micros: Optional[int]
    #: The part of the request's remaining time the read may spend, in
    #: microseconds; ``None`` when the read runs to the request deadline.
    share_micros: Optional[int]
    #: The plan asked for the space's approximate index to be built for later
    #: reads.
    index_wanted: bool

    @classmethod
    def from_dict(cls, value: object) -> RecallTraceVectorPlan:
        """Decode a plan; a missing ``ef``, ``rows``, ``estimate_micros`` or
        ``share_micros`` reads as ``None``. An ``ann`` plan without a nonzero
        ``ef``, or any other plan with one, is refused."""
        d = _list_object(value, "space read planned")
        path = decode(VectorPath, d["path"])
        regime = decode(VectorRegime, d["regime"])
        ef = _optional(d, "ef", lambda v: _uint(v, 32, "planned ef"))
        if path == "ann" and not ef:
            raise ValueError("planned ef must be a nonzero u32 on an ann path")
        if path != "ann" and ef is not None:
            raise ValueError(f"planned ef must be null on an {path} path")
        return cls(
            path=path,
            regime=regime,
            ef=ef,
            rows=_optional(d, "rows", lambda v: _uint(v, 64, "planned rows")),
            estimate_micros=_optional(
                d, "estimate_micros", lambda v: _uint(v, 64, "planned estimate_micros")
            ),
            share_micros=_optional(
                d, "share_micros", lambda v: _uint(v, 64, "planned share_micros")
            ),
            index_wanted=_list_bool(d["index_wanted"], "planned index_wanted"),
        )


@dataclass
class RecallTraceFilterChain:
    """Candidate counts after each filter, and what each one dropped. ``before``
    counts every fused candidate; each one is either returned or named in
    exactly one ``dropped_by_*`` list (each list holds at most 64 ids; the
    counts are exact)."""

    before: int
    #: Candidates whose salience at the read time reaches the recall's floor.
    after_salience: int
    after_type: int
    after_temporal: int
    after_confidence: int
    after_tombstone: int
    after_supersession: int
    after_as_of: int
    #: Candidates left once every consolidated memory whose sources all rank
    #: ahead of it is withheld.
    after_summary: int
    after_limit: int
    dropped_by_salience: list[TraceItem]
    dropped_by_type: list[str]
    dropped_by_temporal: list[str]
    dropped_by_confidence: list[str]
    dropped_by_tombstone: list[str]
    dropped_by_supersession: list[TraceItem]
    dropped_by_as_of: list[TraceItem]
    dropped_by_summary: list[TraceItem]
    dropped_by_limit: list[TraceItem]

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> RecallTraceFilterChain:
        def items(key: str) -> list[TraceItem]:
            return [TraceItem.from_dict(i) for i in d.get(key, [])]

        return cls(
            before=d["before"],
            after_salience=d["after_salience"],
            after_type=d["after_type"],
            after_temporal=d["after_temporal"],
            after_confidence=d["after_confidence"],
            after_tombstone=d["after_tombstone"],
            after_supersession=d["after_supersession"],
            after_as_of=d["after_as_of"],
            after_summary=d["after_summary"],
            after_limit=d["after_limit"],
            dropped_by_salience=[TraceItem.from_dict(i) for i in d["dropped_by_salience"]],
            dropped_by_type=list(d.get("dropped_by_type", [])),
            dropped_by_temporal=list(d.get("dropped_by_temporal", [])),
            dropped_by_confidence=list(d.get("dropped_by_confidence", [])),
            dropped_by_tombstone=list(d.get("dropped_by_tombstone", [])),
            dropped_by_supersession=items("dropped_by_supersession"),
            dropped_by_as_of=items("dropped_by_as_of"),
            dropped_by_summary=[TraceItem.from_dict(i) for i in d["dropped_by_summary"]],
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
    #: The query went unembedded because the embedding endpoint has not
    #: verified the vector space or is unreachable, so the semantic lane did
    #: not run.
    semantic_unavailable: bool

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> RecallTraceEmbed:
        return cls(
            cue_latency_ms=d["cue_latency_ms"],
            query_latency_ms=d["query_latency_ms"],
            query_reused_cue=d["query_reused_cue"],
            query_hedge_fired=d.get("query_hedge_fired", False),
            query_hedge_won=d.get("query_hedge_won", False),
            semantic_unavailable=d["semantic_unavailable"],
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
class RecallTraceCosineScale:
    """The cosine population sizes and the least cosine that reaches half confidence."""

    answering: int
    other: int
    floor: Optional[float]

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> RecallTraceCosineScale:
        return cls(d["answering"], d["other"], d.get("floor"))


@dataclass
class RecallTraceHitEvidence:
    """The evidence for a judged candidate, identified by a decimal memory ID."""

    memory_id: str
    cosine: Optional[float]
    memory: Optional[float]
    question_cosine: Optional[float]
    question: Optional[float]
    statement_cosine: Optional[float]
    statement: Optional[float]
    terms: Optional[float]
    structured: bool
    confidence: float

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> RecallTraceHitEvidence:
        return cls(
            memory_id=_memory_id_decimal(d["memory_id"], "memory_id"),
            cosine=d.get("cosine"),
            memory=d.get("memory"),
            question_cosine=d.get("question_cosine"),
            question=d.get("question"),
            statement_cosine=d.get("statement_cosine"),
            statement=d.get("statement"),
            terms=d.get("terms"),
            structured=d["structured"],
            confidence=d["confidence"],
        )


@dataclass
class RecallTraceRelevance:
    """The measured scales and the evidence of each judged candidate in rank order."""

    verdict: Relevance
    memory_scale: Optional[RecallTraceCosineScale]
    question_scale: Optional[RecallTraceCosineScale]
    statement_scale: Optional[RecallTraceCosineScale]
    hits: list[RecallTraceHitEvidence]

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> RecallTraceRelevance:
        return cls(
            verdict=decode(Relevance, d["verdict"]),
            memory_scale=_optional(d, "memory_scale", RecallTraceCosineScale.from_dict),
            question_scale=_optional(d, "question_scale", RecallTraceCosineScale.from_dict),
            statement_scale=_optional(d, "statement_scale", RecallTraceCosineScale.from_dict),
            hits=[RecallTraceHitEvidence.from_dict(hit) for hit in d["hits"]],
        )


@dataclass
class RecallTraceSection(Generic[T]):
    """The observations kept from one section and the total seen."""

    observed: int
    rows: list[T]
    truncated: bool

    @classmethod
    def from_dict(
        cls, d: dict[str, Any], read_row: Callable[[dict[str, Any]], T]
    ) -> RecallTraceSection[T]:
        return cls(d["observed"], [read_row(row) for row in d["rows"]], d["truncated"])


@dataclass
class RecallTraceOverlay:
    transaction_id: str
    frontier: int

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> RecallTraceOverlay:
        return cls(d["transaction_id"], d["frontier"])


@dataclass
class RecallTraceIdentity:
    build_id: str
    query_id: str
    namespace_id: str
    space_id: str
    generation_id: str
    records_frontier: int
    overlay: Optional[RecallTraceOverlay] = None

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> RecallTraceIdentity:
        return cls(
            build_id=d["build_id"],
            query_id=d["query_id"],
            namespace_id=d["namespace_id"],
            space_id=d["space_id"],
            generation_id=d["generation_id"],
            records_frontier=d["records_frontier"],
            overlay=_optional(d, "overlay", RecallTraceOverlay.from_dict),
        )


class _TraceSlotDirection(TypedDict, total=False):
    direction: int


class _TraceSubjectSlot(_TraceSlotDirection):
    kind: Literal["subject"]
    operand: int
    resolution: RecallTraceSlotResolution[str]


class _TraceNumericSlot(TypedDict):
    kind: Literal["relation", "answer_type", "shape"]
    resolution: RecallTraceSlotResolution[int]


class _TraceTimeSlot(TypedDict):
    kind: Literal["time"]
    resolution: RecallTraceSlotResolution[TraceTimeBounds]


RecallTraceSlot = Union[_TraceSubjectSlot, _TraceNumericSlot, _TraceTimeSlot]


def _recall_trace_slot_resolution(
    d: dict[str, Any], read_value: Callable[[Any], _Value]
) -> RecallTraceSlotResolution[_Value]:
    match d["status"]:
        case "unknown":
            return UnknownTraceSlot()
        case "ambiguous":
            return AmbiguousTraceSlot(_uint(d["matches"], 64, "matches"))
        case "resolved":
            return ResolvedTraceSlot(read_value(d["value"]))
        case _:
            raise ValueError("invalid recall trace slot resolution")


def _recall_trace_slot(d: dict[str, Any]) -> RecallTraceSlot:
    kind = d["kind"]
    resolution = d["resolution"]
    match kind:
        case "subject":
            slot = _TraceSubjectSlot(
                kind=kind,
                operand=_uint(d["operand"], 32, "operand"),
                resolution=_recall_trace_slot_resolution(
                    resolution, lambda value: _list_string(value, "subject")
                ),
            )
            if "direction" in d:
                slot["direction"] = d["direction"]
            return slot
        case "time":
            return {
                "kind": kind,
                "resolution": _recall_trace_slot_resolution(resolution, TraceTimeBounds.from_map),
            }
        case "relation" | "answer_type" | "shape":
            return {
                "kind": kind,
                "resolution": _recall_trace_slot_resolution(
                    resolution, lambda value: _uint(value, 32, kind)
                ),
            }
        case _:
            raise ValueError("invalid recall trace slot kind")


class _TraceMemoryId(TypedDict):
    memory: str


class _TraceFactId(TypedDict):
    fact: str


class _TraceEventId(TypedDict):
    event: str


class _TraceEpisodeId(TypedDict):
    episode: str


RecallTraceEvidenceId = Union[_TraceMemoryId, _TraceFactId, _TraceEventId, _TraceEpisodeId]


def _recall_trace_evidence_id(d: dict[str, Any]) -> RecallTraceEvidenceId:
    match d:
        case {"memory": memory} if len(d) == 1:
            return {"memory": _memory_id_decimal(memory, "memory")}
        case {"fact": str(fact)} if len(d) == 1:
            return {"fact": fact}
        case {"event": str(event)} if len(d) == 1:
            return {"event": event}
        case {"episode": str(episode)} if len(d) == 1:
            return {"episode": episode}
        case _:
            raise ValueError("invalid recall trace evidence ID")


@dataclass
class RecallTraceDisposition:
    lane: RecallTraceLane
    admission: RecallTraceAdmission
    count: int
    source_memory_id: Optional[str] = None
    document_id: Optional[str] = None
    document_kind: Optional[TraceDocumentKind] = None
    evidence: Optional[RecallTraceEvidenceId] = None

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> RecallTraceDisposition:
        source = d.get("source_memory_id")
        return cls(
            lane=d["lane"],
            admission=d["admission"],
            count=d["count"],
            source_memory_id=None
            if source is None
            else _memory_id_decimal(source, "source_memory_id"),
            document_id=d.get("document_id"),
            document_kind=d.get("document_kind"),
            evidence=_optional(d, "evidence", _recall_trace_evidence_id),
        )


@dataclass
class RecallTraceRanks:
    memory_id: str
    backend: Optional[TraceReadBackend] = None
    lane: Optional[RecallTraceLane] = None
    raw_rank: Optional[int] = None
    fused_rank: Optional[int] = None
    weighted_rank: Optional[int] = None

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> RecallTraceRanks:
        return cls(
            memory_id=_memory_id_decimal(d["memory_id"], "memory_id"),
            backend=d.get("backend"),
            lane=d.get("lane"),
            raw_rank=d.get("raw_rank"),
            fused_rank=d.get("fused_rank"),
            weighted_rank=d.get("weighted_rank"),
        )


@dataclass
class RecallTraceCoverageRow:
    memory_id: str
    window_anchor_id: str
    decision: RecallTraceCoverageDecision
    new_evidence: Optional[RecallTraceSection[RecallTraceEvidenceId]] = None

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> RecallTraceCoverageRow:
        return cls(
            memory_id=_memory_id_decimal(d["memory_id"], "memory_id"),
            window_anchor_id=_memory_id_decimal(d["window_anchor_id"], "window_anchor_id"),
            decision=d["decision"],
            new_evidence=_optional(
                d,
                "new_evidence",
                lambda section: RecallTraceSection.from_dict(section, _recall_trace_evidence_id),
            ),
        )


@dataclass
class RecallTraceCitation:
    memory_id: str
    span: TraceSpan

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> RecallTraceCitation:
        return cls(_memory_id_decimal(d["memory_id"], "memory_id"), TraceSpan.from_map(d["span"]))


@dataclass
class RecallTraceHydration:
    window_anchor_id: str
    outcome: RecallTraceHydrationOutcome
    tokens_used: int
    witnesses: Optional[RecallTraceSection[RecallTraceCitation]] = None

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> RecallTraceHydration:
        return cls(
            window_anchor_id=_memory_id_decimal(d["window_anchor_id"], "window_anchor_id"),
            outcome=d["outcome"],
            tokens_used=d["tokens_used"],
            witnesses=_optional(
                d,
                "witnesses",
                lambda section: RecallTraceSection.from_dict(
                    section, RecallTraceCitation.from_dict
                ),
            ),
        )


@dataclass
class MultihopRecallTrace:
    """Bounded observations from the multihop recall pipeline."""

    identity: RecallTraceIdentity
    slots: Optional[RecallTraceSection[RecallTraceSlot]] = None
    clauses: Optional[RecallTraceSection[RecallTraceClause]] = None
    lanes: Optional[RecallTraceSection[RecallTraceLaneBudget]] = None
    dispositions: Optional[RecallTraceSection[RecallTraceDisposition]] = None
    ranks: Optional[RecallTraceSection[RecallTraceRanks]] = None
    coverage: Optional[RecallTraceSection[RecallTraceCoverageRow]] = None
    hydration: Optional[RecallTraceSection[RecallTraceHydration]] = None

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> MultihopRecallTrace:
        def read_section(
            key: str, read_row: Callable[[dict[str, Any]], _Value]
        ) -> Optional[RecallTraceSection[_Value]]:
            return _optional(
                d, key, lambda section: RecallTraceSection.from_dict(section, read_row)
            )

        return cls(
            identity=RecallTraceIdentity.from_dict(d["identity"]),
            slots=read_section("slots", _recall_trace_slot),
            clauses=read_section("clauses", RecallTraceClause.from_map),
            lanes=read_section("lanes", RecallTraceLaneBudget.from_map),
            dispositions=read_section("dispositions", RecallTraceDisposition.from_dict),
            ranks=read_section("ranks", RecallTraceRanks.from_dict),
            coverage=read_section("coverage", RecallTraceCoverageRow.from_dict),
            hydration=read_section("hydration", RecallTraceHydration.from_dict),
        )


@dataclass
class RecallTraceDiagnostics:
    lexical_terms: list[str]
    scorer_promotions: list[RecallTraceScorerPromotion]
    scores: list[RecallTraceScore]
    graph_seed_ids: list[str]
    graph_peer_ids: list[str]
    graph_truncations: int
    #: Parts of the response's evidence a read fault left out; empty when it
    #: carries every claim and set the recall read.
    omitted_evidence: list[RecallTraceEvidencePart]
    multihop: Optional[MultihopRecallTrace] = None
    #: How a passage recall judged whether it found an answer.
    relevance: Optional[RecallTraceRelevance] = None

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
            omitted_evidence=[
                decode(RecallTraceEvidencePart, part) for part in data["omitted_evidence"]
            ],
            multihop=_optional(data, "multihop", MultihopRecallTrace.from_dict),
            relevance=_optional(data, "relevance", RecallTraceRelevance.from_dict),
        )


@dataclass
class RecallTraceHopPath:
    """How one memory was reached: ``seed -[r1]-> entity -[r2]-> target``.
    Memory ids are decimal strings; statement and entity ids are UUIDs."""

    seed: str
    #: The seed's statement binding the entity; ``None`` when the seed binds
    #: it by mention only.
    r1: Optional[str]
    entity: str
    #: The target's statement binding the entity; ``None`` when the target is
    #: reached through a mention or a witnessed spelling.
    r2: Optional[str]
    target: str
    #: The seed's fused score times the cue's similarity to the target's
    #: evidence.
    path_score: float
    #: Edges from the seed: always 2.
    depth: int
    #: Whether the target entered the ranking through this path; ``False``
    #: when a direct lane had already found it.
    admitted: bool

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> RecallTraceHopPath:
        return cls(
            d["seed"],
            d["r1"],
            d["entity"],
            d["r2"],
            d["target"],
            d["path_score"],
            d["depth"],
            d["admitted"],
        )


@dataclass
class RecallTraceHop:
    """The second hop: seed memory, bridge entity, target memory."""

    #: Index reads spent; never more than the hop's fixed bound.
    reads: int
    #: Bridges skipped because more memories mention them than one bridge may
    #: reach.
    hubs_skipped: int
    #: Steps refused because the target's text does not witness a spelling
    #: consistent with the seed's.
    steps_rejected_by_witness: int
    #: One path per reached memory, strongest first.
    paths: list[RecallTraceHopPath]

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> RecallTraceHop:
        return cls(
            d["reads"],
            d["hubs_skipped"],
            d["steps_rejected_by_witness"],
            [RecallTraceHopPath.from_dict(p) for p in d["paths"]],
        )


@dataclass
class RecallTraceOccurrence:
    """Work performed by the occurrence walk and the second hop."""

    seeds: int
    #: Reached memories no direct lane found, admitted below every lane
    #: candidate.
    admissions: int
    #: Distinct memories the walk and the hop reached, lane-found ones
    #: included.
    reached: int
    visited: int
    cap: Optional[str]
    hop: RecallTraceHop

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> RecallTraceOccurrence:
        return cls(
            data["seeds"],
            data["admissions"],
            data["reached"],
            data["visited"],
            data["cap"],
            RecallTraceHop.from_dict(data["hop"]),
        )


@dataclass
class RecallTraceWalkDepth:
    """One depth of a graph walk."""

    #: Index rows this depth was allowed.
    rows_allowed: int
    rows_read: int
    states_expanded: int
    #: States left unexpanded when the depth's allowance ran out.
    pruned: int
    #: Range reads that left rows past their share unread.
    truncated: int


@dataclass
class RecallTraceWalkRefusals:
    """Claims a graph walk read and did not step, by reason."""

    superseded: int
    denied: int
    modality: int
    unbound: int
    not_admitted: int
    #: Terminal claims whose event falls outside the query's event window.
    out_of_window: int


@dataclass
class RecallTraceWalkStop:
    """Where and why a graph walk stopped."""

    reason: RecallPathStop
    #: The one-based depth whose read the walk did not make.
    depth: int


@dataclass
class RecallTraceWalkPath:
    """Whether one path on the response reserved a place on the page."""

    complete: bool
    #: Page places the path's evidence memories took that no lane had filled.
    reserved: int


@dataclass
class RecallTraceWalk:
    """What a recall's graph walk did."""

    #: One entry per depth the walk reached, in order.
    depths: list[RecallTraceWalkDepth]
    refused: RecallTraceWalkRefusals
    #: Edges skipped because their far entity was already on the path.
    cycles_skipped: int
    #: Steps refused because the bridge entity's spellings in the two edges'
    #: evidence do not nest.
    witness_rejects: int
    #: Why the walk stopped before every state took every relation; ``None``
    #: when it ran out of states to expand.
    stop: Optional[RecallTraceWalkStop]
    #: Range reads, each one relation sense at one end of one entity.
    reads: int
    elapsed_us: int
    #: The slowest single range read.
    slowest_read_us: int
    #: One entry per path on the response, in response order.
    paths: list[RecallTraceWalkPath]

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> RecallTraceWalk:
        return cls(
            depths=[RecallTraceWalkDepth(**depth) for depth in d["depths"]],
            refused=RecallTraceWalkRefusals(**d["refused"]),
            cycles_skipped=d["cycles_skipped"],
            witness_rejects=d["witness_rejects"],
            stop=_optional(
                d,
                "stop",
                lambda stop: RecallTraceWalkStop(
                    decode(RecallPathStop, stop["reason"]), stop["depth"]
                ),
            ),
            reads=d["reads"],
            elapsed_us=d["elapsed_us"],
            slowest_read_us=d["slowest_read_us"],
            paths=[RecallTraceWalkPath(**path) for path in d["paths"]],
        )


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
    #: Discovery graph walk trace when one ran. Checked paths omit this trace.
    walk: Optional[RecallTraceWalk] = None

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
            walk=_optional(d, "walk", RecallTraceWalk.from_dict),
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
