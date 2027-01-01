"""Typed wire payloads: handshake + cognitive verbs + the typed-graph ops the
conformance corpus exercises.

Each payload is a dataclass with a ``to_map`` that builds an ordered dict
in the server's field order and a ``from_map`` that rebuilds the
dataclass from a decoded CBOR map. CBOR map encoding is field-order
sensitive and id fields are byte strings, so both are controlled
explicitly here rather than relying on attribute iteration.

Encoding conventions enforced field-by-field:
  * 16-byte ids -> CBOR byte strings (Python ``bytes``). Through Option a
    present id is ``bytes`` and an absent one is ``None``; through a list
    it is a list of ``bytes``.
  * integer-discriminant enums (memory kind, forget mode, auth method,
    retriever, error code/category) -> plain ints.
  * ``StatementKind`` -> the variant-name string ("Fact"/"Preference"/
    "Event"), the one enum the server encodes by name.
  * ``f32`` fields -> rounded through 32-bit precision so the shortest
    half/single form is emitted; ``f64`` fields -> plain float.
  * blob fields (``Vec<u8>`` without a byte-string adapter on the server)
    -> CBOR arrays of ints, not byte strings.
  * embedding vectors -> excluded from the map and appended as a raw
    little-endian f32 trailer at the payload-codec seam.

The seam between a payload value and its on-wire bytes is
``encode_payload`` / ``decode_payload``: they handle the optional
trailing-vector section that only ``EncodeVectorDirectRequest`` carries.
"""

from __future__ import annotations

import math
from abc import ABC, abstractmethod
from calendar import monthrange
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, fields
from enum import Enum, IntEnum
from itertools import pairwise
from typing import (
    Any,
    ClassVar,
    Generic,
    Literal,
    Optional,
    Protocol,
    TypedDict,
    TypeVar,
    Union,
    cast,
    get_args,
)

import cbor2

from brain_db_sdk._assertion_receipt import (
    AdmissionDiagnosticKind,
    ComposeReason,
    ComposeRefusal,
    FactFieldPath,
    OpenedRoleView,
    ReferenceLabelView,
    StructuralSlot,
    decode_compose_refusal,
    decode_diagnostic_path,
    decode_opened_role,
)

from .cbor import (
    F32,
    F64,
    CborError,
    f32_list_to_le_bytes,
    from_cbor,
    from_cbor_prefix,
    le_bytes_to_f32_list,
    mark_f64,
    round_f32,
    to_cbor,
)
from .envelope import Receipt, decode_receipt, encode_receipt

# ===========================================================================
# Shared enum discriminants (integer on the wire).
# ===========================================================================


class MemoryKind:
    """The stored kind of a memory record, as its on-wire integer discriminant."""

    EPISODIC = 0
    SEMANTIC = 1
    CONSOLIDATED = 2


class EdgeKind:
    """The relationship kind of a memory-to-memory edge, as its on-wire integer discriminant."""

    CAUSED = 0
    FOLLOWED_BY = 1
    DERIVED_FROM = 2
    SIMILAR_TO = 3
    CONTRADICTS = 4
    SUPPORTS = 5
    REFERENCES = 6
    PART_OF = 7
    # The source states a newer value of a fact the target stated.
    SUPERSEDES = 8
    # The target is the next memory of the source's thread: the same subject's
    # events, the same fact, or the same relation between the same two entities.
    CONTINUED_BY = 9


class ForgetMode(IntEnum):
    """FORGET semantics — soft tombstone vs. hard zero — as its on-wire integer discriminant."""

    SOFT = 0
    HARD = 1


class StageKind:
    """A background stage listed in a write acknowledgement's pending stages.

    A fresh memory lists ``EMBEDDING`` first: its meaning (vector), then its
    links and facts, follow the acknowledgement.
    """

    AUTO_EDGE = 0
    TEMPORAL_EDGE = 1
    EXTRACTOR = 2
    # The memory's embedding, written after the acknowledgement. Meaning
    # (vector) reads and similarity edges see the memory once it completes.
    EMBEDDING = 3


class MemoryLifecycleState(str, Enum):
    CURRENT = "current"
    SUPERSEDED = "superseded"
    FORGOTTEN = "forgotten"


class ClaimStateWire:
    """The one stored state a claim is in, as a read reports it.

    A read reports a *value* only from ``CURRENT``, and a caller must still
    check the validity window: time eligibility is not a state and is never
    stored, so a lapsed lease and a future plan are both ``CURRENT`` claims a
    read declines to report.

    ``CONTESTED`` means no claim in the cell is current — the predicate's value
    is disputed and every contesting claim comes back carrying this state. It
    is the marker a caller needs in order to reach
    :class:`StatementResolveConflictRequest`, which names the survivor by its
    own statement id.

    ``UNSPECIFIED`` is what a frame that does not state a claim's state decodes
    to. It is not a state a claim can be in, and a reader must take it as
    "this peer did not say" rather than as ``CURRENT``. A discriminant this
    build cannot name reads as ``UNSPECIFIED`` too, so one unknown value costs
    the caller that field rather than the whole frame.
    """

    # Believed, and the only state a value is reported from.
    CURRENT = 0
    # Another claim in the cell displaced it. Kept, because the record axis
    # answers what was believed when.
    SUPERSEDED = 1
    # The cell's value is disputed and no claim in it is current.
    CONTESTED = 2
    # A derived claim whose evidence set changed since it was derived, so it
    # is not current and is pending re-derivation.
    STALE = 3
    # A claim whose evidence is all gone: not current, not deleted, revivable.
    UNSUPPORTED = 4
    # Withdrawn by an explicit operation naming it.
    RETRACTED = 5
    # Declared never to have been true, rather than to have stopped being
    # true. A world-time read excludes the interval instead of reporting it.
    VOIDED = 6
    # The peer carried no state for this claim, or named one this build
    # cannot. Decoding stays total either way, so an unrecognised
    # discriminant costs the caller this one field and never the frame.
    UNSPECIFIED = 255


class WaitMode:
    """Write-completion mode — how long an ENCODE blocks before it returns,
    as its on-wire integer discriminant.

      * ``ACK`` (the default) returns as soon as the write is durable; the
        async derivation stages run in the background. Omitted from the CBOR
        map, so the common write stays byte-identical to a keyless request.
      * ``DERIVED`` blocks until async derivation completes and the response
        carries the full ``EncodeTrace``. Encoded as the bare integer ``1``.

    The API convention: writes carry ``wait`` (this enum), reads carry
    ``trace`` (a bool). They are never both on one op."""

    ACK = 0
    DERIVED = 1


class AuthMethod:
    """The credential scheme presented at AUTH, as its on-wire integer discriminant."""

    TOKEN = 0
    MTLS = 1


class RetrieverName:
    """Which fused retriever contributed to a result, as its on-wire integer discriminant.

    This is the *response*-side value (``MemoryResult.contributing_retrievers``),
    which the server declares with ``serde_repr`` and so encodes as an integer.
    The *request*-side selector :class:`Retriever` encodes as a string.
    """

    SEMANTIC = 0
    LEXICAL = 1
    GRAPH = 2
    STATEMENT = 3

    @classmethod
    def decode(cls, value: int) -> int:
        if type(value) is int and value in (cls.SEMANTIC, cls.LEXICAL, cls.GRAPH, cls.STATEMENT):
            return value
        raise ValueError(f"unknown retriever discriminant: {value!r}")


class Retriever:
    """Which retriever family to run, as carried in ``RetrieverSelection.explicit``.

    A **string** on the wire. The server's ``RetrieverWire`` uses plain
    ``serde::Serialize`` with ``#[repr(u8)]``; serde ignores ``repr`` and emits
    the variant name, so this is ``"Semantic"`` and not ``0``. See
    :class:`RetrieverName` for the integer-encoded response-side counterpart.
    """

    SEMANTIC = "Semantic"
    LEXICAL = "Lexical"
    GRAPH = "Graph"


class ErrorCategory:
    """Coarse category carried in an ERROR payload."""

    PROTOCOL = 0
    AUTHENTICATION = 1
    AUTHORIZATION = 2
    VALIDATION = 3
    NOT_FOUND = 4
    CONFLICT = 5
    RESOURCE_EXHAUSTED = 6
    INTERNAL = 7
    UNAVAILABLE = 8
    # The shard needs a human: the condition latched and only operator action
    # (in practice a process restart) clears it. Deliberately NOT
    # ``UNAVAILABLE``, which invites a retry loop that cannot ever succeed.
    # ``is_retryable`` is an allowlist over RESOURCE_EXHAUSTED/UNAVAILABLE, so
    # this is non-retryable by construction.
    OPERATOR_INTERVENTION = 9


class ErrorCode:
    """Numeric ``code`` field of an ERROR frame (the fine-grained wire error
    code). ``ErrorResponse.code`` is a plain integer.
    """

    # Authorization (category 2).
    PERMISSION_DENIED = 0x0030
    ADMIN_PERMISSION_REQUIRED = 0x0031
    WRONG_SHARD = 0x0032
    # The connection principal is not entitled to run an op under a per-request
    # ``act_as`` identity (missing ``can_act_as`` or namespace outside its
    # allowlist).
    ACT_AS_DENIED = 0x0033

    # BYOK credential codes (category is assigned by the numeric block:
    # 0x006x = Conflict / terminal, 0x009x = Unavailable / retryable).
    # The write's namespace has no usable LLM provider credential. Terminal:
    # retrying cannot create a key, the tenant must register one.
    LLM_CREDENTIAL_MISSING = 0x0066
    STALE_INSPECT_CURSOR = 0x0067
    # A keyless LLM credential PUT named no installed credential, or a
    # different dialect, label or Base URL. Terminal: resend with a key.
    LLM_CREDENTIAL_BASE_URL_KEY_REQUIRED = 0x0068
    # The namespace's credential could not be resolved right now: the sealed
    # credential store could not be read, or opening the sealed secret failed
    # transiently. Retryable.
    LLM_CREDENTIAL_UNAVAILABLE = 0x0095

    # The shard's write-ahead log latched into a terminal faulted state
    # (category OPERATOR_INTERVENTION). Terminal and NOT transient: the shard
    # keeps answering this way until its process is restarted, so retrying
    # cannot make progress. Distinct from SHARD_UNAVAILABLE / RESTARTING /
    # MAINTENANCE, which do clear on their own -- surface this one as an
    # outage needing operator attention, not as a blip.
    SHARD_STORAGE_FAULTED = 0x00A0
    # An internal failure the shard cannot recover from, and the answer every
    # caller of a space whose storage failed its repair check gets, the first
    # included, until an operator restarts its shard (category
    # OPERATOR_INTERVENTION). Terminal: never retried.
    UNRECOVERABLE_INTERNAL = 0x00A1
    # The configured endpoint serves a different vector space. Operations that
    # require it are refused for the life of the process (category
    # OPERATOR_INTERVENTION). Restore the matching endpoint and restart Brain.
    VECTOR_SPACE_MISMATCH = 0x00A2

    # Validation. The ONLY code for a field-level refusal: which field, and
    # why, is carried in ``ErrorDetails.field`` rather than in the code, so
    # branch on ``(INVALID_ARGUMENT, details.field)`` and never on a dedicated
    # code. ``details.field`` is set when the refusal is an input over its
    # byte cap (which also fills ``expected`` and ``actual``) or a planner
    # parameter out of range (``field`` only). Any other refusal here names
    # no field and the message is the only description -- a wrong vector
    # dimension, a non-finite vector element, a vector outside the unit-norm
    # tolerance and a ``model_fingerprint`` mismatch among them. A space that
    # was never created is recognised by message ("space not found",
    # ``errors.is_space_not_found``).
    # ``brain_db_sdk.errors.invalid_field`` lists the field names.
    INVALID_ARGUMENT = 0x0040
    INSPECT_ROW_TOO_LARGE = 0x0043
    OVERLOADED = 0x0091
    SPACE_REQUIRED = 0x004D
    EXACT_SPACE_UNSUPPORTED = 0x004E
    INVALID_INSPECT_CURSOR = 0x004F
    BAD_MAGIC = 0x0001
    BAD_HEADER_CRC = 0x0002
    BAD_PAYLOAD_CRC = 0x0003
    BAD_OPCODE = 0x0004
    BAD_FRAME = 0x0006
    OVERSIZE_PAYLOAD = 0x0007
    RESERVED_FIELD_NON_ZERO = 0x0008
    MALFORMED_PAYLOAD = 0x000A
    NO_SUCH_AUTH_METHOD = 0x0021
    UNAUTHENTICATED = 0x0022
    NOT_AUTHENTICATED = 0x0023
    AUTH_BACKEND_UNAVAILABLE = 0x0024
    SESSION_EXPIRED = 0x0025
    BAD_SESSION_ID = 0x0044
    PREDICATE_NOT_IN_SCHEMA = 0x004B
    RELATION_TYPE_NOT_IN_SCHEMA = 0x004C
    MEMORY_NOT_FOUND = 0x0050
    CONTEXT_NOT_FOUND = 0x0051
    SUBSCRIPTION_NOT_FOUND = 0x0052
    SNAPSHOT_NOT_FOUND = 0x0053
    TXN_NOT_FOUND = 0x0054
    IDEMPOTENCY_CONFLICT = 0x0060
    TRANSACTION_CONFLICT = 0x0061
    TRANSACTION_TIMEOUT = 0x0062
    STREAM_ID_IN_USE = 0x0063
    SUBSCRIPTION_LSN_TOO_OLD = 0x0064
    CARDINALITY_VIOLATION = 0x0065
    OUT_OF_SLOTS = 0x0070
    OUT_OF_DISK = 0x0071
    OUT_OF_MEMORY = 0x0072
    RATE_LIMITED = 0x0073
    STREAM_LIMIT_EXCEEDED = 0x0074
    TRANSACTION_LIMIT_EXCEEDED = 0x0076
    TRANSACTION_TOO_LARGE = 0x0077
    INTERNAL = 0x0080
    STORAGE_ERROR = 0x0081
    INDEX_ERROR = 0x0082
    EMBEDDING_ERROR = 0x0083
    METADATA_ERROR = 0x0084
    CANCELLED = 0x0085
    SHARD_UNAVAILABLE = 0x0090
    RESTARTING = 0x0092
    MAINTENANCE = 0x0093
    RETRIEVER_DEGRADED = 0x0094
    ENTITY_NOT_FOUND = 0x0130
    ENTITY_TYPE_MISMATCH = 0x0131
    ENTITY_AMBIGUOUS = 0x0132
    ENTITY_MERGE_CONFLICT = 0x0133
    STATEMENT_NOT_FOUND = 0x0140
    STATEMENT_OBJECT_TYPE_MISMATCH = 0x0141
    STATEMENT_CONTRADICTS_EXISTING = 0x0142
    QUERY_TIMEOUT = 0x0160
    QUERY_OVER_BUDGET = 0x0161
    EXTRACTOR_DISABLED = 0x0170
    EXTRACTOR_BUDGET_EXCEEDED = 0x0171
    EXTRACTION_FAILED = 0x0172


# ===========================================================================
# Handshake.
# ===========================================================================


def _wire_bool(value: object, name: str | None = None) -> bool:
    if type(value) is not bool:
        raise ValueError("expected a CBOR boolean" if name is None else f"{name} must be a boolean")
    return value


def _wire_str(value: object, name: str) -> str:
    if type(value) is not str:
        raise ValueError(f"{name} must be a text string")
    return value


def _wire_float(value: object, name: str) -> float:
    """A CBOR float, or the ``F32``/``F64`` marker ``to_map`` emits; an integer is refused."""
    if type(value) is not float and not isinstance(value, (F32, F64)):
        raise ValueError(f"{name} must be a float")
    return float(value)


def _wire_list(
    value: object, name: str, check: Callable[..., _Decoded], *args: object
) -> list[_Decoded]:
    """A CBOR array whose every element passes ``check``."""
    if type(value) is not list:
        raise ValueError(f"{name} must be an array")
    return [check(item, name, *args) for item in value]


def _wire_optional(
    value: object, name: str, check: Callable[..., _Decoded], *args: object
) -> _Decoded | None:
    """An absent or null field is ``None``; any other value must pass ``check``."""
    return None if value is None else check(value, name, *args)


def _wire_bytes(value: object, name: str, size: int | None = None) -> bytes:
    """A byte field: a CBOR byte string or an array of integers 0..=255.

    ``size`` fixes the length; without it any length is accepted.
    """
    if type(value) is bytes:
        data = value
    elif type(value) is list and all(type(byte) is int and 0 <= byte <= 0xFF for byte in value):
        data = bytes(value)
    else:
        raise ValueError(f"{name} must be a byte string or an array of bytes")
    if size is not None and len(data) != size:
        raise ValueError(f"{name} must be {size} bytes")
    return data


def _wire_tagged(
    value: object,
    name: str,
    units: tuple[str, ...],
    payloads: dict[str, Callable[[object, str], object]],
) -> object:
    """An externally tagged enum: a fieldless variant is its name as text, and a
    variant with data is a one-entry map from its name to data that passes the
    variant's check."""
    if type(value) is str and value in units:
        return value
    if type(value) is dict and len(value) == 1:
        ((variant, data),) = value.items()
        check = payloads.get(variant) if type(variant) is str else None
        if check is not None:
            return {variant: check(data, name)}
    raise ValueError(f"unknown {name} variant: {value!r}")


def _wire_enum(value: object, members: type) -> int:
    if type(value) is int and any(
        name.isupper() and isinstance(member, int) and type(member) is not bool and member == value
        for name, member in vars(members).items()
    ):
        return value
    raise ValueError(f"unknown {members.__name__} discriminant: {value!r}")


def _closed_map(m: dict[str, Any], *keys: str) -> None:
    for key in m:
        if key not in keys:
            raise ValueError(f"unknown field: {key!r}")


@dataclass
class HelloCapabilities:
    """Streaming capability advertised during the handshake."""

    streaming: bool

    def to_map(self) -> dict[str, Any]:
        return {
            "streaming": self.streaming,
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> HelloCapabilities:
        _closed_map(m, "streaming")
        return cls(_wire_bool(m["streaming"], "streaming"))


@dataclass
class HelloPayload:
    """HELLO (``0x0001``). The client's opening frame: its id, protocol number, and streaming capability."""

    client_id: str
    protocol_version: int
    capabilities: HelloCapabilities

    def to_map(self) -> dict[str, Any]:
        return {
            "client_id": self.client_id,
            "protocol_version": self.protocol_version,
            "capabilities": self.capabilities.to_map(),
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> HelloPayload:
        _closed_map(m, "client_id", "protocol_version", "capabilities")
        return cls(
            _wire_str(m["client_id"], "client_id"),
            _wire_uint(m["protocol_version"], "protocol_version", 8),
            HelloCapabilities.from_map(m["capabilities"]),
        )


@dataclass
class MtlsClaim:
    """An mTLS credential: the peer certificate's fingerprint and the subject it asserts."""

    cert_fingerprint: bytes  # 32-byte byte string
    asserted_subject: str

    def __repr__(self) -> str:
        # The client asserts this fingerprint rather than proving it, so the
        # value authenticates on its own. ``__str__`` falls back to
        # ``__repr__``, so this one method covers both renderings.
        return (
            f"MtlsClaim(cert_fingerprint='[redacted]', asserted_subject={self.asserted_subject!r})"
        )

    def to_map(self) -> dict[str, Any]:
        return {
            "cert_fingerprint": self.cert_fingerprint,
            "asserted_subject": self.asserted_subject,
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> MtlsClaim:
        _closed_map(m, "cert_fingerprint", "asserted_subject")
        return cls(
            _wire_bytes(m["cert_fingerprint"], "cert_fingerprint", 32),
            _wire_str(m["asserted_subject"], "asserted_subject"),
        )


@dataclass
class AuthCredentials:
    """Externally-tagged credential variant: ``Token(bytes)`` is a CBOR map
    ``{"Token": [bytes...]}`` (the token is a Vec<u8> array) and ``Mtls`` is
    ``{"Mtls": {claim}}``. A credential is the connection's whole identity, so
    there is no credential-less variant.
    """

    variant: str
    # `Token` carries the raw token as a list of byte values (the server's
    # field is a `Vec<u8>`, which CBOR renders as an array); `Mtls` carries the
    # claim. Spelled as a union rather than `object` so a caller reading
    # `auth.credentials.value` gets a type instead of `object`.
    value: Union[list[int], MtlsClaim, None] = None

    def __repr__(self) -> str:
        # ``repr`` reaches an error tracker on its own: pytest's --showlocals,
        # Sentry's with_locals and rich tracebacks all print every frame's
        # locals, so one exception raised while connecting would ship the
        # token. The Mtls variant prints through ``MtlsClaim``, which redacts
        # itself.
        shown = "'[redacted]'" if self.variant == "Token" else repr(self.value)
        return f"AuthCredentials(variant={self.variant!r}, value={shown})"

    @classmethod
    def token(cls, raw: bytes) -> AuthCredentials:
        return cls("Token", list(raw))

    @classmethod
    def mtls(cls, claim: MtlsClaim) -> AuthCredentials:
        return cls("Mtls", claim)

    def to_cbor_value(self) -> dict[str, Any]:
        if self.variant == "Token" and isinstance(self.value, list):
            return {"Token": list(self.value)}
        if self.variant == "Mtls" and isinstance(self.value, MtlsClaim):
            return {"Mtls": self.value.to_map()}
        raise ValueError(f"unknown credential variant {self.variant!r}")

    @classmethod
    def from_cbor_value(cls, v: object) -> AuthCredentials:
        if isinstance(v, dict) and "Token" in v:
            return cls("Token", [_wire_uint(b, "Token byte", 8) for b in v["Token"]])
        if isinstance(v, dict) and "Mtls" in v:
            return cls("Mtls", MtlsClaim.from_map(v["Mtls"]))
        raise ValueError(f"unknown credential cbor {v!r}")


@dataclass
class AuthPayload:
    """The AUTH frame. Carries only the method and credential — the credential
    is the connection's whole identity, and the server assigns the space id and
    namespace it resolves to (returned in AUTH_OK). The client never sends a
    space id.
    """

    method: int
    credentials: AuthCredentials

    def to_map(self) -> dict[str, Any]:
        return {
            "method": self.method,
            "credentials": self.credentials.to_cbor_value(),
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> AuthPayload:
        _closed_map(m, "method", "credentials")
        return cls(
            _wire_enum(m["method"], AuthMethod),
            AuthCredentials.from_cbor_value(m["credentials"]),
        )


class Permissions:
    """The permission bitfield, mirroring the server's own table.

    The wire carries a ``u32``; :class:`SpacePermissions` is its decoded form for
    the *connection*. These constants exist for the one case the booleans cannot
    answer: computing what an ``act_as`` identity may do, which is a function of
    the delegator's bits and the per-request grant rather than of either alone.
    """

    #: May ENCODE memories.
    ENCODE = 1 << 0
    #: May RECALL / QUERY / PLAN / REASON.
    RECALL = 1 << 1
    #: May FORGET memories.
    FORGET = 1 << 2
    #: May LINK / UNLINK edges.
    LINK = 1 << 3
    #: May upload schemas.
    SCHEMA_UPLOAD = 1 << 4
    #: May call ADMIN_* ops, including key minting and revocation.
    ADMIN = 1 << 5
    #: May run ops on behalf of another identity via ``act_as``.
    ACT_AS = 1 << 6
    #: May register, inspect and remove the namespace's own provider credential.
    #: Separate from :attr:`ADMIN` because a tenant who runs their own extraction
    #: budget needs it, and separate from the write bundle because handing it out
    #: with ordinary write access would let any key that can store a memory also
    #: replace the key that pays for processing it.
    LLM_CREDENTIAL = 1 << 7
    #: May run the operations that move a claim's currency: resolve-conflict,
    #: retract, void and re-tier. Never sufficient on its own — each also
    #: requires the acting identity's trust tier to be at least the highest tier
    #: present in the contest.
    RESOLVE = 1 << 8
    #: May read namespace configuration through the extractor list.
    INTROSPECT = 1 << 9
    #: May replace and drop declared types in the caller's schema scope.
    SCHEMA_ADMIN = 1 << 10
    #: May cancel a backfill in the caller's scope by its id.
    MAINTENANCE = 1 << 11

    #: Every capability bit this protocol defines. A bitfield carrying anything
    #: outside this mask names a capability that does not exist.
    ALL = (
        ENCODE
        | RECALL
        | FORGET
        | LINK
        | SCHEMA_UPLOAD
        | ADMIN
        | ACT_AS
        | LLM_CREDENTIAL
        | RESOLVE
        | INTROSPECT
        | SCHEMA_ADMIN
        | MAINTENANCE
    )

    #: Read, write and link: the bundle an ordinary space key carries.
    STANDARD_SPACE = ENCODE | RECALL | FORGET | LINK
    #: Read-only observer, including namespace configuration reads.
    READ_ONLY = RECALL | INTROSPECT
    #: Ordinary reads, writes, additive schema uploads and configuration reads.
    READ_WRITE = ENCODE | RECALL | FORGET | LINK | SCHEMA_UPLOAD | INTROSPECT
    #: Full powers including admin; excludes act-as and claim resolution.
    FULL = (
        ENCODE
        | RECALL
        | FORGET
        | LINK
        | SCHEMA_UPLOAD
        | ADMIN
        | LLM_CREDENTIAL
        | INTROSPECT
        | SCHEMA_ADMIN
        | MAINTENANCE
    )

    #: Bits that never survive a delegation hop: each one mints, grants or widens
    #: authority, and authority a delegated principal holds outlives the request
    #: it was delegated for. :attr:`ADMIN` mints and revokes keys, so a delegate
    #: holding it can issue itself a credential its delegator never authorized;
    #: :attr:`ACT_AS` is the right to delegate, so a delegate holding it
    #: re-delegates; :attr:`LLM_CREDENTIAL` replaces the credential the namespace
    #: pays with.
    NON_DELEGABLE = ADMIN | ACT_AS | LLM_CREDENTIAL

    #: Bits that may survive a delegation hop, subject to the delegator holding
    #: them and the delegation naming them.
    DELEGABLE = ALL & ~NON_DELEGABLE

    @staticmethod
    def delegated(delegator: int, grant: int) -> int:
        """Effective permissions of a delegated (``act_as``) identity:
        ``grant & delegator & DELEGABLE``.

        Three bounds, all of them hard. The delegation must name a bit
        (``grant``); the delegator must hold it; and the bit must be delegable.
        Nothing is ORed in, so a delegated identity is never a superset of its
        delegator and a delegation that names nothing receives nothing — a caller
        that wants the standard space set must name it.
        """
        return grant & delegator & Permissions.DELEGABLE


@dataclass
class SpacePermissions:
    """The per-verb capability grants the server resolved for the authenticated agent."""

    can_encode: bool
    can_recall: bool
    can_plan: bool
    can_reason: bool
    can_forget: bool
    can_admin: bool
    # Authorizes the connection to run an op *on behalf of another identity*
    # via the per-request ``act_as`` field. Held only by a trusted service
    # principal (an edge / gateway); a normal agent's key never carries it, and
    # it does not widen what the connection's own agent may do.
    can_act_as: bool = False
    # Authorizes the operations that move a claim's currency —
    # resolve-conflict, retract, void and re-tier. Insufficient on its own:
    # each also requires the acting identity's trust tier to be at least the
    # highest tier present in the contest, which this connection-level boolean
    # cannot express. A connection holding it can still be refused a
    # particular contest.
    can_resolve: bool = False

    def to_map(self) -> dict[str, Any]:
        return {
            "can_encode": self.can_encode,
            "can_recall": self.can_recall,
            "can_plan": self.can_plan,
            "can_reason": self.can_reason,
            "can_forget": self.can_forget,
            "can_admin": self.can_admin,
            "can_act_as": self.can_act_as,
            "can_resolve": self.can_resolve,
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> SpacePermissions:
        _closed_map(
            m,
            "can_encode",
            "can_recall",
            "can_plan",
            "can_reason",
            "can_forget",
            "can_admin",
            "can_act_as",
            "can_resolve",
        )
        return cls(
            _wire_bool(m["can_encode"], "can_encode"),
            _wire_bool(m["can_recall"], "can_recall"),
            _wire_bool(m["can_plan"], "can_plan"),
            _wire_bool(m["can_reason"], "can_reason"),
            _wire_bool(m["can_forget"], "can_forget"),
            _wire_bool(m["can_admin"], "can_admin"),
            # REQUIRED, not defaulted. This read `m.get("can_act_as", False)`
            # to tolerate a server that predates the field — but every server
            # emits it now (`brain-protocol` declares it `pub can_act_as:
            # bool`, no default), so the tolerance only fires on a malformed
            # frame, and `False` is a legitimate-looking value: the SDK would
            # silently decide the connection may not act-as instead of saying
            # the handshake was unreadable. Rust has always read it strictly.
            _wire_bool(m["can_act_as"], "can_act_as"),
            # Required for the same reason: the server declares it with no
            # default, so an absent key is a malformed handshake and not a
            # connection that may not resolve contests.
            _wire_bool(m["can_resolve"], "can_resolve"),
        )


@dataclass
class ServerFeatures:
    """Server-side limits and options surfaced in WELCOME — payload cap, stream cap, idle timeout, and accepted auth methods."""

    max_payload_size: int
    max_concurrent_streams: int
    idle_timeout_seconds: int
    auth_methods: list[int]

    def to_map(self) -> dict[str, Any]:
        return {
            "max_payload_size": self.max_payload_size,
            "max_concurrent_streams": self.max_concurrent_streams,
            "idle_timeout_seconds": self.idle_timeout_seconds,
            "auth_methods": list(self.auth_methods),
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> ServerFeatures:
        _closed_map(
            m, "max_payload_size", "max_concurrent_streams", "idle_timeout_seconds", "auth_methods"
        )
        return cls(
            _wire_uint(m["max_payload_size"], "max_payload_size", 32),
            _wire_uint(m["max_concurrent_streams"], "max_concurrent_streams", 32),
            _wire_uint(m["idle_timeout_seconds"], "idle_timeout_seconds", 32),
            [_wire_enum(method, AuthMethod) for method in m["auth_methods"]],
        )


@dataclass
class WelcomePayload:
    """WELCOME (``0x0081``). The server's handshake reply: its id, the connection id, shared capabilities, and server limits."""

    server_id: str
    connection_id: bytes  # 16-byte byte string
    capabilities: HelloCapabilities
    server_features: ServerFeatures

    def to_map(self) -> dict[str, Any]:
        return {
            "server_id": self.server_id,
            "connection_id": self.connection_id,
            "capabilities": self.capabilities.to_map(),
            "server_features": self.server_features.to_map(),
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> WelcomePayload:
        _closed_map(m, "server_id", "connection_id", "capabilities", "server_features")
        return cls(
            _wire_str(m["server_id"], "server_id"),
            _wire_uuid(m["connection_id"], "connection_id"),
            HelloCapabilities.from_map(m["capabilities"]),
            ServerFeatures.from_map(m["server_features"]),
        )


@dataclass
class AuthOkPayload:
    """AUTH_OK (``0x0082``). The successful-auth reply: the server-resolved space id (the derived 16-byte storage id), bound shard, granted permissions, resolved namespace, and server clock."""

    space_id: bytes  # 16-byte byte string (derived storage id)
    bound_shard_id: int
    permissions: SpacePermissions
    # Owning tenant the connection resolved to (server-derived from auth).
    # Empty when the connection resolves to the reserved `brain` system
    # namespace. Read-only — the client never sends a namespace.
    namespace: str
    server_time_unix_nanos: int
    # The name the key binds its space by: the string `space_id` derives from
    # in `namespace`, and the same string a delegated request names as
    # `act_as.space`. None for a key minted by storage id, whose space has no
    # name.
    space_name: Optional[str] = None

    def to_map(self) -> dict[str, Any]:
        return {
            "space_id": self.space_id,
            "space_name": self.space_name,
            "bound_shard_id": self.bound_shard_id,
            "permissions": self.permissions.to_map(),
            "namespace": self.namespace,
            "server_time_unix_nanos": self.server_time_unix_nanos,
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> AuthOkPayload:
        _closed_map(
            m,
            "space_id",
            "space_name",
            "bound_shard_id",
            "permissions",
            "namespace",
            "server_time_unix_nanos",
        )
        return cls(
            _wire_uuid(m["space_id"], "space_id"),
            _wire_uint(m["bound_shard_id"], "bound_shard_id", 16),
            SpacePermissions.from_map(m["permissions"]),
            # REQUIRED, same reasoning as `can_act_as` above: the server
            # declares `pub namespace: String` with no default, and an empty
            # string is a plausible-looking namespace rather than an obvious
            # failure.
            _wire_str(m["namespace"], "namespace"),
            _wire_uint(m["server_time_unix_nanos"], "server_time_unix_nanos", 64),
            _wire_optional(m.get("space_name"), "space_name", _wire_str),
        )


# ===========================================================================
# Keepalive (PING / PONG / SERVER_PING / CLIENT_PONG).
#
# Map keys are the CBOR field names on the wire and must match the server's
# brain-protocol definitions byte-for-byte. `from_map` tolerates a missing
# timestamp (defaults 0) so a malformed heartbeat still round-trips.
# ===========================================================================


@dataclass
class ByeRequest:
    """BYE (``0x001F``) — end the session cleanly.

    A goodbye is a CBOR map, **not** an empty payload: zero bytes does not
    decode as a ``ByeRequest``. The server tolerates zero bytes rather than
    rejecting, and the corpus ``req_bye`` vector pins the correct form.

    ``reason`` is written unconditionally, as ``null`` when absent, mirroring
    the server's attribute-free ``Option<String>``. The server accepts an
    omitted field too — serde visits ``none`` for a missing ``Option`` — but
    mirroring keeps the manifest comparison free of exceptions.
    """

    reason: Optional[str] = None

    def to_map(self) -> dict[str, Any]:
        return {"reason": self.reason}

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> ByeRequest:
        return cls(_wire_optional(m.get("reason"), "reason", _wire_str))


@dataclass
class PingRequest:
    """PING (0x0010, client->server) — RTT probe."""

    client_timestamp_unix_nanos: int

    def to_map(self) -> dict[str, Any]:
        return {"client_timestamp_unix_nanos": self.client_timestamp_unix_nanos}

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> PingRequest:
        return cls(
            _wire_uint(m.get("client_timestamp_unix_nanos", 0), "client_timestamp_unix_nanos", 64)
        )


@dataclass
class PongResponse:
    """PONG (0x0090, server->client) — reply to PING."""

    client_timestamp_unix_nanos: int
    server_timestamp_unix_nanos: int

    def to_map(self) -> dict[str, Any]:
        return {
            "client_timestamp_unix_nanos": self.client_timestamp_unix_nanos,
            "server_timestamp_unix_nanos": self.server_timestamp_unix_nanos,
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> PongResponse:
        return cls(
            _wire_uint(m.get("client_timestamp_unix_nanos", 0), "client_timestamp_unix_nanos", 64),
            _wire_uint(m.get("server_timestamp_unix_nanos", 0), "server_timestamp_unix_nanos", 64),
        )


@dataclass
class ServerPingResponse:
    """SERVER_PING (0x0091, server->client) — idle-timer heartbeat."""

    server_timestamp_unix_nanos: int

    def to_map(self) -> dict[str, Any]:
        return {"server_timestamp_unix_nanos": self.server_timestamp_unix_nanos}

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> ServerPingResponse:
        return cls(
            _wire_uint(m.get("server_timestamp_unix_nanos", 0), "server_timestamp_unix_nanos", 64)
        )


@dataclass
class ClientPongRequest:
    """CLIENT_PONG (0x0011, client->server) — reply to SERVER_PING."""

    server_timestamp_unix_nanos: int
    client_timestamp_unix_nanos: int

    def to_map(self) -> dict[str, Any]:
        return {
            "server_timestamp_unix_nanos": self.server_timestamp_unix_nanos,
            "client_timestamp_unix_nanos": self.client_timestamp_unix_nanos,
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> ClientPongRequest:
        return cls(
            _wire_uint(m.get("server_timestamp_unix_nanos", 0), "server_timestamp_unix_nanos", 64),
            _wire_uint(m.get("client_timestamp_unix_nanos", 0), "client_timestamp_unix_nanos", 64),
        )


# ===========================================================================
# Per-request effective identity (``act_as``).
# ===========================================================================


@dataclass
class ActAs:
    """Per-request effective-identity selector carried on data-plane op
    requests. When present, the op runs as this ``(namespace, space)`` on
    behalf of the authenticated connection principal; when absent (the common
    case, omitted on the wire) the op runs as the connection's own key-bound
    identity.

    ``space`` is the human-readable structured space string (e.g.
    ``"support-bot:user123"``) and encodes as a CBOR text string; the server
    derives the 16-byte storage id from ``(namespace, space)``. It is NOT
    called ``space_id``: that name means the derived 16-byte id everywhere
    else in this protocol, and using it for the input string too meant one
    sentence had to carry both. An empty
    string selects the key-bound space. ``grant`` names the capability bits the
    op runs with: the effective identity receives ``grant & principal &
    DELEGABLE`` and nothing more, so a selector must name every bit its op needs
    and a grant of zero conveys no capability at all. A bit outside
    :attr:`Permissions.DELEGABLE`, or one the connection principal does not
    itself hold, is refused rather than masked off. Zero is omitted on the wire.

    Honored server-side only when the connection principal holds
    ``can_act_as`` and ``namespace`` lies within its granted allowlist —
    otherwise the op is rejected with ``ActAsDenied``. This is the wire form
    only; the trust model is enforced by the server, not this codec.
    """

    namespace: str
    space: str
    grant: int = 0
    subject: str = ""

    def to_map(self) -> dict[str, Any]:
        m: dict[str, Any] = {"namespace": self.namespace, "space": self.space}
        if self.subject:
            m["subject"] = self.subject
        if self.grant:
            m["grant"] = self.grant
        return m

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> ActAs:
        _closed_map(m, "namespace", "space", "subject", "grant")
        return cls(
            _wire_str(m["namespace"], "namespace"),
            _wire_str(m["space"], "space"),
            _wire_uint(m.get("grant", 0), "grant", 32),
            _wire_str(m.get("subject", ""), "subject"),
        )


# ===========================================================================
# ENCODE / ENCODE_VECTOR_DIRECT.
# ===========================================================================


@dataclass
class EdgeRequest:
    """A caller-supplied edge to attach at encode time: target memory, edge kind, and weight."""

    target: int  # u128 MemoryId
    kind: int
    weight: float  # f32

    def to_map(self) -> dict[str, Any]:
        return {
            "target": self.target,
            "kind": self.kind,
            "weight": round_f32(self.weight),
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> EdgeRequest:
        return cls(
            _wire_uint(m["target"], "target", 128),
            _wire_enum(m["kind"], EdgeKind),
            _wire_float(m["weight"], "weight"),
        )


TimePrecision = Literal[
    "Year",
    "Season",
    "Month",
    "Week",
    "Day",
    "PartOfDay",
    "Hour",
    "Minute",
    "Second",
    "Nanos",
    "Unknown",
    "UnknownWithinRange",
]
Polarity = Literal["positive", "negative"]
Modality = Literal[
    "actual",
    "possible",
    "expected",
    "intended",
    "scheduled",
    "desired",
    "required",
    "permitted",
    "counterfactual",
    "recommended",
    # The source asks whether the proposition holds and states nothing about it.
    "asked",
]
Recurrence = Literal["single", "recurring"]
# What kind of content a memory is, as the writer declares it.
SourceKindWire = Literal[
    "conversation_turn",
    "document",
    "email",
    "note",
    "log",
    "tool_output",
    "instructions",
    "narrative",
    "form",
]
# What kind of agent produced a memory.
AgentKindWire = Literal["person", "agent", "service", "tool", "device"]
# The most participants one source context declares.
MAX_PARTICIPANTS = 64

_StagePolarity = Literal["affirmed", "denied"]
_StageModality = Literal[
    "actual",
    "habitual",
    "planned",
    "scheduled",
    "hypothetical",
    "asked",
    "permitted",
    "desired",
    "possible",
    "expected",
    "required",
    "counterfactual",
    "recommended",
]


class _CivilDateTimeFields(TypedDict):
    year: int
    month: int
    day: int
    hour: int
    minute: int
    second: int
    nanosecond: int


@dataclass(frozen=True)
class CivilDateTime:
    """A Gregorian wall clock with no implied UTC offset."""

    year: int
    month: int
    day: int
    hour: int = 0
    minute: int = 0
    second: int = 0
    nanosecond: int = 0

    def to_map(self) -> _CivilDateTimeFields:
        return {
            "year": self.year,
            "month": self.month,
            "day": self.day,
            "hour": self.hour,
            "minute": self.minute,
            "second": self.second,
            "nanosecond": self.nanosecond,
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> CivilDateTime:
        _closed_map(m, "year", "month", "day", "hour", "minute", "second", "nanosecond")
        year = _wire_signed(m["year"], "year", 32)
        month = _wire_uint(m["month"], "month", 8)
        day = _wire_uint(m["day"], "day", 8)
        hour = _wire_uint(m["hour"], "hour", 8)
        minute = _wire_uint(m["minute"], "minute", 8)
        second = _wire_uint(m["second"], "second", 8)
        nanosecond = _wire_uint(m["nanosecond"], "nanosecond", 32)
        if not 1 <= month <= 12 or not 1 <= day <= monthrange(year, month)[1]:
            raise ValueError("invalid civil date")
        if hour >= 24 or minute >= 60 or second >= 60 or nanosecond >= 1_000_000_000:
            raise ValueError("invalid civil time")
        return cls(year, month, day, hour, minute, second, nanosecond)


class _CivilPoint(TypedDict):
    Civil: _CivilDateTimeFields


class _InstantPoint(TypedDict):
    Instant: int


TimePoint = _CivilPoint | _InstantPoint


def _wire_signed(value: object, name: str, bits: int) -> int:
    limit = 1 << (bits - 1)
    if type(value) is not int or not -limit <= value < limit:
        raise ValueError(f"{name} must be a signed {bits}-bit integer")
    return value


def _decode_time_point(value: object) -> TimePoint:
    tag, entry = _event_tagged(value)
    if tag == "Civil":
        return _CivilPoint(Civil=CivilDateTime.from_map(_as_map(entry)).to_map())
    if tag == "Instant":
        return _InstantPoint(Instant=_wire_signed(entry, "Instant", 128))
    raise ValueError("unknown time point")


class _IanaZone(TypedDict):
    iana: str


class _OffsetZone(TypedDict):
    offset: int


TimeZone = _IanaZone | _OffsetZone | Literal["floating"]


def _decode_time_zone(value: object) -> TimeZone:
    if value == "floating":
        return "floating"
    tag, entry = _event_tagged(value)
    if tag == "iana":
        return _IanaZone(iana=_event_text(entry))
    if tag == "offset":
        offset = _wire_signed(entry, "offset", 32)
        if not -86_400 < offset < 86_400:
            raise ValueError("zone offset must be less than a day in either direction")
        return _OffsetZone(offset=offset)
    raise ValueError("unknown time zone")


class _CreatedAtFields(TypedDict):
    value: TimePoint
    precision: TimePrecision
    zone: TimeZone | None


@dataclass(frozen=True)
class CreatedAt:
    """Source creation time at its stated precision."""

    value: TimePoint
    precision: TimePrecision
    zone: TimeZone | None = None

    def __post_init__(self) -> None:
        if self.precision in ("Unknown", "UnknownWithinRange"):
            raise ValueError("created_at requires a definite precision")

    def to_map(self) -> _CreatedAtFields:
        return _CreatedAtFields(value=self.value, precision=self.precision, zone=self.zone)

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> CreatedAt:
        _closed_map(m, "value", "precision", "zone")
        value = _decode_time_point(m["value"])
        zone = _optional_value(m.get("zone"), _decode_time_zone)
        if "Instant" in value and zone == "floating":
            raise ValueError("an absolute source instant cannot have a floating zone")
        return cls(
            value,
            _event_variant(m["precision"], get_args(TimePrecision)),
            zone,
        )


@dataclass(frozen=True)
class Source:
    """The supplied source record and its containing record."""

    id: str | None = None
    title: str | None = None
    part_of: str | None = None

    def to_map(self) -> dict[str, Any]:
        return {"id": self.id, "title": self.title, "part_of": self.part_of}

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> Source:
        _closed_map(m, "id", "title", "part_of")
        return cls(
            _optional_text(m.get("id")),
            _optional_text(m.get("title")),
            _optional_text(m.get("part_of")),
        )


@dataclass(frozen=True)
class SourceAttachment:
    """An attachment's textual representation and media type."""

    text: str
    media_type: str

    def to_map(self) -> dict[str, Any]:
        return {"text": self.text, "media_type": self.media_type}

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> SourceAttachment:
        _closed_map(m, "text", "media_type")
        return cls(_event_text(m["text"]), _event_text(m["media_type"]))


@dataclass(frozen=True)
class AudienceMember:
    agent: str
    primary: bool

    def to_map(self) -> dict[str, Any]:
        return {"agent": self.agent, "primary": self.primary}

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> AudienceMember:
        _closed_map(m, "agent", "primary")
        return cls(_event_text(m["agent"]), _wire_bool(m["primary"]))


@dataclass(frozen=True)
class SourceSegment:
    span: Span
    created_at: CreatedAt | None = None
    creator: str | None = None

    def to_map(self) -> dict[str, Any]:
        return {
            "span": self.span,
            "created_at": None if self.created_at is None else self.created_at.to_map(),
            "creator": self.creator,
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> SourceSegment:
        _closed_map(m, "span", "created_at", "creator")
        return cls(
            _decode_span(m["span"]),
            _optional_from_map(m.get("created_at"), CreatedAt.from_map),
            _optional_text(m.get("creator")),
        )


@dataclass
class SourceContext:
    """Provenance supplied separately from the utterance."""

    created_at: CreatedAt | None = None
    creator: str | None = None
    submitter: str | None = None
    audience: list[AudienceMember] = field(default_factory=list)
    source: Source | None = None
    attachments: list[SourceAttachment] = field(default_factory=list)
    lang: str | None = None
    region: str | None = None
    segments: list[SourceSegment] = field(default_factory=list)
    # What kind of content the memory is. Omitted from the map when undeclared.
    source_kind: SourceKindWire | None = None
    # What kind of agent ``creator`` is. Omitted from the map when undeclared.
    creator_kind: AgentKindWire | None = None
    # Everyone taking part in the content, at most ``MAX_PARTICIPANTS``. With
    # no primary ``audience`` member, the single participant other than the
    # speaker is the addressee. Omitted from the map when empty.
    participants: list[str] = field(default_factory=list)
    # A group the content addresses as its reader, such as "employees".
    audience_group: str | None = None
    # The principal an agent creator acts for.
    on_behalf_of: str | None = None
    # The organization the creator speaks for.
    organization: str | None = None

    def to_map(self) -> dict[str, Any]:
        m: dict[str, Any] = {
            "created_at": None if self.created_at is None else self.created_at.to_map(),
            "creator": self.creator,
            "submitter": self.submitter,
            "audience": [member.to_map() for member in self.audience],
            "source": _optional_map(self.source),
            "attachments": [attachment.to_map() for attachment in self.attachments],
            "lang": self.lang,
            "region": self.region,
            "segments": [segment.to_map() for segment in self.segments],
        }
        if self.participants:
            m["participants"] = list(self.participants)
        m.update(
            _present_fields(
                source_kind=self.source_kind,
                creator_kind=self.creator_kind,
                audience_group=self.audience_group,
                on_behalf_of=self.on_behalf_of,
                organization=self.organization,
            )
        )
        return {key: m[key] for key in _SOURCE_CONTEXT_KEYS if key in m}

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> SourceContext:
        _closed_map(
            m,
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
        )
        participants = [_event_text(name) for name in _event_array(m.get("participants", []))]
        if len(participants) > MAX_PARTICIPANTS:
            raise ValueError(f"expected at most {MAX_PARTICIPANTS} participants")
        source_kind = m.get("source_kind")
        creator_kind = m.get("creator_kind")
        return cls(
            _optional_from_map(m.get("created_at"), CreatedAt.from_map),
            _optional_text(m.get("creator")),
            _optional_text(m.get("submitter")),
            _decode_bounded_maps(m["audience"], AudienceMember.from_map, 4096),
            _optional_from_map(m.get("source"), Source.from_map),
            _decode_attachments(m["attachments"]),
            _optional_text(m.get("lang")),
            _optional_text(m.get("region")),
            _decode_bounded_maps(m["segments"], SourceSegment.from_map, 4096),
            None
            if source_kind is None
            else cast("SourceKindWire", _wire_choice(source_kind, get_args(SourceKindWire))),
            None
            if creator_kind is None
            else cast("AgentKindWire", _wire_choice(creator_kind, get_args(AgentKindWire))),
            participants,
            _optional_text(m.get("audience_group")),
            _optional_text(m.get("on_behalf_of")),
            _optional_text(m.get("organization")),
        )


# The CBOR key order of a source context, as the server encodes it.
_SOURCE_CONTEXT_KEYS = (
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
)


_Decoded = TypeVar("_Decoded")


def _optional_map(value: _WirePayload | None) -> dict[str, Any] | None:
    return None if value is None else value.to_map()


def _optional_from_map(
    value: object, decode: Callable[[dict[str, Any]], _Decoded]
) -> _Decoded | None:
    return None if value is None else decode(_as_map(value))


def _optional_value(value: object, decode: Callable[[object], _Decoded]) -> _Decoded | None:
    return None if value is None else decode(value)


def _optional_text(value: object) -> str | None:
    return _optional_value(value, _event_text)


def _decode_bounded_maps(
    value: object, decode: Callable[[dict[str, Any]], _Decoded], limit: int
) -> list[_Decoded]:
    rows = _event_array(value)
    if len(rows) > limit:
        raise ValueError(f"expected at most {limit} rows")
    return [decode(_as_map(row)) for row in rows]


def _present_fields(**values: object) -> dict[str, Any]:
    return {key: value for key, value in values.items() if value is not None}


def _decode_attachments(value: object) -> list[SourceAttachment]:
    return _decode_bounded_maps(value, SourceAttachment.from_map, 16)


def _attachment_fields(attachments: list[SourceAttachment]) -> dict[str, Any]:
    """The `attachments` entry of a recalled memory or turn; absent when it has none."""
    if not attachments:
        return {}
    return {"attachments": [attachment.to_map() for attachment in attachments]}


def _decode_optional_txn_id(value: object) -> bytes | None:
    return _wire_optional(value, "txn_id", _wire_uuid)


@dataclass
class EncodeRequest:
    """ENCODE (``0x0020``). Store an utterance with optional source context."""

    text: str
    session_id: int  # u64
    txn_id: Optional[bytes]  # 16-byte byte string or None
    source_context: SourceContext | None = None
    # Effective identity this encode runs as. Omitted from the CBOR map when
    # None so the common single-tenant path stays byte-identical.
    act_as: Optional[ActAs] = None
    # Write-completion mode. ``WaitMode.ACK`` (the default) is omitted from the
    # CBOR map so the common write stays byte-identical; ``WaitMode.DERIVED``
    # blocks for async derivation and is encoded as the bare integer ``1``,
    # after which the ENCODE_RESP carries a populated ``trace``. Reads use
    # ``trace`` instead — writes never carry it.
    wait: int = WaitMode.ACK
    # Opt out of content dedup and force a distinct memory. Default False: Brain
    # dedupes by space, session, text and normalized creator and
    # returns the existing memory (``was_deduplicated = True``) without writing.
    # Set True when the same text is a genuinely distinct observation that must
    # coexist (e.g. the same fact recorded at a different source creation time).
    # Omitted from the CBOR map when False so the default path stays
    # byte-identical.
    allow_duplicates: bool = False

    def to_map(self) -> dict[str, Any]:
        m: dict[str, Any] = {
            "text": self.text,
            "session_id": self.session_id,
            "txn_id": self.txn_id,
        }
        if self.source_context is not None:
            m["source_context"] = self.source_context.to_map()
        if self.act_as is not None:
            m["act_as"] = self.act_as.to_map()
        if self.wait != WaitMode.ACK:
            m["wait"] = self.wait
        if self.allow_duplicates:
            m["allow_duplicates"] = self.allow_duplicates
        return m

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> EncodeRequest:
        _closed_map(
            m,
            "text",
            "session_id",
            "txn_id",
            "source_context",
            "act_as",
            "wait",
            "allow_duplicates",
        )
        act_as = m.get("act_as")
        return cls(
            _event_text(m["text"]),
            _wire_uint(m["session_id"], "session_id"),
            _decode_optional_txn_id(m["txn_id"]),
            _optional_from_map(m.get("source_context"), SourceContext.from_map),
            _optional_from_map(act_as, ActAs.from_map),
            _wire_enum(m.get("wait", WaitMode.ACK), WaitMode),
            _wire_bool(m.get("allow_duplicates", False)),
        )


@dataclass
class EncodeVectorDirectRequest:
    """The embedding rides the trailing raw little-endian f32 section, never
    the CBOR map. ``vector`` is excluded from ``to_map`` and reattached by
    ``encode_payload`` / ``decode_payload``.
    """

    text: str
    model_fingerprint: bytes  # 16-byte byte string
    session_id: int
    kind: int
    salience_hint: float  # f32
    edges: list[EdgeRequest]
    txn_id: Optional[bytes]
    deduplicate: bool
    vector: list[float] = field(default_factory=list)
    source_context: SourceContext | None = None

    # Effective identity this direct-vector encode runs as. Omitted from the CBOR map
    # when None so the common single-tenant path stays byte-identical.
    act_as: Optional[ActAs] = None

    def to_map(self) -> dict[str, Any]:
        m: dict[str, Any] = {"text": self.text}
        if self.source_context is not None:
            m["source_context"] = self.source_context.to_map()
        m.update(
            {
                "model_fingerprint": self.model_fingerprint,
                "session_id": self.session_id,
                "kind": self.kind,
                "salience_hint": round_f32(self.salience_hint),
                "edges": [e.to_map() for e in self.edges],
                "txn_id": self.txn_id,
                "deduplicate": self.deduplicate,
            }
        )
        if self.act_as is not None:
            m["act_as"] = self.act_as.to_map()
        return m

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> EncodeVectorDirectRequest:
        _closed_map(
            m,
            "text",
            "source_context",
            "model_fingerprint",
            "session_id",
            "kind",
            "salience_hint",
            "edges",
            "txn_id",
            "deduplicate",
            "act_as",
        )
        act_as = m.get("act_as")
        return cls(
            _event_text(m["text"]),
            _wire_uuid(m["model_fingerprint"], "model_fingerprint"),
            _wire_uint(m["session_id"], "session_id"),
            _wire_enum(m["kind"], MemoryKind),
            _wire_float(m["salience_hint"], "salience_hint"),
            [EdgeRequest.from_map(_as_map(e)) for e in _event_array(m["edges"])],
            _decode_optional_txn_id(m["txn_id"]),
            _wire_bool(m["deduplicate"]),
            source_context=_optional_from_map(m.get("source_context"), SourceContext.from_map),
            act_as=_optional_from_map(act_as, ActAs.from_map),
        )


@dataclass
class EncodeResponse:
    """ENCODE_RESP (``0x00A0``). The stored memory's id plus write-path outcome: dedup flag, salience, auto-edge count, LSN, and the pending background stages."""

    memory_id: int  # u128
    was_deduplicated: bool
    salience: float  # f32
    auto_edges_added: int
    lsn: int
    space_id: bytes  # 16-byte byte string (derived storage id)
    session_id: int
    kind: int
    ingested_at: int
    edges_out_count: int
    embedding_model_fp: bytes
    pending_stages: list[int]
    has_active_schema: bool
    # Full synchronous write-analysis trace, present only when the request set
    # ``trace = True``; omitted from the CBOR map otherwise.
    trace: Optional[EncodeTrace] = None
    # Memories of the space still queued for embedding and extraction when
    # this write was acknowledged. Lag is not an error: a write is refused for
    # lag only once the space stays above its budget past the write's deadline.
    processing_lag: int = 0

    def to_map(self) -> dict[str, Any]:
        m: dict[str, Any] = {
            "memory_id": self.memory_id,
            "was_deduplicated": self.was_deduplicated,
            "salience": round_f32(self.salience),
            "auto_edges_added": self.auto_edges_added,
            "lsn": self.lsn,
            "space_id": self.space_id,
            "session_id": self.session_id,
            "kind": self.kind,
            "ingested_at": self.ingested_at,
            "edges_out_count": self.edges_out_count,
            "embedding_model_fp": self.embedding_model_fp,
            "pending_stages": list(self.pending_stages),
            "has_active_schema": self.has_active_schema,
        }
        if self.trace is not None:
            m["trace"] = self.trace.to_map()
        m["processing_lag"] = self.processing_lag
        return m

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> EncodeResponse:
        _closed_map(m, *(entry.name for entry in fields(cls)))
        return cls(
            _wire_uint(m["memory_id"], "memory_id", 128),
            _wire_bool(m["was_deduplicated"]),
            _wire_float(m["salience"], "salience"),
            _wire_uint(m["auto_edges_added"], "auto_edges_added", 32),
            _wire_uint(m["lsn"], "lsn"),
            _wire_uuid(m["space_id"], "space_id"),
            _wire_uint(m["session_id"], "session_id"),
            _wire_enum(m["kind"], MemoryKind),
            _wire_uint(m["ingested_at"], "ingested_at"),
            _wire_uint(m["edges_out_count"], "edges_out_count", 32),
            _wire_uuid(m["embedding_model_fp"], "embedding_model_fp"),
            [_wire_enum(stage, StageKind) for stage in _event_array(m["pending_stages"])],
            _wire_bool(m["has_active_schema"]),
            _optional_from_map(m.get("trace"), EncodeTrace.from_map),
            _wire_uint(m.get("processing_lag", 0), "processing_lag"),
        )


# ===========================================================================
# ENCODE trace (opt-in synchronous write-analysis).
# ===========================================================================


class EncodeTraceStageStatus:
    """Terminal status of one ENCODE-trace phase, as its on-wire integer discriminant."""

    OK = 0
    SKIPPED = 1
    FAILED = 2
    TIMEOUT = 3


@dataclass
class EncodeTraceStage:
    """One phase in an ENCODE-trace timeline: its name, terminal status, latency (µs), and a free-form detail string."""

    name: str
    status: int
    latency_us: int
    detail: str
    # The concrete data this stage produced (embed -> vector, persist ->
    # record, extractor -> graph, ...). Present only when the caller set
    # ``trace = True`` and the stage produced inspectable output; omitted from
    # the CBOR map otherwise so existing traces stay byte-identical.
    artifact: Optional[EncodeStageArtifact] = None

    def to_map(self) -> dict[str, Any]:
        m: dict[str, Any] = {
            "name": self.name,
            "status": self.status,
            "latency_us": self.latency_us,
            "detail": self.detail,
        }
        if self.artifact is not None:
            m["artifact"] = self.artifact.to_map()
        return m

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> EncodeTraceStage:
        return cls(
            _event_text(m["name"]),
            _wire_enum(m["status"], EncodeTraceStageStatus),
            _wire_uint(m["latency_us"], "latency_us"),
            _event_text(m["detail"]),
            _optional_from_map(m.get("artifact"), EncodeStageArtifact.from_map),
        )


@dataclass
class EncodeTraceEntity:
    """One entity artifact an ENCODE produced: its id, name, and schema type qname."""

    id: bytes  # 16-byte byte string
    # The entity's readable name, or None when no readable spelling is left: a
    # name lives on the mentions that supplied it, sealed under the
    # contributing subject's data key, and every such subject has been erased.
    # The entity still exists and is still addressable by `id`; only the name
    # is unrecoverable. Not an empty name — substituting one erases the
    # distinction.
    name: Optional[str]
    type_qname: str

    def to_map(self) -> dict[str, Any]:
        return {"id": self.id, "name": self.name, "type_qname": self.type_qname}

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> EncodeTraceEntity:
        return cls(
            _wire_uuid(m["id"], "id"),
            _wire_optional(m.get("name"), "name", _wire_str),
            _wire_str(m["type_qname"], "type_qname"),
        )


@dataclass
class EncodeTraceStatement:
    """One statement artifact an ENCODE produced, flattened to display strings plus its confidence."""

    id: bytes  # 16-byte byte string
    # The subject's readable name, or None when every subject who named that
    # entity has been erased and no readable spelling is left. The statement
    # still holds; only the name is unrecoverable.
    subject_name: Optional[str]
    predicate: str
    # The object's readable name, or None when no readable spelling is left
    # for an entity object. A literal object always carries its text.
    object_name: Optional[str]
    confidence: float  # f32
    # When the statement's EVENT happened, in unix nanos. Omitted from the
    # wire map for a statement with no event time.
    event_at_unix_nanos: Optional[int] = None

    def to_map(self) -> dict[str, Any]:
        m: dict[str, Any] = {
            "id": self.id,
            "subject_name": self.subject_name,
            "predicate": self.predicate,
            "object_name": self.object_name,
            "confidence": round_f32(self.confidence),
        }
        if self.event_at_unix_nanos is not None:
            m["event_at_unix_nanos"] = self.event_at_unix_nanos
        return m

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> EncodeTraceStatement:
        return cls(
            _wire_uuid(m["id"], "id"),
            _wire_optional(m.get("subject_name"), "subject_name", _wire_str),
            _wire_str(m["predicate"], "predicate"),
            _wire_optional(m.get("object_name"), "object_name", _wire_str),
            _wire_float(m["confidence"], "confidence"),
            _wire_optional(m.get("event_at_unix_nanos"), "event_at_unix_nanos", _wire_uint, 64),
        )


@dataclass
class EncodeTraceRelation:
    """One relation artifact an ENCODE produced: the two endpoint names and the connecting predicate."""

    # The source endpoint's readable name, or None when every subject who
    # named that entity has been erased. The edge still holds.
    source_name: Optional[str]
    predicate: str
    # The target endpoint's readable name, or None when every subject who
    # named that entity has been erased. The edge still holds.
    target_name: Optional[str]
    polarity: _StagePolarity
    modality: _StageModality

    def to_map(self) -> dict[str, Any]:
        return {
            "source_name": self.source_name,
            "predicate": self.predicate,
            "target_name": self.target_name,
            "polarity": self.polarity,
            "modality": self.modality,
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> EncodeTraceRelation:
        return cls(
            _wire_optional(m.get("source_name"), "source_name", _wire_str),
            _wire_str(m["predicate"], "predicate"),
            _wire_optional(m.get("target_name"), "target_name", _wire_str),
            _event_variant(m["polarity"], get_args(_StagePolarity)),
            _event_variant(m["modality"], get_args(_StageModality)),
        )


@dataclass
class EncodeTraceIndex:
    """One index the write landed in, with the outcome status (an ``EncodeTraceStageStatus`` int)."""

    name: str
    status: int

    def to_map(self) -> dict[str, Any]:
        return {"name": self.name, "status": self.status}

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> EncodeTraceIndex:
        return cls(_wire_str(m["name"], "name"), _wire_enum(m["status"], EncodeTraceStageStatus))


@dataclass
class EncodeTraceDedup:
    """The dedup verdict carried on an ENCODE trace: whether the write deduplicated and, if so, the matched memory id."""

    was_deduplicated: bool
    matched_memory_id: Optional[int]  # u128 or None

    def to_map(self) -> dict[str, Any]:
        return {
            "was_deduplicated": self.was_deduplicated,
            "matched_memory_id": self.matched_memory_id,
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> EncodeTraceDedup:
        return cls(
            _wire_bool(m["was_deduplicated"], "was_deduplicated"),
            _wire_optional(m["matched_memory_id"], "matched_memory_id", _wire_uint, 128),
        )


@dataclass
class EncodeTraceArtifacts:
    """What an ENCODE produced, resolved after the async stages drained — entities, statements, relations, indexes, and the dedup verdict."""

    entities: list[EncodeTraceEntity]
    statements: list[EncodeTraceStatement]
    relations: list[EncodeTraceRelation]
    indexes: list[EncodeTraceIndex]
    dedup: EncodeTraceDedup

    def to_map(self) -> dict[str, Any]:
        return {
            "entities": [e.to_map() for e in self.entities],
            "statements": [s.to_map() for s in self.statements],
            "relations": [r.to_map() for r in self.relations],
            "indexes": [i.to_map() for i in self.indexes],
            "dedup": self.dedup.to_map(),
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> EncodeTraceArtifacts:
        return cls(
            [EncodeTraceEntity.from_map(e) for e in m["entities"]],
            [EncodeTraceStatement.from_map(s) for s in m["statements"]],
            [EncodeTraceRelation.from_map(r) for r in m["relations"]],
            [EncodeTraceIndex.from_map(i) for i in m["indexes"]],
            EncodeTraceDedup.from_map(m["dedup"]),
        )


@dataclass
class EncodeTrace:
    """Full synchronous write-analysis trace for one ENCODE (present when the request set ``trace = True``): the per-phase timeline, the produced artifacts, and total latency (µs)."""

    stages: list[EncodeTraceStage]
    artifacts: EncodeTraceArtifacts
    total_latency_us: int

    def to_map(self) -> dict[str, Any]:
        return {
            "stages": [s.to_map() for s in self.stages],
            "artifacts": self.artifacts.to_map(),
            "total_latency_us": self.total_latency_us,
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> EncodeTrace:
        return cls(
            [EncodeTraceStage.from_map(_as_map(s)) for s in _event_array(m["stages"])],
            EncodeTraceArtifacts.from_map(_as_map(m["artifacts"])),
            _wire_uint(m["total_latency_us"], "total_latency_us"),
        )


# ===========================================================================
# Per-stage write artifacts — the concrete data each ENCODE stage produced.
#
# Shared shape for the live ``trace = true`` per-stage ``artifact`` AND the
# durable MEMORY_INSPECT bundle. Every ``EncodeStageArtifact`` field is
# optional and omitted from the CBOR map when empty/absent, matching the
# server's ``skip_serializing_if``: ``vector`` when empty, ``record`` when
# None, ``keyword_fields`` when empty, ``graph`` when None. Field order:
# vector, record, keyword_fields, graph.
# ===========================================================================


@dataclass
class EncodeStageRecord:
    """The durable metadata row a ``persist`` stage wrote."""

    memory_id: int  # u128
    kind: int  # u8
    salience: float  # f32
    ingested_at: int  # u64
    created_at: CreatedAt | None
    vector_dim: int  # u32
    text_len: int  # u32
    lsn: int  # u64

    def to_map(self) -> dict[str, Any]:
        return {
            "memory_id": self.memory_id,
            "kind": self.kind,
            "salience": round_f32(self.salience),
            "ingested_at": self.ingested_at,
            **_present_fields(
                created_at=None if self.created_at is None else self.created_at.to_map()
            ),
            "vector_dim": self.vector_dim,
            "text_len": self.text_len,
            "lsn": self.lsn,
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> EncodeStageRecord:
        _closed_map(m, *(entry.name for entry in fields(cls)))
        return cls(
            _wire_uint(m["memory_id"], "memory_id", 128),
            _wire_uint(m["kind"], "kind", 8),
            _wire_float(m["salience"], "salience"),
            _wire_uint(m["ingested_at"], "ingested_at"),
            _optional_from_map(m.get("created_at"), CreatedAt.from_map),
            _wire_uint(m["vector_dim"], "vector_dim", 32),
            _wire_uint(m["text_len"], "text_len", 32),
            _wire_uint(m["lsn"], "lsn"),
        )


@dataclass
class EncodeStageKeywordField:
    """One text-index field and the analyzed terms the write produced for it."""

    field: str
    terms: list[str]

    def to_map(self) -> dict[str, Any]:
        return {"field": self.field, "terms": list(self.terms)}

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> EncodeStageKeywordField:
        return cls(_wire_str(m["field"], "field"), _wire_list(m["terms"], "terms", _wire_str))


@dataclass
class EncodeGraphNode:
    """A node in the knowledge graph an ENCODE produced."""

    id: bytes  # 16-byte byte string
    # The node's readable name, or None when every subject who named it has
    # been erased and no readable spelling is left. The node is still
    # addressable by `id` and still carries its edges.
    name: Optional[str]
    kind: str
    type_qname: str

    def to_map(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "kind": self.kind,
            "type_qname": self.type_qname,
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> EncodeGraphNode:
        return cls(
            _wire_uuid(m["id"], "id"),
            _wire_optional(m.get("name"), "name", _wire_str),
            _wire_str(m["kind"], "kind"),
            _wire_str(m["type_qname"], "type_qname"),
        )


def _stage_graph_qualifiers(
    m: dict[str, Any],
    relation: bool,
) -> tuple[_StagePolarity | None, _StageModality | None]:
    if relation:
        polarity, modality = m["polarity"], m["modality"]
        if polarity is None or modality is None:
            raise ValueError("relation edges require polarity and modality")
        return (
            _event_variant(polarity, get_args(_StagePolarity)),
            _event_variant(modality, get_args(_StageModality)),
        )
    if "polarity" in m or "modality" in m:
        raise ValueError("only relation edges carry polarity and modality")
    return None, None


@dataclass
class EncodeGraphEdge:
    """A directed edge in the knowledge graph an ENCODE produced."""

    source: bytes  # 16-byte byte string
    target: bytes  # 16-byte byte string
    predicate: str
    kind: str
    confidence: float  # f32
    # When the EVENT this edge records happened, in unix nanos. Omitted for
    # an undated statement and for every non-statement edge kind.
    event_at_unix_nanos: Optional[int] = None
    polarity: _StagePolarity | None = None
    modality: _StageModality | None = None

    def to_map(self) -> dict[str, Any]:
        m: dict[str, Any] = {
            "source": self.source,
            "target": self.target,
            "predicate": self.predicate,
            "kind": self.kind,
            "confidence": round_f32(self.confidence),
        }
        if self.event_at_unix_nanos is not None:
            m["event_at_unix_nanos"] = self.event_at_unix_nanos
        m.update(_present_fields(polarity=self.polarity, modality=self.modality))
        return m

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> EncodeGraphEdge:
        return cls(
            _wire_uuid(m["source"], "source"),
            _wire_uuid(m["target"], "target"),
            _wire_str(m["predicate"], "predicate"),
            _wire_str(m["kind"], "kind"),
            _wire_float(m["confidence"], "confidence"),
            _wire_optional(m.get("event_at_unix_nanos"), "event_at_unix_nanos", _wire_uint, 64),
            *_stage_graph_qualifiers(m, m["kind"] == "relation"),
        )


@dataclass
class EncodeStageGraph:
    """The knowledge graph an ENCODE produced — nodes + directed edges."""

    nodes: list[EncodeGraphNode]
    edges: list[EncodeGraphEdge]

    def to_map(self) -> dict[str, Any]:
        return {
            "nodes": [n.to_map() for n in self.nodes],
            "edges": [e.to_map() for e in self.edges],
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> EncodeStageGraph:
        return cls(
            [EncodeGraphNode.from_map(n) for n in m["nodes"]],
            [EncodeGraphEdge.from_map(e) for e in m["edges"]],
        )


@dataclass
class EncodeStageArtifact:
    """The concrete output one ENCODE stage produced (embed -> vector, persist
    -> record, text-index -> keyword terms, extractor -> graph).
    Every field is optional and omitted from the CBOR map when empty/absent
    (matching the server's ``skip_serializing_if``). The extraction stage may
    include the bounded derivation receipt."""

    vector: list[float] = field(default_factory=list)  # f32 elements
    record: Optional[EncodeStageRecord] = None
    keyword_fields: list[EncodeStageKeywordField] = field(default_factory=list)
    graph: Optional[EncodeStageGraph] = None
    receipt: DerivationReceiptView | None = None

    def to_map(self) -> dict[str, Any]:
        m: dict[str, Any] = {}
        if self.vector:
            m["vector"] = [round_f32(x) for x in self.vector]
        if self.record is not None:
            m["record"] = self.record.to_map()
        if self.keyword_fields:
            m["keyword_fields"] = [k.to_map() for k in self.keyword_fields]
        if self.graph is not None:
            m["graph"] = self.graph.to_map()
        if self.receipt is not None:
            m["receipt"] = self.receipt.to_map()
        return m

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> EncodeStageArtifact:
        return cls(
            [float(x) for x in _event_array(m.get("vector", []))],
            _optional_from_map(m.get("record"), EncodeStageRecord.from_map),
            [
                EncodeStageKeywordField.from_map(_as_map(k))
                for k in _event_array(m.get("keyword_fields", []))
            ],
            _optional_from_map(m.get("graph"), EncodeStageGraph.from_map),
            _optional_from_map(m.get("receipt"), DerivationReceiptView.from_map),
        )


# ===========================================================================
# MEMORY_INSPECT — one memory's durable write-artifact bundle.
# ===========================================================================


class Span(TypedDict):
    """A half-open UTF-8 byte range in the utterance."""

    start: int
    end: int


def _decode_span(value: object) -> Span:
    m = _as_map(value)
    _closed_map(m, "start", "end")
    start = _wire_uint(m["start"], "start", 32)
    end = _wire_uint(m["end"], "end", 32)
    if start >= end:
        raise ValueError("span must be a nonempty UTF-8 byte range")
    return Span(start=start, end=end)


class AssertionId(TypedDict):
    """The scoped identity of one assertion in a published memory generation."""

    memory_id: int
    generation: int
    ordinal: int


def _decode_assertion_id(value: object) -> AssertionId:
    m = _as_map(value)
    _closed_map(m, "memory_id", "generation", "ordinal")
    memory_id = _wire_uint(m["memory_id"], "memory_id", 128)
    generation = _wire_uint(m["generation"], "generation")
    if not memory_id or not generation:
        raise ValueError("assertion identity requires a memory and a derivation generation")
    return AssertionId(
        memory_id=memory_id,
        generation=generation,
        ordinal=_wire_uint(m["ordinal"], "ordinal", 32),
    )


class _KnownTimeBound(TypedDict):
    known: TimePoint


class _UncertainTimeBound(TypedDict):
    uncertain: TimePoint


TimeBound = _KnownTimeBound | _UncertainTimeBound | Literal["open", "unknown", "unresolved"]


def _decode_time_bound(value: object) -> TimeBound:
    if isinstance(value, str):
        return cast("TimeBound", _event_variant(value, ("open", "unknown", "unresolved")))
    tag, entry = _event_tagged(value)
    if tag == "known":
        return _KnownTimeBound(known=_decode_time_point(entry))
    if tag == "uncertain":
        return _UncertainTimeBound(uncertain=_decode_time_point(entry))
    raise ValueError("unknown time bound")


class _ExactOffset(TypedDict):
    exact: str


class _AtMostOffset(TypedDict):
    at_most: str


AnchorOffset = _ExactOffset | _AtMostOffset
AnchorRelation = Literal["before", "after", "during", "starts", "ends", "until"]


class AssertionTimeAnchorView(TypedDict):
    target: AssertionId
    relation: AnchorRelation
    offset: AnchorOffset | None


def _decode_anchor_offset(value: object) -> AnchorOffset:
    tag, entry = _event_tagged(value)
    if tag == "exact":
        return _ExactOffset(exact=_event_text(entry))
    if tag == "at_most":
        return _AtMostOffset(at_most=_event_text(entry))
    raise ValueError("unknown anchor offset")


def _decode_time_anchor(value: object) -> AssertionTimeAnchorView:
    m = _as_map(value)
    _closed_map(m, "target", "relation", "offset")
    return AssertionTimeAnchorView(
        target=_decode_assertion_id(m["target"]),
        relation=_event_variant(m["relation"], get_args(AnchorRelation)),
        offset=_optional_value(m.get("offset"), _decode_anchor_offset),
    )


ReferenceBasis = Literal["said_at", "ingested_at"]
"""The clock relative time expressions resolved against: the source said-at, or
Brain's ingestion time when the source states none."""


class AssertionTimeExplanation(TypedDict):
    precision: str
    anchor: str | None
    # None when the cited segments state different said-at times.
    reference: ReferenceBasis | None


class _AssertionTimeOptions(TypedDict, total=False):
    explanation: AssertionTimeExplanation
    # How the time repeats, as a canonical RFC 5545 recurrence rule
    # (FREQ=MONTHLY;BYDAY=1MO). A repeating time names no single calendar date:
    # its value is absent, a time of day, a month or year, or the period the
    # rule holds over. Absent for a time that does not repeat.
    rule: str


class AssertionTime(_AssertionTimeOptions):
    """An assertion's source citation, EDTF value and optional relative anchor."""

    text: str | None
    span: Span | None
    value: str | None
    precision: TimePrecision
    zone: TimeZone
    approximate: bool
    anchor: AssertionTimeAnchorView | None


def _decode_assertion_time(value: object) -> AssertionTime:
    m = _as_map(value)
    _closed_map(
        m,
        "text",
        "span",
        "value",
        "precision",
        "zone",
        "approximate",
        "anchor",
        "explanation",
        "rule",
    )
    time = AssertionTime(
        text=_optional_text(m.get("text")),
        span=_optional_value(m.get("span"), _decode_span),
        value=_optional_text(m.get("value")),
        precision=_event_variant(m["precision"], get_args(TimePrecision)),
        zone=_decode_time_zone(m["zone"]),
        approximate=_wire_bool(m["approximate"]),
        anchor=_optional_value(m.get("anchor"), _decode_time_anchor),
    )

    if m.get("explanation") is not None:
        explanation = _as_map(m["explanation"])
        _closed_map(explanation, "precision", "anchor", "reference")
        time["explanation"] = AssertionTimeExplanation(
            precision=_event_text(explanation["precision"]),
            anchor=_optional_text(explanation.get("anchor")),
            reference=_optional_value(
                explanation.get("reference"),
                lambda value: _event_variant(value, get_args(ReferenceBasis)),
            ),
        )
    if m.get("rule") is not None:
        time["rule"] = _event_text(m["rule"])
    return time


@dataclass(frozen=True)
class PromotedTime:
    """The resolved time bounds supplied by the promoting assertion."""

    start: TimeBound
    end: TimeBound
    precision: TimePrecision
    approximate: bool
    span: Span | None
    anchor: AssertionTimeAnchorView | None
    text: str | None = None

    def to_map(self) -> dict[str, Any]:
        return {
            "start": self.start,
            "end": self.end,
            "precision": self.precision,
            "approximate": self.approximate,
            "span": self.span,
            "anchor": self.anchor,
            **_present_fields(text=self.text),
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> PromotedTime:
        _closed_map(m, "start", "end", "precision", "approximate", "span", "anchor", "text")
        return cls(
            _decode_time_bound(m["start"]),
            _decode_time_bound(m["end"]),
            _event_variant(m["precision"], get_args(TimePrecision)),
            _wire_bool(m["approximate"]),
            _optional_value(m.get("span"), _decode_span),
            _optional_value(m.get("anchor"), _decode_time_anchor),
            _optional_text(m.get("text")),
        )


@dataclass(frozen=True)
class PromotedAssertion:
    """Identity of the promoting assertion and its time, when available."""

    assertion_id: AssertionId
    time: PromotedTime | None

    def to_map(self) -> dict[str, Any]:
        return {"assertion_id": self.assertion_id, "time": _optional_map(self.time)}

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> PromotedAssertion:
        _closed_map(m, "assertion_id", "time")
        return cls(
            _decode_assertion_id(m["assertion_id"]),
            _optional_from_map(m.get("time"), PromotedTime.from_map),
        )


class _DeclaredPredicate(TypedDict):
    declared: int


PredicateResolution = _DeclaredPredicate | Literal["open"]


class AssertionPredicate(TypedDict):
    base_form: str
    definition: str
    text: str | None
    span: Span | None
    lang: str
    resolution: PredicateResolution
    # Whether the relation holds the same with its participants swapped.
    symmetric: bool


def _decode_predicate_resolution(value: object) -> PredicateResolution:
    if value == "open":
        return "open"
    tag, entry = _event_tagged(value)
    if tag == "declared":
        return _DeclaredPredicate(declared=_wire_uint(entry, "predicate id", 32))
    raise ValueError("unknown predicate resolution")


def _decode_assertion_predicate(value: object) -> AssertionPredicate:
    m = _as_map(value)
    _closed_map(m, "base_form", "definition", "text", "span", "lang", "resolution", "symmetric")
    return AssertionPredicate(
        base_form=_event_text(m["base_form"]),
        definition=_event_text(m["definition"]),
        text=_optional_text(m.get("text")),
        span=_optional_value(m.get("span"), _decode_span),
        lang=_event_text(m["lang"]),
        resolution=_decode_predicate_resolution(m["resolution"]),
        symmetric=_wire_bool(m["symmetric"]),
    )


class _QuantityAmount(TypedDict):
    value: str


class _QuantityRangeBounds(TypedDict):
    low: str
    high: str


class _QuantityRange(TypedDict):
    range: _QuantityRangeBounds


class QuantityUnit(TypedDict):
    text: str
    code: str | None


class QuantitySpans(TypedDict):
    value: Span | None
    unit: Span | None
    of: Span | None


class _EntityRef(TypedDict):
    entity: bytes


class _RoleRef(TypedDict):
    role: str


class QuantityRef(TypedDict):
    assertion: AssertionId
    ordinal: int


# How a quantity's stated amount bounds its value: exactly, roughly, or as a
# floor or ceiling ("at least 3", "up to 5").
QuantityBound = Literal["exact", "approximate", "at_least", "at_most"]


class AssertionQuantity(TypedDict):
    """Scalar or ranged measurement with exact decimal text and source evidence."""

    value: _QuantityAmount | _QuantityRange
    unit: QuantityUnit
    property: str
    of: _EntityRef | _RoleRef | None
    bound: QuantityBound
    subset_of: QuantityRef | None
    inferred: bool
    derived: bool
    spans: QuantitySpans


def _decode_quantity_value(value: object) -> _QuantityAmount | _QuantityRange:
    tag, entry = _event_tagged(value)
    if tag == "value":
        return _QuantityAmount(value=_event_text(entry))
    if tag == "range":
        m = _as_map(entry)
        _closed_map(m, "low", "high")
        return _QuantityRange(
            range=_QuantityRangeBounds(low=_event_text(m["low"]), high=_event_text(m["high"]))
        )
    raise ValueError("unknown quantity value")


def _decode_quantity_of(value: object) -> _EntityRef | _RoleRef:
    tag, entry = _event_tagged(value)
    if tag == "entity":
        return _EntityRef(entity=_wire_uuid(entry, "entity"))
    if tag == "role":
        return _RoleRef(role=_event_text(entry))
    raise ValueError("unknown quantity referent")


def _decode_quantity_ref(value: object) -> QuantityRef:
    m = _as_map(value)
    _closed_map(m, "assertion", "ordinal")
    return QuantityRef(
        assertion=_decode_assertion_id(m["assertion"]),
        ordinal=_wire_uint(m["ordinal"], "ordinal", 16),
    )


def _decode_quantity(value: object) -> AssertionQuantity:
    m = _as_map(value)
    _closed_map(
        m,
        "value",
        "unit",
        "property",
        "of",
        "bound",
        "subset_of",
        "inferred",
        "derived",
        "spans",
    )
    unit = _as_map(m["unit"])
    _closed_map(unit, "text", "code")
    spans = _as_map(m["spans"])
    _closed_map(spans, "value", "unit", "of")
    return AssertionQuantity(
        value=_decode_quantity_value(m["value"]),
        unit=QuantityUnit(text=_event_text(unit["text"]), code=_optional_text(unit.get("code"))),
        property=_event_text(m["property"]),
        of=_optional_value(m.get("of"), _decode_quantity_of),
        bound=_event_variant(m["bound"], get_args(QuantityBound)),
        subset_of=_optional_value(m.get("subset_of"), _decode_quantity_ref),
        inferred=_wire_bool(m["inferred"]),
        derived=_wire_bool(m["derived"]),
        spans=QuantitySpans(
            value=_optional_value(spans.get("value"), _decode_span),
            unit=_optional_value(spans.get("unit"), _decode_span),
            of=_optional_value(spans.get("of"), _decode_span),
        ),
    )


class _AssertionEntity(TypedDict):
    id: bytes
    text: str | None


class _EntityValue(TypedDict):
    entity: _AssertionEntity


class _LiteralValue(TypedDict):
    literal: str


class _QuantityValue(TypedDict):
    quantity: AssertionQuantity


class _TimeValue(TypedDict):
    time: AssertionTime


class _AssertionRef(TypedDict):
    assertion: AssertionId


AssertionValue = _EntityValue | _LiteralValue | _QuantityValue | _TimeValue | _AssertionRef


def _decode_assertion_value(value: object) -> AssertionValue:
    tag, entry = _event_tagged(value)
    if tag == "entity":
        m = _as_map(entry)
        _closed_map(m, "id", "text")
        return _EntityValue(
            entity=_AssertionEntity(
                id=_wire_uuid(m["id"], "entity id"), text=_optional_text(m.get("text"))
            )
        )
    if tag == "literal":
        return _LiteralValue(literal=_event_text(entry))
    if tag == "quantity":
        return _QuantityValue(quantity=_decode_quantity(entry))
    if tag == "time":
        return _TimeValue(time=_decode_assertion_time(entry))
    if tag == "assertion":
        return _AssertionRef(assertion=_decode_assertion_id(entry))
    raise ValueError("unknown assertion value")


class _SpanCitation(TypedDict):
    span: Span


AssertionCitation = _SpanCitation | Literal["creator", "primary_audience", "inferred"]


def _decode_assertion_citation(value: object) -> AssertionCitation:
    if isinstance(value, str):
        return cast(
            "AssertionCitation", _event_variant(value, ("creator", "primary_audience", "inferred"))
        )
    tag, entry = _event_tagged(value)
    if tag == "span":
        return _SpanCitation(span=_decode_span(entry))
    raise ValueError("unknown assertion citation")


class _WhichQuestion(TypedDict):
    which: StructuralSlot


AssertionQuestion = _WhichQuestion | Literal["whether"]


def _decode_assertion_question(value: object) -> AssertionQuestion:
    if value == "whether":
        return "whether"
    tag, entry = _event_tagged(value)
    if tag == "which":
        return _WhichQuestion(which=_event_variant(entry, get_args(StructuralSlot)))
    raise ValueError("unknown assertion question")


# The source-context agent a deictic reference denotes.
DeclaredAgentView = Literal[
    "creator", "segment_creator", "audience", "audience_group", "organization", "source"
]
# The rule that bound a filler's words to an entity named otherwise:
# ``short_form`` is a one-word person name beginning the name of one declared
# individual.
IdentityRuleView = Literal["short_form"]


class DeclaredResolutionView(TypedDict):
    """The source context declares the agent the deictic words denote."""

    basis: Literal["declared"]
    agent: DeclaredAgentView


class ComposerResolutionView(TypedDict):
    """The composer named the referent and the filler is its entity."""

    basis: Literal["composer"]


class IdentityResolutionView(TypedDict):
    """An identity rule bound the words to an entity the composer named otherwise."""

    basis: Literal["identity"]
    rule: IdentityRuleView


class GenericResolutionView(TypedDict):
    """No individual is meant; the filler is a generic mention."""

    basis: Literal["generic"]


# How a filler's referent was decided, tagged by ``basis``.
ReferenceResolutionView = (
    DeclaredResolutionView | ComposerResolutionView | IdentityResolutionView | GenericResolutionView
)


class RoleReferenceView(TypedDict):
    """A filler's reference record: the words it cites, the composer's label
    for them, and how their referent was decided."""

    # The cited words; None when the composer cites none (an implied subject).
    span: Span | None
    label: ReferenceLabelView
    resolution: ReferenceResolutionView


def _decode_declared_agent(value: object) -> DeclaredAgentView:
    return _event_variant(value, get_args(DeclaredAgentView))


def _decode_reference_label(value: object) -> ReferenceLabelView:
    return _event_variant(value, get_args(ReferenceLabelView))


def _decode_reference_resolution(value: object) -> ReferenceResolutionView:
    m = _as_map(value)
    basis = m.get("basis")
    if basis == "declared":
        _closed_map(m, "basis", "agent")
        return DeclaredResolutionView(basis="declared", agent=_decode_declared_agent(m["agent"]))
    if basis == "composer":
        _closed_map(m, "basis")
        return ComposerResolutionView(basis="composer")
    if basis == "identity":
        _closed_map(m, "basis", "rule")
        return IdentityResolutionView(
            basis="identity", rule=_event_variant(m["rule"], get_args(IdentityRuleView))
        )
    if basis == "generic":
        _closed_map(m, "basis")
        return GenericResolutionView(basis="generic")
    raise ValueError(f"unknown reference resolution basis: {basis!r}")


def _decode_role_reference(value: object) -> RoleReferenceView:
    m = _as_map(value)
    _closed_map(m, "span", "label", "resolution")
    return RoleReferenceView(
        span=_optional_value(m.get("span"), _decode_span),
        label=_decode_reference_label(m["label"]),
        resolution=_decode_reference_resolution(m["resolution"]),
    )


class _FillerOptions(TypedDict, total=False):
    label: str
    question: AssertionQuestion
    purpose: bool


class AssertionFiller(_FillerOptions):
    slot: StructuralSlot
    value: AssertionValue
    citation: AssertionCitation
    schema_role: str | None
    # The composer's label for the filler's words and how their referent was
    # decided; None when the composer labels no words for it.
    reference: RoleReferenceView | None


def _decode_assertion_filler(m: dict[str, Any]) -> AssertionFiller:
    _closed_map(
        m, "slot", "value", "citation", "schema_role", "reference", "label", "question", "purpose"
    )
    filler = AssertionFiller(
        slot=_event_variant(m["slot"], get_args(StructuralSlot)),
        value=_decode_assertion_value(m["value"]),
        citation=_decode_assertion_citation(m["citation"]),
        schema_role=_optional_text(m.get("schema_role")),
        reference=_optional_value(m.get("reference"), _decode_role_reference),
    )
    if m.get("label") is not None:
        filler["label"] = _event_text(m["label"])
    if m.get("question") is not None:
        filler["question"] = _decode_assertion_question(m["question"])
    if m.get("purpose") is not None:
        filler["purpose"] = _wire_bool(m["purpose"])
    return filler


AttributionAgent = (
    _EntityRef | _LiteralValue | Literal["creator", "audience", "source", "segment_creator"]
)
# ``shared``: the creator shared the source the fact is quoted from, such as an
# attachment's description.
AttributionBasis = Literal["stated", "observed", "reported", "recorded", "inferred", "shared"]


class AssertionAttribution(TypedDict):
    agent: AttributionAgent
    basis: AttributionBasis
    span: Span | None


def _decode_attribution_agent(value: object) -> AttributionAgent:
    if isinstance(value, str):
        return cast(
            "AttributionAgent",
            _event_variant(value, ("creator", "audience", "source", "segment_creator")),
        )
    tag, entry = _event_tagged(value)
    if tag == "entity":
        return _EntityRef(entity=_wire_uuid(entry, "entity"))
    if tag == "literal":
        return _LiteralValue(literal=_event_text(entry))
    raise ValueError("unknown attribution agent")


def _decode_assertion_attribution(m: dict[str, Any]) -> AssertionAttribution:
    _closed_map(m, "agent", "basis", "span")
    return AssertionAttribution(
        agent=_decode_attribution_agent(m["agent"]),
        basis=_event_variant(m["basis"], get_args(AttributionBasis)),
        span=_optional_value(m.get("span"), _decode_span),
    )


AssertionLinkKind = Literal["corrects", "exception_to", "instead_of", "part_of", "supports"]


class AssertionLink(TypedDict):
    kind: AssertionLinkKind
    target: AssertionId


def _decode_assertion_link(m: dict[str, Any]) -> AssertionLink:
    _closed_map(m, "kind", "target")
    return AssertionLink(
        kind=_event_variant(m["kind"], get_args(AssertionLinkKind)),
        target=_decode_assertion_id(m["target"]),
    )


class _UnstructuredFields(TypedDict):
    created_at: _CreatedAtFields | None


class _UnstructuredFallback(TypedDict):
    unstructured: _UnstructuredFields


AssertionFallback = _UnstructuredFallback | Literal["declared", "open"]
AssertionKind = Literal["event", "state"]


def _decode_assertion_fallback(value: object) -> AssertionFallback:
    if isinstance(value, str):
        return cast("AssertionFallback", _event_variant(value, ("declared", "open")))
    tag, entry = _event_tagged(value)
    if tag != "unstructured":
        raise ValueError("unknown assertion fallback")
    m = _as_map(entry)
    _closed_map(m, "created_at")
    created_at = _optional_from_map(m.get("created_at"), CreatedAt.from_map)
    return _UnstructuredFallback(
        unstructured=_UnstructuredFields(
            created_at=None if created_at is None else created_at.to_map()
        )
    )


def _schema_generation_id(value: object) -> bytes:
    if not isinstance(value, bytes) or len(value) != 32:
        raise ValueError("schema_generation_id must be a 32-byte identifier")
    return value


PropertyValues = Literal["one", "many"]
"""``one``: a later value replaces an earlier one. ``many``: values accumulate."""


class AssertionProperty(TypedDict):
    """The stated property: its normalized name and how its values combine."""

    name: str
    values: PropertyValues


def _decode_assertion_property(value: object) -> AssertionProperty:
    m = _as_map(value)
    _closed_map(m, "name", "values")
    return AssertionProperty(
        name=_event_text(m["name"]),
        values=_event_variant(m["values"], get_args(PropertyValues)),
    )


@dataclass(frozen=True)
class AssertionInspectRow:
    """One published assertion and the schema generation that defines its slots and predicate."""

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
    # The property of the subject whose value the object states; None when the
    # assertion states none, and then omitted from the wire.
    property: AssertionProperty | None
    attribution: list[AssertionAttribution]
    links: list[AssertionLink]
    nested: bool
    fallback: AssertionFallback

    def to_map(self) -> dict[str, Any]:
        return {
            entry.name: getattr(self, entry.name)
            for entry in fields(self)
            if entry.name != "property" or self.property is not None
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> AssertionInspectRow:
        _closed_map(m, *(entry.name for entry in fields(cls)))
        return cls(
            assertion_id=_decode_assertion_id(m["assertion_id"]),
            schema_generation_id=_schema_generation_id(m["schema_generation_id"]),
            text=_event_text(m["text"]),
            span=_decode_span(m["span"]),
            kind=_event_variant(m["kind"], get_args(AssertionKind)),
            predicate=_optional_value(m.get("predicate"), _decode_assertion_predicate),
            roles=_decode_bounded_maps(m["roles"], _decode_assertion_filler, 4096),
            circumstances=_decode_bounded_maps(m["circumstances"], _decode_assertion_filler, 4096),
            polarity=_event_variant(m["polarity"], _polarity_values),
            modality=_event_variant(m["modality"], _modality_values),
            recurrence=_event_variant(m["recurrence"], get_args(Recurrence)),
            property=_optional_value(m.get("property"), _decode_assertion_property),
            attribution=_decode_bounded_maps(m["attribution"], _decode_assertion_attribution, 16),
            links=_decode_bounded_maps(m["links"], _decode_assertion_link, 32),
            nested=_wire_bool(m["nested"]),
            fallback=_decode_assertion_fallback(m["fallback"]),
        )


class _ReceiptCounts(TypedDict):
    total: int
    returned: int


class ReceiptRows(TypedDict):
    rows: list[object]
    total: int
    returned: int


def _decode_receipt_rows(value: object, decode: Callable[[object], object]) -> ReceiptRows:
    m = _as_map(value)
    _closed_map(m, "rows", "total", "returned")
    rows = _event_array(m["rows"])
    total = _wire_uint(m["total"], "total", 32)
    returned = _wire_uint(m["returned"], "returned", 32)
    if len(rows) > 64 or returned != len(rows) or returned > total:
        raise ValueError("receipt row counts disagree")
    return ReceiptRows(rows=[decode(row) for row in rows], total=total, returned=returned)


class DetectedSpanView(TypedDict):
    """A finding whose label is a declaration ordinal in the receipt's schema generation."""

    id: int
    label: int
    span: Span
    score: float


def _decode_detected_span(raw: object) -> DetectedSpanView:
    m = _as_map(raw)
    _closed_map(m, "id", "label", "span", "score")
    score = m["score"]
    if not isinstance(score, float):
        raise TypeError("finding score must be a CBOR float")
    return DetectedSpanView(
        id=_wire_uint(m["id"], "id", 32),
        label=_wire_uint(m["label"], "label", 16),
        span=_decode_span(m["span"]),
        score=score,
    )


class _Findings(_ReceiptCounts):
    rows: list[DetectedSpanView]


class _DetectCompleted(TypedDict):
    findings: _Findings


class _DetectCompletedStage(TypedDict):
    completed: _DetectCompleted


DetectFailure = Literal["deferred", "deadline", "provider", "invalid_output", "limit_exceeded"]
# ``declined``: the provider served the call but the model's reply holds no
# composition; the memory settles with no facts from that window.
ComposeFailure = Literal[
    "deferred",
    "deadline",
    "provider",
    "unavailable",
    "invalid_output",
    "limit_exceeded",
    "declined",
]


class _DetectStageFailed(TypedDict):
    failed: DetectFailure


class _ComposeStageFailed(TypedDict):
    failed: ComposeFailure


DetectReceiptView = Literal["not_run"] | _DetectStageFailed | _DetectCompletedStage


class _ComposeRejected(TypedDict):
    rejected: ComposeRefusal


class ComposeReceiptRowView(TypedDict):
    """The compose outcome for one candidate ordinal."""

    ordinal: int
    outcome: Literal["decoded"] | _ComposeRejected


def _decode_compose_row(raw: object) -> ComposeReceiptRowView:
    m = _as_map(raw)
    _closed_map(m, "ordinal", "outcome")
    outcome: Literal["decoded"] | _ComposeRejected = "decoded"
    if m["outcome"] != "decoded":
        tag, entry = _event_tagged(m["outcome"])
        if tag != "rejected":
            raise ValueError("unknown compose outcome")
        outcome = _ComposeRejected(rejected=decode_compose_refusal(_as_map(entry)))
    return ComposeReceiptRowView(ordinal=_wire_uint(m["ordinal"], "ordinal", 32), outcome=outcome)


class _FindingIds(_ReceiptCounts):
    rows: list[int]


class _ComposeOutcomes(_ReceiptCounts):
    rows: list[ComposeReceiptRowView]


class _OpenedRoles(_ReceiptCounts):
    rows: list[OpenedRoleView]


class _ComposeCompleted(TypedDict):
    """``opened``: the referring roles decoded facts kept open."""

    used: _FindingIds
    unused: _FindingIds
    outcomes: _ComposeOutcomes
    opened: _OpenedRoles


class _ComposeCompletedStage(TypedDict):
    completed: _ComposeCompleted


ComposeReceiptView = Literal["not_run"] | _ComposeStageFailed | _ComposeCompletedStage


class _Admitted(TypedDict):
    admitted: AssertionId


class _AdmissionComposeRejected(TypedDict):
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
AdmissionReason = PlainAdmissionReason | _AdmissionComposeRejected


class _AdmissionDropped(TypedDict):
    dropped: AdmissionReason


class AdmitReceiptRowView(TypedDict):
    """The disposition of one candidate ordinal."""

    ordinal: int
    disposition: _Admitted | _AdmissionDropped


def _decode_admission_reason(value: object) -> AdmissionReason:
    if isinstance(value, str):
        return _event_variant(value, get_args(PlainAdmissionReason))
    tag, entry = _event_tagged(value)
    if tag == "compose_rejected":
        return _AdmissionComposeRejected(
            compose_rejected=_event_variant(entry, get_args(ComposeReason))
        )
    raise ValueError("unknown admission reason")


def _decode_admit_row(raw: object) -> AdmitReceiptRowView:
    m = _as_map(raw)
    _closed_map(m, "ordinal", "disposition")
    tag, entry = _event_tagged(m["disposition"])
    disposition: _Admitted | _AdmissionDropped
    if tag == "admitted":
        disposition = _Admitted(admitted=_decode_assertion_id(entry))
    elif tag == "dropped":
        disposition = _AdmissionDropped(dropped=_decode_admission_reason(entry))
    else:
        raise ValueError("unknown admission disposition")
    return AdmitReceiptRowView(
        ordinal=_wire_uint(m["ordinal"], "ordinal", 32), disposition=disposition
    )


DowngradeReason = Literal[
    "missing_entity_evidence", "incompatible_entity_evidence", "unresolved_entity"
]


class SlotDowngradeView(TypedDict):
    """A downgrade of one filler on a candidate ordinal."""

    ordinal: int
    slot: StructuralSlot
    filler: int
    reason: DowngradeReason


def _decode_slot_downgrade(raw: object) -> SlotDowngradeView:
    m = _as_map(raw)
    _closed_map(m, "ordinal", "slot", "filler", "reason")
    return SlotDowngradeView(
        ordinal=_wire_uint(m["ordinal"], "ordinal", 32),
        slot=_event_variant(m["slot"], get_args(StructuralSlot)),
        filler=_wire_uint(m["filler"], "filler", 16),
        reason=_event_variant(m["reason"], get_args(DowngradeReason)),
    )


class AdmissionDiagnosticView(TypedDict):
    ordinal: int
    kind: AdmissionDiagnosticKind
    path: FactFieldPath | None


def _decode_admission_diagnostic(raw: object) -> AdmissionDiagnosticView:
    m = _as_map(raw)
    _closed_map(m, "ordinal", "kind", "path")
    kind = _event_variant(m["kind"], get_args(AdmissionDiagnosticKind))
    return AdmissionDiagnosticView(
        ordinal=_wire_uint(m["ordinal"], "ordinal", 32),
        kind=kind,
        path=decode_diagnostic_path(kind, m["path"]),
    )


class _AdmissionOutcomes(_ReceiptCounts):
    rows: list[AdmitReceiptRowView]


class _SlotDowngrades(_ReceiptCounts):
    rows: list[SlotDowngradeView]


class _Diagnostics(_ReceiptCounts):
    rows: list[AdmissionDiagnosticView]


class _AdmitCompleted(TypedDict):
    outcomes: _AdmissionOutcomes
    downgrades: _SlotDowngrades
    diagnostics: _Diagnostics


class _AdmitCompletedStage(TypedDict):
    completed: _AdmitCompleted


class _AdmitFailedStage(TypedDict):
    failed: Literal["deferred", "deadline", "stale_attempt", "owner_refused"]


AdmitReceiptView = Literal["not_run"] | _AdmitFailedStage | _AdmitCompletedStage


def _decode_receipt_stage(
    value: object,
    failure_reasons: tuple[str, ...],
    *,
    page_decoder: Callable[[object, Callable[[object], object]], object] = _decode_receipt_rows,
    receipt_rows: dict[str, Callable[[object], object]] | None = None,
    **row_decoders: Callable[[object], object],
) -> object:
    """Decode one stage; ``receipt_rows`` names collections that are bounded
    receipt rows whatever ``page_decoder`` reads the others with."""
    if value == "not_run":
        return value
    tag, payload = _event_tagged(value)
    if tag == "failed":
        return {"failed": _event_variant(payload, failure_reasons)}
    if tag == "completed":
        fixed = receipt_rows or {}
        m = _as_map(payload)
        _closed_map(m, *row_decoders, *fixed)
        completed = {name: page_decoder(m[name], decode) for name, decode in row_decoders.items()}
        completed.update(
            {name: _decode_receipt_rows(m[name], decode) for name, decode in fixed.items()}
        )
        return {"completed": completed}
    raise ValueError("unknown derivation stage variant")


def _decode_finding_id(value: object) -> int:
    return _wire_uint(value, "finding id", 32)


_DETECT_STAGE_FAILURES: tuple[str, ...] = get_args(DetectFailure)
_COMPOSE_STAGE_FAILURES: tuple[str, ...] = get_args(ComposeFailure)
_ADMIT_STAGE_FAILURES = ("deferred", "deadline", "stale_attempt", "owner_refused")


@dataclass(frozen=True)
class DerivationReceiptView:
    """Bounded stage results for the published assertion set, including an empty set."""

    schema_generation_id: bytes
    detect: DetectReceiptView
    compose: ComposeReceiptView
    admit: AdmitReceiptView

    def to_map(self) -> dict[str, Any]:
        detect = self.detect
        detect_map: DetectReceiptView | dict[str, Any] = detect
        if isinstance(detect, dict) and "completed" in detect:
            findings = cast("_DetectCompletedStage", detect)["completed"]["findings"]
            detect_map = {
                "completed": {
                    "findings": {
                        "rows": [
                            {**row, "score": round_f32(row["score"])} for row in findings["rows"]
                        ],
                        "total": findings["total"],
                        "returned": findings["returned"],
                    }
                }
            }
        return {
            "schema_generation_id": self.schema_generation_id,
            "detect": detect_map,
            "compose": self.compose,
            "admit": self.admit,
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> DerivationReceiptView:
        return cls(
            _schema_generation_id(m["schema_generation_id"]),
            cast(
                "DetectReceiptView",
                _decode_receipt_stage(
                    m["detect"], _DETECT_STAGE_FAILURES, findings=_decode_detected_span
                ),
            ),
            cast(
                "ComposeReceiptView",
                _decode_receipt_stage(
                    m["compose"],
                    _COMPOSE_STAGE_FAILURES,
                    receipt_rows={"opened": decode_opened_role},
                    used=_decode_finding_id,
                    unused=_decode_finding_id,
                    outcomes=_decode_compose_row,
                ),
            ),
            cast(
                "AdmitReceiptView",
                _decode_receipt_stage(
                    m["admit"],
                    _ADMIT_STAGE_FAILURES,
                    outcomes=_decode_admit_row,
                    downgrades=_decode_slot_downgrade,
                    diagnostics=_decode_admission_diagnostic,
                ),
            ),
        )


InspectCollection = Literal[
    "assertions",
    "detect_findings",
    "compose_used",
    "compose_unused",
    "compose_outcomes",
    "admit_outcomes",
    "admit_downgrades",
    "admit_diagnostics",
]
INSPECT_COLLECTIONS: tuple[InspectCollection, ...] = get_args(InspectCollection)


def _inspect_cursor(value: object) -> bytes:
    if not isinstance(value, bytes) or len(value) != 52:
        raise ValueError("inspect cursor must be a 52-byte string")
    return value


def _inspect_cursors(value: object) -> dict[InspectCollection, bytes]:
    m = _as_map(value)
    _closed_map(m, *INSPECT_COLLECTIONS)
    return {key: _inspect_cursor(m[key]) for key in INSPECT_COLLECTIONS if key in m}


_InspectRow = TypeVar("_InspectRow")


_SectionRow = TypeVar("_SectionRow", bound="_WirePayload")


@dataclass
class MemoryInspectSection(Generic[_SectionRow]):
    rows: list[_SectionRow]
    total: Optional[int]
    truncated: bool

    def to_map(self) -> dict[str, Any]:
        return {
            "rows": [row.to_map() for row in self.rows],
            "total": self.total,
            "truncated": self.truncated,
        }

    @classmethod
    def from_map(
        cls, m: dict[str, Any], row: Callable[[dict[str, Any]], _SectionRow]
    ) -> MemoryInspectSection[_SectionRow]:
        _closed_map(m, "rows", "total", "truncated")
        return cls(
            [row(_as_map(item)) for item in m["rows"]],
            _wire_optional(m.get("total"), "total", _wire_uint, 64),
            _wire_bool(m["truncated"]),
        )


@dataclass(frozen=True)
class InspectPage(Generic[_InspectRow]):
    """One bounded page of an inspected collection."""

    rows: list[_InspectRow]
    total: int
    next: bytes | None = None

    def to_map(self, encode: Callable[[_InspectRow], object] | None = None) -> dict[str, Any]:
        result: dict[str, Any] = {
            "rows": self.rows if encode is None else [encode(row) for row in self.rows],
            "total": self.total,
        }
        if self.next is not None:
            result["next"] = self.next
        return result


def _decode_inspect_page(
    value: object, decode: Callable[[object], _InspectRow]
) -> InspectPage[_InspectRow]:
    m = _as_map(value)
    _closed_map(m, "rows", "total", "next")
    rows = _event_array(m["rows"])
    total = _wire_uint(m["total"], "total", 32)
    if len(rows) > 64 or len(rows) > total or (not rows and total):
        raise ValueError("invalid inspect page counts")
    next_cursor = None
    if "next" in m:
        if len(rows) == total:
            raise ValueError("inspect continuation requires a partial page")
        next_cursor = _inspect_cursor(m["next"])
    return InspectPage(rows=[decode(row) for row in rows], total=total, next=next_cursor)


def _inspect_stage_map(stage: object, **row_encoders: Callable[..., object]) -> object:
    if isinstance(stage, dict) and "completed" in stage:
        return {
            "completed": {
                name: page.to_map(row_encoders.get(name)) if isinstance(page, InspectPage) else page
                for name, page in stage["completed"].items()
            }
        }
    return stage


class _InspectDetectCompleted(TypedDict):
    findings: InspectPage[DetectedSpanView]


class _InspectDetectStage(TypedDict):
    completed: _InspectDetectCompleted


class _InspectComposeCompleted(TypedDict):
    """``opened`` is bounded receipt rows, not an inspect page."""

    used: InspectPage[int]
    unused: InspectPage[int]
    outcomes: InspectPage[ComposeReceiptRowView]
    opened: _OpenedRoles


class _InspectComposeStage(TypedDict):
    completed: _InspectComposeCompleted


class _InspectAdmitCompleted(TypedDict):
    outcomes: InspectPage[AdmitReceiptRowView]
    downgrades: InspectPage[SlotDowngradeView]
    diagnostics: InspectPage[AdmissionDiagnosticView]


class _InspectAdmitStage(TypedDict):
    completed: _InspectAdmitCompleted


InspectDetectReceipt = Literal["not_run"] | _DetectStageFailed | _InspectDetectStage
InspectComposeReceipt = Literal["not_run"] | _ComposeStageFailed | _InspectComposeStage
InspectAdmitReceipt = Literal["not_run"] | _AdmitFailedStage | _InspectAdmitStage


@dataclass(frozen=True)
class InspectReceiptView:
    schema_generation_id: bytes
    detect: InspectDetectReceipt
    compose: InspectComposeReceipt
    admit: InspectAdmitReceipt

    def to_map(self) -> dict[str, Any]:
        return {
            "schema_generation_id": self.schema_generation_id,
            "detect": _inspect_stage_map(
                self.detect, findings=lambda row: {**row, "score": round_f32(row["score"])}
            ),
            "compose": _inspect_stage_map(self.compose),
            "admit": _inspect_stage_map(self.admit),
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> InspectReceiptView:
        return cls(
            _schema_generation_id(m["schema_generation_id"]),
            cast(
                "InspectDetectReceipt",
                _decode_receipt_stage(
                    m["detect"],
                    _DETECT_STAGE_FAILURES,
                    page_decoder=_decode_inspect_page,
                    findings=_decode_detected_span,
                ),
            ),
            cast(
                "InspectComposeReceipt",
                _decode_receipt_stage(
                    m["compose"],
                    _COMPOSE_STAGE_FAILURES,
                    page_decoder=_decode_inspect_page,
                    receipt_rows={"opened": decode_opened_role},
                    used=_decode_finding_id,
                    unused=_decode_finding_id,
                    outcomes=_decode_compose_row,
                ),
            ),
            cast(
                "InspectAdmitReceipt",
                _decode_receipt_stage(
                    m["admit"],
                    _ADMIT_STAGE_FAILURES,
                    page_decoder=_decode_inspect_page,
                    outcomes=_decode_admit_row,
                    downgrades=_decode_slot_downgrade,
                    diagnostics=_decode_admission_diagnostic,
                ),
            ),
        )


@dataclass
class AssertionInspectView:
    """The current pages of a memory's assertions and receipt collections."""

    assertions: InspectPage[AssertionInspectRow]
    receipt: InspectReceiptView | None

    def to_map(self) -> dict[str, Any]:
        return {
            "assertions": self.assertions.to_map(AssertionInspectRow.to_map),
            "receipt": _optional_map(self.receipt),
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> AssertionInspectView:
        _closed_map(m, "assertions", "receipt")
        return cls(
            _decode_inspect_page(
                m["assertions"], lambda row: AssertionInspectRow.from_map(_as_map(row))
            ),
            _optional_from_map(m.get("receipt"), InspectReceiptView.from_map),
        )


@dataclass
class MemoryInspectRequest:
    """MEMORY_INSPECT (``0x0028``). Fetch a memory's durable write artifacts,
    its anatomy sections and an optional trace."""

    memory_id: int  # u128
    section_limit: Optional[int] = None
    as_of: Optional[int] = None
    include: list[str] = field(default_factory=list)
    act_as: Optional[ActAs] = None
    trace: bool = False
    limit: int | None = None
    cursors: dict[InspectCollection, bytes] | None = None

    def to_map(self) -> dict[str, Any]:
        m: dict[str, Any] = {"memory_id": self.memory_id}
        if self.section_limit is not None:
            m["section_limit"] = _wire_uint(self.section_limit, "section_limit", 32)
        if self.as_of is not None:
            m["as_of"] = _wire_uint(self.as_of, "as_of")
        if self.include:
            m["include"] = [_wire_choice(v, ("vector",)) for v in self.include]
        if self.act_as is not None:
            m["act_as"] = self.act_as.to_map()
        if self.trace:
            m["trace"] = self.trace
        if self.limit is not None:
            m["limit"] = _wire_uint(self.limit, "limit", 32)
        if self.cursors is not None:
            m["cursors"] = _inspect_cursors(self.cursors)
        return m

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> MemoryInspectRequest:
        _closed_map(
            m,
            "memory_id",
            "section_limit",
            "as_of",
            "include",
            "act_as",
            "trace",
            "limit",
            "cursors",
        )
        act_as, limit, cursors = (
            m.get("act_as"),
            _wire_optional(m.get("limit"), "limit", _wire_uint, 32),
            m.get("cursors"),
        )
        section_limit, as_of = (
            _wire_optional(m.get("section_limit"), "section_limit", _wire_uint, 32),
            _wire_optional(m.get("as_of"), "as_of", _wire_uint, 64),
        )
        return cls(
            _wire_uint(m["memory_id"], "memory_id", 128),
            None if section_limit is None else _wire_uint(section_limit, "section_limit", 32),
            None if as_of is None else _wire_uint(as_of, "as_of"),
            [_wire_choice(v, ("vector",)) for v in m.get("include", [])],
            None if act_as is None else ActAs.from_map(act_as),
            _wire_bool(m.get("trace", False)),
            None if limit is None else _wire_uint(limit, "limit", 32),
            None if cursors is None else _inspect_cursors(cursors),
        )


class EdgeDirectionWire:
    """Which way an edge points relative to the memory being inspected.
    Encoded as the integer discriminant, matching the server."""

    OUTGOING = 0
    INCOMING = 1


@dataclass(frozen=True)
class MemoryEdge:
    """One memory-to-memory edge as returned by MEMORY_INSPECT.

    ``direction`` is relative to the inspected memory: ``0`` (outgoing) means
    the inspected memory is the edge's source. ``peer`` alone cannot express
    that, so an edge read without it is ambiguous.
    """

    kind: int
    direction: int
    peer: int
    weight: float
    created_at_unix_nanos: int
    annotation: Optional[str] = None

    def to_map(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "direction": self.direction,
            "peer": self.peer,
            "weight": round_f32(self.weight),
            "created_at_unix_nanos": self.created_at_unix_nanos,
            "annotation": self.annotation,
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> MemoryEdge:
        return cls(
            _wire_enum(m["kind"], EdgeKind),
            _wire_enum(m["direction"], EdgeDirectionWire),
            _wire_uint(m["peer"], "peer", 128),
            _wire_float(m["weight"], "weight"),
            _wire_uint(m["created_at_unix_nanos"], "created_at_unix_nanos", 64),
            _wire_optional(m.get("annotation"), "annotation", _wire_str),
        )


@dataclass
class InspectTextRange:
    start: int
    end: int

    def to_map(self) -> dict[str, Any]:
        return {
            "start": self.start,
            "end": self.end,
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> InspectTextRange:
        _closed_map(m, "start", "end")
        return cls(
            start=_wire_uint(m["start"], "start", 32),
            end=_wire_uint(m["end"], "end", 32),
        )


@dataclass
class MemoryInspectResponse:
    """MEMORY_INSPECT_RESP (``0x00A8``). The durable per-memory artifact bundle,
    its text, the anatomy sections and the traced write-time context.

    There is no ``found`` flag. An id with no memory behind it -- or one owned
    by another ``(namespace, space)``, which is deliberately indistinguishable
    -- is answered with ``MemoryNotFound`` in the ``NotFound`` category, like
    every sibling read. A memory that exists but whose bundle has not been
    written yet is still a success, with an empty ``artifact``.

    ``links`` holds the memory-to-memory edges anchored at this memory, both
    directions, as a bounded section: ``total`` counts every edge and
    ``truncated`` says the rows are a capped view. Each optional section is
    present when the server answered it; a section still being derived is
    named in ``pending``.
    """

    memory_id: int  # u128
    text: str
    artifact: EncodeStageArtifact
    links: MemoryInspectSection[MemoryEdge]
    pending: list[str]
    statements: Optional[MemoryInspectSection[InspectStatement]] = None
    entities: Optional[MemoryInspectSection[InspectEntity]] = None
    relations: Optional[MemoryInspectSection[InspectRelation]] = None
    questions: Optional[MemoryInspectSection[InspectQuestion]] = None
    keywords: Optional[MemoryInspectSection[InspectKeyword]] = None
    indexing: Optional[MemoryInspectSection[InspectIndex]] = None
    exchange: Optional[MemoryInspectSection[ExchangeMember]] = None
    source_context: SourceContext | None = None
    assertion_inspect: AssertionInspectView | None = None
    diagnostics: Optional[MemoryInspectDiagnostics] = None

    def to_map(self) -> dict[str, Any]:
        m: dict[str, Any] = {
            "memory_id": self.memory_id,
            "text": self.text,
            "artifact": self.artifact.to_map(),
            "links": self.links.to_map(),
        }
        for name in _INSPECT_SECTIONS:
            section = getattr(self, name)
            if section is not None:
                m[name] = section.to_map()
        m["pending"] = [_wire_choice(name, _INSPECT_SECTION_NAMES) for name in self.pending]
        m.update(
            _present_fields(
                source_context=_optional_map(self.source_context),
                assertion_inspect=_optional_map(self.assertion_inspect),
                diagnostics=_optional_map(self.diagnostics),
            )
        )
        return m

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> MemoryInspectResponse:
        _closed_map(
            m,
            "memory_id",
            "text",
            "artifact",
            "links",
            *_INSPECT_SECTIONS,
            "pending",
            "source_context",
            "assertion_inspect",
            "diagnostics",
        )

        def section(
            name: str, row: Callable[[dict[str, Any]], Any]
        ) -> MemoryInspectSection[Any] | None:
            value = m.get(name)
            return None if value is None else MemoryInspectSection.from_map(_as_map(value), row)

        return cls(
            memory_id=_wire_uint(m["memory_id"], "memory_id", 128),
            text=_event_text(m["text"]),
            artifact=EncodeStageArtifact.from_map(_as_map(m["artifact"])),
            links=MemoryInspectSection.from_map(_as_map(m["links"]), MemoryEdge.from_map),
            pending=[
                _wire_choice(name, _INSPECT_SECTION_NAMES) for name in _event_array(m["pending"])
            ],
            statements=section("statements", InspectStatement.from_map),
            entities=section("entities", InspectEntity.from_map),
            relations=section("relations", InspectRelation.from_map),
            questions=section("questions", InspectQuestion.from_map),
            keywords=section("keywords", InspectKeyword.from_map),
            indexing=section("indexing", InspectIndex.from_map),
            exchange=section("exchange", ExchangeMember.from_map),
            source_context=_optional_from_map(m.get("source_context"), SourceContext.from_map),
            assertion_inspect=_optional_from_map(
                m.get("assertion_inspect"), AssertionInspectView.from_map
            ),
            diagnostics=_optional_from_map(m.get("diagnostics"), MemoryInspectDiagnostics.from_map),
        )


_INSPECT_SECTIONS = (
    "statements",
    "entities",
    "relations",
    "questions",
    "keywords",
    "indexing",
    "exchange",
)
_INSPECT_SECTION_NAMES = ("links", *_INSPECT_SECTIONS)


# ===========================================================================
# RECALL.
# ===========================================================================


class WantWire:
    """The shape a caller may ask a RECALL answer to take, as its on-wire
    integer discriminant.

    Narrower than :class:`AnswerShapeWire` by design: ``EMPTY`` and
    ``CONTESTED`` are truth states the engine reports, never shapes a caller
    can request — asking for one would be asking the engine to go and find a
    disagreement rather than to answer a question.
    """

    # One claim, with its evidence. Requires a declared
    # ``RecallRequest.resolved_cell``.
    SINGULAR = 0
    # Every current claim in the cell, complete and paged by a cursor.
    # Requires a declared cell. A cell that turns out to hold one claim is
    # honoured as a one-element set, which is not an error.
    SET = 1
    # A number over the filter set, with the filter stated. Resolves over the
    # filter set rather than over a cell, so it needs no declaration; it is
    # refused on a cue that cannot be filtered, with the paged ``SET`` form
    # named instead.
    SCALAR = 2
    # Bounded memories: the honest shape for a cue that is not claim-shaped,
    # and the only shape with a bound. What an omitted ``want`` resolves to.
    PASSAGES = 3
    CHECKED = 4
    CHECKED_LIST = 5
    CHECKED_COUNT = 6


class AnswerShapeWire:
    """The shape a RECALL answer came back in, as its on-wire integer
    discriminant.

    An answer's shape comes from the caller's declaration plus the engine's
    truth state, and from nothing else. ``max_results`` bounds candidate
    generation and never appears in a response, and the engine does not infer
    which cell a cue is about. Rank decides which candidates are *considered*;
    the cell index decides which value is *returned*. A thinned candidate set
    therefore changes an answer's evidence, never its shape.

    ``PASSAGES`` is what a frame carrying no shape at all decodes to, because
    that is what an omitted ``want`` resolves to.
    """

    # One claim with its evidence: the cell holds exactly one claim that is
    # current and in force. ``RecallResponseFrame.claims`` carries it.
    SINGULAR = 0
    # Every current claim in the cell — complete, not sampled, and paged by
    # ``RecallResponseFrame.claims_next_cursor`` rather than cut by a
    # candidate bound.
    SET = 1
    # The cell's value is disputed and no claim in it is current. Every
    # contesting claim is in ``claims``, each carrying
    # ``ClaimStateWire.CONTESTED``, and a caller closes the contest by naming
    # one of them as the survivor. Never a choice the engine makes: picking
    # one would be rank deciding truth.
    CONTESTED = 2
    # A number over the filter set, with its filter stated.
    SCALAR = 3
    # Nothing, explicitly — read from the cell index, so never a retrieval
    # shortfall. ``RecallResponseFrame.empty_reason`` says which of the three
    # reasons applies. A retrieval shortfall cannot produce this shape: a
    # declared cell with no candidates answers whatever the index says with
    # ``evidence_complete`` False, and never "there is no such fact".
    EMPTY = 4
    # Bounded memories: the cue is not claim-shaped, or the caller asked for
    # the corpus. The only shape with a bound, and what an omitted ``want``
    # resolves to. An empty ``PASSAGES`` is a question the engine could not
    # locate, which is a different answer from ``EMPTY``.
    PASSAGES = 5


class EmptyReasonWire:
    """Why an ``AnswerShapeWire.EMPTY`` answer is empty, as its on-wire
    integer discriminant. Three reasons, because the engine knows three
    different things and a caller branches differently on each."""

    # No such cell: the index holds nothing at this ``(subject, predicate)``.
    # Names no state, because no claim was ever there to have one.
    NO_CELL = 0
    # The cell exists and no claim in it is current.
    # ``RecallResponseFrame.emptied_by_state`` names the state that emptied
    # it.
    NO_CURRENT_CLAIM = 1
    # The cell holds a current claim that is not in force at the read's world
    # time — a lapsed lease or a future plan. Time eligibility is never a
    # stored state, so this reason names time rather than a state and
    # ``emptied_by_state`` is absent.
    NOT_IN_FORCE = 2


class RecallRelevanceWire:
    """Whether a ``PASSAGES`` recall found anything that answers its cue, as
    its on-wire integer discriminant.

    Each memory's ``confidence`` is judged against the space's own statistics
    with one half as its decision point; this is the answer-level verdict.
    """

    # Not judged: a cell, event or scalar answer, or a space whose answered
    # questions measured no cosine populations while no hit held term or
    # structured evidence. The memories are returned as ranked.
    UNJUDGED = 0
    # At least one returned memory's ``confidence`` reaches one half.
    MATCHED = 1
    # Nothing in the space answers the cue; ``memories`` is empty.
    NO_MATCH = 2


class RecallDegradedWire:
    """A part of the read pipeline a recall answered without, as its on-wire
    integer discriminant."""

    # The cue has no eligible cached query vector. Recall uses local term,
    # entity and structured matches without the semantic lane.
    SEMANTIC_UNAVAILABLE = 0
    # The graph walk of a chain of relations stopped at the deadline before
    # its last relation: the frame's paths include partial ones marked
    # ``deadline``. A recall that also lost semantic information reports that
    # marker instead.
    GRAPH_WALK = 1
    # The semantic lane stopped at the end of its share of the deadline after
    # scoring part of the space: a memory it did not reach can be missing from
    # the answer. Every returned memory's rank and score are exact. Reported
    # over ``SEMANTIC_APPROXIMATE`` and ``GRAPH_WALK``.
    SEMANTIC_PARTIAL = 2
    # The semantic lane's candidates came from the space's approximate index:
    # a memory the index did not offer can be missing from the answer. Every
    # returned memory was re-read and re-scored exactly. Reported over
    # ``GRAPH_WALK``.
    SEMANTIC_APPROXIMATE = 3
    # Binding the cue's subject slots against the space's inventory stopped at
    # its share of the deadline or its work allowance before every slot was
    # bound: a memory reached only through an unbound slot can be missing from
    # the answer. Every returned memory's rank and score are exact. Reported
    # over ``SEMANTIC_APPROXIMATE`` and ``GRAPH_WALK``.
    SLOTS_PARTIAL = 4


class PremiseStateWire:
    """The outcome of a recall's premise check, as its on-wire integer
    discriminant."""

    # A matching fact has a named entity as its subject, bound by a declared
    # or model-derived resolution.
    SUPPORTED = 1
    # A stored claim excludes the premise; ``contradiction`` says how. The
    # absence of the named subject's claims never contradicts it.
    CONTRADICTED = 2
    # The memories read are settled and no fact matched the cue. A commitment
    # (an intent, an arrangement, a duty or a permission) never supports a
    # premise: a premise held only as an intent has no evidence.
    NO_EVIDENCE = 3
    # The answering memories hold facts that affirm the premise and facts that
    # deny it, and nothing orders them in time. Every hit holding one of them
    # carries ``RecallHitFlags.CONTESTED``. An intent and an actual fact never
    # contest.
    CONTESTED = 4
    # Nothing bound supports or contradicts the premise, and the memories read
    # cannot show that nothing matches; ``unknown`` says why. Unknown is not
    # "no": it is neither ``NO_EVIDENCE`` nor ``CONTRADICTED``.
    UNKNOWN = 5


class PremiseContradictionWire:
    """What contradicts a premise, as its on-wire integer discriminant."""

    # Another subject, and no named one, holds the thing the cue asks about
    # under a relation the schema declares to hold for one subject per object,
    # a relation type of cardinality one-to-one or one-to-many ("Is Dr. Lee
    # Bob's primary physician?" when Dr. Kim is, one per patient); ``found``
    # names it.
    OTHER_SUBJECT = 1
    # The named subject holds the asked relation with another value, and the
    # relation holds one value at a time.
    VALUE = 2
    # The named subjects' own claims deny the premise in more memories than
    # affirm it.
    DENIED = 3


class PremiseUnknownWire:
    """Why a premise could not be judged, as its on-wire integer discriminant."""

    # A memory read states a matching fact whose subject no reference resolved.
    UNRESOLVED = 1
    # A memory read ranking above every settled one has not finished
    # extraction.
    EXTRACTION_PENDING = 2
    # A memory read ranking above every settled one failed extraction.
    EXTRACTION_FAILED = 3
    # A memory read ranking above every settled one could not be read.
    READ_FAULT = 4
    # No named subject holds a matching fact and other subjects do, under no
    # relation that excludes the named one ("Did Bob adopt the dog?" when
    # Alice did); ``found`` names them.
    OTHER_HOLDER = 5


class PremiseExtractionWire:
    """Whether a memory's claims could be read as complete, as its on-wire
    integer discriminant."""

    # Extraction ended: every claim of the memory is stored.
    SETTLED = 1
    # Extraction has not ended, or no pipeline is recorded.
    PENDING = 2
    # Extraction failed: claims may be missing.
    FAILED = 3
    # The memory's claims or assertions could not be read.
    READ_FAULT = 4


class DeclaredBasisWire(TypedDict):
    """The source context declares the agent the subject's words denote."""

    basis: Literal["declared"]
    agent: DeclaredAgentView


class ComposerBasisWire(TypedDict):
    """The composer named or resolved the referent: model-derived. ``label``
    is None when the role carries no reference label."""

    basis: Literal["composer"]
    label: ReferenceLabelView | None


class UnrecordedBasisWire(TypedDict):
    """No assertion of the memory records how the subject was decided: the
    claim was written directly or projected from another memory."""

    basis: Literal["unrecorded"]


# How a premise claim's subject was decided, tagged by ``basis``.
PremiseBasisWire = DeclaredBasisWire | ComposerBasisWire | UnrecordedBasisWire


def _decode_premise_basis(value: object) -> PremiseBasisWire:
    m = _as_map(value)
    basis = m.get("basis")
    if basis == "declared":
        _closed_map(m, "basis", "agent")
        return DeclaredBasisWire(basis="declared", agent=_decode_declared_agent(m["agent"]))
    if basis == "composer":
        _closed_map(m, "basis", "label")
        return ComposerBasisWire(
            basis="composer", label=_optional_value(m["label"], _decode_reference_label)
        )
    if basis == "unrecorded":
        _closed_map(m, "basis")
        return UnrecordedBasisWire(basis="unrecorded")
    raise ValueError(f"unknown premise basis: {basis!r}")


@dataclass(frozen=True)
class PremiseClaimWire:
    """One claim a premise judgement rests on."""

    # The claim's statement id (16 bytes).
    statement: bytes
    # The memory evidencing the claim (u128).
    memory: int
    # The entity the claim binds as its subject (16 bytes).
    subject: bytes
    basis: PremiseBasisWire

    def to_map(self) -> dict[str, Any]:
        return {
            "statement": self.statement,
            "memory": self.memory,
            "subject": self.subject,
            "basis": dict(self.basis),
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> PremiseClaimWire:
        _closed_map(m, "statement", "memory", "subject", "basis")
        return cls(
            _wire_uuid(m["statement"], "statement"),
            _wire_uint(m["memory"], "memory", 128),
            _wire_uuid(m["subject"], "subject"),
            _decode_premise_basis(m["basis"]),
        )


@dataclass(frozen=True)
class PremiseMemoryWire:
    """One memory a premise judgement read."""

    # The memory id (u128).
    memory: int
    # A ``PremiseExtractionWire`` discriminant.
    extraction: int
    # The memory's facts bearing on the premise whose subject no reference
    # resolved; never evidence.
    unresolved: int

    def to_map(self) -> dict[str, Any]:
        return {"memory": self.memory, "extraction": self.extraction, "unresolved": self.unresolved}

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> PremiseMemoryWire:
        _closed_map(m, "memory", "extraction", "unresolved")
        return cls(
            _wire_uint(m["memory"], "memory", 128),
            _wire_enum(m["extraction"], PremiseExtractionWire),
            _wire_uint(m["unresolved"], "unresolved", 32),
        )


class RecallHitFlags:
    """The read-time bits of a recalled memory's ``flags`` a recall decides;
    the stored bits (``ACTIVE = 0x1``, ``HARD_FORGOTTEN = 0x2``,
    ``PINNED = 0x4``) come from the memory row."""

    # Every claim the memory evidences was withdrawn by an operation.
    STALE = 1 << 3
    # The memory evidences a claim in a contested state, or a fact in an
    # unordered conflict over the cue's premise (``PremiseStateWire.CONTESTED``).
    CONTESTED = 1 << 4


@dataclass(frozen=True)
class PremiseWire:
    """Whether a passage recall's evidence holds the cue's premise, judged by
    entity ids: the entities the cue names against the subjects of the facts
    that matched it."""

    # A ``PremiseStateWire`` discriminant.
    state: int
    # The entities the cue names, as the recall resolved them (16-byte ids).
    asked: list[bytes]
    # For ``SUPPORTED``, the named entities that hold a matching fact; for
    # ``CONTRADICTED`` by another subject, the other subjects whose claim
    # excludes the named one; for ``CONTESTED``, the entities whose facts
    # disagree; for ``UNKNOWN`` with ``OTHER_HOLDER``, the other subjects that
    # hold the fact the cue asks about; empty otherwise.
    found: list[bytes]
    # A ``PremiseContradictionWire`` discriminant; present exactly when
    # ``state`` is ``CONTRADICTED``, and omitted from the wire when None.
    contradiction: Optional[int]
    # A ``PremiseUnknownWire`` discriminant; present exactly when ``state`` is
    # ``UNKNOWN``, and omitted from the wire when None.
    unknown: Optional[int]
    # The claims the judgement rests on, each with how its subject was
    # decided. Empty for ``NO_EVIDENCE`` and ``UNKNOWN``, except the other
    # subjects' claims for ``UNKNOWN`` with ``OTHER_HOLDER``.
    claims: list[PremiseClaimWire]
    # Each memory the judgement read, strongest first.
    memories: list[PremiseMemoryWire]

    def to_map(self) -> dict[str, Any]:
        m: dict[str, Any] = {
            "state": self.state,
            "asked": list(self.asked),
            "found": list(self.found),
        }
        if self.contradiction is not None:
            m["contradiction"] = self.contradiction
        if self.unknown is not None:
            m["unknown"] = self.unknown
        m["claims"] = [claim.to_map() for claim in self.claims]
        m["memories"] = [memory.to_map() for memory in self.memories]
        return m

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> PremiseWire:
        _closed_map(m, "state", "asked", "found", "contradiction", "unknown", "claims", "memories")
        return cls(
            _wire_enum(m["state"], PremiseStateWire),
            _wire_list(m["asked"], "asked", _wire_uuid),
            _wire_list(m["found"], "found", _wire_uuid),
            _optional_value(
                m.get("contradiction"), lambda value: _wire_enum(value, PremiseContradictionWire)
            ),
            _optional_value(m.get("unknown"), lambda value: _wire_enum(value, PremiseUnknownWire)),
            [PremiseClaimWire.from_map(_as_map(claim)) for claim in _event_array(m["claims"])],
            [PremiseMemoryWire.from_map(_as_map(memory)) for memory in _event_array(m["memories"])],
        )


class ShapeDispositionWire:
    """How an answer's shape came to be the shape it is, as its on-wire
    integer discriminant.

    A requested shape is honoured, refused, or displaced by the truth state
    with that state named — never approximated, and never silently. A refusal
    is an error response and so never appears here.
    """

    # The caller declared no ``want``, so the shape is ``PASSAGES`` by the
    # omission rule and not by anything the engine worked out about the cue.
    # A declared cell does not change this: choosing a shape from the cell
    # when the caller declared none would be the engine deriving a shape. It
    # is also what a frame that says nothing about its disposition decodes to.
    NOT_DECLARED = 0
    # The caller's ``want`` was delivered as asked.
    HONOURED = 1
    # The caller's ``want`` was displaced by the truth state, and ``shape``
    # names the state that displaced it — asked ``SINGULAR``, state
    # ``CONTESTED``, answered ``CONTESTED``.
    DISPLACED = 2
    # A disposition this build cannot name; the surrounding frame still
    # decodes.


@dataclass
class ResolvedCell:
    """The ``(subject, predicate)`` cell a caller declares a question to be
    about.

    Both halves or neither: the cell index is keyed on the pair and
    addressable by the pair alone, so half a declaration addresses nothing.
    The caller decides *which* cell and the engine decides its *value* — a
    candidate ranked first does not win on that account.

    A kind is deliberately absent. A kind is a row filter and never a key
    column, and one cell may hold rows of several kinds; putting one in the
    address would make a declared cell unaddressable.
    """

    # The subject's resolved entity id. Sixteen zero bytes declare no subject,
    # which leaves the cell unaddressed.
    subject: bytes
    # The canonical ``"namespace:name"`` predicate qname. Empty declares no
    # predicate, which leaves the cell unaddressed.
    predicate: str

    def addresses_a_cell(self) -> bool:
        """Whether this declaration addresses a cell at all. A pair missing
        either half addresses nothing, and a claim shape asked for against it
        is refused."""
        return self.subject != b"\x00" * 16 and bool(self.predicate)

    def to_map(self) -> dict[str, Any]:
        return {"subject": self.subject, "predicate": self.predicate}

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> ResolvedCell:
        return cls(_wire_uuid(m["subject"], "subject"), _wire_str(m["predicate"], "predicate"))


def _signed_nanos(value: object, name: str) -> int:
    if type(value) is not int or not -(1 << 63) <= value < (1 << 63):
        raise ValueError(f"{name} must be a signed 64-bit integer")
    return value


@dataclass(frozen=True)
class RecallTimeWindow:
    """When the memories a RECALL asks about were said, in one of two forms.

    - **Range**: ``from_unix_nanos`` (inclusive) and/or ``until_unix_nanos``
      (exclusive), with no ``reference_unix_nanos``. The window is exactly
      this range; numeric dates in the cue are not read.
    - **Reference**: only ``reference_unix_nanos``, the instant the question
      is asked at. The window is formed from the numeric dates the cue
      writes, and a date written without a year is placed at its latest
      occurrence on or before the reference.

    With no window, numeric dates the cue writes with a year still form one.
    The window raises the memories said inside it in the ranking and never
    removes a memory. Brain refuses INVALID_ARGUMENT a window naming neither
    form, both forms, or a ``from_unix_nanos`` not before
    ``until_unix_nanos``. Each bound is signed Unix nanoseconds and is omitted
    from the map when unset.
    """

    from_unix_nanos: Optional[int] = None
    until_unix_nanos: Optional[int] = None
    reference_unix_nanos: Optional[int] = None

    @classmethod
    def range(
        cls, from_unix_nanos: Optional[int] = None, until_unix_nanos: Optional[int] = None
    ) -> RecallTimeWindow:
        """Memories said in ``[from, until)``; either end may be open."""
        return cls(from_unix_nanos=from_unix_nanos, until_unix_nanos=until_unix_nanos)

    @classmethod
    def reference(cls, reference_unix_nanos: int) -> RecallTimeWindow:
        """The window the cue's own dates name, read as asked at ``reference``."""
        return cls(reference_unix_nanos=reference_unix_nanos)

    def to_map(self) -> dict[str, Any]:
        m: dict[str, Any] = {}
        for name in ("from_unix_nanos", "until_unix_nanos", "reference_unix_nanos"):
            value = getattr(self, name)
            if value is not None:
                m[name] = _signed_nanos(value, name)
        return m

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> RecallTimeWindow:
        _closed_map(m, "from_unix_nanos", "until_unix_nanos", "reference_unix_nanos")
        bounds = {
            name: _signed_nanos(m[name], name)
            for name in ("from_unix_nanos", "until_unix_nanos", "reference_unix_nanos")
            if m.get(name) is not None
        }
        return cls(**bounds)


@dataclass
class ClaimView:
    """One claim in a shaped answer — the value the cell index returned, not a
    memory that mentions it.

    Subject and predicate are not repeated here: every claim in one answer
    comes from the one cell the frame echoes in ``RecallResponseFrame.cell``.
    """

    # The claim's statement id — the handle STATEMENT_SUPERSEDE,
    # STATEMENT_RETRACT, STATEMENT_VOID and STATEMENT_RESOLVE_CONFLICT name,
    # so a contested answer is addressable by the operation that closes it.
    statement_id: bytes
    # Rendered object: the entity's canonical name for an entity object, the
    # formatted scalar for a literal.
    object_label: str
    # The object's entity id when the object IS an entity; None for a literal.
    # ``object_label`` alone cannot answer "is this an entity?", and guessing
    # from the label invents links for a literal whose text happens to equal
    # an entity's name.
    object_entity_id: Optional[bytes]
    # The claim's stored state (a ``ClaimStateWire`` discriminant).
    # ``CONTESTED`` on every claim of a contested cell; ``CURRENT`` on a
    # ``SINGULAR`` or ``SET`` member.
    state: int
    # Whether the source affirms the value or denies it. A "negative" claim says
    # what the subject does not hold: it is never a value of its cell, so render
    # it as "not X" or hide it, never as the value held.
    polarity: Polarity
    # The claim's trust tier: 0 Reported, 1 Observed, 2 Asserted, 3 Curated.
    # Every operation that moves a claim's currency requires the highest tier
    # present in the cell, so a caller reads these to know whether it may
    # close a contest at all.
    tier: int
    # Reported, and it decides nothing. Confidence is not a rung of the
    # resolution ladder: letting it arbitrate would mean the party that writes
    # most often wins.
    confidence: float  # f32
    # Start of the claim's world-time validity window. 0 when unbounded.
    valid_from_unix_nanos: int
    # End of the claim's world-time validity window, exclusive. 0 when the
    # claim has no end. A claim whose end is in the past is still ``CURRENT``
    # and merely not in force, which answers ``EMPTY`` with reason
    # ``NOT_IN_FORCE`` rather than naming a state.
    valid_to_unix_nanos: int
    # The memories this claim cites. A caller checks these against
    # ``RecallResponseFrame.memories`` to see which of them the answer could
    # not show; ``evidence_complete`` is the engine's own verdict on the same
    # question.
    evidence: list[int]  # list of u128
    # The typed literal the claim states ({"Time": "T09:30"}, {"Text": ...}, an
    # amount), so a caller compares values by type; None for an entity object.
    object_value: Optional[StatementValue] = None

    def to_map(self) -> dict[str, Any]:
        m: dict[str, Any] = {
            "statement_id": self.statement_id,
            "object_label": self.object_label,
            "object_entity_id": self.object_entity_id,
            "state": self.state,
            "polarity": self.polarity,
            "tier": self.tier,
            "confidence": round_f32(self.confidence),
            "valid_from_unix_nanos": self.valid_from_unix_nanos,
            "valid_to_unix_nanos": self.valid_to_unix_nanos,
            "evidence": list(self.evidence),
        }
        if self.object_value is not None:
            m["object_value"] = self.object_value.to_cbor_value()
        return m

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> ClaimView:
        return cls(
            _wire_uuid(m["statement_id"], "statement_id"),
            _wire_str(m["object_label"], "object_label"),
            _wire_optional(m.get("object_entity_id"), "object_entity_id", _wire_uuid),
            _wire_enum(m.get("state", ClaimStateWire.UNSPECIFIED), ClaimStateWire),
            _event_variant(m["polarity"], _polarity_values),
            _wire_uint(m["tier"], "tier", 8),
            _wire_float(m["confidence"], "confidence"),
            _wire_uint(m["valid_from_unix_nanos"], "valid_from_unix_nanos", 64),
            _wire_uint(m["valid_to_unix_nanos"], "valid_to_unix_nanos", 64),
            _wire_list(m["evidence"], "evidence", _wire_uint, 128),
            StatementValue.from_cbor_value(m["object_value"])
            if m.get("object_value") is not None
            else None,
        )


class RecallScope:
    """RECALL scope selector. Encoded as the variant-name string on the wire,
    and always present (never skipped) — a plain recall carries ``"Space"``.

      * ``Space``     — the caller's single ``(namespace, space)`` (default).
      * ``Namespace`` — every space in the caller's namespace (cross-shard
        fan-out + merge); never crosses namespaces.
    """

    SPACE = "Space"
    NAMESPACE = "Namespace"


_RECALL_SCOPES = (RecallScope.SPACE, RecallScope.NAMESPACE)


@dataclass
class RecallRequest:
    """RECALL (``0x0021``). Cue-driven memory retrieval: the cue text and subject, result and confidence bounds, temporal/kind filters, and enrichment toggles."""

    cue_text: str
    subject_name: str
    max_results: int
    confidence_threshold: float  # f32
    session_filter: Optional[list[int]]
    age_bound_unix_nanos: Optional[int]
    as_of_record_time_unix_nanos: Optional[int]
    salience_floor: float  # f32
    include_edges: bool
    include_graph: bool
    include_text: bool
    txn_id: Optional[bytes]
    # Opt-in per-stage read-pipeline trace. Always present on the wire
    # (defaults to False); when True the final RECALL_RESP frame carries a
    # populated ``trace``.
    trace: bool = False
    # Effective identity this recall runs as. Omitted from the CBOR map when
    # None so the common single-tenant path stays byte-identical.
    act_as: Optional[ActAs] = None
    # Recall requires the effective exact space. A plain recall carries ``"Space"``.
    scope: str = RecallScope.SPACE
    # The shape the caller asks the answer to take (a ``WantWire``
    # discriminant). Honoured, refused, or displaced by the truth state with
    # that state named — never approximated, and never silently. None (the
    # common case, omitted from the CBOR map) declares no shape and resolves
    # to ``PASSAGES``, which the response reports as not-declared rather than
    # as an inference: the engine never derives a shape from the cue.
    #
    # ``SINGULAR`` or ``SET`` asked for with no ``resolved_cell`` is refused
    # INVALID_ARGUMENT, with ``PASSAGES`` named as the alternative —
    # answering ``PASSAGES`` instead would be an approximation of the shape
    # the caller asked for.
    want: Optional[int] = None
    # The ``(subject, predicate)`` cell the question is about, declared by the
    # caller. This is the truth-side address: resolution reads the cell index
    # by lookup, so the pair names the claim whose value is the answer. None
    # (omitted from the CBOR map) declares no cell, and then no claim shape is
    # reachable — the answer is ``PASSAGES``, the honest shape for a question
    # the engine could not locate.
    #
    # Distinct from ``subject_name``, which seeds a rank lane and never
    # addresses a cell.
    resolved_cell: Optional[ResolvedCell] = None
    # Keyset cursor into a ``SET`` answer's claims: empty on the first page,
    # then the ``claims_next_cursor`` the previous response carried. A ``SET``
    # is complete and paged, never cut by a candidate bound, and
    # ``max_results`` bounds the page. An opaque byte sequence, carried as a
    # CBOR array of integers exactly as the server encodes it.
    claims_cursor: list[int] = field(default_factory=list)
    event_operator: Optional[EventOperator] = None
    # Candidate filters: memory kinds (empty = every kind), the speaker, an
    # entity the memory mentions, and the lifecycle state to recall from.
    kinds: list[int] = field(default_factory=list)
    speaker: Optional[str] = None
    entity: Optional[bytes] = None
    state: MemoryLifecycleState = MemoryLifecycleState.CURRENT
    # When the asked-about memories were said; see ``RecallTimeWindow``. None
    # (omitted from the CBOR map) still reads numeric dates the cue writes
    # with a year.
    time_window: Optional[RecallTimeWindow] = None

    def to_map(self) -> dict[str, Any]:
        m: dict[str, Any] = {
            "cue_text": self.cue_text,
            "subject_name": self.subject_name,
            "max_results": self.max_results,
            "confidence_threshold": round_f32(self.confidence_threshold),
            "session_filter": (None if self.session_filter is None else list(self.session_filter)),
            "age_bound_unix_nanos": self.age_bound_unix_nanos,
            "as_of_record_time_unix_nanos": self.as_of_record_time_unix_nanos,
            "kinds": list(self.kinds),
        }
        if self.speaker is not None:
            m["speaker"] = self.speaker
        if self.entity is not None:
            m["entity"] = self.entity
        m.update(
            {
                "state": self.state.value,
                "salience_floor": round_f32(self.salience_floor),
                "include_edges": self.include_edges,
                "include_graph": self.include_graph,
                "include_text": self.include_text,
                "txn_id": self.txn_id,
                "trace": self.trace,
            }
        )
        if self.act_as is not None:
            m["act_as"] = self.act_as.to_map()
        m["scope"] = self.scope
        if self.want is not None:
            m["want"] = self.want
        if self.resolved_cell is not None:
            m["resolved_cell"] = self.resolved_cell.to_map()
        m["claims_cursor"] = list(self.claims_cursor)
        if self.event_operator is not None:
            m["event_operator"] = _encode_event_operator(self.event_operator)
        if self.time_window is not None:
            m["time_window"] = self.time_window.to_map()
        return m

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> RecallRequest:
        _closed_map(
            m,
            "cue_text",
            "subject_name",
            "max_results",
            "confidence_threshold",
            "session_filter",
            "age_bound_unix_nanos",
            "as_of_record_time_unix_nanos",
            "kinds",
            "speaker",
            "entity",
            "state",
            "salience_floor",
            "include_edges",
            "include_graph",
            "include_text",
            "txn_id",
            "trace",
            "act_as",
            "scope",
            "want",
            "resolved_cell",
            "claims_cursor",
            "event_operator",
            "time_window",
        )
        act_as = m.get("act_as")
        resolved_cell = m.get("resolved_cell")
        return cls(
            _wire_str(m["cue_text"], "cue_text"),
            _wire_str(m["subject_name"], "subject_name"),
            _wire_uint(m["max_results"], "max_results", 32),
            _wire_float(m["confidence_threshold"], "confidence_threshold"),
            None
            if m["session_filter"] is None
            else _wire_optional(m["session_filter"], "session_filter", _wire_list, _wire_uint, 64),
            _wire_optional(m["age_bound_unix_nanos"], "age_bound_unix_nanos", _wire_uint, 64),
            _wire_optional(
                m["as_of_record_time_unix_nanos"], "as_of_record_time_unix_nanos", _wire_uint, 64
            ),
            _wire_float(m["salience_floor"], "salience_floor"),
            _wire_bool(m["include_edges"], "include_edges"),
            _wire_bool(m.get("include_graph", True), "include_graph"),
            _wire_bool(m["include_text"], "include_text"),
            _wire_optional(m["txn_id"], "txn_id", _wire_uuid),
            _wire_bool(m.get("trace", False), "trace"),
            None if act_as is None else ActAs.from_map(act_as),
            _event_variant(m.get("scope", RecallScope.SPACE), _RECALL_SCOPES),
            None if m.get("want") is None else _wire_enum(m["want"], WantWire),
            None if resolved_cell is None else ResolvedCell.from_map(resolved_cell),
            list(_wire_bytes(m.get("claims_cursor", []), "claims_cursor")),
            _optional_from_map(m.get("event_operator"), _decode_event_operator),
            [_wire_enum(v, MemoryKind) for v in m.get("kinds", [])],
            _wire_optional(m.get("speaker"), "speaker", _wire_str),
            _wire_optional(m.get("entity"), "entity", _wire_uuid),
            MemoryLifecycleState(m.get("state", "current")),
            _optional_from_map(m.get("time_window"), RecallTimeWindow.from_map),
        )


@dataclass
class EdgeView:
    """A memory edge as returned on the read path: target memory, edge kind, and weight."""

    target: int
    kind: int
    weight: float  # f32

    def to_map(self) -> dict[str, Any]:
        return {"target": self.target, "kind": self.kind, "weight": round_f32(self.weight)}

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> EdgeView:
        return cls(
            _wire_uint(m["target"], "target", 128),
            _wire_enum(m["kind"], EdgeKind),
            _wire_float(m["weight"], "weight"),
        )


@dataclass
class EnrichedEntity:
    """A graph entity attached to a recall result: its id, name, and type qname."""

    id: bytes
    # The entity's display name, or None when every subject who named it has
    # been erased and no readable spelling is left. A hit with an unnamed
    # entity is still a hit: `id` and `type_qname` still identify it.
    name: Optional[str]
    type_qname: str

    def to_map(self) -> dict[str, Any]:
        return {"id": self.id, "name": self.name, "type_qname": self.type_qname}

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> EnrichedEntity:
        return cls(
            _wire_uuid(m["id"], "id"),
            _wire_optional(m.get("name"), "name", _wire_str),
            _wire_str(m["type_qname"], "type_qname"),
        )


@dataclass
class EnrichedStatement:
    """A graph statement attached to a recall result: subject, predicate, object label, and confidence."""

    id: bytes
    # The subject's display name, or None when every subject who named that
    # entity has been erased and no readable spelling is left.
    subject_name: Optional[str]
    predicate: str
    # The object rendered for display: a literal's text, or an entity object's
    # name. None only for an entity object whose every naming subject has been
    # erased — a literal always has its text.
    object_label: Optional[str]
    confidence: float  # f32
    # Whether the source affirms the statement or denies it. A "negative"
    # statement says what its subject does not hold.
    polarity: Polarity
    # When the statement's EVENT happened, in unix nanos. Omitted from the
    # wire map for a statement with no event time.
    event_at_unix_nanos: Optional[int] = None
    # The object's entity id when the object IS an entity; None for a literal
    # value. `object_label` alone cannot answer "is this an entity?" — it
    # stringifies both cases — so a consumer had to guess by matching the
    # label against known entity names, and that guess is wrong exactly when a
    # literal's text equals an entity's name. Absent means "no entity object".
    object_entity_id: Optional[bytes] = None

    def to_map(self) -> dict[str, Any]:
        m: dict[str, Any] = {
            "id": self.id,
            "subject_name": self.subject_name,
            "predicate": self.predicate,
            "object_label": self.object_label,
            "confidence": round_f32(self.confidence),
            "polarity": self.polarity,
        }
        if self.event_at_unix_nanos is not None:
            m["event_at_unix_nanos"] = self.event_at_unix_nanos
        if self.object_entity_id is not None:
            m["object_entity_id"] = self.object_entity_id
        return m

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> EnrichedStatement:
        return cls(
            _wire_uuid(m["id"], "id"),
            _wire_optional(m.get("subject_name"), "subject_name", _wire_str),
            _wire_str(m["predicate"], "predicate"),
            _wire_optional(m.get("object_label"), "object_label", _wire_str),
            _wire_float(m["confidence"], "confidence"),
            _event_variant(m["polarity"], _polarity_values),
            _wire_optional(m.get("event_at_unix_nanos"), "event_at_unix_nanos", _wire_uint, 64),
            _wire_optional(m.get("object_entity_id"), "object_entity_id", _wire_uuid),
        )


@dataclass
class EnrichedRelation:
    """A graph relation attached to a recall result: the from-name, predicate, and to-name."""

    # The source endpoint's display name, or None when every subject who named
    # that entity has been erased. The edge is still real.
    from_name: Optional[str]
    predicate: str
    # The target endpoint's display name, or None when every subject who named
    # that entity has been erased. The edge is still real.
    to_name: Optional[str]
    polarity: _StagePolarity
    modality: _StageModality

    def to_map(self) -> dict[str, Any]:
        return {
            "from_name": self.from_name,
            "predicate": self.predicate,
            "to_name": self.to_name,
            "polarity": self.polarity,
            "modality": self.modality,
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> EnrichedRelation:
        return cls(
            _wire_optional(m.get("from_name"), "from_name", _wire_str),
            _wire_str(m["predicate"], "predicate"),
            _wire_optional(m.get("to_name"), "to_name", _wire_str),
            _event_variant(m["polarity"], get_args(_StagePolarity)),
            _event_variant(m["modality"], get_args(_StageModality)),
        )


@dataclass
class GraphEnrichment:
    """The typed-graph context attached to a recall result — the entities, statements, and relations near the answer."""

    entities: list[EnrichedEntity]
    statements: list[EnrichedStatement]
    relations: list[EnrichedRelation]

    def to_map(self) -> dict[str, Any]:
        return {
            "entities": [e.to_map() for e in self.entities],
            "statements": [s.to_map() for s in self.statements],
            "relations": [r.to_map() for r in self.relations],
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> GraphEnrichment:
        return cls(
            [EnrichedEntity.from_map(e) for e in m["entities"]],
            [EnrichedStatement.from_map(s) for s in m["statements"]],
            [EnrichedRelation.from_map(r) for r in m["relations"]],
        )


# ===========================================================================
# Recall hit evidence: the claims a hit evidences and the sets a frame
# aggregates per holder. Claim lists and occurrence quotes have wire limits.
# ===========================================================================

# Most claims one recalled memory carries.
MAX_HIT_CLAIMS = 6
# Most citing memories a claim lists; ``ClaimSources.count`` keeps the rest.
MAX_LISTED_CLAIM_SOURCES = 3
# Most entity classes an entity value carries.
MAX_VALUE_CLASSES = 2
# Longest occurrence quote, in UTF-8 bytes.
MAX_OCCURRENCE_QUOTE_BYTES = 160

# How many current values a property holds.
PropertyCardinality = Literal["one", "many"]
# A relation class that carries no cardinality.
PlainRelationClass = Literal["holding", "sense", "declared"]
# Whether a claim reports an event or a state.
ClaimKind = Literal["event", "state"]
# Whether a claim is in force when the recall runs: ``ended`` when its
# validity window closed, ``superseded`` when a later claim in its cell
# displaced it, ``contested`` when its cell is disputed and no claim in it is
# current.
ClaimCurrency = Literal["current", "ended", "superseded", "contested"]

_property_cardinalities: tuple[PropertyCardinality, ...] = get_args(PropertyCardinality)
_plain_relation_classes: tuple[PlainRelationClass, ...] = get_args(PlainRelationClass)
_claim_kinds: tuple[ClaimKind, ...] = get_args(ClaimKind)
_claim_currencies: tuple[ClaimCurrency, ...] = get_args(ClaimCurrency)


# Recall evidence lists have field-specific caps.
def _check_cap(items: Sequence[object], limit: int, name: str) -> None:
    if len(items) > limit:
        raise TooMany(f"{name}: expected a list of at most {limit} items, got {len(items)}")


def _capped_array(value: object, limit: int, name: str) -> list[Any]:
    """The CBOR array ``value``, refused before any item decodes when it holds
    more than ``limit`` items."""
    rows = _event_array(value)
    _check_cap(rows, limit, name)
    return rows


def _optional_ordinal(value: object) -> int | None:
    return None if value is None else _wire_uint(value, "session_ordinal")


@dataclass
class EntityRef:
    """An entity a claim or set names."""

    id: bytes  # 16-byte CBOR byte string
    # The entity's canonical name; None when it is unnamed.
    name: Optional[str]
    # The entity's open, coarse kind (``person``, ``place``, ``thing``, or a
    # user label); None when no labelled evidence created it.
    kind: Optional[str]

    def to_map(self) -> dict[str, Any]:
        return {"id": self.id, "name": self.name, "kind": self.kind}

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> EntityRef:
        _closed_map(m, "id", "name", "kind")
        return cls(
            _wire_uuid(m["id"], "id"),
            _optional_text(m.get("name")),
            _optional_text(m.get("kind")),
        )


@dataclass
class PropertyRelation:
    """A property of the holder, with one value at a time or many."""

    cardinality: PropertyCardinality


# What kind of relation a claim states: the holder has, owns or keeps the
# value (``holding``); a property of the holder (``PropertyRelation``); a
# coined predicate sense (``sense``); or a predicate the space's schema
# declares (``declared``).
RelationClass = Union[PlainRelationClass, PropertyRelation]


def _encode_relation_class(value: RelationClass) -> object:
    if isinstance(value, PropertyRelation):
        return {"property": value.cardinality}
    return value


def _decode_relation_class(value: object) -> RelationClass:
    if isinstance(value, dict):
        tag, cardinality = _event_tagged(value)
        if tag != "property":
            raise ValueError(f"unknown variant: {tag!r}")
        return PropertyRelation(_event_variant(cardinality, _property_cardinalities))
    plain: PlainRelationClass = _event_variant(value, _plain_relation_classes)
    return plain


@dataclass
class ClaimRelation:
    """The relation a claim states."""

    # The relation's display label.
    label: str
    # Carried under the wire key ``class``.
    class_: RelationClass

    def to_map(self) -> dict[str, Any]:
        return {"label": self.label, "class": _encode_relation_class(self.class_)}

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> ClaimRelation:
        _closed_map(m, "label", "class")
        return cls(_event_text(m["label"]), _decode_relation_class(m["class"]))


@dataclass
class ClaimEntityValue:
    """A resolved entity and up to ``MAX_VALUE_CLASSES`` of its classes
    (warfarin has class ``anticoagulant``)."""

    entity: EntityRef
    classes: list[str]

    def __post_init__(self) -> None:
        _check_cap(self.classes, MAX_VALUE_CLASSES, "classes")

    def to_map(self) -> dict[str, Any]:
        return {"entity": {"entity": self.entity.to_map(), "classes": list(self.classes)}}

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> ClaimEntityValue:
        _closed_map(m, "entity", "classes")
        classes = _capped_array(m["classes"], MAX_VALUE_CLASSES, "classes")
        return cls(EntityRef.from_map(_as_map(m["entity"])), [_event_text(c) for c in classes])


@dataclass
class ClaimLiteralValue:
    """Text the claim states as written."""

    text: str

    def to_map(self) -> dict[str, Any]:
        return {"literal": {"text": self.text}}

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> ClaimLiteralValue:
        _closed_map(m, "text")
        return cls(_event_text(m["text"]))


@dataclass
class ClaimQuantityValue:
    """An exact decimal amount, or the range ``value..=high``, in ``unit``."""

    value: str
    high: Optional[str]
    unit: Optional[str]

    def to_map(self) -> dict[str, Any]:
        return {"quantity": {"value": self.value, "high": self.high, "unit": self.unit}}

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> ClaimQuantityValue:
        _closed_map(m, "value", "high", "unit")
        return cls(
            _event_text(m["value"]), _optional_text(m.get("high")), _optional_text(m.get("unit"))
        )


@dataclass
class ClaimTimeValue:
    """A stated time in its ISO 8601 / EDTF form."""

    stated: str

    def to_map(self) -> dict[str, Any]:
        return {"time": {"stated": self.stated}}

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> ClaimTimeValue:
        _closed_map(m, "stated")
        return cls(_event_text(m["stated"]))


# The value a claim states, a single-key CBOR map naming its variant.
ClaimValue = Union[ClaimEntityValue, ClaimLiteralValue, ClaimQuantityValue, ClaimTimeValue]

_CLAIM_VALUE_DECODERS: dict[str, Callable[[dict[str, Any]], ClaimValue]] = {
    "entity": ClaimEntityValue.from_map,
    "literal": ClaimLiteralValue.from_map,
    "quantity": ClaimQuantityValue.from_map,
    "time": ClaimTimeValue.from_map,
}


def _decode_claim_value(value: object) -> ClaimValue:
    tag, body = _event_tagged(value)
    decode = _CLAIM_VALUE_DECODERS.get(tag)
    if decode is None:
        raise ValueError(f"unknown variant: {tag!r}")
    return decode(_as_map(body))


@dataclass
class ClaimSource:
    """One memory that cites a claim."""

    memory_id: int  # u128
    session_ordinal: Optional[int]

    def to_map(self) -> dict[str, Any]:
        return {"memory_id": self.memory_id, "session_ordinal": self.session_ordinal}

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> ClaimSource:
        _closed_map(m, "memory_id", "session_ordinal")
        return cls(
            _wire_uint(m["memory_id"], "memory_id", 128),
            _optional_ordinal(m.get("session_ordinal")),
        )


@dataclass
class ClaimSources:
    """How many memories cite a claim, with the first of them listed.

    Lists exactly ``min(count, MAX_LISTED_CLAIM_SOURCES)`` sources; any other
    number is refused.
    """

    count: int  # u32
    first: list[ClaimSource]

    def __post_init__(self) -> None:
        _check_cap(self.first, MAX_LISTED_CLAIM_SOURCES, "first")
        if len(self.first) != min(self.count, MAX_LISTED_CLAIM_SOURCES):
            raise SourcesMismatch(
                f"{len(self.first)} listed sources do not match a count of {self.count}"
            )

    def to_map(self) -> dict[str, Any]:
        return {"count": self.count, "first": [source.to_map() for source in self.first]}

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> ClaimSources:
        _closed_map(m, "count", "first")
        first = _capped_array(m["first"], MAX_LISTED_CLAIM_SOURCES, "first")
        return cls(
            _wire_uint(m["count"], "count", 32),
            [ClaimSource.from_map(_as_map(source)) for source in first],
        )


# The clock a projected assertion interval applies to.
AssertionTimeAxis = Literal["occurred", "valid", "recorded"]
_assertion_time_axes: tuple[AssertionTimeAxis, ...] = get_args(AssertionTimeAxis)


@dataclass(frozen=True)
class AssertionTimeBounds:
    """The inclusive lower and exclusive upper bounds of a projected interval."""

    start: TimeBound
    end: TimeBound

    def to_map(self) -> dict[str, Any]:
        return {"start": self.start, "end": self.end}

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> AssertionTimeBounds:
        _closed_map(m, "start", "end")
        return cls(_decode_time_bound(m["start"]), _decode_time_bound(m["end"]))


class _SourceCreatedTimeAnchor(TypedDict):
    source_created: TimePoint | None


class _SourceRecordedTimeAnchor(TypedDict):
    source_recorded: TimePoint | None


class _AssertionOrdinalAnchor(TypedDict):
    ordinal: int
    relation: AnchorRelation


class _AssertionOrdinalTimeAnchor(TypedDict):
    assertion: _AssertionOrdinalAnchor


# What positions a projected interval on its clock: nothing (``absolute``),
# the source's creation or record time when known, or another assertion of
# the same memory by ordinal.
AssertionTimeAnchor = (
    Literal["absolute"]
    | _SourceCreatedTimeAnchor
    | _SourceRecordedTimeAnchor
    | _AssertionOrdinalTimeAnchor
)


def _decode_projected_time_anchor(value: object) -> AssertionTimeAnchor:
    if value == "absolute":
        return "absolute"
    tag, entry = _event_tagged(value)
    if tag == "source_created":
        return _SourceCreatedTimeAnchor(source_created=_optional_value(entry, _decode_time_point))
    if tag == "source_recorded":
        return _SourceRecordedTimeAnchor(source_recorded=_optional_value(entry, _decode_time_point))
    if tag == "assertion":
        m = _as_map(entry)
        _closed_map(m, "ordinal", "relation")
        return _AssertionOrdinalTimeAnchor(
            assertion=_AssertionOrdinalAnchor(
                ordinal=_wire_uint(m["ordinal"], "ordinal", 32),
                relation=_event_variant(m["relation"], get_args(AnchorRelation)),
            )
        )
    raise ValueError(f"unknown time anchor: {tag!r}")


@dataclass(frozen=True)
class UnknownAssertionTime:
    """An assertion states no time on ``axis``."""

    axis: AssertionTimeAxis

    def to_map(self) -> dict[str, Any]:
        return {"unknown": {"axis": self.axis}}


@dataclass(frozen=True)
class StatedAssertionTime:
    """The interval an assertion states on ``axis``."""

    axis: AssertionTimeAxis
    bounds: AssertionTimeBounds
    precision: TimePrecision
    approximate: bool
    anchor: AssertionTimeAnchor

    def to_map(self) -> dict[str, Any]:
        return {
            "stated": {
                "axis": self.axis,
                "bounds": self.bounds.to_map(),
                "precision": self.precision,
                "approximate": self.approximate,
                "anchor": self.anchor,
            }
        }


# An assertion's time on one clock: unknown, or a stated interval.
ProjectedAssertionTime = Union[UnknownAssertionTime, StatedAssertionTime]


def _decode_projected_assertion_time(value: object) -> ProjectedAssertionTime:
    tag, entry = _event_tagged(value)
    m = _as_map(entry)
    if tag == "unknown":
        _closed_map(m, "axis")
        return UnknownAssertionTime(_event_variant(m["axis"], _assertion_time_axes))
    if tag == "stated":
        _closed_map(m, "axis", "bounds", "precision", "approximate", "anchor")
        return StatedAssertionTime(
            _event_variant(m["axis"], _assertion_time_axes),
            AssertionTimeBounds.from_map(_as_map(m["bounds"])),
            _event_variant(m["precision"], get_args(TimePrecision)),
            _wire_bool(m["approximate"]),
            _decode_projected_time_anchor(m["anchor"]),
        )
    raise ValueError(f"unknown variant: {tag!r}")


@dataclass(frozen=True)
class CitedAssertionTime:
    """The interval one supporting assertion states, and where its source cites it."""

    assertion_id: AssertionId
    # The half-open byte range of the assertion in its source text.
    citation: Span
    time: ProjectedAssertionTime
    recorded_at_unix_nanos: int  # u64

    def to_map(self) -> dict[str, Any]:
        return {
            "assertion_id": self.assertion_id,
            "citation": self.citation,
            "time": self.time.to_map(),
            "recorded_at_unix_nanos": self.recorded_at_unix_nanos,
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> CitedAssertionTime:
        _closed_map(m, "assertion_id", "citation", "time", "recorded_at_unix_nanos")
        return cls(
            _decode_assertion_id(m["assertion_id"]),
            _decode_span(m["citation"]),
            _decode_projected_assertion_time(m["time"]),
            _wire_uint(m["recorded_at_unix_nanos"], "recorded_at_unix_nanos", 64),
        )


def _encode_cited_assertion_times(times: list[CitedAssertionTime]) -> dict[str, Any]:
    return {"assertion_times": [row.to_map() for row in times]} if times else {}


def _decode_cited_assertion_times(m: dict[str, Any]) -> list[CitedAssertionTime]:
    return _wire_list(
        m.get("assertion_times", []),
        "assertion_times",
        lambda row, _: CitedAssertionTime.from_map(_as_map(row)),
    )


@dataclass
class HitClaim:
    """One claim a recalled memory evidences, attributed to its holder."""

    # The entity the claim is about or that holds the value; None when the
    # subject is not a resolved entity.
    holder: Optional[EntityRef]
    # The subject as the citing memory spells it.
    subject_text: str
    relation: ClaimRelation
    value: ClaimValue
    # Whether the source affirms the claim or denies it.
    polarity: Polarity
    # Whether the claim is actual or qualified (intended, possible, ...).
    modality: Modality
    kind: ClaimKind
    # Absolute event time when the claim states one.
    event_at_unix_nanos: Optional[int]
    currency: ClaimCurrency
    sources: ClaimSources
    # Time and precision of the source assertions that support this claim, at
    # most ``MAX_LISTED_CLAIM_SOURCES``; omitted from the CBOR map when None.
    assertion_times: Optional[list[CitedAssertionTime]] = None

    def __post_init__(self) -> None:
        if self.assertion_times is not None:
            _check_cap(self.assertion_times, MAX_LISTED_CLAIM_SOURCES, "assertion_times")

    def to_map(self) -> dict[str, Any]:
        m: dict[str, Any] = {
            "holder": _optional_map(self.holder),
            "subject_text": self.subject_text,
            "relation": self.relation.to_map(),
            "value": self.value.to_map(),
            "polarity": self.polarity,
            "modality": self.modality,
            "kind": self.kind,
            "event_at_unix_nanos": self.event_at_unix_nanos,
            "currency": self.currency,
            "sources": self.sources.to_map(),
        }
        if self.assertion_times is not None:
            m["assertion_times"] = [time.to_map() for time in self.assertion_times]
        return m

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> HitClaim:
        _closed_map(m, *(entry.name for entry in fields(cls)))
        event_at = _wire_optional(
            m.get("event_at_unix_nanos"), "event_at_unix_nanos", _wire_uint, 64
        )
        return cls(
            _optional_from_map(m.get("holder"), EntityRef.from_map),
            _event_text(m["subject_text"]),
            ClaimRelation.from_map(_as_map(m["relation"])),
            _decode_claim_value(m["value"]),
            _event_variant(m["polarity"], _polarity_values),
            _event_variant(m["modality"], _modality_values),
            _event_variant(m["kind"], _claim_kinds),
            None if event_at is None else _wire_uint(event_at, "event_at_unix_nanos"),
            _event_variant(m["currency"], _claim_currencies),
            ClaimSources.from_map(_as_map(m["sources"])),
            _optional_value(
                m.get("assertion_times"),
                lambda rows: [
                    CitedAssertionTime.from_map(_as_map(row))
                    for row in _capped_array(rows, MAX_LISTED_CLAIM_SOURCES, "assertion_times")
                ],
            ),
        )


def _decode_hit_claims(value: object) -> list[HitClaim]:
    rows = _capped_array(value, MAX_HIT_CLAIMS, "claims")
    return [HitClaim.from_map(_as_map(row)) for row in rows]


class EvidenceBoundError(ValueError):
    """A recall evidence value violates a wire invariant."""


class TooMany(EvidenceBoundError):
    """A list exceeds its item limit."""


class QuoteTooLong(EvidenceBoundError):
    """A quote exceeds 160 UTF-8 bytes."""


class SourcesMismatch(EvidenceBoundError):
    """The listed sources disagree with the source count."""


class SetTotal(EvidenceBoundError):
    """The set total disagrees with the listed members and truncation."""


class OccurrenceTotal(EvidenceBoundError):
    """The occurrence total is below the number listed."""


class QuoteSource(EvidenceBoundError):
    """A member's quote cites a memory outside its listed occurrences."""


class PathShape(EvidenceBoundError):
    """A path's completion disagrees with its edges, answer, score or order."""


# The member is the claim's object when the holder is its subject.
# The member is the claim's subject when the holder is its object.
MemberRoleWire = Literal["object", "subject"]
_member_roles = get_args(MemberRoleWire)

# relation: claims with the holder as subject; relation_of: claims with the holder as object.
# class: the holder's values in one entity class; holds: everything the holder holds.
SetReadingKindWire = Literal["relation", "relation_of", "class", "holds"]
_set_reading_kinds = get_args(SetReadingKindWire)

# The byte budget leaves the total exact. A deadline takes precedence over
# the byte budget and makes the total a lower bound.
SetTruncationWire = Literal["budget", "deadline"]
_set_truncations = get_args(SetTruncationWire)


@dataclass
class SetReadingWire:
    """One way a cue span bound to a relation, entity class or holds label."""

    label: str
    kind: SetReadingKindWire

    def to_map(self) -> dict[str, Any]:
        return {"label": self.label, "kind": self.kind}

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> SetReadingWire:
        _closed_map(m, "label", "kind")
        return cls(_event_text(m["label"]), _event_variant(m["kind"], _set_reading_kinds))


@dataclass
class SetOccurrencesWire:
    """Occurrence counts for events the holder took part in."""

    # Distinct occurrences, counted once across tellings.
    occurrences: int
    # Repeating happenings. A positive count makes the occurrence count open-ended.
    open_ended: int
    # Tellings in a different conversation window with no overlapping stated day.
    possibly_restated: int

    def to_map(self) -> dict[str, Any]:
        return {
            "occurrences": self.occurrences,
            "open_ended": self.open_ended,
            "possibly_restated": self.possibly_restated,
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> SetOccurrencesWire:
        _closed_map(m, "occurrences", "open_ended", "possibly_restated")
        return cls(
            _wire_uint(m["occurrences"], "occurrences", 32),
            _wire_uint(m["open_ended"], "open_ended", 32),
            _wire_uint(m["possibly_restated"], "possibly_restated", 32),
        )


@dataclass
class SetSpanWire:
    """A cue span and the readings it bound for the holder."""

    readings: list[SetReadingWire]
    # True only after a complete check finds no admitted member satisfying
    # this span together with the kept spans.
    relaxed: bool
    # Event counts are present for events and absent for holdings and facts.
    occurrences: Optional[SetOccurrencesWire] = None

    def to_map(self) -> dict[str, Any]:
        m: dict[str, Any] = {
            "readings": [reading.to_map() for reading in self.readings],
            "relaxed": self.relaxed,
        }
        if self.occurrences is not None:
            m["occurrences"] = self.occurrences.to_map()
        return m

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> SetSpanWire:
        _closed_map(m, "readings", "relaxed", "occurrences")
        return cls(
            [SetReadingWire.from_map(_as_map(row)) for row in _event_array(m["readings"])],
            _wire_bool(m["relaxed"]),
            _optional_value(
                m.get("occurrences"), lambda row: SetOccurrencesWire.from_map(_as_map(row))
            ),
        )


@dataclass
class SetOccurrenceWire:
    """A member occurrence cited by a memory on one day, or by an undated memory."""

    memory_id: int  # u128
    session_ordinal: Optional[int]
    # Event time, or the citing memory's stated time. A time without a zone is UTC.
    # None means both times are unknown.
    at_unix_nanos: Optional[int]

    def to_map(self) -> dict[str, Any]:
        return {
            "memory_id": self.memory_id,
            "session_ordinal": self.session_ordinal,
            "at_unix_nanos": self.at_unix_nanos,
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> SetOccurrenceWire:
        _closed_map(m, "memory_id", "session_ordinal", "at_unix_nanos")
        return cls(
            _wire_uint(m["memory_id"], "memory_id", 128),
            _optional_ordinal(m.get("session_ordinal")),
            _optional_value(m.get("at_unix_nanos"), lambda at: _wire_uint(at, "at_unix_nanos")),
        )


@dataclass
class MemberEvidenceHit:
    """The zero-based rank of the page hit whose memory tells the member."""

    rank: int

    def to_map(self) -> dict[str, Any]:
        return {"hit": {"rank": self.rank}}


@dataclass
class MemberEvidenceQuote:
    """Up to 160 UTF-8 bytes quoted from a member's listed occurrence."""

    memory_id: int  # u128
    text: str

    def __post_init__(self) -> None:
        _check_quote(self.text)

    def to_map(self) -> dict[str, Any]:
        return {"quote": {"memory_id": self.memory_id, "text": self.text}}


MemberEvidenceWire = Union[MemberEvidenceHit, MemberEvidenceQuote]


def _decode_member_evidence(value: object) -> MemberEvidenceWire:
    tag, body = _event_tagged(_as_map(value))
    m = _as_map(body)
    if tag == "hit":
        _closed_map(m, "rank")
        return MemberEvidenceHit(_wire_uint(m["rank"], "rank", 32))
    if tag == "quote":
        _closed_map(m, "memory_id", "text")
        return MemberEvidenceQuote(
            _wire_uint(m["memory_id"], "memory_id", 128), _event_text(m["text"])
        )
    raise ValueError(f"unknown variant: {tag!r}")


@dataclass
class SetMemberWire:
    """A claim in the set and the evidence for its member."""

    claim: HitClaim
    role: MemberRoleWire
    # The earliest occurrences the reader may see, as many as fit the byte budget.
    occurrences: list[SetOccurrenceWire]
    # Every occurrence the reader may see.
    occurrence_total: int
    evidence: MemberEvidenceWire

    def __post_init__(self) -> None:
        listed = len(self.occurrences)
        if self.occurrence_total < listed:
            raise OccurrenceTotal(
                f"an occurrence total of {self.occurrence_total} is below the {listed} occurrences listed"
            )
        evidence = self.evidence
        if isinstance(evidence, MemberEvidenceQuote) and not any(
            row.memory_id == evidence.memory_id for row in self.occurrences
        ):
            raise QuoteSource("a set member's quote must come from one of its listed occurrences")

    def to_map(self) -> dict[str, Any]:
        return {
            "claim": self.claim.to_map(),
            "role": self.role,
            "occurrences": [row.to_map() for row in self.occurrences],
            "occurrence_total": self.occurrence_total,
            "evidence": self.evidence.to_map(),
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> SetMemberWire:
        _closed_map(m, "claim", "role", "occurrences", "occurrence_total", "evidence")
        return cls(
            HitClaim.from_map(_as_map(m["claim"])),
            _event_variant(m["role"], _member_roles),
            [SetOccurrenceWire.from_map(_as_map(row)) for row in _event_array(m["occurrences"])],
            _wire_uint(m["occurrence_total"], "occurrence_total", 32),
            _decode_member_evidence(m["evidence"]),
        )


@dataclass
class SetView:
    """One holder's members that satisfy every span still in effect."""

    holder: EntityRef
    # Every span the cue bound for the holder, in cue order.
    spans: list[SetSpanWire]
    # An untruncated set lists all members found. Truncation can shorten the list.
    members: list[SetMemberWire]
    # Counts every member found.
    total: int
    truncation: Optional[SetTruncationWire]

    def __post_init__(self) -> None:
        listed = len(self.members)
        truncated = self.truncation is not None
        if self.total < listed or (not truncated and self.total != listed):
            raise SetTotal(
                f"a set total of {self.total} disagrees with {listed} members "
                f"(truncated: {str(truncated).lower()})"
            )

    def to_map(self) -> dict[str, Any]:
        return {
            "holder": self.holder.to_map(),
            "spans": [span.to_map() for span in self.spans],
            "members": [member.to_map() for member in self.members],
            "total": self.total,
            "truncation": self.truncation,
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> SetView:
        _closed_map(m, "holder", "spans", "members", "total", "truncation")
        return cls(
            EntityRef.from_map(_as_map(m["holder"])),
            [SetSpanWire.from_map(_as_map(row)) for row in _event_array(m["spans"])],
            [SetMemberWire.from_map(_as_map(row)) for row in _event_array(m["members"])],
            _wire_uint(m["total"], "total", 32),
            _optional_value(
                m.get("truncation"),
                lambda value: _event_variant(value, _set_truncations),
            ),
        )


# ===========================================================================
# Discovery and complete checked paths from a bound subject through a chain
# of relations. Each edge identifies its claim and citing memories. A complete
# path answers with its last edge's far end. A partial discovery path reports
# how far the walk reached and why it stopped.
# ===========================================================================

# Most paths one recall frame carries.
MAX_PATHS = 6
# Most relations one path crosses.
MAX_PATH_EDGES = 8
# Most evidence memories one path edge lists.
MAX_EDGE_MEMORIES = 2

# Which end of an edge's claim the path entered from: ``forward`` when
# ``from_`` is the claim's subject and ``to`` its object, ``backward`` when
# ``from_`` is the claim's object and ``to`` its subject.
PathDirection = Literal["forward", "backward"]
# Why a walk stopped before a path took every relation of the chain:
# ``deadline``, the request's deadline came before the next read; ``rows``,
# the recall's graph row allowance was spent; ``no_edge``, no live claim
# continues the path; ``kind_mismatch``, the path's last entity is not of the
# class the cue asks for.
PathStop = Literal["deadline", "rows", "no_edge", "kind_mismatch"]

_path_directions: tuple[PathDirection, ...] = get_args(PathDirection)
_path_stops: tuple[PathStop, ...] = get_args(PathStop)


def _check_quote(quote: str) -> None:
    size = len(quote.encode("utf-8"))
    if size > MAX_OCCURRENCE_QUOTE_BYTES:
        raise QuoteTooLong(f"a {size}-byte quote exceeds {MAX_OCCURRENCE_QUOTE_BYTES} bytes")


@dataclass
class PathAnchor:
    """The subject a path starts from."""

    entity: EntityRef
    # The position of the cue's subject operand the anchor binds.
    operand: int  # u8
    # The cue's subject named several entities and this is one of them; an
    # answer reached from it is not certain.
    ambiguous: bool

    def to_map(self) -> dict[str, Any]:
        return {
            "entity": self.entity.to_map(),
            "operand": self.operand,
            "ambiguous": self.ambiguous,
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> PathAnchor:
        _closed_map(m, "entity", "operand", "ambiguous")
        return cls(
            EntityRef.from_map(_as_map(m["entity"])),
            _wire_uint(m["operand"], "operand", 8),
            _wire_bool(m["ambiguous"]),
        )


@dataclass
class PathMemory:
    """A memory that evidences a path edge, with an excerpt of at most
    ``MAX_OCCURRENCE_QUOTE_BYTES`` UTF-8 bytes; ``quote`` is None when the
    memory's text could not be read."""

    memory_id: int  # u128
    quote: Optional[str]

    def __post_init__(self) -> None:
        if self.quote is not None:
            _check_quote(self.quote)

    def to_map(self) -> dict[str, Any]:
        return {"memory_id": self.memory_id, "quote": self.quote}

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> PathMemory:
        _closed_map(m, "memory_id", "quote")
        return cls(
            _wire_uint(m["memory_id"], "memory_id", 128),
            _optional_value(m.get("quote"), _event_text),
        )


@dataclass(frozen=True)
class PathEdgeClaimEvidence:
    """A path edge crossed a stored claim."""

    statement_id: bytes  # 16-byte CBOR byte string

    def to_map(self) -> dict[str, Any]:
        return {"claim": {"statement_id": self.statement_id}}


@dataclass(frozen=True)
class AssertionPathEdge:
    """A relation an assertion projects: its identity, the roles of the edge's
    two ends, and the assertion's time."""

    relation_id: bytes  # 16-byte CBOR byte string
    from_role: RelationRole
    to_role: RelationRole
    time: ProjectedAssertionTime

    def to_map(self) -> dict[str, Any]:
        return {
            "assertion_relation": {
                "relation_id": self.relation_id,
                "from_role": self.from_role.to_map(),
                "to_role": self.to_role.to_map(),
                "time": self.time.to_map(),
            }
        }


# The stored row a path edge crossed, with its temporal evidence: a stored
# claim, or a relation an assertion projects.
PathEdgeEvidence = Union[PathEdgeClaimEvidence, AssertionPathEdge]


def _decode_path_edge_evidence(value: object) -> PathEdgeEvidence:
    tag, body = _event_tagged(value)
    m = _as_map(body)
    if tag == "claim":
        _closed_map(m, "statement_id")
        return PathEdgeClaimEvidence(_wire_uuid(m["statement_id"], "statement_id"))
    if tag == "assertion_relation":
        _closed_map(m, "relation_id", "from_role", "to_role", "time")
        return AssertionPathEdge(
            _wire_uuid(m["relation_id"], "relation_id"),
            RelationRole.from_map(_as_map(m["from_role"])),
            RelationRole.from_map(_as_map(m["to_role"])),
            _decode_projected_assertion_time(m["time"]),
        )
    raise ValueError(f"unknown variant: {tag!r}")


@dataclass
class PathEdge:
    """One relation or terminal claim a path crossed: ``from_`` is the end the
    path entered at, ``to`` the end it left by."""

    evidence: PathEdgeEvidence
    relation: ClaimRelation
    direction: PathDirection
    # Carried under the wire key ``from``.
    from_: EntityRef
    to: ClaimValue
    # For a discovery path, the first admitted memories citing the claim in
    # source order, at most ``MAX_EDGE_MEMORIES``; empty for a claim stated
    # directly. A checked path carries one admitted source from the response
    # per edge.
    memories: list[PathMemory]

    def __post_init__(self) -> None:
        _check_cap(self.memories, MAX_EDGE_MEMORIES, "memories")

    def to_map(self) -> dict[str, Any]:
        return {
            "evidence": self.evidence.to_map(),
            "relation": self.relation.to_map(),
            "direction": self.direction,
            "from": self.from_.to_map(),
            "to": self.to.to_map(),
            "memories": [memory.to_map() for memory in self.memories],
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> PathEdge:
        _closed_map(m, "evidence", "relation", "direction", "from", "to", "memories")
        memories = _capped_array(m["memories"], MAX_EDGE_MEMORIES, "memories")
        return cls(
            _decode_path_edge_evidence(m["evidence"]),
            ClaimRelation.from_map(_as_map(m["relation"])),
            _event_variant(m["direction"], _path_directions),
            EntityRef.from_map(_as_map(m["from"])),
            _decode_claim_value(m["to"]),
            [PathMemory.from_map(_as_map(memory)) for memory in memories],
        )


@dataclass
class PathPartial:
    """A path that took ``reached`` of the chain's ``of`` relations, then
    stopped for ``stop``."""

    reached: int  # u8
    of: int  # u8
    stop: PathStop

    def to_map(self) -> dict[str, Any]:
        return {"partial": {"reached": self.reached, "of": self.of, "stop": self.stop}}

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> PathPartial:
        _closed_map(m, "reached", "of", "stop")
        return cls(
            _wire_uint(m["reached"], "reached", 8),
            _wire_uint(m["of"], "of", 8),
            _event_variant(m["stop"], _path_stops),
        )


# Whether a path took every relation of the chain: the text ``complete``, or
# a ``PathPartial`` carried as a single-key ``partial`` map.
PathCompletion = Union[Literal["complete"], PathPartial]


def _encode_path_completion(value: PathCompletion) -> object:
    return value.to_map() if isinstance(value, PathPartial) else value


def _decode_path_completion(value: object) -> PathCompletion:
    if value == "complete":
        return "complete"
    if isinstance(value, dict):
        tag, body = _event_tagged(value)
        if tag == "partial":
            return PathPartial.from_map(_as_map(body))
        raise ValueError(f"unknown variant: {tag!r}")
    raise ValueError(f"unknown variant: {value!r}")


@dataclass
class PathView:
    """One path: its anchor, the edges it crossed in order, and its answer.

    A complete path answers with the far end of its last edge. A partial path
    answers nothing and lists exactly the ``reached`` edges it crossed; only a
    path stopped by ``kind_mismatch`` reaches every relation and still answers
    nothing, because its last entity is not of the class asked for. A path
    whose completion disagrees with its edges or answer, whose score is not
    finite, or that counts more truncated steps than edges is refused.
    """

    anchor: PathAnchor
    # The claims the path crossed, in order; at most ``MAX_PATH_EDGES``.
    edges: list[PathEdge]
    # The far end of the last edge of a complete path; None for a partial one.
    # Omitted from the CBOR map when None.
    answer: Optional[ClaimValue]
    completion: PathCompletion
    # For discovery, the product of edge weights measures evidence support.
    # A checked path has score zero because its proof is unranked.
    score: float  # f32
    # Edges read from a relation range with more rows than the walk's share.
    truncated_steps: int = 0  # u8

    def __post_init__(self) -> None:
        _check_cap(self.edges, MAX_PATH_EDGES, "edges")
        if isinstance(self.completion, PathPartial):
            reached, of = self.completion.reached, self.completion.of
            short = reached < of or (reached == of and self.completion.stop == "kind_mismatch")
            consistent = self.answer is None and reached == len(self.edges) and short
        else:
            consistent = bool(self.edges) and self.answer == self.edges[-1].to
        if (
            not consistent
            or isinstance(self.score, bool)
            or not isinstance(self.score, (int, float))
            or not math.isfinite(self.score)
            or self.truncated_steps > len(self.edges)
        ):
            raise PathShape("a path's completion disagrees with its edges, answer or score")

    @property
    def is_complete(self) -> bool:
        """Whether the path took every relation of the chain."""
        return self.completion == "complete"

    def to_map(self) -> dict[str, Any]:
        return {
            "anchor": self.anchor.to_map(),
            "edges": [edge.to_map() for edge in self.edges],
            **_present_fields(answer=None if self.answer is None else self.answer.to_map()),
            "completion": _encode_path_completion(self.completion),
            "score": round_f32(self.score),
            "truncated_steps": self.truncated_steps,
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> PathView:
        _closed_map(m, "anchor", "edges", "answer", "completion", "score", "truncated_steps")
        edges = _capped_array(m["edges"], MAX_PATH_EDGES, "edges")
        return cls(
            PathAnchor.from_map(_as_map(m["anchor"])),
            [PathEdge.from_map(_as_map(edge)) for edge in edges],
            _optional_value(m.get("answer"), _decode_claim_value),
            _decode_path_completion(m["completion"]),
            _wire_float(m["score"], "score"),
            _wire_uint(m.get("truncated_steps", 0), "truncated_steps", 8),
        )


def _check_path_order(paths: Sequence[PathView]) -> None:
    """Refuses paths out of frame order: complete paths before partial ones,
    each group by non-increasing score."""
    for left, right in pairwise(paths):
        if left.is_complete == right.is_complete:
            ordered = left.score >= right.score
        else:
            ordered = left.is_complete
        if not ordered:
            raise PathShape(
                "a frame's paths must list complete paths before partial ones, "
                "each group by descending score"
            )


def _decode_paths(value: object) -> list[PathView]:
    """The paths of one recall frame: at most ``MAX_PATHS``, in frame order."""
    rows = _capped_array(value, MAX_PATHS, "paths")
    paths = [PathView.from_map(_as_map(row)) for row in rows]
    _check_path_order(paths)
    return paths


@dataclass
class RecallTraceWalkDepth:
    """One depth of a graph walk."""

    # Index rows this depth was allowed.
    rows_allowed: int  # u32
    rows_read: int  # u32
    states_expanded: int  # u32
    # States left unexpanded when the depth's allowance ran out.
    pruned: int  # u32
    # Range reads that left rows past their share unread.
    truncated: int  # u32

    def to_map(self) -> dict[str, Any]:
        return {entry.name: getattr(self, entry.name) for entry in fields(self)}

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> RecallTraceWalkDepth:
        names = [entry.name for entry in fields(cls)]
        _closed_map(m, *names)
        return cls(*(_wire_uint(m[name], name, 32) for name in names))


@dataclass
class RecallTraceWalkRefusals:
    """Claims a graph walk read and did not step, by reason."""

    superseded: int  # u32
    denied: int  # u32
    modality: int  # u32
    unbound: int  # u32
    not_admitted: int  # u32
    # Terminal claims whose event falls outside the cue's event window.
    out_of_window: int  # u32

    def to_map(self) -> dict[str, Any]:
        return {entry.name: getattr(self, entry.name) for entry in fields(self)}

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> RecallTraceWalkRefusals:
        names = [entry.name for entry in fields(cls)]
        _closed_map(m, *names)
        return cls(*(_wire_uint(m[name], name, 32) for name in names))


@dataclass
class RecallTraceWalkStop:
    """Where and why a graph walk stopped."""

    reason: PathStop
    # The one-based depth whose read the walk did not make.
    depth: int  # u8

    def to_map(self) -> dict[str, Any]:
        return {"reason": self.reason, "depth": self.depth}

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> RecallTraceWalkStop:
        _closed_map(m, "reason", "depth")
        return cls(_event_variant(m["reason"], _path_stops), _wire_uint(m["depth"], "depth", 8))


@dataclass
class RecallTraceWalkPath:
    """Whether one path on the frame reserved a place on the page."""

    complete: bool
    # Page places the path's evidence memories took that no lane had filled.
    reserved: int  # u8

    def to_map(self) -> dict[str, Any]:
        return {"complete": self.complete, "reserved": self.reserved}

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> RecallTraceWalkPath:
        _closed_map(m, "complete", "reserved")
        return cls(_wire_bool(m["complete"]), _wire_uint(m["reserved"], "reserved", 8))


@dataclass
class RecallTraceWalk:
    """What a recall's graph walk did, on a traced recall that planned a chain
    of relations."""

    # One entry per depth the walk reached, in order.
    depths: list[RecallTraceWalkDepth]
    refused: RecallTraceWalkRefusals
    # Edges skipped because their far entity was already on the path.
    cycles_skipped: int  # u32
    # Steps refused because the bridge entity's spellings in the two edges'
    # evidence do not nest.
    witness_rejects: int  # u32
    # Why the walk stopped before every state took every relation; None when
    # it ran out of states to expand.
    stop: Optional[RecallTraceWalkStop]
    # Range reads, each one relation sense at one end of one entity.
    reads: int  # u32
    elapsed_us: int  # u64
    # The slowest single range read, the walk's deadline reserve.
    slowest_read_us: int  # u64
    # One entry per path on the frame, in frame order.
    paths: list[RecallTraceWalkPath]

    def to_map(self) -> dict[str, Any]:
        return {
            "depths": [depth.to_map() for depth in self.depths],
            "refused": self.refused.to_map(),
            "cycles_skipped": self.cycles_skipped,
            "witness_rejects": self.witness_rejects,
            "stop": _optional_map(self.stop),
            "reads": self.reads,
            "elapsed_us": self.elapsed_us,
            "slowest_read_us": self.slowest_read_us,
            "paths": [path.to_map() for path in self.paths],
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> RecallTraceWalk:
        _closed_map(m, *(entry.name for entry in fields(cls)))
        return cls(
            [RecallTraceWalkDepth.from_map(_as_map(d)) for d in _event_array(m["depths"])],
            RecallTraceWalkRefusals.from_map(_as_map(m["refused"])),
            _wire_uint(m["cycles_skipped"], "cycles_skipped", 32),
            _wire_uint(m["witness_rejects"], "witness_rejects", 32),
            _optional_from_map(m.get("stop"), RecallTraceWalkStop.from_map),
            _wire_uint(m["reads"], "reads", 32),
            _wire_uint(m["elapsed_us"], "elapsed_us"),
            _wire_uint(m["slowest_read_us"], "slowest_read_us"),
            [RecallTraceWalkPath.from_map(_as_map(p)) for p in _event_array(m["paths"])],
        )


@dataclass
class ExchangeMember:
    """One source turn in session apply order."""

    memory_id: int  # u128
    text: str
    created_at: CreatedAt | None
    ingested_at: int
    speaker: Optional[str]
    matched: bool
    promoted_assertion: PromotedAssertion | None = None
    # What the turn's attachments are described as, in the order they were supplied.
    attachments: list[SourceAttachment] = field(default_factory=list)

    def to_map(self) -> dict[str, Any]:
        return {
            "memory_id": self.memory_id,
            "text": self.text,
            **_present_fields(
                created_at=None if self.created_at is None else self.created_at.to_map(),
                promoted_assertion=_optional_map(self.promoted_assertion),
            ),
            "ingested_at": self.ingested_at,
            "speaker": self.speaker,
            **_attachment_fields(self.attachments),
            "matched": self.matched,
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> ExchangeMember:
        _closed_map(m, *(entry.name for entry in fields(cls)))
        return cls(
            _wire_uint(m["memory_id"], "memory_id", 128),
            _wire_str(m["text"], "text"),
            _optional_from_map(m.get("created_at"), CreatedAt.from_map),
            _wire_uint(m["ingested_at"], "ingested_at"),
            _wire_optional(m["speaker"], "speaker", _wire_str),
            _wire_bool(m["matched"]),
            _optional_from_map(m.get("promoted_assertion"), PromotedAssertion.from_map),
            _decode_attachments(m.get("attachments", [])),
        )


@dataclass
class MatchedQuestion:
    """The stored answered question that matched a recalled memory."""

    # Position among the memory's stored questions, as MEMORY_INSPECT lists them.
    ordinal: int
    source: str
    text: str
    # The bytes of the memory's text that answer the question.
    answer_range: InspectTextRange

    def to_map(self) -> dict[str, Any]:
        return {
            "ordinal": self.ordinal,
            "source": self.source,
            "text": self.text,
            "answer_range": self.answer_range.to_map(),
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> MatchedQuestion:
        _closed_map(m, "ordinal", "source", "text", "answer_range")
        return cls(
            ordinal=_wire_uint(m["ordinal"], "ordinal", 32),
            source=_wire_choice(m["source"], ("hyde", "turn")),
            text=_wire_str(m["text"], "text"),
            answer_range=InspectTextRange.from_map(_as_map(m["answer_range"])),
        )


@dataclass
class MemoryResult:
    """One memory in a recall answer: its text and ids plus the full scoring/provenance surface — similarity, confidence, salience, fused/rerank scores, edges, and optional graph enrichment."""

    memory_id: int  # u128
    text: str
    # The claims this memory evidences that helped retrieve it, each
    # attributed to its holder; at most ``MAX_HIT_CLAIMS``.
    claims: list[HitClaim]
    matched_question: Optional[MatchedQuestion]
    exchange: list[ExchangeMember]
    similarity_score: float  # f32
    confidence: float  # f32
    salience_now: float  # f32
    kind: int
    space_id: bytes  # 16-byte byte string (derived storage id)
    session_id: int
    session_ordinal: Optional[int]
    lifecycle: MemoryLifecycle
    counts: Known[MemoryRowCounts]
    pipeline: MemoryPipeline
    ingested_at: int
    edges: Optional[list[EdgeView]]
    contributing_retrievers: list[int]
    fused_score: float  # f32
    rerank_score: Optional[float]  # f32 or None
    salience_initial: float  # f32
    lsn: int
    flags: int
    consolidated_at_unix_nanos: Optional[int]
    created_at: CreatedAt | None
    edges_out_count: int
    edges_in_count: int
    graph: Optional[GraphEnrichment]
    speaker: Optional[str] = None
    promoted_assertion: PromotedAssertion | None = None
    # What the memory's attachments are described as, in the order they were
    # supplied; recall searches them with the text.
    attachments: list[SourceAttachment] = field(default_factory=list)

    def to_map(self) -> dict[str, Any]:
        return {
            "speaker": self.speaker,
            "memory_id": self.memory_id,
            "text": self.text,
            **_attachment_fields(self.attachments),
            "claims": [claim.to_map() for claim in self.claims],
            "matched_question": None
            if self.matched_question is None
            else self.matched_question.to_map(),
            "exchange": [member.to_map() for member in self.exchange],
            "similarity_score": round_f32(self.similarity_score),
            "confidence": round_f32(self.confidence),
            "salience_now": round_f32(self.salience_now),
            "kind": self.kind,
            "space_id": self.space_id,
            "session_id": self.session_id,
            "session_ordinal": self.session_ordinal,
            "lifecycle": self.lifecycle.to_map(),
            "counts": self.counts.to_map(),
            "pipeline": self.pipeline.to_map(),
            "ingested_at": self.ingested_at,
            "edges": None if self.edges is None else [e.to_map() for e in self.edges],
            "contributing_retrievers": list(self.contributing_retrievers),
            "fused_score": round_f32(self.fused_score),
            "rerank_score": None if self.rerank_score is None else round_f32(self.rerank_score),
            "salience_initial": round_f32(self.salience_initial),
            "lsn": self.lsn,
            "flags": self.flags,
            "consolidated_at_unix_nanos": self.consolidated_at_unix_nanos,
            **_present_fields(
                created_at=None if self.created_at is None else self.created_at.to_map(),
                promoted_assertion=_optional_map(self.promoted_assertion),
            ),
            "edges_out_count": self.edges_out_count,
            "edges_in_count": self.edges_in_count,
            "graph": None if self.graph is None else self.graph.to_map(),
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> MemoryResult:
        _closed_map(m, *(entry.name for entry in fields(cls)))
        return cls(
            _wire_uint(m["memory_id"], "memory_id", 128),
            _wire_str(m["text"], "text"),
            _decode_hit_claims(m["claims"]),
            None
            if m.get("matched_question") is None
            else MatchedQuestion.from_map(m["matched_question"]),
            [ExchangeMember.from_map(member) for member in m["exchange"]],
            _wire_float(m["similarity_score"], "similarity_score"),
            _wire_float(m["confidence"], "confidence"),
            _wire_float(m["salience_now"], "salience_now"),
            _wire_enum(m["kind"], MemoryKind),
            _wire_uuid(m["space_id"], "space_id"),
            _wire_uint(m["session_id"], "session_id"),
            _wire_optional(m.get("session_ordinal"), "session_ordinal", _wire_uint, 64),
            MemoryLifecycle.from_map(m["lifecycle"]),
            Known.from_map(m["counts"], MemoryRowCounts.from_map),
            MemoryPipeline.from_map(m["pipeline"]),
            _wire_uint(m["ingested_at"], "ingested_at"),
            None if m["edges"] is None else [EdgeView.from_map(e) for e in m["edges"]],
            [RetrieverName.decode(r) for r in m["contributing_retrievers"]],
            _wire_float(m["fused_score"], "fused_score"),
            _wire_optional(m["rerank_score"], "rerank_score", _wire_float),
            _wire_float(m["salience_initial"], "salience_initial"),
            _wire_uint(m["lsn"], "lsn", 64),
            _wire_uint(m["flags"], "flags", 32),
            _wire_optional(
                m["consolidated_at_unix_nanos"], "consolidated_at_unix_nanos", _wire_uint, 64
            ),
            _optional_from_map(m.get("created_at"), CreatedAt.from_map),
            _wire_uint(m["edges_out_count"], "edges_out_count", 32),
            _wire_uint(m["edges_in_count"], "edges_in_count", 32),
            None if m["graph"] is None else GraphEnrichment.from_map(m["graph"]),
            _wire_optional(m["speaker"], "speaker", _wire_str),
            _optional_from_map(m.get("promoted_assertion"), PromotedAssertion.from_map),
            _decode_attachments(m.get("attachments", [])),
        )


@dataclass
class RecallResponseFrame:
    """RECALL_RESP (``0x00A1``), one streamed frame.

    The frame carries two channels, and the difference between them is the
    whole of the answer model: ``claims`` is the **answer** — the value the
    cell index returned — and ``memories`` is the **evidence** for it. A
    ``PASSAGES`` answer has no claim and the memories are the answer; a
    ``SINGULAR`` answer is one claim plus the memories that evidence it, which
    may be several.

    ``shape``, ``shape_disposition``, ``empty_reason``, ``emptied_by_state``
    and ``cell`` are decided by a cell-index lookup before retrieval runs, so
    every frame of one RECALL carries them identically.
    """

    # The shape of this answer (an ``AnswerShapeWire`` discriminant).
    # ``PASSAGES`` when absent from the wire.
    shape: int = AnswerShapeWire.PASSAGES
    # Whether the shape was asked for, and whether the truth state displaced
    # what was asked for (a ``ShapeDispositionWire`` discriminant). A frame
    # that says nothing about how its shape was reached declared nothing,
    # which is the only reading that does not credit the engine with an
    # inference it is forbidden to make.
    shape_disposition: int = ShapeDispositionWire.NOT_DECLARED
    # Which of ``EMPTY``'s three reasons applies (an ``EmptyReasonWire``
    # discriminant). Present iff ``shape`` is ``AnswerShapeWire.EMPTY``.
    empty_reason: Optional[int] = None
    # The state that emptied the cell (a ``ClaimStateWire`` discriminant).
    # Present iff ``empty_reason`` is ``EmptyReasonWire.NO_CURRENT_CLAIM``:
    # the other two name no state, because no claim was ever there and because
    # time eligibility is not a state.
    #
    # Never ``CONTESTED``. A contested cell presents to the cell index as
    # exactly "the cell exists and nothing is current", which is ``EMPTY``'s
    # own condition; the contest index is what separates them, and when the
    # two disagree the contest index wins — so a contested cell answers
    # ``CONTESTED`` and never ``EMPTY``.
    emptied_by_state: Optional[int] = None
    # The cell this answer was resolved over, echoed as the engine resolved
    # it. None when the caller declared no cell, which is also the only case
    # in which no claim shape was reachable.
    cell: Optional[ResolvedCell] = None
    # The claims the resolution returned: exactly one for ``SINGULAR``, one
    # page of the complete current set for ``SET``, every contesting claim for
    # ``CONTESTED``, and empty for every other shape.
    #
    # Read from the cell index, so this list is NOT subject to the per-memory
    # graph-enrichment caps and NOT filtered to current rows: a ``CONTESTED``
    # cell has no current row and every claim in it must still be reported.
    claims: list[ClaimView] = field(default_factory=list)
    # Keyset cursor for the next page of a ``SET``'s claims. Empty when this
    # page is the last — and a ``SET`` is complete, so an empty cursor means
    # the caller has the whole cell. An opaque byte sequence, carried as a
    # CBOR array of integers exactly as the server encodes it.
    claims_next_cursor: list[int] = field(default_factory=list)
    # Whether every memory the answer's claims cite is present in
    # ``memories``.
    #
    # False when a filter, ``exclude``, the token budget, the diversity penalty
    # or a declining lane removed a row the cell cites — "this is true and I could
    # not show you why". The shape never moves because of it. For ``PASSAGES``
    # the candidate set is itself the evidence, so any drop makes it false;
    # for ``SCALAR`` the count runs over the complete filter set, so it is
    # true; for ``EMPTY`` there is no claim and so nothing that could be
    # missing. A frame that does not carry it asserts nothing, which reads as
    # False.
    evidence_complete: bool = False
    # Whether a ``PASSAGES`` answer found anything that answers the cue (a
    # ``RecallRelevanceWire`` discriminant); ``UNJUDGED`` for every other
    # shape and when absent from the wire.
    relevance: int = RecallRelevanceWire.UNJUDGED
    # Whether the entities the cue names hold the facts that answer it. Absent
    # when the recall did not check: a cell, event or scalar answer, or a cue
    # that names no known entity; omitted from the CBOR map then.
    premise: Optional[PremiseWire] = None
    # The memories that evidence the answer. For ``PASSAGES`` these are the
    # answer; for every claim shape they are its provenance.
    memories: list[MemoryResult] = field(default_factory=list)
    # The set for each holder under the spans the cue binds. Omitted when empty.
    sets: list[SetView] = field(default_factory=list)
    # Discovery paths or one complete checked path, at most ``MAX_PATHS``.
    # Discovery lists complete paths before partial ones, each group by
    # descending score. Omitted from the CBOR map when empty.
    paths: list[PathView] = field(default_factory=list)
    is_final: bool = False
    cumulative_count: int = 0
    estimated_remaining: Optional[int] = None
    # Per-stage read-pipeline trace, present only on the final frame and only
    # when the request set ``trace = True``; omitted from the CBOR map otherwise.
    trace: Optional[RecallTrace] = None
    event_result: Optional[EventResult] = None
    # The space's settled watermark when the read started: every write at or
    # below this LSN is fully visible to this read (meaning, links, facts). A
    # memory matched by text can be newer.
    settled_through_lsn: int = 0
    # The space's newest accepted write when the read started.
    accepted_write_lsn: int = 0
    # The part of the read pipeline this answer was read without, a
    # ``RecallDegradedWire`` discriminant. ``None`` (omitted from the CBOR map)
    # when the recall ran whole.
    degraded: Optional[int] = None
    # An opt-in checked relationship answer from the final frame.
    checked_answer: Optional[CheckedAnswer] = None

    def is_explicitly_empty(self) -> bool:
        """Whether this answer is the explicit "nothing" a cell-index read
        produces, as opposed to a ``PASSAGES`` answer that happens to carry no
        memories. The two are different answers: only the first says the
        engine looked at a cell and found no current claim, a distinction a
        top-K response structurally cannot carry."""
        return self.shape == AnswerShapeWire.EMPTY

    def contesting_claims(self) -> list[ClaimView]:
        """The claims disputing a contested cell. Empty for every other shape,
        including a ``SET`` that happens to carry several claims."""
        return self.claims if self.shape == AnswerShapeWire.CONTESTED else []

    def to_map(self) -> dict[str, Any]:
        m: dict[str, Any] = {
            "shape": self.shape,
            "shape_disposition": self.shape_disposition,
        }
        if self.empty_reason is not None:
            m["empty_reason"] = self.empty_reason
        if self.emptied_by_state is not None:
            m["emptied_by_state"] = self.emptied_by_state
        if self.cell is not None:
            m["cell"] = self.cell.to_map()
        m["claims"] = [c.to_map() for c in self.claims]
        m["claims_next_cursor"] = list(self.claims_next_cursor)
        m["evidence_complete"] = self.evidence_complete
        m["relevance"] = self.relevance
        if self.premise is not None:
            m["premise"] = self.premise.to_map()
        m["memories"] = [r.to_map() for r in self.memories]
        if self.sets:
            m["sets"] = [set_view.to_map() for set_view in self.sets]
        if self.paths:
            m["paths"] = [path.to_map() for path in self.paths]
        m["is_final"] = self.is_final
        m["cumulative_count"] = self.cumulative_count
        m["estimated_remaining"] = self.estimated_remaining
        if self.trace is not None:
            m["trace"] = self.trace.to_map()
        if self.event_result is not None:
            m["event_result"] = _encode_event_result(self.event_result)
        if self.checked_answer is not None:
            _require_checked_final(self.is_final, self.event_result)
            m["checked_answer"] = _encode_checked_answer(self.checked_answer)
        m["settled_through_lsn"] = self.settled_through_lsn
        m["accepted_write_lsn"] = self.accepted_write_lsn
        if self.degraded is not None:
            m["degraded"] = self.degraded
        return m

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> RecallResponseFrame:
        _closed_map(
            m,
            "shape",
            "shape_disposition",
            "empty_reason",
            "emptied_by_state",
            "cell",
            "claims",
            "claims_next_cursor",
            "evidence_complete",
            "relevance",
            "premise",
            "memories",
            "sets",
            "paths",
            "is_final",
            "cumulative_count",
            "estimated_remaining",
            "trace",
            "event_result",
            "checked_answer",
            "settled_through_lsn",
            "accepted_write_lsn",
            "degraded",
        )
        cell = m.get("cell")
        degraded = m.get("degraded")
        trace = m.get("trace")
        is_final = _wire_bool(m["is_final"], "is_final")
        event_result = _optional_from_map(m.get("event_result"), _decode_event_result)
        checked_answer = _optional_from_map(m.get("checked_answer"), _decode_checked_answer)
        if checked_answer is not None:
            _require_checked_final(is_final, event_result)
        return cls(
            _wire_enum(m["shape"], AnswerShapeWire),
            _wire_enum(m["shape_disposition"], ShapeDispositionWire),
            None
            if m.get("empty_reason") is None
            else _wire_enum(m["empty_reason"], EmptyReasonWire),
            None
            if m.get("emptied_by_state") is None
            else _wire_enum(m["emptied_by_state"], ClaimStateWire),
            None if cell is None else ResolvedCell.from_map(cell),
            [ClaimView.from_map(c) for c in m["claims"]],
            list(_wire_bytes(m["claims_next_cursor"], "claims_next_cursor")),
            _wire_bool(m["evidence_complete"]),
            _wire_enum(m.get("relevance", RecallRelevanceWire.UNJUDGED), RecallRelevanceWire),
            _optional_from_map(m.get("premise"), PremiseWire.from_map),
            [MemoryResult.from_map(r) for r in m["memories"]],
            [SetView.from_map(_as_map(row)) for row in _event_array(m.get("sets", []))],
            _decode_paths(m.get("paths", [])),
            is_final,
            _wire_uint(m["cumulative_count"], "cumulative_count", 32),
            _wire_optional(m["estimated_remaining"], "estimated_remaining", _wire_uint, 32),
            None if trace is None else RecallTrace.from_map(trace),
            event_result,
            _wire_uint(m.get("settled_through_lsn", 0), "settled_through_lsn"),
            _wire_uint(m.get("accepted_write_lsn", 0), "accepted_write_lsn"),
            None if degraded is None else _wire_enum(degraded, RecallDegradedWire),
            checked_answer=checked_answer,
        )


# ===========================================================================
# RECALL trace (opt-in per-stage read-pipeline observability).
# ===========================================================================


class RecallTraceCoverage:
    """Resident coverage proved for a space read, as its wire integer."""

    EMPTY = 0
    COVERED = 1
    BEHIND = 2
    DIVERGED = 3
    UNAVAILABLE = 255


class RecallTraceReadStrategy:
    """The search used to read a space, as its wire integer."""

    RESCORE = 0
    CODES_THEN_RESCORE = 1
    RESIDENT_HNSW = 2
    SHARED_HNSW = 3
    MIXED = 4
    DISK_IVF = 5


@dataclass
class RecallTraceSpaceTip:
    """Published counts in the space's active vector segment."""

    frames: int  # u64
    rows: int  # u64

    def to_map(self) -> dict[str, Any]:
        return {"frames": self.frames, "rows": self.rows}

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> RecallTraceSpaceTip:
        return cls(_wire_uint(m["frames"], "frames", 64), _wire_uint(m["rows"], "rows", 64))


class RecallTraceVectorPath:
    """The access path a planned space read chose, as its wire integer."""

    # Every row is scored exactly: the estimate fits the share, or no cost is
    # measured yet.
    EXACT = 0
    # The approximate index is probed and every candidate re-scored exactly.
    ANN = 1
    # The estimate does not fit its share and no index is ready: rows are
    # scored exactly until the share ends.
    EXACT_BOUNDED = 2
    # The disk IVF index is probed at its calibrated depth, with exact reranking.
    IVF = 3


class RecallTraceVectorRegime:
    """Which rows feed a planned space read and how its filter is applied, as
    its wire integer."""

    # The read admits every row of the path.
    UNFILTERED = 0
    # An exact scan whose filter drops excluded rows.
    SCAN_FILTERED = 1
    # Only the counted matches are read and scored exactly.
    OVER_MATCHES = 2
    # The index probes only lists holding admitted rows and scores admitted keys.
    MATCH_AWARE = 3
    # The index probe is deepened by the filter's inverse selectivity and its
    # re-read is post-filtered.
    DEEPENED = 4


@dataclass
class RecallTraceVectorPlan:
    """The access path the plan chose for one space read before it ran."""

    path: int  # RecallTraceVectorPath discriminant
    # Which rows feed the path and how the read's filter is applied.
    regime: int  # RecallTraceVectorRegime discriminant
    # Probe beam of an ``ANN`` path; absent on an exact or ``IVF`` path.
    ef: Optional[int]  # u32
    # Committed memory rows the plan counted: the counted matches for an
    # ``OVER_MATCHES`` or ``MATCH_AWARE`` regime, else the space's rows. A
    # transaction's own pending writes are scored beside them and not
    # counted. Absent with no row count.
    rows: Optional[int]  # u64
    # Planned cost: the whole exact scan for ``EXACT`` and ``EXACT_BOUNDED``,
    # one probe plus its re-scores for ``ANN``; absent while unmeasured.
    estimate_micros: Optional[int]  # u64
    # Part of the remaining time the read may spend; absent when it runs to
    # the request deadline.
    share_micros: Optional[int]  # u64
    # The plan asked for the approximate index to be built for later reads.
    index_wanted: bool

    def to_map(self) -> dict[str, Any]:
        return {
            "path": _wire_enum(self.path, RecallTraceVectorPath),
            "regime": _wire_enum(self.regime, RecallTraceVectorRegime),
            "ef": _wire_optional(self.ef, "ef", _wire_uint, 32),
            "rows": _wire_optional(self.rows, "rows", _wire_uint, 64),
            "estimate_micros": _wire_optional(
                self.estimate_micros, "estimate_micros", _wire_uint, 64
            ),
            "share_micros": _wire_optional(self.share_micros, "share_micros", _wire_uint, 64),
            "index_wanted": _wire_bool(self.index_wanted, "index_wanted"),
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> RecallTraceVectorPlan:
        return cls(
            _wire_enum(m["path"], RecallTraceVectorPath),
            _wire_enum(m["regime"], RecallTraceVectorRegime),
            _wire_optional(m.get("ef"), "ef", _wire_uint, 32),
            _wire_optional(m.get("rows"), "rows", _wire_uint, 64),
            _wire_optional(m.get("estimate_micros"), "estimate_micros", _wire_uint, 64),
            _wire_optional(m.get("share_micros"), "share_micros", _wire_uint, 64),
            _wire_bool(m["index_wanted"], "index_wanted"),
        )


class RecallTraceIvfCacheTemperature:
    """The mix of decoded chunk cache lookups for one IVF probe."""

    UNOBSERVED = 0
    COLD = 1
    MIXED = 2
    WARM = 3


@dataclass
class RecallTraceDiskIvf:
    """Work performed by the disk IVF probe before returning candidates."""

    # Number of lists selected by the plan.
    planned_lists: int  # u64
    # Lists processed, including lists served from cache.
    lists_read: int  # u64
    # Sealed chunks opened successfully.
    chunks_opened: int  # u64
    # Chunks skipped because their key domain was erased.
    chunks_erased: int  # u64
    # Codes scored from published chunks and resident tails.
    codes_scored: int  # u64
    # Full vector rows opened and scored exactly.
    rows_opened: int  # u64
    # Full rows read for reranking, before admission and pruning.
    rows_reranked: int  # u64
    # Chunk and vector extent bytes returned by I/O.
    bytes_read: int  # u64
    # Decoded chunk cache hits at probe preparation.
    cache_hits: int  # u64
    # Observed mix of chunk cache hits and misses.
    cache_temperature: int  # RecallTraceIvfCacheTemperature discriminant
    # Time waiting for the probe I/O rounds.
    io_wait_us: int  # u64
    # Worker handoff and wake time for the list and rerank steps.
    hop_us: int  # u64
    # Whether the planned rounds finished and covered the backlog.
    complete: bool

    def to_map(self) -> dict[str, Any]:
        return {
            "planned_lists": _wire_uint(self.planned_lists, "planned_lists", 64),
            "lists_read": _wire_uint(self.lists_read, "lists_read", 64),
            "chunks_opened": _wire_uint(self.chunks_opened, "chunks_opened", 64),
            "chunks_erased": _wire_uint(self.chunks_erased, "chunks_erased", 64),
            "codes_scored": _wire_uint(self.codes_scored, "codes_scored", 64),
            "rows_opened": _wire_uint(self.rows_opened, "rows_opened", 64),
            "rows_reranked": _wire_uint(self.rows_reranked, "rows_reranked", 64),
            "bytes_read": _wire_uint(self.bytes_read, "bytes_read", 64),
            "cache_hits": _wire_uint(self.cache_hits, "cache_hits", 64),
            "cache_temperature": _wire_enum(self.cache_temperature, RecallTraceIvfCacheTemperature),
            "io_wait_us": _wire_uint(self.io_wait_us, "io_wait_us", 64),
            "hop_us": _wire_uint(self.hop_us, "hop_us", 64),
            "complete": _wire_bool(self.complete, "complete"),
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> RecallTraceDiskIvf:
        return cls(
            _wire_uint(m["planned_lists"], "planned_lists", 64),
            _wire_uint(m["lists_read"], "lists_read", 64),
            _wire_uint(m["chunks_opened"], "chunks_opened", 64),
            _wire_uint(m["chunks_erased"], "chunks_erased", 64),
            _wire_uint(m["codes_scored"], "codes_scored", 64),
            _wire_uint(m["rows_opened"], "rows_opened", 64),
            _wire_uint(m["rows_reranked"], "rows_reranked", 64),
            _wire_uint(m["bytes_read"], "bytes_read", 64),
            _wire_uint(m["cache_hits"], "cache_hits", 64),
            _wire_enum(m["cache_temperature"], RecallTraceIvfCacheTemperature),
            _wire_uint(m["io_wait_us"], "io_wait_us", 64),
            _wire_uint(m["hop_us"], "hop_us", 64),
            _wire_bool(m["complete"], "complete"),
        )


def _validate_disk_ivf_work(strategy: int, has_work: bool) -> None:
    if (strategy == RecallTraceReadStrategy.DISK_IVF) != has_work:
        raise ValueError("disk_ivf work must accompany exactly the disk IVF read strategy")


@dataclass
class RecallTraceSpaceRead:
    """What one space's semantic read did during RECALL."""

    space: bytes  # 16-byte id
    # Published counts when the space read began; absent if unavailable.
    tip: Optional[RecallTraceSpaceTip]
    coverage: int  # RecallTraceCoverage discriminant
    strategy: int  # RecallTraceReadStrategy discriminant
    # Frame-scan counters are absent for graph walks without a scan report.
    frames_opened: Optional[int]  # u64
    # Rows the read took from the space: every row an exact scan visited, or
    # every candidate an index probe re-read. Absent without a scan report.
    rows_visited: Optional[int]  # u64
    rows_scored: Optional[int]  # u64
    rows_dropped_dead: Optional[int]  # u64
    hits: int  # u64; includes repeated retrieval passes
    # Shared graph walks charge every participating space; do not sum them.
    latency_micros: int  # u64
    # The access path the plan chose for this read before it ran, beside what
    # ``strategy``, ``coverage`` and the counters report it carried out.
    # Absent when the read was not planned from the space's statistics.
    planned: Optional[RecallTraceVectorPlan]
    # Measured work of an executed disk IVF probe.
    disk_ivf: Optional[RecallTraceDiskIvf] = None

    def to_map(self) -> dict[str, Any]:
        strategy = _wire_enum(self.strategy, RecallTraceReadStrategy)
        _validate_disk_ivf_work(strategy, self.disk_ivf is not None)
        value = {
            "space": self.space,
            "tip": None if self.tip is None else self.tip.to_map(),
            "coverage": self.coverage,
            "strategy": strategy,
            "frames_opened": self.frames_opened,
            "rows_visited": _wire_optional(self.rows_visited, "rows_visited", _wire_uint, 64),
            "rows_scored": self.rows_scored,
            "rows_dropped_dead": self.rows_dropped_dead,
            "hits": self.hits,
            "latency_micros": self.latency_micros,
            "planned": None if self.planned is None else self.planned.to_map(),
        }
        if self.disk_ivf is not None:
            value["disk_ivf"] = self.disk_ivf.to_map()
        return value

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> RecallTraceSpaceRead:
        tip = m.get("tip")
        planned = m.get("planned")
        strategy = _wire_enum(m["strategy"], RecallTraceReadStrategy)
        work = m.get("disk_ivf")
        _validate_disk_ivf_work(strategy, work is not None)
        return cls(
            _wire_uuid(m["space"], "space"),
            None if tip is None else RecallTraceSpaceTip.from_map(tip),
            _wire_enum(m["coverage"], RecallTraceCoverage),
            strategy,
            _wire_optional(m.get("frames_opened"), "frames_opened", _wire_uint, 64),
            _wire_optional(m.get("rows_visited"), "rows_visited", _wire_uint, 64),
            _wire_optional(m.get("rows_scored"), "rows_scored", _wire_uint, 64),
            _wire_optional(m.get("rows_dropped_dead"), "rows_dropped_dead", _wire_uint, 64),
            _wire_uint(m["hits"], "hits", 64),
            _wire_uint(m["latency_micros"], "latency_micros", 64),
            None if planned is None else RecallTraceVectorPlan.from_map(planned),
            None if work is None else RecallTraceDiskIvf.from_map(_as_map(work)),
        )


class RecallTraceRetrieverStatus:
    """Terminal status of one retriever lane in a RECALL trace, as its on-wire integer discriminant."""

    SUCCESS = 0
    SKIPPED = 1
    TIMEOUT = 2
    FAILURE = 3


@dataclass
class RecallTraceRetriever:
    """What one retriever lane did during a traced RECALL: its name (a ``RetrieverName`` int), terminal status, a status detail string, latency (ms), and candidate count."""

    name: int
    # The lane this entry reports. Several statement lanes share the
    # ``Statement`` name; the lane tells them apart (``hype`` for answered
    # questions).
    lane: RecallTraceLane
    status: int
    status_detail: str
    latency_ms: float  # f64
    candidate_count: int
    # Only populated in full-detail mode (``trace = True``): the raw
    # candidates this lane contributed before fusion, in the lane's own
    # rank order. Empty when the connected server predates this field.
    candidates: list[RecallTraceCandidate] = field(default_factory=list)

    def to_map(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "lane": self.lane,
            "status": self.status,
            "status_detail": self.status_detail,
            "latency_ms": mark_f64(self.latency_ms),
            "candidate_count": self.candidate_count,
            "candidates": [c.to_map() for c in self.candidates],
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> RecallTraceRetriever:
        return cls(
            _wire_enum(m["name"], RetrieverName),
            _decode_recall_trace_lane(m["lane"]),
            _wire_enum(m["status"], RecallTraceRetrieverStatus),
            _wire_str(m["status_detail"], "status_detail"),
            _wire_float(m["latency_ms"], "latency_ms"),
            _wire_uint(m["candidate_count"], "candidate_count", 32),
            [RecallTraceCandidate.from_map(c) for c in m.get("candidates", [])],
        )


@dataclass
class RecallTraceCandidate:
    """One retriever-lane candidate surfaced in full-detail trace mode. The
    graph lane surfaces typed items (entities / relations), so ``item_id`` is
    interpreted against ``kind`` (a ``RankedItemKindWire`` discriminant).
    ``text`` is a human-readable label (memory text, entity name, or a rendered
    statement/relation), truncated server-side; ``score`` is the lane's raw score."""

    item_id: int  # u128 — memory / statement / entity / relation id, per kind
    kind: int  # RankedItemKindWire: 0 memory · 1 statement · 2 entity · 3 relation
    text: str
    score: float  # f32

    def to_map(self) -> dict[str, Any]:
        return {
            "item_id": self.item_id,
            "kind": self.kind,
            "text": self.text,
            "score": round_f32(self.score),
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> RecallTraceCandidate:
        return cls(
            _wire_uint(m["item_id"], "item_id", 128),
            _wire_enum(m["kind"], RankedItemKindWire),
            _wire_str(m["text"], "text"),
            _wire_float(m["score"], "score"),
        )


class RankedItemKindWire:
    """Which id-space a ``RecallTraceDroppedId.id`` belongs to, as its
    on-wire integer discriminant. Mirrors the pipeline-internal
    ``RankedItemId``: unlike the type/temporal/confidence/tombstone filter
    steps (which only ever drop ``Memory`` items), supersession, as-of, and
    the final limit truncation can drop ``Statement`` and ``Relation``
    items too, so those three steps tag each dropped id with its kind."""

    MEMORY = 0
    STATEMENT = 1
    ENTITY = 2
    RELATION = 3


@dataclass
class RecallTraceDroppedId:
    """One id a filter-chain step dropped, tagged with which id-space
    (``RankedItemKindWire``) it came from. Used for ``dropped_by_supersession``
    / ``dropped_by_as_of`` / ``dropped_by_limit``, the three filter-chain
    steps that can drop non-``Memory`` items."""

    kind: int  # RankedItemKindWire
    id: int  # u128

    def to_map(self) -> dict[str, Any]:
        return {"kind": self.kind, "id": self.id}

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> RecallTraceDroppedId:
        return cls(_wire_enum(m["kind"], RankedItemKindWire), _wire_uint(m["id"], "id", 128))


@dataclass
class RecallTraceFilterChain:
    """Survivor counts after each step of the RECALL filter chain. ``before``
    counts every fused candidate; each one is either returned or named in
    exactly one ``dropped_by_*`` list (each list holds at most 64 ids; the
    counts are exact)."""

    before: int
    # Candidates whose salience at the read time reaches the recall's
    # ``salience_floor``.
    after_salience: int
    after_type: int
    after_temporal: int
    after_confidence: int
    after_tombstone: int
    after_supersession: int
    after_as_of: int
    # Candidates left once every ``Consolidated`` memory whose sources all rank
    # ahead of it is withheld.
    after_summary: int
    after_limit: int
    # Only populated in full-detail mode: the memories under the recall's
    # salience floor (empty = nothing dropped here).
    dropped_by_salience: list[RecallTraceDroppedId] = field(default_factory=list)
    # Only populated in full-detail mode (``trace = True``): which memory
    # ids were removed by this specific filter step (empty = nothing
    # dropped here, or the connected server predates this field). These
    # four steps only ever drop ``Memory`` items in practice, so they stay
    # plain id lists.
    dropped_by_type: list[int] = field(default_factory=list)
    dropped_by_temporal: list[int] = field(default_factory=list)
    dropped_by_confidence: list[int] = field(default_factory=list)
    dropped_by_tombstone: list[int] = field(default_factory=list)
    # Only populated in full-detail mode: kind-tagged ids removed by
    # supersession / as-of / the final limit truncation, since these three
    # steps can drop ``Statement`` and ``Relation`` items, not just
    # ``Memory`` ones (empty = nothing dropped here).
    dropped_by_supersession: list[RecallTraceDroppedId] = field(default_factory=list)
    dropped_by_as_of: list[RecallTraceDroppedId] = field(default_factory=list)
    # Only populated in full-detail mode: the ``Consolidated`` memories withheld
    # because every source they derive from ranks ahead of them.
    dropped_by_summary: list[RecallTraceDroppedId] = field(default_factory=list)
    dropped_by_limit: list[RecallTraceDroppedId] = field(default_factory=list)

    def to_map(self) -> dict[str, Any]:
        return {
            "before": self.before,
            "after_salience": self.after_salience,
            "after_type": self.after_type,
            "after_temporal": self.after_temporal,
            "after_confidence": self.after_confidence,
            "after_tombstone": self.after_tombstone,
            "after_supersession": self.after_supersession,
            "after_as_of": self.after_as_of,
            "after_summary": self.after_summary,
            "after_limit": self.after_limit,
            "dropped_by_salience": [d.to_map() for d in self.dropped_by_salience],
            "dropped_by_type": list(self.dropped_by_type),
            "dropped_by_temporal": list(self.dropped_by_temporal),
            "dropped_by_confidence": list(self.dropped_by_confidence),
            "dropped_by_tombstone": list(self.dropped_by_tombstone),
            "dropped_by_supersession": [d.to_map() for d in self.dropped_by_supersession],
            "dropped_by_as_of": [d.to_map() for d in self.dropped_by_as_of],
            "dropped_by_summary": [d.to_map() for d in self.dropped_by_summary],
            "dropped_by_limit": [d.to_map() for d in self.dropped_by_limit],
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> RecallTraceFilterChain:
        return cls(
            _wire_uint(m["before"], "before", 32),
            _wire_uint(m["after_salience"], "after_salience", 32),
            _wire_uint(m["after_type"], "after_type", 32),
            _wire_uint(m["after_temporal"], "after_temporal", 32),
            _wire_uint(m["after_confidence"], "after_confidence", 32),
            _wire_uint(m["after_tombstone"], "after_tombstone", 32),
            _wire_uint(m["after_supersession"], "after_supersession", 32),
            _wire_uint(m["after_as_of"], "after_as_of", 32),
            _wire_uint(m["after_summary"], "after_summary", 32),
            _wire_uint(m["after_limit"], "after_limit", 32),
            [RecallTraceDroppedId.from_map(d) for d in m["dropped_by_salience"]],
            _wire_list(m.get("dropped_by_type", []), "dropped_by_type", _wire_uint, 128),
            _wire_list(m.get("dropped_by_temporal", []), "dropped_by_temporal", _wire_uint, 128),
            _wire_list(
                m.get("dropped_by_confidence", []), "dropped_by_confidence", _wire_uint, 128
            ),
            _wire_list(m.get("dropped_by_tombstone", []), "dropped_by_tombstone", _wire_uint, 128),
            [RecallTraceDroppedId.from_map(d) for d in m.get("dropped_by_supersession", [])],
            [RecallTraceDroppedId.from_map(d) for d in m.get("dropped_by_as_of", [])],
            [RecallTraceDroppedId.from_map(d) for d in m["dropped_by_summary"]],
            [RecallTraceDroppedId.from_map(d) for d in m.get("dropped_by_limit", [])],
        )


@dataclass
class RecallTraceRerank:
    """Reordering outcome for one RECALL trace, covering the whole post-fusion region: recency boost, then cross-encoder rerank, then diversity/MMR. Carried on every traced recall, so its presence is not evidence that the cross-encoder ran. ``applied``, ``candidates`` and ``latency_ms`` describe the cross-encoder stage alone."""

    # The cross-encoder's own verdict, and nothing wider. ``False`` does not
    # distinguish a cross-encoder that is not loaded from one that scored the
    # candidates and reordered nothing; ``GET /v1/capabilities`` reports
    # ``rerank: bool`` for that.
    applied: bool
    candidates: int
    latency_ms: float  # f64
    # Full-detail mode only: the item order entering the post-fusion region,
    # and the order leaving it. Their difference is the combined effect of
    # recency boost, cross-encoder rerank and diversity/MMR, not the
    # cross-encoder's alone. Both empty unless the request asked for full
    # trace detail.
    before_order: list[int] = field(default_factory=list)
    after_order: list[int] = field(default_factory=list)

    def to_map(self) -> dict[str, Any]:
        return {
            "applied": self.applied,
            "candidates": self.candidates,
            "latency_ms": mark_f64(self.latency_ms),
            "before_order": list(self.before_order),
            "after_order": list(self.after_order),
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> RecallTraceRerank:
        return cls(
            _wire_bool(m["applied"], "applied"),
            _wire_uint(m["candidates"], "candidates", 32),
            _wire_float(m["latency_ms"], "latency_ms"),
            _wire_list(m.get("before_order", []), "before_order", _wire_uint, 128),
            _wire_list(m.get("after_order", []), "after_order", _wire_uint, 128),
        )


@dataclass
class RecallTraceFusionItem:
    """One fused item's RRF score plus the per-lane component scores that contributed to it."""

    memory_id: int  # u128
    rrf_score: float  # f32
    lane_scores: list[tuple[int, float]]  # (RetrieverName, f32) pairs

    def to_map(self) -> dict[str, Any]:
        return {
            "memory_id": self.memory_id,
            "rrf_score": round_f32(self.rrf_score),
            "lane_scores": [[name, round_f32(score)] for name, score in self.lane_scores],
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> RecallTraceFusionItem:
        return cls(
            _wire_uint(m["memory_id"], "memory_id", 128),
            _wire_float(m["rrf_score"], "rrf_score"),
            [(pair[0], pair[1]) for pair in m["lane_scores"]],
        )


@dataclass
class RecallTraceFusion:
    """Full-detail mode only: per-fused-item score breakdown by contributing lane, surfaced on a ``RecallTrace`` when the request opted into tracing."""

    items: list[RecallTraceFusionItem]

    def to_map(self) -> dict[str, Any]:
        return {"items": [i.to_map() for i in self.items]}

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> RecallTraceFusion:
        return cls([RecallTraceFusionItem.from_map(i) for i in m["items"]])


@dataclass
class RecallTraceEmbed:
    """The cache-only query vector lookup in a traced RECALL."""

    cue_latency_ms: float  # Zero for RECALL.
    query_latency_ms: float  # Wall-time of the local cache lookup.
    # False for RECALL.
    query_reused_cue: bool
    # False for RECALL and omitted from its trace.
    query_hedge_fired: bool = False
    # False for RECALL and omitted from its trace.
    query_hedge_won: bool = False
    # Whether no eligible cached query vector was available for the cue.
    # Absent from the wire when false.
    semantic_unavailable: bool = False

    def to_map(self) -> dict[str, Any]:
        m: dict[str, Any] = {
            "cue_latency_ms": mark_f64(self.cue_latency_ms),
            "query_latency_ms": mark_f64(self.query_latency_ms),
            "query_reused_cue": self.query_reused_cue,
        }
        if self.query_hedge_fired:
            m["query_hedge_fired"] = True
        if self.query_hedge_won:
            m["query_hedge_won"] = True
        if self.semantic_unavailable:
            m["semantic_unavailable"] = True
        return m

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> RecallTraceEmbed:
        return cls(
            _wire_float(m["cue_latency_ms"], "cue_latency_ms"),
            _wire_float(m["query_latency_ms"], "query_latency_ms"),
            _wire_bool(m["query_reused_cue"], "query_reused_cue"),
            _wire_bool(m.get("query_hedge_fired", False), "query_hedge_fired"),
            _wire_bool(m.get("query_hedge_won", False), "query_hedge_won"),
            _wire_bool(m.get("semantic_unavailable", False), "semantic_unavailable"),
        )


@dataclass
class RecallTraceAssembly:
    """What happened between the post-fusion order and the rows handed to
    resolution: the graph-only admissions, the statement projection, and the
    candidates the projector removed. An empty list means the stage moved and
    removed nothing."""

    # Candidates the cue-relevance guard moved behind every surviving row.
    graph_only: list[int]  # list of u128
    # Rows reached through a statement hit rather than a memory lane. The
    # memory takes the statement's fused rank, so it can be returned ahead of
    # memories the lanes ranked higher, or returned without appearing in
    # ``RecallTraceRerank.after_order`` at all.
    statement_sourced: list[RecallTraceStatementSource]
    # Candidates the projector removed, and what removed each one. Removals
    # the filter chain made are reported in ``RecallTraceResolution.gaps``
    # instead, so the two never double-report a row.
    projector_dropped: list[RecallTraceProjectorDrop]
    # The order resolution received.
    order_into_resolution: list[int]  # list of u128

    def to_map(self) -> dict[str, Any]:
        return {
            "graph_only": list(self.graph_only),
            "statement_sourced": [s.to_map() for s in self.statement_sourced],
            "projector_dropped": [d.to_map() for d in self.projector_dropped],
            "order_into_resolution": list(self.order_into_resolution),
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> RecallTraceAssembly:
        return cls(
            _wire_list(m["graph_only"], "graph_only", _wire_uint, 128),
            [RecallTraceStatementSource.from_map(s) for s in m["statement_sourced"]],
            [RecallTraceProjectorDrop.from_map(d) for d in m["projector_dropped"]],
            _wire_list(m["order_into_resolution"], "order_into_resolution", _wire_uint, 128),
        )


@dataclass
class RecallTraceStatementSource:
    """One row a statement hit surfaced, and the statement that surfaced it."""

    memory_id: int  # u128
    statement_id: bytes  # 16-byte byte string
    # Zero-based position in the fused order the projector walked.
    fused_rank: int
    fused_score: float  # f32

    def to_map(self) -> dict[str, Any]:
        return {
            "memory_id": self.memory_id,
            "statement_id": self.statement_id,
            "fused_rank": self.fused_rank,
            "fused_score": round_f32(self.fused_score),
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> RecallTraceStatementSource:
        return cls(
            _wire_uint(m["memory_id"], "memory_id", 128),
            _wire_uuid(m["statement_id"], "statement_id"),
            _wire_uint(m["fused_rank"], "fused_rank", 32),
            _wire_float(m["fused_score"], "fused_score"),
        )


class RecallTraceProjectorDropCause:
    """Why the projector removed a candidate, as its on-wire integer
    discriminant."""

    # An entity or relation hit, which carries no memory to answer with.
    NOT_MEMORY_BACKED = 0
    # A statement hit whose evidence chain names no memory.
    STATEMENT_HAS_NO_EVIDENCE_MEMORY = 1
    # The memory was already reached at a higher rank.
    DUPLICATE_MEMORY = 2
    MEMORY_ROW_MISSING = 3
    MEMORY_TOMBSTONED = 4
    # The row's owner scope is outside the caller's namespace or space.
    OUT_OF_CALLER_SCOPE = 5
    # A cause this build cannot name; the surrounding frame still decodes.


@dataclass
class RecallTraceProjectorDrop:
    """One candidate the projector removed."""

    item: RecallTraceDroppedId
    # A ``RecallTraceProjectorDropCause`` discriminant.
    cause: int

    def to_map(self) -> dict[str, Any]:
        return {"item": self.item.to_map(), "cause": self.cause}

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> RecallTraceProjectorDrop:
        return cls(
            RecallTraceDroppedId.from_map(m["item"]),
            _wire_enum(m["cause"], RecallTraceProjectorDropCause),
        )


class RecallTraceResolutionOutcome:
    """The shape the resolution delivered, and the truth state that displaced
    the requested one, as its on-wire integer discriminant."""

    # No ``want`` was declared, which is not the same as nothing matching.
    NOT_DECLARED = 0
    HONOURED = 1
    DISPLACED_CONTESTED = 2
    DISPLACED_EMPTY_NO_CELL = 3
    DISPLACED_EMPTY_NO_CURRENT_CLAIM = 4
    DISPLACED_EMPTY_NOT_IN_FORCE = 5
    DISPLACED_ONE_CURRENT_CLAIM = 6
    DISPLACED_MULTI_VALUED = 7
    # An outcome this build cannot name; the surrounding frame still decodes.


class RecallTraceDropReason:
    """Which stage removed a row the answer cites, as its on-wire integer
    discriminant."""

    FILTER = 0
    EXCLUDE = 1
    BUDGET = 2
    DIVERSITY = 3
    # A lane declined, timed out or failed, so the row never entered the
    # candidate set.
    LANE_DECLINED = 4
    # A set the answer lists is not whole: its listing is short of the
    # members and occurrences it counts (the read's budget or deadline, or
    # the response payload, stopped it), or a member's identity is not yet
    # known. The gap's item is the set's holder entity.
    SET_INCOMPLETE = 5


@dataclass
class RecallTraceGap:
    """One row the answer cites that the caller did not receive, or one set it
    lists that is not whole (``RecallTraceDropReason.SET_INCOMPLETE``). A gap
    always makes the frame's ``evidence_complete`` false; ``evidence_complete``
    can also be false with no gap, when the required read did not finish or the
    checked answer was stopped (visible in ``checked_answer``)."""

    item: RecallTraceDroppedId
    # A ``RecallTraceDropReason`` discriminant, and None when no stage
    # recorded the removal: the lanes never surfaced the row, which the
    # per-stage counts say and the ledger cannot attribute.
    reason: Optional[int]

    def to_map(self) -> dict[str, Any]:
        return {"item": self.item.to_map(), "reason": self.reason}

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> RecallTraceGap:
        return cls(
            RecallTraceDroppedId.from_map(m["item"]),
            None if m["reason"] is None else _wire_enum(m["reason"], RecallTraceDropReason),
        )


@dataclass
class RecallTraceResolution:
    """Which stage removed each row the answer cites but the caller did not
    receive."""

    # A ``RecallTraceResolutionOutcome`` discriminant.
    outcome: int
    # The rows the answer cites and the caller did not get. This is what
    # accounts for ``RecallResponseFrame.evidence_complete`` being False.
    gaps: list[RecallTraceGap]

    def to_map(self) -> dict[str, Any]:
        return {"outcome": self.outcome, "gaps": [g.to_map() for g in self.gaps]}

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> RecallTraceResolution:
        return cls(
            _wire_enum(m["outcome"], RecallTraceResolutionOutcome),
            [RecallTraceGap.from_map(g) for g in m["gaps"]],
        )


@dataclass
class RecallTraceScorerPromotion:
    scorer: str
    memory_ids: list[int]


@dataclass
class RecallTraceScore:
    memory_id: int
    before_weight: float
    after_weight: Optional[float]
    rank_before_diversity: Optional[int]
    rank_after_diversity: Optional[int]


def _optional_f32(value: Optional[float]) -> object:
    return None if value is None else round_f32(value)


@dataclass
class RecallTraceCosineScale:
    """Two measured cosine populations and the least measured cosine whose
    confidence reaches one half (``floor``)."""

    answering: int
    other: int
    floor: Optional[float]

    def to_map(self) -> dict[str, Any]:
        return {
            "answering": self.answering,
            "other": self.other,
            "floor": _optional_f32(self.floor),
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> RecallTraceCosineScale:
        return cls(
            _wire_uint(m["answering"], "answering", 32),
            _wire_uint(m["other"], "other", 32),
            _wire_optional(m["floor"], "floor", _wire_float),
        )


@dataclass
class RecallTraceHitEvidence:
    """The evidence one judged hit held; each confidence is in ``[0, 1]``
    with one half its decision point."""

    memory_id: int  # u128
    cosine: Optional[float]
    memory: Optional[float]
    question_cosine: Optional[float]
    question: Optional[float]
    # The cue's cosine to the memory's closest stored statement.
    statement_cosine: Optional[float]
    statement: Optional[float]
    terms: Optional[float]
    structured: bool
    confidence: float

    def to_map(self) -> dict[str, Any]:
        return {
            "memory_id": self.memory_id,
            "cosine": _optional_f32(self.cosine),
            "memory": _optional_f32(self.memory),
            "question_cosine": _optional_f32(self.question_cosine),
            "question": _optional_f32(self.question),
            "statement_cosine": _optional_f32(self.statement_cosine),
            "statement": _optional_f32(self.statement),
            "terms": _optional_f32(self.terms),
            "structured": self.structured,
            "confidence": round_f32(self.confidence),
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> RecallTraceHitEvidence:
        return cls(
            _wire_uint(m["memory_id"], "memory_id", 128),
            _wire_optional(m["cosine"], "cosine", _wire_float),
            _wire_optional(m["memory"], "memory", _wire_float),
            _wire_optional(m["question_cosine"], "question_cosine", _wire_float),
            _wire_optional(m["question"], "question", _wire_float),
            _wire_optional(m["statement_cosine"], "statement_cosine", _wire_float),
            _wire_optional(m["statement"], "statement", _wire_float),
            _wire_optional(m["terms"], "terms", _wire_float),
            _wire_bool(m["structured"]),
            _wire_float(m["confidence"], "confidence"),
        )


@dataclass
class RecallTraceRelevance:
    """The populations a passage recall measured from the space's answered
    questions, and the evidence each judged hit held, in rank order
    (including those a ``NO_MATCH`` answer did not return)."""

    verdict: int  # RecallRelevanceWire
    # Question-to-memory cosines: to the memory the question was generated
    # from, and to other memories.
    memory_scale: Optional[RecallTraceCosineScale]
    # Question-to-question cosines: two questions of one memory, and
    # questions of different memories.
    question_scale: Optional[RecallTraceCosineScale]
    # Question-to-statement cosines: a question to the statements of the
    # memory it was generated from, and a question to other memories'
    # statements or a memory's contrast question to its statements.
    statement_scale: Optional[RecallTraceCosineScale]
    hits: list[RecallTraceHitEvidence]

    def to_map(self) -> dict[str, Any]:
        return {
            "verdict": self.verdict,
            "memory_scale": _optional_map(self.memory_scale),
            "question_scale": _optional_map(self.question_scale),
            "statement_scale": _optional_map(self.statement_scale),
            "hits": [hit.to_map() for hit in self.hits],
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> RecallTraceRelevance:
        return cls(
            _wire_enum(m["verdict"], RecallRelevanceWire),
            _optional_from_map(m["memory_scale"], RecallTraceCosineScale.from_map),
            _optional_from_map(m["question_scale"], RecallTraceCosineScale.from_map),
            _optional_from_map(m["statement_scale"], RecallTraceCosineScale.from_map),
            [RecallTraceHitEvidence.from_map(_as_map(hit)) for hit in m["hits"]],
        )


# A part of a recall frame's evidence: the structured claims on the hits, or
# the frame's sets.
RecallTraceEvidencePart = Literal["claims", "sets"]
_evidence_part_values: tuple[RecallTraceEvidencePart, ...] = get_args(RecallTraceEvidencePart)


@dataclass
class RecallTraceDiagnostics:
    lexical_terms: list[str]
    scorer_promotions: list[RecallTraceScorerPromotion]
    scores: list[RecallTraceScore]
    graph_seed_ids: list[int]
    graph_peer_ids: list[int]
    graph_truncations: int
    multihop: Optional[MultihopRecallTrace] = None
    # How a passage recall judged whether it found anything.
    relevance: Optional[RecallTraceRelevance] = None
    # Parts of the frame's evidence a read fault left out; empty when the
    # frame carries every claim and set the recall read.
    omitted_evidence: list[RecallTraceEvidencePart] = field(default_factory=list)

    @classmethod
    def from_map(cls, data: dict[str, Any]) -> RecallTraceDiagnostics:
        return cls(
            lexical_terms=_wire_list(data["lexical_terms"], "lexical_terms", _wire_str),
            scorer_promotions=[
                RecallTraceScorerPromotion(**item) for item in data["scorer_promotions"]
            ],
            scores=[RecallTraceScore(**item) for item in data["scores"]],
            graph_seed_ids=_wire_list(data["graph_seed_ids"], "graph_seed_ids", _wire_uint, 128),
            graph_peer_ids=_wire_list(data["graph_peer_ids"], "graph_peer_ids", _wire_uint, 128),
            graph_truncations=_wire_uint(data["graph_truncations"], "graph_truncations", 64),
            multihop=_optional_from_map(data.get("multihop"), MultihopRecallTrace.from_map),
            relevance=_optional_from_map(data.get("relevance"), RecallTraceRelevance.from_map),
            omitted_evidence=[
                _event_variant(part, _evidence_part_values)
                for part in _event_array(data.get("omitted_evidence", []))
            ],
        )

    def to_map(self) -> dict[str, Any]:
        return {
            "lexical_terms": self.lexical_terms,
            "scorer_promotions": [
                {"scorer": item.scorer, "memory_ids": item.memory_ids}
                for item in self.scorer_promotions
            ],
            "scores": [
                {
                    "memory_id": item.memory_id,
                    "before_weight": mark_f64(item.before_weight),
                    "after_weight": None
                    if item.after_weight is None
                    else mark_f64(item.after_weight),
                    "rank_before_diversity": item.rank_before_diversity,
                    "rank_after_diversity": item.rank_after_diversity,
                }
                for item in self.scores
            ],
            "graph_seed_ids": self.graph_seed_ids,
            "graph_peer_ids": self.graph_peer_ids,
            "graph_truncations": self.graph_truncations,
            **_present_fields(
                multihop=_optional_map(self.multihop),
                relevance=_optional_map(self.relevance),
                omitted_evidence=list(self.omitted_evidence) or None,
            ),
        }


@dataclass
class RecallTraceHopPath:
    """How one memory was reached: ``seed -[r1]-> entity -[r2]-> target``."""

    seed: int  # u128
    # The seed's statement binding the entity; None when the seed binds it by
    # mention only.
    r1: Optional[bytes]  # 16-byte id
    entity: bytes  # 16-byte id
    # The target's statement binding the entity; None when the target is
    # reached through a mention or a witnessed spelling.
    r2: Optional[bytes]
    target: int  # u128
    # The seed's fused score times the cue's similarity to the target's evidence.
    path_score: float
    # Edges from the seed: always 2.
    depth: int
    # Whether the target entered the ranking through this path; False when a
    # direct lane had already found it.
    admitted: bool

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> RecallTraceHopPath:
        _closed_map(m, "seed", "r1", "entity", "r2", "target", "path_score", "depth", "admitted")
        r1, r2 = (
            _wire_optional(m.get("r1"), "r1", _wire_uuid),
            _wire_optional(m.get("r2"), "r2", _wire_uuid),
        )
        return cls(
            _wire_uint(m["seed"], "seed", 128),
            r1,
            _wire_uuid(m["entity"], "entity"),
            r2,
            _wire_uint(m["target"], "target", 128),
            _wire_float(m["path_score"], "path_score"),
            _wire_uint(m["depth"], "depth", 8),
            _wire_bool(m["admitted"], "admitted"),
        )

    def to_map(self) -> dict[str, Any]:
        return {
            "seed": self.seed,
            "r1": self.r1,
            "entity": self.entity,
            "r2": self.r2,
            "target": self.target,
            "path_score": mark_f64(self.path_score),
            "depth": self.depth,
            "admitted": self.admitted,
        }


@dataclass
class RecallTraceHop:
    """The second hop: seed memory, bridge entity, target memory."""

    # Index reads spent; never more than the hop's fixed bound.
    reads: int
    # Bridges skipped because more memories mention them than one bridge may reach.
    hubs_skipped: int
    # Steps refused because the target's text does not witness a spelling
    # consistent with the seed's.
    steps_rejected_by_witness: int
    # One path per reached memory, strongest first.
    paths: list[RecallTraceHopPath]

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> RecallTraceHop:
        _closed_map(m, "reads", "hubs_skipped", "steps_rejected_by_witness", "paths")
        return cls(
            _wire_uint(m["reads"], "reads", 64),
            _wire_uint(m["hubs_skipped"], "hubs_skipped", 64),
            _wire_uint(m["steps_rejected_by_witness"], "steps_rejected_by_witness", 64),
            [RecallTraceHopPath.from_map(p) for p in m["paths"]],
        )

    def to_map(self) -> dict[str, Any]:
        return {
            "reads": self.reads,
            "hubs_skipped": self.hubs_skipped,
            "steps_rejected_by_witness": self.steps_rejected_by_witness,
            "paths": [p.to_map() for p in self.paths],
        }


_RECALL_OCCURRENCE_CAPS = (
    "record_seeds",
    "peers",
    "visited",
    "candidates",
    "hydration",
    "deadline",
)


@dataclass
class RecallTraceOccurrence:
    """Work performed by the occurrence walk and the second hop."""

    seeds: int
    # Reached memories no direct lane found, admitted below every lane candidate.
    admissions: int
    # Distinct memories the walk and the hop reached, lane-found ones included.
    reached: int
    visited: int
    cap: Optional[str]
    hop: RecallTraceHop

    @classmethod
    def from_map(cls, data: dict[str, Any]) -> RecallTraceOccurrence:
        _closed_map(data, "seeds", "admissions", "reached", "visited", "cap", "hop")
        return cls(
            _wire_uint(data["seeds"], "seeds", 64),
            _wire_uint(data["admissions"], "admissions", 64),
            _wire_uint(data["reached"], "reached", 64),
            _wire_uint(data["visited"], "visited", 64),
            None if data["cap"] is None else _event_variant(data["cap"], _RECALL_OCCURRENCE_CAPS),
            RecallTraceHop.from_map(data["hop"]),
        )

    def to_map(self) -> dict[str, Any]:
        return {
            "seeds": self.seeds,
            "admissions": self.admissions,
            "reached": self.reached,
            "visited": self.visited,
            "cap": self.cap,
            "hop": self.hop.to_map(),
        }


@dataclass
class RecallTrace:
    """Per-stage observability for one RECALL (surfaced on the final frame when the request set ``trace = True``): retriever lanes, filter chain, rerank outcome, total latency (ms), assembly, resolution gaps, and the query vector cache lookup."""

    occurrence: RecallTraceOccurrence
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
    # Discovery graph walk trace when one ran. Checked paths omit this trace.
    walk: Optional[RecallTraceWalk] = None
    # Planning wall-time before any lane ran, in microseconds. Absent when
    # the recall executed a plan made elsewhere.
    plan_micros: Optional[int] = None
    # Microseconds spent reading the space's statistics.
    plan_stats_micros: Optional[int] = None
    # Microseconds of the bind stage, the recall's first execution stage:
    # binding the cue's subject slots against the space's inventory. Not part
    # of ``plan_micros``. Absent when the recall planned no binding.
    bind_micros: Optional[int] = None

    def to_map(self) -> dict[str, Any]:
        return {
            "occurrence": self.occurrence.to_map(),
            "retrievers": [r.to_map() for r in self.retrievers],
            "space_reads": [r.to_map() for r in self.space_reads],
            "filter_chain": self.filter_chain.to_map(),
            "rerank": None if self.rerank is None else self.rerank.to_map(),
            "total_latency_ms": mark_f64(self.total_latency_ms),
            **_present_fields(
                plan_micros=_wire_optional(self.plan_micros, "plan_micros", _wire_uint, 64),
                plan_stats_micros=_wire_optional(
                    self.plan_stats_micros, "plan_stats_micros", _wire_uint, 64
                ),
                bind_micros=_wire_optional(self.bind_micros, "bind_micros", _wire_uint, 64),
            ),
            "fusion": None if self.fusion is None else self.fusion.to_map(),
            "assembly": self.assembly.to_map(),
            "resolution": self.resolution.to_map(),
            "embed": self.embed.to_map(),
            "diagnostics": self.diagnostics.to_map(),
            **_present_fields(walk=_optional_map(self.walk)),
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> RecallTrace:
        rerank = m["rerank"]
        fusion = m.get("fusion")
        return cls(
            occurrence=RecallTraceOccurrence.from_map(m["occurrence"]),
            retrievers=[RecallTraceRetriever.from_map(r) for r in m["retrievers"]],
            space_reads=[RecallTraceSpaceRead.from_map(r) for r in m["space_reads"]],
            filter_chain=RecallTraceFilterChain.from_map(m["filter_chain"]),
            rerank=None if rerank is None else RecallTraceRerank.from_map(rerank),
            total_latency_ms=_wire_float(m["total_latency_ms"], "total_latency_ms"),
            plan_micros=_wire_optional(m.get("plan_micros"), "plan_micros", _wire_uint, 64),
            plan_stats_micros=_wire_optional(
                m.get("plan_stats_micros"), "plan_stats_micros", _wire_uint, 64
            ),
            bind_micros=_wire_optional(m.get("bind_micros"), "bind_micros", _wire_uint, 64),
            fusion=None if fusion is None else RecallTraceFusion.from_map(fusion),
            assembly=RecallTraceAssembly.from_map(m["assembly"]),
            resolution=RecallTraceResolution.from_map(m["resolution"]),
            embed=RecallTraceEmbed.from_map(m["embed"]),
            diagnostics=RecallTraceDiagnostics.from_map(m["diagnostics"]),
            walk=_optional_from_map(m.get("walk"), RecallTraceWalk.from_map),
        )


@dataclass
class RecallAnswer:
    """The drained result of a RECALL. Brain recall is not always top-k: it
    answers "remember this" the way a real memory does.

    Two channels, and the difference between them is the answer model.
    ``claims`` is the **answer** — the value the cell index returned — and
    ``memories`` is the **evidence** for it. A ``PASSAGES`` answer has no
    claim and its memories are the answer; a ``SINGULAR`` answer is one claim
    plus however many memories evidence it.
    """

    # The shape the answer came back in (an ``AnswerShapeWire`` discriminant).
    shape: int
    # The claims the resolution returned: one for ``SINGULAR``, a page of the
    # complete current set for ``SET``, every contesting claim for
    # ``CONTESTED``, and none for any other shape.
    claims: list[ClaimView]
    # The recalled memories, in the order the server streamed them.
    memories: list[MemoryResult]
    # Final frame: the set for each holder under the spans the cue binds,
    # read past the hit limit.
    sets: list[SetView] = field(default_factory=list)
    # Discovery paths or one complete checked path, from the final frame.
    # Discovery lists complete paths first.
    paths: list[PathView] = field(default_factory=list)

    event_result: Optional[EventResult] = None
    # The space's settled watermark when the read started: every write at or
    # below this LSN is fully visible to this read (meaning, links, facts). A
    # memory matched by text can be newer.
    settled_through_lsn: int = 0
    # The space's newest accepted write when the read started.
    accepted_write_lsn: int = 0
    # Whether the entities the cue names hold the facts that answer it. None
    # when the recall did not check: a cell, event or scalar answer, or a cue
    # that names no known entity.
    premise: Optional[PremiseWire] = None
    # The part of the read pipeline this answer was read without (a
    # ``RecallDegradedWire`` discriminant), from the final frame. None when the
    # recall ran whole. ``SEMANTIC_UNAVAILABLE`` means the cue had no eligible
    # cached query vector and recall used local term, entity and structured matches.
    degraded: Optional[int] = None
    # An opt-in checked relationship answer from the final frame.
    checked_answer: Optional[CheckedAnswer] = None

    @classmethod
    def from_frames(cls, frames: Sequence[RecallResponseFrame]) -> RecallAnswer:
        """Drains the streamed ``RECALL_RESP`` frames of one recall into its
        answer.

        The shape, claims and watermarks are decided before retrieval runs, so
        the last frame's are every frame's; ``degraded`` is the last frame's,
        which reports the most information the recall lost; ``memories`` is
        concatenated across the frames in order, and ``sets`` are the last
        frame's, as are ``paths``. No frames at all is a
        ``PASSAGES`` answer with nothing in it, since ``PASSAGES`` is what an
        undeclared want resolves to."""
        last = frames[-1] if frames else None
        return cls(
            shape=AnswerShapeWire.PASSAGES if last is None else last.shape,
            claims=[] if last is None else last.claims,
            memories=[memory for frame in frames for memory in frame.memories],
            sets=[] if last is None else last.sets,
            paths=[] if last is None else last.paths,
            event_result=None if last is None else last.event_result,
            settled_through_lsn=0 if last is None else last.settled_through_lsn,
            accepted_write_lsn=0 if last is None else last.accepted_write_lsn,
            premise=next(
                (frame.premise for frame in reversed(frames) if frame.premise is not None), None
            ),
            degraded=None if last is None else last.degraded,
            checked_answer=None if last is None else last.checked_answer,
        )

    @property
    def is_empty(self) -> bool:
        """True when the answer carried no claims, memories, or explicit result.

        Not the same question as :meth:`is_explicitly_empty`: this one asks
        whether anything came back, that one asks whether the engine looked at
        a cell and found no current claim."""
        return (
            not self.claims
            and not self.memories
            and self.event_result is None
            and self.checked_answer is None
        )

    def is_explicitly_empty(self) -> bool:
        """Whether this is the explicit "nothing" a cell-index read produces,
        as opposed to a ``PASSAGES`` answer that happens to carry no
        memories."""
        return self.shape == AnswerShapeWire.EMPTY

    def contesting_claims(self) -> list[ClaimView]:
        """The claims disputing a contested cell, each addressable by
        STATEMENT_RESOLVE_CONFLICT. Empty for every other shape."""
        return self.claims if self.shape == AnswerShapeWire.CONTESTED else []


# ===========================================================================
# FORGET.
# ===========================================================================


@dataclass
class ForgetRequest:
    """FORGET (``0x0024``). Retire a memory by id under soft or hard mode, with idempotency and txn ids."""

    memory_id: int  # u128
    mode: int
    txn_id: Optional[bytes]
    # Effective identity this forget runs as. Omitted from the CBOR map when
    # None so the common single-tenant path stays byte-identical.
    act_as: Optional[ActAs] = None

    def to_map(self) -> dict[str, Any]:
        m: dict[str, Any] = {
            "memory_id": self.memory_id,
            "mode": self.mode,
            "txn_id": self.txn_id,
        }
        if self.act_as is not None:
            m["act_as"] = self.act_as.to_map()
        return m

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> ForgetRequest:
        act_as = m.get("act_as")
        return cls(
            _wire_uint(m["memory_id"], "memory_id", 128),
            _wire_enum(m["mode"], ForgetMode),
            _wire_optional(m["txn_id"], "txn_id", _wire_uuid),
            None if act_as is None else ActAs.from_map(act_as),
        )


@dataclass
class ForgetResponse:
    """FORGET_RESP (``0x00A4``). The forgotten memory's id, whether it was already gone, and how many edges were removed."""

    memory_id: int  # u128
    was_already_forgotten: bool
    edges_removed: int
    restore_until: int | None = None

    def to_map(self) -> dict[str, Any]:
        return {
            "memory_id": self.memory_id,
            "was_already_forgotten": self.was_already_forgotten,
            "edges_removed": self.edges_removed,
            "restore_until": self.restore_until,
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> ForgetResponse:
        return cls(
            _wire_uint(m["memory_id"], "memory_id", 128),
            _wire_bool(m["was_already_forgotten"], "was_already_forgotten"),
            _wire_uint(m["edges_removed"], "edges_removed", 32),
            _wire_optional(m.get("restore_until"), "restore_until", _wire_uint, 64),
        )


def _wire_choice(value: str, choices: tuple[str, ...]) -> str:
    if value not in choices:
        raise ValueError(f"unknown wire discriminant {value!r}")
    return value


_MEMORY_PIPELINE_STAGES = (
    "embedding",
    "extraction",
    "entity_resolution",
    "statement_indexing",
    "lexical_publication",
    "statement_vectors",
    "auto_edges",
    "temporal_edges",
)


_MEMORY_PIPELINE_CAUSES = (
    "permanent_provider_failure",
    "retry_exhausted",
    "publication_failed",
    "invalid_data",
)


# ===========================================================================
# MEMORY_LIST.
# ===========================================================================


class MemoryListSort:
    CREATED = 0


class MemoryListDir:
    ASC = 0
    DESC = 1


@dataclass(frozen=True)
class MemoryLifecycle:
    state: MemoryLifecycleState
    superseded_by: Optional[int] = None
    forgotten_at: Optional[int] = None
    restore_until: Optional[int] = None

    def to_map(self) -> dict[str, Any]:
        m: dict[str, Any] = {"state": self.state.value}
        if self.superseded_by is not None:
            m["superseded_by"] = self.superseded_by
        if self.forgotten_at is not None:
            m["forgotten_at"] = self.forgotten_at
        if self.restore_until is not None:
            m["restore_until"] = self.restore_until
        return m

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> MemoryLifecycle:
        state = MemoryLifecycleState(m["state"])
        superseded_by = m.get("superseded_by")
        forgotten_at = m.get("forgotten_at")
        restore_until = m.get("restore_until")
        if (
            state is MemoryLifecycleState.SUPERSEDED
            and forgotten_at is None
            and restore_until is None
        ):
            return cls(state, superseded_by=_wire_uint(superseded_by, "superseded_by", 128))
        if state is MemoryLifecycleState.FORGOTTEN and superseded_by is None:
            return cls(
                state,
                forgotten_at=_wire_uint(forgotten_at, "forgotten_at"),
                restore_until=None
                if restore_until is None
                else _wire_uint(restore_until, "restore_until"),
            )
        if (
            state is MemoryLifecycleState.CURRENT
            and superseded_by is forgotten_at is restore_until is None
        ):
            return cls(state)
        raise ValueError("memory lifecycle fields do not match state")


@dataclass(frozen=True)
class MemoryPipeline:
    state: str
    stage: Optional[str] = None
    cause: Optional[str] = None
    reason: Optional[str] = None

    def to_map(self) -> dict[str, Any]:
        m: dict[str, Any] = {"state": self.state}
        if self.stage is not None:
            m["stage"] = self.stage
        if self.cause is not None:
            m["cause"] = self.cause
        if self.reason is not None:
            m["reason"] = self.reason
        return m

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> MemoryPipeline:
        state = m["state"]
        if state == "settled":
            return cls(state)
        if state == "processing":
            stage = m.get("stage")
            return cls(
                state, stage=None if stage is None else _wire_choice(stage, _MEMORY_PIPELINE_STAGES)
            )
        if state == "failed":
            return cls(
                state,
                _wire_choice(m["stage"], _MEMORY_PIPELINE_STAGES),
                _wire_choice(m["cause"], _MEMORY_PIPELINE_CAUSES),
            )
        if state == "unknown":
            return cls(state, reason=_wire_choice(m["reason"], tuple(_UNKNOWN_REASONS)))
        raise ValueError(f"unknown memory pipeline state {state!r}")


@dataclass(frozen=True)
class MemoryListTotal:
    exactness: str
    value: Optional[int] = None

    def to_map(self) -> dict[str, Any]:
        if self.exactness == "unknown":
            return {"exactness": self.exactness}
        return {"exactness": self.exactness, "value": self.value}

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> MemoryListTotal:
        exactness = _wire_choice(m["exactness"], ("exact", "estimate", "unknown"))
        return (
            cls(exactness)
            if exactness == "unknown"
            else cls(exactness, _wire_uint(m["value"], "value"))
        )


@dataclass
class MemoryRowCounts:
    statements: int
    entities: int
    people: int
    relations: int
    links_in: int
    links_out: int

    def to_map(self) -> dict[str, Any]:
        return {
            "statements": self.statements,
            "entities": self.entities,
            "people": self.people,
            "relations": self.relations,
            "links_in": self.links_in,
            "links_out": self.links_out,
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> MemoryRowCounts:
        return cls(
            statements=_wire_uint(m["statements"], "statements", 64),
            entities=_wire_uint(m["entities"], "entities", 64),
            people=_wire_uint(m["people"], "people", 64),
            relations=_wire_uint(m["relations"], "relations", 64),
            links_in=_wire_uint(m["links_in"], "links_in", 64),
            links_out=_wire_uint(m["links_out"], "links_out", 64),
        )


@dataclass
class MemoryListRequest:
    sort: int
    dir: int
    limit: int
    cursor: bytes
    kinds: list[int]
    q: Optional[str] = None
    state: MemoryLifecycleState = MemoryLifecycleState.CURRENT
    pipeline: Optional[str] = None
    speaker: Optional[str] = None
    entity: Optional[bytes] = None
    session: Optional[int] = None
    ids: list[int] = field(default_factory=list)
    ingested_from: Optional[int] = None
    ingested_to: Optional[int] = None
    act_as: Optional[ActAs] = None

    def to_map(self) -> dict[str, Any]:
        m: dict[str, Any] = {}
        m["sort"] = self.sort
        m["dir"] = self.dir
        m["limit"] = self.limit
        m["cursor"] = list(self.cursor)
        m["kinds"] = list(self.kinds)
        if self.q is not None:
            m["q"] = self.q
        m["state"] = self.state.value
        if self.pipeline is not None:
            m["pipeline"] = self.pipeline
        if self.speaker is not None:
            m["speaker"] = self.speaker
        if self.entity is not None:
            m["entity"] = self.entity
        if self.session is not None:
            m["session"] = self.session
        if self.ids:
            m["ids"] = list(self.ids)
        if self.ingested_from is not None:
            m["ingested_from"] = self.ingested_from
        if self.ingested_to is not None:
            m["ingested_to"] = self.ingested_to
        if self.act_as is not None:
            m["act_as"] = self.act_as.to_map()
        return m

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> MemoryListRequest:
        _closed_map(
            m,
            "sort",
            "dir",
            "limit",
            "cursor",
            "kinds",
            "q",
            "state",
            "pipeline",
            "speaker",
            "entity",
            "session",
            "ids",
            "ingested_from",
            "ingested_to",
            "act_as",
        )
        pipeline = m.get("pipeline")
        entity = _wire_optional(m.get("entity"), "entity", _wire_uuid)
        act_as = m.get("act_as")
        return cls(
            sort=_wire_enum(m["sort"], MemoryListSort),
            dir=_wire_enum(m["dir"], MemoryListDir),
            limit=_wire_uint(m["limit"], "limit", 32),
            cursor=_wire_bytes(m["cursor"], "cursor"),
            kinds=[_wire_enum(v, MemoryKind) for v in m["kinds"]],
            q=_wire_optional(m.get("q"), "q", _wire_str),
            state=MemoryLifecycleState(m.get("state", "current")),
            pipeline=None
            if pipeline is None
            else _wire_choice(pipeline, ("settled", "processing", "failed")),
            speaker=_wire_optional(m.get("speaker"), "speaker", _wire_str),
            entity=entity,
            session=_wire_optional(m.get("session"), "session", _wire_uint, 64),
            ids=[_wire_uint(v, "memory_id", 128) for v in m.get("ids", [])],
            ingested_from=_wire_optional(m.get("ingested_from"), "ingested_from", _wire_uint, 64),
            ingested_to=_wire_optional(m.get("ingested_to"), "ingested_to", _wire_uint, 64),
            act_as=None if act_as is None else ActAs.from_map(act_as),
        )


def _source_request_id(value: object) -> str:
    if not isinstance(value, str) or not 1 <= len(value.encode("utf-8")) <= 128:
        raise ValueError("client_request_id must contain 1 to 128 UTF-8 bytes")
    return value


@dataclass
class MemorySourceWire:
    client_request_id: str | None = None
    key_id: bytes | None = field(default=None, repr=False)

    def to_map(self) -> dict[str, Any]:
        m: dict[str, Any] = {}
        if self.client_request_id is not None:
            m["client_request_id"] = self.client_request_id
        if self.key_id is not None:
            m["key_id"] = self.key_id
        return m

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> MemorySourceWire:
        _closed_map(m, "client_request_id", "key_id")
        return cls(
            client_request_id=None
            if m.get("client_request_id") is None
            else _source_request_id(m["client_request_id"]),
            key_id=_wire_optional(m.get("key_id"), "key_id", _wire_uuid),
        )


@dataclass
class MemoryListItem:
    """One memory in a MEMORY_LIST page, and the memory a MEMORY_GET, similar
    or related read returns: its identity, lifecycle, ingestion time, source
    creation time when known, salience, anatomy counts and pipeline state."""

    memory_id: int
    space_id: bytes
    session_id: int
    session_ordinal: Optional[int]
    speaker: Optional[str]
    text: str
    kind: int
    lifecycle: MemoryLifecycle
    ingested_at: int
    created_at: CreatedAt | None
    salience_now: float
    salience_initial: float
    counts: Known[MemoryRowCounts]
    pipeline: MemoryPipeline
    source: MemorySourceWire | None = None

    def to_map(self) -> dict[str, Any]:
        m: dict[str, Any] = {
            "memory_id": self.memory_id,
            "space_id": self.space_id,
            "session_id": self.session_id,
            "session_ordinal": self.session_ordinal,
            "speaker": self.speaker,
            "text": self.text,
            "kind": self.kind,
            "lifecycle": self.lifecycle.to_map(),
            "ingested_at": self.ingested_at,
            **_present_fields(
                created_at=None if self.created_at is None else self.created_at.to_map()
            ),
            "salience_now": round_f32(self.salience_now),
            "salience_initial": round_f32(self.salience_initial),
            "counts": self.counts.to_map(),
            "pipeline": self.pipeline.to_map(),
        }
        if self.source is not None:
            m["source"] = self.source.to_map()
        return m

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> MemoryListItem:
        _closed_map(m, *(entry.name for entry in fields(cls)))
        return cls(
            memory_id=_wire_uint(m["memory_id"], "memory_id", 128),
            space_id=_wire_uuid(m["space_id"], "space_id"),
            session_id=_wire_uint(m["session_id"], "session_id"),
            session_ordinal=_wire_optional(
                m.get("session_ordinal"), "session_ordinal", _wire_uint, 64
            ),
            speaker=_wire_optional(m.get("speaker"), "speaker", _wire_str),
            text=_wire_str(m["text"], "text"),
            kind=_wire_uint(m["kind"], "kind", 8),
            lifecycle=MemoryLifecycle.from_map(m["lifecycle"]),
            ingested_at=_wire_uint(m["ingested_at"], "ingested_at"),
            created_at=_optional_from_map(m.get("created_at"), CreatedAt.from_map),
            salience_now=_wire_float(m["salience_now"], "salience_now"),
            salience_initial=_wire_float(m["salience_initial"], "salience_initial"),
            counts=Known.from_map(m["counts"], MemoryRowCounts.from_map),
            pipeline=MemoryPipeline.from_map(m["pipeline"]),
            source=None if m.get("source") is None else MemorySourceWire.from_map(m["source"]),
        )


@dataclass
class MemoryListResponseFrame:
    items: list[MemoryListItem]
    next_cursor: bytes
    total: MemoryListTotal
    scanned_through: Optional[int] = None

    def to_map(self) -> dict[str, Any]:
        m: dict[str, Any] = {}
        m["items"] = [item.to_map() for item in self.items]
        m["next_cursor"] = list(self.next_cursor)
        m["total"] = self.total.to_map()
        if self.scanned_through is not None:
            m["scanned_through"] = self.scanned_through
        return m

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> MemoryListResponseFrame:
        return cls(
            items=[MemoryListItem.from_map(item) for item in m["items"]],
            next_cursor=_wire_bytes(m["next_cursor"], "next_cursor"),
            total=MemoryListTotal.from_map(m["total"]),
            scanned_through=_wire_optional(
                m.get("scanned_through"), "scanned_through", _wire_uint, 64
            ),
        )


@dataclass
class MemoryGetRequest:
    memory_id: int
    act_as: Optional[ActAs] = None

    def to_map(self) -> dict[str, Any]:
        m: dict[str, Any] = {}
        m["memory_id"] = self.memory_id
        if self.act_as is not None:
            m["act_as"] = self.act_as.to_map()
        return m

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> MemoryGetRequest:
        _closed_map(m, "memory_id", "act_as")
        act_as = m.get("act_as")
        return cls(
            memory_id=_wire_uint(m["memory_id"], "memory_id", 128),
            act_as=None if act_as is None else ActAs.from_map(act_as),
        )


@dataclass
class MemoryPipelineStageRecord:
    stage: str
    state: str
    attempt: int
    at: Optional[int]
    cause: Optional[str] = None
    #: When the stage became runnable in this attempt; ``None`` when unrecorded.
    queued_at: Optional[int] = None

    def to_map(self) -> dict[str, Any]:
        m: dict[str, Any] = {"stage": self.stage, "state": self.state}
        if self.state == "failed":
            if self.cause is None:
                raise ValueError("a failed pipeline stage requires a cause")
            m["cause"] = _wire_choice(self.cause, _MEMORY_PIPELINE_CAUSES)
        elif self.cause is not None:
            raise ValueError("a pipeline stage cause requires the failed state")
        m["attempt"] = self.attempt
        m["at"] = self.at
        if self.queued_at is not None:
            m["queued_at"] = self.queued_at
        return m

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> MemoryPipelineStageRecord:
        state = _wire_choice(
            m["state"], ("queued", "started", "retrying", "completed", "failed", "skipped")
        )
        return cls(
            _wire_choice(m["stage"], _MEMORY_PIPELINE_STAGES),
            state,
            _wire_uint(m["attempt"], "attempt"),
            _wire_optional(m.get("at"), "at", _wire_uint, 64),
            _wire_choice(m["cause"], _MEMORY_PIPELINE_CAUSES) if state == "failed" else None,
            None if m.get("queued_at") is None else _wire_uint(m["queued_at"], "queued_at", 64),
        )


@dataclass
class MemoryPipelineDetail:
    # The attempt ended with all required work complete.
    settled: bool
    # The attempt ended with nothing outstanding and a failed stage; only an
    # operator repair continues the write.
    halted: bool
    stages: list[MemoryPipelineStageRecord]

    def to_map(self) -> dict[str, Any]:
        return {
            "settled": self.settled,
            "halted": self.halted,
            "stages": [stage.to_map() for stage in self.stages],
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> MemoryPipelineDetail:
        return cls(
            settled=_wire_bool(m["settled"]),
            halted=_wire_bool(m["halted"]),
            stages=[MemoryPipelineStageRecord.from_map(stage) for stage in m["stages"]],
        )


@dataclass
class MemoryGetResponse:
    """MEMORY_GET_RESP. One memory with its text length, write LSN, ingestion
    time (``stored_at``), supersession links and per-stage pipeline detail."""

    memory: MemoryListItem
    text_len: int
    lsn: int
    stored_at: int
    pipeline: Known[MemoryPipelineDetail]
    supersedes: Optional[int] = None
    superseded_by: Optional[int] = None

    def to_map(self) -> dict[str, Any]:
        m: dict[str, Any] = {}
        m["memory"] = self.memory.to_map()
        m["text_len"] = self.text_len
        m["lsn"] = self.lsn
        m["stored_at"] = self.stored_at
        if self.supersedes is not None:
            m["supersedes"] = self.supersedes
        if self.superseded_by is not None:
            m["superseded_by"] = self.superseded_by
        m["pipeline"] = self.pipeline.to_map()
        return m

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> MemoryGetResponse:
        _closed_map(
            m, "memory", "text_len", "lsn", "stored_at", "supersedes", "superseded_by", "pipeline"
        )
        return cls(
            memory=MemoryListItem.from_map(m["memory"]),
            text_len=_wire_uint(m["text_len"], "text_len", 32),
            lsn=_wire_uint(m["lsn"], "lsn", 64),
            stored_at=_wire_uint(m["stored_at"], "stored_at", 64),
            supersedes=_wire_optional(m.get("supersedes"), "supersedes", _wire_uint, 128),
            superseded_by=_wire_optional(m.get("superseded_by"), "superseded_by", _wire_uint, 128),
            pipeline=Known.from_map(m["pipeline"], MemoryPipelineDetail.from_map),
        )


@dataclass
class MemorySimilarRequest:
    memory_id: int
    limit: Optional[int] = None
    min_score: Optional[float] = None
    same_speaker: bool = False
    act_as: Optional[ActAs] = None

    def to_map(self) -> dict[str, Any]:
        m: dict[str, Any] = {}
        m["memory_id"] = self.memory_id
        if self.limit is not None:
            m["limit"] = self.limit
        if self.min_score is not None:
            m["min_score"] = round_f32(self.min_score)
        m["same_speaker"] = self.same_speaker
        if self.act_as is not None:
            m["act_as"] = self.act_as.to_map()
        return m

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> MemorySimilarRequest:
        _closed_map(m, "memory_id", "limit", "min_score", "same_speaker", "act_as")
        act_as = m.get("act_as")
        return cls(
            memory_id=_wire_uint(m["memory_id"], "memory_id", 128),
            limit=_wire_optional(m.get("limit"), "limit", _wire_uint, 32),
            min_score=_wire_optional(m.get("min_score"), "min_score", _wire_float),
            same_speaker=_wire_bool(m.get("same_speaker", False)),
            act_as=None if act_as is None else ActAs.from_map(act_as),
        )


@dataclass
class MemorySimilarItem:
    memory: MemoryListItem
    score: float

    def to_map(self) -> dict[str, Any]:
        return {
            "memory": self.memory.to_map(),
            "score": round_f32(self.score),
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> MemorySimilarItem:
        return cls(
            memory=MemoryListItem.from_map(m["memory"]),
            score=_wire_float(m["score"], "score"),
        )


@dataclass
class MemorySimilarResponse:
    items: list[MemorySimilarItem]
    incomplete: bool

    def to_map(self) -> dict[str, Any]:
        return {
            "items": [item.to_map() for item in self.items],
            "incomplete": self.incomplete,
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> MemorySimilarResponse:
        return cls(
            items=[MemorySimilarItem.from_map(item) for item in m["items"]],
            incomplete=_wire_bool(m["incomplete"]),
        )


def _lifecycle_memory_id(value: object) -> int:
    memory_id = _wire_uint(value, "memory_id", 128)
    if memory_id & 0xFFFF or (memory_id >> 16) & 0xFFFFFFFF == 0:
        raise ValueError("invalid memory_id")
    return memory_id


def _lifecycle_limit(value: object) -> int:
    limit = _wire_uint(value, "limit", 32)
    if not 1 <= limit <= 100:
        raise ValueError("limit must be between 1 and 100")
    return limit


class MemoryHistoryKind(str, Enum):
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
class MemoryHistoryRequest:
    memory_id: int
    limit: int = 50
    cursor: bytes = b""
    act_as: ActAs | None = None

    def to_map(self) -> dict[str, Any]:
        m: dict[str, Any] = {
            "memory_id": self.memory_id,
            "limit": self.limit,
        }
        if self.cursor:
            m["cursor"] = list(self.cursor)
        if self.act_as is not None:
            m["act_as"] = self.act_as.to_map()
        return m

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> MemoryHistoryRequest:
        _closed_map(m, "memory_id", "limit", "cursor", "act_as")
        return cls(
            memory_id=_lifecycle_memory_id(m["memory_id"]),
            limit=_lifecycle_limit(m.get("limit", 50)),
            cursor=_wire_bytes(m.get("cursor", b""), "cursor"),
            act_as=None if m.get("act_as") is None else ActAs.from_map(_as_map(m["act_as"])),
        )


@dataclass
class MemoryHistoryEntry:
    at: int
    change: MemoryHistoryKind
    object_id: bytes | None = None
    by_memory: int | None = None
    #: The subject a ``subject`` change acted as.
    actor: bytes | None = None
    #: ``extraction`` or ``subject``; ``None`` when no actor was recorded.
    actor_kind: str | None = None

    def to_map(self) -> dict[str, Any]:
        m: dict[str, Any] = {
            "at": self.at,
            "change": self.change.value,
        }
        if self.object_id is not None:
            m["object_id"] = self.object_id
        if self.by_memory is not None:
            m["by_memory"] = self.by_memory
        if self.actor is not None:
            m["actor"] = self.actor
        if self.actor_kind is not None:
            m["actor_kind"] = _wire_choice(self.actor_kind, ("extraction", "subject"))
        return m

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> MemoryHistoryEntry:
        return cls(
            at=_wire_uint(m["at"], "at", 64),
            change=MemoryHistoryKind(m["change"]),
            object_id=_wire_optional(m.get("object_id"), "object_id", _wire_uuid),
            by_memory=None
            if m.get("by_memory") is None
            else _wire_uint(m["by_memory"], "by_memory", 128),
            actor=_wire_optional(m.get("actor"), "actor", _wire_uuid),
            actor_kind=None
            if m.get("actor_kind") is None
            else _wire_choice(m["actor_kind"], ("extraction", "subject")),
        )


@dataclass
class MemoryHistoryResponse:
    items: list[MemoryHistoryEntry]
    next_cursor: bytes = b""
    truncated_before: int | None = None

    def to_map(self) -> dict[str, Any]:
        m: dict[str, Any] = {
            "items": [item.to_map() for item in self.items],
        }
        if self.next_cursor:
            m["next_cursor"] = list(self.next_cursor)
        if self.truncated_before is not None:
            m["truncated_before"] = self.truncated_before
        return m

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> MemoryHistoryResponse:
        return cls(
            items=[MemoryHistoryEntry.from_map(_as_map(item)) for item in m["items"]],
            next_cursor=_wire_bytes(m.get("next_cursor", b""), "next_cursor"),
            truncated_before=None
            if m.get("truncated_before") is None
            else _wire_uint(m["truncated_before"], "truncated_before"),
        )


class MemoryRelatedGroupKind(str, Enum):
    SHARED_ENTITY = "shared_entity"
    SHARED_RELATION = "shared_relation"
    CONTRADICTS = "contradicts"
    SUPERSEDES = "supersedes"
    SUPERSEDED_BY = "superseded_by"
    SAME_EXCHANGE = "same_exchange"


@dataclass
class MemoryRelatedRequest:
    memory_id: int
    limit: int = 5
    group: MemoryRelatedGroupKind | None = None
    cursor: bytes = b""
    act_as: ActAs | None = None

    def __post_init__(self) -> None:
        self._validate_cursor()

    def _validate_cursor(self) -> None:
        if self.group is None and self.cursor:
            raise ValueError("cursor requires a related group")

    def to_map(self) -> dict[str, Any]:
        self._validate_cursor()
        m: dict[str, Any] = {
            "memory_id": self.memory_id,
            "limit": self.limit,
        }
        if self.group is not None:
            m["group"] = self.group.value
        if self.cursor:
            m["cursor"] = list(self.cursor)
        if self.act_as is not None:
            m["act_as"] = self.act_as.to_map()
        return m

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> MemoryRelatedRequest:
        _closed_map(m, "memory_id", "limit", "group", "cursor", "act_as")
        return cls(
            memory_id=_lifecycle_memory_id(m["memory_id"]),
            limit=_lifecycle_limit(m.get("limit", 5)),
            group=None if m.get("group") is None else MemoryRelatedGroupKind(m["group"]),
            cursor=_wire_bytes(m.get("cursor", b""), "cursor"),
            act_as=None if m.get("act_as") is None else ActAs.from_map(_as_map(m["act_as"])),
        )


@dataclass
class MemoryRelatedItem:
    """One related memory, listed once per group. ``via`` holds every entity
    or relation-pair id the memory shares with the anchor memory in a shared
    group; it is empty in the other groups."""

    memory: MemoryListItem
    via: list[bytes] = field(default_factory=list)

    def to_map(self) -> dict[str, Any]:
        m: dict[str, Any] = {
            "memory": self.memory.to_map(),
        }
        if self.via:
            m["via"] = list(self.via)
        return m

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> MemoryRelatedItem:
        return cls(
            memory=MemoryListItem.from_map(_as_map(m["memory"])),
            via=_wire_list(m.get("via", []), "via", _wire_uuid),
        )


@dataclass
class MemoryRelatedGroup:
    """One related group. ``count`` is the number of distinct related memories
    when ``count_exact``; otherwise the group's evidence pair count, an upper
    bound on them."""

    group: MemoryRelatedGroupKind
    count: int
    count_exact: bool
    items: list[MemoryRelatedItem]
    next_cursor: bytes = b""

    def to_map(self) -> dict[str, Any]:
        m: dict[str, Any] = {
            "group": self.group.value,
            "count": self.count,
            "count_exact": self.count_exact,
            "items": [item.to_map() for item in self.items],
        }
        if self.next_cursor:
            m["next_cursor"] = list(self.next_cursor)
        return m

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> MemoryRelatedGroup:
        return cls(
            group=MemoryRelatedGroupKind(m["group"]),
            count=_wire_uint(m["count"], "count", 64),
            count_exact=_wire_bool(m["count_exact"]),
            items=[MemoryRelatedItem.from_map(_as_map(item)) for item in m["items"]],
            next_cursor=_wire_bytes(m.get("next_cursor", b""), "next_cursor"),
        )


@dataclass
class MemoryRelatedResponse:
    groups: list[MemoryRelatedGroup]

    def to_map(self) -> dict[str, Any]:
        return {
            "groups": [item.to_map() for item in self.groups],
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> MemoryRelatedResponse:
        return cls(
            groups=[MemoryRelatedGroup.from_map(_as_map(item)) for item in m["groups"]],
        )


@dataclass
class MemorySupersedeRequest:
    """MEMORY_SUPERSEDE. Replace a memory with new text in a session; the new
    memory carries its own source context."""

    memory_id: int
    text: str
    session_id: int
    source_context: SourceContext | None = None
    act_as: ActAs | None = None

    def to_map(self) -> dict[str, Any]:
        m: dict[str, Any] = {
            "memory_id": self.memory_id,
            "text": self.text,
            "session_id": self.session_id,
        }
        if self.source_context is not None:
            m["source_context"] = self.source_context.to_map()
        if self.act_as is not None:
            m["act_as"] = self.act_as.to_map()
        return m

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> MemorySupersedeRequest:
        _closed_map(m, "memory_id", "text", "session_id", "source_context", "act_as")
        return cls(
            memory_id=_lifecycle_memory_id(m["memory_id"]),
            text=_wire_str(m["text"], "text"),
            session_id=_wire_uint(m["session_id"], "session_id", 64),
            source_context=_optional_from_map(m.get("source_context"), SourceContext.from_map),
            act_as=None if m.get("act_as") is None else ActAs.from_map(_as_map(m["act_as"])),
        )


@dataclass
class MemorySupersedeResponse:
    memory_id: int
    superseded_id: int
    lsn: int
    pending_stages: list[int]

    def to_map(self) -> dict[str, Any]:
        return {
            "memory_id": self.memory_id,
            "superseded_id": self.superseded_id,
            "lsn": self.lsn,
            "pending_stages": list(self.pending_stages),
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> MemorySupersedeResponse:
        return cls(
            memory_id=_wire_uint(m["memory_id"], "memory_id", 128),
            superseded_id=_wire_uint(m["superseded_id"], "superseded_id", 128),
            lsn=_wire_uint(m["lsn"], "lsn", 64),
            pending_stages=[_wire_enum(stage, StageKind) for stage in m["pending_stages"]],
        )


class RestoreOutcome(str, Enum):
    RESTORED = "restored"
    ALREADY_ACTIVE = "already_active"


@dataclass
class RestoreRequest:
    memory_id: int
    act_as: ActAs | None = None

    def to_map(self) -> dict[str, Any]:
        m: dict[str, Any] = {
            "memory_id": self.memory_id,
        }
        if self.act_as is not None:
            m["act_as"] = self.act_as.to_map()
        return m

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> RestoreRequest:
        _closed_map(m, "memory_id", "act_as")
        return cls(
            memory_id=_lifecycle_memory_id(m["memory_id"]),
            act_as=None if m.get("act_as") is None else ActAs.from_map(_as_map(m["act_as"])),
        )


@dataclass
class RestoreResponse:
    memory_id: int
    outcome: RestoreOutcome

    def to_map(self) -> dict[str, Any]:
        return {
            "memory_id": self.memory_id,
            "outcome": self.outcome.value,
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> RestoreResponse:
        return cls(
            memory_id=_wire_uint(m["memory_id"], "memory_id", 128),
            outcome=RestoreOutcome(m["outcome"]),
        )


class ReextractOutcome(str, Enum):
    QUEUED = "queued"
    ALREADY_EXTRACTED = "already_extracted"


@dataclass
class ReextractRequest:
    memory_id: int
    act_as: ActAs | None = None

    def to_map(self) -> dict[str, Any]:
        m: dict[str, Any] = {
            "memory_id": self.memory_id,
        }
        if self.act_as is not None:
            m["act_as"] = self.act_as.to_map()
        return m

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> ReextractRequest:
        _closed_map(m, "memory_id", "act_as")
        return cls(
            memory_id=_lifecycle_memory_id(m["memory_id"]),
            act_as=None if m.get("act_as") is None else ActAs.from_map(_as_map(m["act_as"])),
        )


@dataclass
class ReextractResponse:
    memory_id: int
    outcome: ReextractOutcome
    write_lsn: int

    def to_map(self) -> dict[str, Any]:
        return {
            "memory_id": self.memory_id,
            "outcome": self.outcome.value,
            "write_lsn": self.write_lsn,
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> ReextractResponse:
        return cls(
            memory_id=_wire_uint(m["memory_id"], "memory_id", 128),
            outcome=ReextractOutcome(m["outcome"]),
            write_lsn=_wire_uint(m["write_lsn"], "write_lsn", 64),
        )


# ===========================================================================
# MEMORY_FEEDBACK — the caller's verdicts on recalled memories.
# ===========================================================================

MEMORY_FEEDBACK_MAX_ITEMS = 64
"""Most items one ``MEMORY_FEEDBACK_REQ`` may carry."""

MEMORY_FEEDBACK_MAX_WRONG_CLAIMS = 32
"""Most current claims one ``MEMORY_FEEDBACK_RESP`` names in ``wrong_claims``."""


class FeedbackVerdict(IntEnum):
    """What the caller did with one recalled memory, as its on-wire discriminant.

    ``WRONG`` is a ranking signal, not a correction: a claim changes only by an
    explicit statement supersede or retract.
    """

    USED = 0
    NOT_USED = 1
    WRONG = 2


class MemoryFeedbackBoundError(ValueError):
    """A feedback frame outside the bounds ``MEMORY_FEEDBACK`` accepts; refused whole."""


class NoItems(MemoryFeedbackBoundError):
    """``items`` names no memory."""


class TooManyItems(MemoryFeedbackBoundError):
    """``items`` carries more than ``MEMORY_FEEDBACK_MAX_ITEMS`` entries."""


class DuplicateMemory(MemoryFeedbackBoundError):
    """One memory appears in ``items`` more than once."""


class TooManyOutcomes(MemoryFeedbackBoundError):
    """``recorded`` plus ``unknown`` exceeds ``MEMORY_FEEDBACK_MAX_ITEMS``."""


class TooManyWrongClaims(MemoryFeedbackBoundError):
    """``wrong_claims`` carries more than ``MEMORY_FEEDBACK_MAX_WRONG_CLAIMS`` claims."""


def _feedback_verdict(value: object) -> FeedbackVerdict:
    try:
        return FeedbackVerdict(_wire_uint(value, "verdict", 8))
    except ValueError as error:
        raise ValueError(f"unknown FeedbackVerdict discriminant: {value!r}") from error


@dataclass
class MemoryFeedbackItem:
    """One memory's verdict inside a :class:`MemoryFeedbackRequest`."""

    memory_id: int  # u128
    verdict: FeedbackVerdict
    # The claim the verdict is about, when the caller can name one.
    statement_id: Optional[bytes] = None

    def to_map(self) -> dict[str, Any]:
        m: dict[str, Any] = {
            "memory_id": self.memory_id,
            "verdict": int(self.verdict),
        }
        if self.statement_id is not None:
            m["statement_id"] = _wire_uuid(self.statement_id, "statement_id")
        return m

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> MemoryFeedbackItem:
        statement_id = _wire_optional(m.get("statement_id"), "statement_id", _wire_uuid)
        return cls(
            memory_id=_wire_uint(m["memory_id"], "memory_id", 128),
            verdict=_feedback_verdict(m["verdict"]),
            statement_id=statement_id,
        )


@dataclass
class MemoryFeedbackRequest:
    """MEMORY_FEEDBACK (``0x0029``). The caller's verdicts on memories a recall returned.

    Holds 1..=``MEMORY_FEEDBACK_MAX_ITEMS`` items, each naming a distinct
    memory; construction and decoding refuse anything else. A repeat with the
    same idempotency key counts once.
    """

    items: list[MemoryFeedbackItem]
    recall_request_id: Optional[bytes] = None
    act_as: Optional[ActAs] = None

    def __post_init__(self) -> None:
        if not self.items:
            raise NoItems("items must name at least one memory")
        if len(self.items) > MEMORY_FEEDBACK_MAX_ITEMS:
            raise TooManyItems(
                f"items carries {len(self.items)} entries; "
                f"at most {MEMORY_FEEDBACK_MAX_ITEMS} are accepted"
            )
        seen: set[int] = set()
        for item in self.items:
            if item.memory_id in seen:
                raise DuplicateMemory(f"memory {item.memory_id:#x} appears in items more than once")
            seen.add(item.memory_id)

    def to_map(self) -> dict[str, Any]:
        m: dict[str, Any] = {}
        if self.recall_request_id is not None:
            m["recall_request_id"] = _wire_uuid(self.recall_request_id, "recall_request_id")
        m["items"] = [item.to_map() for item in self.items]
        if self.act_as is not None:
            m["act_as"] = self.act_as.to_map()
        return m

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> MemoryFeedbackRequest:
        _closed_map(m, "recall_request_id", "items", "act_as")
        recall_request_id = _wire_optional(
            m.get("recall_request_id"), "recall_request_id", _wire_uuid
        )
        items = _event_array(m["items"])
        if len(items) > MEMORY_FEEDBACK_MAX_ITEMS:
            raise TooManyItems(
                f"items carries {len(items)} entries; "
                f"at most {MEMORY_FEEDBACK_MAX_ITEMS} are accepted"
            )
        return cls(
            items=[MemoryFeedbackItem.from_map(_as_map(item)) for item in items],
            recall_request_id=recall_request_id,
            act_as=None if m.get("act_as") is None else ActAs.from_map(_as_map(m["act_as"])),
        )


@dataclass
class MemoryFeedbackResponse:
    """MEMORY_FEEDBACK response (``0x00A9``): what one feedback request recorded.

    ``recorded`` counts the items applied; ``unknown`` names the memories absent
    from the caller's space, which are not recorded. ``wrong_claims`` names the
    current claims the ``WRONG`` memories evidence.
    """

    recorded: int
    unknown: list[int]
    wrong_claims: list[bytes]
    recorded_at_unix_nanos: int

    def __post_init__(self) -> None:
        count = self.recorded + len(self.unknown)
        if count > MEMORY_FEEDBACK_MAX_ITEMS:
            raise TooManyOutcomes(
                f"recorded plus unknown is {count}; "
                f"at most {MEMORY_FEEDBACK_MAX_ITEMS} items are answered"
            )
        if len(self.wrong_claims) > MEMORY_FEEDBACK_MAX_WRONG_CLAIMS:
            raise TooManyWrongClaims(
                f"wrong_claims carries {len(self.wrong_claims)} claims; "
                f"at most {MEMORY_FEEDBACK_MAX_WRONG_CLAIMS} are named"
            )

    def to_map(self) -> dict[str, Any]:
        return {
            "recorded": self.recorded,
            "unknown": list(self.unknown),
            "wrong_claims": [_wire_uuid(claim, "wrong_claims") for claim in self.wrong_claims],
            "recorded_at_unix_nanos": self.recorded_at_unix_nanos,
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> MemoryFeedbackResponse:
        unknown = _event_array(m["unknown"])
        recorded = _wire_uint(m["recorded"], "recorded", 32)
        count = recorded + len(unknown)
        if count > MEMORY_FEEDBACK_MAX_ITEMS:
            raise TooManyOutcomes(
                f"recorded plus unknown is {count}; "
                f"at most {MEMORY_FEEDBACK_MAX_ITEMS} items are answered"
            )
        claims = m["wrong_claims"]
        if type(claims) is list and len(claims) > MEMORY_FEEDBACK_MAX_WRONG_CLAIMS:
            raise TooManyWrongClaims(
                f"wrong_claims carries {len(claims)} claims; "
                f"at most {MEMORY_FEEDBACK_MAX_WRONG_CLAIMS} are named"
            )
        return cls(
            recorded=recorded,
            unknown=[_wire_uint(memory_id, "unknown", 128) for memory_id in unknown],
            wrong_claims=_wire_list(claims, "wrong_claims", _wire_uuid),
            recorded_at_unix_nanos=_wire_uint(
                m["recorded_at_unix_nanos"], "recorded_at_unix_nanos", 64
            ),
        )


# ===========================================================================
# MEMORY_SPEAKERS — the speakers a space's current memories name.
# ===========================================================================

MEMORY_SPEAKERS_MAX_LIMIT = 100
"""Largest ``limit`` one ``MEMORY_SPEAKERS_REQ`` may ask for."""

MEMORY_SPEAKERS_MAX_SCAN = 1024
"""Most speaker registry rows one page visits; a page can end short of ``limit``."""


@dataclass
class MemorySpeakersRequest:
    """MEMORY_SPEAKERS (``0x002E``). One page of the distinct speakers of current memories.

    ``limit`` is validated server-side to ``1..=MEMORY_SPEAKERS_MAX_LIMIT``;
    ``cursor`` is empty on the first page, otherwise the prior ``next_cursor``.
    """

    limit: int
    cursor: bytes = b""
    act_as: Optional[ActAs] = None

    def to_map(self) -> dict[str, Any]:
        m: dict[str, Any] = {
            "limit": self.limit,
            "cursor": list(self.cursor),
        }
        if self.act_as is not None:
            m["act_as"] = self.act_as.to_map()
        return m

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> MemorySpeakersRequest:
        _closed_map(m, "limit", "cursor", "act_as")
        return cls(
            limit=_wire_uint(m["limit"], "limit", 32),
            cursor=_wire_bytes(m["cursor"], "cursor"),
            act_as=None if m.get("act_as") is None else ActAs.from_map(_as_map(m["act_as"])),
        )


@dataclass
class MemorySpeakersResponse:
    """MEMORY_SPEAKERS response (``0x00AE``). Each name is what MEMORY_LIST's ``speaker`` accepts.

    ``next_cursor`` is empty when the listing is exhausted.
    """

    speakers: list[str]
    next_cursor: bytes

    def to_map(self) -> dict[str, Any]:
        return {
            "speakers": list(self.speakers),
            "next_cursor": list(self.next_cursor),
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> MemorySpeakersResponse:
        return cls(
            speakers=[_event_text(name) for name in _event_array(m["speakers"])],
            next_cursor=_wire_bytes(m["next_cursor"], "next_cursor"),
        )


# ===========================================================================
# GRAPH_FETCH — full-agent typed-graph export.
# ===========================================================================


class GraphNodeKindWire:
    ENTITY = 0
    STATEMENT = 1
    MEMORY = 2


@dataclass
class GraphNode:
    """One graph node in a GRAPH_FETCH export. ``id`` is the 16-byte entity /
    statement / memory id (a CBOR byte string); ``kind`` says which id-space it
    is (0 = Entity, 1 = Statement, 2 = Memory). ``type_qname`` is an entity's
    declared type qname (e.g. ``acme:Person``) and ``entity_kind`` its open
    kind (``person``, ``organization``, …); ``state`` is a statement node's
    claim state (a ``ClaimStateWire`` discriminant). Each is None where it does
    not apply."""

    id: bytes  # 16-byte byte string
    kind: int  # 0 = Entity, 1 = Statement, 2 = Memory
    label: str
    type_qname: str | None = None
    entity_kind: str | None = None
    state: int | None = None

    def to_map(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "kind": self.kind,
            "label": self.label,
            "type_qname": self.type_qname,
            "entity_kind": self.entity_kind,
            "state": self.state,
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> GraphNode:
        state = m["state"]
        return cls(
            _wire_uuid(m["id"], "id"),
            _wire_enum(m["kind"], GraphNodeKindWire),
            _wire_str(m["label"], "label"),
            _optional_text(m["type_qname"]),
            _optional_text(m["entity_kind"]),
            None if state is None else _wire_enum(state, ClaimStateWire),
        )


@dataclass(frozen=True)
class GraphStatementRef:
    """The statement a ``Fact`` or ``HasStatement`` edge projects: its id, the
    predicate's registry qname, the claim's state (a ``ClaimStateWire``
    discriminant) and its polarity."""

    statement_id: bytes
    predicate: str
    state: int
    # Whether the source affirms the claim or denies it; a denied claim is never
    # a value of its subject.
    polarity: Polarity

    def to_map(self) -> dict[str, Any]:
        return {
            "statement_id": self.statement_id,
            "predicate": self.predicate,
            "state": self.state,
            "polarity": self.polarity,
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> GraphStatementRef:
        _closed_map(m, "statement_id", "predicate", "state", "polarity")
        return cls(
            _wire_uuid(m["statement_id"], "statement_id"),
            _event_text(m["predicate"]),
            _wire_enum(m["state"], ClaimStateWire),
            _event_variant(m["polarity"], _polarity_values),
        )


class GraphEdgeKindWire:
    RELATION = 0
    FACT = 1
    HAS_STATEMENT = 2
    MENTIONS = 3
    CAUSED = 4
    FOLLOWED_BY = 5
    DERIVED_FROM = 6
    SIMILAR_TO = 7
    CONTRADICTS = 8
    SUPPORTS = 9
    REFERENCES = 10
    PART_OF = 11
    SUPERSEDES = 12
    # The target is the next memory of the source's thread; label ``continued_by``.
    CONTINUED_BY = 13


@dataclass
class GraphEdge:
    """One graph edge in a GRAPH_FETCH export. ``from_id`` / ``to_id`` are
    16-byte byte-string ids; ``kind`` is the edge kind (0 = Relation, 1 = Fact,
    2 = HasStatement, 3 = Mentions, 4..=13 the memory↔memory kinds). ``label``
    is the readable predicate, open label or relation type, empty for
    ``Mentions``. Relation edges carry their identity and all three
    qualifiers; ``Fact`` and ``HasStatement`` edges carry their statement."""

    from_id: bytes  # 16-byte byte string
    to_id: bytes  # 16-byte byte string
    kind: int  # a GraphEdgeKindWire discriminant
    label: str  # empty for Mentions
    statement: GraphStatementRef | None = None
    relation: RelationIdentity | None = None
    polarity: Polarity | None = None
    modality: Modality | None = None
    recurrence: Recurrence | None = None

    def to_map(self) -> dict[str, Any]:
        fields = _present_fields(
            statement=None if self.statement is None else self.statement.to_map(),
            relation=None if self.relation is None else self.relation.to_map(),
            polarity=self.polarity,
            modality=self.modality,
            recurrence=self.recurrence,
        )
        _check_graph_relation(self.kind, fields)
        return {
            "from_id": self.from_id,
            "to_id": self.to_id,
            "kind": self.kind,
            "label": self.label,
            **fields,
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> GraphEdge:
        _closed_map(
            m,
            "from_id",
            "to_id",
            "kind",
            "label",
            "statement",
            "relation",
            "polarity",
            "modality",
            "recurrence",
        )
        kind = _wire_enum(m["kind"], GraphEdgeKindWire)
        _check_graph_relation(kind, m)
        endpoints = (
            _wire_uuid(m["from_id"], "from_id"),
            _wire_uuid(m["to_id"], "to_id"),
        )
        label = _event_text(m["label"])
        if kind == GraphEdgeKindWire.RELATION:
            return cls(
                *endpoints,
                kind,
                label,
                None,
                RelationIdentity.from_map(_as_map(m["relation"])),
                *_decode_relation_qualification(m),
            )
        if "statement" in m:
            return cls(*endpoints, kind, label, GraphStatementRef.from_map(_as_map(m["statement"])))
        return cls(*endpoints, kind, label)


def _check_graph_relation(kind: int, m: dict[str, Any]) -> None:
    if (kind in (GraphEdgeKindWire.FACT, GraphEdgeKindWire.HAS_STATEMENT)) != ("statement" in m):
        raise ValueError(
            "fact and has_statement graph edges carry their statement, and only they do"
        )
    keys = {"relation", "polarity", "modality", "recurrence"}
    present = keys.intersection(m)
    if kind == GraphEdgeKindWire.RELATION:
        if present != keys:
            raise ValueError("relation graph edges require identity and all qualifiers")
    elif present:
        raise ValueError("only relation graph edges carry identity and qualifiers")


@dataclass
class GraphFetchRequest:
    """GRAPH_FETCH (``0x0163``). A paginated export of the caller's whole
    ``(namespace, space)`` typed graph as a node/edge set. The default layer is
    the concept map (entity nodes + Relation/Fact edges); ``include_statements``
    adds value-object statement nodes, ``include_memories`` adds source-memory
    nodes, ``include_memory_edges`` adds the stored memory↔memory links between
    them. ``cursor`` / ``next_cursor`` are opaque byte blobs (CBOR arrays of
    ints on the wire, not byte strings)."""

    limit: int  # u32: most rows (nodes plus edges) on one page, in 1..=500
    cursor: bytes  # empty on first page; opaque continuation token otherwise
    include_statements: bool
    include_memories: bool
    # Stored memory↔memory edges (SimilarTo, FollowedBy, …) incident to the
    # page's memory nodes. Requires include_memories; setting it alone is
    # rejected, since the edges would have no rendered endpoints.
    include_memory_edges: bool
    include_tombstoned: bool
    # Keep only relations and statements whose validity window passes this
    # filter; entity and memory nodes are not filtered.
    validity: ValidityFilterWire
    # Effective identity this export runs as. Omitted from the CBOR map when
    # None so the common single-tenant path stays byte-identical.
    act_as: Optional[ActAs] = None

    def to_map(self) -> dict[str, Any]:
        m: dict[str, Any] = {
            "limit": self.limit,
            "cursor": list(self.cursor),
            "include_statements": self.include_statements,
            "include_memories": self.include_memories,
            "include_memory_edges": self.include_memory_edges,
            "include_tombstoned": self.include_tombstoned,
            "validity": _encode_validity(self.validity),
        }
        if self.act_as is not None:
            m["act_as"] = self.act_as.to_map()
        return m

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> GraphFetchRequest:
        act_as = m.get("act_as")
        return cls(
            _wire_uint(m["limit"], "limit", 32),
            _wire_bytes(m["cursor"], "cursor"),
            _wire_bool(m["include_statements"], "include_statements"),
            _wire_bool(m["include_memories"], "include_memories"),
            _wire_bool(m["include_memory_edges"], "include_memory_edges"),
            _wire_bool(m["include_tombstoned"], "include_tombstoned"),
            _decode_validity(m["validity"]),
            None if act_as is None else ActAs.from_map(act_as),
        )


@dataclass
class GraphFetchResponseFrame:
    """GRAPH_FETCH_RESP (``0x01E3``), one streamed frame. Nodes/edges may repeat
    across pages (completeness, not disjointness) — dedup by id. Empty
    ``next_cursor`` means exhausted (CBOR array of ints on the wire)."""

    nodes: list[GraphNode]
    edges: list[GraphEdge]
    next_cursor: bytes  # opaque continuation token (CBOR array of ints)
    is_final: bool

    def to_map(self) -> dict[str, Any]:
        return {
            "nodes": [n.to_map() for n in self.nodes],
            "edges": [e.to_map() for e in self.edges],
            "next_cursor": list(self.next_cursor),
            "is_final": self.is_final,
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> GraphFetchResponseFrame:
        return cls(
            [GraphNode.from_map(n) for n in m["nodes"]],
            [GraphEdge.from_map(e) for e in m["edges"]],
            _wire_bytes(m["next_cursor"], "next_cursor"),
            _wire_bool(m["is_final"], "is_final"),
        )


class MemoryLifecycleReason(str, Enum):
    ALREADY_SUPERSEDED = "already_superseded"
    FORGOTTEN = "forgotten"
    HARD_FORGOTTEN = "hard_forgotten"
    RESTORE_WINDOW_CLOSED = "restore_window_closed"


# ===========================================================================
# ERROR.
# ===========================================================================


@dataclass
class ErrorDetails:
    """Optional structured context on an ERROR — the offending field and its expected vs. actual values."""

    field: Optional[str]
    expected: Optional[str]
    actual: Optional[str]
    lifecycle_reason: MemoryLifecycleReason | None = None

    def to_map(self) -> dict[str, Any]:
        m: dict[str, Any] = {"field": self.field, "expected": self.expected, "actual": self.actual}
        if self.lifecycle_reason is not None:
            m["lifecycle_reason"] = self.lifecycle_reason.value
        return m

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> ErrorDetails:
        _closed_map(m, "field", "expected", "actual", "lifecycle_reason")
        reason = m.get("lifecycle_reason")
        return cls(
            _wire_optional(m["field"], "field", _wire_str),
            _wire_optional(m["expected"], "expected", _wire_str),
            _wire_optional(m["actual"], "actual", _wire_str),
            None if reason is None else MemoryLifecycleReason(reason),
        )


_ERROR_CODES = frozenset(
    {
        0x0001,
        0x0002,
        0x0003,
        0x0004,
        0x0006,
        0x0007,
        0x0008,
        0x000A,
        0x0021,
        0x0022,
        0x0023,
        0x0024,
        0x0025,
        0x0030,
        0x0031,
        0x0032,
        0x0033,
        0x0040,
        0x0043,
        0x0044,
        0x004B,
        0x004C,
        0x004D,
        0x004E,
        0x004F,
        0x0050,
        0x0051,
        0x0052,
        0x0053,
        0x0054,
        0x0060,
        0x0061,
        0x0062,
        0x0063,
        0x0064,
        0x0065,
        0x0066,
        0x0067,
        0x0068,
        0x0070,
        0x0071,
        0x0072,
        0x0073,
        0x0074,
        0x0076,
        0x0077,
        0x0080,
        0x0081,
        0x0082,
        0x0083,
        0x0084,
        0x0085,
        0x0090,
        0x0091,
        0x0092,
        0x0093,
        0x0094,
        0x0095,
        0x00A0,
        0x00A1,
        0x00A2,
        0x0130,
        0x0131,
        0x0132,
        0x0133,
        0x0140,
        0x0141,
        0x0142,
        0x0160,
        0x0161,
        0x0170,
        0x0171,
        0x0172,
    }
)


@dataclass
class ErrorResponse:
    """ERROR (``0x00FF``). A structured failure: numeric code, category, human message, optional field details, and an optional retry-after hint."""

    code: int  # u16
    category: int  # u8
    message: str
    details: Optional[ErrorDetails]
    retry_after_ms: Optional[int]

    def to_map(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "category": self.category,
            "message": self.message,
            "details": None if self.details is None else self.details.to_map(),
            "retry_after_ms": self.retry_after_ms,
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> ErrorResponse:
        _closed_map(m, "code", "category", "message", "details", "retry_after_ms")
        code, category = m["code"], m["category"]
        if type(code) is not int or code not in _ERROR_CODES:
            raise ValueError(f"unknown error code: {code!r}")
        if type(category) is not int or not 0 <= category <= ErrorCategory.OPERATOR_INTERVENTION:
            raise ValueError(f"unknown error category: {category!r}")
        return cls(
            code,
            category,
            _wire_str(m["message"], "message"),
            None if m["details"] is None else ErrorDetails.from_map(m["details"]),
            _wire_optional(m["retry_after_ms"], "retry_after_ms", _wire_uint, 32),
        )


# ===========================================================================
# Typed-graph payloads exercised by the corpus.
# ===========================================================================


class StatementKind:
    """Statement kind.

    The six fieldless variants encode on the wire as their variant-name
    string ("Fact"/"Preference"/"Event"/"Attribute"/"Relation"/"Directive").
    The catch-all ``Custom(byte)`` encodes as a single-entry CBOR map
    ``{"Custom": <int>}`` (ciborium newtype-variant form).

    A ``kind`` field on a statement payload is therefore either a ``str``
    (a fieldless variant) or a ``{"Custom": int}`` dict; both pass through
    the CBOR codec unchanged. :meth:`custom` builds the dict form and
    :meth:`from_storage_byte` / :meth:`to_storage_byte` map to the
    storage-byte discriminant (0=Fact, 1=Preference, 2=Event, 3=Attribute,
    4=Relation, 5=Directive, >=6 => Custom).
    """

    FACT = "Fact"
    PREFERENCE = "Preference"
    EVENT = "Event"
    ATTRIBUTE = "Attribute"
    RELATION = "Relation"
    DIRECTIVE = "Directive"

    _BY_BYTE = {
        0: "Fact",
        1: "Preference",
        2: "Event",
        3: "Attribute",
        4: "Relation",
        5: "Directive",
    }
    _TO_BYTE = {name: b for b, name in _BY_BYTE.items()}

    @staticmethod
    def custom(byte: int) -> dict[str, Any]:
        """The wire value for a ``Custom`` statement kind."""
        return {"Custom": byte}

    @classmethod
    def from_storage_byte(cls, byte: int) -> Union[str, dict[str, Any]]:
        """Map a storage-byte discriminant to a wire ``kind`` value."""
        name = cls._BY_BYTE.get(byte)
        return name if name is not None else cls.custom(byte)

    @classmethod
    def to_storage_byte(cls, kind: Union[str, dict[str, Any]]) -> int:
        """Map a wire ``kind`` value back to its storage-byte discriminant."""
        if isinstance(kind, dict):
            if "Custom" in kind:
                return _wire_uint(kind["Custom"], "Custom statement kind", 8)
            raise ValueError(f"unknown statement kind {kind!r}")
        return cls._TO_BYTE[kind]


_STATEMENT_KIND_NAMES = (
    StatementKind.FACT,
    StatementKind.PREFERENCE,
    StatementKind.EVENT,
    StatementKind.ATTRIBUTE,
    StatementKind.RELATION,
    StatementKind.DIRECTIVE,
)


def _wire_statement_kind(value: object) -> Union[str, dict[str, Any]]:
    """A statement kind: a fieldless variant's name, or ``{"Custom": <u8>}``."""
    return cast(
        "Union[str, dict[str, Any]]",
        _wire_tagged(
            value,
            "kind",
            _STATEMENT_KIND_NAMES,
            {"Custom": lambda byte, name: _wire_uint(byte, name, 8)},
        ),
    )


@dataclass
class StatementValue:
    """Externally-tagged scalar object value: ``{"Text": "..."}``,
    ``{"Integer": n}``, ``{"Float": f}`` (f64), ``{"Bool": b}``,
    ``{"UnixNanos": n}``, ``{"Blob": [bytes...]}`` (a Vec<u8> array),
    ``{"Time": "T09:30"}`` (a stated time in its single ISO 8601 / EDTF form:
    a time of day, date, date and time or period).
    """

    variant: str
    # The scalar the variant carries. `Blob` is a list of byte values (the
    # server's `Vec<u8>`), the rest are plain scalars.
    value: Union[str, int, float, bool, bytes, list[int]]

    def to_cbor_value(self) -> dict[str, Any]:
        if self.variant == "Blob":
            if not isinstance(self.value, (bytes, list)):
                raise TypeError(f"Blob value must be bytes or a list, got {type(self.value)}")
            return {"Blob": list(self.value)}
        if self.variant == "Float":
            if isinstance(self.value, (bytes, list)):
                raise TypeError(f"Float value must be a number, got {type(self.value)}")
            return {"Float": float(self.value)}  # f64
        return {self.variant: self.value}

    @classmethod
    def from_cbor_value(cls, v: dict) -> StatementValue:
        ((variant, value),) = v.items()
        if variant == "Blob":
            return cls("Blob", list(value))
        return cls(variant, value)


@dataclass
class StatementObject:
    """Externally-tagged statement object. ``EntityRef`` / ``MemoryRef`` /
    ``StatementRef`` wrap a 16-byte byte string; ``Value`` wraps a
    ``StatementValue``.
    """

    variant: str
    # `Value` nests a StatementValue; the *Ref variants carry a raw id.
    value: Union[StatementValue, bytes]

    def to_cbor_value(self) -> dict[str, Any]:
        if self.variant == "Value" and isinstance(self.value, StatementValue):
            return {"Value": self.value.to_cbor_value()}
        # EntityRef / MemoryRef / StatementRef -> byte string id.
        return {self.variant: self.value}

    @classmethod
    def from_cbor_value(cls, v: dict) -> StatementObject:
        ((variant, value),) = v.items()
        if variant == "Value":
            return cls("Value", StatementValue.from_cbor_value(value))
        if variant in _STATEMENT_OBJECT_REFS:
            return cls(variant, _wire_uuid(value, variant))
        raise ValueError(f"unknown statement object variant {variant!r}")


# The statement-object variants that name a node by its 16-byte id.
_STATEMENT_OBJECT_REFS = frozenset({"EntityRef", "MemoryRef", "StatementRef"})


@dataclass
class EvidenceRef:
    """Evidence a statement or relation rests on: ``{"Inline": [id, ...]}``,
    the 16-byte ids of its source memories, each a CBOR byte string. Inline is
    the only form the engine reads.
    """

    variant: str
    value: list[bytes]

    def __post_init__(self) -> None:
        if self.variant != "Inline":
            raise ValueError("evidence is Inline: a list of 16-byte memory ids")
        if not isinstance(self.value, (list, tuple)):
            raise TypeError("Inline evidence must be a list of 16-byte memory ids")
        self.value = [_wire_uuid(id_, "evidence id") for id_ in self.value]

    @classmethod
    def inline(cls, ids: Sequence[bytes]) -> EvidenceRef:
        return cls("Inline", list(ids))

    def to_cbor_value(self) -> dict[str, Any]:
        return {"Inline": list(self.value)}

    @classmethod
    def from_cbor_value(cls, v: object) -> EvidenceRef:
        if type(v) is not dict or set(v) != {"Inline"}:
            raise ValueError("evidence must be a map holding only Inline")
        return cls("Inline", _wire_list(v["Inline"], "evidence", _wire_uuid))


@dataclass
class EntityCreateRequest:
    """ENTITY_CREATE (``0x0130``). Create a typed-graph entity: its type, canonical name, aliases, opaque attributes blob, and idempotency id."""

    entity_type_id: int
    canonical_name: str
    aliases: list[str]
    attributes_blob: list[int]  # Vec<u8> -> CBOR array of ints
    session_id: int  # u64
    # Effective identity this entity-create runs as. Omitted from the CBOR map
    # when None so the common single-tenant path stays byte-identical.
    act_as: Optional[ActAs] = None

    def to_map(self) -> dict[str, Any]:
        m: dict[str, Any] = {
            "entity_type_id": self.entity_type_id,
            "canonical_name": self.canonical_name,
            "aliases": list(self.aliases),
            "attributes_blob": list(self.attributes_blob),
            "session_id": self.session_id,
        }
        if self.act_as is not None:
            m["act_as"] = self.act_as.to_map()
        return m

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> EntityCreateRequest:
        act_as = m.get("act_as")
        return cls(
            _wire_uint(m["entity_type_id"], "entity_type_id", 32),
            _wire_str(m["canonical_name"], "canonical_name"),
            _wire_list(m["aliases"], "aliases", _wire_str),
            list(_wire_bytes(m["attributes_blob"], "attributes_blob")),
            _wire_uint(m["session_id"], "session_id", 64),
            None if act_as is None else ActAs.from_map(act_as),
        )


@dataclass
class EntityCreateResponse:
    """ENTITY_CREATE_RESP (``0x01B0``). The new entity's id."""

    entity_id: bytes  # 16-byte byte string

    def to_map(self) -> dict[str, Any]:
        return {"entity_id": self.entity_id}

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> EntityCreateResponse:
        return cls(_wire_uuid(m["entity_id"], "entity_id"))


@dataclass
class StatementCreateRequest:
    """STATEMENT_CREATE (``0x0140``). Assert a typed-graph statement: kind, subject, predicate, object, confidence, evidence, extractor, and bi-temporal validity."""

    # StatementKind: a variant-name str, or {"Custom": int} for the catch-all.
    kind: Union[str, dict]
    subject: bytes  # 16-byte byte string
    predicate: str
    object: StatementObject
    confidence: float  # f32
    evidence: EvidenceRef
    extractor_id: int
    valid_from_unix_nanos: int
    valid_to_unix_nanos: int
    event_at_unix_nanos: int
    schema_version: int
    session_id: int  # u64
    # Effective identity this statement-create runs as. Omitted from the CBOR
    # map when None so the common single-tenant path stays byte-identical.
    act_as: Optional[ActAs] = None

    def to_map(self) -> dict[str, Any]:
        m: dict[str, Any] = {
            "kind": self.kind,
            "subject": self.subject,
            "predicate": self.predicate,
            "object": self.object.to_cbor_value(),
            "confidence": round_f32(self.confidence),
            "evidence": self.evidence.to_cbor_value(),
            "extractor_id": self.extractor_id,
            "valid_from_unix_nanos": self.valid_from_unix_nanos,
            "valid_to_unix_nanos": self.valid_to_unix_nanos,
            "event_at_unix_nanos": self.event_at_unix_nanos,
            "schema_version": self.schema_version,
            "session_id": self.session_id,
        }
        if self.act_as is not None:
            m["act_as"] = self.act_as.to_map()
        return m

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> StatementCreateRequest:
        act_as = m.get("act_as")
        return cls(
            _wire_statement_kind(m["kind"]),
            _wire_uuid(m["subject"], "subject"),
            _wire_str(m["predicate"], "predicate"),
            StatementObject.from_cbor_value(m["object"]),
            _wire_float(m["confidence"], "confidence"),
            EvidenceRef.from_cbor_value(m["evidence"]),
            _wire_uint(m["extractor_id"], "extractor_id", 32),
            _wire_uint(m["valid_from_unix_nanos"], "valid_from_unix_nanos", 64),
            _wire_uint(m["valid_to_unix_nanos"], "valid_to_unix_nanos", 64),
            _wire_uint(m["event_at_unix_nanos"], "event_at_unix_nanos", 64),
            _wire_uint(m["schema_version"], "schema_version", 32),
            _wire_uint(m["session_id"], "session_id", 64),
            None if act_as is None else ActAs.from_map(act_as),
        )


@dataclass
class StatementCreateResponse:
    """STATEMENT_CREATE_RESP (``0x01C0``). The new statement's id, any statement it auto-superseded, and its supersession-chain root."""

    statement_id: bytes
    auto_superseded: bytes
    chain_root: bytes

    def to_map(self) -> dict[str, Any]:
        return {
            "statement_id": self.statement_id,
            "auto_superseded": self.auto_superseded,
            "chain_root": self.chain_root,
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> StatementCreateResponse:
        return cls(
            _wire_uuid(m["statement_id"], "statement_id"),
            _wire_uuid(m["auto_superseded"], "auto_superseded"),
            _wire_uuid(m["chain_root"], "chain_root"),
        )


@dataclass
class RelationCreateRequest:
    """RELATION_CREATE (``0x0150``). Assert a typed-graph relation between two entities: type, endpoints, properties blob, evidence, confidence, and validity window."""

    relation_type: str
    from_entity: bytes
    to_entity: bytes
    properties_blob: list[int]  # Vec<u8> -> CBOR array of ints
    evidence: EvidenceRef
    extractor_id: int
    confidence: float  # f32
    valid_from_unix_nanos: int
    valid_to_unix_nanos: int
    session_id: int  # u64
    # Effective identity this relation-create runs as. Omitted from the CBOR
    # map when None so the common single-tenant path stays byte-identical.
    act_as: Optional[ActAs] = None
    definition: str | None = None

    def to_map(self) -> dict[str, Any]:
        m: dict[str, Any] = {
            "relation_type": self.relation_type,
            **_present_fields(definition=self.definition),
            "from_entity": self.from_entity,
            "to_entity": self.to_entity,
            "properties_blob": list(self.properties_blob),
            "evidence": self.evidence.to_cbor_value(),
            "extractor_id": self.extractor_id,
            "confidence": round_f32(self.confidence),
            "valid_from_unix_nanos": self.valid_from_unix_nanos,
            "valid_to_unix_nanos": self.valid_to_unix_nanos,
            "session_id": self.session_id,
        }
        if self.act_as is not None:
            m["act_as"] = self.act_as.to_map()
        return m

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> RelationCreateRequest:
        act_as = m.get("act_as")
        return cls(
            _wire_str(m["relation_type"], "relation_type"),
            _wire_uuid(m["from_entity"], "from_entity"),
            _wire_uuid(m["to_entity"], "to_entity"),
            list(_wire_bytes(m["properties_blob"], "properties_blob")),
            EvidenceRef.from_cbor_value(m["evidence"]),
            _wire_uint(m["extractor_id"], "extractor_id", 32),
            _wire_float(m["confidence"], "confidence"),
            _wire_uint(m["valid_from_unix_nanos"], "valid_from_unix_nanos", 64),
            _wire_uint(m["valid_to_unix_nanos"], "valid_to_unix_nanos", 64),
            _wire_uint(m["session_id"], "session_id", 64),
            None if act_as is None else ActAs.from_map(act_as),
            _optional_text(m.get("definition")),
        )


@dataclass
class RelationCreateResponse:
    """RELATION_CREATE_RESP (``0x01D0``). The new relation's id."""

    relation_id: bytes

    def to_map(self) -> dict[str, Any]:
        return {"relation_id": self.relation_id}

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> RelationCreateResponse:
        return cls(_wire_uuid(m["relation_id"], "relation_id"))


class SchemaScope:
    """The scope a SCHEMA_UPLOAD declares AT, as its on-wire integer discriminant.

    Declarations resolve narrowest-first -- ``(namespace, space)`` ->
    ``(namespace, base)`` -> ``(system, base)`` -- so a space overlay adds
    definitions one space can see without touching what the rest of the
    namespace sees.

    Deliberately a two-state selector and NOT a space identifier: the scope is
    the caller's own effective space, so there is nothing here to point at
    someone else's space with. Deliberately separate from ``act_as`` too --
    nearly every request names a space, so reading the scope off
    ``act_as.space`` would silently turn every ordinary namespace-wide
    declaration into a per-space overlay.
    """

    NAMESPACE = 0
    SPACE = 1


@dataclass
class SchemaUploadRequest:
    """SCHEMA_UPLOAD (``0x0120``). Merge a schema document into the active namespace, with a dry-run option."""

    schema_document: str
    dry_run: bool
    act_as: Optional[ActAs] = None
    #: Where this document declares: the namespace base, or an overlay at the
    #: caller's effective space. See :class:`SchemaScope`.
    #:
    #: ALWAYS ON THE WIRE -- never skipped. The server declares it the same
    #: way, so a client that omits it sends a map the server cannot decode.
    scope: int = SchemaScope.NAMESPACE

    def to_map(self) -> dict[str, Any]:
        m = {
            "schema_document": self.schema_document,
            "dry_run": self.dry_run,
        }
        if self.act_as is not None:
            m["act_as"] = self.act_as.to_map()
        # ``scope`` follows ``act_as``, always present (never skipped).
        m["scope"] = self.scope
        return m

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> SchemaUploadRequest:
        _closed_map(m, "schema_document", "dry_run", "act_as", "scope")
        act_as = m.get("act_as")
        return cls(
            _wire_str(m["schema_document"], "schema_document"),
            _wire_bool(m["dry_run"], "dry_run"),
            None if act_as is None else ActAs.from_map(act_as),
            _wire_enum(m["scope"], SchemaScope),
        )


@dataclass
class SchemaValidationError:
    """One diagnostic from schema validation: code, message, source span (line/column/length), and severity."""

    code: str
    message: str
    line: int
    column: int
    length: int
    severity: int

    def to_map(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "message": self.message,
            "line": self.line,
            "column": self.column,
            "length": self.length,
            "severity": self.severity,
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> SchemaValidationError:
        return cls(
            _wire_str(m["code"], "code"),
            _wire_str(m["message"], "message"),
            _wire_uint(m["line"], "line", 32),
            _wire_uint(m["column"], "column", 32),
            _wire_uint(m["length"], "length", 32),
            _wire_uint(m["severity"], "severity", 8),
        )


# Target kinds for :class:`SchemaDropRequest`. ``target_kind`` MUST be one of
# these; the server rejects any other discriminant with ``InvalidRequest``.
# Entity types are deliberately absent: they are global in the storage model,
# so dropping one would race rows in other namespaces referencing the same shared
# type — the same reason SCHEMA_REPLACE never drops them.
SCHEMA_DROP_TARGET_PREDICATE: int = 0
SCHEMA_DROP_TARGET_RELATION_TYPE: int = 1


@dataclass
class SchemaDropRequest:
    """SCHEMA_DROP (``0x0125``). Surgical narrow of a single declared type.

    The per-type counterpart to the namespace-wide :class:`SchemaReplaceRequest`:
    removes one declared predicate or relation_type from the active schema set,
    then bumps the namespace to a new version whose document no longer declares
    it. Existing rows on the dropped type survive as orphans — readable as plain
    memories, no longer enriched from the typed-graph tables.

    ``force`` is required only when the target still has live (non-tombstoned)
    rows: ``False`` with live rows present is rejected with ``Conflict`` and
    mutates nothing. A type with no live rows drops without ``force``.
    """

    namespace: str
    target_kind: int
    target_name: str
    force: bool
    act_as: Optional[ActAs] = None
    #: Which scope this operation narrows: the namespace base, or an overlay
    #: at the caller's effective space. See :class:`SchemaScope`.
    #:
    #: A narrowing reaches exactly the declarations the named scope made.
    #: Dropping at the base leaves every space's own overlay standing;
    #: dropping in a space leaves the tenant's base standing, because a space
    #: may not narrow vocabulary its siblings resolve.
    #:
    #: ALWAYS ON THE WIRE -- never skipped. The server declares it the same
    #: way, so a client that omits it sends a map the server cannot decode.
    scope: int = SchemaScope.NAMESPACE

    def to_map(self) -> dict[str, Any]:
        m = {
            "namespace": self.namespace,
            "target_kind": self.target_kind,
            "target_name": self.target_name,
            "force": self.force,
        }
        if self.act_as is not None:
            m["act_as"] = self.act_as.to_map()
        # ``scope`` follows ``act_as``, always present (never skipped).
        m["scope"] = self.scope
        return m

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> SchemaDropRequest:
        act_as = m.get("act_as")
        return cls(
            _wire_str(m["namespace"], "namespace"),
            _wire_uint(m["target_kind"], "target_kind", 8),
            _wire_str(m["target_name"], "target_name"),
            _wire_bool(m["force"], "force"),
            None if act_as is None else ActAs.from_map(act_as),
            _wire_enum(m["scope"], SchemaScope),
        )


@dataclass
class SchemaDropResponse:
    """SCHEMA_DROP_RESP (``0x01A5``).

    ``schema_version`` is the new active version after the narrow, or ``0`` when
    nothing was dropped or the drop was rejected. ``dropped`` is ``True`` only
    when a declared row was actually removed. ``live_rows`` is the count of live
    rows found referencing the target — non-zero with ``dropped == False`` means
    the drop was refused for lack of ``force``.
    """

    namespace: str
    schema_version: int
    target_kind: int
    target_name: str
    dropped: bool
    live_rows: int
    validation_errors: list[SchemaValidationError]

    def to_map(self) -> dict[str, Any]:
        return {
            "namespace": self.namespace,
            "schema_version": self.schema_version,
            "target_kind": self.target_kind,
            "target_name": self.target_name,
            "dropped": self.dropped,
            "live_rows": self.live_rows,
            "validation_errors": [e.to_map() for e in self.validation_errors],
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> SchemaDropResponse:
        return cls(
            _wire_str(m["namespace"], "namespace"),
            _wire_uint(m["schema_version"], "schema_version", 32),
            _wire_uint(m["target_kind"], "target_kind", 8),
            _wire_str(m["target_name"], "target_name"),
            _wire_bool(m["dropped"], "dropped"),
            _wire_uint(m["live_rows"], "live_rows", 32),
            [SchemaValidationError.from_map(e) for e in m.get("validation_errors", [])],
        )


@dataclass
class SchemaReplaceRequest:
    """SCHEMA_REPLACE (``0x0127``). Destructive namespace swap.

    Unlike :class:`SchemaUploadRequest`, which merges, this DROPS every declared
    row in the namespace before the new document lands. Entities whose type
    disappears survive as orphans — readable as plain memories, no longer
    enriched from the typed-graph tables.

    ``force_drop_existing`` MUST be ``True``; the server rejects ``False`` with
    ``InvalidRequest``. It is deliberately not defaulted, so the irreversible
    intent is written at the call site.
    """

    schema_document: str
    force_drop_existing: bool
    act_as: Optional[ActAs] = None
    #: Which scope this operation narrows: the namespace base, or an overlay
    #: at the caller's effective space. See :class:`SchemaScope`.
    #:
    #: A narrowing reaches exactly the declarations the named scope made.
    #: Dropping at the base leaves every space's own overlay standing;
    #: dropping in a space leaves the tenant's base standing, because a space
    #: may not narrow vocabulary its siblings resolve.
    #:
    #: ALWAYS ON THE WIRE -- never skipped. The server declares it the same
    #: way, so a client that omits it sends a map the server cannot decode.
    scope: int = SchemaScope.NAMESPACE

    def to_map(self) -> dict[str, Any]:
        m = {
            "schema_document": self.schema_document,
            "force_drop_existing": self.force_drop_existing,
        }
        if self.act_as is not None:
            m["act_as"] = self.act_as.to_map()
        # ``scope`` follows ``act_as``, always present (never skipped).
        m["scope"] = self.scope
        return m

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> SchemaReplaceRequest:
        act_as = m.get("act_as")
        return cls(
            _wire_str(m["schema_document"], "schema_document"),
            _wire_bool(m["force_drop_existing"], "force_drop_existing"),
            None if act_as is None else ActAs.from_map(act_as),
            _wire_enum(m["scope"], SchemaScope),
        )


@dataclass
class SchemaReplaceResponse:
    """SCHEMA_REPLACE_RESP (``0x01A7``).

    ``dropped_count`` is how many declared rows were removed before the new
    schema took effect — the number a caller needs to understand what the swap
    destroyed. ``schema_version`` is always greater than the pre-replace one.
    """

    namespace: str
    schema_version: int
    dropped_count: int
    validation_errors: list[SchemaValidationError]

    def to_map(self) -> dict[str, Any]:
        return {
            "namespace": self.namespace,
            "schema_version": self.schema_version,
            "dropped_count": self.dropped_count,
            "validation_errors": [e.to_map() for e in self.validation_errors],
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> SchemaReplaceResponse:
        return cls(
            _wire_str(m["namespace"], "namespace"),
            _wire_uint(m["schema_version"], "schema_version", 32),
            _wire_uint(m["dropped_count"], "dropped_count", 32),
            [SchemaValidationError.from_map(e) for e in m.get("validation_errors", [])],
        )


@dataclass
class CancelStreamRequest:
    """CANCEL_STREAM (``0x0050``). Stop an in-flight stream.

    ``target_stream_id`` names the stream to stop; the request itself travels on
    a DIFFERENT stream id so it does not queue behind the frames it is
    cancelling. ``reason`` is ``"ClientUnneeded"``, ``"Timeout"``, or
    ``{"Other": "<text>"}`` — the CBOR shape of Brain's ``CancellationReason``
    enum, where unit variants are bare strings and the payload variant is a
    single-key map.
    """

    target_stream_id: int
    reason: object = "ClientUnneeded"

    def to_map(self) -> dict[str, Any]:
        return {"target_stream_id": self.target_stream_id, "reason": self.reason}

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> CancelStreamRequest:
        return cls(
            _wire_uint(m["target_stream_id"], "target_stream_id", 32),
            _wire_tagged(
                m.get("reason", "ClientUnneeded"),
                "reason",
                ("ClientUnneeded", "Timeout"),
                {"Other": _wire_str},
            ),
        )


@dataclass
class CancelStreamAck:
    """CANCEL_STREAM_ACK (``0x00D0``)."""

    target_stream_id: int
    cancelled_at_unix_nanos: int

    def to_map(self) -> dict[str, Any]:
        return {
            "target_stream_id": self.target_stream_id,
            "cancelled_at_unix_nanos": self.cancelled_at_unix_nanos,
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> CancelStreamAck:
        return cls(
            _wire_uint(m["target_stream_id"], "target_stream_id", 32),
            _wire_uint(m["cancelled_at_unix_nanos"], "cancelled_at_unix_nanos", 64),
        )


@dataclass
class SchemaUploadResponse:
    """SCHEMA_UPLOAD_RESP (``0x01A0``). The resolved namespace, schema revision and validation errors."""

    namespace: str
    schema_version: int
    validation_errors: list[SchemaValidationError]

    def to_map(self) -> dict[str, Any]:
        return {
            "namespace": self.namespace,
            "schema_version": self.schema_version,
            "validation_errors": [e.to_map() for e in self.validation_errors],
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> SchemaUploadResponse:
        _closed_map(m, "namespace", "schema_version", "validation_errors")
        return cls(
            _wire_str(m["namespace"], "namespace"),
            _wire_uint(m["schema_version"], "schema_version", 32),
            [SchemaValidationError.from_map(e) for e in m["validation_errors"]],
        )


@dataclass
class TimeRange:
    """An optional-bounded time window (unix-ms from/to) used as a query filter."""

    from_unix_ms: Optional[int]
    to_unix_ms: Optional[int]

    def to_map(self) -> dict[str, Any]:
        return {"from_unix_ms": self.from_unix_ms, "to_unix_ms": self.to_unix_ms}

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> TimeRange:
        return cls(
            _wire_optional(m["from_unix_ms"], "from_unix_ms", _wire_uint, 64),
            _wire_optional(m["to_unix_ms"], "to_unix_ms", _wire_uint, 64),
        )


@dataclass
class FusionConfig:
    """RRF fusion tuning for a query — the ``k`` constant and per-retriever semantic/lexical/graph weights."""

    k: int
    semantic_weight: float  # f32
    lexical_weight: float  # f32
    graph_weight: float  # f32

    def to_map(self) -> dict[str, Any]:
        return {
            "k": self.k,
            "semantic_weight": round_f32(self.semantic_weight),
            "lexical_weight": round_f32(self.lexical_weight),
            "graph_weight": round_f32(self.graph_weight),
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> FusionConfig:
        return cls(
            _wire_uint(m["k"], "k", 32),
            _wire_float(m["semantic_weight"], "semantic_weight"),
            _wire_float(m["lexical_weight"], "lexical_weight"),
            _wire_float(m["graph_weight"], "graph_weight"),
        )


@dataclass
class RetrieverSelection:
    """Externally-tagged routing: ``"Auto"`` unit string, or
    ``{"Explicit": ["Semantic", ...]}``.

    The retrievers are **variant-name strings**, not integers. The server
    declares ``RetrieverWire`` with plain ``serde::Serialize`` and
    ``#[repr(u8)]``; serde ignores ``repr`` and emits the variant name. The
    ``repr`` attribute is a Rust memory-layout hint and says nothing about the
    encoding — reading it as one is how this previously sent integers, which the
    server cannot deserialize.

    Response-side :class:`RetrieverName` values are integers encoded with
    ``serde_repr``.
    """

    variant: str
    # Variant-name strings, per the note above -- NOT integers.
    value: Optional[list[str]] = None

    @classmethod
    def auto(cls) -> RetrieverSelection:
        return cls("Auto")

    @classmethod
    def explicit(cls, retrievers: list[str]) -> RetrieverSelection:
        """``retrievers`` are :class:`Retriever` name strings."""
        return cls("Explicit", list(retrievers))

    def to_cbor_value(self) -> Union[str, dict[str, Any]]:
        if self.variant == "Auto":
            return "Auto"
        return {"Explicit": list(self.value) if isinstance(self.value, list) else []}

    @classmethod
    def from_cbor_value(cls, v: object) -> RetrieverSelection:
        if v == "Auto":
            return cls("Auto")
        if isinstance(v, dict):
            # `str`, not `int`: see the class docstring. Coercing these to
            # integers is the exact bug that note exists to prevent, and the
            # `req_query_explain` / `req_query_trace` corpus vectors catch it.
            return cls("Explicit", [str(x) for x in v["Explicit"]])
        raise ValueError(f"unknown retriever selection {v!r}")


@dataclass
class QueryRequest:
    """Typed-graph query payload fusing the three retrievers: the cue text, optional entity anchor, kind/predicate/time/confidence filters, retriever selection, and fusion config. RECALL is the sole primary read verb; this payload is no longer a standalone op and is now carried only inside QUERY_EXPLAIN / QUERY_TRACE."""

    text: str
    entity_anchor: Optional[bytes]
    kind_filter: list[int]  # Vec<u8> -> array of ints
    predicate_filter: list[str]
    # Sessions to scope the query to; None or empty = no restriction (every
    # session in the caller's space). Mirrors RecallRequest.session_filter.
    session_filter: Optional[list[int]]
    time_filter: Optional[TimeRange]
    as_of_record_time_unix_nanos: Optional[int]
    confidence_min: Optional[float]  # f32 or None
    include_tombstoned: bool
    include_superseded: bool
    limit: int
    retrievers: RetrieverSelection
    fusion_config: Optional[FusionConfig]

    def to_map(self) -> dict[str, Any]:
        return {
            "text": self.text,
            "entity_anchor": self.entity_anchor,
            "kind_filter": list(self.kind_filter),
            "predicate_filter": list(self.predicate_filter),
            "session_filter": (None if self.session_filter is None else list(self.session_filter)),
            "time_filter": None if self.time_filter is None else self.time_filter.to_map(),
            "as_of_record_time_unix_nanos": self.as_of_record_time_unix_nanos,
            "confidence_min": (
                None if self.confidence_min is None else round_f32(self.confidence_min)
            ),
            "include_tombstoned": self.include_tombstoned,
            "include_superseded": self.include_superseded,
            "limit": self.limit,
            "retrievers": self.retrievers.to_cbor_value(),
            "fusion_config": None if self.fusion_config is None else self.fusion_config.to_map(),
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> QueryRequest:
        return cls(
            _wire_str(m["text"], "text"),
            _wire_optional(m["entity_anchor"], "entity_anchor", _wire_uuid),
            list(_wire_bytes(m["kind_filter"], "kind_filter")),
            _wire_list(m["predicate_filter"], "predicate_filter", _wire_str),
            None
            if m["session_filter"] is None
            else _wire_optional(m["session_filter"], "session_filter", _wire_list, _wire_uint, 64),
            None if m["time_filter"] is None else TimeRange.from_map(m["time_filter"]),
            _wire_optional(
                m["as_of_record_time_unix_nanos"], "as_of_record_time_unix_nanos", _wire_uint, 64
            ),
            _wire_optional(m["confidence_min"], "confidence_min", _wire_float),
            _wire_bool(m["include_tombstoned"], "include_tombstoned"),
            _wire_bool(m["include_superseded"], "include_superseded"),
            _wire_uint(m["limit"], "limit", 32),
            RetrieverSelection.from_cbor_value(m["retrievers"]),
            None if m["fusion_config"] is None else FusionConfig.from_map(m["fusion_config"]),
        )


@dataclass
class MaterializeProceduralRequest:
    """MATERIALIZE_PROCEDURAL (``0x0164``). Assemble a procedural-memory system block for a space: session filter, top-k, confidence floor, and category selection."""

    space_id: bytes  # 16-byte byte string (derived storage id)
    session_filter: Optional[list[int]]  # subset of session ids, or None for all
    top_k: int
    min_confidence: float  # f32
    categories: list[str]

    # Effective identity this materialization runs as. Omitted from the CBOR map
    # when None so the common single-tenant path stays byte-identical.
    act_as: Optional[ActAs] = None

    def to_map(self) -> dict[str, Any]:
        m: dict[str, Any] = {
            "space_id": self.space_id,
            "session_filter": (None if self.session_filter is None else list(self.session_filter)),
            "top_k": self.top_k,
            "min_confidence": round_f32(self.min_confidence),
            "categories": list(self.categories),
        }
        if self.act_as is not None:
            m["act_as"] = self.act_as.to_map()
        return m

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> MaterializeProceduralRequest:
        act_as = m.get("act_as")
        return cls(
            _wire_uuid(m["space_id"], "space_id"),
            None
            if m["session_filter"] is None
            else _wire_optional(m["session_filter"], "session_filter", _wire_list, _wire_uint, 64),
            _wire_uint(m["top_k"], "top_k", 32),
            _wire_float(m["min_confidence"], "min_confidence"),
            _wire_list(m["categories"], "categories", _wire_str),
            None if act_as is None else ActAs.from_map(act_as),
        )


@dataclass
class MaterializeProceduralResponse:
    """MATERIALIZE_PROCEDURAL_RESP (``0x01E4``). The rendered system block, the statement ids it drew on, the candidate count, and whether budget trimmed it."""

    system_block: str
    statement_ids: list[bytes]  # list of 16-byte byte strings
    total_candidates: int
    trimmed_by_budget: bool

    def to_map(self) -> dict[str, Any]:
        return {
            "system_block": self.system_block,
            "statement_ids": list(self.statement_ids),
            "total_candidates": self.total_candidates,
            "trimmed_by_budget": self.trimmed_by_budget,
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> MaterializeProceduralResponse:
        return cls(
            _wire_str(m["system_block"], "system_block"),
            _wire_list(m["statement_ids"], "statement_ids", _wire_uuid),
            _wire_uint(m["total_candidates"], "total_candidates", 32),
            _wire_bool(m["trimmed_by_budget"], "trimmed_by_budget"),
        )


# ===========================================================================
# LINK / UNLINK.
# ===========================================================================


@dataclass
class LinkRequest:
    """LINK (``0x0025``). Add a directed edge between two memories: source, target, kind, weight, plus idempotency and txn ids."""

    source: int  # u128 MemoryId
    target: int  # u128 MemoryId
    kind: int
    weight: float  # f32
    txn_id: Optional[bytes]
    # Effective identity this link runs as. Omitted from the CBOR map when
    # None so the common single-tenant path stays byte-identical.
    act_as: Optional[ActAs] = None

    def to_map(self) -> dict[str, Any]:
        m: dict[str, Any] = {
            "source": self.source,
            "target": self.target,
            "kind": self.kind,
            "weight": round_f32(self.weight),
            "txn_id": self.txn_id,
        }
        if self.act_as is not None:
            m["act_as"] = self.act_as.to_map()
        return m

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> LinkRequest:
        act_as = m.get("act_as")
        return cls(
            _wire_uint(m["source"], "source", 128),
            _wire_uint(m["target"], "target", 128),
            _wire_enum(m["kind"], EdgeKind),
            _wire_float(m["weight"], "weight"),
            _wire_optional(m["txn_id"], "txn_id", _wire_uuid),
            None if act_as is None else ActAs.from_map(act_as),
        )


@dataclass
class LinkResponse:
    """LINK_RESP (``0x00A5``). The created edge's endpoints, kind, weight, creation time, and whether it already existed."""

    source: int
    target: int
    kind: int
    weight: float  # f32
    created_at_unix_nanos: int
    already_existed: bool

    def to_map(self) -> dict[str, Any]:
        return {
            "source": self.source,
            "target": self.target,
            "kind": self.kind,
            "weight": round_f32(self.weight),
            "created_at_unix_nanos": self.created_at_unix_nanos,
            "already_existed": self.already_existed,
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> LinkResponse:
        return cls(
            _wire_uint(m["source"], "source", 128),
            _wire_uint(m["target"], "target", 128),
            _wire_enum(m["kind"], EdgeKind),
            _wire_float(m["weight"], "weight"),
            _wire_uint(m["created_at_unix_nanos"], "created_at_unix_nanos", 64),
            _wire_bool(m["already_existed"], "already_existed"),
        )


@dataclass
class UnlinkRequest:
    """UNLINK (``0x0026``). Remove the edge of a given kind between two memories, with idempotency and txn ids."""

    source: int
    target: int
    kind: int
    txn_id: Optional[bytes]
    # Effective identity this unlink runs as. Omitted from the CBOR map when
    # None so the common single-tenant path stays byte-identical.
    act_as: Optional[ActAs] = None

    def to_map(self) -> dict[str, Any]:
        m: dict[str, Any] = {
            "source": self.source,
            "target": self.target,
            "kind": self.kind,
            "txn_id": self.txn_id,
        }
        if self.act_as is not None:
            m["act_as"] = self.act_as.to_map()
        return m

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> UnlinkRequest:
        act_as = m.get("act_as")
        return cls(
            _wire_uint(m["source"], "source", 128),
            _wire_uint(m["target"], "target", 128),
            _wire_enum(m["kind"], EdgeKind),
            _wire_optional(m["txn_id"], "txn_id", _wire_uuid),
            None if act_as is None else ActAs.from_map(act_as),
        )


@dataclass
class UnlinkResponse:
    """UNLINK_RESP (``0x00A6``). The targeted edge's endpoints and kind, and whether it was actually removed."""

    source: int
    target: int
    kind: int
    removed: bool

    def to_map(self) -> dict[str, Any]:
        return {
            "source": self.source,
            "target": self.target,
            "kind": self.kind,
            "removed": self.removed,
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> UnlinkResponse:
        return cls(
            _wire_uint(m["source"], "source", 128),
            _wire_uint(m["target"], "target", 128),
            _wire_enum(m["kind"], EdgeKind),
            _wire_bool(m["removed"], "removed"),
        )


# ===========================================================================
# PLAN.
# ===========================================================================


class PlanStrategy:
    """The search strategy requested for PLAN, as its on-wire integer discriminant."""

    AUTO = 0
    A_STAR = 1
    MCTS = 2
    ATTRACTOR_ROLLOUT = 3


class PlanStatus:
    """The terminal outcome of a PLAN run, as its on-wire integer discriminant."""

    GOAL_REACHED = 0
    BUDGET_EXHAUSTED = 1
    NO_PATH_FOUND = 2
    CANCELLED = 3


@dataclass
class PlanState:
    """Externally-tagged plan endpoint: ``{"ByMemoryId": u128}``,
    ``{"ByText": "..."}``, or ``{"ByVector": {"offset": u32, "dim": u16}}``.
    """

    variant: str
    value: object

    @classmethod
    def by_memory_id(cls, memory_id: int) -> PlanState:
        return cls("ByMemoryId", memory_id)

    @classmethod
    def by_text(cls, text: str) -> PlanState:
        return cls("ByText", text)

    @classmethod
    def by_vector(cls, offset: int, dim: int) -> PlanState:
        return cls("ByVector", {"offset": offset, "dim": dim})

    def to_cbor_value(self) -> object:
        return {self.variant: self.value}

    @classmethod
    def from_cbor_value(cls, v: dict) -> PlanState:
        ((variant, value),) = v.items()
        if variant == "ByVector":
            return cls("ByVector", {"offset": value["offset"], "dim": value["dim"]})
        return cls(variant, value)


@dataclass
class TransitionKind:
    """Externally-tagged transition kind: unit variants ``"Initial"`` /
    ``"Causal"`` / ``"Temporal"`` / ``"Similarity"`` encode as strings;
    ``Other(str)`` encodes as ``{"Other": "..."}``.
    """

    variant: str
    value: object = None

    @classmethod
    def other(cls, label: str) -> TransitionKind:
        return cls("Other", label)

    def to_cbor_value(self) -> object:
        if self.variant == "Other":
            return {"Other": self.value}
        return self.variant

    @classmethod
    def from_cbor_value(cls, v: object) -> TransitionKind:
        if isinstance(v, dict):
            ((variant, value),) = v.items()
            return cls(str(variant), value)
        if isinstance(v, str):
            return cls(v)
        raise ValueError(f"unknown TransitionKind cbor {v!r}")


@dataclass
class PlanBudget:
    """Search-cost bounds for a plan: max steps, wall-time, and branches explored."""

    max_steps: int
    max_wall_time_ms: int
    max_branches_explored: int

    def to_map(self) -> dict[str, Any]:
        return {
            "max_steps": self.max_steps,
            "max_wall_time_ms": self.max_wall_time_ms,
            "max_branches_explored": self.max_branches_explored,
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> PlanBudget:
        return cls(
            _wire_uint(m["max_steps"], "max_steps", 32),
            _wire_uint(m["max_wall_time_ms"], "max_wall_time_ms", 32),
            _wire_uint(m["max_branches_explored"], "max_branches_explored", 32),
        )


@dataclass
class PlanRequest:
    """PLAN (``0x0022``). Search for a memory path from ``start`` to ``goal`` under a budget, with an optional strategy hint, session filter, and idempotency/txn ids."""

    start: PlanState
    goal: PlanState
    budget: PlanBudget
    strategy_hint: Optional[int]
    session_filter: Optional[list[int]]
    txn_id: Optional[bytes]
    # Opt-in per-stage observability. Always present on the wire (defaults to
    # False); when True the final PLAN_RESP frame carries a populated
    # ``trace: PlanTrace`` describing every node the bidirectional BFS
    # visited (in both directions) and every meeting point found, including
    # the ones dropped by the ``max_paths`` cap. Mirrors ``RecallRequest.trace``.
    trace: bool = False
    # Effective identity this plan runs as. Omitted from the CBOR map when
    # None so the common single-tenant path stays byte-identical.
    act_as: Optional[ActAs] = None

    def to_map(self) -> dict[str, Any]:
        m: dict[str, Any] = {
            "start": self.start.to_cbor_value(),
            "goal": self.goal.to_cbor_value(),
            "budget": self.budget.to_map(),
            "strategy_hint": self.strategy_hint,
            "session_filter": (None if self.session_filter is None else list(self.session_filter)),
            "txn_id": self.txn_id,
            "trace": self.trace,
        }
        if self.act_as is not None:
            m["act_as"] = self.act_as.to_map()
        return m

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> PlanRequest:
        act_as = m.get("act_as")
        return cls(
            PlanState.from_cbor_value(m["start"]),
            PlanState.from_cbor_value(m["goal"]),
            PlanBudget.from_map(m["budget"]),
            None if m["strategy_hint"] is None else _wire_enum(m["strategy_hint"], PlanStrategy),
            None
            if m["session_filter"] is None
            else _wire_optional(m["session_filter"], "session_filter", _wire_list, _wire_uint, 64),
            _wire_optional(m["txn_id"], "txn_id", _wire_uuid),
            _wire_bool(m.get("trace", False), "trace"),
            None if act_as is None else ActAs.from_map(act_as),
        )


@dataclass
class PlanStep:
    """One step in a returned plan: its index, the memory, how the step was reached (transition kind), confidence, and estimated distance to goal."""

    step_index: int
    memory_id: int  # u128
    text: str
    transition_kind: TransitionKind
    confidence: float  # f32
    estimated_distance_to_goal: float  # f32

    def to_map(self) -> dict[str, Any]:
        return {
            "step_index": self.step_index,
            "memory_id": self.memory_id,
            "text": self.text,
            "transition_kind": self.transition_kind.to_cbor_value(),
            "confidence": round_f32(self.confidence),
            "estimated_distance_to_goal": round_f32(self.estimated_distance_to_goal),
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> PlanStep:
        return cls(
            _wire_uint(m["step_index"], "step_index", 32),
            _wire_uint(m["memory_id"], "memory_id", 128),
            _wire_str(m["text"], "text"),
            TransitionKind.from_cbor_value(m["transition_kind"]),
            _wire_float(m["confidence"], "confidence"),
            _wire_float(m["estimated_distance_to_goal"], "estimated_distance_to_goal"),
        )


@dataclass
class PlanResponseFrame:
    """PLAN_RESP (``0x00A2``), one streamed frame. The plan steps in this frame, the final flag, and the terminal plan status."""

    steps: list[PlanStep]
    is_final: bool
    plan_status: Optional[int]
    # Per-stage bidirectional-search trace, present only on the final frame
    # and only when the request set ``trace = True``; omitted from the CBOR
    # map otherwise. Mirrors ``RecallResponseFrame.trace``.
    trace: Optional[PlanTrace] = None

    def to_map(self) -> dict[str, Any]:
        m: dict[str, Any] = {
            "steps": [s.to_map() for s in self.steps],
            "is_final": self.is_final,
            "plan_status": self.plan_status,
        }
        if self.trace is not None:
            m["trace"] = self.trace.to_map()
        return m

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> PlanResponseFrame:
        trace = m.get("trace")
        return cls(
            [PlanStep.from_map(s) for s in m["steps"]],
            _wire_bool(m["is_final"], "is_final"),
            None if m["plan_status"] is None else _wire_enum(m["plan_status"], PlanStatus),
            None if trace is None else PlanTrace.from_map(trace),
        )


# ===========================================================================
# PLAN trace (opt-in per-stage bidirectional-search observability).
# ===========================================================================


class PlanTraceDirection:
    """Which direction of the bidirectional BFS a ``PlanTraceNode`` was visited from, as its on-wire integer discriminant."""

    FORWARD = 0
    BACKWARD = 1


@dataclass
class PlanTraceNode:
    """One node the bidirectional BFS visited, from either direction: its
    memory, direction, depth, the edge it was reached through (``None`` for
    a root), and the goal-proximity alignment score when one was computed."""

    memory_id: int  # u128
    text: str
    direction: int  # PlanTraceDirection
    depth: int
    parent_edge: Optional[int]  # WireMemoryId or None
    alignment_score: Optional[float]  # f32 or None

    def to_map(self) -> dict[str, Any]:
        return {
            "memory_id": self.memory_id,
            "text": self.text,
            "direction": self.direction,
            "depth": self.depth,
            "parent_edge": self.parent_edge,
            "alignment_score": (
                None if self.alignment_score is None else round_f32(self.alignment_score)
            ),
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> PlanTraceNode:
        return cls(
            _wire_uint(m["memory_id"], "memory_id", 128),
            _wire_str(m["text"], "text"),
            _wire_enum(m["direction"], PlanTraceDirection),
            _wire_uint(m["depth"], "depth", 32),
            _wire_optional(m["parent_edge"], "parent_edge", _wire_uint, 128),
            _wire_optional(m["alignment_score"], "alignment_score", _wire_float),
        )


@dataclass
class PlanTraceMeetingPoint:
    """One meeting point the bidirectional BFS found where the forward and
    backward frontiers connected, flagging whether it survived the
    ``max_paths`` cap and contributed a path to the response."""

    memory_id: int  # u128
    text: str
    included_in_result: bool

    def to_map(self) -> dict[str, Any]:
        return {
            "memory_id": self.memory_id,
            "text": self.text,
            "included_in_result": self.included_in_result,
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> PlanTraceMeetingPoint:
        return cls(
            _wire_uint(m["memory_id"], "memory_id", 128),
            _wire_str(m["text"], "text"),
            _wire_bool(m["included_in_result"], "included_in_result"),
        )


@dataclass
class PlanTrace:
    """Per-stage observability for one PLAN (surfaced on the final frame
    when the request set ``trace = True``): every node the bidirectional BFS
    visited in both directions, and every meeting point found (including
    ones dropped by the ``max_paths`` cap)."""

    explored: list[PlanTraceNode]
    meeting_points: list[PlanTraceMeetingPoint]

    def to_map(self) -> dict[str, Any]:
        return {
            "explored": [n.to_map() for n in self.explored],
            "meeting_points": [p.to_map() for p in self.meeting_points],
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> PlanTrace:
        return cls(
            [PlanTraceNode.from_map(n) for n in m["explored"]],
            [PlanTraceMeetingPoint.from_map(p) for p in m["meeting_points"]],
        )


# ===========================================================================
# REASON.
# ===========================================================================


class ReasonStatus:
    """The terminal outcome of a REASON run, as its on-wire integer discriminant."""

    COMPLETE = 0
    BUDGET_EXHAUSTED = 1
    DEPTH_LIMIT_REACHED = 2
    CANCELLED = 3


@dataclass
class ObservationInput:
    """Externally-tagged: ``{"ByMemoryId": u128}`` or ``{"ByText": "..."}``."""

    variant: str
    value: object

    @classmethod
    def by_memory_id(cls, memory_id: int) -> ObservationInput:
        return cls("ByMemoryId", memory_id)

    @classmethod
    def by_text(cls, text: str) -> ObservationInput:
        return cls("ByText", text)

    def to_cbor_value(self) -> object:
        return {self.variant: self.value}

    @classmethod
    def from_cbor_value(cls, v: dict) -> ObservationInput:
        ((variant, value),) = v.items()
        return cls(variant, value)


@dataclass
class InferenceKind:
    """Externally-tagged: unit variants ``"CausalExplanation"`` /
    ``"EvidenceAccumulation"`` / ``"AnalogicalInference"`` encode as strings;
    ``Other(str)`` encodes as ``{"Other": "..."}``.
    """

    variant: str
    value: object = None

    @classmethod
    def other(cls, label: str) -> InferenceKind:
        return cls("Other", label)

    def to_cbor_value(self) -> object:
        if self.variant == "Other":
            return {"Other": self.value}
        return self.variant

    @classmethod
    def from_cbor_value(cls, v: object) -> InferenceKind:
        if isinstance(v, dict):
            ((variant, value),) = v.items()
            return cls(str(variant), value)
        if isinstance(v, str):
            return cls(v)
        raise ValueError(f"unknown InferenceKind cbor {v!r}")


@dataclass
class ReasonRequest:
    """REASON (``0x0023``). Draw inferences from an observation: the input, search depth, confidence threshold, session filter, inference cap, and wall-time budget."""

    observation: ObservationInput
    depth: int
    confidence_threshold: float  # f32
    session_filter: Optional[list[int]]
    max_inferences: int
    budget_wall_time_ms: int
    txn_id: Optional[bytes]
    # Opt-in per-stage observability. Always present on the wire (defaults to
    # False); when True the final REASON_RESP frame carries a populated
    # ``trace: ReasonTrace`` describing the full base-candidate set, every
    # edge the outward walk considered (and why each was pruned), the
    # un-collapsed per-item score components, and whether topic-alignment
    # centroid computation ran. Mirrors ``RecallRequest.trace``.
    trace: bool = False
    # Effective identity this reason runs as. Omitted from the CBOR map when
    # None so the common single-tenant path stays byte-identical.
    act_as: Optional[ActAs] = None

    def to_map(self) -> dict[str, Any]:
        m: dict[str, Any] = {
            "observation": self.observation.to_cbor_value(),
            "depth": self.depth,
            "confidence_threshold": round_f32(self.confidence_threshold),
            "session_filter": (None if self.session_filter is None else list(self.session_filter)),
            "max_inferences": self.max_inferences,
            "budget_wall_time_ms": self.budget_wall_time_ms,
            "txn_id": self.txn_id,
            "trace": self.trace,
        }
        if self.act_as is not None:
            m["act_as"] = self.act_as.to_map()
        return m

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> ReasonRequest:
        act_as = m.get("act_as")
        return cls(
            ObservationInput.from_cbor_value(m["observation"]),
            _wire_uint(m["depth"], "depth", 32),
            _wire_float(m["confidence_threshold"], "confidence_threshold"),
            None
            if m["session_filter"] is None
            else _wire_optional(m["session_filter"], "session_filter", _wire_list, _wire_uint, 64),
            _wire_uint(m["max_inferences"], "max_inferences", 32),
            _wire_uint(m["budget_wall_time_ms"], "budget_wall_time_ms", 32),
            _wire_optional(m["txn_id"], "txn_id", _wire_uuid),
            _wire_bool(m.get("trace", False), "trace"),
            None if act_as is None else ActAs.from_map(act_as),
        )


@dataclass
class InferenceStep:
    """One inference in a reasoning chain: its index, the claim, supporting and contradicting memories, confidence, and inference kind."""

    step_index: int
    claim: str
    supporting_memories: list[int]  # list of u128
    contradicting_memories: list[int]  # list of u128
    confidence: float  # f32
    inference_kind: InferenceKind

    def to_map(self) -> dict[str, Any]:
        return {
            "step_index": self.step_index,
            "claim": self.claim,
            "supporting_memories": list(self.supporting_memories),
            "contradicting_memories": list(self.contradicting_memories),
            "confidence": round_f32(self.confidence),
            "inference_kind": self.inference_kind.to_cbor_value(),
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> InferenceStep:
        return cls(
            _wire_uint(m["step_index"], "step_index", 32),
            _wire_str(m["claim"], "claim"),
            _wire_list(m["supporting_memories"], "supporting_memories", _wire_uint, 128),
            _wire_list(m["contradicting_memories"], "contradicting_memories", _wire_uint, 128),
            _wire_float(m["confidence"], "confidence"),
            InferenceKind.from_cbor_value(m["inference_kind"]),
        )


@dataclass
class ReasonResponseFrame:
    """REASON_RESP (``0x00A3``), one streamed frame. The inference steps in this frame, the final flag, and the terminal reason status."""

    inferences: list[InferenceStep]
    is_final: bool
    reason_status: Optional[int]
    # Per-stage read-pipeline trace, present only on the final frame and only
    # when the request set ``trace = True``; omitted from the CBOR map
    # otherwise. Mirrors ``RecallResponseFrame.trace``.
    trace: Optional[ReasonTrace] = None

    def to_map(self) -> dict[str, Any]:
        m: dict[str, Any] = {
            "inferences": [i.to_map() for i in self.inferences],
            "is_final": self.is_final,
            "reason_status": self.reason_status,
        }
        if self.trace is not None:
            m["trace"] = self.trace.to_map()
        return m

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> ReasonResponseFrame:
        trace = m.get("trace")
        return cls(
            [InferenceStep.from_map(i) for i in m["inferences"]],
            _wire_bool(m["is_final"], "is_final"),
            None if m["reason_status"] is None else _wire_enum(m["reason_status"], ReasonStatus),
            None if trace is None else ReasonTrace.from_map(trace),
        )


# ===========================================================================
# REASON trace (opt-in per-stage evidence-walk observability).
# ===========================================================================


@dataclass
class ReasonTraceCandidate:
    """One base-candidate hit surfaced in a REASON trace: its memory id, text, and HNSW score."""

    memory_id: int  # u128
    text: str
    score: float  # f32

    def to_map(self) -> dict[str, Any]:
        return {
            "memory_id": self.memory_id,
            "text": self.text,
            "score": round_f32(self.score),
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> ReasonTraceCandidate:
        return cls(
            _wire_uint(m["memory_id"], "memory_id", 128),
            _wire_str(m["text"], "text"),
            _wire_float(m["score"], "score"),
        )


@dataclass
class ReasonTraceBase:
    """The base observation's resolved candidate set, before any evidence walk
    — the full HNSW hit set, not just the subset that seeded the walk —
    together with the hits the stance pass found could not count towards
    either side of the aggregate.

    ``undetermined`` and ``unrelated`` are what distinguish the two ways a
    REASON reaches confidence ``0.0`` with no evidence listed: the topic is
    covered but no agreement could be read, or the space holds nothing on the
    topic at all.
    """

    candidates: list[ReasonTraceCandidate]
    #: Base hits on the observation's topic whose agreement with it could not
    #: be established, because one of the two texts asserts no state the other
    #: can agree or disagree with. A caller may conclude that the topic is
    #: covered here and nothing more — never agreement, and never that the
    #: topic is unknown. Ids only: every one appears in ``candidates``, which
    #: carries its text and score. Empty for a ByMemoryId observation, whose
    #: resolved seed IS the observation and so is never classified against it.
    undetermined: list[int]  # list of u128
    #: Base hits that are not about the observation's topic. They bear on
    #: nothing the observation claims, so a base set that is entirely
    #: unrelated means the space holds no evidence on the topic either way.
    #: Shares ``undetermined``'s id and ByMemoryId rules.
    unrelated: list[int]  # list of u128

    def to_map(self) -> dict[str, Any]:
        return {
            "candidates": [c.to_map() for c in self.candidates],
            "undetermined": list(self.undetermined),
            "unrelated": list(self.unrelated),
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> ReasonTraceBase:
        return cls(
            [ReasonTraceCandidate.from_map(c) for c in m["candidates"]],
            _wire_list(m["undetermined"], "undetermined", _wire_uint, 128),
            _wire_list(m["unrelated"], "unrelated", _wire_uint, 128),
        )


@dataclass
class ReasonTraceEdgeCandidate:
    """One edge the outward evidence walk visited, considered or dropped: the target memory, edge kind, depth, source memory, and raw score."""

    memory_id: int  # u128
    text: str
    edge_kind: int  # EdgeKind
    depth: int
    from_memory_id: int  # u128
    raw_score: float  # f32

    def to_map(self) -> dict[str, Any]:
        return {
            "memory_id": self.memory_id,
            "text": self.text,
            "edge_kind": self.edge_kind,
            "depth": self.depth,
            "from_memory_id": self.from_memory_id,
            "raw_score": round_f32(self.raw_score),
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> ReasonTraceEdgeCandidate:
        return cls(
            _wire_uint(m["memory_id"], "memory_id", 128),
            _wire_str(m["text"], "text"),
            _wire_enum(m["edge_kind"], EdgeKind),
            _wire_uint(m["depth"], "depth", 32),
            _wire_uint(m["from_memory_id"], "from_memory_id", 128),
            _wire_float(m["raw_score"], "raw_score"),
        )


@dataclass
class ReasonTraceIdWithText:
    """A memory id plus its stored text, with no other payload — the shared
    shape for the walk's plain id-dropped buckets (tombstone / visited /
    trim-cap) so an opaque id is never surfaced without the content that
    explains the drop."""

    memory_id: int  # u128
    text: str

    def to_map(self) -> dict[str, Any]:
        return {"memory_id": self.memory_id, "text": self.text}

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> ReasonTraceIdWithText:
        return cls(_wire_uint(m["memory_id"], "memory_id", 128), _wire_str(m["text"], "text"))


@dataclass
class ReasonTraceScoredId:
    """A memory id plus its stored text, paired with the score it was dropped at."""

    memory_id: int  # u128
    text: str
    score: float  # f32

    def to_map(self) -> dict[str, Any]:
        return {
            "memory_id": self.memory_id,
            "text": self.text,
            "score": round_f32(self.score),
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> ReasonTraceScoredId:
        return cls(
            _wire_uint(m["memory_id"], "memory_id", 128),
            _wire_str(m["text"], "text"),
            _wire_float(m["score"], "score"),
        )


@dataclass
class ReasonTraceWalk:
    """Everything the outward evidence walk considered and every reason an
    edge or item was pruned before becoming a surviving ``InferenceStep``."""

    considered: list[ReasonTraceEdgeCandidate]
    dropped_by_edge_kind: list[ReasonTraceEdgeCandidate]
    dropped_by_tombstone: list[ReasonTraceIdWithText]
    dropped_by_visited: list[ReasonTraceIdWithText]
    dropped_by_confidence: list[ReasonTraceScoredId]
    dropped_by_max_supporting: list[ReasonTraceIdWithText]
    dropped_by_max_contradicting: list[ReasonTraceIdWithText]

    def to_map(self) -> dict[str, Any]:
        return {
            "considered": [c.to_map() for c in self.considered],
            "dropped_by_edge_kind": [c.to_map() for c in self.dropped_by_edge_kind],
            "dropped_by_tombstone": [c.to_map() for c in self.dropped_by_tombstone],
            "dropped_by_visited": [c.to_map() for c in self.dropped_by_visited],
            "dropped_by_confidence": [c.to_map() for c in self.dropped_by_confidence],
            "dropped_by_max_supporting": [c.to_map() for c in self.dropped_by_max_supporting],
            "dropped_by_max_contradicting": [c.to_map() for c in self.dropped_by_max_contradicting],
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> ReasonTraceWalk:
        return cls(
            [ReasonTraceEdgeCandidate.from_map(c) for c in m["considered"]],
            [ReasonTraceEdgeCandidate.from_map(c) for c in m["dropped_by_edge_kind"]],
            [ReasonTraceIdWithText.from_map(c) for c in m["dropped_by_tombstone"]],
            [ReasonTraceIdWithText.from_map(c) for c in m["dropped_by_visited"]],
            [ReasonTraceScoredId.from_map(c) for c in m["dropped_by_confidence"]],
            [ReasonTraceIdWithText.from_map(c) for c in m["dropped_by_max_supporting"]],
            [ReasonTraceIdWithText.from_map(c) for c in m["dropped_by_max_contradicting"]],
        )


@dataclass
class ReasonTraceScoreBreakdown:
    """The un-collapsed multiplicative score components combined into one
    ``InferenceStep.confidence`` value, for one surviving evidence item."""

    memory_id: int  # u128
    text: str
    base_similarity: float  # f32
    decay: float  # f32
    weight_product: float  # f32
    alignment: float  # f32
    # Structural-fit nudge from VSA analogical inference (bind/bundle/
    # analogy_query over the item's statement-graph triple against the
    # observation's own triple). Neutral 1.0 when no triple is resolvable
    # for the item -- a re-rank nudge only, never a gate.
    analogical_fit: float  # f32
    final_score: float  # f32

    def to_map(self) -> dict[str, Any]:
        return {
            "memory_id": self.memory_id,
            "text": self.text,
            "base_similarity": round_f32(self.base_similarity),
            "decay": round_f32(self.decay),
            "weight_product": round_f32(self.weight_product),
            "alignment": round_f32(self.alignment),
            "analogical_fit": round_f32(self.analogical_fit),
            "final_score": round_f32(self.final_score),
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> ReasonTraceScoreBreakdown:
        return cls(
            _wire_uint(m["memory_id"], "memory_id", 128),
            _wire_str(m["text"], "text"),
            _wire_float(m["base_similarity"], "base_similarity"),
            _wire_float(m["decay"], "decay"),
            _wire_float(m["weight_product"], "weight_product"),
            _wire_float(m["alignment"], "alignment"),
            _wire_float(m["analogical_fit"], "analogical_fit"),
            _wire_float(m["final_score"], "final_score"),
        )


@dataclass
class ReasonTraceCentroid:
    """Whether topic-alignment centroid computation ran for this REASON, and
    why not when it didn't (``build_base_centroid`` silently returns
    ``None`` on several paths — singleton base, ``ByText`` observation,
    missing text, embed error)."""

    computed: bool
    skipped_reason: Optional[str]

    def to_map(self) -> dict[str, Any]:
        return {"computed": self.computed, "skipped_reason": self.skipped_reason}

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> ReasonTraceCentroid:
        return cls(
            _wire_bool(m["computed"], "computed"),
            _wire_optional(m["skipped_reason"], "skipped_reason", _wire_str),
        )


@dataclass
class ReasonTrace:
    """Per-stage observability for one REASON (surfaced on the final frame
    when the request set ``trace = True``): the full base-candidate set, the
    outward evidence walk (considered edges + every prune reason), the
    un-collapsed per-item score components, and the centroid outcome."""

    base: ReasonTraceBase
    walk: ReasonTraceWalk
    scoring: list[ReasonTraceScoreBreakdown]
    centroid: ReasonTraceCentroid

    def to_map(self) -> dict[str, Any]:
        return {
            "base": self.base.to_map(),
            "walk": self.walk.to_map(),
            "scoring": [s.to_map() for s in self.scoring],
            "centroid": self.centroid.to_map(),
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> ReasonTrace:
        return cls(
            ReasonTraceBase.from_map(m["base"]),
            ReasonTraceWalk.from_map(m["walk"]),
            [ReasonTraceScoreBreakdown.from_map(s) for s in m["scoring"]],
            ReasonTraceCentroid.from_map(m["centroid"]),
        )


# ===========================================================================
# TXN_BEGIN / TXN_COMMIT / TXN_ABORT.
# ===========================================================================


@dataclass
class TxnBeginRequest:
    """TXN_BEGIN (``0x0040``). Open a transaction under a client-chosen id, with a timeout."""

    txn_id: bytes
    timeout_seconds: int
    # Effective identity every write buffered in this transaction commits as.
    # Delegation is fixed at begin. Commit and abort may restate the same identity.
    act_as: Optional[ActAs] = None

    def to_map(self) -> dict[str, Any]:
        m: dict[str, Any] = {
            "txn_id": self.txn_id,
            "timeout_seconds": self.timeout_seconds,
        }
        if self.act_as is not None:
            m["act_as"] = self.act_as.to_map()
        return m

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> TxnBeginRequest:
        _closed_map(m, "txn_id", "timeout_seconds", "act_as")
        act_as = m.get("act_as")
        return cls(
            _wire_uuid(m["txn_id"], "txn_id"),
            _wire_uint(m["timeout_seconds"], "timeout_seconds", 32),
            None if act_as is None else ActAs.from_map(act_as),
        )


@dataclass
class TxnBeginResponse:
    """TXN_BEGIN_RESP (``0x00C0``). The transaction id, its timeout, and when it started."""

    txn_id: bytes
    timeout_seconds: int
    started_at_unix_nanos: int

    def to_map(self) -> dict[str, Any]:
        return {
            "txn_id": self.txn_id,
            "timeout_seconds": self.timeout_seconds,
            "started_at_unix_nanos": self.started_at_unix_nanos,
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> TxnBeginResponse:
        return cls(
            _wire_uuid(m["txn_id"], "txn_id"),
            _wire_uint(m["timeout_seconds"], "timeout_seconds", 32),
            _wire_uint(m["started_at_unix_nanos"], "started_at_unix_nanos", 64),
        )


@dataclass
class TxnCommitRequest:
    """TXN_COMMIT (``0x0041``). Commit the transaction with the given id."""

    txn_id: bytes
    # Optional selector for the identity fixed at begin.
    act_as: Optional[ActAs] = None

    def to_map(self) -> dict[str, Any]:
        m: dict[str, Any] = {"txn_id": self.txn_id}
        if self.act_as is not None:
            m["act_as"] = self.act_as.to_map()
        return m

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> TxnCommitRequest:
        _closed_map(m, "txn_id", "act_as")
        act_as = m.get("act_as")
        return cls(
            _wire_uuid(m["txn_id"], "txn_id"),
            None if act_as is None else ActAs.from_map(act_as),
        )


@dataclass
class TxnCommitResponse:
    """TXN_COMMIT_RESP (``0x00C1``). The transaction id, commit time, and how many operations were applied."""

    txn_id: bytes
    committed_at_unix_nanos: int
    operations_applied: int

    def to_map(self) -> dict[str, Any]:
        return {
            "txn_id": self.txn_id,
            "committed_at_unix_nanos": self.committed_at_unix_nanos,
            "operations_applied": self.operations_applied,
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> TxnCommitResponse:
        return cls(
            _wire_uuid(m["txn_id"], "txn_id"),
            _wire_uint(m["committed_at_unix_nanos"], "committed_at_unix_nanos", 64),
            _wire_uint(m["operations_applied"], "operations_applied", 32),
        )


@dataclass
class TxnAbortRequest:
    """TXN_ABORT (``0x0042``). Abort the transaction with the given id."""

    txn_id: bytes
    # Optional selector for the identity fixed at begin.
    act_as: Optional[ActAs] = None

    def to_map(self) -> dict[str, Any]:
        m: dict[str, Any] = {"txn_id": self.txn_id}
        if self.act_as is not None:
            m["act_as"] = self.act_as.to_map()
        return m

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> TxnAbortRequest:
        _closed_map(m, "txn_id", "act_as")
        act_as = m.get("act_as")
        return cls(
            _wire_uuid(m["txn_id"], "txn_id"),
            None if act_as is None else ActAs.from_map(act_as),
        )


@dataclass
class TxnAbortResponse:
    """TXN_ABORT_RESP (``0x00C2``). The transaction id and how many operations were discarded."""

    txn_id: bytes
    operations_discarded: int

    def to_map(self) -> dict[str, Any]:
        return {"txn_id": self.txn_id, "operations_discarded": self.operations_discarded}

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> TxnAbortResponse:
        return cls(
            _wire_uuid(m["txn_id"], "txn_id"),
            _wire_uint(m["operations_discarded"], "operations_discarded", 32),
        )


# ===========================================================================
# SUBSCRIBE / UNSUBSCRIBE + the subscription event union.
# ===========================================================================


class EventType:
    """The kind of change a subscription event reports, as its on-wire integer discriminant."""

    # Cognitive events.
    ENCODED = 0
    FORGOTTEN = 1
    RECLAIMED = 2
    KIND_CHANGED = 3
    # Typed-graph events (graph_payload populated).
    ENTITY_CREATED = 16
    ENTITY_UPDATED = 17
    ENTITY_RENAMED = 18
    ENTITY_MERGED = 19
    ENTITY_UNMERGED = 20
    ENTITY_TOMBSTONED = 21
    STATEMENT_CREATED = 22
    STATEMENT_SUPERSEDED = 23
    STATEMENT_TOMBSTONED = 24
    RELATION_CREATED = 25
    RELATION_SUPERSEDED = 26
    SCHEMA_UPDATED = 29
    RELATION_TOMBSTONED = 30
    # Unified-edge change feed (edge_payload populated).
    EDGE_ADDED = 31
    EDGE_REMOVED = 32
    EDGE_SUPERSEDED = 33
    LIFECYCLE = 34
    LAGGED = 35
    SUPERSEDED = 36
    RESTORED = 37


@dataclass
class SimilarityFilter:
    """A subscription filter admitting only memories similar to a reference memory above a threshold."""

    reference_memory_id: int  # u128
    threshold: float  # f32

    def to_map(self) -> dict[str, Any]:
        return {
            "reference_memory_id": self.reference_memory_id,
            "threshold": round_f32(self.threshold),
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> SimilarityFilter:
        return cls(
            _wire_uint(m["reference_memory_id"], "reference_memory_id", 128),
            _wire_float(m["threshold"], "threshold"),
        )


@dataclass
class SubscriptionFilter:
    """The selection filter on a subscription: optional session, kind, similarity and
    memory-id constraints (None = no constraint), and a required space.

    The server accepts only the caller's effective space in ``spaces`` (the
    ``act_as`` target when the subscription carries one) and refuses ``None``,
    an empty list, or any other id: a shard is multi-tenant, so an unfiltered
    feed would carry other tenants' events. Resolve the id with ``derive_space_id``.
    """

    session_filter: Optional[list[int]]
    kinds: Optional[list[int]]
    similar_to: Optional[SimilarityFilter]
    spaces: Optional[list[bytes]]  # the caller's effective space id; None and [] are refused
    memory_ids: Optional[list[int]] = None  # subset of memory ids (u128), or None for all

    def to_map(self) -> dict[str, Any]:
        return {
            "session_filter": None if self.session_filter is None else list(self.session_filter),
            "kinds": None if self.kinds is None else list(self.kinds),
            "similar_to": None if self.similar_to is None else self.similar_to.to_map(),
            "spaces": None if self.spaces is None else list(self.spaces),
            "memory_ids": None if self.memory_ids is None else list(self.memory_ids),
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> SubscriptionFilter:
        return cls(
            None
            if m["session_filter"] is None
            else _wire_optional(m["session_filter"], "session_filter", _wire_list, _wire_uint, 64),
            None
            if m["kinds"] is None
            else [_wire_enum(kind, MemoryKind) for kind in _event_array(m["kinds"])],
            None if m["similar_to"] is None else SimilarityFilter.from_map(m["similar_to"]),
            _wire_optional(m["spaces"], "spaces", _wire_list, _wire_uuid),
            None
            if m.get("memory_ids") is None
            else _wire_optional(m["memory_ids"], "memory_ids", _wire_list, _wire_uint, 128),
        )


def _wire_uint(value: object, name: str, bits: int = 64) -> int:
    if type(value) is not int or not 0 <= value < (1 << bits):
        raise ValueError(f"{name} must be an unsigned {bits}-bit integer")
    return value


def _wire_uuid(value: object, name: str) -> bytes:
    if not isinstance(value, bytes) or len(value) != 16:
        raise ValueError(f"{name} must be a 16-byte identifier")
    return value


class LifecycleStage(IntEnum):
    EXTRACTION = 0
    ENTITY_RESOLUTION = 1
    STATEMENT_INDEXING = 2
    LEXICAL_PUBLICATION = 3
    STATEMENT_VECTORS = 4
    AUTO_EDGES = 5
    TEMPORAL_EDGES = 6
    # The memory's embedding, written after the acknowledgement.
    EMBEDDING = 7


class LifecycleFailureCause(IntEnum):
    PERMANENT_PROVIDER_FAILURE = 0
    RETRY_EXHAUSTED = 1
    PUBLICATION_FAILED = 2
    INVALID_DATA = 3


@dataclass(frozen=True)
class SubscriptionCursor:
    """Exclusive resume position in an exact space generation."""

    generation: bytes
    position: int

    def __post_init__(self) -> None:
        _wire_uuid(self.generation, "generation")
        _wire_uint(self.position, "position")

    def to_map(self) -> dict[str, Any]:
        return {"generation": self.generation, "position": self.position}

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> SubscriptionCursor:
        _closed_map(m, "generation", "position")
        return cls(
            _wire_uuid(m["generation"], "generation"),
            _wire_uint(m["position"], "position", 64),
        )


@dataclass(frozen=True)
class LifecycleObligation:
    stage: LifecycleStage
    item: bytes
    token: int

    def to_map(self) -> dict[str, Any]:
        return {"stage": int(self.stage), "item": self.item, "token": self.token}

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> LifecycleObligation:
        return cls(
            LifecycleStage(_wire_uint(m["stage"], "stage", 8)),
            _wire_uuid(m["item"], "item"),
            _wire_uint(m["token"], "token"),
        )


@dataclass(frozen=True)
class DerivationUsage:
    """Model tokens one derivation attempt spent, as its provider reported them.
    ``prompt_tokens`` counts every input token, cached ones included;
    ``cached_tokens`` the input tokens served from the provider's prompt cache."""

    prompt_tokens: int
    cached_tokens: int
    completion_tokens: int
    reasoning_tokens: int

    def to_map(self) -> dict[str, Any]:
        return {
            "prompt_tokens": self.prompt_tokens,
            "cached_tokens": self.cached_tokens,
            "completion_tokens": self.completion_tokens,
            "reasoning_tokens": self.reasoning_tokens,
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> DerivationUsage:
        _closed_map(m, "prompt_tokens", "cached_tokens", "completion_tokens", "reasoning_tokens")
        return cls(
            _wire_uint(m["prompt_tokens"], "prompt_tokens"),
            _wire_uint(m["cached_tokens"], "cached_tokens"),
            _wire_uint(m["completion_tokens"], "completion_tokens"),
            _wire_uint(m["reasoning_tokens"], "reasoning_tokens"),
        )


@dataclass(frozen=True)
class ExtractionYield:
    """What one extraction verdict derived from its memory. ``dropped`` counts
    the extracted statements and relations the space's schema or merges left
    out. ``usage`` is absent when no model call was made or the provider
    reported no usage."""

    entities: int
    statements: int
    relations: int
    dropped: int
    usage: DerivationUsage | None = None

    def to_map(self) -> dict[str, Any]:
        m: dict[str, Any] = {
            "entities": self.entities,
            "statements": self.statements,
            "relations": self.relations,
            "dropped": self.dropped,
        }
        if self.usage is not None:
            m["usage"] = self.usage.to_map()
        return m

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> ExtractionYield:
        _closed_map(m, "entities", "statements", "relations", "dropped", "usage")
        usage = m.get("usage")
        return cls(
            _wire_uint(m["entities"], "entities", 32),
            _wire_uint(m["statements"], "statements", 32),
            _wire_uint(m["relations"], "relations", 32),
            _wire_uint(m["dropped"], "dropped", 32),
            None if usage is None else DerivationUsage.from_map(_as_map(usage)),
        )


@dataclass(frozen=True)
class LifecycleState:
    state: Literal[
        "accepted",
        "repair_started",
        "queued",
        "started",
        "retrying",
        "completed",
        "skipped",
        "replaced",
        "failed",
        "settled",
        "halted",
        "history_changed",
    ]
    obligation: LifecycleObligation | None = None
    count: int | None = None
    replacement: LifecycleObligation | None = None
    stage: LifecycleStage | None = None
    cause: LifecycleFailureCause | None = None
    ordinal: int | None = None
    # What an extraction verdict derived; present only on an extraction
    # completion. ``count`` stays the obligation's own count.
    extracted: ExtractionYield | None = None

    def to_map(self) -> dict[str, Any]:
        m: dict[str, Any] = {"state": self.state}
        if self.obligation is not None:
            m["obligation"] = self.obligation.to_map()
        if self.count is not None:
            m["count"] = self.count
        if self.extracted is not None:
            m["extracted"] = self.extracted.to_map()
        if self.replacement is not None:
            m["replacement"] = self.replacement.to_map()
        if self.stage is not None:
            m["stage"] = int(self.stage)
        if self.cause is not None:
            m["cause"] = int(self.cause)
        if self.ordinal is not None:
            m["ordinal"] = self.ordinal
        return m

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> LifecycleState:
        state = m["state"]
        if state in ("accepted", "repair_started", "settled"):
            return cls(state)
        if state == "history_changed":
            return cls(state, ordinal=_wire_uint(m["ordinal"], "ordinal", 16))
        if state in ("failed", "halted"):
            return cls(
                state,
                stage=LifecycleStage(_wire_uint(m["stage"], "stage", 8)),
                cause=LifecycleFailureCause(_wire_uint(m["cause"], "cause", 8)),
            )
        if state in ("queued", "started", "retrying", "completed", "skipped", "replaced"):
            obligation = LifecycleObligation.from_map(_as_map(m["obligation"]))
            if state == "completed":
                extracted = m.get("extracted")
                return cls(
                    state,
                    obligation,
                    count=_wire_uint(m["count"], "count"),
                    extracted=None
                    if extracted is None
                    else ExtractionYield.from_map(_as_map(extracted)),
                )
            if state == "replaced":
                return cls(
                    state,
                    obligation,
                    replacement=LifecycleObligation.from_map(_as_map(m["replacement"])),
                )
            return cls(state, obligation)
        raise ValueError(f"unknown lifecycle state {state!r}")


_JournalEventTag = Literal[
    "lifecycle", "lagged", "live_lagged", "superseded", "restored", "forgotten"
]


class _JournalEventMap(TypedDict):
    type: _JournalEventTag
    data: dict[str, Any]


class _JournalEventBody(ABC):
    type: ClassVar[_JournalEventTag]

    @abstractmethod
    def to_map(self) -> dict[str, Any]: ...

    def to_cbor_value(self) -> _JournalEventMap:
        return {"type": self.type, "data": self.to_map()}


@dataclass(frozen=True)
class LifecycleEvent(_JournalEventBody):
    type: ClassVar[_JournalEventTag] = "lifecycle"
    cursor: SubscriptionCursor
    write_lsn: int
    member: int
    attempt: int
    state: LifecycleState
    memory_id: int | None = None

    def to_map(self) -> dict[str, Any]:
        m: dict[str, Any] = {"cursor": self.cursor.to_map()}
        if self.memory_id is not None:
            m["memory_id"] = self.memory_id
        m.update(
            {
                "write_lsn": self.write_lsn,
                "member": self.member,
                "attempt": self.attempt,
                "state": self.state.to_map(),
            }
        )
        return m

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> LifecycleEvent:
        return cls(
            SubscriptionCursor.from_map(_as_map(m["cursor"])),
            _wire_uint(m["write_lsn"], "write_lsn"),
            _wire_uint(m["member"], "member", 32),
            _wire_uint(m["attempt"], "attempt"),
            LifecycleState.from_map(_as_map(m["state"])),
            None if m.get("memory_id") is None else _wire_uint(m["memory_id"], "memory_id", 128),
        )


@dataclass(frozen=True)
class LaggedEvent(_JournalEventBody):
    type: ClassVar[_JournalEventTag] = "lagged"
    cursor: SubscriptionCursor
    first_missed: int
    last_missed: int

    def to_map(self) -> dict[str, Any]:
        return {
            "cursor": self.cursor.to_map(),
            "first_missed": self.first_missed,
            "last_missed": self.last_missed,
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> LaggedEvent:
        cursor = SubscriptionCursor.from_map(_as_map(m["cursor"]))
        first = _wire_uint(m["first_missed"], "first_missed")
        last = _wire_uint(m["last_missed"], "last_missed")
        if not 0 < first <= last == cursor.position:
            raise ValueError("invalid missed subscription positions")
        return cls(cursor, first, last)


@dataclass(frozen=True)
class LiveLaggedEvent(_JournalEventBody):
    """Live business events lost because the subscriber fell behind its
    shard's live feed. The live feed has no replay: refetch the affected
    state. ``cursor`` is the journal position already reached; no journal
    entry was lost."""

    type: ClassVar[_JournalEventTag] = "live_lagged"
    cursor: SubscriptionCursor
    missed: int

    def to_map(self) -> dict[str, Any]:
        return {"cursor": self.cursor.to_map(), "missed": self.missed}

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> LiveLaggedEvent:
        return cls(
            SubscriptionCursor.from_map(_as_map(m["cursor"])),
            _wire_uint(m["missed"], "missed"),
        )


@dataclass(frozen=True)
class SupersededEvent(_JournalEventBody):
    type: ClassVar[_JournalEventTag] = "superseded"
    cursor: SubscriptionCursor
    memory_id: int
    superseded_by: int

    def to_map(self) -> dict[str, Any]:
        return {
            "cursor": self.cursor.to_map(),
            "memory_id": self.memory_id,
            "superseded_by": self.superseded_by,
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> SupersededEvent:
        return cls(
            cursor=SubscriptionCursor.from_map(_as_map(m["cursor"])),
            memory_id=_wire_uint(m["memory_id"], "memory_id", 128),
            superseded_by=_wire_uint(m["superseded_by"], "superseded_by", 128),
        )


@dataclass(frozen=True)
class RestoredEvent(_JournalEventBody):
    type: ClassVar[_JournalEventTag] = "restored"
    cursor: SubscriptionCursor
    memory_id: int

    def to_map(self) -> dict[str, Any]:
        return {
            "cursor": self.cursor.to_map(),
            "memory_id": self.memory_id,
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> RestoredEvent:
        return cls(
            cursor=SubscriptionCursor.from_map(_as_map(m["cursor"])),
            memory_id=_wire_uint(m["memory_id"], "memory_id", 128),
        )


@dataclass(frozen=True)
class ForgottenEvent(_JournalEventBody):
    type: ClassVar[_JournalEventTag] = "forgotten"
    cursor: SubscriptionCursor
    memory_id: int
    mode: ForgetMode

    def to_map(self) -> dict[str, Any]:
        return {
            "cursor": self.cursor.to_map(),
            "memory_id": self.memory_id,
            "mode": int(self.mode),
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> ForgottenEvent:
        return cls(
            cursor=SubscriptionCursor.from_map(_as_map(m["cursor"])),
            memory_id=_wire_uint(m["memory_id"], "memory_id", 128),
            mode=ForgetMode(_wire_uint(m["mode"], "mode", 8)),
        )


_JournalEvent = Union[
    LifecycleEvent, LaggedEvent, LiveLaggedEvent, SupersededEvent, RestoredEvent, ForgottenEvent
]


# The journal bodies each event type may carry: event type 35 carries either
# lag notice, the journal-retention gap or the live-feed loss.
_JOURNAL_EVENTS: dict[int, tuple[type[_JournalEvent], ...]] = {
    EventType.LIFECYCLE: (LifecycleEvent,),
    EventType.LAGGED: (LaggedEvent, LiveLaggedEvent),
    EventType.SUPERSEDED: (SupersededEvent,),
    EventType.RESTORED: (RestoredEvent,),
    EventType.FORGOTTEN: (ForgottenEvent,),
}


def _decode_journal(event_type: int, value: object) -> _JournalEvent | None:
    allowed = _JOURNAL_EVENTS.get(event_type)
    if allowed is None and value is None:
        return None
    if allowed is not None:
        journal = _as_map(value)
        for body in allowed:
            if journal["type"] == body.type:
                return body.from_map(_as_map(journal["data"]))
    raise ValueError("journal type does not match subscription event type")


@dataclass
class SubscribeRequest:
    """Open a filtered event stream with history replay and an optional resume cursor."""

    filter: SubscriptionFilter
    include_history: bool
    max_inflight: int
    from_cursor: Optional[SubscriptionCursor] = None
    # Effective identity this subscription runs as, on behalf of the
    # authenticated connection principal. Omitted from the CBOR map when
    # None so the common single-tenant path stays byte-identical.
    act_as: Optional[ActAs] = None

    def to_map(self) -> dict[str, Any]:
        m: dict[str, Any] = {
            "filter": self.filter.to_map(),
            "include_history": self.include_history,
            "from_cursor": None if self.from_cursor is None else self.from_cursor.to_map(),
            "max_inflight": self.max_inflight,
        }
        if self.act_as is not None:
            m["act_as"] = self.act_as.to_map()
        return m

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> SubscribeRequest:
        act_as = m.get("act_as")
        cursor = m.get("from_cursor")
        return cls(
            filter=SubscriptionFilter.from_map(m["filter"]),
            include_history=_wire_bool(m["include_history"], "include_history"),
            max_inflight=_wire_uint(m["max_inflight"], "max_inflight", 32),
            from_cursor=None if cursor is None else SubscriptionCursor.from_map(_as_map(cursor)),
            act_as=None if act_as is None else ActAs.from_map(act_as),
        )


@dataclass
class EdgeEventPayload:
    """The unified-edge change carried by an edge event: typed endpoints, edge-kind tag/byte, relation type and id, weight, superseded id, and origin."""

    from_kind: int  # 0 = Memory, 1 = Entity
    from_id: bytes
    to_kind: int
    to_id: bytes
    edge_kind_tag: int  # 0 = Builtin, 1 = Mentions, 2 = Typed relation
    edge_kind_byte: int
    relation_type_id: Optional[int]
    weight: float  # f32
    relation_id: Optional[bytes]
    superseded_relation_id: Optional[bytes]
    origin: int  # 0 = EXPLICIT, 1 = AUTO_DERIVED

    def to_map(self) -> dict[str, Any]:
        return {
            "from_kind": self.from_kind,
            "from_id": self.from_id,
            "to_kind": self.to_kind,
            "to_id": self.to_id,
            "edge_kind_tag": self.edge_kind_tag,
            "edge_kind_byte": self.edge_kind_byte,
            "relation_type_id": self.relation_type_id,
            "weight": round_f32(self.weight),
            "relation_id": self.relation_id,
            "superseded_relation_id": self.superseded_relation_id,
            "origin": self.origin,
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> EdgeEventPayload:
        return cls(
            _wire_uint(m["from_kind"], "from_kind", 8),
            _wire_uuid(m["from_id"], "from_id"),
            _wire_uint(m["to_kind"], "to_kind", 8),
            _wire_uuid(m["to_id"], "to_id"),
            _wire_uint(m["edge_kind_tag"], "edge_kind_tag", 8),
            _wire_uint(m["edge_kind_byte"], "edge_kind_byte", 8),
            _wire_optional(m["relation_type_id"], "relation_type_id", _wire_uint, 32),
            _wire_float(m["weight"], "weight"),
            _wire_optional(m["relation_id"], "relation_id", _wire_uuid),
            _wire_optional(m["superseded_relation_id"], "superseded_relation_id", _wire_uuid),
            _wire_uint(m["origin"], "origin", 8),
        )


@dataclass
class EntityCreatedEvent:
    """Graph event body for an entity creation: the new entity's id, type, and canonical name."""

    entity_id: bytes
    entity_type_id: int
    canonical_name: str

    def to_map(self) -> dict[str, Any]:
        return {
            "entity_id": self.entity_id,
            "entity_type_id": self.entity_type_id,
            "canonical_name": self.canonical_name,
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> EntityCreatedEvent:
        return cls(
            _wire_uuid(m["entity_id"], "entity_id"),
            _wire_uint(m["entity_type_id"], "entity_type_id", 32),
            _wire_str(m["canonical_name"], "canonical_name"),
        )


@dataclass
class EntityUpdatedEvent:
    """Graph event body for an entity update: id, type, canonical name, and whether its embedding version changed."""

    entity_id: bytes
    entity_type_id: int
    # The entity's canonical name, or None when every subject who named it has
    # been erased. A subscriber keying a display cache on this must key on
    # `entity_id` and treat None as "the name is gone", not as a rename to the
    # empty string.
    canonical_name: Optional[str]
    embedding_version_changed: bool

    def to_map(self) -> dict[str, Any]:
        return {
            "entity_id": self.entity_id,
            "entity_type_id": self.entity_type_id,
            "canonical_name": self.canonical_name,
            "embedding_version_changed": self.embedding_version_changed,
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> EntityUpdatedEvent:
        return cls(
            _wire_uuid(m["entity_id"], "entity_id"),
            _wire_uint(m["entity_type_id"], "entity_type_id", 32),
            _wire_optional(m.get("canonical_name"), "canonical_name", _wire_str),
            _wire_bool(m["embedding_version_changed"], "embedding_version_changed"),
        )


@dataclass
class EntityRenamedEvent:
    """Graph event body for an entity rename: the id, old and new canonical names, and whether the old name became an alias."""

    entity_id: bytes
    # The name the entity carried before the rename, or None when that
    # spelling is no longer readable because every subject who supplied it has
    # been erased.
    old_canonical_name: Optional[str]
    # The name the entity carries after the rename, or None when no readable
    # spelling is left. A subscriber must not fall back to the old name on
    # None: the entity is unnamed, not unchanged.
    new_canonical_name: Optional[str]
    old_moved_to_alias: bool

    def to_map(self) -> dict[str, Any]:
        return {
            "entity_id": self.entity_id,
            "old_canonical_name": self.old_canonical_name,
            "new_canonical_name": self.new_canonical_name,
            "old_moved_to_alias": self.old_moved_to_alias,
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> EntityRenamedEvent:
        return cls(
            _wire_uuid(m["entity_id"], "entity_id"),
            _wire_optional(m.get("old_canonical_name"), "old_canonical_name", _wire_str),
            _wire_optional(m.get("new_canonical_name"), "new_canonical_name", _wire_str),
            _wire_bool(m["old_moved_to_alias"], "old_moved_to_alias"),
        )


@dataclass
class EntityMergedEvent:
    """Graph event body for an entity merge: survivor and merged ids, the audit id, confidence, and how many statements/relations were rerouted."""

    survivor: bytes
    merged: bytes
    audit_id: bytes
    confidence: float  # f32
    statements_rerouted: int
    relations_rerouted: int

    def to_map(self) -> dict[str, Any]:
        return {
            "survivor": self.survivor,
            "merged": self.merged,
            "audit_id": self.audit_id,
            "confidence": round_f32(self.confidence),
            "statements_rerouted": self.statements_rerouted,
            "relations_rerouted": self.relations_rerouted,
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> EntityMergedEvent:
        return cls(
            _wire_uuid(m["survivor"], "survivor"),
            _wire_uuid(m["merged"], "merged"),
            _wire_uuid(m["audit_id"], "audit_id"),
            _wire_float(m["confidence"], "confidence"),
            _wire_uint(m["statements_rerouted"], "statements_rerouted", 32),
            _wire_uint(m["relations_rerouted"], "relations_rerouted", 32),
        )


@dataclass
class EntityUnmergedEvent:
    """Graph event body for an entity unmerge: the restored entity id, the survivor it split from, and the audit id."""

    restored_entity_id: bytes
    from_survivor: bytes
    audit_id: bytes

    def to_map(self) -> dict[str, Any]:
        return {
            "restored_entity_id": self.restored_entity_id,
            "from_survivor": self.from_survivor,
            "audit_id": self.audit_id,
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> EntityUnmergedEvent:
        return cls(
            _wire_uuid(m["restored_entity_id"], "restored_entity_id"),
            _wire_uuid(m["from_survivor"], "from_survivor"),
            _wire_uuid(m["audit_id"], "audit_id"),
        )


@dataclass
class EntityTombstonedEvent:
    """Graph event body for an entity tombstone: the entity id and the reason."""

    entity_id: bytes
    reason: str

    def to_map(self) -> dict[str, Any]:
        return {"entity_id": self.entity_id, "reason": self.reason}

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> EntityTombstonedEvent:
        return cls(_wire_uuid(m["entity_id"], "entity_id"), _wire_str(m["reason"], "reason"))


@dataclass
class StatementCreatedEvent:
    """Graph event body for a statement creation: id, kind, subject, predicate, confidence, and polarity."""

    statement_id: bytes
    kind: int  # 1=Fact, 2=Preference, 3=Event
    subject: bytes
    predicate: str
    confidence: float  # f32
    # Whether the source affirms the statement or denies it.
    polarity: Polarity

    def to_map(self) -> dict[str, Any]:
        return {
            "statement_id": self.statement_id,
            "kind": self.kind,
            "subject": self.subject,
            "predicate": self.predicate,
            "confidence": round_f32(self.confidence),
            "polarity": self.polarity,
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> StatementCreatedEvent:
        return cls(
            _wire_uuid(m["statement_id"], "statement_id"),
            _wire_uint(m["kind"], "kind", 8),
            _wire_uuid(m["subject"], "subject"),
            _wire_str(m["predicate"], "predicate"),
            _wire_float(m["confidence"], "confidence"),
            _event_variant(m["polarity"], _polarity_values),
        )


@dataclass
class StatementSupersededEvent:
    """Graph event body for a statement supersession: the old and new statement ids and their chain root."""

    old_statement_id: bytes
    new_statement_id: bytes
    chain_root: bytes

    def to_map(self) -> dict[str, Any]:
        return {
            "old_statement_id": self.old_statement_id,
            "new_statement_id": self.new_statement_id,
            "chain_root": self.chain_root,
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> StatementSupersededEvent:
        return cls(
            _wire_uuid(m["old_statement_id"], "old_statement_id"),
            _wire_uuid(m["new_statement_id"], "new_statement_id"),
            _wire_uuid(m["chain_root"], "chain_root"),
        )


@dataclass
class StatementTombstonedEvent:
    """Graph event body for a statement tombstone: the statement id and the reason."""

    statement_id: bytes
    reason: str

    def to_map(self) -> dict[str, Any]:
        return {"statement_id": self.statement_id, "reason": self.reason}

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> StatementTombstonedEvent:
        return cls(_wire_uuid(m["statement_id"], "statement_id"), _wire_str(m["reason"], "reason"))


@dataclass
class RelationCreatedEvent:
    """Graph event body for a relation creation: the relation id, its type, and its from/to endpoints."""

    relation_id: bytes
    relation_type: str
    from_: bytes
    to: bytes

    def to_map(self) -> dict[str, Any]:
        return {
            "relation_id": self.relation_id,
            "relation_type": self.relation_type,
            "from": self.from_,
            "to": self.to,
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> RelationCreatedEvent:
        return cls(
            _wire_uuid(m["relation_id"], "relation_id"),
            _wire_str(m["relation_type"], "relation_type"),
            _wire_uuid(m["from"], "from"),
            _wire_uuid(m["to"], "to"),
        )


@dataclass
class RelationSupersededEvent:
    """Graph event body for a relation supersession: the old and new relation ids."""

    old_relation_id: bytes
    new_relation_id: bytes

    def to_map(self) -> dict[str, Any]:
        return {
            "old_relation_id": self.old_relation_id,
            "new_relation_id": self.new_relation_id,
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> RelationSupersededEvent:
        return cls(
            _wire_uuid(m["old_relation_id"], "old_relation_id"),
            _wire_uuid(m["new_relation_id"], "new_relation_id"),
        )


@dataclass
class RelationTombstonedEvent:
    """Graph event body for a relation tombstone: the relation id and the reason."""

    relation_id: bytes
    reason: str

    def to_map(self) -> dict[str, Any]:
        return {"relation_id": self.relation_id, "reason": self.reason}

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> RelationTombstonedEvent:
        return cls(_wire_uuid(m["relation_id"], "relation_id"), _wire_str(m["reason"], "reason"))


@dataclass
class SchemaUpdatedEvent:
    """Graph event body for a schema change: the namespace, its from/to versions, ."""

    namespace: str
    from_version: int
    to_version: int

    def to_map(self) -> dict[str, Any]:
        return {
            "namespace": self.namespace,
            "from_version": self.from_version,
            "to_version": self.to_version,
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> SchemaUpdatedEvent:
        return cls(
            _wire_str(m["namespace"], "namespace"),
            _wire_uint(m["from_version"], "from_version", 32),
            _wire_uint(m["to_version"], "to_version", 32),
        )


_GRAPH_EVENT_TYPES = {
    "EntityCreated": EntityCreatedEvent,
    "EntityUpdated": EntityUpdatedEvent,
    "EntityRenamed": EntityRenamedEvent,
    "EntityMerged": EntityMergedEvent,
    "EntityUnmerged": EntityUnmergedEvent,
    "EntityTombstoned": EntityTombstonedEvent,
    "StatementCreated": StatementCreatedEvent,
    "StatementSuperseded": StatementSupersededEvent,
    "StatementTombstoned": StatementTombstonedEvent,
    "RelationCreated": RelationCreatedEvent,
    "RelationSuperseded": RelationSupersededEvent,
    "RelationTombstoned": RelationTombstonedEvent,
    "SchemaUpdated": SchemaUpdatedEvent,
}


@dataclass
class GraphEventPayload:
    """Externally-tagged typed-graph event body, e.g.
    ``{"EntityCreated": {...}}``. ``variant`` names the event kind; ``value``
    is the matching event dataclass.
    """

    variant: str
    # The nested event/stage dataclass; every one of them renders via `to_map`.
    value: _WirePayload

    def to_cbor_value(self) -> dict[str, Any]:
        return {self.variant: self.value.to_map()}

    @classmethod
    def from_cbor_value(cls, v: dict) -> GraphEventPayload:
        ((variant, value),) = v.items()
        body_type = _GRAPH_EVENT_TYPES.get(variant)
        if body_type is None:
            raise ValueError(f"unknown graph event variant {variant!r}")
        return cls(variant, body_type.from_map(value))


@dataclass
class SubscriptionEvent:
    """SUBSCRIBE_EVENT (``0x00B0``) with optional graph, edge or journal data.

    Lifecycle journal events carry write progress.
    """

    event_type: int
    memory_id: int | None  # u128
    session_id: int
    text: str
    kind: int
    salience: float  # f32
    timestamp_unix_nanos: int
    lsn: int
    graph_payload: Optional[GraphEventPayload]
    edge_payload: Optional[EdgeEventPayload]

    journal: _JournalEvent | None = None

    def to_map(self) -> dict[str, Any]:
        m: dict[str, Any] = {"event_type": self.event_type}
        if self.memory_id is not None:
            m["memory_id"] = self.memory_id
        m.update(
            {
                "session_id": self.session_id,
                "text": self.text,
                "kind": self.kind,
                "salience": round_f32(self.salience),
                "timestamp_unix_nanos": self.timestamp_unix_nanos,
                "lsn": self.lsn,
                "graph_payload": (
                    None if self.graph_payload is None else self.graph_payload.to_cbor_value()
                ),
                "edge_payload": None if self.edge_payload is None else self.edge_payload.to_map(),
            }
        )

        if self.journal is not None:
            expected = _JOURNAL_EVENTS.get(self.event_type)
            if expected is None or not isinstance(self.journal, expected):
                raise ValueError("journal type does not match subscription event type")
            m["journal"] = self.journal.to_cbor_value()
        return m

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> SubscriptionEvent:
        event_type = _wire_enum(m["event_type"], EventType)
        if not isinstance(m["text"], str):
            raise TypeError("subscription text must be a string")
        return cls(
            event_type,
            None if m.get("memory_id") is None else _wire_uint(m["memory_id"], "memory_id", 128),
            _wire_uint(m["session_id"], "session_id"),
            _wire_str(m["text"], "text"),
            _wire_enum(m["kind"], MemoryKind),
            _wire_float(m["salience"], "salience"),
            _wire_uint(m["timestamp_unix_nanos"], "timestamp_unix_nanos"),
            _wire_uint(m["lsn"], "lsn"),
            None
            if m["graph_payload"] is None
            else GraphEventPayload.from_cbor_value(m["graph_payload"]),
            None if m["edge_payload"] is None else EdgeEventPayload.from_map(m["edge_payload"]),
            _decode_journal(event_type, m.get("journal")),
        )


@dataclass
class UnsubscribeRequest:
    """UNSUBSCRIBE (``0x0031``). Close the subscription on the given stream id."""

    target_stream_id: int

    def to_map(self) -> dict[str, Any]:
        return {"target_stream_id": self.target_stream_id}

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> UnsubscribeRequest:
        return cls(_wire_uint(m["target_stream_id"], "target_stream_id", 32))


@dataclass
class UnsubscribeResponse:
    """The closed stream id and the last journal cursor delivered, if any."""

    target_stream_id: int
    final_cursor: Optional[SubscriptionCursor] = None

    def to_map(self) -> dict[str, Any]:
        return {
            "target_stream_id": self.target_stream_id,
            "final_cursor": None if self.final_cursor is None else self.final_cursor.to_map(),
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> UnsubscribeResponse:
        cursor = m.get("final_cursor")
        return cls(
            _wire_uint(m["target_stream_id"], "target_stream_id", 32),
            None if cursor is None else SubscriptionCursor.from_map(_as_map(cursor)),
        )


# ===========================================================================
# GET_CAPABILITIES.
# ===========================================================================


@dataclass
class GetCapabilitiesRequest:
    """Capability request, optionally scoped to a delegated identity."""

    act_as: Optional[ActAs] = None

    def to_map(self) -> dict[str, Any]:
        return {} if self.act_as is None else {"act_as": self.act_as.to_map()}

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> GetCapabilitiesRequest:
        act_as = m.get("act_as")
        return cls(None if act_as is None else ActAs.from_map(act_as))


@dataclass
class Capabilities:
    """The live capability set of the connected shard: rerank and extractor-tier flags, the active schema namespaces, and the embedding vector dimension."""

    rerank: bool
    llm_extractor: bool
    classifier_extractor: bool
    pattern_extractor: bool
    schema_namespaces: list[str]
    vector_dim: int

    def to_map(self) -> dict[str, Any]:
        return {
            "rerank": self.rerank,
            "llm_extractor": self.llm_extractor,
            "classifier_extractor": self.classifier_extractor,
            "pattern_extractor": self.pattern_extractor,
            "schema_namespaces": list(self.schema_namespaces),
            "vector_dim": self.vector_dim,
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> Capabilities:
        return cls(
            _wire_bool(m["rerank"], "rerank"),
            _wire_bool(m["llm_extractor"], "llm_extractor"),
            _wire_bool(m["classifier_extractor"], "classifier_extractor"),
            _wire_bool(m["pattern_extractor"], "pattern_extractor"),
            _wire_list(m["schema_namespaces"], "schema_namespaces", _wire_str),
            _wire_uint(m["vector_dim"], "vector_dim", 16),
        )


@dataclass
class GetCapabilitiesResponse:
    """GET_CAPABILITIES_RESP (``0x00B2``). The connected shard's live capability set."""

    capabilities: Capabilities

    def to_map(self) -> dict[str, Any]:
        return {"capabilities": self.capabilities.to_map()}

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> GetCapabilitiesResponse:
        return cls(Capabilities.from_map(m["capabilities"]))


# ===========================================================================
# EXTRACTOR_LIST.
# ===========================================================================


EXTRACTOR_LIST_MAX_LIMIT = 1000
"""Largest ``limit`` one ``EXTRACTOR_LIST_REQ`` may ask for."""


@dataclass
class ExtractorListRequest:
    """EXTRACTOR_LIST (``0x0124``). One page of the extractors the effective scope resolves, by qualified name.

    ``limit`` is validated server-side to ``1..=EXTRACTOR_LIST_MAX_LIMIT``;
    ``cursor`` is empty on the first page, otherwise the prior ``next_cursor``.
    """

    limit: int
    cursor: bytes = b""
    act_as: Optional[ActAs] = None

    def to_map(self) -> dict[str, Any]:
        m: dict[str, Any] = {
            "limit": self.limit,
            "cursor": list(self.cursor),
        }
        if self.act_as is not None:
            m["act_as"] = self.act_as.to_map()
        return m

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> ExtractorListRequest:
        act_as = m.get("act_as")
        return cls(
            limit=_wire_uint(m["limit"], "limit", 32),
            cursor=_wire_bytes(m["cursor"], "cursor"),
            act_as=None if act_as is None else ActAs.from_map(_as_map(act_as)),
        )


@dataclass
class ExtractorListItem:
    """One registered extractor: its id, owning namespace, name, tier kind
    (``0``=pattern, ``1``=classifier, ``2``=llm), the schema version it was
    registered against, and its creation timestamp."""

    extractor_id: int
    namespace: str
    name: str
    kind: int
    schema_version: int
    created_at_unix_nanos: int

    def to_map(self) -> dict[str, Any]:
        return {
            "extractor_id": self.extractor_id,
            "namespace": self.namespace,
            "name": self.name,
            "kind": self.kind,
            "schema_version": self.schema_version,
            "created_at_unix_nanos": self.created_at_unix_nanos,
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> ExtractorListItem:
        return cls(
            _wire_uint(m["extractor_id"], "extractor_id", 32),
            _wire_str(m["namespace"], "namespace"),
            _wire_str(m["name"], "name"),
            _wire_uint(m["kind"], "kind", 8),
            _wire_uint(m["schema_version"], "schema_version", 32),
            _wire_uint(m["created_at_unix_nanos"], "created_at_unix_nanos", 64),
        )


@dataclass
class ExtractorListResponseFrame:
    """EXTRACTOR_LIST_RESP (``0x01A4``). One page of extractors.

    A non-empty ``next_cursor`` means rows may follow; a page can hold fewer
    than ``limit`` rows, even none, and still carry one, so page until it is
    empty.
    """

    items: list[ExtractorListItem]
    next_cursor: bytes

    def to_map(self) -> dict[str, Any]:
        return {
            "items": [i.to_map() for i in self.items],
            "next_cursor": list(self.next_cursor),
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> ExtractorListResponseFrame:
        return cls(
            [ExtractorListItem.from_map(i) for i in m["items"]],
            _wire_bytes(m["next_cursor"], "next_cursor"),
        )


# ===========================================================================
# ENTITY_GET / ENTITY_LIST.
# ===========================================================================


@dataclass
class EntityView:
    """The full stored view of a typed-graph entity: ids, names and aliases, attributes blob, mention count, timestamps, merge target, embedding version, and flags."""

    entity_id: bytes
    entity_type_id: int
    # The entity's open, coarse kind: the detection label key of the evidence
    # that created it (``person``, ``organization``, ``place``, ``thing`` or a
    # user label). None when no labelled evidence created it.
    kind: Optional[str]
    # The entity's canonical name, or None when no readable spelling is left:
    # the name lives on the mentions that supplied it, and every contributing
    # subject has been erased. The row still exists, still has its type, its
    # aliases and its edges; only the name is unrecoverable.
    canonical_name: Optional[str]
    # The folded form of `canonical_name` used for name lookup. None for the
    # same reason `canonical_name` is: there is no readable name to fold.
    normalized_name: Optional[str]
    aliases: list[str]
    attributes_blob: list[int]  # Vec<u8> -> array of ints
    mention_count: int
    # When the entity was first mentioned. An entity row carries no time of
    # its own; this is read from a readable mention, so it is None for the
    # same reason the name is — every contributing subject was erased. Never
    # render None as the epoch: the entity was not created in 1970.
    created_at_unix_nanos: Optional[int]
    # When the entity was last mentioned, read from a readable mention and
    # None when none is readable.
    updated_at_unix_nanos: Optional[int]
    merged_into: bytes  # all-zero when not merged
    embedding_version: int
    flags: int

    def to_map(self) -> dict[str, Any]:
        return {
            "entity_id": self.entity_id,
            "entity_type_id": self.entity_type_id,
            "kind": self.kind,
            "canonical_name": self.canonical_name,
            "normalized_name": self.normalized_name,
            "aliases": list(self.aliases),
            "attributes_blob": list(self.attributes_blob),
            "mention_count": self.mention_count,
            "created_at_unix_nanos": self.created_at_unix_nanos,
            "updated_at_unix_nanos": self.updated_at_unix_nanos,
            "merged_into": self.merged_into,
            "embedding_version": self.embedding_version,
            "flags": self.flags,
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> EntityView:
        return cls(
            _wire_uuid(m["entity_id"], "entity_id"),
            _wire_uint(m["entity_type_id"], "entity_type_id", 32),
            _wire_optional(m.get("kind"), "kind", _wire_str),
            _wire_optional(m.get("canonical_name"), "canonical_name", _wire_str),
            _wire_optional(m.get("normalized_name"), "normalized_name", _wire_str),
            _wire_list(m["aliases"], "aliases", _wire_str),
            list(_wire_bytes(m["attributes_blob"], "attributes_blob")),
            _wire_uint(m["mention_count"], "mention_count", 32),
            _wire_optional(m.get("created_at_unix_nanos"), "created_at_unix_nanos", _wire_uint, 64),
            _wire_optional(m.get("updated_at_unix_nanos"), "updated_at_unix_nanos", _wire_uint, 64),
            _wire_uuid(m["merged_into"], "merged_into"),
            _wire_uint(m["embedding_version"], "embedding_version", 32),
            _wire_uint(m["flags"], "flags", 32),
        )


@dataclass
class EntityGetRequest:
    """ENTITY_GET (``0x0131``). Fetch one entity by id."""

    entity_id: bytes
    # Effective identity this get runs as. Omitted from the CBOR map when None so
    # the common single-tenant path stays byte-identical.
    act_as: Optional[ActAs] = None

    def to_map(self) -> dict[str, Any]:
        m: dict[str, Any] = {"entity_id": self.entity_id}
        if self.act_as is not None:
            m["act_as"] = self.act_as.to_map()
        return m

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> EntityGetRequest:
        act_as = m.get("act_as")
        return cls(
            _wire_uuid(m["entity_id"], "entity_id"),
            None if act_as is None else ActAs.from_map(act_as),
        )


@dataclass
class EntityGetResponse:
    """ENTITY_GET_RESP (``0x01B1``). The requested entity's view plus the
    merge-redirect chain that was walked to reach it."""

    entity: EntityView
    # Merge audit trail: the redirect ids the GET walked through to reach
    # ``entity`` (the survivor), in order, EXCLUDING the survivor. Empty on a
    # direct hit. For ``A -> B -> C``, ``ENTITY_GET(A)`` returns ``entity = C``
    # and ``resolved_from = [A, B]``. Each id is a 16-byte byte string.
    resolved_from: list[bytes]
    # Live entities of the caller's ``(namespace, space)`` that a merge
    # proposal pairs with ``entity``, on either side: at most 8, distinct, never
    # ``entity`` itself. A non-empty list invites ``ENTITY_MERGE``; a merge or
    # tombstone of either side removes the pair. Empty when no proposal names
    # the entity. Each id is a 16-byte byte string.
    duplicate_candidates: list[bytes]

    def to_map(self) -> dict[str, Any]:
        return {
            "entity": self.entity.to_map(),
            "resolved_from": list(self.resolved_from),
            "duplicate_candidates": list(self.duplicate_candidates),
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> EntityGetResponse:
        return cls(
            EntityView.from_map(m["entity"]),
            _wire_list(m["resolved_from"], "resolved_from", _wire_uuid),
            _wire_list(m["duplicate_candidates"], "duplicate_candidates", _wire_uuid),
        )


@dataclass
class EntityListRequest:
    """ENTITY_LIST (``0x0137``). Page through entities under optional name-prefix and mention-count filters, with tombstone and merge inclusion, a limit, and a cursor. An empty ``name_prefix`` and ``mention_count_min = 0`` mean no filter. ``entity_type_id = 0`` enumerates every type of the space. ``limit = 0`` is rejected rather than treated as unlimited."""

    # The entity type id to enumerate; 0 enumerates every type of the space.
    # Pages are keyset-ordered and the cursor is bound to the space.
    entity_type_id: int
    name_prefix: str  # empty = no name filter
    # Open kind to keep (``person``, ``organization``, … or a user detection
    # label, with or without its schema namespace); empty = every kind.
    kind: str
    mention_count_min: int  # 0 = no lower bound
    include_tombstoned: bool
    include_merged: bool
    limit: int  # 1..=1000
    cursor: list[int]  # Vec<u8> -> array of ints
    # Effective identity this list runs as. Omitted from the CBOR map when None
    # so the common single-tenant path stays byte-identical.
    act_as: Optional[ActAs] = None

    def to_map(self) -> dict[str, Any]:
        m: dict[str, Any] = {
            "entity_type_id": self.entity_type_id,
            "name_prefix": self.name_prefix,
            "kind": self.kind,
            "mention_count_min": self.mention_count_min,
            "include_tombstoned": self.include_tombstoned,
            "include_merged": self.include_merged,
            "limit": self.limit,
            "cursor": list(self.cursor),
        }
        if self.act_as is not None:
            m["act_as"] = self.act_as.to_map()
        return m

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> EntityListRequest:
        act_as = m.get("act_as")
        return cls(
            _wire_uint(m["entity_type_id"], "entity_type_id", 32),
            _wire_str(m["name_prefix"], "name_prefix"),
            _wire_str(m["kind"], "kind"),
            _wire_uint(m["mention_count_min"], "mention_count_min", 32),
            _wire_bool(m["include_tombstoned"], "include_tombstoned"),
            _wire_bool(m["include_merged"], "include_merged"),
            _wire_uint(m["limit"], "limit", 32),
            list(_wire_bytes(m["cursor"], "cursor")),
            None if act_as is None else ActAs.from_map(act_as),
        )


@dataclass
class EntityListItem:
    """One entity in an ENTITY_LIST response frame."""

    entity: EntityView

    def to_map(self) -> dict[str, Any]:
        return {"entity": self.entity.to_map()}

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> EntityListItem:
        return cls(EntityView.from_map(m["entity"]))


@dataclass
class EntityListResponseFrame:
    """ENTITY_LIST_RESP (``0x01B7``), one streamed frame. The entities in this frame, the next-page cursor, cumulative count, and final flag."""

    items: list[EntityListItem]
    next_cursor: list[int]  # Vec<u8> -> array of ints
    cumulative_count: int
    is_final: bool

    def to_map(self) -> dict[str, Any]:
        return {
            "items": [i.to_map() for i in self.items],
            "next_cursor": list(self.next_cursor),
            "cumulative_count": self.cumulative_count,
            "is_final": self.is_final,
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> EntityListResponseFrame:
        return cls(
            [EntityListItem.from_map(i) for i in m["items"]],
            list(_wire_bytes(m["next_cursor"], "next_cursor")),
            _wire_uint(m["cumulative_count"], "cumulative_count", 32),
            _wire_bool(m["is_final"], "is_final"),
        )


# ===========================================================================
# ENTITY_RESOLVE.
# ===========================================================================


class ResolutionOutcome:
    """Resolution outcome discriminant (integer on the wire, 1-based)."""

    RESOLVED = 1
    CREATED = 2
    AMBIGUOUS = 3
    NOT_FOUND = 4


@dataclass
class EntityResolveRequest:
    """ENTITY_RESOLVE (``0x0136``). Resolve a candidate name (with context and an optional type hint) to an entity, optionally creating one, with an idempotency id."""

    candidate_name: str
    resolution_context: str
    entity_type_hint: int  # 0 = no hint
    allow_create: bool
    # Effective identity this resolve runs as. Omitted from the CBOR map when
    # None so the common single-tenant path stays byte-identical.
    act_as: Optional[ActAs] = None

    def to_map(self) -> dict[str, Any]:
        m: dict[str, Any] = {
            "candidate_name": self.candidate_name,
            "resolution_context": self.resolution_context,
            "entity_type_hint": self.entity_type_hint,
            "allow_create": self.allow_create,
        }
        if self.act_as is not None:
            m["act_as"] = self.act_as.to_map()
        return m

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> EntityResolveRequest:
        act_as = m.get("act_as")
        return cls(
            _wire_str(m["candidate_name"], "candidate_name"),
            _wire_str(m["resolution_context"], "resolution_context"),
            _wire_uint(m["entity_type_hint"], "entity_type_hint", 32),
            _wire_bool(m["allow_create"], "allow_create"),
            None if act_as is None else ActAs.from_map(act_as),
        )


@dataclass
class EntityResolveResponse:
    """ENTITY_RESOLVE_RESP (``0x01B6``). The resolution outcome and tier, confidence, the resolved entity (or ambiguous candidates), and the audit id."""

    outcome: int  # ResolutionOutcome discriminant
    tier: int
    confidence: float
    resolved_entity: bytes  # all-zero for Ambiguous / NotFound
    candidate_ids: list[bytes]  # list of 16-byte byte strings; populated for Ambiguous
    audit_id: bytes

    def to_map(self) -> dict[str, Any]:
        return {
            "outcome": self.outcome,
            "tier": self.tier,
            "confidence": round_f32(self.confidence),
            "resolved_entity": self.resolved_entity,
            "candidate_ids": list(self.candidate_ids),
            "audit_id": self.audit_id,
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> EntityResolveResponse:
        return cls(
            _wire_enum(m["outcome"], ResolutionOutcome),
            _wire_uint(m["tier"], "tier", 8),
            _wire_float(m["confidence"], "confidence"),
            _wire_uuid(m["resolved_entity"], "resolved_entity"),
            _wire_list(m["candidate_ids"], "candidate_ids", _wire_uuid),
            _wire_uuid(m["audit_id"], "audit_id"),
        )


# ===========================================================================
# STATEMENT_GET / STATEMENT_LIST.
# ===========================================================================


@dataclass(frozen=True)
class EntityCaptionWire:
    """An entity endpoint's readable name and open kind, as the read that
    returned the row naming the entity saw them.

    ``name`` is the entity's canonical name; ``None`` when no readable mention
    names it or the entity row is gone. ``kind`` is its open kind (``person``,
    ``organization``, ``place``, ``thing`` or a user detection label); ``None``
    when no labelled evidence created it. Both ``None`` for an endpoint that is
    not a readable entity."""

    name: Optional[str] = None
    kind: Optional[str] = None

    def to_map(self) -> dict[str, Any]:
        return {"name": self.name, "kind": self.kind}

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> EntityCaptionWire:
        _closed_map(m, "name", "kind")
        return cls(_optional_text(m["name"]), _optional_text(m["kind"]))


@dataclass
class StatementView:
    """The full stored view of a statement: subject/predicate/object, confidence and evidence, bi-temporal validity, supersession-chain links, and tombstone state."""

    statement_id: bytes
    # StatementKind: a variant-name str, or {"Custom": int} for the catch-all.
    kind: Union[str, dict]
    subject: bytes
    subject_pending_audit_id: bytes
    predicate: str
    object: StatementObject
    # The entity subject's name and kind, read in the snapshot that read the
    # claim. A literal subject (``flags & 4``) carries its words as the name
    # and no kind; empty for a pending or memory subject.
    subject_caption: EntityCaptionWire
    # The entity object's name and kind, read in the snapshot that read the
    # claim; empty for an object that is not an entity.
    object_caption: EntityCaptionWire
    # Whether the claim affirms its object ("positive") or denies it
    # ("negative"): a denied value is one the subject does not hold.
    polarity: Polarity
    confidence: float  # f32
    evidence: EvidenceRef
    extractor_id: int
    extracted_at_unix_nanos: int
    schema_version: int
    valid_from_unix_nanos: int | None
    valid_to_unix_nanos: int | None
    event_at_unix_nanos: int | None
    version: int
    superseded_by: bytes
    supersedes: bytes
    chain_root: bytes
    tombstoned: bool
    tombstoned_at_unix_nanos: int
    tombstone_reason: int
    # The subject's kind: ``1`` pending (``subject_pending_audit_id`` names the
    # audit row), ``2`` memory, ``4`` literal (its words travel as
    # ``subject_caption.name``); none set is an entity.
    flags: int
    is_stateful: bool
    # The claim's stored state (a ``ClaimStateWire`` discriminant).
    #
    # ``CONTESTED`` is the marker that makes a disagreement addressable: no
    # claim in the cell is current, every contesting claim carries it, and
    # ``StatementResolveConflictRequest`` names the survivor by the
    # ``statement_id`` of one of them. A caller must not read ``UNSPECIFIED``
    # — what a peer that carries no state decodes to — as ``CURRENT``.
    #
    # Distinct from ``flags``, which discriminates the subject's kind and
    # carries no currency.
    state: int = ClaimStateWire.UNSPECIFIED
    # When an event happened as its source states it, in its single ISO 8601 /
    # EDTF form ("T10:05", "T10:05/T10:19", "2026-12-21"), whether or not it
    # names an instant; None for a claim that is no event or states no time.
    event_time: Optional[str] = None
    assertion_times: list[CitedAssertionTime] = field(default_factory=list)

    def to_map(self) -> dict[str, Any]:
        m: dict[str, Any] = {
            "statement_id": self.statement_id,
            "kind": self.kind,
            "subject": self.subject,
            "subject_pending_audit_id": self.subject_pending_audit_id,
            "predicate": self.predicate,
            "object": self.object.to_cbor_value(),
            "subject_caption": self.subject_caption.to_map(),
            "object_caption": self.object_caption.to_map(),
            "polarity": self.polarity,
            "confidence": round_f32(self.confidence),
            "evidence": self.evidence.to_cbor_value(),
            "extractor_id": self.extractor_id,
            "extracted_at_unix_nanos": self.extracted_at_unix_nanos,
            "schema_version": self.schema_version,
            "valid_from_unix_nanos": self.valid_from_unix_nanos,
            "valid_to_unix_nanos": self.valid_to_unix_nanos,
            "event_at_unix_nanos": self.event_at_unix_nanos,
            **_encode_cited_assertion_times(self.assertion_times),
            **_present_fields(event_time=self.event_time),
            "version": self.version,
            "superseded_by": self.superseded_by,
            "supersedes": self.supersedes,
            "chain_root": self.chain_root,
            "tombstoned": self.tombstoned,
            "tombstoned_at_unix_nanos": self.tombstoned_at_unix_nanos,
            "tombstone_reason": self.tombstone_reason,
            "flags": self.flags,
            "is_stateful": self.is_stateful,
            "state": self.state,
        }
        return m

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> StatementView:
        return cls(
            _wire_uuid(m["statement_id"], "statement_id"),
            _wire_statement_kind(m["kind"]),
            _wire_uuid(m["subject"], "subject"),
            _wire_uuid(m["subject_pending_audit_id"], "subject_pending_audit_id"),
            _wire_str(m["predicate"], "predicate"),
            StatementObject.from_cbor_value(m["object"]),
            EntityCaptionWire.from_map(_as_map(m["subject_caption"])),
            EntityCaptionWire.from_map(_as_map(m["object_caption"])),
            _event_variant(m["polarity"], _polarity_values),
            _wire_float(m["confidence"], "confidence"),
            EvidenceRef.from_cbor_value(m["evidence"]),
            _wire_uint(m["extractor_id"], "extractor_id", 32),
            _wire_uint(m["extracted_at_unix_nanos"], "extracted_at_unix_nanos", 64),
            _wire_uint(m["schema_version"], "schema_version", 32),
            _wire_optional(m.get("valid_from_unix_nanos"), "valid_from_unix_nanos", _wire_uint, 64),
            _wire_optional(m.get("valid_to_unix_nanos"), "valid_to_unix_nanos", _wire_uint, 64),
            _wire_optional(m.get("event_at_unix_nanos"), "event_at_unix_nanos", _wire_uint, 64),
            _wire_uint(m["version"], "version", 32),
            _wire_uuid(m["superseded_by"], "superseded_by"),
            _wire_uuid(m["supersedes"], "supersedes"),
            _wire_uuid(m["chain_root"], "chain_root"),
            _wire_bool(m["tombstoned"], "tombstoned"),
            _wire_uint(m["tombstoned_at_unix_nanos"], "tombstoned_at_unix_nanos", 64),
            _wire_uint(m["tombstone_reason"], "tombstone_reason", 8),
            _wire_uint(m["flags"], "flags", 32),
            _wire_bool(m["is_stateful"], "is_stateful"),
            _wire_enum(m.get("state", ClaimStateWire.UNSPECIFIED), ClaimStateWire),
            m.get("event_time"),
            _decode_cited_assertion_times(m),
        )


@dataclass
class StatementGetRequest:
    """STATEMENT_GET (``0x0141``). Fetch one statement by id, optionally following supersession to the current head."""

    statement_id: bytes
    follow_supersession: bool
    # Effective identity this get runs as. Omitted from the CBOR map when None so
    # the common single-tenant path stays byte-identical.
    act_as: Optional[ActAs] = None

    def to_map(self) -> dict[str, Any]:
        m: dict[str, Any] = {
            "statement_id": self.statement_id,
            "follow_supersession": self.follow_supersession,
        }
        if self.act_as is not None:
            m["act_as"] = self.act_as.to_map()
        return m

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> StatementGetRequest:
        act_as = m.get("act_as")
        return cls(
            _wire_uuid(m["statement_id"], "statement_id"),
            _wire_bool(m["follow_supersession"], "follow_supersession"),
            None if act_as is None else ActAs.from_map(act_as),
        )


@dataclass
class StatementGetResponse:
    """STATEMENT_GET_RESP (``0x01C1``). The statement view and whether it was reached by following supersession."""

    statement: StatementView
    returned_via_supersession: bool

    def to_map(self) -> dict[str, Any]:
        return {
            "statement": self.statement.to_map(),
            "returned_via_supersession": self.returned_via_supersession,
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> StatementGetResponse:
        return cls(
            StatementView.from_map(m["statement"]),
            _wire_bool(m["returned_via_supersession"], "returned_via_supersession"),
        )


@dataclass
class StatementListRequest:
    """STATEMENT_LIST (``0x0146``). Page statements for a subject/predicate under kind, confidence, and time-range filters, with current-only/tombstone toggles, a limit, and a cursor. ``kind = 0``, ``min_confidence = 0``, and zero time bounds mean no filter or bound where applicable. ``limit = 0`` is rejected rather than treated as unlimited."""

    subject: bytes
    predicate: str
    kind: int  # 0 = no kind filter; 1=Fact / 2=Preference / 3=Event
    min_confidence: float  # f32; 0 = no lower bound
    time_range_start_unix_nanos: int  # 0 = no lower bound
    time_range_end_unix_nanos: int  # 0 = no upper bound
    only_current: bool
    include_tombstoned: bool
    limit: int  # 0 is rejected rather than treated as unlimited
    cursor: list[int]  # Vec<u8> -> array of ints
    # Effective identity this list runs as. Omitted from the CBOR map when None
    # so the common single-tenant path stays byte-identical.
    act_as: Optional[ActAs] = None

    def to_map(self) -> dict[str, Any]:
        m: dict[str, Any] = {
            "subject": self.subject,
            "predicate": self.predicate,
            "kind": self.kind,
            "min_confidence": round_f32(self.min_confidence),
            "time_range_start_unix_nanos": self.time_range_start_unix_nanos,
            "time_range_end_unix_nanos": self.time_range_end_unix_nanos,
            "only_current": self.only_current,
            "include_tombstoned": self.include_tombstoned,
            "limit": self.limit,
            "cursor": list(self.cursor),
        }
        if self.act_as is not None:
            m["act_as"] = self.act_as.to_map()
        return m

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> StatementListRequest:
        act_as = m.get("act_as")
        return cls(
            _wire_uuid(m["subject"], "subject"),
            _wire_str(m["predicate"], "predicate"),
            _wire_uint(m["kind"], "kind", 8),
            _wire_float(m["min_confidence"], "min_confidence"),
            _wire_uint(m["time_range_start_unix_nanos"], "time_range_start_unix_nanos", 64),
            _wire_uint(m["time_range_end_unix_nanos"], "time_range_end_unix_nanos", 64),
            _wire_bool(m["only_current"], "only_current"),
            _wire_bool(m["include_tombstoned"], "include_tombstoned"),
            _wire_uint(m["limit"], "limit", 32),
            list(_wire_bytes(m["cursor"], "cursor")),
            None if act_as is None else ActAs.from_map(act_as),
        )


@dataclass
class StatementListResponseFrame:
    """STATEMENT_LIST_RESP (``0x01C6``), one streamed frame. The statements in this frame, the next-page cursor, cumulative count, and final flag."""

    items: list[StatementView]
    next_cursor: list[int]  # Vec<u8> -> array of ints
    cumulative_count: int
    is_final: bool

    def to_map(self) -> dict[str, Any]:
        return {
            "items": [i.to_map() for i in self.items],
            "next_cursor": list(self.next_cursor),
            "cumulative_count": self.cumulative_count,
            "is_final": self.is_final,
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> StatementListResponseFrame:
        return cls(
            [StatementView.from_map(i) for i in m["items"]],
            list(_wire_bytes(m["next_cursor"], "next_cursor")),
            _wire_uint(m["cumulative_count"], "cumulative_count", 32),
            _wire_bool(m["is_final"], "is_final"),
        )


# ===========================================================================
# RELATION_LIST_FROM / RELATION_LIST_TO.
# ===========================================================================


GenericRelationSlot = Literal[
    "object",
    "recipient",
    "participant",
    "destination",
    "location",
    "origin",
    "qualifier",
    "subject",
    "content",
    "about",
    "time",
    "reason",
    "manner",
    "condition",
    "quantity",
]
"""The structural slot of an edge's target in the assertion that projects it."""


@dataclass(frozen=True)
class RelationRole:
    """The participant slot an edge's target fills and, when one names it, the
    role's name. A ``qualifier`` role always carries its name."""

    slot: GenericRelationSlot
    name: str | None = None

    def to_map(self) -> dict[str, Any]:
        return {"slot": self.slot, **_present_fields(name=self.name)}

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> RelationRole:
        _closed_map(m, "slot", "name")
        slot = _event_variant(m["slot"], get_args(GenericRelationSlot))
        name = None if "name" not in m else _event_text(m["name"])
        if slot == "qualifier" and name is None:
            raise ValueError("a qualifier role must be named")
        return cls(slot, name)


@dataclass(frozen=True)
class OpenRelationLabel:
    text: str
    definition: str
    # The part the target entity plays in the assertion that projects the edge;
    # None on an authored edge, whose target is the surface's object.
    role: RelationRole | None = None
    # The canonical predicate id the edge states; two projected edges between
    # the same endpoints stating the same predicate in the same role are one
    # relation. None on an authored edge.
    predicate: int | None = None
    source_role: RelationRole | None = None

    def to_map(self) -> dict[str, Any]:
        return {
            "text": self.text,
            "definition": self.definition,
            **_present_fields(
                role=None if self.role is None else self.role.to_map(),
                source_role=None if self.source_role is None else self.source_role.to_map(),
                predicate=self.predicate,
            ),
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> OpenRelationLabel:
        _closed_map(m, "text", "definition", "role", "source_role", "predicate")
        return cls(
            _event_text(m["text"]),
            _event_text(m["definition"]),
            None if "role" not in m else RelationRole.from_map(_as_map(m["role"])),
            None if "predicate" not in m else _wire_uint(m["predicate"], "predicate", 32),
            _optional_value(
                m.get("source_role"), lambda role: RelationRole.from_map(_as_map(role))
            ),
        )


MAX_RELATION_EVIDENCE_SOURCES = 32
"""Upper bound on the sources one relation read lists; ``evidence.count``
still counts every memory behind the relation."""


@dataclass(frozen=True)
class RelationSource:
    """One memory, and the assertion of it when one projected the relation."""

    memory_id: int  # packed u128 memory id
    assertion_id: AssertionId | None = None

    def to_map(self) -> dict[str, Any]:
        return {"memory_id": self.memory_id, **_present_fields(assertion_id=self.assertion_id)}

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> RelationSource:
        _closed_map(m, "memory_id", "assertion_id")
        return cls(
            _wire_uint(m["memory_id"], "memory_id", 128),
            None if "assertion_id" not in m else _decode_assertion_id(m["assertion_id"]),
        )


@dataclass(frozen=True)
class RelationEvidence:
    """The memories and assertions behind a relation. ``count`` counts every
    distinct memory; ``sources`` lists the first
    ``MAX_RELATION_EVIDENCE_SOURCES`` in evidence order: each assertion that
    projected the relation, or the memory alone when no assertion did."""

    count: int
    sources: list[RelationSource] = field(default_factory=list)
    assertion_times: list[CitedAssertionTime] = field(default_factory=list)

    def to_map(self) -> dict[str, Any]:
        return {
            "count": self.count,
            "sources": [source.to_map() for source in self.sources],
            **_encode_cited_assertion_times(self.assertion_times),
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> RelationEvidence:
        _closed_map(m, "count", "sources", "assertion_times")
        return cls(
            _wire_uint(m["count"], "count", 32),
            _decode_bounded_maps(
                m["sources"], RelationSource.from_map, MAX_RELATION_EVIDENCE_SOURCES
            ),
            _decode_cited_assertion_times(m),
        )


@dataclass(frozen=True)
class RelationIdentity:
    """What every relation read names a relation by: list rows, RELATION_GET,
    traversal steps and graph exports carry the same identity. A ``symmetric``
    relation reads the same from either endpoint; a directed one only from
    ``from`` to ``to``."""

    relation_id: bytes
    relation_type: str
    symmetric: bool
    evidence: RelationEvidence
    open_label: OpenRelationLabel | None = None

    def to_map(self) -> dict[str, Any]:
        return {
            "relation_id": self.relation_id,
            "relation_type": self.relation_type,
            **_present_fields(
                open_label=None if self.open_label is None else self.open_label.to_map()
            ),
            "symmetric": self.symmetric,
            "evidence": self.evidence.to_map(),
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> RelationIdentity:
        _closed_map(m, "relation_id", "relation_type", "open_label", "symmetric", "evidence")
        return cls(
            _wire_uuid(m["relation_id"], "relation_id"),
            _event_text(m["relation_type"]),
            _wire_bool(m["symmetric"]),
            RelationEvidence.from_map(_as_map(m["evidence"])),
            None if "open_label" not in m else OpenRelationLabel.from_map(_as_map(m["open_label"])),
        )


def _decode_relation_qualification(m: dict[str, Any]) -> tuple[Polarity, Modality, Recurrence]:
    return (
        _event_variant(m["polarity"], get_args(Polarity)),
        _event_variant(m["modality"], get_args(Modality)),
        _event_variant(m["recurrence"], get_args(Recurrence)),
    )


_RELATION_VIEW_FIELDS = (
    "identity",
    "chain_root",
    "polarity",
    "modality",
    "recurrence",
    "from_entity",
    "to_entity",
    "from_caption",
    "to_caption",
    "properties_blob",
    "extractor_id",
    "extracted_at_unix_nanos",
    "confidence",
    "valid_from_unix_nanos",
    "valid_to_unix_nanos",
    "version",
    "superseded_by",
    "supersedes",
    "tombstoned",
    "tombstoned_at_unix_nanos",
)


@dataclass
class RelationView:
    """An entity edge: its identity, qualification, endpoints in the direction
    the fact reads, properties, confidence, validity window, supersession-chain
    links and tombstone state. Optional supersession and validity fields use
    zero sentinels."""

    identity: RelationIdentity
    chain_root: bytes
    polarity: Polarity
    modality: Modality
    recurrence: Recurrence
    from_entity: bytes
    to_entity: bytes
    # ``from_entity``'s name and kind, read in the snapshot that read the edge.
    from_caption: EntityCaptionWire
    # ``to_entity``'s name and kind, read in the snapshot that read the edge.
    to_caption: EntityCaptionWire
    properties_blob: list[int]  # Vec<u8> -> array of ints
    extractor_id: int
    extracted_at_unix_nanos: int
    confidence: float  # f32
    valid_from_unix_nanos: int
    valid_to_unix_nanos: int
    version: int
    superseded_by: bytes
    supersedes: bytes
    tombstoned: bool
    tombstoned_at_unix_nanos: int

    def to_map(self) -> dict[str, Any]:
        return {
            "identity": self.identity.to_map(),
            "chain_root": self.chain_root,
            "polarity": self.polarity,
            "modality": self.modality,
            "recurrence": self.recurrence,
            "from_entity": self.from_entity,
            "to_entity": self.to_entity,
            "from_caption": self.from_caption.to_map(),
            "to_caption": self.to_caption.to_map(),
            "properties_blob": list(self.properties_blob),
            "extractor_id": self.extractor_id,
            "extracted_at_unix_nanos": self.extracted_at_unix_nanos,
            "confidence": round_f32(self.confidence),
            "valid_from_unix_nanos": self.valid_from_unix_nanos,
            "valid_to_unix_nanos": self.valid_to_unix_nanos,
            "version": self.version,
            "superseded_by": self.superseded_by,
            "supersedes": self.supersedes,
            "tombstoned": self.tombstoned,
            "tombstoned_at_unix_nanos": self.tombstoned_at_unix_nanos,
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> RelationView:
        _closed_map(m, *_RELATION_VIEW_FIELDS)
        return cls(
            RelationIdentity.from_map(_as_map(m["identity"])),
            _wire_uuid(m["chain_root"], "chain_root"),
            *_decode_relation_qualification(m),
            _wire_uuid(m["from_entity"], "from_entity"),
            _wire_uuid(m["to_entity"], "to_entity"),
            EntityCaptionWire.from_map(_as_map(m["from_caption"])),
            EntityCaptionWire.from_map(_as_map(m["to_caption"])),
            list(_wire_bytes(m["properties_blob"], "properties_blob")),
            _wire_uint(m["extractor_id"], "extractor_id", 32),
            _wire_uint(m["extracted_at_unix_nanos"], "extracted_at_unix_nanos", 64),
            _wire_float(m["confidence"], "confidence"),
            _wire_uint(m["valid_from_unix_nanos"], "valid_from_unix_nanos", 64),
            _wire_uint(m["valid_to_unix_nanos"], "valid_to_unix_nanos", 64),
            _wire_uint(m["version"], "version", 32),
            _wire_uuid(m["superseded_by"], "superseded_by"),
            _wire_uuid(m["supersedes"], "supersedes"),
            _wire_bool(m["tombstoned"], "tombstoned"),
            _wire_uint(m["tombstoned_at_unix_nanos"], "tombstoned_at_unix_nanos", 64),
        )


@dataclass(frozen=True)
class ValidityFilterAny:
    """Admit every validity window."""


@dataclass(frozen=True)
class ValidityFilterAsOf:
    """Admit windows that hold at ``at_unix_nanos``."""

    at_unix_nanos: int


@dataclass(frozen=True)
class ValidityFilterWindow:
    """Admit windows overlapping ``[from_unix_nanos, to_unix_nanos)``; at least
    one bound, and ``from < to`` when both are present."""

    from_unix_nanos: int | None = None
    to_unix_nanos: int | None = None


ValidityFilterWire = ValidityFilterAny | ValidityFilterAsOf | ValidityFilterWindow
"""The validity windows a relation or graph read admits. A fact with no
recorded validity holds at every time and passes every filter."""


def _encode_validity(validity: ValidityFilterWire) -> object:
    if isinstance(validity, ValidityFilterAsOf):
        return {"as_of": {"at_unix_nanos": validity.at_unix_nanos}}
    if isinstance(validity, ValidityFilterWindow):
        return {
            "window": _present_fields(
                from_unix_nanos=validity.from_unix_nanos, to_unix_nanos=validity.to_unix_nanos
            )
        }
    return "any"


def _decode_validity(value: object) -> ValidityFilterWire:
    if value == "any":
        return ValidityFilterAny()
    m = _as_map(value)
    if len(m) == 1 and "as_of" in m:
        bound = _as_map(m["as_of"])
        _closed_map(bound, "at_unix_nanos")
        return ValidityFilterAsOf(_wire_uint(bound["at_unix_nanos"], "at_unix_nanos"))
    if len(m) == 1 and "window" in m:
        bounds = _as_map(m["window"])
        _closed_map(bounds, "from_unix_nanos", "to_unix_nanos")
        return ValidityFilterWindow(
            None
            if "from_unix_nanos" not in bounds
            else _wire_uint(bounds["from_unix_nanos"], "from_unix_nanos"),
            None
            if "to_unix_nanos" not in bounds
            else _wire_uint(bounds["to_unix_nanos"], "to_unix_nanos"),
        )
    raise ValueError("invalid validity filter")


@dataclass
class RelationListFromRequest:
    """RELATION_LIST_FROM (``0x0154``). Page relations outgoing from an entity under type, open-label and validity filters, with superseded/tombstone toggles, a limit, and a cursor."""

    from_entity: bytes
    relation_type_filter: str  # "" = any type
    label_filter: str  # "" = any open label; else the label's canonical form
    validity: ValidityFilterWire
    include_superseded: bool
    include_tombstoned: bool
    limit: int
    cursor: list[int]  # Vec<u8> -> array of ints
    # Effective identity this list runs as. Omitted from the CBOR map when None
    # so the common single-tenant path stays byte-identical.
    act_as: Optional[ActAs] = None

    def to_map(self) -> dict[str, Any]:
        m: dict[str, Any] = {
            "from_entity": self.from_entity,
            "relation_type_filter": self.relation_type_filter,
            "label_filter": self.label_filter,
            "validity": _encode_validity(self.validity),
            "include_superseded": self.include_superseded,
            "include_tombstoned": self.include_tombstoned,
            "limit": self.limit,
            "cursor": list(self.cursor),
        }
        if self.act_as is not None:
            m["act_as"] = self.act_as.to_map()
        return m

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> RelationListFromRequest:
        act_as = m.get("act_as")
        return cls(
            _wire_uuid(m["from_entity"], "from_entity"),
            _wire_str(m["relation_type_filter"], "relation_type_filter"),
            _wire_str(m["label_filter"], "label_filter"),
            _decode_validity(m["validity"]),
            _wire_bool(m["include_superseded"], "include_superseded"),
            _wire_bool(m["include_tombstoned"], "include_tombstoned"),
            _wire_uint(m["limit"], "limit", 32),
            list(_wire_bytes(m["cursor"], "cursor")),
            None if act_as is None else ActAs.from_map(act_as),
        )


@dataclass
class RelationListFromResponseFrame:
    """RELATION_LIST_FROM_RESP (``0x01D4``), one streamed frame. The relations in this frame, the next-page cursor, cumulative count, and final flag."""

    items: list[RelationView]
    next_cursor: list[int]  # Vec<u8> -> array of ints
    cumulative_count: int
    is_final: bool

    def to_map(self) -> dict[str, Any]:
        return {
            "items": [i.to_map() for i in self.items],
            "next_cursor": list(self.next_cursor),
            "cumulative_count": self.cumulative_count,
            "is_final": self.is_final,
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> RelationListFromResponseFrame:
        return cls(
            [RelationView.from_map(_as_map(i)) for i in m["items"]],
            list(_wire_bytes(m["next_cursor"], "next_cursor")),
            _wire_uint(m["cumulative_count"], "cumulative_count", 32),
            _wire_bool(m["is_final"], "is_final"),
        )


@dataclass
class RelationListToRequest:
    """RELATION_LIST_TO (``0x0155``). Page relations incoming to an entity under type, open-label and validity filters, with superseded/tombstone toggles, a limit, and a cursor."""

    to_entity: bytes
    relation_type_filter: str  # "" = any type
    label_filter: str  # "" = any open label; else the label's canonical form
    validity: ValidityFilterWire
    include_superseded: bool
    include_tombstoned: bool
    limit: int
    cursor: list[int]  # Vec<u8> -> array of ints
    # Effective identity this list runs as. Omitted from the CBOR map when None
    # so the common single-tenant path stays byte-identical.
    act_as: Optional[ActAs] = None

    def to_map(self) -> dict[str, Any]:
        m: dict[str, Any] = {
            "to_entity": self.to_entity,
            "relation_type_filter": self.relation_type_filter,
            "label_filter": self.label_filter,
            "validity": _encode_validity(self.validity),
            "include_superseded": self.include_superseded,
            "include_tombstoned": self.include_tombstoned,
            "limit": self.limit,
            "cursor": list(self.cursor),
        }
        if self.act_as is not None:
            m["act_as"] = self.act_as.to_map()
        return m

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> RelationListToRequest:
        act_as = m.get("act_as")
        return cls(
            _wire_uuid(m["to_entity"], "to_entity"),
            _wire_str(m["relation_type_filter"], "relation_type_filter"),
            _wire_str(m["label_filter"], "label_filter"),
            _decode_validity(m["validity"]),
            _wire_bool(m["include_superseded"], "include_superseded"),
            _wire_bool(m["include_tombstoned"], "include_tombstoned"),
            _wire_uint(m["limit"], "limit", 32),
            list(_wire_bytes(m["cursor"], "cursor")),
            None if act_as is None else ActAs.from_map(act_as),
        )


@dataclass
class RelationListToResponseFrame:
    """RELATION_LIST_TO_RESP (``0x01D5``), one streamed frame. The relations in this frame, the next-page cursor, cumulative count, and final flag."""

    items: list[RelationView]
    next_cursor: list[int]  # Vec<u8> -> array of ints
    cumulative_count: int
    is_final: bool

    def to_map(self) -> dict[str, Any]:
        return {
            "items": [i.to_map() for i in self.items],
            "next_cursor": list(self.next_cursor),
            "cumulative_count": self.cumulative_count,
            "is_final": self.is_final,
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> RelationListToResponseFrame:
        return cls(
            [RelationView.from_map(_as_map(i)) for i in m["items"]],
            list(_wire_bytes(m["next_cursor"], "next_cursor")),
            _wire_uint(m["cumulative_count"], "cumulative_count", 32),
            _wire_bool(m["is_final"], "is_final"),
        )


# ===========================================================================
# SCHEMA_GET / SCHEMA_LIST / SCHEMA_VALIDATE.
# ===========================================================================


@dataclass
class SchemaGetRequest:
    """SCHEMA_GET (``0x0121``). Fetch a namespace's schema at a given version (0 = active)."""

    namespace: str
    version: int  # 0 = active version
    act_as: Optional[ActAs] = None

    def to_map(self) -> dict[str, Any]:
        m = {"namespace": self.namespace, "version": self.version}
        if self.act_as is not None:
            m["act_as"] = self.act_as.to_map()
        return m

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> SchemaGetRequest:
        act_as = m.get("act_as")
        return cls(
            _wire_str(m["namespace"], "namespace"),
            _wire_uint(m["version"], "version", 32),
            None if act_as is None else ActAs.from_map(act_as),
        )


@dataclass
class SchemaGetResponse:
    """SCHEMA_GET_RESP (``0x01A1``). The namespace and version, the schema document, and upload time.

    ``schema_document`` is now the only carrier of the schema: it is the merged
    schema rendered back to DSL from the stored AST so the output is
    re-uploadable, falling back to the stored upload text when the AST cannot
    be rendered. A ``source_blob`` field used to sit beside it holding the same
    parsed AST as JSON -- the same schema twice, in two formats. The server
    removed it.
    """

    namespace: str
    schema_version: int
    schema_document: str
    uploaded_at_unix_nanos: int

    def to_map(self) -> dict[str, Any]:
        return {
            "namespace": self.namespace,
            "schema_version": self.schema_version,
            "schema_document": self.schema_document,
            "uploaded_at_unix_nanos": self.uploaded_at_unix_nanos,
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> SchemaGetResponse:
        _closed_map(m, "namespace", "schema_version", "schema_document", "uploaded_at_unix_nanos")
        return cls(
            _wire_str(m["namespace"], "namespace"),
            _wire_uint(m["schema_version"], "schema_version", 32),
            _wire_str(m["schema_document"], "schema_document"),
            _wire_uint(m["uploaded_at_unix_nanos"], "uploaded_at_unix_nanos", 64),
        )


@dataclass
class SchemaListRequest:
    """SCHEMA_LIST (``0x0122``). Page a namespace's schema versions with a limit (0 = server-capped) and a cursor."""

    namespace: str
    limit: int  # 0 = unlimited (server-capped)
    cursor: list[int]  # Vec<u8> -> array of ints
    act_as: Optional[ActAs] = None

    def to_map(self) -> dict[str, Any]:
        m = {
            "namespace": self.namespace,
            "limit": self.limit,
            "cursor": list(self.cursor),
        }
        if self.act_as is not None:
            m["act_as"] = self.act_as.to_map()
        return m

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> SchemaListRequest:
        act_as = m.get("act_as")
        return cls(
            _wire_str(m["namespace"], "namespace"),
            _wire_uint(m["limit"], "limit", 32),
            list(_wire_bytes(m["cursor"], "cursor")),
            None if act_as is None else ActAs.from_map(act_as),
        )


@dataclass
class SchemaListItem:
    """One schema version in a SCHEMA_LIST frame: its version, upload time and whether source text is retained."""

    schema_version: int
    uploaded_at_unix_nanos: int
    has_source_text: bool

    def to_map(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "uploaded_at_unix_nanos": self.uploaded_at_unix_nanos,
            "has_source_text": self.has_source_text,
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> SchemaListItem:
        _closed_map(m, "schema_version", "uploaded_at_unix_nanos", "has_source_text")
        return cls(
            _wire_uint(m["schema_version"], "schema_version", 32),
            _wire_uint(m["uploaded_at_unix_nanos"], "uploaded_at_unix_nanos", 64),
            _wire_bool(m["has_source_text"], "has_source_text"),
        )


@dataclass
class SchemaListResponseFrame:
    """SCHEMA_LIST_RESP (``0x01A2``), one streamed frame. The namespace, the versions in this frame, the total, the next-page cursor, and the final flag."""

    namespace: str
    items: list[SchemaListItem]
    total: int
    next_cursor: list[int]  # Vec<u8> -> array of ints
    is_final: bool

    def to_map(self) -> dict[str, Any]:
        return {
            "namespace": self.namespace,
            "items": [i.to_map() for i in self.items],
            "total": self.total,
            "next_cursor": list(self.next_cursor),
            "is_final": self.is_final,
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> SchemaListResponseFrame:
        return cls(
            _wire_str(m["namespace"], "namespace"),
            [SchemaListItem.from_map(i) for i in m["items"]],
            _wire_uint(m["total"], "total", 32),
            list(_wire_bytes(m["next_cursor"], "next_cursor")),
            _wire_bool(m["is_final"], "is_final"),
        )


@dataclass
class SchemaValidateRequest:
    """SCHEMA_VALIDATE (``0x0123``). Validate a schema document without uploading it."""

    schema_document: str
    act_as: Optional[ActAs] = None
    #: Explicit validation scope. Brain resolves omissions.
    scope: Optional[int] = None

    def to_map(self) -> dict[str, Any]:
        m: dict[str, Any] = {"schema_document": self.schema_document}
        if self.act_as is not None:
            m["act_as"] = self.act_as.to_map()
        if self.scope is not None:
            m["scope"] = self.scope
        return m

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> SchemaValidateRequest:
        act_as = m.get("act_as")
        return cls(
            _wire_str(m["schema_document"], "schema_document"),
            None if act_as is None else ActAs.from_map(act_as),
            None if m.get("scope") is None else _wire_enum(m["scope"], SchemaScope),
        )


@dataclass
class SchemaValidateResponse:
    """SCHEMA_VALIDATE_RESP (``0x01A3``). The resolved namespace, the version it would become, and any validation errors."""

    namespace: str
    would_be_version: int
    validation_errors: list[SchemaValidationError]

    def to_map(self) -> dict[str, Any]:
        return {
            "namespace": self.namespace,
            "would_be_version": self.would_be_version,
            "validation_errors": [e.to_map() for e in self.validation_errors],
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> SchemaValidateResponse:
        return cls(
            _wire_str(m["namespace"], "namespace"),
            _wire_uint(m["would_be_version"], "would_be_version", 32),
            [SchemaValidationError.from_map(e) for e in m["validation_errors"]],
        )


# ===========================================================================
# Payload codec seam: value <-> wire bytes, handling the vector trailer.
# ===========================================================================


# What every wire payload can do: render itself as a CBOR map, and be rebuilt
# from one. Declaring the shape is what lets a type checker verify the two
# calls below rather than seeing `object` and giving up.
class _WirePayload(Protocol):
    def to_map(self) -> dict[str, Any]: ...


class _WirePayloadType(Protocol):
    # `-> Any` is the point: this protocol stands in for *every* payload class,
    # and each one's `from_map` returns its own type. `decode_payload` casts
    # the result back to the caller's requested `_P`.
    @classmethod
    def from_map(cls, m: dict[str, Any]) -> Any: ...  # noqa: ANN401


def _as_map(value: object) -> dict[str, Any]:
    """Require a decoded payload to be a CBOR map.

    Every wire payload is a map; anything else means a malformed frame reached
    the codec. Checking here turns that into one clear error instead of an
    `AttributeError` from whichever field `from_map` happened to read first.
    """
    if not isinstance(value, dict):
        raise TypeError(f"payload must be a CBOR map, got {type(value).__name__}")
    return value


# The payload type a caller asks for is the type they get back.
_P = TypeVar("_P")


def encode_payload(value: _WirePayload) -> bytes:
    """Serialize a typed payload to wire bytes.

    For most payloads this is just the CBOR map. For
    ``EncodeVectorDirectRequest`` the embedding is appended as a raw
    little-endian f32 trailer after the CBOR section.
    """
    if isinstance(value, MemoryGetResponse):
        return _encode_memory_detail(value)
    cbor = to_cbor(value.to_map())
    if isinstance(value, EncodeVectorDirectRequest):
        return cbor + f32_list_to_le_bytes(value.vector)
    return cbor


@dataclass(frozen=True)
class _FlattenedStageMap:
    fields: dict[str, Any]


def _encode_memory_detail(value: MemoryGetResponse) -> bytes:
    payload = value.to_map()
    pipeline = payload["pipeline"]
    if value.pipeline.state == "exact":
        detail = pipeline["value"]
        detail["stages"] = [_FlattenedStageMap(stage) for stage in detail["stages"]]

    def write_field(encoder: cbor2.CBOREncoder, item: object) -> None:
        if isinstance(item, _FlattenedStageMap):
            # Flattened native stage records use indefinite-length CBOR maps.
            encoder.write(b"\xbf")
            for key, field_value in item.fields.items():
                encoder.encode(key)
                encoder.encode(field_value)
            encoder.write(b"\xff")
        else:
            encoder.write(to_cbor(item))

    return cbor2.dumps(payload, default=write_field)


def decode_payload(payload_type: type[_P], data: bytes) -> _P:
    """Decode wire bytes to a typed payload of ``payload_type``.

    ``EncodeVectorDirectRequest`` reads the CBOR prefix and then the
    trailing raw f32 section; every other type consumes the whole buffer.
    """
    if payload_type is EncodeVectorDirectRequest:
        raw, consumed = from_cbor_prefix(data)
        vec = EncodeVectorDirectRequest.from_map(_as_map(raw))
        vec.vector = le_bytes_to_f32_list(data[consumed:])
        return cast("_P", vec)
    # `type[_P]` cannot express "and it has a `from_map` classmethod"; the cast
    # records the contract every call site already relies on -- the type you
    # ask for is the type you get.
    builder = cast("_WirePayloadType", payload_type)
    try:
        return cast("_P", builder.from_map(_as_map(from_cbor(data))))
    except (CborError, KeyError, TypeError, ValueError) as exc:
        if payload_type not in (
            EncodeResponse,
            SpaceStatusResponse,
            SubscriptionEvent,
            UnsubscribeResponse,
            LifecycleEvent,
            MemoryListRequest,
            MemoryListResponseFrame,
            RecallRequest,
            RecallResponseFrame,
            MemoryGetRequest,
            MemoryGetResponse,
            MemoryInspectRequest,
            MemoryInspectResponse,
            SessionGetRequest,
            SessionView,
            MemorySimilarRequest,
            MemorySimilarResponse,
            SpaceStateResponse,
        ):
            raise
        from brain_db_sdk.errors import ProtocolError  # noqa: PLC0415 — errors imports wire types

        raise ProtocolError(f"invalid {payload_type.__name__} body") from exc


# ---------------------------------------------------------------------------
# Entity mutation — an entity accretes detail (update/rename), consolidates
# duplicates (merge/unmerge), and retires (tombstone) over its lifetime.
# ---------------------------------------------------------------------------


@dataclass
class EntityUpdateRequest:
    """ENTITY_UPDATE (``0x0132``). Replace name, aliases, and attributes."""

    entity_id: bytes
    canonical_name: str
    aliases: list[str]
    attributes_blob: list[int]

    # Effective identity this update runs as. Omitted from the CBOR map
    # when None so the common single-tenant path stays byte-identical.
    act_as: Optional[ActAs] = None

    def to_map(self) -> dict[str, Any]:
        m: dict[str, Any] = {
            "entity_id": self.entity_id,
            "canonical_name": self.canonical_name,
            "aliases": list(self.aliases),
            "attributes_blob": list(self.attributes_blob),
        }
        if self.act_as is not None:
            m["act_as"] = self.act_as.to_map()
        return m

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> EntityUpdateRequest:
        act_as = m.get("act_as")
        return cls(
            _wire_uuid(m["entity_id"], "entity_id"),
            _wire_str(m["canonical_name"], "canonical_name"),
            _wire_list(m["aliases"], "aliases", _wire_str),
            list(_wire_bytes(m["attributes_blob"], "attributes_blob")),
            None if act_as is None else ActAs.from_map(act_as),
        )


@dataclass
class EntityUpdateResponse:
    """ENTITY_UPDATE_RESP (``0x01B2``). The post-update view."""

    entity: EntityView

    def to_map(self) -> dict[str, Any]:
        return {"entity": self.entity.to_map()}

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> EntityUpdateResponse:
        return cls(EntityView.from_map(m["entity"]))


@dataclass
class EntityRenameRequest:
    """ENTITY_RENAME (``0x0133``). The replaced canonical spelling becomes an alias."""

    entity_id: bytes
    new_canonical_name: str

    # Effective identity this rename runs as. Omitted from the CBOR map
    # when None so the common single-tenant path stays byte-identical.
    act_as: Optional[ActAs] = None

    def to_map(self) -> dict[str, Any]:
        m: dict[str, Any] = {
            "entity_id": self.entity_id,
            "new_canonical_name": self.new_canonical_name,
        }
        if self.act_as is not None:
            m["act_as"] = self.act_as.to_map()
        return m

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> EntityRenameRequest:
        _closed_map(m, "entity_id", "new_canonical_name", "act_as")
        act_as = m.get("act_as")
        return cls(
            _wire_uuid(m["entity_id"], "entity_id"),
            _wire_str(m["new_canonical_name"], "new_canonical_name"),
            None if act_as is None else ActAs.from_map(act_as),
        )


@dataclass
class EntityRenameResponse:
    """ENTITY_RENAME_RESP (``0x01B3``). The post-rename view."""

    entity: EntityView

    def to_map(self) -> dict[str, Any]:
        return {"entity": self.entity.to_map()}

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> EntityRenameResponse:
        return cls(EntityView.from_map(m["entity"]))


@dataclass
class EntityMergeRequest:
    """ENTITY_MERGE (``0x0134``). Fold ``merged`` into ``survivor``."""

    survivor: bytes
    merged: bytes
    confidence: float
    reason: str

    # Effective identity this merge runs as. Omitted from the CBOR map
    # when None so the common single-tenant path stays byte-identical.
    act_as: Optional[ActAs] = None

    def to_map(self) -> dict[str, Any]:
        m: dict[str, Any] = {
            "survivor": self.survivor,
            "merged": self.merged,
            "confidence": round_f32(self.confidence),
            "reason": self.reason,
        }
        if self.act_as is not None:
            m["act_as"] = self.act_as.to_map()
        return m

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> EntityMergeRequest:
        act_as = m.get("act_as")
        return cls(
            _wire_uuid(m["survivor"], "survivor"),
            _wire_uuid(m["merged"], "merged"),
            _wire_float(m["confidence"], "confidence"),
            _wire_str(m["reason"], "reason"),
            None if act_as is None else ActAs.from_map(act_as),
        )


@dataclass
class EntityMergeResponse:
    """ENTITY_MERGE_RESP (``0x01B4``). Merge-audit id + reversible window."""

    audit_id: bytes
    grace_period_seconds: int

    def to_map(self) -> dict[str, Any]:
        return {"audit_id": self.audit_id, "grace_period_seconds": self.grace_period_seconds}

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> EntityMergeResponse:
        return cls(
            _wire_uuid(m["audit_id"], "audit_id"),
            _wire_uint(m["grace_period_seconds"], "grace_period_seconds", 64),
        )


@dataclass
class EntityUnmergeRequest:
    """ENTITY_UNMERGE (``0x0135``). Undo a merge within its grace window."""

    merged_entity: bytes

    # Effective identity this unmerge runs as. Omitted from the CBOR map
    # when None so the common single-tenant path stays byte-identical.
    act_as: Optional[ActAs] = None

    def to_map(self) -> dict[str, Any]:
        m: dict[str, Any] = {"merged_entity": self.merged_entity}
        if self.act_as is not None:
            m["act_as"] = self.act_as.to_map()
        return m

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> EntityUnmergeRequest:
        act_as = m.get("act_as")
        return cls(
            _wire_uuid(m["merged_entity"], "merged_entity"),
            None if act_as is None else ActAs.from_map(act_as),
        )


@dataclass
class EntityUnmergeResponse:
    """ENTITY_UNMERGE_RESP (``0x01B5``). The restored entity's id."""

    restored_entity_id: bytes

    def to_map(self) -> dict[str, Any]:
        return {"restored_entity_id": self.restored_entity_id}

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> EntityUnmergeResponse:
        return cls(_wire_uuid(m["restored_entity_id"], "restored_entity_id"))


@dataclass
class EntityTombstoneRequest:
    """ENTITY_TOMBSTONE (``0x0138``). Soft-retire with an audit reason."""

    entity_id: bytes
    reason: str

    # Effective identity this tombstone runs as. Omitted from the CBOR map
    # when None so the common single-tenant path stays byte-identical.
    act_as: Optional[ActAs] = None

    def to_map(self) -> dict[str, Any]:
        m: dict[str, Any] = {
            "entity_id": self.entity_id,
            "reason": self.reason,
        }
        if self.act_as is not None:
            m["act_as"] = self.act_as.to_map()
        return m

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> EntityTombstoneRequest:
        act_as = m.get("act_as")
        return cls(
            _wire_uuid(m["entity_id"], "entity_id"),
            _wire_str(m["reason"], "reason"),
            None if act_as is None else ActAs.from_map(act_as),
        )


@dataclass
class EntityTombstoneResponse:
    """ENTITY_TOMBSTONE_RESP (``0x01B8``). When the retirement took effect."""

    tombstoned_at_unix_nanos: int

    def to_map(self) -> dict[str, Any]:
        return {"tombstoned_at_unix_nanos": self.tombstoned_at_unix_nanos}

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> EntityTombstoneResponse:
        return cls(_wire_uint(m["tombstoned_at_unix_nanos"], "tombstoned_at_unix_nanos", 64))


# ---------------------------------------------------------------------------
# Statement lifecycle — a claim is revised (supersede), walked back (retract),
# retired (tombstone), or inspected across versions (history).
# ---------------------------------------------------------------------------


@dataclass
class StatementSupersedeRequest:
    """STATEMENT_SUPERSEDE (``0x0142``). Revise a claim, keeping the chain."""

    old_statement_id: bytes
    new_statement: StatementCreateRequest

    # Effective identity this supersede runs as. Omitted from the CBOR map
    # when None so the common single-tenant path stays byte-identical.
    act_as: Optional[ActAs] = None

    def to_map(self) -> dict[str, Any]:
        m: dict[str, Any] = {
            "old_statement_id": self.old_statement_id,
            "new_statement": self.new_statement.to_map(),
        }
        if self.act_as is not None:
            m["act_as"] = self.act_as.to_map()
        return m

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> StatementSupersedeRequest:
        act_as = m.get("act_as")
        return cls(
            _wire_uuid(m["old_statement_id"], "old_statement_id"),
            StatementCreateRequest.from_map(m["new_statement"]),
            None if act_as is None else ActAs.from_map(act_as),
        )


@dataclass
class StatementSupersedeResponse:
    """STATEMENT_SUPERSEDE_RESP (``0x01C2``). New id + chain root + version."""

    new_statement_id: bytes
    chain_root: bytes
    version: int

    def to_map(self) -> dict[str, Any]:
        return {
            "new_statement_id": self.new_statement_id,
            "chain_root": self.chain_root,
            "version": self.version,
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> StatementSupersedeResponse:
        return cls(
            _wire_uuid(m["new_statement_id"], "new_statement_id"),
            _wire_uuid(m["chain_root"], "chain_root"),
            _wire_uint(m["version"], "version", 32),
        )


@dataclass
class StatementTombstoneRequest:
    """STATEMENT_TOMBSTONE (``0x0143``). Soft-retire; ``reason`` is 1..=4."""

    statement_id: bytes
    reason: int
    reason_message: str

    # Effective identity this tombstone runs as. Omitted from the CBOR map
    # when None so the common single-tenant path stays byte-identical.
    act_as: Optional[ActAs] = None

    def to_map(self) -> dict[str, Any]:
        m: dict[str, Any] = {
            "statement_id": self.statement_id,
            "reason": self.reason,
            "reason_message": self.reason_message,
        }
        if self.act_as is not None:
            m["act_as"] = self.act_as.to_map()
        return m

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> StatementTombstoneRequest:
        act_as = m.get("act_as")
        return cls(
            _wire_uuid(m["statement_id"], "statement_id"),
            _wire_uint(m["reason"], "reason", 8),
            _wire_str(m["reason_message"], "reason_message"),
            None if act_as is None else ActAs.from_map(act_as),
        )


@dataclass
class StatementTombstoneResponse:
    """STATEMENT_TOMBSTONE_RESP (``0x01C3``)."""

    tombstoned_at_unix_nanos: int

    def to_map(self) -> dict[str, Any]:
        return {"tombstoned_at_unix_nanos": self.tombstoned_at_unix_nanos}

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> StatementTombstoneResponse:
        return cls(_wire_uint(m["tombstoned_at_unix_nanos"], "tombstoned_at_unix_nanos", 64))


@dataclass
class StatementRetractRequest:
    """STATEMENT_RETRACT (``0x0144``). Assert wrong; schedules a hard-zero."""

    statement_id: bytes
    reason: int
    reason_message: str

    # Effective identity this retraction runs as. Omitted from the CBOR map
    # when None so the common single-tenant path stays byte-identical.
    act_as: Optional[ActAs] = None

    def to_map(self) -> dict[str, Any]:
        m: dict[str, Any] = {
            "statement_id": self.statement_id,
            "reason": self.reason,
            "reason_message": self.reason_message,
        }
        if self.act_as is not None:
            m["act_as"] = self.act_as.to_map()
        return m

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> StatementRetractRequest:
        act_as = m.get("act_as")
        return cls(
            _wire_uuid(m["statement_id"], "statement_id"),
            _wire_uint(m["reason"], "reason", 8),
            _wire_str(m["reason_message"], "reason_message"),
            None if act_as is None else ActAs.from_map(act_as),
        )


@dataclass
class StatementRetractResponse:
    """STATEMENT_RETRACT_RESP (``0x01C4``). Retracted-at + scheduled zero-at."""

    retracted_at_unix_nanos: int
    will_zero_at_unix_nanos: int

    def to_map(self) -> dict[str, Any]:
        return {
            "retracted_at_unix_nanos": self.retracted_at_unix_nanos,
            "will_zero_at_unix_nanos": self.will_zero_at_unix_nanos,
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> StatementRetractResponse:
        return cls(
            _wire_uint(m["retracted_at_unix_nanos"], "retracted_at_unix_nanos", 64),
            _wire_uint(m["will_zero_at_unix_nanos"], "will_zero_at_unix_nanos", 64),
        )


@dataclass
class StatementHistoryRequest:
    """STATEMENT_HISTORY (``0x0145``)."""

    anchor_id: bytes
    include_tombstoned: bool
    # Keyset page size (``1..=1000``).
    limit: int = 100
    # Opaque keyset cursor — empty on the first page, then the ``next_cursor``
    # echoed from the previous response. A plain byte vector (``Vec<u8>``), so
    # it encodes as a CBOR array of unsigned ints, NOT a byte string.
    cursor: list[int] = field(default_factory=list)

    # Effective identity this history read runs as. Omitted from the CBOR map
    # when None so the common single-tenant path stays byte-identical.
    act_as: Optional[ActAs] = None

    def to_map(self) -> dict[str, Any]:
        m: dict[str, Any] = {
            "anchor_id": self.anchor_id,
            "include_tombstoned": self.include_tombstoned,
            "limit": self.limit,
            "cursor": list(self.cursor),
        }
        if self.act_as is not None:
            m["act_as"] = self.act_as.to_map()
        return m

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> StatementHistoryRequest:
        act_as = m.get("act_as")
        return cls(
            _wire_uuid(m["anchor_id"], "anchor_id"),
            _wire_bool(m["include_tombstoned"], "include_tombstoned"),
            _wire_uint(m["limit"], "limit", 32),
            list(_wire_bytes(m["cursor"], "cursor")),
            None if act_as is None else ActAs.from_map(act_as),
        )


@dataclass
class StatementHistoryResponseFrame:
    """STATEMENT_HISTORY_RESP (``0x01C5``), one streamed frame."""

    items: list[StatementView]
    chain_root: bytes
    total_versions: int
    # Opaque keyset token to resume from — empty when the chain is exhausted.
    # A plain byte vector (``Vec<u8>``), so it encodes as a CBOR array of
    # unsigned ints, NOT a byte string.
    next_cursor: list[int]
    is_final: bool

    def to_map(self) -> dict[str, Any]:
        return {
            "items": [i.to_map() for i in self.items],
            "chain_root": self.chain_root,
            "total_versions": self.total_versions,
            "next_cursor": list(self.next_cursor),
            "is_final": self.is_final,
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> StatementHistoryResponseFrame:
        return cls(
            [StatementView.from_map(x) for x in m["items"]],
            _wire_uuid(m["chain_root"], "chain_root"),
            _wire_uint(m["total_versions"], "total_versions", 32),
            list(_wire_bytes(m["next_cursor"], "next_cursor")),
            _wire_bool(m["is_final"], "is_final"),
        )


# ---------------------------------------------------------------------------
# The currency-moving statement operations — close a contest (resolve
# conflict), exclude an interval that was never valid (void), or change a
# claim's provenance tier (retier).
#
# All three decide which claim a cell reads as current, so all three carry the
# same gate: the key must hold RESOLVE, and the acting identity's trust tier
# must be at least the highest tier present in the contest. RESOLVE is in no
# permission bundle, so an ENCODE key reaches none of them.
# ---------------------------------------------------------------------------


@dataclass
class StatementResolveConflictRequest:
    """STATEMENT_RESOLVE_CONFLICT (``0x0147``). Name the surviving claim in a
    contested cell.

    Every other claim contesting the cell is superseded by the survivor, the
    survivor returns to current, and the conflict row records who closed it
    and when. Leaving a contested cell is an operation, never an inference.

    The contest is identified by the survivor's own ``(subject, predicate)``
    cell, read from its row rather than taken from the request — so a caller
    cannot name a claim in one cell and close another.

    Refused when: the survivor is not itself one of the contesting claims;
    the statement is unknown to the caller's ``(namespace, space)``, which
    reads as not found rather than forbidden; the key lacks ``RESOLVE``; the
    acting identity's tier is below the highest tier in the contest, so
    defeating a Curated claim needs Curated whichever side of the contest it
    sits on; or ``reason_message`` exceeds 4 KiB.
    """

    survivor_statement_id: bytes
    # Audit note recorded with the resolution. Capped at 4 KiB.
    reason_message: str

    # Effective identity this resolution runs as. Omitted from the CBOR map
    # when None so the common single-tenant path stays byte-identical.
    act_as: Optional[ActAs] = None

    def to_map(self) -> dict[str, Any]:
        m: dict[str, Any] = {
            "survivor_statement_id": self.survivor_statement_id,
            "reason_message": self.reason_message,
        }
        if self.act_as is not None:
            m["act_as"] = self.act_as.to_map()
        return m

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> StatementResolveConflictRequest:
        act_as = m.get("act_as")
        return cls(
            _wire_uuid(m["survivor_statement_id"], "survivor_statement_id"),
            _wire_str(m["reason_message"], "reason_message"),
            None if act_as is None else ActAs.from_map(act_as),
        )


@dataclass
class StatementResolveConflictResponse:
    """STATEMENT_RESOLVE_CONFLICT_RESP (``0x01C7``). When the contest closed,
    and how many contesting claims the survivor displaced."""

    resolved_at_unix_nanos: int
    superseded_count: int

    def to_map(self) -> dict[str, Any]:
        return {
            "resolved_at_unix_nanos": self.resolved_at_unix_nanos,
            "superseded_count": self.superseded_count,
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> StatementResolveConflictResponse:
        return cls(
            _wire_uint(m["resolved_at_unix_nanos"], "resolved_at_unix_nanos", 64),
            _wire_uint(m["superseded_count"], "superseded_count", 32),
        )


@dataclass
class StatementVoidRequest:
    """STATEMENT_VOID (``0x0148``). Record that a claim's interval was never
    valid — "was never true", not "stopped being true".

    Distinct from supersession: the interval is **excluded** from every
    world-time read rather than ended, and the row carries its own reason code
    saying the interval was never valid. The void also reverts every
    ``valid_to`` the voided claim caused, so the rows it displaced read as
    current again; without that, voiding a winner would leave the loser
    truncated by an interval that never existed and both ends of the cell
    would read as not current.

    Excluding a claim is strictly more destructive than superseding one, so it
    carries the full currency-moving gate.

    Refused when: the statement is unknown to the caller's
    ``(namespace, space)``, which reads as not found; the key lacks
    ``RESOLVE``; the acting identity's tier is below the highest tier in the
    cell — which includes every claim the target displaced, because the void
    hands each of them its interval back; or ``reason_message`` exceeds 4 KiB.
    """

    statement_id: bytes
    # Why the interval was never valid. Audit-only; capped at 4 KiB.
    reason_message: str

    # Effective identity this void runs as. Omitted from the CBOR map when
    # None so the common single-tenant path stays byte-identical.
    act_as: Optional[ActAs] = None

    def to_map(self) -> dict[str, Any]:
        m: dict[str, Any] = {
            "statement_id": self.statement_id,
            "reason_message": self.reason_message,
        }
        if self.act_as is not None:
            m["act_as"] = self.act_as.to_map()
        return m

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> StatementVoidRequest:
        act_as = m.get("act_as")
        return cls(
            _wire_uuid(m["statement_id"], "statement_id"),
            _wire_str(m["reason_message"], "reason_message"),
            None if act_as is None else ActAs.from_map(act_as),
        )


@dataclass
class StatementVoidResponse:
    """STATEMENT_VOID_RESP (``0x01C8``). When the interval was excluded, and
    how many rows got back a ``valid_to`` the voided claim had set. Zero is
    the normal case for a claim that beat nobody."""

    voided_at_unix_nanos: int
    reverted_valid_to_count: int

    def to_map(self) -> dict[str, Any]:
        return {
            "voided_at_unix_nanos": self.voided_at_unix_nanos,
            "reverted_valid_to_count": self.reverted_valid_to_count,
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> StatementVoidResponse:
        return cls(
            _wire_uint(m["voided_at_unix_nanos"], "voided_at_unix_nanos", 64),
            _wire_uint(m["reverted_valid_to_count"], "reverted_valid_to_count", 32),
        )


@dataclass
class StatementRetierRequest:
    """STATEMENT_RETIER (``0x0149``). Change a claim's provenance tier.

    A tier is immutable after write, so changing one is an explicit, audited
    operation rather than a later write — otherwise a later write becomes an
    upgrade path. ``new_tier`` is a trust-tier discriminant: ``0`` Reported,
    ``1`` Observed, ``2`` Asserted, ``3`` Curated.

    Two bounds apply, not one. The caller passes the currency-moving gate,
    *and* the target tier may not exceed the acting identity's own: a writer
    may lower a tier and never raise one above its own ceiling. The gate is
    ``RESOLVE`` rather than ``ADMIN`` on purpose — a key that mints keys is
    not the same authority as one that may defeat a curated claim.

    Refused when: ``new_tier`` names no tier; the statement is unknown to the
    caller's ``(namespace, space)``, which reads as not found; the key lacks
    ``RESOLVE``; the acting identity's tier is below the highest tier in the
    contest, or below ``new_tier``; or ``reason_message`` exceeds 4 KiB.
    """

    statement_id: bytes
    # Target tier as a trust-tier discriminant (0..=3).
    new_tier: int
    # Audit note recorded with the change. Capped at 4 KiB.
    reason_message: str

    # Effective identity this re-tier runs as. Omitted from the CBOR map when
    # None so the common single-tenant path stays byte-identical.
    act_as: Optional[ActAs] = None

    def to_map(self) -> dict[str, Any]:
        m: dict[str, Any] = {
            "statement_id": self.statement_id,
            "new_tier": self.new_tier,
            "reason_message": self.reason_message,
        }
        if self.act_as is not None:
            m["act_as"] = self.act_as.to_map()
        return m

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> StatementRetierRequest:
        act_as = m.get("act_as")
        return cls(
            _wire_uuid(m["statement_id"], "statement_id"),
            _wire_uint(m["new_tier"], "new_tier", 8),
            _wire_str(m["reason_message"], "reason_message"),
            None if act_as is None else ActAs.from_map(act_as),
        )


@dataclass
class StatementRetierResponse:
    """STATEMENT_RETIER_RESP (``0x01C9``). When the tier changed, and the tier
    the row carried before, as a trust-tier discriminant."""

    retiered_at_unix_nanos: int
    previous_tier: int

    def to_map(self) -> dict[str, Any]:
        return {
            "retiered_at_unix_nanos": self.retiered_at_unix_nanos,
            "previous_tier": self.previous_tier,
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> StatementRetierResponse:
        return cls(
            _wire_uint(m["retiered_at_unix_nanos"], "retiered_at_unix_nanos", 64),
            _wire_uint(m["previous_tier"], "previous_tier", 8),
        )


# ---------------------------------------------------------------------------
# Relation lifecycle + traversal — fetch one (get), revise (supersede), retire
# (tombstone), or walk the graph from an entity (traverse).
# ---------------------------------------------------------------------------


@dataclass
class RelationGetRequest:
    """RELATION_GET (``0x0151``). Fetch one relation by id.
    ``follow_supersession`` returns the current head of a superseded relation's
    chain rather than the (retired) id asked for."""

    relation_id: bytes
    follow_supersession: bool
    # Effective identity this get runs as. Omitted from the CBOR map when None so
    # the common single-tenant path stays byte-identical.
    act_as: Optional[ActAs] = None

    def to_map(self) -> dict[str, Any]:
        m: dict[str, Any] = {
            "relation_id": self.relation_id,
            "follow_supersession": self.follow_supersession,
        }
        if self.act_as is not None:
            m["act_as"] = self.act_as.to_map()
        return m

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> RelationGetRequest:
        act_as = m.get("act_as")
        return cls(
            _wire_uuid(m["relation_id"], "relation_id"),
            _wire_bool(m["follow_supersession"], "follow_supersession"),
            None if act_as is None else ActAs.from_map(act_as),
        )


@dataclass
class RelationGetResponse:
    """RELATION_GET_RESP (``0x01D1``). The relation view;
    ``returned_via_supersession`` flags that the view is the chain head, not the
    exact id requested."""

    relation: RelationView
    returned_via_supersession: bool

    def to_map(self) -> dict[str, Any]:
        return {
            "relation": self.relation.to_map(),
            "returned_via_supersession": self.returned_via_supersession,
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> RelationGetResponse:
        return cls(
            RelationView.from_map(_as_map(m["relation"])),
            _wire_bool(m["returned_via_supersession"], "returned_via_supersession"),
        )


@dataclass
class RelationSupersedeRequest:
    """RELATION_SUPERSEDE (``0x0152``). Revise a relation, keeping the old and
    new on one chain. The new edge is a full ``RelationCreateRequest``."""

    old_relation_id: bytes
    new_relation: RelationCreateRequest

    # Effective identity this supersede runs as. Omitted from the CBOR map
    # when None so the common single-tenant path stays byte-identical.
    act_as: Optional[ActAs] = None

    def to_map(self) -> dict[str, Any]:
        m: dict[str, Any] = {
            "old_relation_id": self.old_relation_id,
            "new_relation": self.new_relation.to_map(),
        }
        if self.act_as is not None:
            m["act_as"] = self.act_as.to_map()
        return m

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> RelationSupersedeRequest:
        act_as = m.get("act_as")
        return cls(
            _wire_uuid(m["old_relation_id"], "old_relation_id"),
            RelationCreateRequest.from_map(m["new_relation"]),
            None if act_as is None else ActAs.from_map(act_as),
        )


@dataclass
class RelationSupersedeResponse:
    """RELATION_SUPERSEDE_RESP (``0x01D2``). New relation id + monotonic
    version."""

    new_relation_id: bytes
    version: int

    def to_map(self) -> dict[str, Any]:
        return {"new_relation_id": self.new_relation_id, "version": self.version}

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> RelationSupersedeResponse:
        return cls(
            _wire_uuid(m["new_relation_id"], "new_relation_id"),
            _wire_uint(m["version"], "version", 32),
        )


@dataclass
class RelationTombstoneRequest:
    """RELATION_TOMBSTONE (``0x0153``). Soft-retire a relation with a reason.

    ``reason`` is the same closed audit set ``STATEMENT_TOMBSTONE`` takes --
    ``1=SourceMemoryForgotten / 2=UserRequest / 3=SchemaInvalidation /
    4=ExtractorRetraction`` -- and ``reason_message`` is the free-text note.
    """

    relation_id: bytes
    reason: int  # u8, one of 1..=4
    reason_message: str

    # Effective identity this tombstone runs as. Omitted from the CBOR map
    # when None so the common single-tenant path stays byte-identical.
    act_as: Optional[ActAs] = None

    def to_map(self) -> dict[str, Any]:
        m: dict[str, Any] = {
            "relation_id": self.relation_id,
            "reason": self.reason,
            "reason_message": self.reason_message,
        }
        if self.act_as is not None:
            m["act_as"] = self.act_as.to_map()
        return m

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> RelationTombstoneRequest:
        act_as = m.get("act_as")
        return cls(
            _wire_uuid(m["relation_id"], "relation_id"),
            _wire_uint(m["reason"], "reason", 8),
            _wire_str(m["reason_message"], "reason_message"),
            None if act_as is None else ActAs.from_map(act_as),
        )


@dataclass
class RelationTombstoneResponse:
    """RELATION_TOMBSTONE_RESP (``0x01D3``). When the retire took effect."""

    tombstoned_at_unix_nanos: int

    def to_map(self) -> dict[str, Any]:
        return {"tombstoned_at_unix_nanos": self.tombstoned_at_unix_nanos}

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> RelationTombstoneResponse:
        return cls(_wire_uint(m["tombstoned_at_unix_nanos"], "tombstoned_at_unix_nanos", 64))


StepDirectionWire = Literal["forward", "reverse"]
"""How a traversal step walked its edge: ``forward`` from the edge's stored
source to its target, ``reverse`` from its stored target back to its source."""


@dataclass
class TraversalStepWire:
    """One hop in a traversal path, in walk order: ``from`` is the entity the
    walk left and ``to`` the entity it reached, so each step's ``to`` is the
    next step's ``from``; ``direction`` says how the walk followed the edge.
    The wire keys ``from`` / ``to`` map to the ``from_`` / ``to`` attributes
    (``from`` is a Python keyword)."""

    identity: RelationIdentity
    from_: bytes
    to: bytes
    direction: StepDirectionWire
    polarity: Polarity
    modality: Modality
    recurrence: Recurrence
    depth: int

    def to_map(self) -> dict[str, Any]:
        return {
            "identity": self.identity.to_map(),
            "from": self.from_,
            "to": self.to,
            "direction": self.direction,
            "polarity": self.polarity,
            "modality": self.modality,
            "recurrence": self.recurrence,
            "depth": self.depth,
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> TraversalStepWire:
        _closed_map(
            m,
            "identity",
            "from",
            "to",
            "direction",
            "polarity",
            "modality",
            "recurrence",
            "depth",
        )
        return cls(
            RelationIdentity.from_map(_as_map(m["identity"])),
            _wire_uuid(m["from"], "from"),
            _wire_uuid(m["to"], "to"),
            _event_variant(m["direction"], get_args(StepDirectionWire)),
            *_decode_relation_qualification(m),
            _wire_uint(m["depth"], "depth", 32),
        )


@dataclass
class TraversalPathWire:
    """One path the traversal found, as an ordered list of steps."""

    steps: list[TraversalStepWire]

    def to_map(self) -> dict[str, Any]:
        return {"steps": [s.to_map() for s in self.steps]}

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> TraversalPathWire:
        return cls([TraversalStepWire.from_map(s) for s in m["steps"]])


@dataclass
class RelationTraverseRequest:
    """RELATION_TRAVERSE (``0x0156``). Multi-hop walk of the relation graph from
    ``start_entity``. ``direction`` is outgoing/incoming/both; ``max_depth`` is
    in 1..=5 and ``max_nodes`` in 1..=1000 caps the entities reached besides
    the start; ``relation_types`` and ``labels`` are each empty for any, and
    ``validity`` admits only edges whose validity window passes it."""

    start_entity: bytes
    relation_types: list[str]
    labels: list[str]
    direction: int  # u8
    max_depth: int
    max_nodes: int
    validity: ValidityFilterWire
    include_superseded: bool
    # Follow every relation whatever its polarity and modality. Without it the
    # walk follows affirmed actual or habitual relations, and affirmed planned
    # or scheduled ones whose stated start has come by the ``as_of`` instant,
    # else by the time of the read.
    include_qualified: bool
    # Effective identity this traversal runs as. Omitted from the CBOR map when
    # None so the common single-tenant path stays byte-identical.
    act_as: Optional[ActAs] = None

    def to_map(self) -> dict[str, Any]:
        m: dict[str, Any] = {
            "start_entity": self.start_entity,
            "relation_types": list(self.relation_types),
            "labels": list(self.labels),
            "direction": self.direction,
            "max_depth": self.max_depth,
            "max_nodes": self.max_nodes,
            "validity": _encode_validity(self.validity),
            "include_superseded": self.include_superseded,
            "include_qualified": self.include_qualified,
        }
        if self.act_as is not None:
            m["act_as"] = self.act_as.to_map()
        return m

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> RelationTraverseRequest:
        act_as = m.get("act_as")
        return cls(
            _wire_uuid(m["start_entity"], "start_entity"),
            _wire_list(m["relation_types"], "relation_types", _wire_str),
            _wire_list(m["labels"], "labels", _wire_str),
            _wire_uint(m["direction"], "direction", 8),
            _wire_uint(m["max_depth"], "max_depth", 32),
            _wire_uint(m["max_nodes"], "max_nodes", 32),
            _decode_validity(m["validity"]),
            _wire_bool(m["include_superseded"], "include_superseded"),
            _wire_bool(m["include_qualified"], "include_qualified"),
            None if act_as is None else ActAs.from_map(act_as),
        )


@dataclass(frozen=True)
class TraversalNodeWire:
    """One entity a traversal reached, or its start: its readable ``name`` and
    open ``kind``, each None when unknown."""

    entity_id: bytes
    name: str | None = None
    kind: str | None = None

    def to_map(self) -> dict[str, Any]:
        return {"entity_id": self.entity_id, "name": self.name, "kind": self.kind}

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> TraversalNodeWire:
        _closed_map(m, "entity_id", "name", "kind")
        return cls(
            _wire_uuid(m["entity_id"], "entity_id"),
            _optional_text(m["name"]),
            _optional_text(m["kind"]),
        )


@dataclass
class RelationTraverseResponseFrame:
    """RELATION_TRAVERSE_RESP (``0x01D6``). The walk is breadth-first and
    reaches each entity once; ``nodes`` holds the start and every entity a
    returned path touches. ``truncated`` is true when ``max_nodes`` or an
    expansion's row cap cut the walk short; ``total_paths`` equals
    ``len(paths)`` and is a lower bound when truncated."""

    paths: list[TraversalPathWire]
    nodes: list[TraversalNodeWire]
    total_paths: int
    truncated: bool
    is_final: bool

    def to_map(self) -> dict[str, Any]:
        return {
            "paths": [p.to_map() for p in self.paths],
            "nodes": [n.to_map() for n in self.nodes],
            "total_paths": self.total_paths,
            "truncated": self.truncated,
            "is_final": self.is_final,
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> RelationTraverseResponseFrame:
        return cls(
            [TraversalPathWire.from_map(p) for p in m["paths"]],
            [TraversalNodeWire.from_map(_as_map(n)) for n in m["nodes"]],
            _wire_uint(m["total_paths"], "total_paths", 32),
            _wire_bool(m["truncated"], "truncated"),
            _wire_bool(m["is_final"], "is_final"),
        )


# ---------------------------------------------------------------------------
# Query introspection — the plan (explain) and execution trace, a debug
# surface that wraps a full QueryRequest.
# ---------------------------------------------------------------------------


@dataclass
class QueryExplainRequest:
    """QUERY_EXPLAIN (``0x0161``). Ask for the plan of a query without running
    it. Wraps a full :class:`QueryRequest`."""

    query: QueryRequest

    # Effective identity this explain runs as. Omitted from the CBOR map
    # when None so the common single-tenant path stays byte-identical.
    act_as: Optional[ActAs] = None

    def to_map(self) -> dict[str, Any]:
        m: dict[str, Any] = {"query": self.query.to_map()}
        if self.act_as is not None:
            m["act_as"] = self.act_as.to_map()
        return m

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> QueryExplainRequest:
        act_as = m.get("act_as")
        return cls(
            QueryRequest.from_map(m["query"]), None if act_as is None else ActAs.from_map(act_as)
        )


@dataclass
class QueryExplainResponse:
    """QUERY_EXPLAIN_RESP (``0x01E1``). The plan text plus an estimated cost."""

    plan_text: str
    estimated_cost_ms: float  # f32

    def to_map(self) -> dict[str, Any]:
        return {
            "plan_text": self.plan_text,
            "estimated_cost_ms": round_f32(self.estimated_cost_ms),
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> QueryExplainResponse:
        return cls(
            _wire_str(m["plan_text"], "plan_text"),
            _wire_float(m["estimated_cost_ms"], "estimated_cost_ms"),
        )


@dataclass
class QueryTraceRequest:
    """QUERY_TRACE (``0x0162``). Run a query and return its per-stage execution
    trace. Wraps a full :class:`QueryRequest`."""

    query: QueryRequest

    # Effective identity this trace runs as. Omitted from the CBOR map
    # when None so the common single-tenant path stays byte-identical.
    act_as: Optional[ActAs] = None

    def to_map(self) -> dict[str, Any]:
        m: dict[str, Any] = {"query": self.query.to_map()}
        if self.act_as is not None:
            m["act_as"] = self.act_as.to_map()
        return m

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> QueryTraceRequest:
        act_as = m.get("act_as")
        return cls(
            QueryRequest.from_map(m["query"]), None if act_as is None else ActAs.from_map(act_as)
        )


@dataclass
class QueryTraceResponse:
    """QUERY_TRACE_RESP (``0x01E2``). The trace text plus total latency."""

    trace_text: str
    total_latency_ms: float  # f64

    def to_map(self) -> dict[str, Any]:
        return {
            "trace_text": self.trace_text,
            "total_latency_ms": mark_f64(self.total_latency_ms),
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> QueryTraceResponse:
        return cls(
            _wire_str(m["trace_text"], "trace_text"),
            _wire_float(m["total_latency_ms"], "total_latency_ms"),
        )


# ---------------------------------------------------------------------------
# Space registry — SPACE_CREATE / SPACE_LIST / SPACE_DELETE.
#
# A space is the per-request isolation unit within a namespace. Registry
# echoes carry the human-readable structured space string (``space_id: str``,
# a CBOR text string), not the derived 16-byte storage id.
# ---------------------------------------------------------------------------


@dataclass
class SpaceView:
    """One space row in a :class:`SpaceListResponse`: the human-readable
    structured space string plus activity and cardinality counters."""

    space: str
    created_at_unix_nanos: int
    last_active_unix_nanos: int
    memory_count: int
    session_count: int

    def to_map(self) -> dict[str, Any]:
        return {
            "space": self.space,
            "created_at_unix_nanos": self.created_at_unix_nanos,
            "last_active_unix_nanos": self.last_active_unix_nanos,
            "memory_count": self.memory_count,
            "session_count": self.session_count,
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> SpaceView:
        return cls(
            _wire_str(m["space"], "space"),
            _wire_uint(m["created_at_unix_nanos"], "created_at_unix_nanos", 64),
            _wire_uint(m["last_active_unix_nanos"], "last_active_unix_nanos", 64),
            _wire_uint(m["memory_count"], "memory_count", 64),
            _wire_uint(m["session_count"], "session_count", 32),
        )


class ExtractionMode(str, Enum):
    ENABLED = "enabled"
    DISABLED = "disabled"


@dataclass
class SpaceCreateRequest:
    """SPACE_CREATE (``0x0070``). Provision the caller's effective space
    explicitly; idempotent. ``metadata`` is an opaque blob (CBOR array of
    ints), omitted from the map when None. Extraction is enabled by default."""

    metadata: Optional[list[int]] = None  # Vec<u8> -> CBOR array of ints
    act_as: Optional[ActAs] = None
    extraction: ExtractionMode = ExtractionMode.ENABLED

    def to_map(self) -> dict[str, Any]:
        m: dict[str, Any] = {}
        if self.metadata is not None:
            m["metadata"] = list(self.metadata)
        if self.act_as is not None:
            m["act_as"] = self.act_as.to_map()
        if self.extraction != ExtractionMode.ENABLED:
            m["extraction"] = self.extraction.value
        return m

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> SpaceCreateRequest:
        metadata = _wire_optional(m.get("metadata"), "metadata", _wire_bytes)
        act_as = m.get("act_as")
        return cls(
            None if metadata is None else list(metadata),
            None if act_as is None else ActAs.from_map(act_as),
            ExtractionMode(m.get("extraction", ExtractionMode.ENABLED)),
        )


@dataclass
class SpaceCreateResponse:
    """SPACE_CREATE_RESP (``0x00F0``). ``created`` is False on an idempotent
    replay. ``space`` is the human-readable structured space string, not the
    derived 16-byte id."""

    space: str
    created: bool
    created_at_unix_nanos: int
    last_active_unix_nanos: int
    memory_count: int
    session_count: int

    def to_map(self) -> dict[str, Any]:
        return {
            "space": self.space,
            "created": self.created,
            "created_at_unix_nanos": self.created_at_unix_nanos,
            "last_active_unix_nanos": self.last_active_unix_nanos,
            "memory_count": self.memory_count,
            "session_count": self.session_count,
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> SpaceCreateResponse:
        return cls(
            _wire_str(m["space"], "space"),
            _wire_bool(m["created"], "created"),
            _wire_uint(m["created_at_unix_nanos"], "created_at_unix_nanos", 64),
            _wire_uint(m["last_active_unix_nanos"], "last_active_unix_nanos", 64),
            _wire_uint(m["memory_count"], "memory_count", 64),
            _wire_uint(m["session_count"], "session_count", 32),
        )


SPACE_LIST_MAX_LIMIT = 1000
"""Largest ``limit`` one ``SPACE_LIST_REQ`` may ask for."""

SPACE_LIST_MAX_SPACES = 200
"""Most spaces one ``SPACE_LIST_REQ`` may name in ``spaces``."""


@dataclass
class SpaceListRequest:
    """SPACE_LIST (``0x0071``). One page of the caller's namespace's spaces, in its stable space order.

    ``limit`` is validated server-side to ``1..=SPACE_LIST_MAX_LIMIT``;
    ``cursor`` is empty on the first page, otherwise the prior ``next_cursor``.

    ``spaces`` names only these spaces, as ``act_as.space`` names a space.
    Empty lists every space; otherwise ``1..=SPACE_LIST_MAX_SPACES`` distinct
    names, and a space that is unknown or outside the caller's namespace is
    absent from the page. Brain refuses more than ``SPACE_LIST_MAX_SPACES``,
    a duplicate, a blank name, a control character or an over-long name with
    ``InvalidArgument`` naming ``spaces``. On the wire it sits between
    ``cursor`` and ``act_as`` and is omitted when empty.
    """

    limit: int
    cursor: bytes = b""
    act_as: Optional[ActAs] = None
    spaces: list[str] = field(default_factory=list)

    def to_map(self) -> dict[str, Any]:
        m: dict[str, Any] = {
            "limit": self.limit,
            "cursor": list(self.cursor),
        }
        if self.spaces:
            m["spaces"] = list(self.spaces)
        if self.act_as is not None:
            m["act_as"] = self.act_as.to_map()
        return m

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> SpaceListRequest:
        act_as = m.get("act_as")
        return cls(
            limit=_wire_uint(m["limit"], "limit", 32),
            cursor=_wire_bytes(m["cursor"], "cursor"),
            act_as=None if act_as is None else ActAs.from_map(_as_map(act_as)),
            spaces=[_event_text(s) for s in _event_array(m.get("spaces", []))],
        )


@dataclass
class SpaceListResponse:
    """SPACE_LIST_RESP (``0x00F1``). One page of spaces.

    A non-empty ``next_cursor`` means rows may follow; a page can hold fewer
    than ``limit`` rows, even none, and still carry one, so page until it is
    empty.

    ``cross_shard_complete`` says whether this listing covers the whole
    deployment. A shard only reads its own data, so it is True on a
    single-shard deployment and False above one, where the listing covers
    only the caller-shard's spaces until cross-shard scatter-gather lands.
    """

    spaces: list[SpaceView]
    next_cursor: bytes
    cross_shard_complete: bool

    def to_map(self) -> dict[str, Any]:
        return {
            "spaces": [s.to_map() for s in self.spaces],
            "next_cursor": list(self.next_cursor),
            "cross_shard_complete": self.cross_shard_complete,
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> SpaceListResponse:
        return cls(
            [SpaceView.from_map(s) for s in m["spaces"]],
            _wire_bytes(m["next_cursor"], "next_cursor"),
            _wire_bool(m["cross_shard_complete"], "cross_shard_complete"),
        )


@dataclass
class SpaceDeleteRequest:
    """SPACE_DELETE (``0x0072``). GDPR erasure of the caller's effective space —
    hard/immediate."""

    act_as: Optional[ActAs] = None

    def to_map(self) -> dict[str, Any]:
        m: dict[str, Any] = {}
        if self.act_as is not None:
            m["act_as"] = self.act_as.to_map()
        return m

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> SpaceDeleteRequest:
        act_as = m.get("act_as")
        return cls(
            None if act_as is None else ActAs.from_map(act_as),
        )


@dataclass
class SpaceDeleteResponse:
    """SPACE_DELETE_RESP (``0x00F2``). ``existed`` is False when the space had no
    registry row. ``space`` is the human-readable structured space string, not the
    derived 16-byte id."""

    space: str
    existed: bool
    memories_forgotten: int

    def to_map(self) -> dict[str, Any]:
        return {
            "space": self.space,
            "existed": self.existed,
            "memories_forgotten": self.memories_forgotten,
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> SpaceDeleteResponse:
        return cls(
            _wire_str(m["space"], "space"),
            _wire_bool(m["existed"], "existed"),
            _wire_uint(m["memories_forgotten"], "memories_forgotten", 64),
        )


# ---------------------------------------------------------------------------
# Space state — SPACE_STATE. Each statistic is either exact or unknown with a
# reason; an unknown statistic is never reported as zero.
# ---------------------------------------------------------------------------


@dataclass
class SpaceStateRequest:
    """SPACE_STATE (``0x007D``). Exact statistics of the caller's effective space."""

    act_as: Optional[ActAs] = None

    def to_map(self) -> dict[str, Any]:
        m: dict[str, Any] = {}
        if self.act_as is not None:
            m["act_as"] = self.act_as.to_map()
        return m

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> SpaceStateRequest:
        act_as = m.get("act_as")
        return cls(None if act_as is None else ActAs.from_map(act_as))


@dataclass
class SpaceStatusRequest:
    """SPACE_STATUS (0x0060). Settlement status of the effective space."""

    act_as: Optional[ActAs] = None

    def to_map(self) -> dict[str, Any]:
        return {} if self.act_as is None else {"act_as": self.act_as.to_map()}

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> SpaceStatusRequest:
        act_as = m.get("act_as")
        return cls(None if act_as is None else ActAs.from_map(_as_map(act_as)))


@dataclass(frozen=True)
class SpaceStatusFailure:
    """One failed derivation: the write and member it belongs to, the stage
    that failed and why, when it failed, and the memory it was deriving when
    the failure names one."""

    write_lsn: int
    member: int
    stage: LifecycleStage
    cause: LifecycleFailureCause
    at_unix_nanos: Optional[int] = None
    memory_id: Optional[int] = None

    def to_map(self) -> dict[str, Any]:
        m: dict[str, Any] = {
            "write_lsn": self.write_lsn,
            "member": self.member,
            "stage": int(self.stage),
            "cause": int(self.cause),
        }
        if self.at_unix_nanos is not None:
            m["at_unix_nanos"] = self.at_unix_nanos
        if self.memory_id is not None:
            m["memory_id"] = self.memory_id
        return m

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> SpaceStatusFailure:
        _closed_map(m, "write_lsn", "member", "stage", "cause", "at_unix_nanos", "memory_id")
        at, memory_id = (
            _wire_optional(m.get("at_unix_nanos"), "at_unix_nanos", _wire_uint, 64),
            _wire_optional(m.get("memory_id"), "memory_id", _wire_uint, 128),
        )
        return cls(
            _wire_uint(m["write_lsn"], "write_lsn"),
            _wire_uint(m["member"], "member", 32),
            LifecycleStage(_wire_uint(m["stage"], "stage", 8)),
            LifecycleFailureCause(_wire_uint(m["cause"], "cause", 8)),
            None if at is None else _wire_uint(at, "at_unix_nanos"),
            None if memory_id is None else _wire_uint(memory_id, "memory_id", 128),
        )


SchemaRederivationState = Literal["idle", "running", "complete", "failed"]


@dataclass(frozen=True)
class SchemaRederivationStatus:
    """Progress for the current target schema generation."""

    schema_generation_id: bytes
    state: SchemaRederivationState
    scan_complete: bool
    examined: int
    replaced: int
    skipped: int
    pending: int
    failed: int

    def to_map(self) -> dict[str, Any]:
        return {entry.name: getattr(self, entry.name) for entry in fields(self)}

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> SchemaRederivationStatus:
        state = m["state"]
        if state not in ("idle", "running", "complete", "failed"):
            raise ValueError(f"unknown schema re-derivation state: {state!r}")
        scan_complete = _wire_bool(m["scan_complete"], "scan_complete")
        if type(scan_complete) is not bool:
            raise ValueError("scan_complete must be a boolean")
        return cls(
            _schema_generation_id(m["schema_generation_id"]),
            state,
            scan_complete,
            _wire_uint(m["examined"], "examined"),
            _wire_uint(m["replaced"], "replaced"),
            _wire_uint(m["skipped"], "skipped"),
            _wire_uint(m["pending"], "pending"),
            _wire_uint(m["failed"], "failed"),
        )


@dataclass(frozen=True)
class SpaceStatusResponse:
    accepted_write_lsn: int
    settled_through_lsn: int
    settled: bool
    # Every write is settled and no derivation stage has work queued or in
    # flight, consolidation and schema re-derivation included. Only work
    # started by a later write or schema change makes it false again.
    quiescent: bool
    # Writes whose memory still waits for its embedding.
    embedding_pending: int
    extraction_pending: int
    entity_resolution_pending: int
    statement_indexing_pending: int
    lexical_publication_pending: int
    statement_vectors_queued: int
    statement_vectors_in_flight: int
    # Memories queued for their similarity and temporal links.
    links_pending: int
    auto_edges_pending: int
    temporal_edges_pending: int
    # Memories queued for consolidation, including those a running pass holds
    # until it commits.
    consolidation_pending: int
    failed_writes: int
    # Open entities waiting under the identity keys their referring roles
    # carried; each resolves whenever identity arrives for one of its keys.
    # Neither verdict waits for them.
    open_references: int
    # Open references with a review proposal pending against the confirmed
    # entities holding their key. Neither verdict waits for them.
    ambiguous_references: int
    # Referring roles the space's current publications keep as their words
    # because they carry no key any identity could resolve. They never become
    # entities and close only when the memory publishes again without them or
    # is forgotten. Neither verdict waits for them.
    unkeyed_references: int
    # Facts refused when they were composed, such as a malformed extraction.
    # They are not failed writes.
    refused_facts: int
    first_failure: Optional[SpaceStatusFailure] = None
    latest_failure: Optional[SpaceStatusFailure] = None
    schema_rederivation: SchemaRederivationStatus = field(kw_only=True)
    # Memories queued for embedding and extraction, as the space last measured
    # them.
    processing_lag: int = field(kw_only=True)
    # The lag the space may reach before new writes wait for it to drain.
    processing_lag_budget: int = field(kw_only=True)

    def to_map(self) -> dict[str, Any]:
        m = {entry.name: getattr(self, entry.name) for entry in fields(self)}
        m["first_failure"] = None if self.first_failure is None else self.first_failure.to_map()
        m["latest_failure"] = None if self.latest_failure is None else self.latest_failure.to_map()
        m["schema_rederivation"] = self.schema_rederivation.to_map()
        return m

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> SpaceStatusResponse:
        values: dict[str, Any] = {}
        for entry in fields(cls):
            name = entry.name
            if name in ("first_failure", "latest_failure"):
                value = m.get(name)
                values[name] = (
                    None if value is None else SpaceStatusFailure.from_map(_as_map(value))
                )
            elif name == "schema_rederivation":
                values[name] = SchemaRederivationStatus.from_map(_as_map(m[name]))
            elif name in ("settled", "quiescent"):
                value = m[name]
                if type(value) is not bool:
                    raise ValueError(f"{name} must be a boolean")
                values[name] = value
            else:
                values[name] = _wire_uint(m[name], name)
        status = cls(**values)
        if status.failed_writes == 0:
            if status.first_failure is not None or status.latest_failure is not None:
                raise ValueError("unexpected status failure details")
        elif status.first_failure is None or status.latest_failure is None:
            raise ValueError("missing status failure details")
        return status


class UnknownReason:
    """Why a space statistic is unknown, as its on-wire string."""

    REBUILDING = "rebuilding"
    UNAVAILABLE = "unavailable"


_UNKNOWN_REASONS = frozenset({UnknownReason.REBUILDING, UnknownReason.UNAVAILABLE})

_K = TypeVar("_K")


@dataclass(frozen=True)
class Known(Generic[_K]):
    """A statistic that is ``exact`` and carries ``value``, or ``unknown`` and
    carries ``reason`` (an :class:`UnknownReason`)."""

    state: Literal["exact", "unknown"]
    value: Optional[_K] = None
    reason: Optional[str] = None

    def __post_init__(self) -> None:
        if self.state == "exact" and (self.value is None or self.reason is not None):
            raise ValueError("an exact statistic carries a value and no reason")
        if self.state == "unknown" and (
            self.value is not None or self.reason not in _UNKNOWN_REASONS
        ):
            raise ValueError("an unknown statistic carries a known reason and no value")

    @classmethod
    def exact(cls, value: _K) -> Known[_K]:
        return cls("exact", value=value)

    @classmethod
    def unknown(cls, reason: str) -> Known[_K]:
        return cls("unknown", reason=reason)

    def to_map(self) -> dict[str, Any]:
        if self.state == "exact":
            return {"state": "exact", "value": cast("Any", self.value).to_map()}
        return {"state": "unknown", "reason": self.reason}

    @classmethod
    def from_map(cls, m: dict[str, Any], value: Callable[[dict[str, Any]], _K]) -> Known[_K]:
        state = m["state"]
        if state == "exact":
            return cls.exact(value(m["value"]))
        if state == "unknown":
            return cls.unknown(_wire_choice(m["reason"], tuple(_UNKNOWN_REASONS)))
        raise ValueError(f"unknown statistic state {state!r}")


@dataclass(frozen=True)
class Count:
    state: Literal["exact", "unindexed"]
    value: Optional[int] = None

    def to_map(self) -> dict[str, Any]:
        if self.state == "exact":
            return {"state": "exact", "value": self.value}
        return {"state": "unindexed"}

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> Count:
        state = m["state"]
        if state == "exact":
            return cls(state, _wire_uint(m["value"], "value"))
        if state == "unindexed":
            return cls(state)
        raise ValueError(f"unknown count state {state!r}")


@dataclass
class SpaceCounts:
    memories: Count
    entities: Count
    relations: Count
    sessions: Count
    statements: Count
    forgotten: Count

    def to_map(self) -> dict[str, Any]:
        return {
            "memories": self.memories.to_map(),
            "entities": self.entities.to_map(),
            "relations": self.relations.to_map(),
            "sessions": self.sessions.to_map(),
            "statements": self.statements.to_map(),
            "forgotten": self.forgotten.to_map(),
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> SpaceCounts:
        return cls(
            memories=Count.from_map(m["memories"]),
            entities=Count.from_map(m["entities"]),
            relations=Count.from_map(m["relations"]),
            sessions=Count.from_map(m["sessions"]),
            statements=Count.from_map(m["statements"]),
            forgotten=Count.from_map(m["forgotten"]),
        )


@dataclass
class MemoryKindCounts:
    episodic: Count
    semantic: Count
    consolidated: Count

    def to_map(self) -> dict[str, Any]:
        return {
            "episodic": self.episodic.to_map(),
            "semantic": self.semantic.to_map(),
            "consolidated": self.consolidated.to_map(),
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> MemoryKindCounts:
        return cls(
            episodic=Count.from_map(m["episodic"]),
            semantic=Count.from_map(m["semantic"]),
            consolidated=Count.from_map(m["consolidated"]),
        )


@dataclass
class StoreClassBytes:
    """Logical bytes a space stores in each store class."""

    records: int
    vectors: int
    lexical: int
    graph: int

    def to_map(self) -> dict[str, Any]:
        return {
            "records": self.records,
            "vectors": self.vectors,
            "lexical": self.lexical,
            "graph": self.graph,
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> StoreClassBytes:
        return cls(
            _wire_uint(m["records"], "records", 64),
            _wire_uint(m["vectors"], "vectors", 64),
            _wire_uint(m["lexical"], "lexical", 64),
            _wire_uint(m["graph"], "graph", 64),
        )


@dataclass
class SpaceStateResponse:
    """SPACE_STATE_RESP (``0x00FD``). ``stats_epoch`` advances whenever a
    statistic changes."""

    counts: Known[SpaceCounts]
    by_kind: Known[MemoryKindCounts]
    stored_bytes: Known[StoreClassBytes]
    stats_epoch: int
    extraction: ExtractionMode

    def to_map(self) -> dict[str, Any]:
        return {
            "counts": self.counts.to_map(),
            "by_kind": self.by_kind.to_map(),
            "stored_bytes": self.stored_bytes.to_map(),
            "stats_epoch": self.stats_epoch,
            "extraction": self.extraction.value,
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> SpaceStateResponse:
        return cls(
            Known.from_map(m["counts"], SpaceCounts.from_map),
            Known.from_map(m["by_kind"], MemoryKindCounts.from_map),
            Known.from_map(m["stored_bytes"], StoreClassBytes.from_map),
            _wire_uint(m["stats_epoch"], "stats_epoch", 64),
            ExtractionMode(m["extraction"]),
        )


# ---------------------------------------------------------------------------
# Receipt lookup — RECEIPT_LOOKUP. Recovers the receipt of an operation the
# caller may not have seen answered.
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ReceiptLookupBy:
    """Exactly one selector: the 16-byte ``idempotency_key`` the operation was
    sent with, or the ``server_request_id`` its response carried."""

    idempotency_key: Optional[bytes] = None
    server_request_id: Optional[int] = None

    def __post_init__(self) -> None:
        if (self.idempotency_key is None) == (self.server_request_id is None):
            raise ValueError("receipt lookup requires exactly one selector")
        if self.idempotency_key is not None and len(self.idempotency_key) != 16:
            raise ValueError("an idempotency key is 16 bytes")
        if self.server_request_id is not None and not 0 <= self.server_request_id < 1 << 128:
            raise ValueError("a server request id is an unsigned 128-bit integer")

    def to_map(self) -> dict[str, Any]:
        if self.idempotency_key is not None:
            return {"idempotency_key": self.idempotency_key}
        return {"server_request_id": cast("int", self.server_request_id).to_bytes(16, "big")}

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> ReceiptLookupBy:
        if set(m) == {"idempotency_key"}:
            return cls(idempotency_key=_wire_uuid(m["idempotency_key"], "idempotency_key"))
        if set(m) == {"server_request_id"}:
            raw = m["server_request_id"]
            if not isinstance(raw, bytes) or len(raw) != 16:
                raise ValueError("a server request id is 16 bytes")
            return cls(server_request_id=int.from_bytes(raw, "big"))
        raise ValueError("receipt lookup requires exactly one selector")


@dataclass
class ReceiptLookupRequest:
    """RECEIPT_LOOKUP (``0x007E``)."""

    by: ReceiptLookupBy
    act_as: Optional[ActAs] = None

    def to_map(self) -> dict[str, Any]:
        m: dict[str, Any] = {"by": self.by.to_map()}
        if self.act_as is not None:
            m["act_as"] = self.act_as.to_map()
        return m

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> ReceiptLookupRequest:
        act_as = m.get("act_as")
        return cls(
            ReceiptLookupBy.from_map(m["by"]),
            None if act_as is None else ActAs.from_map(act_as),
        )


@dataclass(frozen=True)
class ReceiptLookupResponse:
    """RECEIPT_LOOKUP_RESP (``0x00FE``). ``found`` carries the operation's
    receipt; ``in_flight`` means the operation has not finished; ``not_found``
    means no operation is known by that selector."""

    state: Literal["found", "in_flight", "not_found"]
    receipt: Optional[Receipt] = None

    def __post_init__(self) -> None:
        if (self.state == "found") != (self.receipt is not None):
            raise ValueError("a receipt is present exactly when the lookup found one")

    def to_map(self) -> dict[str, Any]:
        if self.receipt is not None:
            return {"state": "found", "receipt": encode_receipt(self.receipt)}
        return {"state": self.state}

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> ReceiptLookupResponse:
        state = m["state"]
        if state == "found":
            return cls("found", decode_receipt(m["receipt"]))
        if state in ("in_flight", "not_found"):
            return cls(state)
        raise ValueError(f"unknown receipt lookup state {state!r}")


# ---------------------------------------------------------------------------
# Session registry — SESSION_CREATE / SESSION_LIST / SESSION_DELETE.
#
# A session is a conversation/run grouping within a space (soft grouping,
# never an isolation boundary). ``session_id`` is the client's opaque u64.
# Session response echoes carry the effective space as a 16-byte ``space_id``
# (CBOR byte string), surfaced as Python ``bytes`` like every other resolved
# id — distinct from the SPACE_* registry echoes, which are text strings.
# ---------------------------------------------------------------------------


@dataclass
class SessionView:
    """One session row in a :class:`SessionListResponse`. ``title`` is omitted
    from the map when None."""

    session_id: int  # u64
    created_at_unix_nanos: int
    last_active_unix_nanos: int
    memory_count: int
    title: Optional[str] = None

    def to_map(self) -> dict[str, Any]:
        m: dict[str, Any] = {
            "session_id": self.session_id,
            "created_at_unix_nanos": self.created_at_unix_nanos,
            "last_active_unix_nanos": self.last_active_unix_nanos,
        }
        if self.title is not None:
            m["title"] = self.title
        m["memory_count"] = self.memory_count
        return m

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> SessionView:
        return cls(
            _wire_uint(m["session_id"], "session_id", 64),
            _wire_uint(m["created_at_unix_nanos"], "created_at_unix_nanos", 64),
            _wire_uint(m["last_active_unix_nanos"], "last_active_unix_nanos", 64),
            _wire_uint(m["memory_count"], "memory_count", 32),
            _wire_optional(m.get("title"), "title", _wire_str),
        )


@dataclass
class SessionCreateRequest:
    """SESSION_CREATE (``0x0073``). Provision a session under the caller's
    effective space; idempotent. ``title`` is omitted from the map when None."""

    session_id: int  # u64
    title: Optional[str] = None
    act_as: Optional[ActAs] = None

    def to_map(self) -> dict[str, Any]:
        m: dict[str, Any] = {"session_id": self.session_id}
        if self.title is not None:
            m["title"] = self.title
        if self.act_as is not None:
            m["act_as"] = self.act_as.to_map()
        return m

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> SessionCreateRequest:
        act_as = m.get("act_as")
        return cls(
            _wire_uint(m["session_id"], "session_id", 64),
            _wire_optional(m.get("title"), "title", _wire_str),
            None if act_as is None else ActAs.from_map(act_as),
        )


@dataclass
class SessionCreateResponse:
    """SESSION_CREATE_RESP (``0x00F3``). ``space_id`` is the effective space's
    derived 16-byte storage id; ``created`` is False on an idempotent replay."""

    space_id: bytes  # 16-byte byte string (derived storage id)
    session_id: int  # u64
    created: bool
    created_at_unix_nanos: int
    last_active_unix_nanos: int
    memory_count: int

    def to_map(self) -> dict[str, Any]:
        return {
            "space_id": self.space_id,
            "session_id": self.session_id,
            "created": self.created,
            "created_at_unix_nanos": self.created_at_unix_nanos,
            "last_active_unix_nanos": self.last_active_unix_nanos,
            "memory_count": self.memory_count,
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> SessionCreateResponse:
        return cls(
            _wire_uuid(m["space_id"], "space_id"),
            _wire_uint(m["session_id"], "session_id", 64),
            _wire_bool(m["created"], "created"),
            _wire_uint(m["created_at_unix_nanos"], "created_at_unix_nanos", 64),
            _wire_uint(m["last_active_unix_nanos"], "last_active_unix_nanos", 64),
            _wire_uint(m["memory_count"], "memory_count", 32),
        )


SESSION_LIST_MAX_LIMIT = 1000
"""Largest ``limit`` one ``SESSION_LIST_REQ`` may ask for."""


@dataclass
class SessionListRequest:
    """SESSION_LIST (``0x0074``). One page of one space's sessions, most recently active first.

    ``limit`` is validated server-side to ``1..=SESSION_LIST_MAX_LIMIT``;
    ``cursor`` is empty on the first page, otherwise the prior ``next_cursor``.
    """

    limit: int
    cursor: bytes = b""
    act_as: Optional[ActAs] = None

    def to_map(self) -> dict[str, Any]:
        m: dict[str, Any] = {
            "limit": self.limit,
            "cursor": list(self.cursor),
        }
        if self.act_as is not None:
            m["act_as"] = self.act_as.to_map()
        return m

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> SessionListRequest:
        act_as = m.get("act_as")
        return cls(
            limit=_wire_uint(m["limit"], "limit", 32),
            cursor=_wire_bytes(m["cursor"], "cursor"),
            act_as=None if act_as is None else ActAs.from_map(_as_map(act_as)),
        )


@dataclass
class SessionListResponse:
    """SESSION_LIST_RESP (``0x00F4``). One page of sessions; ``space_id`` is
    the effective space's derived 16-byte storage id.

    A non-empty ``next_cursor`` means rows may follow; a page can hold fewer
    than ``limit`` rows, even none, and still carry one, so page until it is
    empty.
    """

    space_id: bytes  # 16-byte byte string (derived storage id)
    sessions: list[SessionView]
    next_cursor: bytes

    def to_map(self) -> dict[str, Any]:
        return {
            "space_id": self.space_id,
            "sessions": [s.to_map() for s in self.sessions],
            "next_cursor": list(self.next_cursor),
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> SessionListResponse:
        return cls(
            _wire_uuid(m["space_id"], "space_id"),
            [SessionView.from_map(s) for s in m["sessions"]],
            _wire_bytes(m["next_cursor"], "next_cursor"),
        )


@dataclass
class SessionGetRequest:
    session_id: int
    act_as: Optional[ActAs] = None

    def to_map(self) -> dict[str, Any]:
        m: dict[str, Any] = {}
        m["session_id"] = self.session_id
        if self.act_as is not None:
            m["act_as"] = self.act_as.to_map()
        return m

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> SessionGetRequest:
        _closed_map(m, "session_id", "act_as")
        act_as = m.get("act_as")
        return cls(
            session_id=_wire_uint(m["session_id"], "session_id"),
            act_as=None if act_as is None else ActAs.from_map(act_as),
        )


@dataclass
class SessionDeleteRequest:
    """SESSION_DELETE (``0x0075``). ``hard`` is always present on the wire
    (default False = soft, 7-day grace; True = immediate). The default session
    (``session_id = 0``) is non-deletable."""

    session_id: int  # u64
    hard: bool = False
    act_as: Optional[ActAs] = None

    def to_map(self) -> dict[str, Any]:
        m: dict[str, Any] = {
            "session_id": self.session_id,
            "hard": self.hard,
        }
        if self.act_as is not None:
            m["act_as"] = self.act_as.to_map()
        return m

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> SessionDeleteRequest:
        act_as = m.get("act_as")
        return cls(
            _wire_uint(m["session_id"], "session_id", 64),
            _wire_bool(m.get("hard", False), "hard"),
            None if act_as is None else ActAs.from_map(act_as),
        )


@dataclass
class SessionDeleteResponse:
    """SESSION_DELETE_RESP (``0x00F5``). ``existed`` is False when the session
    had no registry row. ``space_id`` is the effective space's derived 16-byte
    storage id."""

    space_id: bytes  # 16-byte byte string (derived storage id)
    session_id: int  # u64
    existed: bool
    memories_forgotten: int

    def to_map(self) -> dict[str, Any]:
        return {
            "space_id": self.space_id,
            "session_id": self.session_id,
            "existed": self.existed,
            "memories_forgotten": self.memories_forgotten,
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> SessionDeleteResponse:
        return cls(
            _wire_uuid(m["space_id"], "space_id"),
            _wire_uint(m["session_id"], "session_id", 64),
            _wire_bool(m["existed"], "existed"),
            _wire_uint(m["memories_forgotten"], "memories_forgotten", 64),
        )


@dataclass
class LlmCredentialView:
    """What a read reports about an installed credential.

    The full key is not returned, but ``fingerprint`` is the ``…`` plus the
    last four characters of the provider key verbatim. It is a small amount of
    key material, not an opaque identifier, and must be treated as sensitive.
    """

    #: The wire dialect: "openai" or "anthropic".
    kind: str
    #: The tenant's own label for this credential, shown back to them.
    provider: str
    #: The endpoint requests are sent to.
    base_url: str
    model: str
    fingerprint: str
    created_at_unix_nanos: int
    #: Always False: a credential belongs to a namespace and there is no
    #: narrower scope for a read to resolve from.
    inherited: bool = False

    def to_map(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "provider": self.provider,
            "base_url": self.base_url,
            "model": self.model,
            "fingerprint": self.fingerprint,
            "created_at_unix_nanos": self.created_at_unix_nanos,
            "inherited": self.inherited,
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> LlmCredentialView:
        return cls(
            _wire_str(m["kind"], "kind"),
            _wire_str(m["provider"], "provider"),
            _wire_str(m["base_url"], "base_url"),
            _wire_str(m["model"], "model"),
            _wire_str(m["fingerprint"], "fingerprint"),
            _wire_uint(m["created_at_unix_nanos"], "created_at_unix_nanos", 64),
            _wire_bool(m["inherited"], "inherited"),
        )


class VerifyOutcome:
    """How a registered credential fared against its provider.

    Every value is a *successful* verification: a key the provider rejects is
    an answer, not an error. A namespace with no credential is refused with
    :class:`~brain_db_sdk.errors.LlmCredentialMissing` instead.
    """

    OK = "ok"
    UNAUTHORIZED = "unauthorized"
    NOT_FOUND = "not_found"
    UNREACHABLE = "unreachable"
    REFUSED_BY_POLICY = "refused_by_policy"
    TLS_ERROR = "tls_error"
    TIMEOUT = "timeout"
    RATE_LIMITED = "rate_limited"


class EmbedCredentialProbeOutcome:
    """How an embedding credential fared during registration."""

    OK = "ok"
    NO_CREDENTIAL = "no_credential"
    UNAUTHORIZED = "unauthorized"
    MODEL_UNAVAILABLE = "model_unavailable"
    UNREACHABLE = "unreachable"


_VERIFY_OUTCOMES = tuple(value for name, value in vars(VerifyOutcome).items() if name.isupper())
_EMBED_PROBE_OUTCOMES = tuple(
    value for name, value in vars(EmbedCredentialProbeOutcome).items() if name.isupper()
)


@dataclass
class LlmCredentialPutRequest:
    """LLM_CREDENTIAL_PUT (``0x0076``). Register or replace this namespace's
    provider key, or update the model of the installed credential.

    Omit ``api_key`` to change only the model: ``kind``, ``provider`` and
    ``base_url`` must then match the installed credential after URL
    normalisation, and the stored key, fingerprint and creation time are kept.
    A keyless request with no installed credential, or naming a different
    dialect, label or URL, raises
    :class:`~brain_db_sdk.errors.LlmCredentialBaseUrlKeyRequired`.

    The only wire shape in the protocol that carries a plaintext provider key.
    The server refuses it unless the connection is TLS, mTLS or loopback, seals
    it on arrival bound to the namespace and provider, and never returns it.
    """

    #: The wire dialect this endpoint speaks: "openai" or "anthropic". It
    #: decides how the request is framed and how the key is presented, and
    #: nothing else.
    kind: str
    #: The tenant's own label for this credential, free text, shown back to
    #: them.
    provider: str
    #: Everything a request path is appended to, e.g.
    #: "https://acme-eu.openai.azure.example/openai/v1". A model-only update
    #: must name the installed endpoint.
    base_url: str
    model: str
    #: The provider key; ``None`` changes only the model and is omitted on the
    #: wire.
    api_key: Optional[str] = None
    act_as: Optional[ActAs] = None

    def __repr__(self) -> str:
        # Hand-written so a logged request cannot carry a live provider key.
        return (
            f"LlmCredentialPutRequest(kind={self.kind!r}, "
            f"provider={self.provider!r}, base_url={self.base_url!r}, "
            f"model={self.model!r}, "
            f"api_key={None if self.api_key is None else '[redacted]'!r})"
        )

    def to_map(self) -> dict[str, Any]:
        m: dict[str, Any] = {
            "kind": self.kind,
            "provider": self.provider,
            "base_url": self.base_url,
            "model": self.model,
        }
        if self.api_key is not None:
            m["api_key"] = self.api_key
        if self.act_as is not None:
            m["act_as"] = self.act_as.to_map()
        return m

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> LlmCredentialPutRequest:
        act_as = m.get("act_as")
        return cls(
            _wire_str(m["kind"], "kind"),
            _wire_str(m["provider"], "provider"),
            _wire_str(m["base_url"], "base_url"),
            _wire_str(m["model"], "model"),
            _wire_optional(m.get("api_key"), "api_key", _wire_str),
            None if act_as is None else ActAs.from_map(act_as),
        )


@dataclass
class LlmCredentialPutResponse:
    """LLM_CREDENTIAL_PUT_RESP (``0x00F6``). ``replaced`` distinguishes a first
    registration from a rotation."""

    #: The wire dialect used by the credential.
    kind: str
    #: The tenant's own label for this credential.
    provider: str
    #: The endpoint requests are sent to.
    base_url: str
    model: str
    fingerprint: str
    created_at_unix_nanos: int
    replaced: bool

    def to_map(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "provider": self.provider,
            "base_url": self.base_url,
            "model": self.model,
            "fingerprint": self.fingerprint,
            "created_at_unix_nanos": self.created_at_unix_nanos,
            "replaced": self.replaced,
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> LlmCredentialPutResponse:
        return cls(
            _wire_str(m["kind"], "kind"),
            _wire_str(m["provider"], "provider"),
            _wire_str(m["base_url"], "base_url"),
            _wire_str(m["model"], "model"),
            _wire_str(m["fingerprint"], "fingerprint"),
            _wire_uint(m["created_at_unix_nanos"], "created_at_unix_nanos", 64),
            _wire_bool(m["replaced"], "replaced"),
        )


@dataclass
class LlmCredentialGetRequest:
    """LLM_CREDENTIAL_GET (``0x0077``). What this namespace has installed."""

    act_as: Optional[ActAs] = None

    def to_map(self) -> dict[str, Any]:
        m: dict[str, Any] = {}
        if self.act_as is not None:
            m["act_as"] = self.act_as.to_map()
        return m

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> LlmCredentialGetRequest:
        act_as = m.get("act_as")
        return cls(
            None if act_as is None else ActAs.from_map(act_as),
        )


@dataclass
class LlmCredentialGetResponse:
    """LLM_CREDENTIAL_GET_RESP (``0x00F7``). ``credential`` is None until the
    namespace registers one -- the state every namespace starts in."""

    credential: Optional[LlmCredentialView] = None

    def to_map(self) -> dict[str, Any]:
        return {"credential": None if self.credential is None else self.credential.to_map()}

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> LlmCredentialGetResponse:
        c = m.get("credential")
        return cls(None if c is None else LlmCredentialView.from_map(c))


@dataclass
class LlmCredentialDeleteRequest:
    """LLM_CREDENTIAL_DELETE (``0x0078``). Revoke the authenticated namespace's key."""

    act_as: Optional[ActAs] = None

    def to_map(self) -> dict[str, Any]:
        m: dict[str, Any] = {}
        if self.act_as is not None:
            m["act_as"] = self.act_as.to_map()
        return m

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> LlmCredentialDeleteRequest:
        act_as = m.get("act_as")
        return cls(
            None if act_as is None else ActAs.from_map(act_as),
        )


@dataclass
class LlmCredentialDeleteResponse:
    """LLM_CREDENTIAL_DELETE_RESP (``0x00F8``). ``existed`` is False when the
    namespace had no key installed -- reported rather than always succeeding, because a
    caller revoking during an incident needs to tell "revoked" from "there was
    nothing there"."""

    existed: bool

    def to_map(self) -> dict[str, Any]:
        return {"existed": self.existed}

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> LlmCredentialDeleteResponse:
        return cls(_wire_bool(m["existed"], "existed"))


@dataclass
class LlmCredentialVerifyRequest:
    """LLM_CREDENTIAL_VERIFY (``0x0079``). Exercise the registered key against
    its provider with the cheapest call that proves it works.

    Exists because the alternative first signal of a bad key is thin recall,
    several derivation stages downstream, where nobody is looking.
    """

    act_as: Optional[ActAs] = None

    def to_map(self) -> dict[str, Any]:
        m: dict[str, Any] = {}
        if self.act_as is not None:
            m["act_as"] = self.act_as.to_map()
        return m

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> LlmCredentialVerifyRequest:
        act_as = m.get("act_as")
        return cls(
            None if act_as is None else ActAs.from_map(act_as),
        )


@dataclass
class LlmCredentialVerifyResponse:
    """LLM_CREDENTIAL_VERIFY_RESP (``0x00F9``). ``outcome`` is one of
    :class:`VerifyOutcome`; ``provider`` and ``model`` name the installed
    credential checked; ``detail`` is Brain's description of a failure from a
    fixed set, never the provider's words and never key material."""

    outcome: str
    provider: str
    model: str
    detail: Optional[str] = None

    def to_map(self) -> dict[str, Any]:
        m: dict[str, Any] = {
            "outcome": self.outcome,
            "provider": self.provider,
            "model": self.model,
        }
        if self.detail is not None:
            m["detail"] = self.detail
        return m

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> LlmCredentialVerifyResponse:
        return cls(
            _event_variant(m["outcome"], _VERIFY_OUTCOMES),
            _wire_str(m["provider"], "provider"),
            _wire_str(m["model"], "model"),
            _wire_optional(m.get("detail"), "detail", _wire_str),
        )


# ---------------------------------------------------------------------------
# Tenant embedding credentials — EMBED_CREDENTIAL_PUT / GET / DELETE.
#
# Every write Brain accepts and every semantic read it serves costs one
# embedding call, and under bring-your-own-key that call bills to the key
# registered here.
#
# A tenant brings a key, never a model. These shapes carry no model and no
# dimension field, and that is the contract rather than an omission: a shard's
# HNSW indexes hold vectors from exactly one embedding model, and a shard
# hosts many tenants. Two tenants on one shard embedding with different models
# would build index edges out of cross-model distances, degrading recall for
# every co-tenant and repairable only by a rebuild. So ``provider`` names an
# entry in the operator's registry, and the model, its width and its vector
# space come from that entry.
#
# The asymmetry is the contract: a plaintext key goes IN exactly once, on the
# put. Nothing that comes back out can reconstruct it.
# ---------------------------------------------------------------------------


@dataclass
class EmbedCredentialView:
    """What a read reports about an installed embedding credential.

    Carries no key material. ``fingerprint`` is a display-safe tail — enough
    to tell which key is installed, too little to narrow a search for the
    rest.

    ``model`` and ``vector_space`` are reported, never chosen: they come from
    the operator's registry entry that ``provider`` names. ``vector_space`` is
    reported precisely because it is the thing a tenant's key may not change.

    ``inherited`` is True when the answer came from the namespace base rather
    than the caller's own space, so a caller can tell an owned credential from
    an inherited one before deciding whether removing it affects other spaces.
    """

    provider: str
    model: str
    vector_space: str
    fingerprint: str
    created_at_unix_nanos: int
    inherited: bool

    def to_map(self) -> dict[str, Any]:
        return {
            "provider": self.provider,
            "model": self.model,
            "vector_space": self.vector_space,
            "fingerprint": self.fingerprint,
            "created_at_unix_nanos": self.created_at_unix_nanos,
            "inherited": self.inherited,
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> EmbedCredentialView:
        return cls(
            _wire_str(m["provider"], "provider"),
            _wire_str(m["model"], "model"),
            _wire_str(m["vector_space"], "vector_space"),
            _wire_str(m["fingerprint"], "fingerprint"),
            _wire_uint(m["created_at_unix_nanos"], "created_at_unix_nanos", 64),
            _wire_bool(m["inherited"], "inherited"),
        )


@dataclass
class EmbedCredentialPutRequest:
    """EMBED_CREDENTIAL_PUT (``0x007A``). Register or replace the
    authenticated namespace's embedding key.

    ``provider`` names an entry in the operator's embedding-provider registry.
    That entry fixes the endpoint, the model, the width and the vector space;
    this request chooses none of them. The key is sealed on arrival, bound to
    the namespace, the provider and the embedding purpose, and the plaintext
    is not retained.

    Refused when: the connection is not TLS, mTLS or loopback, because the key
    would otherwise cross the network in cleartext; ``provider`` names no
    configured registry entry, and the refusal lists the ones that exist;
    ``api_key`` is shorter than 8 characters, which would let a four-character
    fingerprint reveal most of it; ``api_key`` has leading or trailing
    whitespace, almost always a copy-paste artifact that would otherwise seal
    verbatim and fail upstream as an opaque 401; the provider rejects the key
    or cannot reach the model; or the vector space measured from that
    endpoint's rows is not the one this shard's index is bound to — including
    the case where it could not be measured at all, which is refused rather
    than assumed, because accepting it would cost every co-tenant on the shard
    an index rebuild.
    """

    #: An entry in the operator's embedding-provider registry.
    provider: str
    #: The provider key. Sealed on arrival and never returned.
    api_key: str
    act_as: Optional[ActAs] = None

    def __repr__(self) -> str:
        # Hand-written so a logged request cannot carry a live provider key.
        return f"EmbedCredentialPutRequest(provider={self.provider!r}, api_key='[redacted]')"

    def to_map(self) -> dict[str, Any]:
        m: dict[str, Any] = {
            "provider": self.provider,
            "api_key": self.api_key,
        }
        if self.act_as is not None:
            m["act_as"] = self.act_as.to_map()
        return m

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> EmbedCredentialPutRequest:
        act_as = m.get("act_as")
        return cls(
            _wire_str(m["provider"], "provider"),
            _wire_str(m["api_key"], "api_key"),
            None if act_as is None else ActAs.from_map(act_as),
        )


@dataclass
class EmbedCredentialPutResponse:
    """EMBED_CREDENTIAL_PUT_RESP (``0x00FA``).

    ``model`` and ``vector_space`` report what the registry entry fixed and
    what the key was accepted against — a tenant sees what their key will be
    billed for. ``replaced`` distinguishes a first registration from a
    rotation.

    ``probe`` is one of :class:`EmbedCredentialProbeOutcome` and says how the key fared
    against the provider at registration. Always ``OK``: registration measures
    the provider's vector space with the key, and a provider that could not be
    reached measures nothing, so the request is refused before a response
    exists. A tenant holding this response holds a key the provider has
    proven.
    """

    provider: str
    model: str
    vector_space: str
    fingerprint: str
    created_at_unix_nanos: int
    replaced: bool
    probe: str

    def to_map(self) -> dict[str, Any]:
        return {
            "provider": self.provider,
            "model": self.model,
            "vector_space": self.vector_space,
            "fingerprint": self.fingerprint,
            "created_at_unix_nanos": self.created_at_unix_nanos,
            "replaced": self.replaced,
            "probe": self.probe,
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> EmbedCredentialPutResponse:
        return cls(
            _wire_str(m["provider"], "provider"),
            _wire_str(m["model"], "model"),
            _wire_str(m["vector_space"], "vector_space"),
            _wire_str(m["fingerprint"], "fingerprint"),
            _wire_uint(m["created_at_unix_nanos"], "created_at_unix_nanos", 64),
            _wire_bool(m["replaced"], "replaced"),
            _event_variant(m["probe"], _EMBED_PROBE_OUTCOMES),
        )


@dataclass
class EmbedCredentialGetRequest:
    """EMBED_CREDENTIAL_GET (``0x007B``). The embedding credential the
    authenticated namespace resolves.

    The namespace is the one the caller's key is bound to, never anything in
    the body, so a key can only ever read its own tenant's credential.
    """

    act_as: Optional[ActAs] = None

    def to_map(self) -> dict[str, Any]:
        m: dict[str, Any] = {}
        if self.act_as is not None:
            m["act_as"] = self.act_as.to_map()
        return m

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> EmbedCredentialGetRequest:
        act_as = m.get("act_as")
        return cls(None if act_as is None else ActAs.from_map(act_as))


@dataclass
class EmbedCredentialGetResponse:
    """EMBED_CREDENTIAL_GET_RESP (``0x00FB``). ``credential`` is None when the
    namespace has registered no embedding key — the state every namespace
    starts in. Whether writes still land in that state is the operator's
    no-credential policy, not a property of this response."""

    credential: Optional[EmbedCredentialView] = None

    def to_map(self) -> dict[str, Any]:
        return {"credential": None if self.credential is None else self.credential.to_map()}

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> EmbedCredentialGetResponse:
        c = m.get("credential")
        return cls(None if c is None else EmbedCredentialView.from_map(c))


@dataclass
class EmbedCredentialDeleteRequest:
    """EMBED_CREDENTIAL_DELETE (``0x007C``). Revoke the authenticated
    namespace's embedding key.

    The namespace is the one the caller's key is bound to, so a key can only
    ever revoke its own tenant's credential.
    """

    act_as: Optional[ActAs] = None

    def to_map(self) -> dict[str, Any]:
        m: dict[str, Any] = {}
        if self.act_as is not None:
            m["act_as"] = self.act_as.to_map()
        return m

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> EmbedCredentialDeleteRequest:
        act_as = m.get("act_as")
        return cls(
            None if act_as is None else ActAs.from_map(act_as),
        )


@dataclass
class EmbedCredentialDeleteResponse:
    """EMBED_CREDENTIAL_DELETE_RESP (``0x00FC``). ``existed`` is False when the
    namespace had no embedding key installed — reported rather than always
    succeeding, because a caller revoking during an incident needs to tell
    "revoked" from "there was nothing there"."""

    existed: bool

    def to_map(self) -> dict[str, Any]:
        return {"existed": self.existed}

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> EmbedCredentialDeleteResponse:
        return cls(_wire_bool(m["existed"], "existed"))


ENTITY_TYPE_LIST_MAX_LIMIT = 1000
"""Largest ``limit`` one ``ENTITY_TYPE_LIST_REQ`` may ask for."""


@dataclass
class EntityTypeListRequest:
    """ENTITY_TYPE_LIST (``0x0139``). One page of the entity types the caller's scope resolves, by type name.

    ``limit`` is validated server-side to ``1..=ENTITY_TYPE_LIST_MAX_LIMIT``;
    ``cursor`` is empty on the first page, otherwise the prior ``next_cursor``.
    """

    limit: int
    cursor: bytes = b""
    act_as: Optional[ActAs] = None

    def to_map(self) -> dict[str, Any]:
        m: dict[str, Any] = {
            "limit": self.limit,
            "cursor": list(self.cursor),
        }
        if self.act_as is not None:
            m["act_as"] = self.act_as.to_map()
        return m

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> EntityTypeListRequest:
        act_as = m.get("act_as")
        return cls(
            limit=_wire_uint(m["limit"], "limit", 32),
            cursor=_wire_bytes(m["cursor"], "cursor"),
            act_as=None if act_as is None else ActAs.from_map(_as_map(act_as)),
        )


@dataclass
class EntityTypeListItem:
    """One entity type: the ``entity_type_id`` every other entity op takes,
    its ``<namespace>:<Name>`` qname, whether a schema document declared it
    (``False`` when the extractor coined it from a write), and when it was
    created."""

    entity_type_id: int
    type_qname: str
    declared: bool
    created_at_unix_nanos: int

    def to_map(self) -> dict[str, Any]:
        return {
            "entity_type_id": self.entity_type_id,
            "type_qname": self.type_qname,
            "declared": self.declared,
            "created_at_unix_nanos": self.created_at_unix_nanos,
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> EntityTypeListItem:
        return cls(
            _wire_uint(m["entity_type_id"], "entity_type_id", 32),
            _wire_str(m["type_qname"], "type_qname"),
            _wire_bool(m["declared"], "declared"),
            _wire_uint(m["created_at_unix_nanos"], "created_at_unix_nanos", 64),
        )


@dataclass
class EntityTypeListResponseFrame:
    """ENTITY_TYPE_LIST_RESP (``0x01B9``). One page of entity types as the
    caller's scope resolves them.

    A non-empty ``next_cursor`` means rows may follow; a page can hold fewer
    than ``limit`` rows, even none, and still carry one, so page until it is
    empty.
    """

    items: list[EntityTypeListItem]
    next_cursor: bytes

    def to_map(self) -> dict[str, Any]:
        return {
            "items": [i.to_map() for i in self.items],
            "next_cursor": list(self.next_cursor),
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> EntityTypeListResponseFrame:
        return cls(
            [EntityTypeListItem.from_map(i) for i in m["items"]],
            _wire_bytes(m["next_cursor"], "next_cursor"),
        )


@dataclass
class AdminListMergeProposalsRequest:
    """List pending merge proposals; zero limit requests the server default."""

    limit: int

    def to_map(self) -> dict[str, Any]:
        return {
            "limit": self.limit,
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> AdminListMergeProposalsRequest:
        return cls(
            _wire_uint(m["limit"], "limit", 32),
        )


@dataclass
class MergeProposalView:
    """A pending candidate pair; approval decides which entity survives."""

    proposal_id: bytes
    source_entity: bytes
    candidate_entity: bytes
    confidence: float
    tier_that_proposed: int
    status: int
    proposed_at_unix_nanos: int
    last_recheck_confidence: float
    last_recheck_unix_nanos: int
    resolved_at_unix_nanos: int

    def to_map(self) -> dict[str, Any]:
        return {
            "proposal_id": self.proposal_id,
            "source_entity": self.source_entity,
            "candidate_entity": self.candidate_entity,
            "confidence": round_f32(self.confidence),
            "tier_that_proposed": self.tier_that_proposed,
            "status": self.status,
            "proposed_at_unix_nanos": self.proposed_at_unix_nanos,
            "last_recheck_confidence": round_f32(self.last_recheck_confidence),
            "last_recheck_unix_nanos": self.last_recheck_unix_nanos,
            "resolved_at_unix_nanos": self.resolved_at_unix_nanos,
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> MergeProposalView:
        return cls(
            _wire_uuid(m["proposal_id"], "proposal_id"),
            _wire_uuid(m["source_entity"], "source_entity"),
            _wire_uuid(m["candidate_entity"], "candidate_entity"),
            _wire_float(m["confidence"], "confidence"),
            _wire_uint(m["tier_that_proposed"], "tier_that_proposed", 8),
            _wire_uint(m["status"], "status", 8),
            _wire_uint(m["proposed_at_unix_nanos"], "proposed_at_unix_nanos", 64),
            _wire_float(m["last_recheck_confidence"], "last_recheck_confidence"),
            _wire_uint(m["last_recheck_unix_nanos"], "last_recheck_unix_nanos", 64),
            _wire_uint(m["resolved_at_unix_nanos"], "resolved_at_unix_nanos", 64),
        )


@dataclass
class AdminListMergeProposalsResponse:
    """Pending merge proposals returned in one frame."""

    proposals: list[MergeProposalView]

    def to_map(self) -> dict[str, Any]:
        return {
            "proposals": [item.to_map() for item in self.proposals],
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> AdminListMergeProposalsResponse:
        return cls(
            [MergeProposalView.from_map(item) for item in m["proposals"]],
        )


@dataclass
class AdminApproveMergeRequest:
    """Approve a pending proposal."""

    proposal_id: bytes

    def to_map(self) -> dict[str, Any]:
        return {
            "proposal_id": self.proposal_id,
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> AdminApproveMergeRequest:
        return cls(
            _wire_uuid(m["proposal_id"], "proposal_id"),
        )


@dataclass
class AdminApproveMergeResponse:
    """The decided proposal and the merge audit row."""

    proposal_id: bytes
    audit_id: bytes

    def to_map(self) -> dict[str, Any]:
        return {
            "proposal_id": self.proposal_id,
            "audit_id": self.audit_id,
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> AdminApproveMergeResponse:
        return cls(
            _wire_uuid(m["proposal_id"], "proposal_id"),
            _wire_uuid(m["audit_id"], "audit_id"),
        )


@dataclass
class AdminRejectMergeRequest:
    """Reject a pending proposal."""

    proposal_id: bytes

    def to_map(self) -> dict[str, Any]:
        return {
            "proposal_id": self.proposal_id,
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> AdminRejectMergeRequest:
        return cls(
            _wire_uuid(m["proposal_id"], "proposal_id"),
        )


@dataclass
class AdminRejectMergeResponse:
    """The rejected proposal; its entities remain untouched."""

    proposal_id: bytes

    def to_map(self) -> dict[str, Any]:
        return {
            "proposal_id": self.proposal_id,
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> AdminRejectMergeResponse:
        return cls(
            _wire_uuid(m["proposal_id"], "proposal_id"),
        )


@dataclass
class AdminListPendingContradictionsRequest:
    """List open Fact-vs-Fact contradictions; zero limit requests the server default."""

    limit: int

    def to_map(self) -> dict[str, Any]:
        return {
            "limit": self.limit,
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> AdminListPendingContradictionsRequest:
        return cls(
            _wire_uint(m["limit"], "limit", 32),
        )


@dataclass
class ContradictionAuditView:
    """Conflicting Facts for one subject and predicate; outcome zero means Pending."""

    audit_id: bytes
    subject_id: bytes
    predicate_id: int
    contradicting_statement_ids: list[bytes]
    detected_at_unix_nanos: int
    outcome: int

    def to_map(self) -> dict[str, Any]:
        return {
            "audit_id": self.audit_id,
            "subject_id": self.subject_id,
            "predicate_id": self.predicate_id,
            "contradicting_statement_ids": self.contradicting_statement_ids,
            "detected_at_unix_nanos": self.detected_at_unix_nanos,
            "outcome": self.outcome,
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> ContradictionAuditView:
        return cls(
            _wire_uuid(m["audit_id"], "audit_id"),
            _wire_uuid(m["subject_id"], "subject_id"),
            _wire_uint(m["predicate_id"], "predicate_id", 32),
            _wire_list(m["contradicting_statement_ids"], "contradicting_statement_ids", _wire_uuid),
            _wire_uint(m["detected_at_unix_nanos"], "detected_at_unix_nanos", 64),
            _wire_uint(m["outcome"], "outcome", 8),
        )


@dataclass
class AdminListPendingContradictionsResponse:
    """Pending contradictions returned in one frame."""

    contradictions: list[ContradictionAuditView]

    def to_map(self) -> dict[str, Any]:
        return {
            "contradictions": [item.to_map() for item in self.contradictions],
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> AdminListPendingContradictionsResponse:
        return cls(
            [ContradictionAuditView.from_map(item) for item in m["contradictions"]],
        )


# Native event operators and diagnostic projections.

T = TypeVar("T")
_TextVariant = TypeVar("_TextVariant", bound=str)
_FilterId = TypeVar("_FilterId", bytes, int)

_polarity_values: tuple[Polarity, ...] = get_args(Polarity)
_modality_values: tuple[Modality, ...] = get_args(Modality)


def _event_variant(value: object, allowed: tuple[_TextVariant, ...]) -> _TextVariant:
    for variant in allowed:
        if value == variant:
            return variant
    raise ValueError(f"unknown variant: {value!r}")


def _event_text(value: object) -> str:
    if not isinstance(value, str):
        raise TypeError("expected a CBOR text string")
    return value


def _event_bytes(value: object) -> bytes:
    if not isinstance(value, bytes):
        raise TypeError("expected a CBOR byte string")
    return value


def _event_array(value: object) -> list[Any]:
    if not isinstance(value, list):
        raise TypeError("expected a CBOR array")
    return value


def _event_tagged(value: object) -> tuple[str, Any]:
    ((tag, entry),) = _as_map(value).items()
    return tag, entry


def _event_filters(values: list[_FilterId]) -> list[_FilterId]:
    distinct = dict.fromkeys(values)
    if len(distinct) > 32:
        raise ValueError("an event operand accepts at most 32 distinct filters per kind")
    return list(distinct)


def _event_witnesses(witnesses: list[EventWitness]) -> list[EventWitness]:
    if len(witnesses) > 8:
        raise ValueError("an event witness list accepts at most 8 entries")
    return witnesses


def _decode_event_scalar(raw: object) -> StatementValue:
    variant, value = _event_tagged(raw)
    if variant == "Text":
        return StatementValue(variant, _event_text(value))
    if variant == "Integer" and type(value) is int and -(1 << 63) <= value < (1 << 63):
        return StatementValue(variant, value)
    if variant == "Float" and type(value) in (float, int):
        return StatementValue(variant, float(value))
    if variant == "Bool":
        return StatementValue(variant, _wire_bool(value))
    if variant == "UnixNanos":
        return StatementValue(variant, _wire_uint(value, variant))
    if variant == "Blob":
        return StatementValue(
            variant, [_wire_uint(byte, variant, 8) for byte in _event_array(value)]
        )
    raise ValueError("invalid event scalar")


def _encode_event_scalar(value: StatementValue) -> dict[str, Any]:
    fields = _decode_event_scalar(value.to_cbor_value()).to_cbor_value()
    if value.variant == "Float":
        fields["Float"] = mark_f64(fields["Float"])
    return fields


class _EventOperatorListOptional(TypedDict, total=False):
    cursor: bytes
    page_size: int


class _EventOperatorList(_EventOperatorListOptional):
    op: Literal["list"]
    operand: EventOperand
    projection: EventProjection


class _EventOperatorCountDistinct(TypedDict):
    op: Literal["count_distinct"]
    operand: EventOperand
    projection: EventProjection


class _EventOperatorIntersectOptional(TypedDict, total=False):
    cursor: bytes
    page_size: int


class _EventOperatorIntersect(_EventOperatorIntersectOptional):
    op: Literal["intersect"]
    operands: list[EventOperand]
    projection: EventProjection


class _EventOperatorTimeWindowOptional(TypedDict, total=False):
    cursor: bytes
    page_size: int


class _EventOperatorTimeWindow(_EventOperatorTimeWindowOptional):
    op: Literal["time_window"]
    operand: EventOperand
    projection: EventProjection
    interval: EventInterval


EventOperator = (
    _EventOperatorList
    | _EventOperatorCountDistinct
    | _EventOperatorIntersect
    | _EventOperatorTimeWindow
)


def _decode_event_operator(value: object) -> EventOperator:
    m = _as_map(value)
    variant = m["op"]
    if variant == "list":
        _closed_map(m, "op", "operand", "projection", "cursor", "page_size")
        result = _EventOperatorList(
            op="list",
            operand=EventOperand.from_map(_as_map(m["operand"])),
            projection=_decode_event_projection(m["projection"]),
        )
        if "cursor" in m:
            result["cursor"] = _event_bytes(m["cursor"])
        if m.get("page_size") is not None:
            result["page_size"] = _wire_uint(m["page_size"], "u32", 32)
        return result
    if variant == "count_distinct":
        _closed_map(m, "op", "operand", "projection")
        return _EventOperatorCountDistinct(
            op="count_distinct",
            operand=EventOperand.from_map(_as_map(m["operand"])),
            projection=_decode_event_projection(m["projection"]),
        )
    if variant == "intersect":
        _closed_map(m, "op", "operands", "projection", "cursor", "page_size")
        result = _EventOperatorIntersect(
            op="intersect",
            operands=[
                EventOperand.from_map(_as_map(entry)) for entry in _event_array(m["operands"])
            ],
            projection=_decode_event_projection(m["projection"]),
        )
        if "cursor" in m:
            result["cursor"] = _event_bytes(m["cursor"])
        if m.get("page_size") is not None:
            result["page_size"] = _wire_uint(m["page_size"], "u32", 32)
        return result
    if variant == "time_window":
        _closed_map(m, "op", "operand", "projection", "interval", "cursor", "page_size")
        result = _EventOperatorTimeWindow(
            op="time_window",
            operand=EventOperand.from_map(_as_map(m["operand"])),
            projection=_decode_event_projection(m["projection"]),
            interval=EventInterval.from_map(_as_map(m["interval"])),
        )
        if "cursor" in m:
            result["cursor"] = _event_bytes(m["cursor"])
        if m.get("page_size") is not None:
            result["page_size"] = _wire_uint(m["page_size"], "u32", 32)
        return result
    raise ValueError("unknown EventOperator variant")


def _encode_event_operator(value: EventOperator) -> dict[str, Any]:
    if value["op"] == "list":
        return {
            "op": "list",
            "operand": value["operand"].to_map(),
            "projection": _encode_event_projection(value["projection"]),
            **({"cursor": _event_bytes(value["cursor"])} if "cursor" in value else {}),
            **({"page_size": value["page_size"]} if "page_size" in value else {}),
        }
    if value["op"] == "count_distinct":
        return {
            "op": "count_distinct",
            "operand": value["operand"].to_map(),
            "projection": _encode_event_projection(value["projection"]),
        }
    if value["op"] == "intersect":
        return {
            "op": "intersect",
            "operands": [entry.to_map() for entry in value["operands"]],
            "projection": _encode_event_projection(value["projection"]),
            **({"cursor": _event_bytes(value["cursor"])} if "cursor" in value else {}),
            **({"page_size": value["page_size"]} if "page_size" in value else {}),
        }
    if value["op"] == "time_window":
        return {
            "op": "time_window",
            "operand": value["operand"].to_map(),
            "projection": _encode_event_projection(value["projection"]),
            "interval": value["interval"].to_map(),
            **({"cursor": _event_bytes(value["cursor"])} if "cursor" in value else {}),
            **({"page_size": value["page_size"]} if "page_size" in value else {}),
        }
    raise ValueError("unknown EventOperator variant")


class _EventProjectionEventId(TypedDict):
    kind: Literal["event_id"]


class _EventProjectionValueOptional(TypedDict, total=False):
    schema_type: int


class _EventProjectionValue(_EventProjectionValueOptional):
    kind: Literal["value"]


EventProjection = _EventProjectionEventId | _EventProjectionValue


def _decode_event_projection(value: object) -> EventProjection:
    m = _as_map(value)
    variant = m["kind"]
    if variant == "event_id":
        _closed_map(m, "kind")
        return _EventProjectionEventId(
            kind="event_id",
        )
    if variant == "value":
        _closed_map(m, "kind", "schema_type")
        result = _EventProjectionValue(
            kind="value",
        )
        if m.get("schema_type") is not None:
            result["schema_type"] = _wire_uint(m["schema_type"], "EntityTypeId", 32)
        return result
    raise ValueError("unknown EventProjection variant")


def _encode_event_projection(value: EventProjection) -> dict[str, Any]:
    if value["kind"] == "event_id":
        return {
            "kind": "event_id",
        }
    if value["kind"] == "value":
        return {
            "kind": "value",
            **({"schema_type": value["schema_type"]} if "schema_type" in value else {}),
        }
    raise ValueError("unknown EventProjection variant")


class _EventResultCompletePageOptional(TypedDict, total=False):
    next_cursor: bytes


class _EventResultCompletePage(_EventResultCompletePageOptional):
    status: Literal["complete_page"]
    values: list[EventPageValue]


class _EventResultCompleteCount(TypedDict):
    status: Literal["complete_count"]
    total: int
    witnesses: list[EventWitness]
    more_witnesses: bool


class _EventResultIncomplete(TypedDict):
    status: Literal["incomplete"]
    reason: EventIncompleteReason


EventResult = _EventResultCompletePage | _EventResultCompleteCount | _EventResultIncomplete


def _decode_event_result(value: object) -> EventResult:
    m = _as_map(value)
    variant = m["status"]
    if variant == "complete_page":
        _closed_map(m, "status", "values", "next_cursor")
        result = _EventResultCompletePage(
            status="complete_page",
            values=[EventPageValue.from_map(_as_map(entry)) for entry in _event_array(m["values"])],
        )
        if "next_cursor" in m:
            result["next_cursor"] = _event_bytes(m["next_cursor"])
        return result
    if variant == "complete_count":
        _closed_map(m, "status", "total", "witnesses", "more_witnesses")
        return _EventResultCompleteCount(
            status="complete_count",
            total=_wire_uint(m["total"], "u64", 64),
            witnesses=_event_witnesses(
                [EventWitness.from_map(_as_map(entry)) for entry in _event_array(m["witnesses"])]
            ),
            more_witnesses=_wire_bool(m["more_witnesses"]),
        )
    if variant == "incomplete":
        _closed_map(m, "status", "reason")
        return _EventResultIncomplete(
            status="incomplete",
            reason=_decode_event_incomplete_reason(m["reason"]),
        )
    raise ValueError("unknown EventResult variant")


def _encode_event_result(value: EventResult) -> dict[str, Any]:
    if value["status"] == "complete_page":
        return {
            "status": "complete_page",
            "values": [entry.to_map() for entry in value["values"]],
            **(
                {"next_cursor": _event_bytes(value["next_cursor"])}
                if "next_cursor" in value
                else {}
            ),
        }
    if value["status"] == "complete_count":
        return {
            "status": "complete_count",
            "total": value["total"],
            "witnesses": [entry.to_map() for entry in value["witnesses"]],
            "more_witnesses": value["more_witnesses"],
        }
    if value["status"] == "incomplete":
        return {
            "status": "incomplete",
            "reason": value["reason"],
        }
    raise ValueError("unknown EventResult variant")


EventIncompleteReason = Literal[
    "work_budget_exhausted", "deadline_exceeded", "page_budget_exhausted"
]


def _decode_event_incomplete_reason(value: object) -> EventIncompleteReason:
    return _event_variant(
        value, ("work_budget_exhausted", "deadline_exceeded", "page_budget_exhausted")
    )


MAX_CHECKED_ROWS = 10
MAX_CHECKED_SOURCES = 10

CheckedStop = Literal[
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


class _CheckedClaimValue(TypedDict):
    kind: Literal["claim"]
    value: ClaimValue


class _CheckedBooleanValue(TypedDict):
    kind: Literal["boolean"]
    value: bool


class _CheckedStatementValue(TypedDict):
    kind: Literal["statement"]
    value: StatementObject


CheckedValue = _CheckedClaimValue | _CheckedBooleanValue | _CheckedStatementValue


def _decode_checked_value(value: object) -> CheckedValue:
    m = _as_map(value)
    _closed_map(m, "kind", "value")
    kind = m["kind"]
    if kind == "claim":
        return _CheckedClaimValue(kind="claim", value=_decode_claim_value(m["value"]))
    if kind == "boolean":
        return _CheckedBooleanValue(kind="boolean", value=_wire_bool(m["value"], "value"))
    if kind == "statement":
        return _CheckedStatementValue(
            kind="statement", value=StatementObject.from_cbor_value(_as_map(m["value"]))
        )
    raise ValueError("unknown CheckedValue variant")


def _encode_checked_value(value: CheckedValue) -> dict[str, Any]:
    _closed_map(_as_map(value), "kind", "value")
    if value["kind"] == "claim":
        return {"kind": "claim", "value": value["value"].to_map()}
    if value["kind"] == "boolean":
        return {"kind": "boolean", "value": _wire_bool(value["value"], "value")}
    if value["kind"] == "statement":
        return {"kind": "statement", "value": value["value"].to_cbor_value()}
    raise ValueError("unknown CheckedValue variant")


def _checked_sources(value: object) -> list[int]:
    return [
        _wire_uint(source, "source", 128)
        for source in _capped_array(value, MAX_CHECKED_SOURCES, "checked sources")
    ]


@dataclass
class CheckedRow:
    """One checked value and its full-width citing memory IDs."""

    value: CheckedValue
    sources: list[int]

    def to_map(self) -> dict[str, Any]:
        return {
            "value": _encode_checked_value(self.value),
            "sources": _checked_sources(self.sources),
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> CheckedRow:
        _closed_map(m, "value", "sources")
        return cls(_decode_checked_value(m["value"]), _checked_sources(m["sources"]))


class _CheckedAnswerValue(TypedDict):
    status: Literal["value"]
    row: CheckedRow


class _CheckedAnswerList(TypedDict):
    status: Literal["list"]
    rows: list[CheckedRow]


class _CheckedAnswerCount(TypedDict):
    status: Literal["count"]
    count: int
    sources: list[int]


class _CheckedAnswerAbsent(TypedDict):
    status: Literal["absent"]


class _CheckedAnswerAmbiguous(TypedDict):
    status: Literal["ambiguous"]


class _CheckedAnswerIncomplete(TypedDict):
    status: Literal["incomplete"]
    reason: CheckedStop


CheckedAnswer = (
    _CheckedAnswerValue
    | _CheckedAnswerList
    | _CheckedAnswerCount
    | _CheckedAnswerAbsent
    | _CheckedAnswerAmbiguous
    | _CheckedAnswerIncomplete
)


def _check_checked_rows(rows: list[CheckedRow]) -> None:
    _check_cap(rows, MAX_CHECKED_ROWS, "checked rows")
    if not rows:
        raise ValueError("a checked list must carry at least one row")
    if len({source for row in rows for source in row.sources}) > MAX_CHECKED_SOURCES:
        raise ValueError("a checked list cites too many distinct sources")


def _decode_checked_answer(value: object) -> CheckedAnswer:
    m = _as_map(value)
    status = m["status"]
    if status == "value":
        _closed_map(m, "status", "row")
        return _CheckedAnswerValue(status="value", row=CheckedRow.from_map(_as_map(m["row"])))
    if status == "list":
        _closed_map(m, "status", "rows")
        rows = [
            CheckedRow.from_map(_as_map(row))
            for row in _capped_array(m["rows"], MAX_CHECKED_ROWS, "checked rows")
        ]
        _check_checked_rows(rows)
        return _CheckedAnswerList(status="list", rows=rows)
    if status == "count":
        _closed_map(m, "status", "count", "sources")
        return _CheckedAnswerCount(
            status="count",
            count=_wire_uint(m["count"], "count"),
            sources=_checked_sources(m["sources"]),
        )
    if status == "absent":
        _closed_map(m, "status")
        return _CheckedAnswerAbsent(status="absent")
    if status == "ambiguous":
        _closed_map(m, "status")
        return _CheckedAnswerAmbiguous(status="ambiguous")
    if status == "incomplete":
        _closed_map(m, "status", "reason")
        return _CheckedAnswerIncomplete(
            status="incomplete", reason=_event_variant(m["reason"], get_args(CheckedStop))
        )
    raise ValueError("unknown CheckedAnswer variant")


def _encode_checked_answer(value: CheckedAnswer) -> dict[str, Any]:
    if value["status"] == "value":
        return {"status": "value", "row": value["row"].to_map()}
    if value["status"] == "list":
        _check_checked_rows(value["rows"])
        return {"status": "list", "rows": [row.to_map() for row in value["rows"]]}
    if value["status"] == "count":
        return {
            "status": "count",
            "count": _wire_uint(value["count"], "count"),
            "sources": _checked_sources(value["sources"]),
        }
    if value["status"] in ("absent", "ambiguous"):
        return {"status": value["status"]}
    if value["status"] == "incomplete":
        return {
            "status": "incomplete",
            "reason": _event_variant(value["reason"], get_args(CheckedStop)),
        }
    raise ValueError("unknown CheckedAnswer variant")


def _require_checked_final(is_final: bool, event_result: Optional[EventResult]) -> None:
    if not is_final or event_result is not None:
        raise ValueError("a checked answer belongs on a final non-event recall frame")


class _EventValueEventId(TypedDict):
    kind: Literal["event_id"]
    event_id: bytes


class _EventValueEntity(TypedDict):
    kind: Literal["entity"]
    entity_id: bytes


class _EventValueScalar(TypedDict):
    kind: Literal["scalar"]
    value: StatementValue


EventValue = _EventValueEventId | _EventValueEntity | _EventValueScalar


def _decode_event_value(value: object) -> EventValue:
    m = _as_map(value)
    variant = m["kind"]
    if variant == "event_id":
        _closed_map(m, "kind", "event_id")
        return _EventValueEventId(
            kind="event_id",
            event_id=_wire_uuid(m["event_id"], "[u8; 16]"),
        )
    if variant == "entity":
        _closed_map(m, "kind", "entity_id")
        return _EventValueEntity(
            kind="entity",
            entity_id=_wire_uuid(m["entity_id"], "EventEntityIdWire"),
        )
    if variant == "scalar":
        _closed_map(m, "kind", "value")
        return _EventValueScalar(
            kind="scalar",
            value=_decode_event_scalar(m["value"]),
        )
    raise ValueError("unknown EventValue variant")


def _encode_event_value(value: EventValue) -> dict[str, Any]:
    if value["kind"] == "event_id":
        return {
            "kind": "event_id",
            "event_id": _wire_uuid(value["event_id"], "[u8; 16]"),
        }
    if value["kind"] == "entity":
        return {
            "kind": "entity",
            "entity_id": _wire_uuid(value["entity_id"], "EventEntityIdWire"),
        }
    if value["kind"] == "scalar":
        return {
            "kind": "scalar",
            "value": _encode_event_scalar(value["value"]),
        }
    raise ValueError("unknown EventValue variant")


class _RecallTraceSlotSubjectOptional(TypedDict, total=False):
    direction: int


class _RecallTraceSlotSubject(_RecallTraceSlotSubjectOptional):
    kind: Literal["subject"]
    operand: int
    resolution: RecallTraceSlotResolution[bytes]


class _RecallTraceSlotRelation(TypedDict):
    kind: Literal["relation"]
    resolution: RecallTraceSlotResolution[int]


class _RecallTraceSlotAnswerType(TypedDict):
    kind: Literal["answer_type"]
    resolution: RecallTraceSlotResolution[int]


class _RecallTraceSlotTime(TypedDict):
    kind: Literal["time"]
    resolution: RecallTraceSlotResolution[TraceTimeBounds]


class _RecallTraceSlotShape(TypedDict):
    kind: Literal["shape"]
    resolution: RecallTraceSlotResolution[int]


RecallTraceSlot = (
    _RecallTraceSlotSubject
    | _RecallTraceSlotRelation
    | _RecallTraceSlotAnswerType
    | _RecallTraceSlotTime
    | _RecallTraceSlotShape
)


def _decode_recall_trace_slot(value: object) -> RecallTraceSlot:
    m = _as_map(value)
    variant = m["kind"]
    if variant == "subject":
        result = _RecallTraceSlotSubject(
            kind="subject",
            operand=_wire_uint(m["operand"], "u32", 32),
            resolution=_decode_recall_trace_slot_resolution(
                m["resolution"], lambda entry: _wire_uuid(entry, "RecallTraceSlotEntity")
            ),
        )
        if m.get("direction") is not None:
            result["direction"] = _wire_enum(m["direction"], EdgeDirectionWire)
        return result
    if variant == "relation":
        return _RecallTraceSlotRelation(
            kind="relation",
            resolution=_decode_recall_trace_slot_resolution(
                m["resolution"], lambda entry: _wire_uint(entry, "u32", 32)
            ),
        )
    if variant == "answer_type":
        return _RecallTraceSlotAnswerType(
            kind="answer_type",
            resolution=_decode_recall_trace_slot_resolution(
                m["resolution"], lambda entry: _wire_uint(entry, "u32", 32)
            ),
        )
    if variant == "time":
        return _RecallTraceSlotTime(
            kind="time",
            resolution=_decode_recall_trace_slot_resolution(
                m["resolution"], lambda entry: TraceTimeBounds.from_map(_as_map(entry))
            ),
        )
    if variant == "shape":
        return _RecallTraceSlotShape(
            kind="shape",
            resolution=_decode_recall_trace_slot_resolution(
                m["resolution"], lambda entry: _wire_enum(entry, WantWire)
            ),
        )
    raise ValueError("unknown RecallTraceSlot variant")


def _encode_recall_trace_slot(value: RecallTraceSlot) -> dict[str, Any]:
    if value["kind"] == "subject":
        return {
            "kind": "subject",
            "operand": value["operand"],
            **({"direction": value["direction"]} if "direction" in value else {}),
            "resolution": _encode_recall_trace_slot_resolution(
                value["resolution"], lambda entry: _wire_uuid(entry, "RecallTraceSlotEntity")
            ),
        }
    if value["kind"] == "relation":
        return {
            "kind": "relation",
            "resolution": _encode_recall_trace_slot_resolution(
                value["resolution"], lambda entry: entry
            ),
        }
    if value["kind"] == "answer_type":
        return {
            "kind": "answer_type",
            "resolution": _encode_recall_trace_slot_resolution(
                value["resolution"], lambda entry: entry
            ),
        }
    if value["kind"] == "time":
        return {
            "kind": "time",
            "resolution": _encode_recall_trace_slot_resolution(
                value["resolution"], lambda entry: entry.to_map()
            ),
        }
    if value["kind"] == "shape":
        return {
            "kind": "shape",
            "resolution": _encode_recall_trace_slot_resolution(
                value["resolution"], lambda entry: entry
            ),
        }
    raise ValueError("unknown RecallTraceSlot variant")


@dataclass(frozen=True)
class UnknownTraceSlot:
    status: Literal["unknown"] = field(init=False, default="unknown")


@dataclass(frozen=True)
class AmbiguousTraceSlot:
    matches: int
    status: Literal["ambiguous"] = field(init=False, default="ambiguous")


@dataclass(frozen=True)
class ResolvedTraceSlot(Generic[T]):
    value: T
    status: Literal["resolved"] = field(init=False, default="resolved")


RecallTraceSlotResolution = Union[UnknownTraceSlot, AmbiguousTraceSlot, ResolvedTraceSlot[T]]


def _decode_recall_trace_slot_resolution(
    value: object, decode: Callable[[object], T]
) -> RecallTraceSlotResolution[T]:
    m = _as_map(value)
    variant = m["status"]
    if variant == "unknown":
        return UnknownTraceSlot()
    if variant == "ambiguous":
        return AmbiguousTraceSlot(_wire_uint(m["matches"], "matches"))
    if variant == "resolved":
        return ResolvedTraceSlot(decode(m["value"]))
    raise ValueError("unknown RecallTraceSlotResolution variant")


def _encode_recall_trace_slot_resolution(
    value: RecallTraceSlotResolution[T], encode: Callable[[T], object]
) -> dict[str, Any]:
    if isinstance(value, ResolvedTraceSlot):
        return {"status": value.status, "value": encode(value.value)}
    if isinstance(value, AmbiguousTraceSlot):
        return {"status": value.status, "matches": value.matches}
    return {"status": value.status}


RecallTraceClauseOccurrence = Literal["required", "optional", "excluded"]


def _decode_recall_trace_clause_occurrence(value: object) -> RecallTraceClauseOccurrence:
    return _event_variant(value, ("required", "optional", "excluded"))


class _RecallTraceClauseKindTerm(TypedDict):
    kind: Literal["term"]


class _RecallTraceClauseKindPhrase(TypedDict):
    kind: Literal["phrase"]
    slop: int


class _RecallTraceClauseKindFilter(TypedDict):
    kind: Literal["filter"]


RecallTraceClauseKind = (
    _RecallTraceClauseKindTerm | _RecallTraceClauseKindPhrase | _RecallTraceClauseKindFilter
)


def _decode_recall_trace_clause_kind(value: object) -> RecallTraceClauseKind:
    m = _as_map(value)
    variant = m["kind"]
    if variant == "term":
        return _RecallTraceClauseKindTerm(
            kind="term",
        )
    if variant == "phrase":
        return _RecallTraceClauseKindPhrase(
            kind="phrase",
            slop=_wire_uint(m["slop"], "u32", 32),
        )
    if variant == "filter":
        return _RecallTraceClauseKindFilter(
            kind="filter",
        )
    raise ValueError("unknown RecallTraceClauseKind variant")


def _encode_recall_trace_clause_kind(value: RecallTraceClauseKind) -> dict[str, Any]:
    if value["kind"] == "term":
        return {
            "kind": "term",
        }
    if value["kind"] == "phrase":
        return {
            "kind": "phrase",
            "slop": value["slop"],
        }
    if value["kind"] == "filter":
        return {
            "kind": "filter",
        }
    raise ValueError("unknown RecallTraceClauseKind variant")


RecallTraceLane = Literal[
    "semantic",
    "memory_lexical",
    "statement_lexical",
    "statement_vector",
    "hype",
    "statement_subject",
    "reverse_index",
    "typed_graph",
    "occurrence_walk",
    "coverage",
    "hydration",
]


def _decode_recall_trace_lane(value: object) -> RecallTraceLane:
    return _event_variant(
        value,
        (
            "semantic",
            "memory_lexical",
            "statement_lexical",
            "statement_vector",
            "hype",
            "statement_subject",
            "reverse_index",
            "typed_graph",
            "occurrence_walk",
            "coverage",
            "hydration",
        ),
    )


RecallTraceWork = Literal[
    "candidates",
    "posting_visits",
    "evidence_lookups",
    "decoded_citations",
    "edge_visits",
    "windows",
    "tokens",
]


def _decode_recall_trace_work(value: object) -> RecallTraceWork:
    return _event_variant(
        value,
        (
            "candidates",
            "posting_visits",
            "evidence_lookups",
            "decoded_citations",
            "edge_visits",
            "windows",
            "tokens",
        ),
    )


RecallTraceStatementBucket = Literal[
    "facts", "occurrence_and_relationship_documents", "generated_questions"
]


def _decode_recall_trace_statement_bucket(value: object) -> RecallTraceStatementBucket:
    return _event_variant(
        value, ("facts", "occurrence_and_relationship_documents", "generated_questions")
    )


RecallTraceLexicalFallback = Literal[
    "no_reader",
    "search_failed",
    "query_rejected",
    "search_timed_out",
    "unproven_frontier",
    "records_frontier_unavailable",
    "wrong_generation",
    "ahead_of_records",
    "regressed",
    "malformed_hits",
    "inconsistent_covered_hit",
    "shortlist_limit",
    "missing_covered_match",
]


def _decode_recall_trace_lexical_fallback(value: object) -> RecallTraceLexicalFallback:
    return _event_variant(
        value,
        (
            "no_reader",
            "search_failed",
            "query_rejected",
            "search_timed_out",
            "unproven_frontier",
            "records_frontier_unavailable",
            "wrong_generation",
            "ahead_of_records",
            "regressed",
            "malformed_hits",
            "inconsistent_covered_hit",
            "shortlist_limit",
            "missing_covered_match",
        ),
    )


RecallTraceStop = Literal[
    "work_limit",
    "candidate_limit",
    "evidence_limit",
    "window_limit",
    "token_limit",
    "deadline",
    "cancelled",
]


def _decode_recall_trace_stop(value: object) -> RecallTraceStop:
    return _event_variant(
        value,
        (
            "work_limit",
            "candidate_limit",
            "evidence_limit",
            "window_limit",
            "token_limit",
            "deadline",
            "cancelled",
        ),
    )


class _TraceEvidenceMemory(TypedDict):
    memory: int


class _TraceEvidenceFact(TypedDict):
    fact: bytes


class _TraceEvidenceEvent(TypedDict):
    event: bytes


class _TraceEvidenceEpisode(TypedDict):
    episode: bytes


TraceEvidenceId = (
    _TraceEvidenceMemory | _TraceEvidenceFact | _TraceEvidenceEvent | _TraceEvidenceEpisode
)


def _decode_trace_evidence_id(value: object) -> TraceEvidenceId:
    tag, entry = _event_tagged(value)
    if tag == "memory":
        return {"memory": _wire_uint(entry, "memory", 128)}
    if tag == "fact":
        return {"fact": _wire_uuid(entry, "fact")}
    if tag == "event":
        return {"event": _wire_uuid(entry, "event")}
    if tag == "episode":
        return {"episode": _wire_uuid(entry, "episode")}
    raise ValueError("unknown evidence ID variant")


def _encode_trace_evidence_id(value: TraceEvidenceId) -> TraceEvidenceId:
    return value


TraceDocumentKind = Literal["occurrence", "relationship", "generated_question"]


def _decode_trace_document_kind(value: object) -> TraceDocumentKind:
    return _event_variant(value, ("occurrence", "relationship", "generated_question"))


RecallTraceRefusal = Literal[
    "unresolved_slot",
    "subject_mismatch",
    "relation_mismatch",
    "missing_evidence",
    "not_visible",
    "not_live",
    "outside_time",
    "duplicate",
    "work_limit",
    "deadline",
]


def _decode_recall_trace_refusal(value: object) -> RecallTraceRefusal:
    return _event_variant(
        value,
        (
            "unresolved_slot",
            "subject_mismatch",
            "relation_mismatch",
            "missing_evidence",
            "not_visible",
            "not_live",
            "outside_time",
            "duplicate",
            "work_limit",
            "deadline",
        ),
    )


class _RecallTraceAdmissionAdmitted(TypedDict):
    status: Literal["admitted"]


class _RecallTraceAdmissionRefused(TypedDict):
    status: Literal["refused"]
    reason: RecallTraceRefusal


RecallTraceAdmission = _RecallTraceAdmissionAdmitted | _RecallTraceAdmissionRefused


def _decode_recall_trace_admission(value: object) -> RecallTraceAdmission:
    m = _as_map(value)
    variant = m["status"]
    if variant == "admitted":
        return _RecallTraceAdmissionAdmitted(
            status="admitted",
        )
    if variant == "refused":
        return _RecallTraceAdmissionRefused(
            status="refused",
            reason=_decode_recall_trace_refusal(m["reason"]),
        )
    raise ValueError("unknown RecallTraceAdmission variant")


def _encode_recall_trace_admission(value: RecallTraceAdmission) -> dict[str, Any]:
    if value["status"] == "admitted":
        return {
            "status": "admitted",
        }
    if value["status"] == "refused":
        return {
            "status": "refused",
            "reason": value["reason"],
        }
    raise ValueError("unknown RecallTraceAdmission variant")


RecallTraceCoverageDecision = Literal[
    "adds_evidence",
    "fills_remaining_slot",
    "repeated_window",
    "no_new_evidence",
    "outside_limit",
    "unrenderable",
]


def _decode_recall_trace_coverage_decision(value: object) -> RecallTraceCoverageDecision:
    return _event_variant(
        value,
        (
            "adds_evidence",
            "fills_remaining_slot",
            "repeated_window",
            "no_new_evidence",
            "outside_limit",
            "unrenderable",
        ),
    )


RecallTraceHydrationOutcome = Literal[
    "returned", "trimmed_for_budget", "duplicate", "not_visible", "not_live", "missing", "deadline"
]


def _decode_recall_trace_hydration_outcome(value: object) -> RecallTraceHydrationOutcome:
    return _event_variant(
        value,
        (
            "returned",
            "trimmed_for_budget",
            "duplicate",
            "not_visible",
            "not_live",
            "missing",
            "deadline",
        ),
    )


InspectOccurrenceKind = Literal["occurrence", "state", "preference", "plan", "attribute"]


def _decode_inspect_occurrence_kind(value: object) -> InspectOccurrenceKind:
    return _event_variant(value, ("occurrence", "state", "preference", "plan", "attribute"))


InspectOccurrenceRole = Literal[
    "actor",
    "participant",
    "experiencer",
    "recipient",
    "patient",
    "theme",
    "origin",
    "destination",
    "beneficiary",
    "instrument",
    "place",
    "occasion",
    "reporter",
]


def _decode_inspect_occurrence_role(value: object) -> InspectOccurrenceRole:
    return _event_variant(
        value,
        (
            "actor",
            "participant",
            "experiencer",
            "recipient",
            "patient",
            "theme",
            "origin",
            "destination",
            "beneficiary",
            "instrument",
            "place",
            "occasion",
            "reporter",
        ),
    )


InspectProjection = Literal[
    "occurrences", "relationships", "posting_membership", "reader_parity", "neighbours", "receipt"
]


def _decode_inspect_projection(value: object) -> InspectProjection:
    return _event_variant(
        value,
        (
            "occurrences",
            "relationships",
            "posting_membership",
            "reader_parity",
            "neighbours",
            "receipt",
        ),
    )


InspectSieveReason = Literal[
    "not_visible",
    "not_live",
    "missing_citation",
    "unresolved",
    "pending",
    "unavailable",
    "work_limit",
    "row_limit",
    "byte_limit",
    "witness_limit",
]


def _decode_inspect_sieve_reason(value: object) -> InspectSieveReason:
    return _event_variant(
        value,
        (
            "not_visible",
            "not_live",
            "missing_citation",
            "unresolved",
            "pending",
            "unavailable",
            "work_limit",
            "row_limit",
            "byte_limit",
            "witness_limit",
        ),
    )


TracePostingField = Literal[
    "body",
    "keyword",
    "memory_kind",
    "speaker",
    "session",
    "record_time",
    "event_time",
    "entity",
    "subject",
    "predicate",
    "object",
    "role",
    "question",
]


def _decode_trace_posting_field(value: object) -> TracePostingField:
    return _event_variant(
        value,
        (
            "body",
            "keyword",
            "memory_kind",
            "speaker",
            "session",
            "record_time",
            "event_time",
            "entity",
            "subject",
            "predicate",
            "object",
            "role",
            "question",
        ),
    )


TraceReadBackend = Literal["records", "native_postings", "tantivy"]


def _decode_trace_read_backend(value: object) -> TraceReadBackend:
    return _event_variant(value, ("records", "native_postings", "tantivy"))


class _InspectPostingKeyTerm(TypedDict):
    kind: Literal["term"]
    field: TracePostingField
    label: str


class _InspectPostingKeySpeaker(TypedDict):
    kind: Literal["speaker"]


class _InspectPostingKeyEntity(TypedDict):
    kind: Literal["entity"]
    field: TracePostingField
    entity_id: bytes


class _InspectPostingKeyPredicate(TypedDict):
    kind: Literal["predicate"]
    predicate_id: int


class _InspectPostingKeyRole(TypedDict):
    kind: Literal["role"]
    role: InspectOccurrenceRole
    entity_id: bytes


InspectPostingKey = (
    _InspectPostingKeyTerm
    | _InspectPostingKeySpeaker
    | _InspectPostingKeyEntity
    | _InspectPostingKeyPredicate
    | _InspectPostingKeyRole
)


def _decode_inspect_posting_key(value: object) -> InspectPostingKey:
    m = _as_map(value)
    variant = m["kind"]
    if variant == "term":
        return _InspectPostingKeyTerm(
            kind="term",
            field=_decode_trace_posting_field(m["field"]),
            label=_event_text(m["label"]),
        )
    if variant == "speaker":
        return _InspectPostingKeySpeaker(
            kind="speaker",
        )
    if variant == "entity":
        return _InspectPostingKeyEntity(
            kind="entity",
            field=_decode_trace_posting_field(m["field"]),
            entity_id=_wire_uuid(m["entity_id"], "[u8; 16]"),
        )
    if variant == "predicate":
        return _InspectPostingKeyPredicate(
            kind="predicate",
            predicate_id=_wire_uint(m["predicate_id"], "u32", 32),
        )
    if variant == "role":
        return _InspectPostingKeyRole(
            kind="role",
            role=_decode_inspect_occurrence_role(m["role"]),
            entity_id=_wire_uuid(m["entity_id"], "[u8; 16]"),
        )
    raise ValueError("unknown InspectPostingKey variant")


def _encode_inspect_posting_key(value: InspectPostingKey) -> dict[str, Any]:
    if value["kind"] == "term":
        return {
            "kind": "term",
            "field": value["field"],
            "label": value["label"],
        }
    if value["kind"] == "speaker":
        return {
            "kind": "speaker",
        }
    if value["kind"] == "entity":
        return {
            "kind": "entity",
            "field": value["field"],
            "entity_id": _wire_uuid(value["entity_id"], "[u8; 16]"),
        }
    if value["kind"] == "predicate":
        return {
            "kind": "predicate",
            "predicate_id": value["predicate_id"],
        }
    if value["kind"] == "role":
        return {
            "kind": "role",
            "role": value["role"],
            "entity_id": _wire_uuid(value["entity_id"], "[u8; 16]"),
        }
    raise ValueError("unknown InspectPostingKey variant")


InspectReaderState = Literal["visible", "pending", "stale", "missing", "unavailable"]


def _decode_inspect_reader_state(value: object) -> InspectReaderState:
    return _event_variant(value, ("visible", "pending", "stale", "missing", "unavailable"))


InspectReaderIndex = Literal[
    "memory_text", "statement_text", "occurrences", "facts", "relationships"
]


def _decode_inspect_reader_index(value: object) -> InspectReaderIndex:
    return _event_variant(
        value, ("memory_text", "statement_text", "occurrences", "facts", "relationships")
    )


InspectNeighbourDirection = Literal["previous", "next"]


def _decode_inspect_neighbour_direction(value: object) -> InspectNeighbourDirection:
    return _event_variant(value, ("previous", "next"))


ExtractionAttemptStatus = Literal["pending", "no_model_output", "failed", "incomplete", "complete"]


def _decode_extraction_attempt_status(value: object) -> ExtractionAttemptStatus:
    return _event_variant(value, ("pending", "no_model_output", "failed", "incomplete", "complete"))


ExtractionStage = Literal["parse", "resolve", "normalize", "dedup", "apply"]


def _decode_extraction_stage(value: object) -> ExtractionStage:
    return _event_variant(value, ("parse", "resolve", "normalize", "dedup", "apply"))


ExtractionDropReason = Literal[
    "invalid_shape",
    "invalid_role",
    "invalid_quote",
    "quote_absent",
    "invalid_precision",
    "invalid_question",
    "unknown_entity",
    "ambiguous_entity",
    "unknown_predicate",
    "invalid_value",
    "duplicate",
    "not_live",
    "refused",
]


def _decode_extraction_drop_reason(value: object) -> ExtractionDropReason:
    return _event_variant(
        value,
        (
            "invalid_shape",
            "invalid_role",
            "invalid_quote",
            "quote_absent",
            "invalid_precision",
            "invalid_question",
            "unknown_entity",
            "ambiguous_entity",
            "unknown_predicate",
            "invalid_value",
            "duplicate",
            "not_live",
            "refused",
        ),
    )


class _ExtractionCandidateDispositionApplied(TypedDict):
    status: Literal["applied"]


class _ExtractionCandidateDispositionDropped(TypedDict):
    status: Literal["dropped"]
    stage: ExtractionStage
    reason: ExtractionDropReason


ExtractionCandidateDisposition = (
    _ExtractionCandidateDispositionApplied | _ExtractionCandidateDispositionDropped
)


def _decode_extraction_candidate_disposition(value: object) -> ExtractionCandidateDisposition:
    m = _as_map(value)
    variant = m["status"]
    if variant == "applied":
        return _ExtractionCandidateDispositionApplied(
            status="applied",
        )
    if variant == "dropped":
        return _ExtractionCandidateDispositionDropped(
            status="dropped",
            stage=_decode_extraction_stage(m["stage"]),
            reason=_decode_extraction_drop_reason(m["reason"]),
        )
    raise ValueError("unknown ExtractionCandidateDisposition variant")


def _encode_extraction_candidate_disposition(
    value: ExtractionCandidateDisposition,
) -> dict[str, Any]:
    if value["status"] == "applied":
        return {
            "status": "applied",
        }
    if value["status"] == "dropped":
        return {
            "status": "dropped",
            "stage": value["stage"],
            "reason": value["reason"],
        }
    raise ValueError("unknown ExtractionCandidateDisposition variant")


@dataclass
class EventOperand:
    entity_ids: list[bytes]
    predicate_ids: list[int]

    def __post_init__(self) -> None:
        self.entity_ids = _event_filters(self.entity_ids)
        self.predicate_ids = _event_filters(self.predicate_ids)

    def to_map(self) -> dict[str, Any]:
        return {
            "entity_ids": [_wire_uuid(entry, "EventEntityIdWire") for entry in self.entity_ids],
            "predicate_ids": self.predicate_ids,
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> EventOperand:
        _closed_map(m, "entity_ids", "predicate_ids")
        return cls(
            entity_ids=[
                _wire_uuid(entry, "EventEntityIdWire")
                for entry in _event_array(m.get("entity_ids", []))
            ],
            predicate_ids=[
                _wire_uint(entry, "PredicateId", 32)
                for entry in _event_array(m.get("predicate_ids", []))
            ],
        )


@dataclass
class EventPageValue:
    value: EventValue
    witnesses: list[EventWitness]

    def __post_init__(self) -> None:
        if not self.witnesses:
            raise ValueError("an event page value requires a witness")
        _event_witnesses(self.witnesses)

    def to_map(self) -> dict[str, Any]:
        return {
            "value": _encode_event_value(self.value),
            "witnesses": [entry.to_map() for entry in self.witnesses],
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> EventPageValue:
        _closed_map(m, "value", "witnesses")
        return cls(
            value=_decode_event_value(m["value"]),
            witnesses=_event_witnesses(
                [EventWitness.from_map(_as_map(entry)) for entry in _event_array(m["witnesses"])]
            ),
        )


@dataclass
class EventWitness:
    memory_id: int  # packed u128 memory id
    span: TraceSpan

    def to_map(self) -> dict[str, Any]:
        return {
            "memory_id": _wire_uint(self.memory_id, "memory_id", 128),
            "span": self.span.to_map(),
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> EventWitness:
        _closed_map(m, "memory_id", "span")
        return cls(
            memory_id=_wire_uint(m["memory_id"], "memory_id", 128),
            span=TraceSpan.from_map(_as_map(m["span"])),
        )


@dataclass
class TraceSection(Generic[T]):
    observed: int
    rows: list[T]
    truncated: bool

    def to_map(self, encode: Callable[[T], object]) -> dict[str, Any]:
        return {
            "observed": self.observed,
            "rows": [encode(entry) for entry in self.rows],
            "truncated": self.truncated,
        }

    @classmethod
    def from_map(cls, m: dict[str, Any], decode: Callable[[object], T]) -> TraceSection[T]:
        return cls(
            observed=_wire_uint(m["observed"], "u64", 64),
            rows=[decode(entry) for entry in _event_array(m["rows"])],
            truncated=_wire_bool(m["truncated"]),
        )


@dataclass
class TraceSpan:
    start: int
    end: int

    def __post_init__(self) -> None:
        if self.start >= self.end:
            raise ValueError("interval start must precede its end")

    def to_map(self) -> dict[str, Any]:
        return {
            "start": self.start,
            "end": self.end,
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> TraceSpan:
        _closed_map(m, "start", "end")
        return cls(
            start=_wire_uint(m["start"], "u32", 32),
            end=_wire_uint(m["end"], "u32", 32),
        )


@dataclass
class TraceCitation:
    memory_id: int
    span: TraceSpan

    def to_map(self) -> dict[str, Any]:
        return {
            "memory_id": self.memory_id,
            "span": self.span.to_map(),
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> TraceCitation:
        return cls(
            memory_id=_wire_uint(m["memory_id"], "u128", 128),
            span=TraceSpan.from_map(_as_map(m["span"])),
        )


@dataclass
class RecallTraceIdentity:
    build_id: str
    query_id: bytes
    namespace_id: bytes
    space_id: bytes
    generation_id: bytes
    records_frontier: int
    overlay: RecallTraceOverlay | None = None

    def to_map(self) -> dict[str, Any]:
        return {
            "build_id": self.build_id,
            "query_id": _wire_uuid(self.query_id, "ServerRequestId"),
            "namespace_id": _wire_uuid(self.namespace_id, "[u8; 16]"),
            "space_id": _wire_uuid(self.space_id, "[u8; 16]"),
            "generation_id": _wire_uuid(self.generation_id, "[u8; 16]"),
            "records_frontier": self.records_frontier,
            **_present_fields(overlay=None if self.overlay is None else self.overlay.to_map()),
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> RecallTraceIdentity:
        return cls(
            build_id=_event_text(m["build_id"]),
            query_id=_wire_uuid(m["query_id"], "ServerRequestId"),
            namespace_id=_wire_uuid(m["namespace_id"], "namespace_id"),
            space_id=_wire_uuid(m["space_id"], "space_id"),
            generation_id=_wire_uuid(m["generation_id"], "generation_id"),
            records_frontier=_wire_uint(m["records_frontier"], "u64", 64),
            overlay=None
            if m.get("overlay") is None
            else RecallTraceOverlay.from_map(_as_map(m["overlay"])),
        )


@dataclass
class RecallTraceOverlay:
    transaction_id: bytes
    frontier: int

    def to_map(self) -> dict[str, Any]:
        return {
            "transaction_id": _wire_uuid(self.transaction_id, "[u8; 16]"),
            "frontier": self.frontier,
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> RecallTraceOverlay:
        return cls(
            transaction_id=_wire_uuid(m["transaction_id"], "transaction_id"),
            frontier=_wire_uint(m["frontier"], "u64", 64),
        )


@dataclass
class MultihopRecallTrace:
    identity: RecallTraceIdentity
    slots: TraceSection[RecallTraceSlot] | None = None
    clauses: TraceSection[RecallTraceClause] | None = None
    lanes: TraceSection[RecallTraceLaneBudget] | None = None
    dispositions: TraceSection[RecallTraceDisposition] | None = None
    ranks: TraceSection[RecallTraceRanks] | None = None
    coverage: TraceSection[RecallTraceCoverageRow] | None = None
    hydration: TraceSection[RecallTraceHydration] | None = None

    def to_map(self) -> dict[str, Any]:
        return {
            "identity": self.identity.to_map(),
            **_present_fields(
                slots=None if self.slots is None else self.slots.to_map(_encode_recall_trace_slot)
            ),
            **_present_fields(
                clauses=None
                if self.clauses is None
                else self.clauses.to_map(lambda entry: entry.to_map())
            ),
            **_present_fields(
                lanes=None
                if self.lanes is None
                else self.lanes.to_map(lambda entry: entry.to_map())
            ),
            **_present_fields(
                dispositions=None
                if self.dispositions is None
                else self.dispositions.to_map(lambda entry: entry.to_map())
            ),
            **_present_fields(
                ranks=None
                if self.ranks is None
                else self.ranks.to_map(lambda entry: entry.to_map())
            ),
            **_present_fields(
                coverage=None
                if self.coverage is None
                else self.coverage.to_map(lambda entry: entry.to_map())
            ),
            **_present_fields(
                hydration=None
                if self.hydration is None
                else self.hydration.to_map(lambda entry: entry.to_map())
            ),
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> MultihopRecallTrace:
        return cls(
            identity=RecallTraceIdentity.from_map(_as_map(m["identity"])),
            slots=None
            if m.get("slots") is None
            else TraceSection.from_map(_as_map(m["slots"]), _decode_recall_trace_slot),
            clauses=None
            if m.get("clauses") is None
            else TraceSection.from_map(
                _as_map(m["clauses"]), lambda entry: RecallTraceClause.from_map(_as_map(entry))
            ),
            lanes=None
            if m.get("lanes") is None
            else TraceSection.from_map(
                _as_map(m["lanes"]), lambda entry: RecallTraceLaneBudget.from_map(_as_map(entry))
            ),
            dispositions=None
            if m.get("dispositions") is None
            else TraceSection.from_map(
                _as_map(m["dispositions"]),
                lambda entry: RecallTraceDisposition.from_map(_as_map(entry)),
            ),
            ranks=None
            if m.get("ranks") is None
            else TraceSection.from_map(
                _as_map(m["ranks"]), lambda entry: RecallTraceRanks.from_map(_as_map(entry))
            ),
            coverage=None
            if m.get("coverage") is None
            else TraceSection.from_map(
                _as_map(m["coverage"]),
                lambda entry: RecallTraceCoverageRow.from_map(_as_map(entry)),
            ),
            hydration=None
            if m.get("hydration") is None
            else TraceSection.from_map(
                _as_map(m["hydration"]), lambda entry: RecallTraceHydration.from_map(_as_map(entry))
            ),
        )


@dataclass
class TraceTimeBounds:
    from_unix_nanos: int | None = None
    until_unix_nanos: int | None = None

    def to_map(self) -> dict[str, Any]:
        return {
            **_present_fields(
                from_unix_nanos=None if self.from_unix_nanos is None else self.from_unix_nanos
            ),
            **_present_fields(
                until_unix_nanos=None if self.until_unix_nanos is None else self.until_unix_nanos
            ),
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> TraceTimeBounds:
        return cls(
            from_unix_nanos=None
            if m.get("from_unix_nanos") is None
            else _wire_uint(m["from_unix_nanos"], "u64", 64),
            until_unix_nanos=None
            if m.get("until_unix_nanos") is None
            else _wire_uint(m["until_unix_nanos"], "u64", 64),
        )


@dataclass
class RecallTraceClause:
    lane: RecallTraceLane
    field: TracePostingField
    occurrence: RecallTraceClauseOccurrence
    kind: RecallTraceClauseKind
    label: str | None = None

    def to_map(self) -> dict[str, Any]:
        return {
            "lane": self.lane,
            "field": self.field,
            "occurrence": self.occurrence,
            "kind": _encode_recall_trace_clause_kind(self.kind),
            **_present_fields(label=None if self.label is None else self.label),
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> RecallTraceClause:
        return cls(
            lane=_decode_recall_trace_lane(m["lane"]),
            field=_decode_trace_posting_field(m["field"]),
            occurrence=_decode_recall_trace_clause_occurrence(m["occurrence"]),
            kind=_decode_recall_trace_clause_kind(m["kind"]),
            label=None if m.get("label") is None else _event_text(m["label"]),
        )


@dataclass
class RecallTraceLaneBudget:
    lane: RecallTraceLane
    work: RecallTraceWork
    ceiling: int
    consumed: int
    statement_bucket: RecallTraceStatementBucket | None = None
    backend: TraceReadBackend | None = None
    lexical_fallback: RecallTraceLexicalFallback | None = None
    first_stop: RecallTraceStop | None = None

    def to_map(self) -> dict[str, Any]:
        return {
            "lane": self.lane,
            **_present_fields(
                statement_bucket=None if self.statement_bucket is None else self.statement_bucket
            ),
            **_present_fields(backend=None if self.backend is None else self.backend),
            **_present_fields(
                lexical_fallback=None if self.lexical_fallback is None else self.lexical_fallback
            ),
            "work": self.work,
            "ceiling": self.ceiling,
            "consumed": self.consumed,
            **_present_fields(first_stop=None if self.first_stop is None else self.first_stop),
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> RecallTraceLaneBudget:
        return cls(
            lane=_decode_recall_trace_lane(m["lane"]),
            statement_bucket=None
            if m.get("statement_bucket") is None
            else _decode_recall_trace_statement_bucket(m["statement_bucket"]),
            backend=None if m.get("backend") is None else _decode_trace_read_backend(m["backend"]),
            lexical_fallback=None
            if m.get("lexical_fallback") is None
            else _decode_recall_trace_lexical_fallback(m["lexical_fallback"]),
            work=_decode_recall_trace_work(m["work"]),
            ceiling=_wire_uint(m["ceiling"], "u64", 64),
            consumed=_wire_uint(m["consumed"], "u64", 64),
            first_stop=None
            if m.get("first_stop") is None
            else _decode_recall_trace_stop(m["first_stop"]),
        )


@dataclass
class RecallTraceDisposition:
    lane: RecallTraceLane
    admission: RecallTraceAdmission
    count: int
    source_memory_id: int | None = None
    document_id: bytes | None = None
    document_kind: TraceDocumentKind | None = None
    evidence: TraceEvidenceId | None = None

    def to_map(self) -> dict[str, Any]:
        return {
            "lane": self.lane,
            "admission": _encode_recall_trace_admission(self.admission),
            "count": self.count,
            **_present_fields(
                source_memory_id=None if self.source_memory_id is None else self.source_memory_id
            ),
            **_present_fields(
                document_id=None
                if self.document_id is None
                else _wire_uuid(self.document_id, "[u8; 16]")
            ),
            **_present_fields(
                document_kind=None if self.document_kind is None else self.document_kind
            ),
            **_present_fields(
                evidence=None if self.evidence is None else _encode_trace_evidence_id(self.evidence)
            ),
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> RecallTraceDisposition:
        return cls(
            lane=_decode_recall_trace_lane(m["lane"]),
            admission=_decode_recall_trace_admission(m["admission"]),
            count=_wire_uint(m["count"], "u64", 64),
            source_memory_id=None
            if m.get("source_memory_id") is None
            else _wire_uint(m["source_memory_id"], "u128", 128),
            document_id=_wire_optional(m.get("document_id"), "document_id", _wire_uuid),
            document_kind=None
            if m.get("document_kind") is None
            else _decode_trace_document_kind(m["document_kind"]),
            evidence=None
            if m.get("evidence") is None
            else _decode_trace_evidence_id(m["evidence"]),
        )


@dataclass
class RecallTraceRanks:
    memory_id: int
    backend: TraceReadBackend | None = None
    lane: RecallTraceLane | None = None
    raw_rank: int | None = None
    fused_rank: int | None = None
    weighted_rank: int | None = None

    def to_map(self) -> dict[str, Any]:
        return {
            "memory_id": self.memory_id,
            **_present_fields(backend=None if self.backend is None else self.backend),
            **_present_fields(lane=None if self.lane is None else self.lane),
            **_present_fields(raw_rank=None if self.raw_rank is None else self.raw_rank),
            **_present_fields(fused_rank=None if self.fused_rank is None else self.fused_rank),
            **_present_fields(
                weighted_rank=None if self.weighted_rank is None else self.weighted_rank
            ),
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> RecallTraceRanks:
        return cls(
            memory_id=_wire_uint(m["memory_id"], "u128", 128),
            backend=None if m.get("backend") is None else _decode_trace_read_backend(m["backend"]),
            lane=None if m.get("lane") is None else _decode_recall_trace_lane(m["lane"]),
            raw_rank=None if m.get("raw_rank") is None else _wire_uint(m["raw_rank"], "u32", 32),
            fused_rank=None
            if m.get("fused_rank") is None
            else _wire_uint(m["fused_rank"], "u32", 32),
            weighted_rank=None
            if m.get("weighted_rank") is None
            else _wire_uint(m["weighted_rank"], "u32", 32),
        )


@dataclass
class RecallTraceCoverageRow:
    memory_id: int
    window_anchor_id: int
    decision: RecallTraceCoverageDecision
    new_evidence: TraceSection[TraceEvidenceId] | None = None

    def to_map(self) -> dict[str, Any]:
        return {
            "memory_id": self.memory_id,
            "window_anchor_id": self.window_anchor_id,
            "decision": self.decision,
            **_present_fields(
                new_evidence=None
                if self.new_evidence is None
                else self.new_evidence.to_map(_encode_trace_evidence_id)
            ),
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> RecallTraceCoverageRow:
        return cls(
            memory_id=_wire_uint(m["memory_id"], "u128", 128),
            window_anchor_id=_wire_uint(m["window_anchor_id"], "u128", 128),
            decision=_decode_recall_trace_coverage_decision(m["decision"]),
            new_evidence=None
            if m.get("new_evidence") is None
            else TraceSection.from_map(_as_map(m["new_evidence"]), _decode_trace_evidence_id),
        )


@dataclass
class RecallTraceHydration:
    window_anchor_id: int
    outcome: RecallTraceHydrationOutcome
    tokens_used: int
    witnesses: TraceSection[TraceCitation] | None = None

    def to_map(self) -> dict[str, Any]:
        return {
            "window_anchor_id": self.window_anchor_id,
            "outcome": self.outcome,
            "tokens_used": self.tokens_used,
            **_present_fields(
                witnesses=None
                if self.witnesses is None
                else self.witnesses.to_map(lambda entry: entry.to_map())
            ),
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> RecallTraceHydration:
        return cls(
            window_anchor_id=_wire_uint(m["window_anchor_id"], "u128", 128),
            outcome=_decode_recall_trace_hydration_outcome(m["outcome"]),
            tokens_used=_wire_uint(m["tokens_used"], "u64", 64),
            witnesses=None
            if m.get("witnesses") is None
            else TraceSection.from_map(
                _as_map(m["witnesses"]), lambda entry: TraceCitation.from_map(_as_map(entry))
            ),
        )


@dataclass
class MemoryInspectDiagnostics:
    occurrences: TraceSection[InspectOccurrence] | None = None
    relationships: TraceSection[InspectRelationshipDocument] | None = None
    sieve: TraceSection[InspectSieve] | None = None
    posting_membership: TraceSection[InspectPostingMembership] | None = None
    reader_parity: TraceSection[InspectReaderParity] | None = None
    neighbours: TraceSection[InspectNeighbour] | None = None
    #: Recent live timings for the inspected memory's source revision.
    derivation_timing: InspectDerivationTiming | None = None

    def to_map(self) -> dict[str, Any]:
        return {
            **_present_fields(
                occurrences=None
                if self.occurrences is None
                else self.occurrences.to_map(lambda entry: entry.to_map())
            ),
            **_present_fields(
                relationships=None
                if self.relationships is None
                else self.relationships.to_map(lambda entry: entry.to_map())
            ),
            **_present_fields(
                sieve=None
                if self.sieve is None
                else self.sieve.to_map(lambda entry: entry.to_map())
            ),
            **_present_fields(
                posting_membership=None
                if self.posting_membership is None
                else self.posting_membership.to_map(lambda entry: entry.to_map())
            ),
            **_present_fields(
                reader_parity=None
                if self.reader_parity is None
                else self.reader_parity.to_map(lambda entry: entry.to_map())
            ),
            **_present_fields(
                neighbours=None
                if self.neighbours is None
                else self.neighbours.to_map(lambda entry: entry.to_map())
            ),
            **_present_fields(
                derivation_timing=None
                if self.derivation_timing is None
                else self.derivation_timing.to_map()
            ),
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> MemoryInspectDiagnostics:
        return cls(
            occurrences=None
            if m.get("occurrences") is None
            else TraceSection.from_map(
                _as_map(m["occurrences"]), lambda entry: InspectOccurrence.from_map(_as_map(entry))
            ),
            relationships=None
            if m.get("relationships") is None
            else TraceSection.from_map(
                _as_map(m["relationships"]),
                lambda entry: InspectRelationshipDocument.from_map(_as_map(entry)),
            ),
            sieve=None
            if m.get("sieve") is None
            else TraceSection.from_map(
                _as_map(m["sieve"]), lambda entry: InspectSieve.from_map(_as_map(entry))
            ),
            posting_membership=None
            if m.get("posting_membership") is None
            else TraceSection.from_map(
                _as_map(m["posting_membership"]),
                lambda entry: InspectPostingMembership.from_map(_as_map(entry)),
            ),
            reader_parity=None
            if m.get("reader_parity") is None
            else TraceSection.from_map(
                _as_map(m["reader_parity"]),
                lambda entry: InspectReaderParity.from_map(_as_map(entry)),
            ),
            neighbours=None
            if m.get("neighbours") is None
            else TraceSection.from_map(
                _as_map(m["neighbours"]), lambda entry: InspectNeighbour.from_map(_as_map(entry))
            ),
            derivation_timing=None
            if m.get("derivation_timing") is None
            else InspectDerivationTiming.from_map(_as_map(m["derivation_timing"])),
        )


#: A write-time derivation stage whose latency Brain observes.
DerivationTimingStage = Literal[
    "queue_wait",
    "segment",
    "detect",
    "hint_wait",
    "compose",
    "compose_first_byte",
    "locate_validate",
    "safety_net",
    "ground",
    "ordered_commit_wait",
    "admit_commit",
    "entity_resolution",
    "statement_indexing",
    "lexical_publication",
    "consolidation",
    "end_to_end",
]

#: How an observed derivation stage ended.
DerivationTimingOutcome = Literal[
    "skipped", "success", "cancelled", "deferred", "deadline", "failed"
]


@dataclass(frozen=True)
class InspectDerivationStage:
    stage: DerivationTimingStage
    outcome: DerivationTimingOutcome
    elapsed_ns: int

    def to_map(self) -> dict[str, Any]:
        return {"stage": self.stage, "outcome": self.outcome, "elapsed_ns": self.elapsed_ns}

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> InspectDerivationStage:
        return cls(
            _event_variant(m["stage"], get_args(DerivationTimingStage)),
            _event_variant(m["outcome"], get_args(DerivationTimingOutcome)),
            _wire_uint(m["elapsed_ns"], "elapsed_ns"),
        )


@dataclass(frozen=True)
class InspectComposeUsage:
    input: int
    cached_input: int
    output: int
    reasoning: int

    def to_map(self) -> dict[str, Any]:
        return {
            "input": self.input,
            "cached_input": self.cached_input,
            "output": self.output,
            "reasoning": self.reasoning,
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> InspectComposeUsage:
        return cls(
            _wire_uint(m["input"], "input"),
            _wire_uint(m["cached_input"], "cached_input"),
            _wire_uint(m["output"], "output"),
            _wire_uint(m["reasoning"], "reasoning"),
        )


@dataclass
class InspectDerivationTiming:
    stages: list[InspectDerivationStage]
    compose_usage: InspectComposeUsage | None = None

    def to_map(self) -> dict[str, Any]:
        return {
            "stages": [stage.to_map() for stage in self.stages],
            **_present_fields(
                compose_usage=None if self.compose_usage is None else self.compose_usage.to_map()
            ),
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> InspectDerivationTiming:
        usage = m.get("compose_usage")
        return cls(
            [InspectDerivationStage.from_map(_as_map(stage)) for stage in m["stages"]],
            None if usage is None else InspectComposeUsage.from_map(_as_map(usage)),
        )


@dataclass
class TraceOccurrenceId:
    memory_id: int
    local_id: int

    def to_map(self) -> dict[str, Any]:
        return {
            "memory_id": self.memory_id,
            "local_id": self.local_id,
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> TraceOccurrenceId:
        return cls(
            memory_id=_wire_uint(m["memory_id"], "u128", 128),
            local_id=_wire_uint(m["local_id"], "u16", 16),
        )


@dataclass
class InspectOccurrence:
    citation: TraceCitation
    local_id: int
    canonical_id: TraceOccurrenceId
    kind: InspectOccurrenceKind
    event_id: bytes | None = None
    predicate_id: int | None = None
    created_at: CreatedAt | None = None
    promoted_assertion: PromotedAssertion | None = None
    mentions: TraceSection[InspectMention] | None = None

    def to_map(self) -> dict[str, Any]:
        return {
            "citation": self.citation.to_map(),
            "local_id": self.local_id,
            "canonical_id": self.canonical_id.to_map(),
            **_present_fields(
                event_id=None if self.event_id is None else _wire_uuid(self.event_id, "[u8; 16]")
            ),
            "kind": self.kind,
            **_present_fields(
                predicate_id=None if self.predicate_id is None else self.predicate_id
            ),
            **_present_fields(
                created_at=None if self.created_at is None else self.created_at.to_map()
            ),
            **_present_fields(
                promoted_assertion=None
                if self.promoted_assertion is None
                else self.promoted_assertion.to_map()
            ),
            **_present_fields(
                mentions=None
                if self.mentions is None
                else self.mentions.to_map(lambda entry: entry.to_map())
            ),
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> InspectOccurrence:
        _closed_map(m, *(entry.name for entry in fields(cls)))
        return cls(
            citation=TraceCitation.from_map(_as_map(m["citation"])),
            local_id=_wire_uint(m["local_id"], "u16", 16),
            canonical_id=TraceOccurrenceId.from_map(_as_map(m["canonical_id"])),
            event_id=None if "event_id" not in m else _wire_uuid(m["event_id"], "event_id"),
            kind=_decode_inspect_occurrence_kind(m["kind"]),
            predicate_id=None
            if m.get("predicate_id") is None
            else _wire_uint(m["predicate_id"], "u32", 32),
            created_at=_optional_from_map(m.get("created_at"), CreatedAt.from_map),
            promoted_assertion=_optional_from_map(
                m.get("promoted_assertion"), PromotedAssertion.from_map
            ),
            mentions=None
            if m.get("mentions") is None
            else TraceSection.from_map(
                _as_map(m["mentions"]), lambda entry: InspectMention.from_map(_as_map(entry))
            ),
        )


@dataclass
class InspectStatement:
    id: bytes
    subject: bytes
    predicate: str
    object: StatementObject
    # "negative" for a value the memory denies or replaces: the subject does
    # not hold it.
    polarity: Polarity
    kind: Union[str, dict[str, int]]
    confidence: float
    state: int
    valid_from: int | None
    valid_to: Optional[int]
    superseded_by: Optional[bytes]
    templated_questions: list[str]
    assertion_times: list[CitedAssertionTime] = field(default_factory=list)

    def to_map(self) -> dict[str, Any]:
        m: dict[str, Any] = {}
        m["id"] = self.id
        m["subject"] = self.subject
        m["predicate"] = self.predicate
        m["object"] = self.object.to_cbor_value()
        m["polarity"] = self.polarity
        m["kind"] = self.kind
        m["confidence"] = round_f32(self.confidence)
        m["state"] = self.state
        m["valid_from"] = self.valid_from
        m["valid_to"] = self.valid_to
        m.update(_encode_cited_assertion_times(self.assertion_times))
        m["superseded_by"] = self.superseded_by
        m["templated_questions"] = list(self.templated_questions)
        return m

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> InspectStatement:
        _closed_map(
            m,
            "id",
            "subject",
            "predicate",
            "object",
            "polarity",
            "kind",
            "confidence",
            "state",
            "valid_from",
            "valid_to",
            "assertion_times",
            "superseded_by",
            "templated_questions",
        )
        superseded_by = _wire_optional(m.get("superseded_by"), "superseded_by", _wire_uuid)
        return cls(
            id=_wire_uuid(m["id"], "id"),
            subject=_wire_uuid(m["subject"], "subject"),
            predicate=_wire_str(m["predicate"], "predicate"),
            object=StatementObject.from_cbor_value(m["object"]),
            polarity=_event_variant(m["polarity"], _polarity_values),
            kind=_wire_statement_kind(m["kind"]),
            confidence=_wire_float(m["confidence"], "confidence"),
            state=_wire_enum(m["state"], ClaimStateWire),
            valid_from=_wire_optional(m.get("valid_from"), "valid_from", _wire_uint, 64),
            assertion_times=_decode_cited_assertion_times(m),
            valid_to=_wire_optional(m.get("valid_to"), "valid_to", _wire_uint, 64),
            superseded_by=superseded_by,
            templated_questions=_wire_list(
                m["templated_questions"], "templated_questions", _wire_str
            ),
        )


@dataclass
class InspectEntity:
    id: bytes
    name: Optional[str]
    type_qname: str
    # The entity's open kind (``person``, ``organization``, ``place``, ``thing``
    # or a user detection label); None when no labelled evidence named it.
    kind: Optional[str]
    aliases: list[str]

    def to_map(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "type_qname": self.type_qname,
            "kind": self.kind,
            "aliases": list(self.aliases),
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> InspectEntity:
        _closed_map(m, "id", "name", "type_qname", "kind", "aliases")
        return cls(
            id=_wire_uuid(m["id"], "id"),
            name=_wire_optional(m.get("name"), "name", _wire_str),
            type_qname=_wire_str(m["type_qname"], "type_qname"),
            kind=_optional_text(m.get("kind")),
            aliases=_wire_list(m["aliases"], "aliases", _wire_str),
        )


@dataclass
class InspectRelation:
    id: bytes
    subject: bytes
    predicate: str
    object: bytes
    valid_from: int | None
    valid_to: Optional[int]
    state: str
    # Whether the source affirms the relation or denies it.
    polarity: Polarity
    assertion_times: list[CitedAssertionTime] = field(default_factory=list)

    def to_map(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "subject": self.subject,
            "predicate": self.predicate,
            "object": self.object,
            "valid_from": self.valid_from,
            "valid_to": self.valid_to,
            **_encode_cited_assertion_times(self.assertion_times),
            "state": self.state,
            "polarity": self.polarity,
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> InspectRelation:
        _closed_map(
            m,
            "id",
            "subject",
            "predicate",
            "object",
            "valid_from",
            "valid_to",
            "assertion_times",
            "state",
            "polarity",
        )
        return cls(
            id=_wire_uuid(m["id"], "id"),
            subject=_wire_uuid(m["subject"], "subject"),
            predicate=_wire_str(m["predicate"], "predicate"),
            object=_wire_uuid(m["object"], "object"),
            valid_from=_wire_optional(m.get("valid_from"), "valid_from", _wire_uint, 64),
            assertion_times=_decode_cited_assertion_times(m),
            valid_to=_wire_optional(m.get("valid_to"), "valid_to", _wire_uint, 64),
            state=_wire_choice(m["state"], ("active", "superseded", "tombstoned")),
            polarity=_event_variant(m["polarity"], _polarity_values),
        )


@dataclass
class InspectQuestion:
    ordinal: int
    text: str
    source: str
    answer_range: Optional[InspectTextRange] = None

    def to_map(self) -> dict[str, Any]:
        m: dict[str, Any] = {}
        m["ordinal"] = self.ordinal
        m["text"] = self.text
        m["source"] = self.source
        if self.answer_range is not None:
            m["answer_range"] = self.answer_range.to_map()
        return m

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> InspectQuestion:
        _closed_map(m, "ordinal", "text", "source", "answer_range")
        answer_range = m.get("answer_range")
        return cls(
            ordinal=_wire_uint(m["ordinal"], "ordinal", 32),
            text=_wire_str(m["text"], "text"),
            source=_wire_choice(m["source"], ("hyde", "turn")),
            answer_range=None if answer_range is None else InspectTextRange.from_map(answer_range),
        )


@dataclass
class InspectKeyword:
    field: str
    term: str
    ranges: list[InspectTextRange]

    def to_map(self) -> dict[str, Any]:
        return {
            "field": self.field,
            "term": self.term,
            "ranges": [r.to_map() for r in self.ranges],
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> InspectKeyword:
        _closed_map(m, "field", "term", "ranges")
        return cls(
            field=_wire_str(m["field"], "field"),
            term=_wire_str(m["term"], "term"),
            ranges=[InspectTextRange.from_map(r) for r in m["ranges"]],
        )


def _wire_counts(**bits: int) -> Callable[[object, str], dict[str, int]]:
    """A check for a map holding exactly the named unsigned counts, each within its width."""

    def check(value: object, name: str) -> dict[str, int]:
        if type(value) is not dict or set(value) != set(bits):
            raise ValueError(f"{name} must hold exactly {', '.join(bits)}")
        return {key: _wire_uint(value[key], key, width) for key, width in bits.items()}

    return check


_INSPECT_INDEX_HOLDS: dict[str, Callable[[object, str], object]] = {
    "text": _wire_counts(terms=64, fields=32),
    "meaning": _wire_counts(dims=32),
    "question": _wire_counts(questions=64),
    "graph": _wire_counts(entities=64, relations=64),
    "relationship_search": _wire_counts(links=64),
}


@dataclass
class InspectIndex:
    index: str
    state: MemoryPipeline
    at: Optional[int]
    #: What the index holds, keyed by the index it describes, e.g.
    #: ``{"text": {"terms": 9, "fields": 1}}``; ``None`` until it is settled.
    holds: Optional[dict[str, dict[str, int]]] = None

    def to_map(self) -> dict[str, Any]:
        m: dict[str, Any] = {
            "index": self.index,
            "state": self.state.to_map(),
            "at": self.at,
        }
        if self.holds is not None:
            m["holds"] = self.holds
        return m

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> InspectIndex:
        _closed_map(m, "index", "state", "at", "holds")
        return cls(
            index=_wire_choice(
                m["index"], ("text", "meaning", "question", "graph", "relationship_search")
            ),
            state=MemoryPipeline.from_map(m["state"]),
            at=_wire_optional(m.get("at"), "at", _wire_uint, 64),
            holds=cast(
                "dict[str, dict[str, int]] | None",
                _wire_optional(m.get("holds"), "holds", _wire_tagged, (), _INSPECT_INDEX_HOLDS),
            ),
        )


@dataclass
class InspectMention:
    entity_id: bytes
    role: InspectOccurrenceRole
    span: TraceSpan
    extractor_id: int | None = None

    def to_map(self) -> dict[str, Any]:
        return {
            "entity_id": _wire_uuid(self.entity_id, "[u8; 16]"),
            "role": self.role,
            "span": self.span.to_map(),
            **_present_fields(
                extractor_id=None if self.extractor_id is None else self.extractor_id
            ),
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> InspectMention:
        return cls(
            entity_id=_wire_uuid(m["entity_id"], "entity_id"),
            role=_decode_inspect_occurrence_role(m["role"]),
            span=TraceSpan.from_map(_as_map(m["span"])),
            extractor_id=None
            if m.get("extractor_id") is None
            else _wire_uint(m["extractor_id"], "u32", 32),
        )


@dataclass
class InspectRelationshipDocument:
    document_id: bytes
    citation: TraceCitation
    subject_id: bytes
    predicate_id: int
    object_id: bytes
    polarity: Polarity
    modality: Modality
    recurrence: Recurrence
    promoted_assertion: PromotedAssertion | None = None

    def to_map(self) -> dict[str, Any]:
        return {
            "document_id": _wire_uuid(self.document_id, "[u8; 16]"),
            "citation": self.citation.to_map(),
            "subject_id": _wire_uuid(self.subject_id, "[u8; 16]"),
            "predicate_id": self.predicate_id,
            "object_id": _wire_uuid(self.object_id, "[u8; 16]"),
            "polarity": self.polarity,
            "modality": self.modality,
            "recurrence": self.recurrence,
            **_present_fields(promoted_assertion=_optional_map(self.promoted_assertion)),
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> InspectRelationshipDocument:
        _closed_map(m, *(entry.name for entry in fields(cls)))
        return cls(
            document_id=_wire_uuid(m["document_id"], "document_id"),
            citation=TraceCitation.from_map(_as_map(m["citation"])),
            subject_id=_wire_uuid(m["subject_id"], "subject_id"),
            predicate_id=_wire_uint(m["predicate_id"], "u32", 32),
            object_id=_wire_uuid(m["object_id"], "object_id"),
            polarity=_event_variant(m["polarity"], _polarity_values),
            modality=_event_variant(m["modality"], _modality_values),
            recurrence=_event_variant(m["recurrence"], get_args(Recurrence)),
            promoted_assertion=_optional_from_map(
                m.get("promoted_assertion"), PromotedAssertion.from_map
            ),
        )


@dataclass
class InspectSieve:
    projection: InspectProjection
    reason: InspectSieveReason
    count: int

    def to_map(self) -> dict[str, Any]:
        return {
            "projection": self.projection,
            "reason": self.reason,
            "count": self.count,
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> InspectSieve:
        return cls(
            projection=_decode_inspect_projection(m["projection"]),
            reason=_decode_inspect_sieve_reason(m["reason"]),
            count=_wire_uint(m["count"], "u64", 64),
        )


@dataclass
class InspectPostingMembership:
    backend: TraceReadBackend
    key: InspectPostingKey
    citation: TraceCitation
    present: bool
    term_frequency: int | None = None

    def to_map(self) -> dict[str, Any]:
        return {
            "backend": self.backend,
            "key": _encode_inspect_posting_key(self.key),
            "citation": self.citation.to_map(),
            "present": self.present,
            **_present_fields(
                term_frequency=None if self.term_frequency is None else self.term_frequency
            ),
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> InspectPostingMembership:
        return cls(
            backend=_decode_trace_read_backend(m["backend"]),
            key=_decode_inspect_posting_key(m["key"]),
            citation=TraceCitation.from_map(_as_map(m["citation"])),
            present=_wire_bool(m["present"]),
            term_frequency=None
            if m.get("term_frequency") is None
            else _wire_uint(m["term_frequency"], "u32", 32),
        )


@dataclass
class InspectReaderParity:
    backend: TraceReadBackend
    index: InspectReaderIndex
    state: InspectReaderState
    generation_id: bytes
    records_frontier: int
    reader_generation_id: bytes | None = None
    reader_frontier: int | None = None

    def to_map(self) -> dict[str, Any]:
        return {
            "backend": self.backend,
            "index": self.index,
            "state": self.state,
            "generation_id": _wire_uuid(self.generation_id, "[u8; 16]"),
            "records_frontier": self.records_frontier,
            **_present_fields(
                reader_generation_id=None
                if self.reader_generation_id is None
                else _wire_uuid(self.reader_generation_id, "[u8; 16]")
            ),
            **_present_fields(
                reader_frontier=None if self.reader_frontier is None else self.reader_frontier
            ),
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> InspectReaderParity:
        return cls(
            backend=_decode_trace_read_backend(m["backend"]),
            index=_decode_inspect_reader_index(m["index"]),
            state=_decode_inspect_reader_state(m["state"]),
            generation_id=_wire_uuid(m["generation_id"], "generation_id"),
            records_frontier=_wire_uint(m["records_frontier"], "u64", 64),
            reader_generation_id=_wire_optional(
                m.get("reader_generation_id"), "reader_generation_id", _wire_uuid
            ),
            reader_frontier=None
            if m.get("reader_frontier") is None
            else _wire_uint(m["reader_frontier"], "u64", 64),
        )


@dataclass
class InspectNeighbour:
    direction: InspectNeighbourDirection
    session_id: int
    citation: TraceCitation

    def to_map(self) -> dict[str, Any]:
        return {
            "direction": self.direction,
            "session_id": self.session_id,
            "citation": self.citation.to_map(),
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> InspectNeighbour:
        return cls(
            direction=_decode_inspect_neighbour_direction(m["direction"]),
            session_id=_wire_uint(m["session_id"], "u64", 64),
            citation=TraceCitation.from_map(_as_map(m["citation"])),
        )


@dataclass
class ExtractionReceiptView:
    status: ExtractionAttemptStatus
    overflow_count: int | None = None
    stage_totals: TraceSection[ExtractionStageTotal] | None = None
    candidates: TraceSection[ExtractionCandidateView] | None = None

    def to_map(self) -> dict[str, Any]:
        return {
            "status": self.status,
            **_present_fields(
                overflow_count=None if self.overflow_count is None else self.overflow_count
            ),
            **_present_fields(
                stage_totals=None
                if self.stage_totals is None
                else self.stage_totals.to_map(lambda entry: entry.to_map())
            ),
            **_present_fields(
                candidates=None
                if self.candidates is None
                else self.candidates.to_map(lambda entry: entry.to_map())
            ),
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> ExtractionReceiptView:
        return cls(
            status=_decode_extraction_attempt_status(m["status"]),
            overflow_count=None
            if m.get("overflow_count") is None
            else _wire_uint(m["overflow_count"], "u64", 64),
            stage_totals=None
            if m.get("stage_totals") is None
            else TraceSection.from_map(
                _as_map(m["stage_totals"]),
                lambda entry: ExtractionStageTotal.from_map(_as_map(entry)),
            ),
            candidates=None
            if m.get("candidates") is None
            else TraceSection.from_map(
                _as_map(m["candidates"]),
                lambda entry: ExtractionCandidateView.from_map(_as_map(entry)),
            ),
        )


@dataclass
class ExtractionStageTotal:
    stage: ExtractionStage
    examined: int
    dropped: int

    def to_map(self) -> dict[str, Any]:
        return {
            "stage": self.stage,
            "examined": self.examined,
            "dropped": self.dropped,
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> ExtractionStageTotal:
        return cls(
            stage=_decode_extraction_stage(m["stage"]),
            examined=_wire_uint(m["examined"], "u64", 64),
            dropped=_wire_uint(m["dropped"], "u64", 64),
        )


@dataclass
class ExtractionCandidateView:
    candidate_id: bytes
    disposition: ExtractionCandidateDisposition

    def to_map(self) -> dict[str, Any]:
        return {
            "candidate_id": _wire_uuid(self.candidate_id, "[u8; 16]"),
            "disposition": _encode_extraction_candidate_disposition(self.disposition),
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> ExtractionCandidateView:
        return cls(
            candidate_id=_wire_uuid(m["candidate_id"], "candidate_id"),
            disposition=_decode_extraction_candidate_disposition(m["disposition"]),
        )


@dataclass
class EventInterval:
    start_unix_nanos: int
    end_unix_nanos: int

    def __post_init__(self) -> None:
        if self.start_unix_nanos >= self.end_unix_nanos:
            raise ValueError("interval start must precede its end")

    def to_map(self) -> dict[str, Any]:
        return {
            "start_unix_nanos": self.start_unix_nanos,
            "end_unix_nanos": self.end_unix_nanos,
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> EventInterval:
        _closed_map(m, "start_unix_nanos", "end_unix_nanos")
        return cls(
            start_unix_nanos=_wire_uint(m["start_unix_nanos"], "u64", 64),
            end_unix_nanos=_wire_uint(m["end_unix_nanos"], "u64", 64),
        )
