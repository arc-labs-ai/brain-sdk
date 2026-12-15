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

from abc import ABC, abstractmethod
from collections.abc import Callable
from dataclasses import dataclass, field, fields
from enum import Enum, IntEnum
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
)

import cbor2

from .cbor import (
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


class ForgetMode(IntEnum):
    """FORGET semantics — soft tombstone vs. hard zero — as its on-wire integer discriminant."""

    SOFT = 0
    HARD = 1


class StageKind:
    """The write-pipeline background stage a subscription event reports, as its on-wire integer discriminant.

    A space write lists only ``EXTRACTOR`` as pending.
    """

    AUTO_EDGE = 0
    TEMPORAL_EDGE = 1
    EXTRACTOR = 2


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
    UNRECOVERABLE_INTERNAL = 0x00A1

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
    OVERLOADED = 0x0091
    SPACE_REQUIRED = 0x004D
    EXACT_SPACE_UNSUPPORTED = 0x004E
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


def _wire_bool(value: object) -> bool:
    if type(value) is not bool:
        raise ValueError("expected a CBOR boolean")
    return value


def _wire_enum(value: object, members: type) -> int:
    if type(value) is int and any(
        name.isupper() and type(member) is int and member == value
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
        return cls(m["streaming"])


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
            m["client_id"],
            m["protocol_version"],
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
        return cls(m["cert_fingerprint"], m["asserted_subject"])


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
            return cls("Token", [int(b) for b in v["Token"]])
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
            m["can_encode"],
            m["can_recall"],
            m["can_plan"],
            m["can_reason"],
            m["can_forget"],
            m["can_admin"],
            # REQUIRED, not defaulted. This read `m.get("can_act_as", False)`
            # to tolerate a server that predates the field — but every server
            # emits it now (`brain-protocol` declares it `pub can_act_as:
            # bool`, no default), so the tolerance only fires on a malformed
            # frame, and `False` is a legitimate-looking value: the SDK would
            # silently decide the connection may not act-as instead of saying
            # the handshake was unreadable. Rust has always read it strictly.
            m["can_act_as"],
            # Required for the same reason: the server declares it with no
            # default, so an absent key is a malformed handshake and not a
            # connection that may not resolve contests.
            m["can_resolve"],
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
            m["max_payload_size"],
            m["max_concurrent_streams"],
            m["idle_timeout_seconds"],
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
            m["server_id"],
            m["connection_id"],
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
            m["space_id"],
            m["bound_shard_id"],
            SpacePermissions.from_map(m["permissions"]),
            # REQUIRED, same reasoning as `can_act_as` above: the server
            # declares `pub namespace: String` with no default, and an empty
            # string is a plausible-looking namespace rather than an obvious
            # failure.
            m["namespace"],
            m["server_time_unix_nanos"],
            m.get("space_name"),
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
        return cls(m.get("reason"))


@dataclass
class PingRequest:
    """PING (0x0010, client->server) — RTT probe."""

    client_timestamp_unix_nanos: int

    def to_map(self) -> dict[str, Any]:
        return {"client_timestamp_unix_nanos": self.client_timestamp_unix_nanos}

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> PingRequest:
        return cls(m.get("client_timestamp_unix_nanos", 0))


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
            m.get("client_timestamp_unix_nanos", 0),
            m.get("server_timestamp_unix_nanos", 0),
        )


@dataclass
class ServerPingResponse:
    """SERVER_PING (0x0091, server->client) — idle-timer heartbeat."""

    server_timestamp_unix_nanos: int

    def to_map(self) -> dict[str, Any]:
        return {"server_timestamp_unix_nanos": self.server_timestamp_unix_nanos}

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> ServerPingResponse:
        return cls(m.get("server_timestamp_unix_nanos", 0))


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
            m.get("server_timestamp_unix_nanos", 0),
            m.get("client_timestamp_unix_nanos", 0),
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
        return cls(
            m["namespace"],
            m["space"],
            int(m.get("grant", 0)),
            str(m.get("subject", "")),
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
        return cls(m["target"], m["kind"], m["weight"])


@dataclass
class EncodeRequest:
    """ENCODE (``0x0020``). Store a memory from text — the server embeds it. Carries the text, session, idempotency and txn ids, and an optional event time."""

    text: str
    session_id: int  # u64
    txn_id: Optional[bytes]  # 16-byte byte string or None
    occurred_at_unix_nanos: Optional[int]  # event time, or None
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
    # dedupes by space, session, text and normalized speaker and
    # returns the existing memory (``was_deduplicated = True``) without writing.
    # Set True when the same text is a genuinely distinct observation that must
    # coexist (e.g. the same fact re-stated at a different ``occurred_at``).
    # Omitted from the CBOR map when False so the default path stays
    # byte-identical.
    allow_duplicates: bool = False
    speaker: Optional[str] = None

    def to_map(self) -> dict[str, Any]:
        m: dict[str, Any] = {}
        if self.speaker is not None:
            m["speaker"] = self.speaker
        m.update(
            {
                "text": self.text,
                "session_id": self.session_id,
                "txn_id": self.txn_id,
                "occurred_at_unix_nanos": self.occurred_at_unix_nanos,
            }
        )
        if self.act_as is not None:
            m["act_as"] = self.act_as.to_map()
        if self.wait != WaitMode.ACK:
            m["wait"] = self.wait
        if self.allow_duplicates:
            m["allow_duplicates"] = self.allow_duplicates
        return m

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> EncodeRequest:
        act_as = m.get("act_as")
        return cls(
            m["text"],
            m["session_id"],
            m["txn_id"],
            m["occurred_at_unix_nanos"],
            None if act_as is None else ActAs.from_map(act_as),
            int(m.get("wait", WaitMode.ACK)),
            bool(m.get("allow_duplicates", False)),
            m.get("speaker"),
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

    # Effective identity this direct-vector encode runs as. Omitted from the CBOR map
    # when None so the common single-tenant path stays byte-identical.
    act_as: Optional[ActAs] = None

    def to_map(self) -> dict[str, Any]:
        m: dict[str, Any] = {
            "text": self.text,
            "model_fingerprint": self.model_fingerprint,
            "session_id": self.session_id,
            "kind": self.kind,
            "salience_hint": round_f32(self.salience_hint),
            "edges": [e.to_map() for e in self.edges],
            "txn_id": self.txn_id,
            "deduplicate": self.deduplicate,
        }
        if self.act_as is not None:
            m["act_as"] = self.act_as.to_map()
        return m

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> EncodeVectorDirectRequest:
        act_as = m.get("act_as")
        return cls(
            m["text"],
            m["model_fingerprint"],
            m["session_id"],
            m["kind"],
            m["salience_hint"],
            [EdgeRequest.from_map(e) for e in m["edges"]],
            m["txn_id"],
            m["deduplicate"],
            # Keyword, not positional. `vector` sits between `deduplicate` and
            # `act_as` in this dataclass (it needs a default, so it cannot stay
            # in the wire order Rust uses), and it is NOT read from the map —
            # the vector travels in the frame's trailing raw section, which is
            # why Rust marks it `#[serde(skip)]`. Passed positionally, act_as
            # landed in `vector`.
            act_as=None if act_as is None else ActAs.from_map(act_as),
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
    created_at_unix_nanos: int
    edges_out_count: int
    embedding_model_fp: bytes
    pending_stages: list[int]
    has_active_schema: bool
    # Full synchronous write-analysis trace, present only when the request set
    # ``trace = True``; omitted from the CBOR map otherwise.
    trace: Optional[EncodeTrace] = None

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
            "created_at_unix_nanos": self.created_at_unix_nanos,
            "edges_out_count": self.edges_out_count,
            "embedding_model_fp": self.embedding_model_fp,
            "pending_stages": list(self.pending_stages),
            "has_active_schema": self.has_active_schema,
        }
        if self.trace is not None:
            m["trace"] = self.trace.to_map()
        return m

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> EncodeResponse:
        trace = m.get("trace")
        return cls(
            m["memory_id"],
            m["was_deduplicated"],
            m["salience"],
            m["auto_edges_added"],
            m["lsn"],
            m["space_id"],
            m["session_id"],
            m["kind"],
            m["created_at_unix_nanos"],
            m["edges_out_count"],
            m["embedding_model_fp"],
            list(m["pending_stages"]),
            m["has_active_schema"],
            None if trace is None else EncodeTrace.from_map(trace),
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
        artifact = m.get("artifact")
        return cls(
            m["name"],
            m["status"],
            m["latency_us"],
            m["detail"],
            None if artifact is None else EncodeStageArtifact.from_map(artifact),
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
        return cls(m["id"], m.get("name"), m["type_qname"])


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
            m["id"],
            m.get("subject_name"),
            m["predicate"],
            m.get("object_name"),
            m["confidence"],
            m.get("event_at_unix_nanos"),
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

    def to_map(self) -> dict[str, Any]:
        return {
            "source_name": self.source_name,
            "predicate": self.predicate,
            "target_name": self.target_name,
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> EncodeTraceRelation:
        return cls(m.get("source_name"), m["predicate"], m.get("target_name"))


@dataclass
class EncodeTraceIndex:
    """One index the write landed in, with the outcome status (an ``EncodeTraceStageStatus`` int)."""

    name: str
    status: int

    def to_map(self) -> dict[str, Any]:
        return {"name": self.name, "status": self.status}

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> EncodeTraceIndex:
        return cls(m["name"], m["status"])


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
        return cls(m["was_deduplicated"], m["matched_memory_id"])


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
            [EncodeTraceStage.from_map(s) for s in m["stages"]],
            EncodeTraceArtifacts.from_map(m["artifacts"]),
            m["total_latency_us"],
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
    created_at_unix_nanos: int  # u64
    occurred_at_unix_nanos: int  # u64
    vector_dim: int  # u32
    text_len: int  # u32
    lsn: int  # u64

    def to_map(self) -> dict[str, Any]:
        return {
            "memory_id": self.memory_id,
            "kind": self.kind,
            "salience": round_f32(self.salience),
            "created_at_unix_nanos": self.created_at_unix_nanos,
            "occurred_at_unix_nanos": self.occurred_at_unix_nanos,
            "vector_dim": self.vector_dim,
            "text_len": self.text_len,
            "lsn": self.lsn,
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> EncodeStageRecord:
        return cls(
            m["memory_id"],
            m["kind"],
            m["salience"],
            m["created_at_unix_nanos"],
            m["occurred_at_unix_nanos"],
            m["vector_dim"],
            m["text_len"],
            m["lsn"],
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
        return cls(m["field"], list(m["terms"]))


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
        return cls(m["id"], m.get("name"), m["kind"], m["type_qname"])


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
        return m

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> EncodeGraphEdge:
        return cls(
            m["source"],
            m["target"],
            m["predicate"],
            m["kind"],
            m["confidence"],
            m.get("event_at_unix_nanos"),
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
    (matching the server's ``skip_serializing_if``). Field order: vector,
    record, keyword_fields, graph."""

    vector: list[float] = field(default_factory=list)  # f32 elements
    record: Optional[EncodeStageRecord] = None
    keyword_fields: list[EncodeStageKeywordField] = field(default_factory=list)
    graph: Optional[EncodeStageGraph] = None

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
        return m

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> EncodeStageArtifact:
        record = m.get("record")
        graph = m.get("graph")
        return cls(
            [float(x) for x in m.get("vector", [])],
            None if record is None else EncodeStageRecord.from_map(record),
            [EncodeStageKeywordField.from_map(k) for k in m.get("keyword_fields", [])],
            None if graph is None else EncodeStageGraph.from_map(graph),
        )


# ===========================================================================
# MEMORY_INSPECT — one memory's durable write-artifact bundle.
# ===========================================================================


@dataclass
class MemoryInspectRequest:
    memory_id: int
    section_limit: Optional[int] = None
    as_of: Optional[int] = None
    include: list[str] = field(default_factory=list)
    act_as: Optional[ActAs] = None

    def to_map(self) -> dict[str, Any]:
        m: dict[str, Any] = {}
        m["memory_id"] = self.memory_id
        if self.section_limit is not None:
            m["section_limit"] = self.section_limit
        if self.as_of is not None:
            m["as_of"] = self.as_of
        if self.include:
            m["include"] = list(self.include)
        if self.act_as is not None:
            m["act_as"] = self.act_as.to_map()
        return m

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> MemoryInspectRequest:
        _closed_map(m, "memory_id", "section_limit", "as_of", "include", "act_as")
        act_as = m.get("act_as")
        return cls(
            memory_id=_wire_uint(m["memory_id"], "memory_id", 128),
            section_limit=m.get("section_limit"),
            as_of=m.get("as_of"),
            include=[_wire_choice(v, ("vector",)) for v in m.get("include", [])],
            act_as=None if act_as is None else ActAs.from_map(act_as),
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
            m["kind"],
            _wire_enum(m["direction"], EdgeDirectionWire),
            m["peer"],
            m["weight"],
            m["created_at_unix_nanos"],
            m.get("annotation"),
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
            start=m["start"],
            end=m["end"],
        )


@dataclass
class InspectOccurrenceTime:
    value: Optional[int]
    precision: str
    raw: Optional[str]

    def to_map(self) -> dict[str, Any]:
        return {
            "value": self.value,
            "precision": self.precision,
            "raw": self.raw,
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> InspectOccurrenceTime:
        _closed_map(m, "value", "precision", "raw")
        return cls(
            value=m.get("value"),
            precision=m["precision"],
            raw=m.get("raw"),
        )


@dataclass
class InspectOccurrence:
    kind: str
    actor: Optional[str]
    object: Optional[str]
    place: Optional[str]
    time: Optional[InspectOccurrenceTime]
    reporter: Optional[str]
    role_ranges: dict[str, list[InspectTextRange]]

    def to_map(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "actor": self.actor,
            "object": self.object,
            "place": self.place,
            "time": None if self.time is None else self.time.to_map(),
            "reporter": self.reporter,
            "role_ranges": {
                key: [r.to_map() for r in ranges]
                for key, ranges in sorted(self.role_ranges.items())
            },
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> InspectOccurrence:
        _closed_map(m, "kind", "actor", "object", "place", "time", "reporter", "role_ranges")
        time = m.get("time")
        return cls(
            kind=m["kind"],
            actor=m.get("actor"),
            object=m.get("object"),
            place=m.get("place"),
            time=None if time is None else InspectOccurrenceTime.from_map(time),
            reporter=m.get("reporter"),
            role_ranges={
                key: [InspectTextRange.from_map(r) for r in ranges]
                for key, ranges in m["role_ranges"].items()
            },
        )


@dataclass
class InspectStatement:
    id: bytes
    subject: bytes
    predicate: str
    object: StatementObject
    kind: Union[str, dict[str, int]]
    confidence: float
    state: int
    valid_from: int
    valid_to: Optional[int]
    superseded_by: Optional[bytes]
    templated_questions: list[str]
    occurrence: Optional[InspectOccurrence] = None

    def to_map(self) -> dict[str, Any]:
        m: dict[str, Any] = {}
        m["id"] = self.id
        m["subject"] = self.subject
        m["predicate"] = self.predicate
        m["object"] = self.object.to_cbor_value()
        m["kind"] = self.kind
        m["confidence"] = round_f32(self.confidence)
        m["state"] = self.state
        m["valid_from"] = self.valid_from
        m["valid_to"] = self.valid_to
        m["superseded_by"] = self.superseded_by
        m["templated_questions"] = list(self.templated_questions)
        if self.occurrence is not None:
            m["occurrence"] = self.occurrence.to_map()
        return m

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> InspectStatement:
        _closed_map(
            m,
            "id",
            "subject",
            "predicate",
            "object",
            "kind",
            "confidence",
            "state",
            "valid_from",
            "valid_to",
            "superseded_by",
            "templated_questions",
            "occurrence",
        )
        superseded_by = m.get("superseded_by")
        occurrence = m.get("occurrence")
        return cls(
            id=_wire_uuid(m["id"], "id"),
            subject=_wire_uuid(m["subject"], "subject"),
            predicate=m["predicate"],
            object=StatementObject.from_cbor_value(m["object"]),
            kind=m["kind"],
            confidence=m["confidence"],
            state=_wire_enum(m["state"], ClaimStateWire),
            valid_from=m["valid_from"],
            valid_to=m.get("valid_to"),
            superseded_by=None
            if superseded_by is None
            else _wire_uuid(superseded_by, "superseded_by"),
            templated_questions=list(m["templated_questions"]),
            occurrence=None if occurrence is None else InspectOccurrence.from_map(occurrence),
        )


@dataclass
class InspectEntity:
    id: bytes
    name: Optional[str]
    type_qname: str
    aliases: list[str]

    def to_map(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "type_qname": self.type_qname,
            "aliases": list(self.aliases),
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> InspectEntity:
        _closed_map(m, "id", "name", "type_qname", "aliases")
        return cls(
            id=_wire_uuid(m["id"], "id"),
            name=m.get("name"),
            type_qname=m["type_qname"],
            aliases=list(m["aliases"]),
        )


@dataclass
class InspectRelation:
    id: bytes
    subject: bytes
    predicate: str
    object: bytes
    valid_from: int
    valid_to: Optional[int]
    state: str

    def to_map(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "subject": self.subject,
            "predicate": self.predicate,
            "object": self.object,
            "valid_from": self.valid_from,
            "valid_to": self.valid_to,
            "state": self.state,
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> InspectRelation:
        _closed_map(m, "id", "subject", "predicate", "object", "valid_from", "valid_to", "state")
        return cls(
            id=_wire_uuid(m["id"], "id"),
            subject=_wire_uuid(m["subject"], "subject"),
            predicate=m["predicate"],
            object=_wire_uuid(m["object"], "object"),
            valid_from=m["valid_from"],
            valid_to=m.get("valid_to"),
            state=_wire_choice(m["state"], ("active", "superseded", "tombstoned")),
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
            ordinal=m["ordinal"],
            text=m["text"],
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
            field=m["field"],
            term=m["term"],
            ranges=[InspectTextRange.from_map(r) for r in m["ranges"]],
        )


@dataclass
class InspectIndex:
    index: str
    state: MemoryPipeline
    at: Optional[int]

    def to_map(self) -> dict[str, Any]:
        return {
            "index": self.index,
            "state": self.state.to_map(),
            "at": self.at,
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> InspectIndex:
        _closed_map(m, "index", "state", "at")
        return cls(
            index=_wire_choice(
                m["index"], ("text", "meaning", "question", "graph", "relationship_search")
            ),
            state=MemoryPipeline.from_map(m["state"]),
            at=m.get("at"),
        )


_InspectRow = TypeVar("_InspectRow", bound="_WirePayload")


@dataclass
class MemoryInspectSection(Generic[_InspectRow]):
    rows: list[_InspectRow]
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
        cls, m: dict[str, Any], row: Callable[[dict[str, Any]], _InspectRow]
    ) -> MemoryInspectSection[_InspectRow]:
        _closed_map(m, "rows", "total", "truncated")
        return cls(
            [row(_as_map(item)) for item in m["rows"]], m.get("total"), _wire_bool(m["truncated"])
        )


@dataclass
class MemoryInspectResponse:
    memory_id: int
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

    def to_map(self) -> dict[str, Any]:
        m: dict[str, Any] = {}
        m["memory_id"] = self.memory_id
        m["text"] = self.text
        m["artifact"] = self.artifact.to_map()
        m["links"] = self.links.to_map()
        if self.statements is not None:
            m["statements"] = self.statements.to_map()
        if self.entities is not None:
            m["entities"] = self.entities.to_map()
        if self.relations is not None:
            m["relations"] = self.relations.to_map()
        if self.questions is not None:
            m["questions"] = self.questions.to_map()
        if self.keywords is not None:
            m["keywords"] = self.keywords.to_map()
        if self.indexing is not None:
            m["indexing"] = self.indexing.to_map()
        if self.exchange is not None:
            m["exchange"] = self.exchange.to_map()
        m["pending"] = list(self.pending)
        return m

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> MemoryInspectResponse:
        _closed_map(
            m,
            "memory_id",
            "text",
            "artifact",
            "links",
            "statements",
            "entities",
            "relations",
            "questions",
            "keywords",
            "indexing",
            "exchange",
            "pending",
        )
        statements = m.get("statements")
        entities = m.get("entities")
        relations = m.get("relations")
        questions = m.get("questions")
        keywords = m.get("keywords")
        indexing = m.get("indexing")
        exchange = m.get("exchange")
        return cls(
            memory_id=_wire_uint(m["memory_id"], "memory_id", 128),
            text=m["text"],
            artifact=EncodeStageArtifact.from_map(m["artifact"]),
            links=MemoryInspectSection.from_map(m["links"], MemoryEdge.from_map),
            statements=None
            if statements is None
            else MemoryInspectSection.from_map(statements, InspectStatement.from_map),
            entities=None
            if entities is None
            else MemoryInspectSection.from_map(entities, InspectEntity.from_map),
            relations=None
            if relations is None
            else MemoryInspectSection.from_map(relations, InspectRelation.from_map),
            questions=None
            if questions is None
            else MemoryInspectSection.from_map(questions, InspectQuestion.from_map),
            keywords=None
            if keywords is None
            else MemoryInspectSection.from_map(keywords, InspectKeyword.from_map),
            indexing=None
            if indexing is None
            else MemoryInspectSection.from_map(indexing, InspectIndex.from_map),
            exchange=None
            if exchange is None
            else MemoryInspectSection.from_map(exchange, ExchangeMember.from_map),
            pending=[
                _wire_choice(
                    name,
                    (
                        "links",
                        "statements",
                        "entities",
                        "relations",
                        "questions",
                        "keywords",
                        "indexing",
                        "exchange",
                    ),
                )
                for name in m["pending"]
            ],
        )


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
        return cls(m["subject"], m["predicate"])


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

    def to_map(self) -> dict[str, Any]:
        return {
            "statement_id": self.statement_id,
            "object_label": self.object_label,
            "object_entity_id": self.object_entity_id,
            "state": self.state,
            "tier": self.tier,
            "confidence": round_f32(self.confidence),
            "valid_from_unix_nanos": self.valid_from_unix_nanos,
            "valid_to_unix_nanos": self.valid_to_unix_nanos,
            "evidence": list(self.evidence),
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> ClaimView:
        return cls(
            m["statement_id"],
            m["object_label"],
            m.get("object_entity_id"),
            m.get("state", ClaimStateWire.UNSPECIFIED),
            m["tier"],
            m["confidence"],
            m["valid_from_unix_nanos"],
            m["valid_to_unix_nanos"],
            list(m["evidence"]),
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

    kinds: list[int] = field(default_factory=list)
    speaker: Optional[str] = None
    entity: Optional[bytes] = None
    state: MemoryLifecycleState = MemoryLifecycleState.CURRENT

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
        return m

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> RecallRequest:
        act_as = m.get("act_as")
        resolved_cell = m.get("resolved_cell")
        return cls(
            m["cue_text"],
            m["subject_name"],
            m["max_results"],
            m["confidence_threshold"],
            None if m["session_filter"] is None else list(m["session_filter"]),
            m["age_bound_unix_nanos"],
            m["as_of_record_time_unix_nanos"],
            m["salience_floor"],
            m["include_edges"],
            m.get("include_graph", True),
            m["include_text"],
            m["txn_id"],
            bool(m.get("trace", False)),
            None if act_as is None else ActAs.from_map(act_as),
            m.get("scope", RecallScope.SPACE),
            m.get("want"),
            None if resolved_cell is None else ResolvedCell.from_map(resolved_cell),
            list(m.get("claims_cursor", [])),
            [_wire_enum(v, MemoryKind) for v in m.get("kinds", [])],
            m.get("speaker"),
            None if m.get("entity") is None else _wire_uuid(m["entity"], "entity"),
            MemoryLifecycleState(m.get("state", "current")),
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
        return cls(m["target"], m["kind"], m["weight"])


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
        return cls(m["id"], m.get("name"), m["type_qname"])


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
        }
        if self.event_at_unix_nanos is not None:
            m["event_at_unix_nanos"] = self.event_at_unix_nanos
        if self.object_entity_id is not None:
            m["object_entity_id"] = self.object_entity_id
        return m

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> EnrichedStatement:
        return cls(
            m["id"],
            m.get("subject_name"),
            m["predicate"],
            m.get("object_label"),
            m["confidence"],
            m.get("event_at_unix_nanos"),
            m.get("object_entity_id"),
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

    def to_map(self) -> dict[str, Any]:
        return {"from_name": self.from_name, "predicate": self.predicate, "to_name": self.to_name}

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> EnrichedRelation:
        return cls(m.get("from_name"), m["predicate"], m.get("to_name"))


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


@dataclass
class MatchedStatement:
    """A rendered statement that matched a recalled memory."""

    text: str
    subject: str
    event_at_unix_nanos: Optional[int]

    def to_map(self) -> dict[str, Any]:
        return {
            "text": self.text,
            "subject": self.subject,
            "event_at_unix_nanos": self.event_at_unix_nanos,
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> MatchedStatement:
        return cls(m["text"], m["subject"], m.get("event_at_unix_nanos"))


@dataclass
class ExchangeMember:
    """One source turn in session apply order."""

    memory_id: int  # u128
    text: str
    occurred_at_unix_nanos: Optional[int]
    created_at_unix_nanos: int
    speaker: Optional[str]
    matched: bool

    def to_map(self) -> dict[str, Any]:
        return {
            "memory_id": self.memory_id,
            "text": self.text,
            "occurred_at_unix_nanos": self.occurred_at_unix_nanos,
            "created_at_unix_nanos": self.created_at_unix_nanos,
            "speaker": self.speaker,
            "matched": self.matched,
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> ExchangeMember:
        return cls(
            m["memory_id"],
            m["text"],
            m["occurred_at_unix_nanos"],
            m["created_at_unix_nanos"],
            m["speaker"],
            m["matched"],
        )


@dataclass
class MatchedQuestion:
    ordinal: int
    source: str
    text: str

    def to_map(self) -> dict[str, Any]:
        return {
            "ordinal": self.ordinal,
            "source": self.source,
            "text": self.text,
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> MatchedQuestion:
        _closed_map(m, "ordinal", "source", "text")
        return cls(
            ordinal=m["ordinal"],
            source=_wire_choice(m["source"], ("hyde", "turn")),
            text=m["text"],
        )


@dataclass
class MemoryResult:
    """One memory in a recall answer: its text and ids plus the full scoring/provenance surface — similarity, confidence, salience, fused/rerank scores, edges, and optional graph enrichment."""

    memory_id: int  # u128
    text: str
    matched_statements: list[MatchedStatement]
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
    created_at_unix_nanos: int
    edges: Optional[list[EdgeView]]
    contributing_retrievers: list[int]
    fused_score: float  # f32
    rerank_score: Optional[float]  # f32 or None
    salience_initial: float  # f32
    lsn: int
    flags: int
    consolidated_at_unix_nanos: Optional[int]
    occurred_at_unix_nanos: Optional[int]
    edges_out_count: int
    edges_in_count: int
    graph: Optional[GraphEnrichment]
    speaker: Optional[str] = None

    def to_map(self) -> dict[str, Any]:
        return {
            "speaker": self.speaker,
            "memory_id": self.memory_id,
            "text": self.text,
            "matched_statements": [statement.to_map() for statement in self.matched_statements],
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
            "created_at_unix_nanos": self.created_at_unix_nanos,
            "edges": None if self.edges is None else [e.to_map() for e in self.edges],
            "contributing_retrievers": list(self.contributing_retrievers),
            "fused_score": round_f32(self.fused_score),
            "rerank_score": None if self.rerank_score is None else round_f32(self.rerank_score),
            "salience_initial": round_f32(self.salience_initial),
            "lsn": self.lsn,
            "flags": self.flags,
            "consolidated_at_unix_nanos": self.consolidated_at_unix_nanos,
            "occurred_at_unix_nanos": self.occurred_at_unix_nanos,
            "edges_out_count": self.edges_out_count,
            "edges_in_count": self.edges_in_count,
            "graph": None if self.graph is None else self.graph.to_map(),
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> MemoryResult:
        return cls(
            m["memory_id"],
            m["text"],
            [MatchedStatement.from_map(statement) for statement in m["matched_statements"]],
            None
            if m.get("matched_question") is None
            else MatchedQuestion.from_map(m["matched_question"]),
            [ExchangeMember.from_map(member) for member in m["exchange"]],
            m["similarity_score"],
            m["confidence"],
            m["salience_now"],
            _wire_enum(m["kind"], MemoryKind),
            m["space_id"],
            m["session_id"],
            m.get("session_ordinal"),
            MemoryLifecycle.from_map(m["lifecycle"]),
            Known.from_map(m["counts"], MemoryRowCounts.from_map),
            MemoryPipeline.from_map(m["pipeline"]),
            m["created_at_unix_nanos"],
            None if m["edges"] is None else [EdgeView.from_map(e) for e in m["edges"]],
            [RetrieverName.decode(r) for r in m["contributing_retrievers"]],
            m["fused_score"],
            m["rerank_score"],
            m["salience_initial"],
            m["lsn"],
            m["flags"],
            m["consolidated_at_unix_nanos"],
            m["occurred_at_unix_nanos"],
            m["edges_out_count"],
            m["edges_in_count"],
            None if m["graph"] is None else GraphEnrichment.from_map(m["graph"]),
            m["speaker"],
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
    # False when a filter, the token budget, the diversity penalty or a
    # declining lane removed a row the cell cites — "this is true and I could
    # not show you why". The shape never moves because of it. For ``PASSAGES``
    # the candidate set is itself the evidence, so any drop makes it false;
    # for ``SCALAR`` the count runs over the complete filter set, so it is
    # true; for ``EMPTY`` there is no claim and so nothing that could be
    # missing. A frame that does not carry it asserts nothing, which reads as
    # False.
    evidence_complete: bool = False
    # The memories that evidence the answer. For ``PASSAGES`` these are the
    # answer; for every claim shape they are its provenance.
    memories: list[MemoryResult] = field(default_factory=list)
    is_final: bool = False
    cumulative_count: int = 0
    estimated_remaining: Optional[int] = None
    # Per-stage read-pipeline trace, present only on the final frame and only
    # when the request set ``trace = True``; omitted from the CBOR map otherwise.
    trace: Optional[RecallTrace] = None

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
        m["memories"] = [r.to_map() for r in self.memories]
        m["is_final"] = self.is_final
        m["cumulative_count"] = self.cumulative_count
        m["estimated_remaining"] = self.estimated_remaining
        if self.trace is not None:
            m["trace"] = self.trace.to_map()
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
            "memories",
            "is_final",
            "cumulative_count",
            "estimated_remaining",
            "trace",
        )
        cell = m.get("cell")
        trace = m.get("trace")
        return cls(
            _wire_enum(m["shape"], AnswerShapeWire),
            _wire_enum(m["shape_disposition"], ShapeDispositionWire),
            m.get("empty_reason"),
            m.get("emptied_by_state"),
            None if cell is None else ResolvedCell.from_map(cell),
            [ClaimView.from_map(c) for c in m["claims"]],
            list(m["claims_next_cursor"]),
            _wire_bool(m["evidence_complete"]),
            [MemoryResult.from_map(r) for r in m["memories"]],
            m["is_final"],
            m["cumulative_count"],
            m["estimated_remaining"],
            None if trace is None else RecallTrace.from_map(trace),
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


@dataclass
class RecallTraceSpaceTip:
    """Published counts in the space's active vector segment."""

    frames: int  # u64
    rows: int  # u64

    def to_map(self) -> dict[str, Any]:
        return {"frames": self.frames, "rows": self.rows}

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> RecallTraceSpaceTip:
        return cls(m["frames"], m["rows"])


@dataclass
class RecallTraceSpaceRead:
    """What one space's semantic read did during RECALL."""

    space: bytes  # [u8; 16] without serde_bytes -> CBOR array of ints
    # Published counts when the space read began; absent if unavailable.
    tip: Optional[RecallTraceSpaceTip]
    coverage: int  # RecallTraceCoverage discriminant
    strategy: int  # RecallTraceReadStrategy discriminant
    # Frame-scan counters are absent for graph walks without a scan report.
    frames_opened: Optional[int]  # u64
    rows_scored: Optional[int]  # u64
    rows_dropped_dead: Optional[int]  # u64
    hits: int  # u64; includes repeated retrieval passes
    # Shared graph walks charge every participating space; do not sum them.
    latency_micros: int  # u64

    def to_map(self) -> dict[str, Any]:
        return {
            "space": list(self.space),
            "tip": None if self.tip is None else self.tip.to_map(),
            "coverage": self.coverage,
            "strategy": self.strategy,
            "frames_opened": self.frames_opened,
            "rows_scored": self.rows_scored,
            "rows_dropped_dead": self.rows_dropped_dead,
            "hits": self.hits,
            "latency_micros": self.latency_micros,
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> RecallTraceSpaceRead:
        tip = m.get("tip")
        return cls(
            bytes(m["space"]),
            None if tip is None else RecallTraceSpaceTip.from_map(tip),
            _wire_enum(m["coverage"], RecallTraceCoverage),
            _wire_enum(m["strategy"], RecallTraceReadStrategy),
            m.get("frames_opened"),
            m.get("rows_scored"),
            m.get("rows_dropped_dead"),
            m["hits"],
            m["latency_micros"],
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
            _wire_enum(m["status"], RecallTraceRetrieverStatus),
            m["status_detail"],
            m["latency_ms"],
            m["candidate_count"],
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
        return cls(m["item_id"], m["kind"], m["text"], m["score"])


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
        return cls(_wire_enum(m["kind"], RankedItemKindWire), m["id"])


@dataclass
class RecallTraceFilterChain:
    """Survivor counts after each step of the RECALL filter chain."""

    before: int
    after_type: int
    after_temporal: int
    after_confidence: int
    after_tombstone: int
    after_supersession: int
    after_as_of: int
    after_limit: int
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
    dropped_by_limit: list[RecallTraceDroppedId] = field(default_factory=list)

    def to_map(self) -> dict[str, Any]:
        return {
            "before": self.before,
            "after_type": self.after_type,
            "after_temporal": self.after_temporal,
            "after_confidence": self.after_confidence,
            "after_tombstone": self.after_tombstone,
            "after_supersession": self.after_supersession,
            "after_as_of": self.after_as_of,
            "after_limit": self.after_limit,
            "dropped_by_type": list(self.dropped_by_type),
            "dropped_by_temporal": list(self.dropped_by_temporal),
            "dropped_by_confidence": list(self.dropped_by_confidence),
            "dropped_by_tombstone": list(self.dropped_by_tombstone),
            "dropped_by_supersession": [d.to_map() for d in self.dropped_by_supersession],
            "dropped_by_as_of": [d.to_map() for d in self.dropped_by_as_of],
            "dropped_by_limit": [d.to_map() for d in self.dropped_by_limit],
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> RecallTraceFilterChain:
        return cls(
            m["before"],
            m["after_type"],
            m["after_temporal"],
            m["after_confidence"],
            m["after_tombstone"],
            m["after_supersession"],
            m["after_as_of"],
            m["after_limit"],
            list(m.get("dropped_by_type", [])),
            list(m.get("dropped_by_temporal", [])),
            list(m.get("dropped_by_confidence", [])),
            list(m.get("dropped_by_tombstone", [])),
            [RecallTraceDroppedId.from_map(d) for d in m.get("dropped_by_supersession", [])],
            [RecallTraceDroppedId.from_map(d) for d in m.get("dropped_by_as_of", [])],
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
            m["applied"],
            m["candidates"],
            m["latency_ms"],
            list(m.get("before_order", [])),
            list(m.get("after_order", [])),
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
            m["memory_id"],
            m["rrf_score"],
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
    """Query-embedding cost for one traced RECALL. Neither figure states
    whether the embedding was served from a cache."""

    cue_latency_ms: float  # f64
    query_latency_ms: float  # f64
    # The query vector is the cue vector, so the query side embedded nothing
    # and ``query_latency_ms`` is 0.0.
    query_reused_cue: bool
    # The query embed was still open at the deployment's hedge delay and sent
    # its one duplicate request; ``query_latency_ms`` covers both. Absent from
    # the wire when false.
    query_hedge_fired: bool = False
    # The query vector came from the hedge rather than the first request.
    # Never true unless ``query_hedge_fired`` is. Absent from the wire when
    # false.
    query_hedge_won: bool = False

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
        return m

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> RecallTraceEmbed:
        return cls(
            m["cue_latency_ms"],
            m["query_latency_ms"],
            m["query_reused_cue"],
            m.get("query_hedge_fired", False),
            m.get("query_hedge_won", False),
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
            list(m["graph_only"]),
            [RecallTraceStatementSource.from_map(s) for s in m["statement_sourced"]],
            [RecallTraceProjectorDrop.from_map(d) for d in m["projector_dropped"]],
            list(m["order_into_resolution"]),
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
        return cls(m["memory_id"], bytes(m["statement_id"]), m["fused_rank"], m["fused_score"])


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
        return cls(RecallTraceDroppedId.from_map(m["item"]), m["cause"])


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


@dataclass
class RecallTraceGap:
    """One row the answer cites that the caller did not receive."""

    item: RecallTraceDroppedId
    # A ``RecallTraceDropReason`` discriminant, and None when no stage
    # recorded the removal: the lanes never surfaced the row, which the
    # per-stage counts say and the ledger cannot attribute.
    reason: Optional[int]

    def to_map(self) -> dict[str, Any]:
        return {"item": self.item.to_map(), "reason": self.reason}

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> RecallTraceGap:
        return cls(RecallTraceDroppedId.from_map(m["item"]), m["reason"])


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
        return cls(m["outcome"], [RecallTraceGap.from_map(g) for g in m["gaps"]])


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


@dataclass
class RecallTraceDiagnostics:
    lexical_terms: list[str]
    scorer_promotions: list[RecallTraceScorerPromotion]
    scores: list[RecallTraceScore]
    graph_seed_ids: list[int]
    graph_peer_ids: list[int]
    graph_truncations: int

    @classmethod
    def from_map(cls, data: dict[str, Any]) -> RecallTraceDiagnostics:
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
        }


@dataclass
class RecallTraceOccurrence:
    seeds: int
    admissions: int
    visited: int
    cap: Optional[str]

    @classmethod
    def from_map(cls, data: dict[str, Any]) -> RecallTraceOccurrence:
        return cls(data["seeds"], data["admissions"], data["visited"], data["cap"])

    def to_map(self) -> dict[str, Any]:
        return {
            "seeds": self.seeds,
            "admissions": self.admissions,
            "visited": self.visited,
            "cap": self.cap,
        }


@dataclass
class RecallTrace:
    """Per-stage observability for one RECALL (surfaced on the final frame when the request set ``trace = True``): the retriever lanes, the filter chain, the rerank outcome, total latency (ms), the assembly stage, the resolution gaps, and the query-embedding cost."""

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

    def to_map(self) -> dict[str, Any]:
        return {
            "occurrence": self.occurrence.to_map(),
            "retrievers": [r.to_map() for r in self.retrievers],
            "space_reads": [r.to_map() for r in self.space_reads],
            "filter_chain": self.filter_chain.to_map(),
            "rerank": None if self.rerank is None else self.rerank.to_map(),
            "total_latency_ms": mark_f64(self.total_latency_ms),
            "fusion": None if self.fusion is None else self.fusion.to_map(),
            "assembly": self.assembly.to_map(),
            "resolution": self.resolution.to_map(),
            "embed": self.embed.to_map(),
            "diagnostics": self.diagnostics.to_map(),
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
            total_latency_ms=m["total_latency_ms"],
            fusion=None if fusion is None else RecallTraceFusion.from_map(fusion),
            assembly=RecallTraceAssembly.from_map(m["assembly"]),
            resolution=RecallTraceResolution.from_map(m["resolution"]),
            embed=RecallTraceEmbed.from_map(m["embed"]),
            diagnostics=RecallTraceDiagnostics.from_map(m["diagnostics"]),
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

    @property
    def is_empty(self) -> bool:
        """True when the answer carried neither a claim nor a memory.

        Not the same question as :meth:`is_explicitly_empty`: this one asks
        whether anything came back, that one asks whether the engine looked at
        a cell and found no current claim."""
        return not self.claims and not self.memories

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
            m["memory_id"],
            m["mode"],
            m["txn_id"],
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
            m["memory_id"], m["was_already_forgotten"], m["edges_removed"], m.get("restore_until")
        )


# ===========================================================================
# MEMORY_LIST.
# ===========================================================================


def _wire_choice(value: str, choices: tuple[str, ...]) -> str:
    if value not in choices:
        raise ValueError(f"unknown wire discriminant {value!r}")
    return value


_MEMORY_PIPELINE_STAGES = (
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
            statements=m["statements"],
            entities=m["entities"],
            people=m["people"],
            relations=m["relations"],
            links_in=m["links_in"],
            links_out=m["links_out"],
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
    created_from: Optional[int] = None
    created_to: Optional[int] = None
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
            m["entity"] = list(self.entity)
        if self.session is not None:
            m["session"] = self.session
        if self.ids:
            m["ids"] = list(self.ids)
        if self.created_from is not None:
            m["created_from"] = self.created_from
        if self.created_to is not None:
            m["created_to"] = self.created_to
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
            "created_from",
            "created_to",
            "act_as",
        )
        pipeline = m.get("pipeline")
        entity = m.get("entity")
        act_as = m.get("act_as")
        return cls(
            sort=_wire_enum(m["sort"], MemoryListSort),
            dir=_wire_enum(m["dir"], MemoryListDir),
            limit=m["limit"],
            cursor=bytes(m["cursor"]),
            kinds=[_wire_enum(v, MemoryKind) for v in m["kinds"]],
            q=m.get("q"),
            state=MemoryLifecycleState(m.get("state", "current")),
            pipeline=None
            if pipeline is None
            else _wire_choice(pipeline, ("settled", "processing", "failed")),
            speaker=m.get("speaker"),
            entity=None if entity is None else _wire_uuid(bytes(entity), "entity"),
            session=m.get("session"),
            ids=[_wire_uint(v, "memory_id", 128) for v in m.get("ids", [])],
            created_from=m.get("created_from"),
            created_to=m.get("created_to"),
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
            key_id=None if m.get("key_id") is None else _wire_uuid(m["key_id"], "key_id"),
        )


@dataclass
class MemoryListItem:
    memory_id: int
    space_id: bytes
    session_id: int
    session_ordinal: Optional[int]
    speaker: Optional[str]
    text: str
    kind: int
    lifecycle: MemoryLifecycle
    created_at_unix_nanos: int
    occurred_at_unix_nanos: int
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
            "created_at_unix_nanos": self.created_at_unix_nanos,
            "occurred_at_unix_nanos": self.occurred_at_unix_nanos,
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
        return cls(
            memory_id=_wire_uint(m["memory_id"], "memory_id", 128),
            space_id=_wire_uuid(m["space_id"], "space_id"),
            session_id=m["session_id"],
            session_ordinal=m.get("session_ordinal"),
            speaker=m.get("speaker"),
            text=m["text"],
            kind=m["kind"],
            lifecycle=MemoryLifecycle.from_map(m["lifecycle"]),
            created_at_unix_nanos=m["created_at_unix_nanos"],
            occurred_at_unix_nanos=m["occurred_at_unix_nanos"],
            salience_now=m["salience_now"],
            salience_initial=m["salience_initial"],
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
            next_cursor=bytes(m["next_cursor"]),
            total=MemoryListTotal.from_map(m["total"]),
            scanned_through=m.get("scanned_through"),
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
            m.get("at"),
            _wire_choice(m["cause"], _MEMORY_PIPELINE_CAUSES) if state == "failed" else None,
        )


@dataclass
class MemoryPipelineDetail:
    settled: bool
    stages: list[MemoryPipelineStageRecord]

    def to_map(self) -> dict[str, Any]:
        return {
            "settled": self.settled,
            "stages": [stage.to_map() for stage in self.stages],
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> MemoryPipelineDetail:
        return cls(
            settled=_wire_bool(m["settled"]),
            stages=[MemoryPipelineStageRecord.from_map(stage) for stage in m["stages"]],
        )


@dataclass
class MemoryGetResponse:
    memory: MemoryListItem
    text_len: int
    lsn: int
    stored_at: int
    pipeline: Known[MemoryPipelineDetail]
    occurred_at: Optional[int] = None
    supersedes: Optional[int] = None
    superseded_by: Optional[int] = None

    def to_map(self) -> dict[str, Any]:
        m: dict[str, Any] = {}
        m["memory"] = self.memory.to_map()
        m["text_len"] = self.text_len
        m["lsn"] = self.lsn
        if self.occurred_at is not None:
            m["occurred_at"] = self.occurred_at
        m["stored_at"] = self.stored_at
        if self.supersedes is not None:
            m["supersedes"] = self.supersedes
        if self.superseded_by is not None:
            m["superseded_by"] = self.superseded_by
        m["pipeline"] = self.pipeline.to_map()
        return m

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> MemoryGetResponse:
        return cls(
            memory=MemoryListItem.from_map(m["memory"]),
            text_len=m["text_len"],
            lsn=m["lsn"],
            occurred_at=m.get("occurred_at"),
            stored_at=m["stored_at"],
            supersedes=m.get("supersedes"),
            superseded_by=m.get("superseded_by"),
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
            limit=m.get("limit"),
            min_score=m.get("min_score"),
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
            score=m["score"],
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


# ===========================================================================
# Memory history, related groups and lifecycle writes.
# ===========================================================================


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
            cursor=bytes(_wire_uint(byte, "cursor", 8) for byte in m.get("cursor", [])),
            act_as=None if m.get("act_as") is None else ActAs.from_map(_as_map(m["act_as"])),
        )


@dataclass
class MemoryHistoryEntry:
    at: int
    change: MemoryHistoryKind
    object_id: bytes | None = None
    by_memory: int | None = None
    actor: bytes | None = None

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
        return m

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> MemoryHistoryEntry:
        return cls(
            at=_wire_uint(m["at"], "at", 64),
            change=MemoryHistoryKind(m["change"]),
            object_id=None
            if m.get("object_id") is None
            else _wire_uuid(m["object_id"], "object_id"),
            by_memory=None
            if m.get("by_memory") is None
            else _wire_uint(m["by_memory"], "by_memory", 128),
            actor=None if m.get("actor") is None else _wire_uuid(m["actor"], "actor"),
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
            next_cursor=bytes(
                _wire_uint(byte, "next_cursor", 8) for byte in m.get("next_cursor", [])
            ),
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
            cursor=bytes(_wire_uint(byte, "cursor", 8) for byte in m.get("cursor", [])),
            act_as=None if m.get("act_as") is None else ActAs.from_map(_as_map(m["act_as"])),
        )


@dataclass
class MemoryRelatedItem:
    memory: MemoryListItem
    via: bytes | None = None

    def to_map(self) -> dict[str, Any]:
        m: dict[str, Any] = {
            "memory": self.memory.to_map(),
        }
        if self.via is not None:
            m["via"] = self.via
        return m

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> MemoryRelatedItem:
        return cls(
            memory=MemoryListItem.from_map(_as_map(m["memory"])),
            via=None if m.get("via") is None else _wire_uuid(m["via"], "via"),
        )


@dataclass
class MemoryRelatedGroup:
    group: MemoryRelatedGroupKind
    count: int
    items: list[MemoryRelatedItem]
    next_cursor: bytes = b""

    def to_map(self) -> dict[str, Any]:
        m: dict[str, Any] = {
            "group": self.group.value,
            "count": self.count,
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
            items=[MemoryRelatedItem.from_map(_as_map(item)) for item in m["items"]],
            next_cursor=bytes(
                _wire_uint(byte, "next_cursor", 8) for byte in m.get("next_cursor", [])
            ),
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
    memory_id: int
    text: str
    session_id: int
    speaker: str | None = None
    occurred_at_unix_nanos: int | None = None
    act_as: ActAs | None = None

    def to_map(self) -> dict[str, Any]:
        m: dict[str, Any] = {
            "memory_id": self.memory_id,
            "text": self.text,
        }
        if self.speaker is not None:
            m["speaker"] = self.speaker
        m["session_id"] = self.session_id
        if self.occurred_at_unix_nanos is not None:
            m["occurred_at_unix_nanos"] = self.occurred_at_unix_nanos
        if self.act_as is not None:
            m["act_as"] = self.act_as.to_map()
        return m

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> MemorySupersedeRequest:
        _closed_map(
            m, "memory_id", "text", "session_id", "speaker", "occurred_at_unix_nanos", "act_as"
        )
        return cls(
            memory_id=_lifecycle_memory_id(m["memory_id"]),
            text=m["text"],
            session_id=_wire_uint(m["session_id"], "session_id", 64),
            speaker=m.get("speaker"),
            occurred_at_unix_nanos=None
            if m.get("occurred_at_unix_nanos") is None
            else _wire_uint(m["occurred_at_unix_nanos"], "occurred_at_unix_nanos"),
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
    is (0 = Entity, 1 = Statement, 2 = Memory). ``type_qname`` is the entity
    type qname (e.g. ``brain:Person``), empty for non-entity nodes."""

    id: bytes  # 16-byte byte string
    kind: int  # 0 = Entity, 1 = Statement, 2 = Memory
    label: str
    type_qname: str  # empty for non-entity nodes

    def to_map(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "kind": self.kind,
            "label": self.label,
            "type_qname": self.type_qname,
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> GraphNode:
        return cls(m["id"], _wire_enum(m["kind"], GraphNodeKindWire), m["label"], m["type_qname"])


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


@dataclass
class GraphEdge:
    """One graph edge in a GRAPH_FETCH export. ``from_id`` / ``to_id`` are
    16-byte byte-string ids; ``kind`` is the edge kind (0 = Relation, 1 = Fact,
    2 = HasStatement, 3 = Mentions). ``label`` is the predicate / relation-type
    label, empty for ``Mentions``."""

    from_id: bytes  # 16-byte byte string
    to_id: bytes  # 16-byte byte string
    kind: int  # 0 = Relation, 1 = Fact, 2 = HasStatement, 3 = Mentions
    label: str  # empty for Mentions

    def to_map(self) -> dict[str, Any]:
        return {
            "from_id": self.from_id,
            "to_id": self.to_id,
            "kind": self.kind,
            "label": self.label,
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> GraphEdge:
        return cls(m["from_id"], m["to_id"], _wire_enum(m["kind"], GraphEdgeKindWire), m["label"])


@dataclass
class GraphFetchRequest:
    """GRAPH_FETCH (``0x0163``). A paginated export of the caller's whole
    ``(namespace, space)`` typed graph as a node/edge set. The default layer is
    the concept map (entity nodes + Relation/Fact edges); ``include_statements``
    adds value-object statement nodes, ``include_memories`` adds source-memory
    nodes, ``include_memory_edges`` adds the stored memory↔memory links between
    them. ``cursor`` / ``next_cursor`` are opaque byte blobs (CBOR arrays of
    ints on the wire, not byte strings)."""

    limit: int  # u32, validated server-side to 1..=500
    cursor: bytes  # empty on first page; opaque continuation token otherwise
    include_statements: bool
    include_memories: bool
    # Stored memory↔memory edges (SimilarTo, FollowedBy, …) incident to the
    # page's memory nodes. Requires include_memories; setting it alone is
    # rejected, since the edges would have no rendered endpoints.
    include_memory_edges: bool
    include_tombstoned: bool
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
        }
        if self.act_as is not None:
            m["act_as"] = self.act_as.to_map()
        return m

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> GraphFetchRequest:
        act_as = m.get("act_as")
        return cls(
            m["limit"],
            bytes(m["cursor"]),
            m["include_statements"],
            m["include_memories"],
            m["include_memory_edges"],
            m["include_tombstoned"],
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
            bytes(m["next_cursor"]),
            m["is_final"],
        )


# ===========================================================================
# ERROR.
# ===========================================================================


class MemoryLifecycleReason(str, Enum):
    ALREADY_SUPERSEDED = "already_superseded"
    FORGOTTEN = "forgotten"
    HARD_FORGOTTEN = "hard_forgotten"
    RESTORE_WINDOW_CLOSED = "restore_window_closed"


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
            m["field"],
            m["expected"],
            m["actual"],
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
        0x0044,
        0x004B,
        0x004C,
        0x004D,
        0x004E,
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
            m["message"],
            None if m["details"] is None else ErrorDetails.from_map(m["details"]),
            m["retry_after_ms"],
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
                return int(kind["Custom"])
            raise ValueError(f"unknown statement kind {kind!r}")
        return cls._TO_BYTE[kind]


@dataclass
class StatementValue:
    """Externally-tagged scalar object value: ``{"Text": "..."}``,
    ``{"Integer": n}``, ``{"Float": f}`` (f64), ``{"Bool": b}``,
    ``{"UnixNanos": n}``, ``{"Blob": [bytes...]}`` (a Vec<u8> array).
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
        return cls(variant, value)


@dataclass
class EvidenceRef:
    """Externally-tagged evidence reference. ``Inline`` is a list of 16-byte
    byte-string memory ids; ``Overflow`` is a single 16-byte byte string.
    """

    variant: str
    value: object

    @classmethod
    def inline(cls, ids: list[bytes]) -> EvidenceRef:
        return cls("Inline", list(ids))

    @classmethod
    def overflow(cls, id_: bytes) -> EvidenceRef:
        return cls("Overflow", id_)

    def to_cbor_value(self) -> dict[str, Any]:
        if self.variant == "Inline":
            if not isinstance(self.value, (bytes, list)):
                raise TypeError(f"Inline evidence must be bytes or a list, got {type(self.value)}")
            return {"Inline": list(self.value)}
        return {"Overflow": self.value}

    @classmethod
    def from_cbor_value(cls, v: dict) -> EvidenceRef:
        ((variant, value),) = v.items()
        if variant == "Inline":
            return cls("Inline", list(value))
        return cls("Overflow", value)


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
            m["entity_type_id"],
            m["canonical_name"],
            list(m["aliases"]),
            list(m["attributes_blob"]),
            m["session_id"],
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
        return cls(m["entity_id"])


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
            m["kind"],
            m["subject"],
            m["predicate"],
            StatementObject.from_cbor_value(m["object"]),
            m["confidence"],
            EvidenceRef.from_cbor_value(m["evidence"]),
            m["extractor_id"],
            m["valid_from_unix_nanos"],
            m["valid_to_unix_nanos"],
            m["event_at_unix_nanos"],
            m["schema_version"],
            m["session_id"],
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
        return cls(m["statement_id"], m["auto_superseded"], m["chain_root"])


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

    def to_map(self) -> dict[str, Any]:
        m: dict[str, Any] = {
            "relation_type": self.relation_type,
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
            m["relation_type"],
            m["from_entity"],
            m["to_entity"],
            list(m["properties_blob"]),
            EvidenceRef.from_cbor_value(m["evidence"]),
            m["extractor_id"],
            m["confidence"],
            m["valid_from_unix_nanos"],
            m["valid_to_unix_nanos"],
            m["session_id"],
            None if act_as is None else ActAs.from_map(act_as),
        )


@dataclass
class RelationCreateResponse:
    """RELATION_CREATE_RESP (``0x01D0``). The new relation's id."""

    relation_id: bytes

    def to_map(self) -> dict[str, Any]:
        return {"relation_id": self.relation_id}

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> RelationCreateResponse:
        return cls(m["relation_id"])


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
            m["schema_document"],
            m["dry_run"],
            None if act_as is None else ActAs.from_map(act_as),
            m["scope"],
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
        return cls(m["code"], m["message"], m["line"], m["column"], m["length"], m["severity"])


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
            m["namespace"],
            m["target_kind"],
            m["target_name"],
            m["force"],
            None if act_as is None else ActAs.from_map(act_as),
            m["scope"],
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
            m["namespace"],
            m["schema_version"],
            m["target_kind"],
            m["target_name"],
            m["dropped"],
            m["live_rows"],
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
            m["schema_document"],
            m["force_drop_existing"],
            None if act_as is None else ActAs.from_map(act_as),
            m["scope"],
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
            m["namespace"],
            m["schema_version"],
            m["dropped_count"],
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
        return cls(m["target_stream_id"], m.get("reason", "ClientUnneeded"))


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
        return cls(m["target_stream_id"], m["cancelled_at_unix_nanos"])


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
            m["namespace"],
            m["schema_version"],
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
        return cls(m["from_unix_ms"], m["to_unix_ms"])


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
        return cls(m["k"], m["semantic_weight"], m["lexical_weight"], m["graph_weight"])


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
            m["text"],
            m["entity_anchor"],
            list(m["kind_filter"]),
            list(m["predicate_filter"]),
            None if m["session_filter"] is None else list(m["session_filter"]),
            None if m["time_filter"] is None else TimeRange.from_map(m["time_filter"]),
            m["as_of_record_time_unix_nanos"],
            m["confidence_min"],
            m["include_tombstoned"],
            m["include_superseded"],
            m["limit"],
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
            m["space_id"],
            None if m["session_filter"] is None else list(m["session_filter"]),
            m["top_k"],
            m["min_confidence"],
            list(m["categories"]),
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
            m["system_block"],
            list(m["statement_ids"]),
            m["total_candidates"],
            m["trimmed_by_budget"],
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
            m["source"],
            m["target"],
            m["kind"],
            m["weight"],
            m["txn_id"],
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
            m["source"],
            m["target"],
            m["kind"],
            m["weight"],
            m["created_at_unix_nanos"],
            m["already_existed"],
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
            m["source"],
            m["target"],
            m["kind"],
            m["txn_id"],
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
        return cls(m["source"], m["target"], m["kind"], m["removed"])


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
        return cls(m["max_steps"], m["max_wall_time_ms"], m["max_branches_explored"])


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
            m["strategy_hint"],
            None if m["session_filter"] is None else list(m["session_filter"]),
            m["txn_id"],
            bool(m.get("trace", False)),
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
            m["step_index"],
            m["memory_id"],
            m["text"],
            TransitionKind.from_cbor_value(m["transition_kind"]),
            m["confidence"],
            m["estimated_distance_to_goal"],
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
            m["is_final"],
            m["plan_status"],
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
            m["memory_id"],
            m["text"],
            m["direction"],
            m["depth"],
            m["parent_edge"],
            m["alignment_score"],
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
        return cls(m["memory_id"], m["text"], m["included_in_result"])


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
            m["depth"],
            m["confidence_threshold"],
            None if m["session_filter"] is None else list(m["session_filter"]),
            m["max_inferences"],
            m["budget_wall_time_ms"],
            m["txn_id"],
            bool(m.get("trace", False)),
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
            m["step_index"],
            m["claim"],
            list(m["supporting_memories"]),
            list(m["contradicting_memories"]),
            m["confidence"],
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
            m["is_final"],
            m["reason_status"],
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
        return cls(m["memory_id"], m["text"], m["score"])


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
            list(m["undetermined"]),
            list(m["unrelated"]),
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
            m["memory_id"],
            m["text"],
            m["edge_kind"],
            m["depth"],
            m["from_memory_id"],
            m["raw_score"],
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
        return cls(m["memory_id"], m["text"])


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
        return cls(m["memory_id"], m["text"], m["score"])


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
            m["memory_id"],
            m["text"],
            m["base_similarity"],
            m["decay"],
            m["weight_product"],
            m["alignment"],
            m["analogical_fit"],
            m["final_score"],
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
        return cls(m["computed"], m["skipped_reason"])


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
    # Delegation is fixed at begin and applies to the whole txn; TXN_COMMIT
    # carries no act_as of its own. Omitted from the CBOR map when None so the
    # common single-tenant path stays byte-identical.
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
        act_as = m.get("act_as")
        return cls(
            m["txn_id"],
            m["timeout_seconds"],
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
        return cls(m["txn_id"], m["timeout_seconds"], m["started_at_unix_nanos"])


@dataclass
class TxnCommitRequest:
    """TXN_COMMIT (``0x0041``). Commit the transaction with the given id."""

    txn_id: bytes

    def to_map(self) -> dict[str, Any]:
        return {"txn_id": self.txn_id}

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> TxnCommitRequest:
        return cls(m["txn_id"])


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
        return cls(m["txn_id"], m["committed_at_unix_nanos"], m["operations_applied"])


@dataclass
class TxnAbortRequest:
    """TXN_ABORT (``0x0042``). Abort the transaction with the given id."""

    txn_id: bytes

    def to_map(self) -> dict[str, Any]:
        return {"txn_id": self.txn_id}

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> TxnAbortRequest:
        return cls(m["txn_id"])


@dataclass
class TxnAbortResponse:
    """TXN_ABORT_RESP (``0x00C2``). The transaction id and how many operations were discarded."""

    txn_id: bytes
    operations_discarded: int

    def to_map(self) -> dict[str, Any]:
        return {"txn_id": self.txn_id, "operations_discarded": self.operations_discarded}

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> TxnAbortResponse:
        return cls(m["txn_id"], m["operations_discarded"])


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
    STAGE_COMPLETED = 27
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


class StageOutcome:
    """The result of a write-pipeline background stage, as its on-wire integer discriminant."""

    OK = 0
    EMPTY = 1
    FAILED = 2


class StageAuditStatus:
    """The audit disposition of an extractor stage, as its on-wire integer discriminant."""

    SUCCEEDED = 0
    PARTIALLY_APPLIED = 1
    FAILED = 2
    SKIPPED = 3


@dataclass
class StageAutoEdgePayload:
    """Auto-edge stage detail: how many edges the stage wrote."""

    edges_written: int

    def to_map(self) -> dict[str, Any]:
        return {"edges_written": self.edges_written}

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> StageAutoEdgePayload:
        return cls(m["edges_written"])


@dataclass
class StageTemporalEdgePayload:
    """Temporal-edge stage detail: how many edges the stage wrote."""

    edges_written: int

    def to_map(self) -> dict[str, Any]:
        return {"edges_written": self.edges_written}

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> StageTemporalEdgePayload:
        return cls(m["edges_written"])


@dataclass
class StageExtractorPayload:
    """Extractor stage detail: what the extraction yielded, what it threw away,
    the audit status, and any error message.

    ``dropped_count`` is the denominator the three counts lack — they are
    survivors, so two statements out of two and two out of nine are otherwise
    indistinguishable. ``undeclared_entity_count`` is the entity half of the
    same question, and means something only alongside ``has_active_schema``:
    a schema is an optional add-on, so with none declared there is no
    vocabulary to be outside of.
    """

    entity_count: int
    statement_count: int
    relation_count: int
    dropped_count: int
    contradiction_count: int
    undeclared_entity_count: int
    has_active_schema: bool
    audit_status: int
    error_message: str

    def to_map(self) -> dict[str, Any]:
        return {
            "entity_count": self.entity_count,
            "statement_count": self.statement_count,
            "relation_count": self.relation_count,
            "dropped_count": self.dropped_count,
            "contradiction_count": self.contradiction_count,
            "undeclared_entity_count": self.undeclared_entity_count,
            "has_active_schema": self.has_active_schema,
            "audit_status": self.audit_status,
            "error_message": self.error_message,
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> StageExtractorPayload:
        return cls(
            m["entity_count"],
            m["statement_count"],
            m["relation_count"],
            m["dropped_count"],
            m["contradiction_count"],
            m["undeclared_entity_count"],
            m["has_active_schema"],
            m["audit_status"],
            m["error_message"],
        )


@dataclass
class StagePayload:
    """Externally-tagged per-stage detail: ``{"AutoEdge": {...}}`` /
    ``{"TemporalEdge": {...}}`` / ``{"Extractor": {...}}``.
    """

    variant: str
    # The nested event/stage dataclass; every one of them renders via `to_map`.
    value: _WirePayload

    def to_cbor_value(self) -> dict[str, Any]:
        return {self.variant: self.value.to_map()}

    @classmethod
    def from_cbor_value(cls, v: dict) -> StagePayload:
        ((variant, value),) = v.items()
        if variant == "AutoEdge":
            return cls("AutoEdge", StageAutoEdgePayload.from_map(value))
        if variant == "TemporalEdge":
            return cls("TemporalEdge", StageTemporalEdgePayload.from_map(value))
        if variant == "Extractor":
            return cls("Extractor", StageExtractorPayload.from_map(value))
        raise ValueError(f"unknown stage payload variant {variant!r}")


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
        return cls(m["reference_memory_id"], m["threshold"])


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
            None if m["session_filter"] is None else list(m["session_filter"]),
            None if m["kinds"] is None else list(m["kinds"]),
            None if m["similar_to"] is None else SimilarityFilter.from_map(m["similar_to"]),
            None if m["spaces"] is None else list(m["spaces"]),
            None if m.get("memory_ids") is None else list(m["memory_ids"]),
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
        return cls(m["generation"], m["position"])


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
        "history_changed",
    ]
    obligation: LifecycleObligation | None = None
    count: int | None = None
    replacement: LifecycleObligation | None = None
    stage: LifecycleStage | None = None
    cause: LifecycleFailureCause | None = None
    ordinal: int | None = None

    def to_map(self) -> dict[str, Any]:
        m: dict[str, Any] = {"state": self.state}
        if self.obligation is not None:
            m["obligation"] = self.obligation.to_map()
        if self.count is not None:
            m["count"] = self.count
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
        if state == "failed":
            return cls(
                state,
                stage=LifecycleStage(_wire_uint(m["stage"], "stage", 8)),
                cause=LifecycleFailureCause(_wire_uint(m["cause"], "cause", 8)),
            )
        if state in ("queued", "started", "retrying", "completed", "skipped", "replaced"):
            obligation = LifecycleObligation.from_map(_as_map(m["obligation"]))
            if state == "completed":
                return cls(state, obligation, count=_wire_uint(m["count"], "count"))
            if state == "replaced":
                return cls(
                    state,
                    obligation,
                    replacement=LifecycleObligation.from_map(_as_map(m["replacement"])),
                )
            return cls(state, obligation)
        raise ValueError(f"unknown lifecycle state {state!r}")


_JournalEventTag = Literal["lifecycle", "lagged", "superseded", "restored", "forgotten"]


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


_JournalEvent = Union[LifecycleEvent, LaggedEvent, SupersededEvent, RestoredEvent, ForgottenEvent]
_JOURNAL_EVENTS: dict[int, type[_JournalEvent]] = {
    EventType.LIFECYCLE: LifecycleEvent,
    EventType.LAGGED: LaggedEvent,
    EventType.SUPERSEDED: SupersededEvent,
    EventType.RESTORED: RestoredEvent,
    EventType.FORGOTTEN: ForgottenEvent,
}


def _decode_journal(event_type: int, value: object) -> _JournalEvent | None:
    expected = _JOURNAL_EVENTS.get(event_type)
    if expected is None and value is None:
        return None
    if expected is not None:
        journal = _as_map(value)
        if journal["type"] == expected.type:
            return expected.from_map(_as_map(journal["data"]))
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
            include_history=m["include_history"],
            max_inflight=m["max_inflight"],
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
            m["from_kind"],
            m["from_id"],
            m["to_kind"],
            m["to_id"],
            m["edge_kind_tag"],
            m["edge_kind_byte"],
            m["relation_type_id"],
            m["weight"],
            m["relation_id"],
            m["superseded_relation_id"],
            m["origin"],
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
        return cls(m["entity_id"], m["entity_type_id"], m["canonical_name"])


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
            m["entity_id"],
            m["entity_type_id"],
            m.get("canonical_name"),
            m["embedding_version_changed"],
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
            m["entity_id"],
            m.get("old_canonical_name"),
            m.get("new_canonical_name"),
            m["old_moved_to_alias"],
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
            m["survivor"],
            m["merged"],
            m["audit_id"],
            m["confidence"],
            m["statements_rerouted"],
            m["relations_rerouted"],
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
        return cls(m["restored_entity_id"], m["from_survivor"], m["audit_id"])


@dataclass
class EntityTombstonedEvent:
    """Graph event body for an entity tombstone: the entity id and the reason."""

    entity_id: bytes
    reason: str

    def to_map(self) -> dict[str, Any]:
        return {"entity_id": self.entity_id, "reason": self.reason}

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> EntityTombstonedEvent:
        return cls(m["entity_id"], m["reason"])


@dataclass
class StatementCreatedEvent:
    """Graph event body for a statement creation: id, kind, subject, predicate, and confidence."""

    statement_id: bytes
    kind: int  # 1=Fact, 2=Preference, 3=Event
    subject: bytes
    predicate: str
    confidence: float  # f32

    def to_map(self) -> dict[str, Any]:
        return {
            "statement_id": self.statement_id,
            "kind": self.kind,
            "subject": self.subject,
            "predicate": self.predicate,
            "confidence": round_f32(self.confidence),
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> StatementCreatedEvent:
        return cls(m["statement_id"], m["kind"], m["subject"], m["predicate"], m["confidence"])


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
        return cls(m["old_statement_id"], m["new_statement_id"], m["chain_root"])


@dataclass
class StatementTombstonedEvent:
    """Graph event body for a statement tombstone: the statement id and the reason."""

    statement_id: bytes
    reason: str

    def to_map(self) -> dict[str, Any]:
        return {"statement_id": self.statement_id, "reason": self.reason}

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> StatementTombstonedEvent:
        return cls(m["statement_id"], m["reason"])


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
        return cls(m["relation_id"], m["relation_type"], m["from"], m["to"])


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
        return cls(m["old_relation_id"], m["new_relation_id"])


@dataclass
class RelationTombstonedEvent:
    """Graph event body for a relation tombstone: the relation id and the reason."""

    relation_id: bytes
    reason: str

    def to_map(self) -> dict[str, Any]:
        return {"relation_id": self.relation_id, "reason": self.reason}

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> RelationTombstonedEvent:
        return cls(m["relation_id"], m["reason"])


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
        return cls(m["namespace"], m["from_version"], m["to_version"])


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
    """SUBSCRIBE_EVENT (``0x00B0``). One pushed event: the event type and core memory fields, plus the optional graph, edge, or stage payload for typed-graph and pipeline events."""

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
    stage_kind: Optional[int]
    stage_outcome: Optional[int]
    stage_payload: Optional[StagePayload]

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
                "stage_kind": self.stage_kind,
                "stage_outcome": self.stage_outcome,
                "stage_payload": (
                    None if self.stage_payload is None else self.stage_payload.to_cbor_value()
                ),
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
            m["text"],
            m["kind"],
            m["salience"],
            _wire_uint(m["timestamp_unix_nanos"], "timestamp_unix_nanos"),
            _wire_uint(m["lsn"], "lsn"),
            None
            if m["graph_payload"] is None
            else GraphEventPayload.from_cbor_value(m["graph_payload"]),
            None if m["edge_payload"] is None else EdgeEventPayload.from_map(m["edge_payload"]),
            m["stage_kind"],
            m["stage_outcome"],
            None
            if m["stage_payload"] is None
            else StagePayload.from_cbor_value(m["stage_payload"]),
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
        return cls(m["target_stream_id"])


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
            m["rerank"],
            m["llm_extractor"],
            m["classifier_extractor"],
            m["pattern_extractor"],
            list(m["schema_namespaces"]),
            m["vector_dim"],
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


@dataclass
class ExtractorListRequest:
    """EXTRACTOR_LIST (``0x0124``). Every extractor registered for the
    effective namespace is returned. Extraction is always-on; this is
    read-only introspection with no runtime enable/disable. Encodes as a CBOR
    map — empty when no ``act_as`` selector is set, matching every other
    request body."""

    # Effective identity this listing runs as. Omitted from the CBOR map
    # when None so the common single-tenant path stays byte-identical.
    act_as: Optional[ActAs] = None

    def to_map(self) -> dict[str, Any]:
        m: dict[str, Any] = {}
        if self.act_as is not None:
            m["act_as"] = self.act_as.to_map()
        return m

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> ExtractorListRequest:
        act_as = m.get("act_as")
        return cls(None if act_as is None else ActAs.from_map(act_as))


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
            m["extractor_id"],
            m["namespace"],
            m["name"],
            m["kind"],
            m["schema_version"],
            m["created_at_unix_nanos"],
        )


@dataclass
class ExtractorListResponseFrame:
    """EXTRACTOR_LIST_RESP (``0x01A4``). A single-frame snapshot (a
    later cut may split into streaming), carrying the registered extractors,
    the total count, and ``is_final`` (always ``True``)."""

    items: list[ExtractorListItem]
    total: int
    is_final: bool

    def to_map(self) -> dict[str, Any]:
        return {
            "items": [i.to_map() for i in self.items],
            "total": self.total,
            "is_final": self.is_final,
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> ExtractorListResponseFrame:
        return cls(
            [ExtractorListItem.from_map(i) for i in m["items"]],
            m["total"],
            m["is_final"],
        )


# ===========================================================================
# ENTITY_GET / ENTITY_LIST.
# ===========================================================================


@dataclass
class EntityView:
    """The full stored view of a typed-graph entity: ids, names and aliases, attributes blob, mention count, timestamps, merge target, embedding version, and flags."""

    entity_id: bytes
    entity_type_id: int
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
            m["entity_id"],
            m["entity_type_id"],
            m.get("canonical_name"),
            m.get("normalized_name"),
            list(m["aliases"]),
            list(m["attributes_blob"]),
            m["mention_count"],
            m.get("created_at_unix_nanos"),
            m.get("updated_at_unix_nanos"),
            m["merged_into"],
            m["embedding_version"],
            m["flags"],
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
            m["entity_id"],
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
    # and ``resolved_from = [A, B]``. Each id is a 16-byte ``bytes`` like every
    # other uuid in this SDK, but — unlike every other id on the wire — this
    # field carries NO ``serde_bytes`` server-side, so each id encodes as a
    # CBOR array of 16 ints (major type 4), not a byte string. So, exactly like
    # ``attributes_blob``, ``to_map`` spreads each id to a ``list[int]`` and
    # ``from_map`` reassembles the bytes.
    resolved_from: list[bytes]
    # Live entities of the caller's ``(namespace, space)`` that a merge
    # proposal pairs with ``entity``, on either side: at most 8, distinct, never
    # ``entity`` itself. A non-empty list invites ``ENTITY_MERGE``; a merge or
    # tombstone of either side removes the pair. Empty when no proposal names
    # the entity. Encoded like ``resolved_from``: each id a CBOR array of 16
    # ints.
    duplicate_candidates: list[bytes]

    def to_map(self) -> dict[str, Any]:
        return {
            "entity": self.entity.to_map(),
            "resolved_from": [list(x) for x in self.resolved_from],
            "duplicate_candidates": [list(x) for x in self.duplicate_candidates],
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> EntityGetResponse:
        return cls(
            EntityView.from_map(m["entity"]),
            [bytes(x) for x in m["resolved_from"]],
            [bytes(x) for x in m["duplicate_candidates"]],
        )


@dataclass
class EntityListRequest:
    """ENTITY_LIST (``0x0137``). Page through entities under optional name-prefix and mention-count filters, with tombstone and merge inclusion, a limit, and a cursor. An empty ``name_prefix`` and ``mention_count_min = 0`` mean no filter. ``entity_type_id`` is a required selector: ``0`` is invalid, not unset. ``limit = 0`` is rejected rather than treated as unlimited."""

    # The entity type id to enumerate. Required: listing every type at once
    # is not offered by Brain, and 0 is refused as an invalid request.
    entity_type_id: int
    name_prefix: str  # empty = no name filter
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
            m["entity_type_id"],
            m["name_prefix"],
            m["mention_count_min"],
            m["include_tombstoned"],
            m["include_merged"],
            m["limit"],
            list(m["cursor"]),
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
            list(m["next_cursor"]),
            m["cumulative_count"],
            m["is_final"],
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
            m["candidate_name"],
            m["resolution_context"],
            m["entity_type_hint"],
            m["allow_create"],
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
            m["outcome"],
            m["tier"],
            m["confidence"],
            m["resolved_entity"],
            list(m["candidate_ids"]),
            m["audit_id"],
        )


# ===========================================================================
# STATEMENT_GET / STATEMENT_LIST.
# ===========================================================================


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
    confidence: float  # f32
    evidence: EvidenceRef
    extractor_id: int
    extracted_at_unix_nanos: int
    schema_version: int
    valid_from_unix_nanos: int
    valid_to_unix_nanos: int
    event_at_unix_nanos: int
    version: int
    superseded_by: bytes
    supersedes: bytes
    chain_root: bytes
    tombstoned: bool
    tombstoned_at_unix_nanos: int
    tombstone_reason: int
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

    def to_map(self) -> dict[str, Any]:
        return {
            "statement_id": self.statement_id,
            "kind": self.kind,
            "subject": self.subject,
            "subject_pending_audit_id": self.subject_pending_audit_id,
            "predicate": self.predicate,
            "object": self.object.to_cbor_value(),
            "confidence": round_f32(self.confidence),
            "evidence": self.evidence.to_cbor_value(),
            "extractor_id": self.extractor_id,
            "extracted_at_unix_nanos": self.extracted_at_unix_nanos,
            "schema_version": self.schema_version,
            "valid_from_unix_nanos": self.valid_from_unix_nanos,
            "valid_to_unix_nanos": self.valid_to_unix_nanos,
            "event_at_unix_nanos": self.event_at_unix_nanos,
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

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> StatementView:
        return cls(
            m["statement_id"],
            m["kind"],
            m["subject"],
            m["subject_pending_audit_id"],
            m["predicate"],
            StatementObject.from_cbor_value(m["object"]),
            m["confidence"],
            EvidenceRef.from_cbor_value(m["evidence"]),
            m["extractor_id"],
            m["extracted_at_unix_nanos"],
            m["schema_version"],
            m["valid_from_unix_nanos"],
            m["valid_to_unix_nanos"],
            m["event_at_unix_nanos"],
            m["version"],
            m["superseded_by"],
            m["supersedes"],
            m["chain_root"],
            m["tombstoned"],
            m["tombstoned_at_unix_nanos"],
            m["tombstone_reason"],
            m["flags"],
            m["is_stateful"],
            m.get("state", ClaimStateWire.UNSPECIFIED),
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
            m["statement_id"],
            m["follow_supersession"],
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
        return cls(StatementView.from_map(m["statement"]), m["returned_via_supersession"])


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
            m["subject"],
            m["predicate"],
            m["kind"],
            m["min_confidence"],
            m["time_range_start_unix_nanos"],
            m["time_range_end_unix_nanos"],
            m["only_current"],
            m["include_tombstoned"],
            m["limit"],
            list(m["cursor"]),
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
            list(m["next_cursor"]),
            m["cumulative_count"],
            m["is_final"],
        )


# ===========================================================================
# RELATION_LIST_FROM / RELATION_LIST_TO.
# ===========================================================================


@dataclass
class RelationView:
    """The full stored view of a relation: type and endpoints, properties blob, evidence and confidence, validity window, supersession-chain links, and tombstone state."""

    relation_id: bytes
    chain_root: bytes
    relation_type: str
    from_entity: bytes
    to_entity: bytes
    properties_blob: list[int]  # Vec<u8> -> array of ints
    evidence: EvidenceRef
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
    flags: int

    def to_map(self) -> dict[str, Any]:
        return {
            "relation_id": self.relation_id,
            "chain_root": self.chain_root,
            "relation_type": self.relation_type,
            "from_entity": self.from_entity,
            "to_entity": self.to_entity,
            "properties_blob": list(self.properties_blob),
            "evidence": self.evidence.to_cbor_value(),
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
            "flags": self.flags,
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> RelationView:
        return cls(
            m["relation_id"],
            m["chain_root"],
            m["relation_type"],
            m["from_entity"],
            m["to_entity"],
            list(m["properties_blob"]),
            EvidenceRef.from_cbor_value(m["evidence"]),
            m["extractor_id"],
            m["extracted_at_unix_nanos"],
            m["confidence"],
            m["valid_from_unix_nanos"],
            m["valid_to_unix_nanos"],
            m["version"],
            m["superseded_by"],
            m["supersedes"],
            m["tombstoned"],
            m["tombstoned_at_unix_nanos"],
            m["flags"],
        )


@dataclass
class RelationListFromRequest:
    """RELATION_LIST_FROM (``0x0154``). Page relations outgoing from an entity under type/time filters, with superseded/tombstone toggles, a limit, and a cursor."""

    from_entity: bytes
    relation_type_filter: str  # "" = any type
    time_range_start_unix_nanos: int
    time_range_end_unix_nanos: int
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
            "time_range_start_unix_nanos": self.time_range_start_unix_nanos,
            "time_range_end_unix_nanos": self.time_range_end_unix_nanos,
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
            m["from_entity"],
            m["relation_type_filter"],
            m["time_range_start_unix_nanos"],
            m["time_range_end_unix_nanos"],
            m["include_superseded"],
            m["include_tombstoned"],
            m["limit"],
            list(m["cursor"]),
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
            [RelationView.from_map(i) for i in m["items"]],
            list(m["next_cursor"]),
            m["cumulative_count"],
            m["is_final"],
        )


@dataclass
class RelationListToRequest:
    """RELATION_LIST_TO (``0x0155``). Page relations incoming to an entity under type/time filters, with superseded/tombstone toggles, a limit, and a cursor."""

    to_entity: bytes
    relation_type_filter: str  # "" = any type
    time_range_start_unix_nanos: int
    time_range_end_unix_nanos: int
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
            "time_range_start_unix_nanos": self.time_range_start_unix_nanos,
            "time_range_end_unix_nanos": self.time_range_end_unix_nanos,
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
            m["to_entity"],
            m["relation_type_filter"],
            m["time_range_start_unix_nanos"],
            m["time_range_end_unix_nanos"],
            m["include_superseded"],
            m["include_tombstoned"],
            m["limit"],
            list(m["cursor"]),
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
            [RelationView.from_map(i) for i in m["items"]],
            list(m["next_cursor"]),
            m["cumulative_count"],
            m["is_final"],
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
        return cls(m["namespace"], m["version"], None if act_as is None else ActAs.from_map(act_as))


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
            m["namespace"],
            m["schema_version"],
            m["schema_document"],
            m["uploaded_at_unix_nanos"],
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
            m["namespace"],
            m["limit"],
            list(m["cursor"]),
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
            m["schema_version"],
            m["uploaded_at_unix_nanos"],
            m["has_source_text"],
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
            m["namespace"],
            [SchemaListItem.from_map(i) for i in m["items"]],
            m["total"],
            list(m["next_cursor"]),
            m["is_final"],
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
            m["schema_document"],
            None if act_as is None else ActAs.from_map(act_as),
            m.get("scope"),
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
            m["namespace"],
            m["would_be_version"],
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
            m["entity_id"],
            m["canonical_name"],
            list(m["aliases"]),
            list(m["attributes_blob"]),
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
            m["entity_id"],
            m["new_canonical_name"],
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
            m["survivor"],
            m["merged"],
            m["confidence"],
            m["reason"],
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
        return cls(m["audit_id"], m["grace_period_seconds"])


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
        return cls(m["merged_entity"], None if act_as is None else ActAs.from_map(act_as))


@dataclass
class EntityUnmergeResponse:
    """ENTITY_UNMERGE_RESP (``0x01B5``). The restored entity's id."""

    restored_entity_id: bytes

    def to_map(self) -> dict[str, Any]:
        return {"restored_entity_id": self.restored_entity_id}

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> EntityUnmergeResponse:
        return cls(m["restored_entity_id"])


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
            m["entity_id"],
            m["reason"],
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
        return cls(m["tombstoned_at_unix_nanos"])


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
            m["old_statement_id"],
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
        return cls(m["new_statement_id"], m["chain_root"], m["version"])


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
            m["statement_id"],
            m["reason"],
            m["reason_message"],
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
        return cls(m["tombstoned_at_unix_nanos"])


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
            m["statement_id"],
            m["reason"],
            m["reason_message"],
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
        return cls(m["retracted_at_unix_nanos"], m["will_zero_at_unix_nanos"])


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
            m["anchor_id"],
            m["include_tombstoned"],
            m["limit"],
            list(m["cursor"]),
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
            m["chain_root"],
            m["total_versions"],
            list(m["next_cursor"]),
            m["is_final"],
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
            m["survivor_statement_id"],
            m["reason_message"],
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
        return cls(m["resolved_at_unix_nanos"], m["superseded_count"])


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
            m["statement_id"],
            m["reason_message"],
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
        return cls(m["voided_at_unix_nanos"], m["reverted_valid_to_count"])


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
            m["statement_id"],
            m["new_tier"],
            m["reason_message"],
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
        return cls(m["retiered_at_unix_nanos"], m["previous_tier"])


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
            m["relation_id"],
            m["follow_supersession"],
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
        return cls(RelationView.from_map(m["relation"]), m["returned_via_supersession"])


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
            m["old_relation_id"],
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
        return cls(m["new_relation_id"], m["version"])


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
            m["relation_id"],
            m["reason"],
            m["reason_message"],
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
        return cls(m["tombstoned_at_unix_nanos"])


@dataclass
class TraversalStepWire:
    """One hop in a traversal path: the relation edge crossed and its endpoints.
    The wire keys ``from`` / ``to`` map to the ``from_`` / ``to`` attributes
    (``from`` is a Python keyword)."""

    relation_id: bytes
    from_: bytes
    to: bytes
    relation_type: str
    depth: int

    def to_map(self) -> dict[str, Any]:
        return {
            "relation_id": self.relation_id,
            "from": self.from_,
            "to": self.to,
            "relation_type": self.relation_type,
            "depth": self.depth,
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> TraversalStepWire:
        return cls(m["relation_id"], m["from"], m["to"], m["relation_type"], m["depth"])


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
    ``start_entity``. ``direction`` is outgoing/incoming/both; the bounds cap the
    search; ``time_at_unix_nanos`` walks the graph as it stood at a record
    time."""

    start_entity: bytes
    relation_types: list[str]
    direction: int  # u8
    max_depth: int
    max_nodes: int
    time_at_unix_nanos: int
    include_superseded: bool
    # Effective identity this traversal runs as. Omitted from the CBOR map when
    # None so the common single-tenant path stays byte-identical.
    act_as: Optional[ActAs] = None

    def to_map(self) -> dict[str, Any]:
        m: dict[str, Any] = {
            "start_entity": self.start_entity,
            "relation_types": list(self.relation_types),
            "direction": self.direction,
            "max_depth": self.max_depth,
            "max_nodes": self.max_nodes,
            "time_at_unix_nanos": self.time_at_unix_nanos,
            "include_superseded": self.include_superseded,
        }
        if self.act_as is not None:
            m["act_as"] = self.act_as.to_map()
        return m

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> RelationTraverseRequest:
        act_as = m.get("act_as")
        return cls(
            m["start_entity"],
            list(m["relation_types"]),
            m["direction"],
            m["max_depth"],
            m["max_nodes"],
            m["time_at_unix_nanos"],
            m["include_superseded"],
            None if act_as is None else ActAs.from_map(act_as),
        )


@dataclass
class RelationTraverseResponseFrame:
    """RELATION_TRAVERSE_RESP (``0x01D6``), one streamed frame. ``is_final``
    marks the last; ``truncated`` flags a bound was hit before the graph was
    exhausted."""

    paths: list[TraversalPathWire]
    total_paths: int
    truncated: bool
    is_final: bool

    def to_map(self) -> dict[str, Any]:
        return {
            "paths": [p.to_map() for p in self.paths],
            "total_paths": self.total_paths,
            "truncated": self.truncated,
            "is_final": self.is_final,
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> RelationTraverseResponseFrame:
        return cls(
            [TraversalPathWire.from_map(p) for p in m["paths"]],
            m["total_paths"],
            m["truncated"],
            m["is_final"],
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
        return cls(m["plan_text"], m["estimated_cost_ms"])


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
        return cls(m["trace_text"], m["total_latency_ms"])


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
            m["space"],
            m["created_at_unix_nanos"],
            m["last_active_unix_nanos"],
            m["memory_count"],
            m["session_count"],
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
        metadata = m.get("metadata")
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
            m["space"],
            m["created"],
            m["created_at_unix_nanos"],
            m["last_active_unix_nanos"],
            m["memory_count"],
            m["session_count"],
        )


@dataclass
class SpaceListRequest:
    """SPACE_LIST (``0x0071``). Lists the caller's namespace's spaces.
    ``limit == 0`` means no cap."""

    limit: int
    act_as: Optional[ActAs] = None

    def to_map(self) -> dict[str, Any]:
        m: dict[str, Any] = {"limit": self.limit}
        if self.act_as is not None:
            m["act_as"] = self.act_as.to_map()
        return m

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> SpaceListRequest:
        act_as = m.get("act_as")
        return cls(
            m["limit"],
            None if act_as is None else ActAs.from_map(act_as),
        )


@dataclass
class SpaceListResponse:
    """SPACE_LIST_RESP (``0x00F1``).

    ``cross_shard_complete`` says whether this listing covers the whole
    deployment. A shard only reads its own data, so it is True on a
    single-shard deployment and False above one, where the listing covers
    only the caller-shard's spaces until cross-shard scatter-gather lands.
    """

    spaces: list[SpaceView]
    cross_shard_complete: bool

    def to_map(self) -> dict[str, Any]:
        return {
            "spaces": [s.to_map() for s in self.spaces],
            "cross_shard_complete": self.cross_shard_complete,
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> SpaceListResponse:
        return cls(
            [SpaceView.from_map(s) for s in m["spaces"]],
            m["cross_shard_complete"],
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
        return cls(m["space"], m["existed"], m["memories_forgotten"])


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
    write_lsn: int
    member: int
    stage: LifecycleStage
    cause: LifecycleFailureCause

    def to_map(self) -> dict[str, Any]:
        return {
            "write_lsn": self.write_lsn,
            "member": self.member,
            "stage": int(self.stage),
            "cause": int(self.cause),
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> SpaceStatusFailure:
        return cls(
            _wire_uint(m["write_lsn"], "write_lsn"),
            _wire_uint(m["member"], "member", 32),
            LifecycleStage(_wire_uint(m["stage"], "stage", 8)),
            LifecycleFailureCause(_wire_uint(m["cause"], "cause", 8)),
        )


@dataclass(frozen=True)
class SpaceStatusResponse:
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
    first_failure: Optional[SpaceStatusFailure] = None
    latest_failure: Optional[SpaceStatusFailure] = None

    def to_map(self) -> dict[str, Any]:
        m = {entry.name: getattr(self, entry.name) for entry in fields(self)}
        m["first_failure"] = None if self.first_failure is None else self.first_failure.to_map()
        m["latest_failure"] = None if self.latest_failure is None else self.latest_failure.to_map()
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
            elif name == "settled":
                value = m[name]
                if type(value) is not bool:
                    raise ValueError("settled must be a boolean")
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
            return cls.unknown(m["reason"])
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
        return cls(m["records"], m["vectors"], m["lexical"], m["graph"])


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
            m["stats_epoch"],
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
            return cls(idempotency_key=m["idempotency_key"])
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
            m["session_id"],
            m["created_at_unix_nanos"],
            m["last_active_unix_nanos"],
            m["memory_count"],
            m.get("title"),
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
            m["session_id"],
            m.get("title"),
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
            m["space_id"],
            m["session_id"],
            m["created"],
            m["created_at_unix_nanos"],
            m["last_active_unix_nanos"],
            m["memory_count"],
        )


@dataclass
class SessionListRequest:
    """SESSION_LIST (``0x0074``). Lists one space's sessions newest-first.
    ``limit == 0`` means no cap."""

    limit: int
    act_as: Optional[ActAs] = None

    def to_map(self) -> dict[str, Any]:
        m: dict[str, Any] = {"limit": self.limit}
        if self.act_as is not None:
            m["act_as"] = self.act_as.to_map()
        return m

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> SessionListRequest:
        act_as = m.get("act_as")
        return cls(
            m["limit"],
            None if act_as is None else ActAs.from_map(act_as),
        )


@dataclass
class SessionListResponse:
    """SESSION_LIST_RESP (``0x00F4``). ``space_id`` is the effective space's
    derived 16-byte storage id."""

    space_id: bytes  # 16-byte byte string (derived storage id)
    sessions: list[SessionView]

    def to_map(self) -> dict[str, Any]:
        return {
            "space_id": self.space_id,
            "sessions": [s.to_map() for s in self.sessions],
        }

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> SessionListResponse:
        return cls(
            m["space_id"],
            [SessionView.from_map(s) for s in m["sessions"]],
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
            m["session_id"],
            bool(m.get("hard", False)),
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
            m["space_id"],
            m["session_id"],
            m["existed"],
            m["memories_forgotten"],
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
            m["kind"],
            m["provider"],
            m["base_url"],
            m["model"],
            m["fingerprint"],
            m["created_at_unix_nanos"],
            bool(m["inherited"]),
        )


class VerifyOutcome:
    """How a registered credential fared against its provider.

    Every value is a *successful* verification: a key the provider rejects is
    an answer, not an error.
    """

    OK = "ok"
    NO_CREDENTIAL = "no_credential"
    UNAUTHORIZED = "unauthorized"
    MODEL_UNAVAILABLE = "model_unavailable"
    UNREACHABLE = "unreachable"


@dataclass
class LlmCredentialPutRequest:
    """LLM_CREDENTIAL_PUT (``0x0076``). Register or replace this namespace's
    provider key.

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
    #: "https://acme-eu.openai.azure.example/openai/v1". Required: there is no
    #: default host, so a tenant names their own endpoint — their Azure
    #: deployment, a VPC proxy, or a public endpoint.
    base_url: str
    model: str
    api_key: str
    act_as: Optional[ActAs] = None

    def __repr__(self) -> str:
        # Hand-written so a logged request cannot carry a live provider key.
        return (
            f"LlmCredentialPutRequest(kind={self.kind!r}, "
            f"provider={self.provider!r}, base_url={self.base_url!r}, "
            f"model={self.model!r}, api_key='[redacted]')"
        )

    def to_map(self) -> dict[str, Any]:
        m: dict[str, Any] = {
            "kind": self.kind,
            "provider": self.provider,
            "base_url": self.base_url,
            "model": self.model,
            "api_key": self.api_key,
        }
        if self.act_as is not None:
            m["act_as"] = self.act_as.to_map()
        return m

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> LlmCredentialPutRequest:
        act_as = m.get("act_as")
        return cls(
            m["kind"],
            m["provider"],
            m["base_url"],
            m["model"],
            m["api_key"],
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
            m["kind"],
            m["provider"],
            m["base_url"],
            m["model"],
            m["fingerprint"],
            m["created_at_unix_nanos"],
            bool(m["replaced"]),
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
        return cls(bool(m["existed"]))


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
    :class:`VerifyOutcome`; ``detail`` carries the provider's own message on a
    failure and never key material."""

    outcome: str
    provider: Optional[str] = None
    model: Optional[str] = None
    detail: Optional[str] = None

    def to_map(self) -> dict[str, Any]:
        m: dict[str, Any] = {"outcome": self.outcome}
        if self.provider is not None:
            m["provider"] = self.provider
        if self.model is not None:
            m["model"] = self.model
        if self.detail is not None:
            m["detail"] = self.detail
        return m

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> LlmCredentialVerifyResponse:
        return cls(
            m["outcome"],
            m.get("provider"),
            m.get("model"),
            m.get("detail"),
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
            m["provider"],
            m["model"],
            m["vector_space"],
            m["fingerprint"],
            m["created_at_unix_nanos"],
            bool(m["inherited"]),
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
            m["provider"],
            m["api_key"],
            None if act_as is None else ActAs.from_map(act_as),
        )


@dataclass
class EmbedCredentialPutResponse:
    """EMBED_CREDENTIAL_PUT_RESP (``0x00FA``).

    ``model`` and ``vector_space`` report what the registry entry fixed and
    what the key was accepted against — a tenant sees what their key will be
    billed for. ``replaced`` distinguishes a first registration from a
    rotation.

    ``probe`` is one of :class:`VerifyOutcome` and says how the key fared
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
            m["provider"],
            m["model"],
            m["vector_space"],
            m["fingerprint"],
            m["created_at_unix_nanos"],
            bool(m["replaced"]),
            m["probe"],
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
        return cls(bool(m["existed"]))


@dataclass
class EntityTypeListRequest:
    """ENTITY_TYPE_LIST (``0x0139``). The entity types the caller's scope
    resolves, each with the numeric id every other entity op takes."""

    # Effective identity this listing runs as. Omitted from the CBOR map
    # when None so the common single-tenant path stays byte-identical.
    act_as: Optional[ActAs] = None

    def to_map(self) -> dict[str, Any]:
        m: dict[str, Any] = {}
        if self.act_as is not None:
            m["act_as"] = self.act_as.to_map()
        return m

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> EntityTypeListRequest:
        raw = m.get("act_as")
        return cls(ActAs.from_map(raw) if raw is not None else None)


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
            m["entity_type_id"],
            m["type_qname"],
            m["declared"],
            m["created_at_unix_nanos"],
        )


@dataclass
class EntityTypeListResponseFrame:
    """ENTITY_TYPE_LIST_RESP (``0x01B9``). Single-frame snapshot of the
    entity type registry as the caller's scope resolves it."""

    items: list[EntityTypeListItem]
    total: int

    def to_map(self) -> dict[str, Any]:
        return {"items": [i.to_map() for i in self.items], "total": self.total}

    @classmethod
    def from_map(cls, m: dict[str, Any]) -> EntityTypeListResponseFrame:
        return cls(
            [EntityTypeListItem.from_map(i) for i in m["items"]],
            m["total"],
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
            m["limit"],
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
            m["proposal_id"],
            m["source_entity"],
            m["candidate_entity"],
            m["confidence"],
            m["tier_that_proposed"],
            m["status"],
            m["proposed_at_unix_nanos"],
            m["last_recheck_confidence"],
            m["last_recheck_unix_nanos"],
            m["resolved_at_unix_nanos"],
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
            m["proposal_id"],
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
            m["proposal_id"],
            m["audit_id"],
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
            m["proposal_id"],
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
            m["proposal_id"],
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
            m["limit"],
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
            m["audit_id"],
            m["subject_id"],
            m["predicate_id"],
            list(m["contradicting_statement_ids"]),
            m["detected_at_unix_nanos"],
            m["outcome"],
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
