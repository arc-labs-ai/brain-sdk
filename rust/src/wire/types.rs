//! Wire payload structs for the handshake + the cognitive verbs + the
//! typed-graph ops the conformance corpus exercises.
//!
//! Field names, field order, and serde attributes match the server's
//! payload structs exactly, because CBOR struct encoding is field-order
//! sensitive and the corpus pins it byte-for-byte. The seam is the
//! `(struct, Option<vector>)` shape: only `EncodeVectorDirectRequest`
//! carries a trailing raw-vector section; every other payload is pure
//! CBOR.

// The types below mirror the server's wire structs one-for-one: same names,
// same field names, same order. Their documentation is the protocol itself —
// `conformance/protocol.json` carries every field's type and serde attributes,
// and the corpus pins the bytes. A doc comment on each of ~2000 fields would
// restate the field name and nothing more, and the ones that DO carry meaning
// beyond their name (written below) would be lost in the noise.
#![allow(missing_docs)]

use serde::{Deserialize, Serialize};

pub use super::{
    checked_answer::*, event_operator::*, hit_evidence::*, multihop_trace::*, recall_paths::*,
    time_window::*,
};
pub use crate::assertion_values::*;

// ===========================================================================
// Server-side request limits.
//
// This SDK does not enforce these — it encodes what the caller gives it and
// lets the server be the single authority, so a stale client cannot refuse a
// request the server would have accepted. They are published because a caller
// that wants to truncate or page *before* paying for a round-trip needs the
// number, and because these caps are new constraints rather than relaxations,
// so a request an older server accepted can now be refused.
// ===========================================================================

/// Maximum byte length of a session `title` (`SESSION_CREATE`).
///
/// A longer title is refused with `InvalidArgument`, never truncated; the
/// refusal names `"title"` in `ErrorDetails` and carries both the cap and the
/// actual length. Measured in **bytes of UTF-8, not characters** — use
/// `title.len()`, not `title.chars().count()`.
pub const SESSION_TITLE_MAX_BYTES: usize = 256;

/// Maximum number of entries in a `session_filter`.
///
/// Applies to `RECALL`, `SUBSCRIBE`, `QUERY` and `MATERIALIZE_PROCEDURAL`;
/// over the cap is `InvalidArgument` on all four. Split the filter and merge
/// the results if a caller genuinely has more sessions than this.
pub const SESSION_FILTER_MAX_ENTRIES: usize = 1024;

/// Maximum number of memory↔memory edges `MEMORY_INSPECT` returns **per
/// direction**.
///
/// Check [`MemoryInspectSection::truncated`] for a partial link section.
pub const MEMORY_INSPECT_EDGES_PER_DIRECTION_MAX: usize = 256;

/// 16-byte UUID-shaped identifier (space id, request id, txn id, …).
pub type WireUuid = [u8; 16];
/// `SessionId` on the wire — a `u64`.
pub type WireSessionId = u64;
/// Packed `MemoryId` — a `u128`.
pub type WireMemoryId = u128;
/// A time a source states, in its single ISO 8601 / EDTF form (`"T09:30"`,
/// `"2026-12-21"`, `"XXXX-03-03"`, `"T10:05/T10:19"`); a CBOR text string.
pub type StatedTime = String;

/// The exact identity of an active schema generation.
pub type SchemaGenerationId = [u8; 32];

/// Native schema identity is a CBOR byte string of exactly 32 bytes.
pub mod schema_generation_id {
    use std::fmt;

    use super::SchemaGenerationId;
    use serde::{de, Deserializer, Serializer};

    pub fn serialize<S: Serializer>(
        id: &SchemaGenerationId,
        serializer: S,
    ) -> Result<S::Ok, S::Error> {
        serializer.serialize_bytes(id)
    }

    pub fn deserialize<'de, D: Deserializer<'de>>(
        deserializer: D,
    ) -> Result<SchemaGenerationId, D::Error> {
        struct IdVisitor;

        impl de::Visitor<'_> for IdVisitor {
            type Value = SchemaGenerationId;

            fn expecting(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
                formatter.write_str("a 32-byte CBOR byte string")
            }

            fn visit_bytes<E: de::Error>(self, bytes: &[u8]) -> Result<Self::Value, E> {
                let bytes = bytes
                    .try_into()
                    .map_err(|_| E::invalid_length(bytes.len(), &self))?;
                Ok(bytes)
            }
        }

        deserializer.deserialize_bytes(IdVisitor)
    }
}
fn present_qualifier<'de, D, T>(deserializer: D) -> Result<Option<T>, D::Error>
where
    D: serde::Deserializer<'de>,
    T: Deserialize<'de>,
{
    T::deserialize(deserializer).map(Some)
}

fn validate_relation_qualifiers(
    is_relation: bool,
    polarity: Option<TracePolarity>,
    modality: Option<TraceModality>,
) -> Result<(), &'static str> {
    match (is_relation, polarity, modality) {
        (true, Some(_), Some(_)) | (false, None, None) => Ok(()),
        (true, _, _) => Err("relation edges require polarity and modality"),
        (false, _, _) => Err("only relation edges can carry polarity or modality"),
    }
}

// ===========================================================================
// Shared enums.
// ===========================================================================

/// Durable memory kind. Integer discriminant on the wire.
#[derive(
    Clone, Copy, Debug, Eq, PartialEq, serde_repr::Serialize_repr, serde_repr::Deserialize_repr,
)]
#[repr(u8)]
pub enum MemoryKindWire {
    Episodic = 0,
    Semantic = 1,
    Consolidated = 2,
}

/// Edge kind for memory-to-memory links. Integer discriminant on the wire.
#[derive(
    Clone, Copy, Debug, Eq, PartialEq, serde_repr::Serialize_repr, serde_repr::Deserialize_repr,
)]
#[repr(u8)]
pub enum EdgeKindWire {
    Caused = 0,
    FollowedBy = 1,
    DerivedFrom = 2,
    SimilarTo = 3,
    Contradicts = 4,
    Supports = 5,
    References = 6,
    PartOf = 7,
    /// The source states a newer value of a fact the target stated.
    Supersedes = 8,
    /// The target is the next memory of the source's thread: the same
    /// subject's events, the same fact, or the same relation between the same
    /// two entities.
    ContinuedBy = 9,
}

/// Soft tombstone vs. hard erase. Integer discriminant on the wire.
#[derive(
    Clone, Copy, Debug, Eq, PartialEq, serde_repr::Serialize_repr, serde_repr::Deserialize_repr,
)]
#[repr(u8)]
pub enum ForgetMode {
    Soft = 0,
    Hard = 1,
}

/// Background stage a write queues. Integer discriminant on the wire.
#[derive(
    Clone, Copy, Debug, Eq, PartialEq, serde_repr::Serialize_repr, serde_repr::Deserialize_repr,
)]
#[repr(u8)]
pub enum StageKind {
    AutoEdge = 0,
    TemporalEdge = 1,
    Extractor = 2,
    /// The memory's embedding, written after the acknowledgement. Meaning
    /// (vector) reads and similarity edges see the memory once it completes.
    Embedding = 3,
}

/// The one stored state a claim is in, as a read reports it.
///
/// A read reports a *value* only from `Current`, and a caller must still check
/// the validity window: time eligibility is not a state and is never stored,
/// so a lapsed lease and a future plan are both `Current` claims a read
/// declines to report.
///
/// `Contested` means no claim in the cell is current — the predicate's value
/// is disputed and every contesting claim comes back carrying this state. It
/// is the marker a caller needs in order to reach
/// [`StatementResolveConflictRequest`], which names the survivor by its own
/// statement id.
///
/// `Unspecified` is what a frame that does not state a claim's state decodes
/// to. It is not a state a claim can be in, and a reader must take it as
/// "this peer did not say" rather than as `Current`.
#[derive(
    Clone,
    Copy,
    Debug,
    Eq,
    PartialEq,
    Hash,
    serde_repr::Serialize_repr,
    serde_repr::Deserialize_repr,
)]
#[repr(u8)]
pub enum ClaimStateWire {
    /// Believed, and the only state a value is reported from.
    Current = 0,
    /// Another claim in the cell displaced it. Kept, because the record axis
    /// answers what was believed when.
    Superseded = 1,
    /// The cell's value is disputed and no claim in it is current.
    Contested = 2,
    /// A derived claim whose evidence set changed since it was derived, so it
    /// is not current and is pending re-derivation.
    Stale = 3,
    /// A claim whose evidence is all gone: not current, not deleted,
    /// revivable.
    Unsupported = 4,
    /// Withdrawn by an explicit operation naming it.
    Retracted = 5,
    /// Declared never to have been true, rather than to have stopped being
    /// true. A world-time read excludes the interval instead of reporting it.
    Voided = 6,
    /// No claim state was supplied.
    Unspecified = 255,
}

impl Default for ClaimStateWire {
    /// Absence of a state is `Unspecified`, never `Current`: a frame that says
    /// nothing about a claim's currency must not be read as asserting the
    /// claim is believed.
    fn default() -> Self {
        Self::Unspecified
    }
}

// ===========================================================================
// Handshake.
// ===========================================================================

/// Feature flags exchanged during the handshake.
#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct HelloCapabilities {
    pub streaming: bool,
}

/// Authentication method. Integer discriminant on the wire.
#[derive(
    Clone, Copy, Debug, Eq, PartialEq, serde_repr::Serialize_repr, serde_repr::Deserialize_repr,
)]
#[repr(u8)]
pub enum AuthMethod {
    Token = 0,
    Mtls = 1,
}

/// Credentials carried in an AUTH frame. Externally-tagged enum (CBOR
/// map keyed by the variant name), matching the server.
#[derive(Clone, Eq, PartialEq, Serialize, Deserialize)]
pub enum AuthCredentials {
    Token(Vec<u8>),
    Mtls(MtlsClaim),
}

/// Redacting `Debug`, written by hand rather than derived.
///
/// The token bytes are a live bearer credential, and this type rides inside
/// `AuthPayload` — the frame whose decode failures are the most tempting thing
/// in the protocol to log verbatim.
impl core::fmt::Debug for AuthCredentials {
    fn fmt(&self, f: &mut core::fmt::Formatter<'_>) -> core::fmt::Result {
        match self {
            AuthCredentials::Token(_) => f.debug_tuple("Token").field(&"[redacted]").finish(),
            AuthCredentials::Mtls(claim) => f.debug_tuple("Mtls").field(claim).finish(),
        }
    }
}

/// mTLS claim accompanying an mTLS auth.
#[derive(Clone, Eq, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct MtlsClaim {
    #[serde(with = "serde_bytes")]
    pub cert_fingerprint: [u8; 32],
    pub asserted_subject: String,
}

/// Redacting `Debug`, written by hand rather than derived.
///
/// The client asserts this fingerprint rather than proving it, so the value
/// authenticates on its own and is credential material here whatever it is
/// elsewhere. The asserted subject stays visible: it is the part an operator
/// needs in order to tell two claims apart.
impl core::fmt::Debug for MtlsClaim {
    fn fmt(&self, f: &mut core::fmt::Formatter<'_>) -> core::fmt::Result {
        f.debug_struct("MtlsClaim")
            .field("cert_fingerprint", &"[redacted]")
            .field("asserted_subject", &self.asserted_subject)
            .finish()
    }
}

/// The permission bitfield, mirroring the server's own table.
///
/// The wire carries a `u32`; [`SpacePermissions`] is its decoded form for the
/// *connection*. These constants exist for the one case the booleans cannot
/// answer: computing what an `act_as` identity may do, which is a function of
/// the delegator's bits and the per-request grant rather than of either alone.
pub mod permissions {
    /// May ENCODE memories.
    pub const ENCODE: u32 = 1 << 0;
    /// May RECALL / QUERY / PLAN / REASON.
    pub const RECALL: u32 = 1 << 1;
    /// May FORGET memories.
    pub const FORGET: u32 = 1 << 2;
    /// May LINK / UNLINK edges.
    pub const LINK: u32 = 1 << 3;
    /// May upload schemas.
    pub const SCHEMA_UPLOAD: u32 = 1 << 4;
    /// May call ADMIN_* ops.
    pub const ADMIN: u32 = 1 << 5;
    /// May run ops on behalf of another identity via `act_as`.
    pub const ACT_AS: u32 = 1 << 6;
    /// May register, inspect and remove the namespace's own provider
    /// credentials. Separate from [`ADMIN`] because a tenant who runs their
    /// own extraction budget needs it, and separate from the write bundle
    /// because handing it out with ordinary write access would let any key
    /// that can store a memory also replace the key that pays for processing
    /// it.
    pub const LLM_CREDENTIAL: u32 = 1 << 7;
    /// May run the operations that move a claim's currency: resolve-conflict,
    /// retract, void and re-tier.
    ///
    /// Never sufficient on its own. Each of those also requires the acting
    /// identity's trust tier to be at least the highest tier present in the
    /// contest: the bit says the identity may run the operation at all, the
    /// tier says which contests it may run it against.
    pub const RESOLVE: u32 = 1 << 8;
    /// May read namespace configuration through the extractor list.
    pub const INTROSPECT: u32 = 1 << 9;
    /// May replace and drop declared types in the caller's schema scope.
    pub const SCHEMA_ADMIN: u32 = 1 << 10;
    /// May cancel a backfill in the caller's scope by its id.
    pub const MAINTENANCE: u32 = 1 << 11;

    /// Every capability bit this protocol defines. A bitfield carrying
    /// anything outside this mask names a capability that does not exist.
    pub const ALL: u32 = ENCODE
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
        | MAINTENANCE;

    /// Read, write and link: the bundle an ordinary space key carries.
    pub const STANDARD_SPACE: u32 = ENCODE | RECALL | FORGET | LINK;
    /// Read-only observer, including namespace configuration reads.
    pub const READ_ONLY: u32 = RECALL | INTROSPECT;
    /// Ordinary reads, writes, additive schema uploads and configuration reads.
    pub const READ_WRITE: u32 = ENCODE | RECALL | FORGET | LINK | SCHEMA_UPLOAD | INTROSPECT;
    /// Full powers including admin; excludes act-as and claim resolution.
    pub const FULL: u32 = ENCODE
        | RECALL
        | FORGET
        | LINK
        | SCHEMA_UPLOAD
        | ADMIN
        | LLM_CREDENTIAL
        | INTROSPECT
        | SCHEMA_ADMIN
        | MAINTENANCE;

    /// Bits that never survive a delegation hop: each one mints, grants or
    /// widens authority, and authority a delegated principal holds outlives
    /// the request it was delegated for.
    ///
    /// [`ADMIN`] mints and revokes keys, so a delegate holding it can issue
    /// itself a credential its delegator never authorized. [`ACT_AS`] is the
    /// right to delegate, so a delegate holding it re-delegates.
    /// [`LLM_CREDENTIAL`] replaces the credential the namespace pays with.
    pub const NON_DELEGABLE: u32 = ADMIN | ACT_AS | LLM_CREDENTIAL;

    /// Bits that may survive a delegation hop, subject to the delegator
    /// holding them and the delegation naming them.
    pub const DELEGABLE: u32 = ALL & !NON_DELEGABLE;

    /// Effective permissions of a delegated (`act_as`) identity:
    /// `grant & delegator & DELEGABLE`.
    ///
    /// Three bounds, all of them hard. The delegation must name a bit
    /// (`grant`); the delegator must hold it; and the bit must be delegable.
    /// Nothing is ORed in, so a delegated identity is never a superset of its
    /// delegator and a delegation that names nothing receives nothing — a
    /// caller that wants the standard space set must name it.
    #[must_use]
    pub const fn delegated(delegator: u32, grant: u32) -> u32 {
        grant & delegator & DELEGABLE
    }
}

/// Agent permissions confirmed in AUTH_OK.
#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct SpacePermissions {
    pub can_encode: bool,
    pub can_recall: bool,
    pub can_plan: bool,
    pub can_reason: bool,
    pub can_forget: bool,
    pub can_admin: bool,
    /// Authorizes the connection to run an op *on behalf of another identity*
    /// via the per-request `act_as` field. Held only by a trusted service
    /// principal (an edge / gateway); a normal agent's key never carries it,
    /// and it does not widen what the connection's own agent may do.
    pub can_act_as: bool,
    /// Authorizes the operations that move a claim's currency —
    /// resolve-conflict, retract, void and re-tier. Insufficient on its own:
    /// each also requires the acting identity's trust tier to be at least the
    /// highest tier present in the contest, which this connection-level
    /// boolean cannot express. A connection holding it can still be refused a
    /// particular contest.
    pub can_resolve: bool,
}

impl SpacePermissions {
    /// Decode the bitfield into the booleans AUTH_OK carries.
    ///
    /// `can_plan` and `can_reason` are both [`permissions::RECALL`]: planning
    /// and reasoning are reads, and the server gates all three on one bit.
    #[must_use]
    pub const fn from_bits(bits: u32) -> Self {
        use permissions as p;
        Self {
            can_encode: bits & p::ENCODE != 0,
            can_recall: bits & p::RECALL != 0,
            can_plan: bits & p::RECALL != 0,
            can_reason: bits & p::RECALL != 0,
            can_forget: bits & p::FORGET != 0,
            can_admin: bits & p::ADMIN != 0,
            can_act_as: bits & p::ACT_AS != 0,
            can_resolve: bits & p::RESOLVE != 0,
        }
    }

    /// Re-encode as the bitfield.
    ///
    /// Lossy in one direction only: `can_plan` and `can_reason` fold back into
    /// [`permissions::RECALL`], which they were decoded from. [`Self::SCHEMA_UPLOAD`]
    /// has no boolean and is therefore never set here.
    ///
    /// [`Self::SCHEMA_UPLOAD`]: permissions::SCHEMA_UPLOAD
    #[must_use]
    pub const fn to_bits(self) -> u32 {
        use permissions as p;
        let mut bits = 0;
        if self.can_encode {
            bits |= p::ENCODE;
        }
        if self.can_recall {
            bits |= p::RECALL;
        }
        if self.can_forget {
            bits |= p::FORGET;
        }
        if self.can_admin {
            bits |= p::ADMIN;
        }
        if self.can_act_as {
            bits |= p::ACT_AS;
        }
        if self.can_resolve {
            bits |= p::RESOLVE;
        }
        bits
    }
}

/// Server-declared parameters carried in WELCOME.
#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct ServerFeatures {
    pub max_payload_size: u32,
    pub max_concurrent_streams: u32,
    pub idle_timeout_seconds: u32,
    pub auth_methods: Vec<AuthMethod>,
}

/// HELLO (`0x0001`) — first client frame after connect.
#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct HelloPayload {
    pub client_id: String,
    pub protocol_version: u8,
    pub capabilities: HelloCapabilities,
}

/// WELCOME (`0x0081`) — server reply to HELLO.
#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct WelcomePayload {
    pub server_id: String,
    /// 16 cryptographically-random bytes; per-connection identifier.
    #[serde(with = "crate::wire::cbor::byte_array16")]
    pub connection_id: [u8; 16],
    pub capabilities: HelloCapabilities,
    pub server_features: ServerFeatures,
}

/// AUTH (`0x0002`) — client credentials. The client never claims an identity:
/// the server resolves `(namespace, space, permissions)` from the credential
/// alone and echoes the assignment in AUTH_OK.
#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct AuthPayload {
    pub method: AuthMethod,
    pub credentials: AuthCredentials,
}

/// AUTH_OK (`0x0082`) — server acknowledgment.
#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct AuthOkPayload {
    #[serde(with = "crate::wire::cbor::byte_array16")]
    pub space_id: WireUuid,
    /// The name the key binds its space by: the string `space_id` derives
    /// from in `namespace`, and the same string a delegated request names as
    /// `act_as.space`. `None` for a key minted by storage id.
    pub space_name: Option<String>,
    pub bound_shard_id: u16,
    pub permissions: SpacePermissions,
    /// Owning tenant the connection resolved to (server-derived from auth).
    /// Empty when the connection resolves to the reserved `brain` system
    /// namespace. The client only surfaces this — it never sends a namespace.
    pub namespace: String,
    pub server_time_unix_nanos: u64,
}

// ===========================================================================
// Per-request effective identity (`act_as`).
// ===========================================================================

/// Per-request effective-identity selector carried on data-plane op requests.
/// When present, the op runs as this `(namespace, space_id)` on behalf of the
/// authenticated connection principal; when the field is absent (the common
/// case, omitted on the wire) the op runs as the connection's own key-bound
/// identity.
///
/// Honored server-side only when the connection principal holds `can_act_as`
/// and `namespace` lies within its granted allowlist — otherwise the op is
/// rejected with [`ErrorCodeWire::ActAsDenied`]. This is the wire form only;
/// the trust model is enforced by the server, not this codec.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct ActAs {
    /// Effective namespace. Must be within the principal's allowlist.
    pub namespace: String,
    /// Structured, opaque effective-space selector (e.g.
    /// `"support-bot:user123"`) — a CBOR text string on the wire. The server
    /// derives the 16-byte storage space id from it at ingress. An empty
    /// string selects the connection's key-bound space.
    pub space: String,
    /// The end user whose rows this op writes, within the effective space.
    ///
    /// Opaque to Brain and interpreted only inside `(namespace, space)`, so
    /// one tenant's subject string can never name another tenant's subject.
    /// The server derives a stable 16-byte subject id from it and seals this
    /// op's rows beneath that subject's own data key; erasing the subject
    /// destroys that key and with it every row sealed under it. A subject is
    /// a data-partitioning claim, not an authority claim: it widens no
    /// capability, and the grant below still bounds what the op may do.
    ///
    /// An empty string (omitted on the wire) files the op under the
    /// connection's own credential identity — what a first-party key writing
    /// for itself wants, and what leaves a delegated write with no subject to
    /// erase.
    #[serde(default, skip_serializing_if = "String::is_empty")]
    pub subject: String,
    /// The capability bits this op runs with. The effective identity receives
    /// `grant & principal & DELEGABLE` and nothing more, so a selector must
    /// name every bit its op needs — a grant of `0` conveys no capability at
    /// all. A bit outside [`permissions::DELEGABLE`], or one the connection
    /// principal does not itself hold, is refused with `ActAsDenied` rather
    /// than masked off. `0` is omitted on the wire.
    #[serde(default, skip_serializing_if = "is_zero_u32")]
    pub grant: u32,
}

#[allow(clippy::trivially_copy_pass_by_ref)] // serde's skip_serializing_if passes &T
fn is_zero_u32(v: &u32) -> bool {
    *v == 0
}

// ===========================================================================
// ENCODE / ENCODE_VECTOR_DIRECT.
// ===========================================================================

/// Edge attached to an ENCODE request.
#[derive(Clone, Copy, Debug, PartialEq, Serialize, Deserialize)]
pub struct EdgeRequest {
    pub target: WireMemoryId,
    pub kind: EdgeKindWire,
    pub weight: f32,
}

/// Write-completion mode — how long a write op blocks before it returns.
///
/// API convention: writes take `wait` (this enum); reads take `trace: bool`.
/// They are never both on one op. On a write, waiting and the trace payload are
/// one decision — the only reason to wait for async derivation is to observe it —
/// so a single `wait` knob controls both. On a read there is no async to wait
/// for, so `trace` is a pure observability toggle with no timing effect.
#[derive(
    Clone,
    Copy,
    Debug,
    Default,
    Eq,
    PartialEq,
    serde_repr::Serialize_repr,
    serde_repr::Deserialize_repr,
)]
#[repr(u8)]
pub enum WaitMode {
    /// Return after the durable sync ack; async derivation runs in the
    /// background. The fast default (omitted from the wire map).
    #[default]
    Ack = 0,
    /// Block until async derivation completes, then return the full trace.
    Derived = 1,
}

impl WaitMode {
    /// `true` for the default [`WaitMode::Ack`] — used to omit the field from
    /// the wire map in the common case.
    #[must_use]
    pub fn is_ack(&self) -> bool {
        matches!(self, WaitMode::Ack)
    }
}

/// ENCODE (`0x0020`).
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct EncodeRequest {
    pub text: String,
    pub session_id: WireSessionId,
    #[serde(with = "crate::wire::opt_byte_array16")]
    pub txn_id: Option<WireUuid>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub source_context: Option<SourceContext>,
    /// Effective identity this encode runs as. `None` (omitted on the wire)
    /// means the op runs as the connection's own key-bound identity.
    #[serde(skip_serializing_if = "Option::is_none", default)]
    pub act_as: Option<ActAs>,
    /// How long the write blocks before replying. This is the single completion
    /// knob for writes (reads use `trace` instead — see [`WaitMode`]).
    ///
    /// - [`WaitMode::Ack`] (the default, omitted on the wire): return as soon as
    ///   the WAL record is durable; async derivation runs in the background and
    ///   the response's `trace` is `None`.
    /// - [`WaitMode::Derived`]: block until async derivation completes, then
    ///   return a populated `trace: EncodeTrace`.
    #[serde(default, skip_serializing_if = "WaitMode::is_ack")]
    pub wait: WaitMode,
    /// Opt out of content dedup and force a distinct memory. Default `false`:
    /// Brain dedupes ENCODE by space, session, text and normalized speaker. A
    /// repeat returns the existing MemoryId
    /// (`was_deduplicated = true`) and writes nothing new. Set `true` when the
    /// same text is a genuinely distinct observation that must coexist (e.g. the
    /// same fact re-stated at a different said-at). Omitted on the wire in
    /// the default (dedup-on) case.
    #[serde(default, skip_serializing_if = "is_false")]
    pub allow_duplicates: bool,
}

/// `skip_serializing_if` predicate — omit `false` from the CBOR map so the
/// default (dedup-on) encode stays byte-minimal and wire-compatible.
#[allow(clippy::trivially_copy_pass_by_ref)]
fn is_false(b: &bool) -> bool {
    !*b
}

/// ENCODE_VECTOR_DIRECT (`0x002A`). The embedding rides the trailing raw
/// little-endian f32 section, never the CBOR map, so `vector` is skipped
/// from CBOR and reattached at the payload codec seam.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct EncodeVectorDirectRequest {
    pub text: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub source_context: Option<SourceContext>,
    /// Carried in the trailing raw section, not the CBOR map.
    #[serde(skip, default)]
    pub vector: Vec<f32>,
    #[serde(with = "crate::wire::cbor::byte_array16")]
    pub model_fingerprint: [u8; 16],
    pub session_id: WireSessionId,
    pub kind: MemoryKindWire,
    pub salience_hint: f32,
    pub edges: Vec<EdgeRequest>,
    #[serde(with = "crate::wire::opt_byte_array16")]
    pub txn_id: Option<WireUuid>,
    pub deduplicate: bool,
    /// Effective identity this direct-vector encode runs as. `None` (omitted on the
    /// wire) means the op runs as the connection's own key-bound identity.
    #[serde(skip_serializing_if = "Option::is_none", default)]
    pub act_as: Option<ActAs>,
}

/// ENCODE_RESP (`0x00A0`).
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct EncodeResponse {
    pub memory_id: WireMemoryId,
    pub was_deduplicated: bool,
    pub salience: f32,
    pub auto_edges_added: u32,
    pub lsn: u64,
    #[serde(with = "crate::wire::cbor::byte_array16")]
    pub space_id: WireUuid,
    pub session_id: WireSessionId,
    pub kind: MemoryKindWire,
    pub ingested_at: u64,
    pub edges_out_count: u32,
    #[serde(with = "crate::wire::cbor::byte_array16")]
    pub embedding_model_fp: [u8; 16],
    pub pending_stages: Vec<StageKind>,
    pub has_active_schema: bool,
    /// Full synchronous write-analysis trace, present only when the request
    /// set `trace = true`; `None` otherwise (and absent from the wire map).
    #[serde(skip_serializing_if = "Option::is_none", default)]
    pub trace: Option<EncodeTrace>,
    /// Memories of the space still queued for embedding and extraction when
    /// this write was acknowledged. Lag is not an error: a write is refused
    /// for lag only once the space stays above its budget past the write's
    /// deadline.
    #[serde(default)]
    pub processing_lag: u64,
}

/// Full synchronous write-analysis trace for one ENCODE, present when the
/// request opted in with `trace = true`. The ENCODE analog of `RecallTrace`:
/// `stages` is the per-phase timeline (synchronous phases plus async
/// derivation stages), and `artifacts` is what the write produced.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct EncodeTrace {
    pub stages: Vec<EncodeTraceStage>,
    pub artifacts: EncodeTraceArtifacts,
    pub total_latency_us: u64,
}

/// One phase in an `EncodeTrace` timeline.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct EncodeTraceStage {
    pub name: String,
    pub status: EncodeTraceStageStatus,
    pub latency_us: u64,
    pub detail: String,
    /// The concrete data this stage produced (embed → vector, persist →
    /// record, extractor → graph, …). Present only when the caller set
    /// `trace = true` and the stage produced inspectable output; absent from
    /// the wire map otherwise.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub artifact: Option<EncodeStageArtifact>,
}

/// Terminal status of an `EncodeTrace` phase.
#[derive(
    Clone, Copy, Debug, Eq, PartialEq, serde_repr::Serialize_repr, serde_repr::Deserialize_repr,
)]
#[repr(u8)]
pub enum EncodeTraceStageStatus {
    Ok = 0,
    Skipped = 1,
    Failed = 2,
    Timeout = 3,
}

/// What an ENCODE produced, resolved after the async stages drained.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct EncodeTraceArtifacts {
    pub entities: Vec<EncodeTraceEntity>,
    pub statements: Vec<EncodeTraceStatement>,
    pub relations: Vec<EncodeTraceRelation>,
    pub indexes: Vec<EncodeTraceIndex>,
    pub dedup: EncodeTraceDedup,
}

/// One entity artifact in an `EncodeTrace`.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct EncodeTraceEntity {
    #[serde(with = "crate::wire::cbor::byte_array16")]
    pub id: [u8; 16],
    /// The entity's readable name, or `None` when no readable spelling is
    /// left: a name lives on the mentions that supplied it, sealed under the
    /// contributing subject's data key, and every such subject has been
    /// erased. The entity still exists and is still addressable by `id`;
    /// only the name is unrecoverable. Not an empty name — substituting one
    /// erases the distinction.
    pub name: Option<String>,
    pub type_qname: String,
}

/// One statement artifact in an `EncodeTrace`.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct EncodeTraceStatement {
    #[serde(with = "crate::wire::cbor::byte_array16")]
    pub id: [u8; 16],
    /// The subject's readable name, or `None` when every subject who named
    /// that entity has been erased and no readable spelling is left. The
    /// statement still holds; only the name is unrecoverable.
    pub subject_name: Option<String>,
    pub predicate: String,
    /// The object's readable name, or `None` when no readable spelling is
    /// left for an entity object. A literal object always carries its text.
    pub object_name: Option<String>,
    pub confidence: f32,
    /// When the statement's EVENT happened, in unix nanos — the reified
    /// Time slot of an Event-kind statement. Absent from the wire map for
    /// a statement with no event time.
    #[serde(skip_serializing_if = "Option::is_none", default)]
    pub event_at_unix_nanos: Option<u64>,
}

/// Polarity carried by the write and recall trace relation projections.
#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum TracePolarity {
    Affirmed,
    Denied,
}

impl From<TracePolarity> for Polarity {
    fn from(value: TracePolarity) -> Self {
        match value {
            TracePolarity::Affirmed => Self::Positive,
            TracePolarity::Denied => Self::Negative,
        }
    }
}

/// Modality carried by the write and recall trace relation projections.
#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum TraceModality {
    Actual,
    Habitual,
    Planned,
    Scheduled,
    Hypothetical,
    Permitted,
    Desired,
    Possible,
    Expected,
    Required,
    Counterfactual,
    Recommended,
    Asked,
}

impl TraceModality {
    /// Project a trace qualifier into assertion modality and recurrence.
    #[must_use]
    pub fn qualification(self) -> (Modality, Recurrence) {
        let modality = match self {
            Self::Habitual => return (Modality::Actual, Recurrence::Recurring),
            Self::Actual => Modality::Actual,
            Self::Planned => Modality::Intended,
            Self::Possible | Self::Hypothetical => Modality::Possible,
            Self::Expected => Modality::Expected,
            Self::Scheduled => Modality::Scheduled,
            Self::Desired => Modality::Desired,
            Self::Required => Modality::Required,
            Self::Permitted => Modality::Permitted,
            Self::Counterfactual => Modality::Counterfactual,
            Self::Recommended => Modality::Recommended,
            Self::Asked => Modality::Asked,
        };
        (modality, Recurrence::Single)
    }
}

/// One relation artifact in an `EncodeTrace`.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct EncodeTraceRelation {
    /// The source endpoint's readable name, or `None` when every subject who
    /// named that entity has been erased. The edge still holds.
    pub source_name: Option<String>,
    pub predicate: String,
    /// The target endpoint's readable name, or `None` when every subject who
    /// named that entity has been erased. The edge still holds.
    pub target_name: Option<String>,
    pub polarity: TracePolarity,
    pub modality: TraceModality,
}

/// One index the write landed in.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct EncodeTraceIndex {
    pub name: String,
    pub status: EncodeTraceStageStatus,
}

/// The dedup verdict carried on an `EncodeTrace`.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct EncodeTraceDedup {
    pub was_deduplicated: bool,
    pub matched_memory_id: Option<WireMemoryId>,
}

// ===========================================================================
// Per-stage write artifacts — the concrete data each ENCODE stage produced.
// Shared shape for the live `trace = true` per-stage `artifact` AND the
// durable `MEMORY_INSPECT` bundle. Every field is optional and omitted from
// the wire map when empty/absent (matches the server's `skip_serializing_if`).
// ===========================================================================

/// The concrete output one ENCODE stage produced (embed → vector, persist →
/// record, text-index → keyword terms, extractor → graph).
#[derive(Clone, Debug, Default, PartialEq, Serialize, Deserialize)]
pub struct EncodeStageArtifact {
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub vector: Vec<f32>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub record: Option<EncodeStageRecord>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub keyword_fields: Vec<EncodeStageKeywordField>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub graph: Option<EncodeStageGraph>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub receipt: Option<DerivationReceiptView>,
}

/// The durable metadata row a `persist` stage wrote.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct EncodeStageRecord {
    pub memory_id: WireMemoryId,
    pub kind: u8,
    pub salience: f32,
    pub ingested_at: u64,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub created_at: Option<CreatedAt>,
    pub vector_dim: u32,
    pub text_len: u32,
    pub lsn: u64,
}

/// One text-index field and the analyzed terms the write produced for it.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct EncodeStageKeywordField {
    pub field: String,
    pub terms: Vec<String>,
}

/// A node in the knowledge graph an ENCODE produced.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct EncodeGraphNode {
    #[serde(with = "crate::wire::cbor::byte_array16")]
    pub id: [u8; 16],
    /// The node's readable name, or `None` when every subject who named it
    /// has been erased and no readable spelling is left. The node is still
    /// addressable by `id` and still carries its edges.
    pub name: Option<String>,
    pub kind: String,
    pub type_qname: String,
}

/// A directed edge in the knowledge graph an ENCODE produced.
#[derive(Clone, Debug, PartialEq)]
pub struct EncodeGraphEdge {
    pub source: [u8; 16],
    pub target: [u8; 16],
    pub predicate: String,
    pub kind: String,
    pub confidence: f32,
    /// When the EVENT this edge records happened, in unix nanos —
    /// denormalised from the backing statement. Absent from the wire map
    /// for an undated statement and for every non-statement edge kind.
    pub event_at_unix_nanos: Option<u64>,
    pub polarity: Option<TracePolarity>,
    pub modality: Option<TraceModality>,
}

#[derive(Serialize, Deserialize)]
#[serde(remote = "EncodeGraphEdge")]
struct EncodeGraphEdgeFields {
    #[serde(with = "crate::wire::cbor::byte_array16")]
    source: [u8; 16],
    #[serde(with = "crate::wire::cbor::byte_array16")]
    target: [u8; 16],
    predicate: String,
    kind: String,
    confidence: f32,
    #[serde(skip_serializing_if = "Option::is_none", default)]
    event_at_unix_nanos: Option<u64>,
    #[serde(
        default,
        skip_serializing_if = "Option::is_none",
        deserialize_with = "present_qualifier"
    )]
    polarity: Option<TracePolarity>,
    #[serde(
        default,
        skip_serializing_if = "Option::is_none",
        deserialize_with = "present_qualifier"
    )]
    modality: Option<TraceModality>,
}

impl EncodeGraphEdge {
    fn validate_qualifiers(&self) -> Result<(), &'static str> {
        validate_relation_qualifiers(self.kind == "relation", self.polarity, self.modality)
    }
}

impl Serialize for EncodeGraphEdge {
    fn serialize<S: serde::Serializer>(&self, serializer: S) -> Result<S::Ok, S::Error> {
        self.validate_qualifiers()
            .map_err(serde::ser::Error::custom)?;
        EncodeGraphEdgeFields::serialize(self, serializer)
    }
}

impl<'de> Deserialize<'de> for EncodeGraphEdge {
    fn deserialize<D: serde::Deserializer<'de>>(deserializer: D) -> Result<Self, D::Error> {
        let edge = EncodeGraphEdgeFields::deserialize(deserializer)?;
        edge.validate_qualifiers()
            .map_err(serde::de::Error::custom)?;
        Ok(edge)
    }
}

/// The knowledge graph an ENCODE produced — nodes + directed edges.
#[derive(Clone, Debug, Default, PartialEq, Serialize, Deserialize)]
pub struct EncodeStageGraph {
    pub nodes: Vec<EncodeGraphNode>,
    pub edges: Vec<EncodeGraphEdge>,
}

// ===========================================================================
// MEMORY_INSPECT — one memory’s anatomy.
// ===========================================================================

/// `MEMORY_INSPECT_REQ` — fetch the anatomy of one memory.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct MemoryInspectRequest {
    pub memory_id: WireMemoryId,
    /// Maximum rows per section and per link direction, from 1 to 200. Defaults to 50.
    #[serde(skip_serializing_if = "Option::is_none", default)]
    pub section_limit: Option<u32>,
    /// Record time in Unix nanoseconds.
    #[serde(skip_serializing_if = "Option::is_none", default)]
    pub as_of: Option<u64>,
    #[serde(skip_serializing_if = "Vec::is_empty", default)]
    pub include: Vec<MemoryInspectInclude>,
    /// Effective identity for the read, on behalf of the connection principal.
    #[serde(skip_serializing_if = "Option::is_none", default)]
    pub act_as: Option<ActAs>,
    #[serde(default, skip_serializing_if = "is_false")]
    pub trace: bool,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub limit: Option<u32>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub cursors: Option<InspectCursors>,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum MemoryInspectInclude {
    Vector,
}

/// `MEMORY_INSPECT_RESP` — the available anatomy of one memory.
/// Missing and foreign memories return `MemoryNotFound`.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct MemoryInspectResponse {
    pub memory_id: WireMemoryId,
    pub text: String,
    pub artifact: EncodeStageArtifact,
    pub links: MemoryInspectSection<MemoryEdgeWire>,
    #[serde(skip_serializing_if = "Option::is_none", default)]
    pub statements: Option<MemoryInspectSection<InspectStatementWire>>,
    #[serde(skip_serializing_if = "Option::is_none", default)]
    pub entities: Option<MemoryInspectSection<InspectEntityWire>>,
    #[serde(skip_serializing_if = "Option::is_none", default)]
    pub relations: Option<MemoryInspectSection<InspectRelationWire>>,
    #[serde(skip_serializing_if = "Option::is_none", default)]
    pub questions: Option<MemoryInspectSection<InspectQuestionWire>>,
    #[serde(skip_serializing_if = "Option::is_none", default)]
    pub keywords: Option<MemoryInspectSection<InspectKeywordWire>>,
    #[serde(skip_serializing_if = "Option::is_none", default)]
    pub indexing: Option<MemoryInspectSection<InspectIndexWire>>,
    #[serde(skip_serializing_if = "Option::is_none", default)]
    pub exchange: Option<MemoryInspectSection<ExchangeMember>>,
    pub pending: Vec<MemoryInspectSectionName>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub source_context: Option<SourceContext>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub assertion_inspect: Option<AssertionInspectView>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub diagnostics: Option<MemoryInspectDiagnostics>,
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct MemoryInspectSection<T> {
    pub rows: Vec<T>,
    /// Exact row count before truncation, when available.
    pub total: Option<u64>,
    pub truncated: bool,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum MemoryInspectSectionName {
    Statements,
    Entities,
    Relations,
    Links,
    Questions,
    Keywords,
    Indexing,
    Exchange,
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct InspectStatementWire {
    #[serde(with = "crate::wire::cbor::byte_array16")]
    pub id: WireUuid,
    #[serde(with = "crate::wire::cbor::byte_array16")]
    pub subject: WireUuid,
    pub predicate: String,
    pub object: StatementObjectWire,
    /// `negative` for a value the memory denies or replaces: the subject does
    /// not hold it.
    pub polarity: Polarity,
    pub kind: StatementKindWire,
    pub confidence: f32,
    pub state: ClaimStateWire,
    pub valid_from: Option<u64>,
    pub valid_to: Option<u64>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub assertion_times: Vec<CitedAssertionTime>,
    #[serde(with = "super::opt_byte_array16")]
    pub superseded_by: Option<WireUuid>,
    pub templated_questions: Vec<String>,
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct InspectEntityWire {
    #[serde(with = "crate::wire::cbor::byte_array16")]
    pub id: WireUuid,
    pub name: Option<String>,
    pub type_qname: String,
    /// The entity's open kind (`person`, `organization`, `place`, `thing`
    /// or a user detection label); `None` when no labelled evidence named it.
    pub kind: Option<String>,
    pub aliases: Vec<String>,
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct InspectRelationWire {
    #[serde(with = "crate::wire::cbor::byte_array16")]
    pub id: WireUuid,
    #[serde(with = "crate::wire::cbor::byte_array16")]
    pub subject: WireUuid,
    pub predicate: String,
    #[serde(with = "crate::wire::cbor::byte_array16")]
    pub object: WireUuid,
    pub valid_from: Option<u64>,
    pub valid_to: Option<u64>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub assertion_times: Vec<CitedAssertionTime>,
    pub state: InspectRelationStateWire,
    /// Whether the source affirms the relation or denies it.
    pub polarity: Polarity,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum InspectRelationStateWire {
    Active,
    Superseded,
    Tombstoned,
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct InspectQuestionWire {
    pub ordinal: u32,
    pub text: String,
    pub source: MatchedQuestionSourceWire,
    #[serde(skip_serializing_if = "Option::is_none", default)]
    pub answer_range: Option<InspectTextRangeWire>,
}

/// Half-open byte range in the source text.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct InspectTextRangeWire {
    pub start: u32,
    pub end: u32,
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct InspectKeywordWire {
    pub field: String,
    pub term: String,
    pub ranges: Vec<InspectTextRangeWire>,
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct InspectIndexWire {
    pub index: InspectIndexNameWire,
    pub state: MemoryPipelineWire,
    pub at: Option<u64>,
    /// What the index holds for this memory. Present only once the index is
    /// settled and the inspection read the sections that count it.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub holds: Option<InspectIndexHoldsWire>,
}

/// What one index holds for a memory, keyed by the index it describes.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case", deny_unknown_fields)]
pub enum InspectIndexHoldsWire {
    /// Distinct analyzed terms across the indexed text fields.
    Text { terms: u64, fields: u32 },
    /// Dimensions of the memory's embedding.
    Meaning { dims: u32 },
    /// Questions the memory answers.
    Question { questions: u64 },
    /// Entities the memory mentions and relations it evidences.
    Graph { entities: u64, relations: u64 },
    /// Memory links in either direction.
    RelationshipSearch { links: u64 },
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum InspectIndexNameWire {
    Text,
    Meaning,
    Question,
    Graph,
    RelationshipSearch,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum MatchedQuestionSourceWire {
    Hyde,
    Turn,
}

/// One memory↔memory edge from `MEMORY_INSPECT`.
///
/// `direction` is relative to the inspected memory: `Outgoing` means the
/// inspected memory is the edge's source. `peer` alone cannot express that.
#[derive(Clone, Debug, PartialEq, serde::Serialize, serde::Deserialize)]
pub struct MemoryEdgeWire {
    pub kind: EdgeKindWire,
    pub direction: EdgeDirectionWire,
    /// The memory at the other end.
    pub peer: WireMemoryId,
    pub weight: f32,
    pub created_at_unix_nanos: u64,
    #[serde(default)]
    pub annotation: Option<String>,
}

/// Which way an edge points relative to the memory being inspected.
#[derive(
    Clone, Copy, Debug, Eq, PartialEq, serde_repr::Serialize_repr, serde_repr::Deserialize_repr,
)]
#[repr(u8)]
pub enum EdgeDirectionWire {
    Outgoing = 0,
    Incoming = 1,
}

// ===========================================================================
// RECALL.
// ===========================================================================

/// The shape a caller may ask a RECALL answer to take.
///
/// Narrower than [`AnswerShapeWire`] by design: `Empty` and `Contested` are
/// truth states the engine reports, never shapes a caller can request —
/// asking for one would be asking the engine to go and find a disagreement
/// rather than to answer a question.
#[derive(
    Clone,
    Copy,
    Debug,
    Eq,
    PartialEq,
    Hash,
    serde_repr::Serialize_repr,
    serde_repr::Deserialize_repr,
)]
#[repr(u8)]
pub enum WantWire {
    /// One claim, with its evidence. Requires a declared
    /// [`RecallRequest::resolved_cell`].
    Singular = 0,
    /// Every current claim in the cell, complete and paged by a cursor.
    /// Requires a declared cell. A cell that turns out to hold one claim is
    /// honoured as a one-element set, which is not an error.
    Set = 1,
    /// A number over the filter set, with the filter stated. Resolves over
    /// the filter set rather than over a cell, so it needs no declaration; it
    /// is refused on a cue that cannot be filtered, with the paged `Set` form
    /// named instead.
    Scalar = 2,
    /// Bounded memories: the honest shape for a cue that is not claim-shaped,
    /// and the only shape with a bound. What an omitted `want` resolves to.
    Passages = 3,
    /// A checked relationship value or existence result.
    Checked = 4,
    /// The distinct values of a checked relationship projection.
    CheckedList = 5,
    /// The count of distinct values of a checked relationship projection.
    CheckedCount = 6,
}

impl WantWire {
    /// Whether the caller requested checked relationship projection.
    #[must_use]
    pub const fn is_checked(self) -> bool {
        matches!(self, Self::Checked | Self::CheckedList | Self::CheckedCount)
    }
}

/// The shape a RECALL answer came back in.
///
/// An answer's shape comes from the caller's declaration plus the engine's
/// truth state, and from nothing else. `max_results` bounds candidate
/// generation and never appears in a response, and the engine does not infer
/// which cell a cue is about. Rank decides which candidates are *considered*;
/// the cell index decides which value is *returned*. A thinned candidate set
/// therefore changes an answer's evidence, never its shape.
#[derive(
    Clone,
    Copy,
    Debug,
    Eq,
    PartialEq,
    Hash,
    serde_repr::Serialize_repr,
    serde_repr::Deserialize_repr,
)]
#[repr(u8)]
pub enum AnswerShapeWire {
    /// One claim with its evidence: the cell holds exactly one claim that is
    /// current and in force. [`RecallResponseFrame::claims`] carries it.
    Singular = 0,
    /// Every current claim in the cell — complete, not sampled, and paged by
    /// [`RecallResponseFrame::claims_next_cursor`] rather than cut by a
    /// candidate bound.
    Set = 1,
    /// The cell's value is disputed and no claim in it is current. Every
    /// contesting claim is in `claims`, each carrying
    /// [`ClaimStateWire::Contested`], and a caller closes the contest by
    /// naming one of them as the survivor. Never a choice the engine makes:
    /// picking one would be rank deciding truth.
    Contested = 2,
    /// A number over the filter set, with its filter stated.
    Scalar = 3,
    /// Nothing, explicitly — read from the cell index, so never a retrieval
    /// shortfall. [`RecallResponseFrame::empty_reason`] says which of the
    /// three reasons applies. A retrieval shortfall cannot produce this
    /// shape: a declared cell with no candidates answers whatever the index
    /// says with `evidence_complete` false, and never "there is no such
    /// fact".
    Empty = 4,
    /// Bounded memories: the cue is not claim-shaped, or the caller asked for
    /// the corpus. The only shape with a bound, and what an omitted `want`
    /// resolves to. An empty `Passages` is a question the engine could not
    /// locate, which is a different answer from `Empty`.
    Passages = 5,
}

impl Default for AnswerShapeWire {
    /// `Passages`, which is what an omitted `want` resolves to and what a
    /// frame carrying no shape at all can only have been.
    fn default() -> Self {
        Self::Passages
    }
}

/// Why an [`AnswerShapeWire::Empty`] answer is empty. Three reasons, because
/// the engine knows three different things and a caller branches differently
/// on each.
#[derive(
    Clone,
    Copy,
    Debug,
    Eq,
    PartialEq,
    Hash,
    serde_repr::Serialize_repr,
    serde_repr::Deserialize_repr,
)]
#[repr(u8)]
pub enum EmptyReasonWire {
    /// No such cell: the index holds nothing at this `(subject, predicate)`.
    /// Names no state, because no claim was ever there to have one.
    NoCell = 0,
    /// The cell exists and no claim in it is current.
    /// [`RecallResponseFrame::emptied_by_state`] names the state that emptied
    /// it.
    NoCurrentClaim = 1,
    /// The cell holds a current claim that is not in force at the read's
    /// world time — a lapsed lease or a future plan. Time eligibility is
    /// never a stored state, so this reason names time rather than a state
    /// and `emptied_by_state` is absent.
    NotInForce = 2,
}

/// Whether a `Passages` recall found anything that answers its cue. Each
/// memory's `confidence` is judged against the space's own statistics with
/// one half as its decision point; this is the answer-level verdict.
#[derive(
    Clone,
    Copy,
    Debug,
    Default,
    Eq,
    PartialEq,
    Hash,
    serde_repr::Serialize_repr,
    serde_repr::Deserialize_repr,
)]
#[repr(u8)]
pub enum RecallRelevanceWire {
    /// Not judged: a cell, event or scalar answer, or a space whose answered
    /// questions measured no cosine populations while no hit held term or
    /// structured evidence. The memories are returned as ranked.
    #[default]
    Unjudged = 0,
    /// At least one returned memory's `confidence` reaches one half.
    Matched = 1,
    /// Nothing in the space answers the cue; `memories` is empty.
    NoMatch = 2,
}

/// Whether a passage recall's evidence holds the cue's premise, judged by
/// entity ids: the entities the cue names against the subjects of the facts
/// that matched it, with the claims and memories the judgement rests on.
///
/// - "Did Bob adopt the dog?" over memories of Alice adopting it, none of
///   Bob's → `state=Unknown, unknown=OtherHolder, found=[Alice]`, each of
///   Alice's claims with its subject basis.
/// - "Is Dr. Lee the primary physician of Bob?" over Dr. Kim's claim of a
///   relation the schema declares one-to-many (one physician per patient) →
///   `state=Contradicted, contradiction=OtherSubject, found=[Dr. Kim]`.
/// - "Did Maria start metformin?" over "She started metformin", nothing
///   naming her → `state=Unknown, unknown=Unresolved`.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct PremiseWire {
    pub state: PremiseStateWire,
    /// The entities the cue names, as the recall resolved them.
    #[serde(with = "crate::wire::cbor::vec_byte_array16")]
    pub asked: Vec<WireUuid>,
    /// For `Supported`, the named entities that hold a matching fact; for
    /// `Contradicted` by another subject, the other subjects whose claim
    /// excludes the named one; for `Contested`, the entities whose facts
    /// disagree; for `Unknown` with `OtherHolder`, the other subjects that
    /// hold the fact the cue asks about; empty otherwise.
    #[serde(with = "crate::wire::cbor::vec_byte_array16")]
    pub found: Vec<WireUuid>,
    /// What contradicts the premise; present exactly when `state` is
    /// `Contradicted`.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub contradiction: Option<PremiseContradictionWire>,
    /// Why the premise could not be judged; present exactly when `state` is
    /// `Unknown`.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub unknown: Option<PremiseUnknownWire>,
    /// The claims the judgement rests on, each with how its subject was
    /// decided. Empty for `NoEvidence` and `Unknown`, except the other
    /// subjects' claims for `Unknown` with `OtherHolder`.
    pub claims: Vec<PremiseClaimWire>,
    /// Each memory the judgement read, strongest first.
    pub memories: Vec<PremiseMemoryWire>,
}

#[derive(
    Clone, Copy, Debug, PartialEq, Eq, serde_repr::Serialize_repr, serde_repr::Deserialize_repr,
)]
#[repr(u8)]
pub enum PremiseStateWire {
    /// A matching fact has a named entity as its subject, bound by a declared
    /// or model-derived resolution.
    Supported = 1,
    /// A stored claim excludes the premise; `contradiction` says how. The
    /// absence of the named subject's claims never contradicts it.
    Contradicted = 2,
    /// The memories read are settled and no fact matched the cue. A
    /// commitment (an intent, an arrangement, a duty or a permission) never
    /// supports a premise: a premise held only as an intent has no evidence.
    NoEvidence = 3,
    /// The answering memories hold facts that affirm the premise and facts
    /// that deny it, and nothing orders them in time. Every hit holding one of
    /// them carries [`recall_hit_flags::CONTESTED`]. An intent and an actual
    /// fact never contest.
    Contested = 4,
    /// Nothing bound supports or contradicts the premise, and the memories
    /// read cannot show that nothing matches; `unknown` says why. Unknown is
    /// neither "no" nor "no evidence".
    Unknown = 5,
}

/// What contradicts a premise.
#[derive(
    Clone, Copy, Debug, PartialEq, Eq, serde_repr::Serialize_repr, serde_repr::Deserialize_repr,
)]
#[repr(u8)]
pub enum PremiseContradictionWire {
    /// Another subject, and no named one, holds the thing the cue asks about
    /// under a relation the schema declares to hold for one subject per
    /// object, a relation type of cardinality one-to-one or one-to-many ("Is
    /// Dr. Lee Bob's primary physician?" when Dr. Kim is, one per patient);
    /// `found` names it.
    OtherSubject = 1,
    /// The named subject holds the asked relation with another value, and
    /// the relation holds one value at a time ("Is Maria's dose 20 mg?" when
    /// it is 10 mg).
    Value = 2,
    /// The named subjects' own claims deny the premise in more memories than
    /// affirm it.
    Denied = 3,
}

/// Why a premise could not be judged.
#[derive(
    Clone, Copy, Debug, PartialEq, Eq, serde_repr::Serialize_repr, serde_repr::Deserialize_repr,
)]
#[repr(u8)]
pub enum PremiseUnknownWire {
    /// A memory read states a matching fact whose subject no reference
    /// resolved ("she adopted the dog", nothing naming her).
    Unresolved = 1,
    /// A memory read ranking above every settled one has not finished
    /// extraction.
    ExtractionPending = 2,
    /// A memory read ranking above every settled one failed extraction.
    ExtractionFailed = 3,
    /// A memory read ranking above every settled one could not be read.
    ReadFault = 4,
    /// No named subject holds a matching fact and other subjects do, under
    /// no relation that excludes the named one ("Did Bob adopt the dog?"
    /// when Alice did); `found` names them.
    OtherHolder = 5,
}

/// One claim a premise judgement rests on.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct PremiseClaimWire {
    #[serde(with = "crate::wire::cbor::byte_array16")]
    pub statement: WireUuid,
    /// The memory evidencing the claim.
    pub memory: WireMemoryId,
    /// The entity the claim binds as its subject.
    #[serde(with = "crate::wire::cbor::byte_array16")]
    pub subject: WireUuid,
    pub basis: PremiseBasisWire,
}

/// How a claim's subject was decided, as the memory's assertion records it.
///
/// - Chat "I adopted a dog" by Alice → `{"basis":"declared","agent":"creator"}`.
/// - Code review "it leaks connections", it → payments-api →
///   `{"basis":"composer","label":"pro_form"}`.
#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(tag = "basis", rename_all = "snake_case", deny_unknown_fields)]
pub enum PremiseBasisWire {
    /// The source context declares the agent the subject's words denote.
    Declared { agent: DeclaredAgentView },
    /// The composer named or resolved the referent: model-derived. `label`
    /// is `None` when the role carries no reference label.
    Composer { label: Option<ReferenceLabelView> },
    /// No assertion of the memory records how the subject was decided: the
    /// claim was written directly or projected from another memory.
    Unrecorded,
}

/// One memory a premise judgement read.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct PremiseMemoryWire {
    pub memory: WireMemoryId,
    pub extraction: PremiseExtractionWire,
    /// The memory's facts bearing on the premise whose subject no reference
    /// resolved; never evidence.
    pub unresolved: u32,
}

/// Whether a memory's claims could be read as complete.
#[derive(
    Clone, Copy, Debug, PartialEq, Eq, serde_repr::Serialize_repr, serde_repr::Deserialize_repr,
)]
#[repr(u8)]
pub enum PremiseExtractionWire {
    /// Extraction ended: every claim of the memory is stored.
    Settled = 1,
    /// Extraction has not ended, or no pipeline is recorded.
    Pending = 2,
    /// Extraction failed: claims may be missing.
    Failed = 3,
    /// The memory's claims or assertions could not be read.
    ReadFault = 4,
}

/// The read-time bits of a recalled memory's `flags` a recall decides; the
/// stored bits (`ACTIVE = 0x1`, `HARD_FORGOTTEN = 0x2`, `PINNED = 0x4`) come
/// from the memory row.
pub mod recall_hit_flags {
    /// Every claim the memory evidences was withdrawn by an operation.
    pub const STALE: u32 = 1 << 3;
    /// The memory evidences a claim in a contested state, or a fact in an
    /// unordered conflict over the cue's premise
    /// ([`super::PremiseStateWire::Contested`]).
    pub const CONTESTED: u32 = 1 << 4;
}

/// How an answer's shape came to be the shape it is.
///
/// A requested shape is honoured, refused, or displaced by the truth state
/// with that state named — never approximated, and never silently. A refusal
/// is an error response and so never appears here.
#[derive(
    Clone,
    Copy,
    Debug,
    Eq,
    PartialEq,
    Hash,
    serde_repr::Serialize_repr,
    serde_repr::Deserialize_repr,
)]
#[repr(u8)]
pub enum ShapeDispositionWire {
    /// The caller declared no `want`, so the shape is `Passages` by the
    /// omission rule and not by anything the engine worked out about the cue.
    /// A declared cell does not change this: choosing a shape from the cell
    /// when the caller declared none would be the engine deriving a shape.
    NotDeclared = 0,
    /// The caller's `want` was delivered as asked.
    Honoured = 1,
    /// The caller's `want` was displaced by the truth state, and `shape`
    /// names the state that displaced it — asked `Singular`, state
    /// `Contested`, answered `Contested`.
    Displaced = 2,
}

impl Default for ShapeDispositionWire {
    /// A frame that says nothing about how its shape was reached declared
    /// nothing, which is the only reading that does not credit the engine
    /// with an inference it is forbidden to make.
    fn default() -> Self {
        Self::NotDeclared
    }
}

/// The `(subject, predicate)` cell a caller declares a question to be about.
///
/// Both halves or neither: the cell index is keyed on the pair and addressable
/// by the pair alone, so half a declaration addresses nothing. The caller
/// decides *which* cell and the engine decides its *value* — a candidate
/// ranked first does not win on that account.
///
/// A kind is deliberately absent. A kind is a row filter and never a key
/// column, and one cell may hold rows of several kinds; putting one in the
/// address would make a declared cell unaddressable.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct ResolvedCell {
    /// The subject's resolved entity id. `[0; 16]` declares no subject, which
    /// leaves the cell unaddressed.
    #[serde(with = "crate::wire::cbor::byte_array16")]
    pub subject: WireUuid,
    /// The canonical `"namespace:name"` predicate qname. Empty declares no
    /// predicate, which leaves the cell unaddressed.
    pub predicate: String,
}

impl ResolvedCell {
    /// Whether this declaration addresses a cell at all. A pair missing
    /// either half addresses nothing, and a claim shape asked for against it
    /// is refused.
    #[must_use]
    pub fn addresses_a_cell(&self) -> bool {
        self.subject != [0u8; 16] && !self.predicate.is_empty()
    }
}

/// One claim in a shaped answer — the value the cell index returned, not a
/// memory that mentions it.
///
/// Subject and predicate are not repeated here: every claim in one answer
/// comes from the one cell the frame echoes in [`RecallResponseFrame::cell`].
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct ClaimView {
    /// The claim's statement id — the handle `STATEMENT_SUPERSEDE`,
    /// `STATEMENT_RETRACT`, `STATEMENT_VOID` and
    /// `STATEMENT_RESOLVE_CONFLICT` name, so a contested answer is
    /// addressable by the operation that closes it.
    #[serde(with = "crate::wire::cbor::byte_array16")]
    pub statement_id: WireUuid,
    /// Rendered object: the entity's canonical name for an entity object, the
    /// formatted scalar for a literal.
    pub object_label: String,
    /// The object's entity id when the object **is** an entity; `None` for a
    /// literal. `object_label` alone cannot answer "is this an entity?", and
    /// guessing from the label invents links for a literal whose text happens
    /// to equal an entity's name.
    #[serde(default, with = "crate::wire::opt_byte_array16")]
    pub object_entity_id: Option<WireUuid>,
    /// The typed literal the claim states — a `Time` (`"T09:30"`), text, an
    /// amount — so a caller compares values by type, never by the label;
    /// `None` for an entity object.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub object_value: Option<StatementValueWire>,
    /// The claim's stored state. `Contested` on every claim of a contested
    /// cell; `Current` on a `Singular` or `Set` member.
    pub state: ClaimStateWire,
    /// Whether the source affirms the value or denies it. A `Negative` claim
    /// says what the subject does not hold: it is never a value of its cell,
    /// so render it as "not X" or hide it, never as the value held.
    pub polarity: Polarity,
    /// The claim's trust tier: `0` Reported, `1` Observed, `2` Asserted,
    /// `3` Curated. Every operation that moves a claim's currency requires
    /// the highest tier present in the cell, so a caller reads these to know
    /// whether it may close a contest at all.
    pub tier: u8,
    /// Reported, and it decides nothing. Confidence is not a rung of the
    /// resolution ladder: letting it arbitrate would mean the party that
    /// writes most often wins.
    pub confidence: f32,
    /// Start of the claim's world-time validity window. `0` when unbounded.
    pub valid_from_unix_nanos: u64,
    /// End of the claim's world-time validity window, exclusive. `0` when the
    /// claim has no end. A claim whose end is in the past is still `Current`
    /// and merely not in force, which answers `Empty` with reason
    /// `NotInForce` rather than naming a state.
    pub valid_to_unix_nanos: u64,
    /// The memories this claim cites. A caller checks these against
    /// [`RecallResponseFrame::memories`] to see which of them the answer
    /// could not show; `evidence_complete` is the engine's own verdict on the
    /// same question.
    pub evidence: Vec<WireMemoryId>,
}

/// RECALL scope selector. `Space` (default) serves the caller's single
/// `(namespace, space)` on its shard; `Namespace` spans every space in the
/// caller's namespace via the server's cross-shard fan-out + global merge, and
/// never crosses namespaces. Mirrors the server's `RecallScopeWire`.
///
/// Encoded as the variant name string (`"Space"` / `"Namespace"`), matching the
/// server. The [`RecallRequest::scope`] field is always present on the wire,
/// exactly as the server serializes it — a plain recall carries `"Space"`.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq, Serialize, Deserialize)]
pub enum RecallScopeWire {
    /// The caller's single space (default).
    #[default]
    Space,
    /// Every space in the caller's namespace (cross-shard fan-out + merge).
    Namespace,
}

/// RECALL (`0x0021`).
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct RecallRequest {
    pub cue_text: String,
    pub subject_name: String,
    /// How many results to return. `0` is the documented sentinel for "use
    /// the server's default", not a request for nothing.
    ///
    /// **An over-cap value is clamped, never refused.** The server's cap is a
    /// safety bound, so a large number produces a short result set and no
    /// error. Do not expect a validation failure here, and do not treat
    /// `results.len() < max_results` as an error: it is the normal answer
    /// both when the cap applied and when there simply were fewer matches.
    pub max_results: u32,
    pub confidence_threshold: f32,
    /// Sessions to scope the recall to. `None` or empty = no restriction.
    /// Capped at [`SESSION_FILTER_MAX_ENTRIES`]; over that is
    /// `InvalidArgument`.
    pub session_filter: Option<Vec<WireSessionId>>,
    pub age_bound_unix_nanos: Option<u64>,
    pub as_of_record_time_unix_nanos: Option<u64>,
    /// Empty selects all kinds.
    #[serde(default)]
    pub kinds: Vec<MemoryKindWire>,
    #[serde(skip_serializing_if = "Option::is_none", default)]
    pub speaker: Option<String>,
    #[serde(
        skip_serializing_if = "Option::is_none",
        default,
        with = "crate::wire::opt_byte_array16"
    )]
    pub entity: Option<WireUuid>,
    /// Selects current memories when omitted.
    #[serde(default)]
    pub state: MemoryListStateWire,
    pub salience_floor: f32,
    pub include_edges: bool,
    #[serde(default = "recall_graph_default")]
    pub include_graph: bool,
    pub include_text: bool,
    #[serde(with = "crate::wire::opt_byte_array16")]
    pub txn_id: Option<WireUuid>,
    /// Opt-in per-stage observability. When `true`, the final response frame
    /// carries a populated `trace: RecallTrace`; when `false` (the default)
    /// the field is absent and the read pays nothing.
    #[serde(default)]
    pub trace: bool,
    /// Effective identity this recall runs as. `None` (omitted on the wire)
    /// means the op runs as the connection's own key-bound identity.
    #[serde(skip_serializing_if = "Option::is_none", default)]
    pub act_as: Option<ActAs>,
    /// Recall scope: the caller's single space (default) or every space in its
    /// namespace. Always serialized, exactly as the server does (`#[serde(default)]`,
    /// no skip) — a plain recall carries `scope: "Space"`.
    #[serde(default)]
    pub scope: RecallScopeWire,
    /// The shape the caller asks the answer to take.
    ///
    /// Honoured, refused, or displaced by the truth state with that state
    /// named — never approximated, and never silently. `None` (the common
    /// case, omitted on the wire) declares no shape and resolves to
    /// `Passages`, which the response reports as not-declared rather than as
    /// an inference: the engine never derives a shape from the cue.
    ///
    /// `Singular` or `Set` asked for with no [`Self::resolved_cell`] is
    /// refused `InvalidArgument`, with `Passages` named as the alternative —
    /// answering `Passages` instead would be an approximation of the shape
    /// the caller asked for.
    #[serde(skip_serializing_if = "Option::is_none", default)]
    pub want: Option<WantWire>,
    /// The `(subject, predicate)` cell the question is about, declared by the
    /// caller.
    ///
    /// This is the truth-side address: resolution reads the cell index by
    /// lookup, so the pair names the claim whose value is the answer. `None`
    /// (omitted on the wire) declares no cell, and then no claim shape is
    /// reachable — the answer is `Passages`, the honest shape for a question
    /// the engine could not locate.
    ///
    /// Distinct from [`Self::subject_name`], which seeds a rank lane and
    /// never addresses a cell.
    #[serde(skip_serializing_if = "Option::is_none", default)]
    pub resolved_cell: Option<ResolvedCell>,
    /// Keyset cursor into a `Set` answer's claims: empty on the first page,
    /// then the `claims_next_cursor` the previous response carried. A `Set`
    /// is complete and paged, never cut by a candidate bound, and
    /// [`Self::max_results`] bounds the page.
    pub claims_cursor: Vec<u8>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub event_operator: Option<EventOperatorWire>,
    /// When the asked-about memories were said; see [`RecallTimeWindowWire`].
    /// `None` (omitted on the wire) still reads numeric dates the cue writes
    /// with a year.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub time_window: Option<RecallTimeWindowWire>,
}

/// One streaming RECALL_RESP frame (`0x00A1`).
///
/// The frame carries two channels, and the difference between them is the
/// whole of the answer model: [`Self::claims`] is the **answer** — the value
/// the cell index returned — and [`Self::memories`] is the **evidence** for
/// it. A `Passages` answer has no claim and the memories are the answer; a
/// `Singular` answer is one claim plus the memories that evidence it, which
/// may be several.
///
/// `shape`, `shape_disposition`, `empty_reason`, `emptied_by_state` and
/// `cell` are decided by a cell-index lookup before retrieval runs, so every
/// frame of one RECALL carries them identically.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct RecallResponseFrame {
    /// The shape of this answer.
    pub shape: AnswerShapeWire,
    /// Whether the shape was asked for, and whether the truth state displaced
    /// what was asked for.
    pub shape_disposition: ShapeDispositionWire,
    /// Which of `Empty`'s three reasons applies. `Some` iff `shape` is
    /// [`AnswerShapeWire::Empty`].
    #[serde(skip_serializing_if = "Option::is_none", default)]
    pub empty_reason: Option<EmptyReasonWire>,
    /// The state that emptied the cell. `Some` iff `empty_reason` is
    /// [`EmptyReasonWire::NoCurrentClaim`]: the other two name no state,
    /// because no claim was ever there and because time eligibility is not a
    /// state.
    ///
    /// Never `Contested`. A contested cell presents to the cell index as
    /// exactly "the cell exists and nothing is current", which is `Empty`'s
    /// own condition; the contest index is what separates them, and when the
    /// two disagree the contest index wins — so a contested cell answers
    /// `Contested` and never `Empty`.
    #[serde(skip_serializing_if = "Option::is_none", default)]
    pub emptied_by_state: Option<ClaimStateWire>,
    /// The cell this answer was resolved over, echoed as the engine resolved
    /// it. `None` when the caller declared no cell, which is also the only
    /// case in which no claim shape was reachable.
    #[serde(skip_serializing_if = "Option::is_none", default)]
    pub cell: Option<ResolvedCell>,
    /// The claims the resolution returned: exactly one for `Singular`, one
    /// page of the complete current set for `Set`, every contesting claim for
    /// `Contested`, and empty for every other shape.
    ///
    /// Read from the cell index, so this list is **not** subject to the
    /// per-memory graph-enrichment caps and **not** filtered to current rows:
    /// a `Contested` cell has no current row and every claim in it must still
    /// be reported.
    pub claims: Vec<ClaimView>,
    /// Keyset cursor for the next page of a `Set`'s claims. Empty when this
    /// page is the last — and a `Set` is complete, so an empty cursor means
    /// the caller has the whole cell.
    pub claims_next_cursor: Vec<u8>,
    /// Whether every memory the answer's claims cite is present in
    /// [`Self::memories`].
    ///
    /// False when a filter, `exclude`, the token budget, the diversity penalty
    /// or a declining lane removed a row the cell cites — *"this is true and I
    /// could not show you why"*. The shape never moves because of it. For
    /// `Passages` the candidate set is itself the evidence, so any drop makes
    /// it false; for `Scalar` the count runs over the complete filter set, so
    /// it is true; for `Empty` there is no claim and so nothing that could be
    /// missing.
    pub evidence_complete: bool,
    /// Whether a `Passages` answer found anything that answers the cue;
    /// `Unjudged` for every other shape.
    #[serde(default)]
    pub relevance: RecallRelevanceWire,
    /// Whether the entities the cue names hold the facts that answer it.
    /// Absent when the recall did not check: a cell, event or scalar answer,
    /// or a cue that names no known entity.
    #[serde(skip_serializing_if = "Option::is_none", default)]
    pub premise: Option<PremiseWire>,
    /// The memories that evidence the answer. For `Passages` these are the
    /// answer; for every claim shape they are its provenance.
    pub memories: Vec<MemoryResult>,
    /// What each holder the cue binds has under the spans the cue binds,
    /// past the hit limit. Omitted from the wire when empty.
    #[serde(default, skip_serializing_if = "Sets::is_empty")]
    pub sets: Sets,
    /// Discovery paths in complete-first order, or one complete checked path.
    /// Omitted from the wire when empty.
    #[serde(default, skip_serializing_if = "Paths::is_empty")]
    pub paths: Paths,
    pub is_final: bool,
    pub cumulative_count: u32,
    pub estimated_remaining: Option<u32>,
    /// Per-stage read-pipeline trace, present only on the final frame and only
    /// when the request set `trace = true`; `None` otherwise.
    #[serde(skip_serializing_if = "Option::is_none", default)]
    pub trace: Option<Box<RecallTrace>>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub event_result: Option<EventResultWire>,
    /// Result of an opt-in checked relationship query, on the final frame.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub checked_answer: Option<Box<CheckedAnswerWire>>,
    /// The space's settled watermark when the read started: every write at or
    /// below this LSN is fully visible to this read (meaning, links, facts).
    /// A memory matched by text can be newer.
    #[serde(default)]
    pub settled_through_lsn: u64,
    /// The space's newest accepted write when the read started.
    #[serde(default)]
    pub accepted_write_lsn: u64,
    /// The part of the read pipeline this answer was read without. Absent
    /// from the wire when the recall ran whole.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub degraded: Option<RecallDegradedWire>,
}

/// A part of the read pipeline a recall answered without. Absent when the
/// recall ran whole.
#[derive(
    Clone,
    Copy,
    Debug,
    Eq,
    PartialEq,
    Hash,
    serde_repr::Serialize_repr,
    serde_repr::Deserialize_repr,
)]
#[repr(u8)]
pub enum RecallDegradedWire {
    /// The cue has no eligible cached query vector. Recall uses local term,
    /// entity and structured matches without the semantic lane.
    SemanticUnavailable = 0,
    /// The graph walk of a chain of relations stopped at the deadline before
    /// its last relation: the frame's paths include partial ones marked
    /// `deadline`. A recall that also lost semantic information reports that
    /// marker instead.
    GraphWalk = 1,
    /// The semantic lane stopped at the end of its share of the deadline after
    /// scoring part of the space: a memory it did not reach can be missing from
    /// the answer. Every returned memory's rank and score are exact. Reported
    /// over `SemanticApproximate` and `GraphWalk`.
    SemanticPartial = 2,
    /// The semantic lane's candidates came from the space's approximate index:
    /// a memory the index did not offer can be missing from the answer. Every
    /// returned memory was re-read and re-scored exactly. Reported over
    /// `GraphWalk`.
    SemanticApproximate = 3,
    /// Binding the cue's subject slots against the space's inventory stopped at
    /// its share of the deadline or its work allowance before every slot was
    /// bound: a memory reached only through an unbound slot can be missing from
    /// the answer. Every returned memory's rank and score are exact. Reported
    /// over `SemanticApproximate` and `GraphWalk`.
    SlotsPartial = 4,
}

impl RecallResponseFrame {
    /// Whether this answer is the explicit "nothing" a cell-index read
    /// produces, as opposed to a `Passages` answer that happens to carry no
    /// memories. The two are different answers: only the first says the
    /// engine looked at a cell and found no current claim, a distinction a
    /// top-K response structurally cannot carry.
    #[must_use]
    pub fn is_explicitly_empty(&self) -> bool {
        self.shape == AnswerShapeWire::Empty
    }

    /// The claims disputing a contested cell. Empty for every other shape,
    /// including a `Set` that happens to carry several claims.
    #[must_use]
    pub fn contesting_claims(&self) -> &[ClaimView] {
        if self.shape == AnswerShapeWire::Contested {
            &self.claims
        } else {
            &[]
        }
    }
}

/// Per-stage observability for one RECALL, surfaced on the final frame when
/// the request opted in with `trace = true`.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct RecallTrace {
    pub occurrence: RecallTraceOccurrence,
    pub retrievers: Vec<RecallTraceRetriever>,
    /// Semantic read work, one entry per space in first-read order.
    pub space_reads: Vec<RecallTraceSpaceRead>,
    pub filter_chain: RecallTraceFilterChain,
    /// Post-fusion reordering outcome, carried on every traced recall. A
    /// present block does not mean the cross-encoder ran; see
    /// `RecallTraceRerank::applied`.
    pub rerank: Option<RecallTraceRerank>,
    pub total_latency_ms: f64,
    /// Planning wall-time before any lane ran, in microseconds. Absent when
    /// the recall executed a plan made elsewhere.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub plan_micros: Option<u64>,
    /// The part of planning spent reading the space's statistics, in microseconds.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub plan_stats_micros: Option<u64>,
    /// Wall-time of the bind stage, the recall's first execution stage: binding
    /// the cue's subject slots against the space's inventory, in microseconds.
    /// Not part of `plan_micros`. Absent when the recall planned no binding.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub bind_micros: Option<u64>,
    /// Full-detail mode only: per-fused-item score breakdown by
    /// contributing lane. `None` when trace detail wasn't requested or
    /// fusion produced nothing.
    pub fusion: Option<RecallTraceFusion>,
    /// What happened between the post-fusion order and the rows handed to
    /// resolution. Empty vectors mean the stage moved and removed nothing.
    pub assembly: RecallTraceAssembly,
    /// Which stage removed each row the answer cites but the caller did not
    /// receive. This is what accounts for `evidence_complete = false`.
    pub resolution: RecallTraceResolution,
    /// Query-embedding cost for this recall.
    pub embed: RecallTraceEmbed,
    pub diagnostics: RecallTraceDiagnostics,
    /// Trace of the discovery graph walk, present only when that walk ran.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub walk: Option<RecallTraceWalk>,
}

/// Work performed by the occurrence walk and the second hop.
#[derive(Clone, Debug, Default, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct RecallTraceOccurrence {
    pub seeds: usize,
    /// Reached memories no direct lane found, admitted below every lane
    /// candidate.
    pub admissions: usize,
    /// Distinct memories the walk and the hop reached, lane-found ones
    /// included.
    pub reached: usize,
    pub visited: usize,
    pub cap: Option<RecallTraceOccurrenceCap>,
    pub hop: RecallTraceHop,
}

/// The second hop: seed memory, bridge entity, target memory.
#[derive(Clone, Debug, Default, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct RecallTraceHop {
    /// Index reads spent; never more than the hop's fixed bound.
    pub reads: usize,
    /// Bridges skipped because more memories mention them than one bridge
    /// may reach.
    pub hubs_skipped: usize,
    /// Steps refused because the target's text does not witness a spelling
    /// consistent with the seed's.
    pub steps_rejected_by_witness: usize,
    /// One path per reached memory, strongest first.
    pub paths: Vec<RecallTraceHopPath>,
}

/// How one memory was reached: `seed -[r1]-> entity -[r2]-> target`.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct RecallTraceHopPath {
    pub seed: WireMemoryId,
    /// The seed's statement binding the entity; `None` when the seed binds it
    /// by mention only.
    #[serde(with = "crate::wire::opt_byte_array16")]
    pub r1: Option<WireUuid>,
    #[serde(with = "crate::wire::cbor::byte_array16")]
    pub entity: WireUuid,
    /// The target's statement binding the entity; `None` when the target is
    /// reached through a mention or a witnessed spelling.
    #[serde(with = "crate::wire::opt_byte_array16")]
    pub r2: Option<WireUuid>,
    pub target: WireMemoryId,
    /// The seed's fused score times the cue's similarity to the target's
    /// evidence.
    pub path_score: f64,
    /// Edges from the seed: always 2.
    pub depth: u8,
    /// Whether the target entered the ranking through this path; `false`
    /// when a direct lane had already found it.
    pub admitted: bool,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum RecallTraceOccurrenceCap {
    RecordSeeds,
    Peers,
    Visited,
    Candidates,
    Hydration,
    Deadline,
}

/// Bounded diagnostics from resident recall.
#[derive(Clone, Debug, Default, PartialEq, serde::Serialize, serde::Deserialize)]
pub struct RecallTraceDiagnostics {
    pub lexical_terms: Vec<String>,
    pub scorer_promotions: Vec<RecallTraceScorerPromotion>,
    pub scores: Vec<RecallTraceScore>,
    pub graph_seed_ids: Vec<WireMemoryId>,
    pub graph_peer_ids: Vec<WireMemoryId>,
    pub graph_truncations: u64,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub multihop: Option<MultihopRecallTrace>,
    /// How a passage recall judged whether it found anything.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub relevance: Option<RecallTraceRelevance>,
    /// Parts of the frame's evidence a read fault left out; empty when the
    /// frame carries every claim and set the recall read.
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub omitted_evidence: Vec<RecallTraceEvidencePart>,
}

/// A part of a recall frame's evidence.
#[derive(Clone, Copy, Debug, PartialEq, Eq, serde::Serialize, serde::Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum RecallTraceEvidencePart {
    /// The structured claims on the hits.
    Claims,
    /// The frame's sets.
    Sets,
}

/// The populations a passage recall measured from the space's answered
/// questions, and the evidence each judged hit held. Cosines are at the
/// statement-vector width.
#[derive(Clone, Debug, Default, PartialEq, serde::Serialize, serde::Deserialize)]
pub struct RecallTraceRelevance {
    pub verdict: RecallRelevanceWire,
    /// Question-to-memory cosines: to the memory the question was generated
    /// from, and to other memories.
    pub memory_scale: Option<RecallTraceCosineScale>,
    /// Question-to-question cosines: two questions of one memory, and
    /// questions of different memories.
    pub question_scale: Option<RecallTraceCosineScale>,
    /// Question-to-statement cosines: a question to the statements of the
    /// memory it was generated from, and a question to other memories'
    /// statements or a memory's contrast question to its statements.
    pub statement_scale: Option<RecallTraceCosineScale>,
    /// Every judged candidate in rank order, including those a `NoMatch`
    /// answer did not return.
    pub hits: Vec<RecallTraceHitEvidence>,
}

/// Two measured cosine populations and the least measured cosine whose
/// confidence reaches one half.
#[derive(Clone, Debug, Default, PartialEq, serde::Serialize, serde::Deserialize)]
pub struct RecallTraceCosineScale {
    pub answering: u32,
    pub other: u32,
    pub floor: Option<f32>,
}

/// The evidence one judged hit held; each confidence is in `[0, 1]` with
/// one half its decision point.
#[derive(Clone, Debug, Default, PartialEq, serde::Serialize, serde::Deserialize)]
pub struct RecallTraceHitEvidence {
    pub memory_id: WireMemoryId,
    pub cosine: Option<f32>,
    pub memory: Option<f32>,
    pub question_cosine: Option<f32>,
    pub question: Option<f32>,
    /// The cue's cosine to the memory's closest stored statement.
    pub statement_cosine: Option<f32>,
    pub statement: Option<f32>,
    pub terms: Option<f32>,
    pub structured: bool,
    pub confidence: f32,
}

/// Memory candidates emitted by one scorer before fusion.
#[derive(Clone, Debug, Default, PartialEq, serde::Serialize, serde::Deserialize)]
pub struct RecallTraceScorerPromotion {
    pub scorer: String,
    pub memory_ids: Vec<WireMemoryId>,
}

/// Diversity changes position without changing the weighted score.
#[derive(Clone, Debug, Default, PartialEq, serde::Serialize, serde::Deserialize)]
pub struct RecallTraceScore {
    pub memory_id: WireMemoryId,
    pub before_weight: f64,
    pub after_weight: Option<f64>,
    pub rank_before_diversity: Option<u32>,
    pub rank_after_diversity: Option<u32>,
}

fn recall_graph_default() -> bool {
    true
}

/// What one space's semantic read did during RECALL.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(remote = "RecallTraceSpaceRead")]
pub struct RecallTraceSpaceRead {
    #[serde(with = "crate::wire::cbor::byte_array16")]
    pub space: [u8; 16],
    /// Published frame counts when the space read began; absent if unavailable.
    pub tip: Option<RecallTraceSpaceTip>,
    pub coverage: RecallTraceCoverage,
    pub strategy: RecallTraceReadStrategy,
    /// Frame-scan counters are absent for graph walks without a scan report.
    pub frames_opened: Option<u64>,
    /// Rows the read took from the space: every row an exact scan visited, or
    /// every candidate an index probe re-read. Absent without a scan report.
    pub rows_visited: Option<u64>,
    pub rows_scored: Option<u64>,
    pub rows_dropped_dead: Option<u64>,
    /// Hits across this space's reads, including repeated retrieval passes.
    pub hits: u64,
    /// Shared graph walks charge their elapsed time to every participating
    /// space; these latencies must not be summed across those spaces.
    pub latency_micros: u64,
    /// The access path the plan chose for this read before it ran, beside what
    /// `strategy`, `coverage` and the counters report it carried out. Absent
    /// when the read was not planned from the space's statistics.
    pub planned: Option<RecallTraceVectorPlan>,
    /// Measured probe work, present for a disk IVF read.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub disk_ivf: Option<RecallTraceDiskIvf>,
}

impl RecallTraceSpaceRead {
    fn validate_disk_ivf(&self) -> Result<(), &'static str> {
        if (self.strategy == RecallTraceReadStrategy::DiskIvf) == self.disk_ivf.is_some() {
            Ok(())
        } else {
            Err("disk_ivf work must accompany exactly the disk IVF read strategy")
        }
    }
}

impl Serialize for RecallTraceSpaceRead {
    fn serialize<S: serde::Serializer>(&self, serializer: S) -> Result<S::Ok, S::Error> {
        self.validate_disk_ivf()
            .map_err(serde::ser::Error::custom)?;
        RecallTraceSpaceRead::serialize(self, serializer)
    }
}

impl<'de> Deserialize<'de> for RecallTraceSpaceRead {
    fn deserialize<D: serde::Deserializer<'de>>(deserializer: D) -> Result<Self, D::Error> {
        let read = RecallTraceSpaceRead::deserialize(deserializer)?;
        read.validate_disk_ivf().map_err(serde::de::Error::custom)?;
        Ok(read)
    }
}

/// Work performed by the disk IVF probe before returning its candidates.
#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize, Deserialize)]
pub struct RecallTraceDiskIvf {
    pub planned_lists: u64,
    /// Lists processed by the probe, including lists served from the cache.
    pub lists_read: u64,
    /// Sealed chunks opened successfully during this probe.
    pub chunks_opened: u64,
    /// Chunks skipped because their key domain was erased, including cached chunks.
    pub chunks_erased: u64,
    /// Codes scored from the published chunks and resident tails.
    pub codes_scored: u64,
    /// Full vector rows opened and scored exactly by the probe.
    pub rows_opened: u64,
    /// Full vector rows read for reranking, before admission and pruning.
    pub rows_reranked: u64,
    /// Requested chunk and vector extents returned by the two I/O rounds.
    pub bytes_read: u64,
    /// Decoded chunk cache hits at probe preparation.
    pub cache_hits: u64,
    pub cache_temperature: RecallTraceIvfCacheTemperature,
    pub io_wait_us: u64,
    /// Worker handoff and wake time for the probe's list and rerank steps.
    pub hop_us: u64,
    /// The probe finished its planned rounds and covered the pending backlog.
    pub complete: bool,
}

/// The mix of decoded chunk cache lookups for one IVF probe.
#[derive(
    Clone, Copy, Debug, Eq, PartialEq, serde_repr::Serialize_repr, serde_repr::Deserialize_repr,
)]
#[repr(u8)]
pub enum RecallTraceIvfCacheTemperature {
    Unobserved = 0,
    Cold = 1,
    Mixed = 2,
    Warm = 3,
}

/// The memory-vector access path a recall planned for one space.
#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize, Deserialize)]
pub struct RecallTraceVectorPlan {
    pub path: RecallTraceVectorPath,
    /// Which rows feed the path and how the read's filter is applied.
    pub regime: RecallTraceVectorRegime,
    /// The probe beam of an `Ann` path; absent on an exact or `Ivf` path.
    pub ef: Option<u32>,
    /// Committed memory rows the plan counted: the counted matches for an
    /// `OverMatches` or `MatchAware` regime, else the space's rows. A
    /// transaction's own pending writes are scored beside them and not counted.
    /// Absent when the plan had no row count.
    pub rows: Option<u64>,
    /// The planned cost of the path in microseconds: the whole exact scan for
    /// `Exact` and `ExactBounded`, one probe with its re-scores for `Ann`.
    /// Absent while the shard has not measured that cost.
    pub estimate_micros: Option<u64>,
    /// The part of the request's remaining time the read may spend, in
    /// microseconds; absent when the read runs to the request deadline.
    pub share_micros: Option<u64>,
    /// The plan asked for the space's approximate index to be built for later
    /// reads.
    pub index_wanted: bool,
}

/// Which rows feed a planned memory-vector read and how its filter is applied.
#[derive(
    Clone, Copy, Debug, Eq, PartialEq, serde_repr::Serialize_repr, serde_repr::Deserialize_repr,
)]
#[repr(u8)]
pub enum RecallTraceVectorRegime {
    /// The read admits every row of the path.
    Unfiltered = 0,
    /// An exact scan whose filter drops excluded rows.
    ScanFiltered = 1,
    /// Only the counted matches are read and scored exactly.
    OverMatches = 2,
    /// The index probes only lists holding admitted rows and scores admitted keys.
    MatchAware = 3,
    /// The index probe is deepened by the filter's inverse selectivity and its
    /// re-read is post-filtered.
    Deepened = 4,
}

/// How a planned memory-vector read takes rows from the space.
#[derive(
    Clone, Copy, Debug, Eq, PartialEq, serde_repr::Serialize_repr, serde_repr::Deserialize_repr,
)]
#[repr(u8)]
pub enum RecallTraceVectorPath {
    /// Every row scored exactly; the estimate fits the share, or no cost is
    /// measured yet.
    Exact = 0,
    /// The approximate index probed, every candidate re-scored exactly.
    Ann = 1,
    /// The estimate does not fit its share and no index is ready: rows are
    /// scored exactly until the share ends.
    ExactBounded = 2,
    /// The disk IVF index probed at its calibrated depth, with exact reranking.
    Ivf = 3,
}

/// Published counts in the space's active vector segment.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct RecallTraceSpaceTip {
    pub frames: u64,
    pub rows: u64,
}

/// Resident coverage proved for a space read.
#[derive(
    Clone, Copy, Debug, Eq, PartialEq, serde_repr::Serialize_repr, serde_repr::Deserialize_repr,
)]
#[repr(u8)]
pub enum RecallTraceCoverage {
    Empty = 0,
    Covered = 1,
    Behind = 2,
    Diverged = 3,
    /// No resident coverage measurement was available for this read.
    Unavailable = 255,
}

/// The search used to read a space.
#[derive(
    Clone, Copy, Debug, Eq, PartialEq, serde_repr::Serialize_repr, serde_repr::Deserialize_repr,
)]
#[repr(u8)]
pub enum RecallTraceReadStrategy {
    Rescore = 0,
    CodesThenRescore = 1,
    ResidentHnsw = 2,
    SharedHnsw = 3,
    /// Repeated reads of this space used different strategies.
    Mixed = 4,
    DiskIvf = 5,
}

/// What one retriever lane did during a traced RECALL.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct RecallTraceRetriever {
    pub name: RetrieverNameWire,
    /// The lane this entry reports. Several statement lanes share the
    /// `Statement` name; the lane tells them apart (`hype` for answered
    /// questions).
    pub lane: RecallTraceLane,
    pub status: RecallTraceRetrieverStatus,
    /// Skip reason for `Skipped`, error message for `Failure`; empty otherwise.
    pub status_detail: String,
    pub latency_ms: f64,
    pub candidate_count: u32,
    /// Only populated in full-detail mode: the raw candidates this lane
    /// contributed before fusion, in the lane's own rank order.
    pub candidates: Vec<RecallTraceCandidate>,
}

/// One retriever-lane candidate surfaced in full-detail trace mode.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct RecallTraceCandidate {
    /// Raw id of the surfaced item — a memory, statement, entity, or relation
    /// id depending on `kind`. All are `u128` on the wire.
    pub item_id: WireMemoryId,
    /// How to interpret `item_id`.
    pub kind: RecallCandidateKind,
    /// A human-readable label — memory text, entity name, or a rendered
    /// statement/relation. Full-detail mode only; truncated server-side.
    pub text: String,
    /// This lane's raw score for this item.
    pub score: f32,
}

/// The kind of typed-graph item a retriever lane surfaced. The graph lane emits
/// entities and relations (not memories), so a candidate is not always a memory
/// — `kind` tells the client how to interpret `RecallTraceCandidate::item_id`.
#[derive(
    Clone, Copy, Debug, Eq, PartialEq, serde_repr::Serialize_repr, serde_repr::Deserialize_repr,
)]
#[repr(u8)]
pub enum RecallCandidateKind {
    Memory = 0,
    Statement = 1,
    Entity = 2,
    Relation = 3,
}

/// Terminal status of a retriever lane in a RECALL trace.
#[derive(
    Clone, Copy, Debug, Eq, PartialEq, serde_repr::Serialize_repr, serde_repr::Deserialize_repr,
)]
#[repr(u8)]
pub enum RecallTraceRetrieverStatus {
    Success = 0,
    Skipped = 1,
    Timeout = 2,
    Failure = 3,
}

/// Kind of a [`RecallTraceDroppedId`], disambiguating which id-space the
/// paired `id` belongs to. Mirrors the pipeline-internal `RankedItemId`,
/// which the supersession/as-of filter steps and the final limit truncation
/// can drop items from — unlike the type/temporal/confidence/tombstone
/// steps, supersession, as-of, and limit can drop `Statement` and
/// `Relation` items, not just `Memory` ones, so a plain (untagged)
/// `WireMemoryId` can't represent what those three steps removed.
#[derive(
    Clone, Copy, Debug, Eq, PartialEq, serde_repr::Serialize_repr, serde_repr::Deserialize_repr,
)]
#[repr(u8)]
pub enum RankedItemKindWire {
    Memory = 0,
    Statement = 1,
    Entity = 2,
    Relation = 3,
}

/// One id a filter-chain step dropped, tagged with which id-space it came
/// from. Used where a step can drop non-`Memory` items (supersession,
/// as-of, and the final limit truncation all operate on the fused
/// `RankedItemId` set, which includes `Statement`/`Relation`/`Entity`
/// alongside `Memory`).
#[derive(Clone, Copy, Debug, PartialEq, Serialize, Deserialize)]
pub struct RecallTraceDroppedId {
    pub kind: RankedItemKindWire,
    pub id: u128,
}

/// Filter-chain survivor counts after each step. `before` counts every fused
/// candidate; each one is either returned or named in exactly one
/// `dropped_by_*` list (each list is capped at 64 ids; the counts are exact).
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct RecallTraceFilterChain {
    pub before: u32,
    /// Candidates whose salience at the read time reaches the recall's
    /// `salience_floor`.
    pub after_salience: u32,
    pub after_type: u32,
    pub after_temporal: u32,
    pub after_confidence: u32,
    pub after_tombstone: u32,
    pub after_supersession: u32,
    pub after_as_of: u32,
    /// Candidates left once every `Consolidated` memory whose sources all
    /// rank ahead of it is withheld.
    pub after_summary: u32,
    pub after_limit: u32,
    /// Only populated in full-detail mode: the memories under the recall's
    /// salience floor (empty = nothing dropped here).
    pub dropped_by_salience: Vec<RecallTraceDroppedId>,
    /// Only populated in full-detail mode: which memory ids were removed
    /// by this specific filter step (empty = nothing dropped here).
    pub dropped_by_type: Vec<WireMemoryId>,
    /// Only populated in full-detail mode: which memory ids were removed
    /// by this specific filter step (empty = nothing dropped here).
    pub dropped_by_temporal: Vec<WireMemoryId>,
    /// Only populated in full-detail mode: which memory ids were removed
    /// by this specific filter step (empty = nothing dropped here).
    pub dropped_by_confidence: Vec<WireMemoryId>,
    /// Only populated in full-detail mode: which memory ids were removed
    /// by this specific filter step (empty = nothing dropped here).
    pub dropped_by_tombstone: Vec<WireMemoryId>,
    /// Only populated in full-detail mode: which ids were removed by
    /// supersession, kind-tagged since this step drops `Statement` and
    /// `Relation` items, not just `Memory` ones (empty = nothing dropped
    /// here).
    pub dropped_by_supersession: Vec<RecallTraceDroppedId>,
    /// Only populated in full-detail mode: which ids the bi-temporal
    /// as-of filter removed, kind-tagged since this step drops `Statement`
    /// items (empty = nothing dropped here).
    pub dropped_by_as_of: Vec<RecallTraceDroppedId>,
    /// Only populated in full-detail mode: the `Consolidated` memories
    /// withheld because every source they derive from ranks ahead of them
    /// (empty = nothing dropped here).
    pub dropped_by_summary: Vec<RecallTraceDroppedId>,
    /// Only populated in full-detail mode: which ids the final `limit`
    /// truncation removed, kind-tagged since the truncated tail can
    /// contain any item kind (empty = nothing dropped here).
    pub dropped_by_limit: Vec<RecallTraceDroppedId>,
}

/// Reordering outcome for one RECALL trace, covering the whole post-fusion
/// region: recency boost, then cross-encoder rerank, then diversity/MMR.
/// Carried on every traced recall, so its presence is not evidence that the
/// cross-encoder ran. `applied`, `candidates` and `latency_ms` describe the
/// cross-encoder stage alone.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct RecallTraceRerank {
    /// The cross-encoder's own verdict, and nothing wider. `false` does not
    /// distinguish a cross-encoder that is not loaded from one that scored
    /// the candidates and reordered nothing; `GET /v1/capabilities` reports
    /// `rerank: bool` for that.
    pub applied: bool,
    pub candidates: u32,
    pub latency_ms: f64,
    /// Full-detail mode only: the item order entering the post-fusion
    /// region. Empty unless the request asked for full trace detail.
    pub before_order: Vec<WireMemoryId>,
    /// Full-detail mode only: the item order leaving the post-fusion region.
    /// Its difference from `before_order` is the combined effect of recency
    /// boost, cross-encoder rerank and diversity/MMR, not the
    /// cross-encoder's alone. Empty unless the request asked for full trace
    /// detail.
    pub after_order: Vec<WireMemoryId>,
}

/// Per-fused-item RRF score plus the per-lane component scores that
/// contributed to it, surfaced on a `RecallTrace` when the request opted
/// into tracing.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct RecallTraceFusion {
    pub items: Vec<RecallTraceFusionItem>,
}

/// One fused item's RRF score plus the per-lane component scores that
/// contributed to it.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct RecallTraceFusionItem {
    pub memory_id: WireMemoryId,
    pub rrf_score: f32,
    pub lane_scores: Vec<(RetrieverNameWire, f32)>,
}

/// The cache-only query vector lookup in a traced RECALL.
#[derive(Clone, Copy, Debug, PartialEq, Serialize, Deserialize)]
pub struct RecallTraceEmbed {
    /// Zero for RECALL.
    pub cue_latency_ms: f64,
    /// Wall-time of the local query vector cache lookup, in milliseconds.
    pub query_latency_ms: f64,
    /// False for RECALL.
    pub query_reused_cue: bool,
    /// False for RECALL and omitted from its trace.
    #[serde(default, skip_serializing_if = "std::ops::Not::not")]
    pub query_hedge_fired: bool,
    /// False for RECALL and omitted from its trace.
    #[serde(default, skip_serializing_if = "std::ops::Not::not")]
    pub query_hedge_won: bool,
    /// Whether no eligible cached query vector was available for a cue.
    /// Absent from the wire when false.
    #[serde(default, skip_serializing_if = "std::ops::Not::not")]
    pub semantic_unavailable: bool,
}

/// What happened between the post-fusion order and the rows handed to
/// resolution: the graph-only admissions, the statement projection, and the
/// candidates the projector removed.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct RecallTraceAssembly {
    /// Candidates the cue-relevance guard moved behind every surviving row.
    pub graph_only: Vec<WireMemoryId>,
    /// Rows reached through a statement hit rather than a memory lane. The
    /// memory takes the statement's fused rank, so it can be returned ahead of
    /// memories the lanes ranked higher, or returned without appearing in
    /// `RecallTraceRerank::after_order` at all.
    pub statement_sourced: Vec<RecallTraceStatementSource>,
    /// Candidates the projector removed, and what removed each one. Removals
    /// the filter chain made are reported in `RecallTraceResolution::gaps`
    /// instead.
    pub projector_dropped: Vec<RecallTraceProjectorDrop>,
    /// The order resolution received.
    pub order_into_resolution: Vec<WireMemoryId>,
}

/// One row a statement hit surfaced, and the statement that surfaced it.
#[derive(Clone, Copy, Debug, PartialEq, Serialize, Deserialize)]
pub struct RecallTraceStatementSource {
    pub memory_id: WireMemoryId,
    #[serde(with = "crate::wire::cbor::byte_array16")]
    pub statement_id: WireUuid,
    /// Zero-based position in the fused order the projector walked.
    pub fused_rank: u32,
    pub fused_score: f32,
}

/// Why the projector removed a candidate. Integer discriminant on the wire.
#[derive(
    Clone, Copy, Debug, Eq, PartialEq, serde_repr::Serialize_repr, serde_repr::Deserialize_repr,
)]
#[repr(u8)]
pub enum RecallTraceProjectorDropCause {
    /// An entity or relation hit, which carries no memory to answer with.
    NotMemoryBacked = 0,
    /// A statement hit whose evidence chain names no memory.
    StatementHasNoEvidenceMemory = 1,
    /// The memory was already reached at a higher rank.
    DuplicateMemory = 2,
    MemoryRowMissing = 3,
    MemoryTombstoned = 4,
    /// The row's owner scope is outside the caller's namespace or space.
    OutOfCallerScope = 5,
}

/// One candidate the projector removed.
#[derive(Clone, Copy, Debug, PartialEq, Serialize, Deserialize)]
pub struct RecallTraceProjectorDrop {
    pub item: RecallTraceDroppedId,
    pub cause: RecallTraceProjectorDropCause,
}

/// The shape the resolution delivered, and the truth state that displaced the
/// requested one. Integer discriminant on the wire.
#[derive(
    Clone, Copy, Debug, Eq, PartialEq, serde_repr::Serialize_repr, serde_repr::Deserialize_repr,
)]
#[repr(u8)]
pub enum RecallTraceResolutionOutcome {
    /// No `want` was declared, which is not the same as nothing matching.
    NotDeclared = 0,
    Honoured = 1,
    DisplacedContested = 2,
    DisplacedEmptyNoCell = 3,
    DisplacedEmptyNoCurrentClaim = 4,
    DisplacedEmptyNotInForce = 5,
    DisplacedOneCurrentClaim = 6,
    DisplacedMultiValued = 7,
}

/// Which stage removed a row the answer cites. Integer discriminant on the
/// wire.
#[derive(
    Clone, Copy, Debug, Eq, PartialEq, serde_repr::Serialize_repr, serde_repr::Deserialize_repr,
)]
#[repr(u8)]
pub enum RecallTraceDropReason {
    Filter = 0,
    Exclude = 1,
    Budget = 2,
    Diversity = 3,
    /// A lane declined, timed out or failed, so the row never entered the
    /// candidate set.
    LaneDeclined = 4,
    /// A set the answer lists is not whole: its listing is short of the
    /// members and occurrences it counts (the read's budget or deadline, or
    /// the response payload, stopped it), or a member's identity is not yet
    /// known. The gap's item is the set's holder entity.
    SetIncomplete = 5,
}

/// One row the answer cites that the caller did not receive, or one set it
/// lists that is not whole ([`RecallTraceDropReason::SetIncomplete`]). A gap
/// always makes the frame's `evidence_complete` false; `evidence_complete` can
/// also be false with no gap, when the required read did not finish or the
/// checked answer was stopped (visible in `checked_answer`).
#[derive(Clone, Copy, Debug, PartialEq, Serialize, Deserialize)]
pub struct RecallTraceGap {
    pub item: RecallTraceDroppedId,
    /// `None` when no stage recorded the removal: the lanes never surfaced the
    /// row, which the per-stage counts say and the ledger cannot attribute.
    pub reason: Option<RecallTraceDropReason>,
}

/// Which stage removed each row the answer cites but the caller did not
/// receive.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct RecallTraceResolution {
    pub outcome: RecallTraceResolutionOutcome,
    pub gaps: Vec<RecallTraceGap>,
}

/// One source turn in a recalled exchange, in session apply order.
#[derive(Clone, Debug, PartialEq, serde::Serialize, serde::Deserialize)]
#[serde(deny_unknown_fields)]
pub struct ExchangeMember {
    pub memory_id: WireMemoryId,
    pub text: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub created_at: Option<CreatedAt>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub promoted_assertion: Option<PromotedAssertion>,
    pub ingested_at: u64,
    pub speaker: Option<String>,
    /// What the turn's attachments are described as, in the order they were
    /// supplied. Omitted when it has none.
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub attachments: Vec<Attachment>,
    pub matched: bool,
}

/// The stored answered question that matched a recalled memory.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct MatchedQuestion {
    /// Position among the memory's stored questions, as MEMORY_INSPECT lists them.
    pub ordinal: u32,
    pub source: MatchedQuestionSourceWire,
    pub text: String,
    /// The bytes of the memory's text that answer the question.
    pub answer_range: InspectTextRangeWire,
}

/// A single recalled memory.
#[derive(Clone, Debug, PartialEq, serde::Serialize, serde::Deserialize)]
#[serde(deny_unknown_fields)]
pub struct MemoryResult {
    pub speaker: Option<String>,
    pub memory_id: WireMemoryId,
    pub text: String,
    /// What the memory's attachments are described as, in the order they
    /// were supplied; recall searches them with the text. Omitted when it has
    /// none.
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub attachments: Vec<Attachment>,
    /// The claims this memory evidences that helped retrieve it, each
    /// attributed to its holder; at most [`MAX_HIT_CLAIMS`].
    pub claims: HitClaims,
    /// Null when no indexed question matched this hit.
    pub matched_question: Option<MatchedQuestion>,
    pub exchange: Vec<ExchangeMember>,
    pub similarity_score: f32,
    pub confidence: f32,
    pub salience_now: f32,
    pub kind: MemoryKindWire,
    #[serde(with = "crate::wire::cbor::byte_array16")]
    pub space_id: WireUuid,
    pub session_id: WireSessionId,
    pub session_ordinal: Option<u64>,
    pub lifecycle: MemoryLifecycleWire,
    pub counts: Known<MemoryRowCounts>,
    pub pipeline: MemoryPipelineWire,
    pub ingested_at: u64,
    pub edges: Option<Vec<EdgeView>>,
    pub contributing_retrievers: Vec<RetrieverNameWire>,
    pub fused_score: f32,
    pub rerank_score: Option<f32>,
    pub salience_initial: f32,
    pub lsn: u64,
    pub flags: u32,
    pub consolidated_at_unix_nanos: Option<u64>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub created_at: Option<CreatedAt>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub promoted_assertion: Option<PromotedAssertion>,
    pub edges_out_count: u32,
    pub edges_in_count: u32,
    pub graph: Option<GraphEnrichment>,
}

/// Retriever family that surfaced a memory. Integer discriminant.
#[derive(
    Clone, Copy, Debug, Eq, PartialEq, serde_repr::Serialize_repr, serde_repr::Deserialize_repr,
)]
#[repr(u8)]
pub enum RetrieverNameWire {
    Semantic = 0,
    Lexical = 1,
    Graph = 2,
    Statement = 3,
}

/// Outgoing edge view on a recalled memory.
#[derive(Clone, Copy, Debug, PartialEq, Serialize, Deserialize)]
pub struct EdgeView {
    pub target: WireMemoryId,
    pub kind: EdgeKindWire,
    pub weight: f32,
}

/// Per-hit typed-graph enrichment.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct GraphEnrichment {
    pub entities: Vec<EnrichedEntity>,
    pub statements: Vec<EnrichedStatement>,
    pub relations: Vec<EnrichedRelation>,
}

/// A typed entity attached to a recall hit by [`GraphEnrichment`]: the resolved
/// entity id, its display name, and its schema type qname.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct EnrichedEntity {
    #[serde(with = "crate::wire::cbor::byte_array16")]
    pub id: [u8; 16],
    /// The entity's display name, or `None` when every subject who named it
    /// has been erased and no readable spelling is left. A hit with an
    /// unnamed entity is still a hit: `id` and `type_qname` still identify it.
    pub name: Option<String>,
    pub type_qname: String,
}

/// A typed statement attached to a recall hit by [`GraphEnrichment`], flattened
/// to display strings (subject name, predicate, object label) plus its
/// confidence.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct EnrichedStatement {
    #[serde(with = "crate::wire::cbor::byte_array16")]
    pub id: [u8; 16],
    /// The subject's display name, or `None` when every subject who named
    /// that entity has been erased and no readable spelling is left.
    pub subject_name: Option<String>,
    pub predicate: String,
    /// The object rendered for display: a literal's text, or an entity
    /// object's name. `None` only for an entity object whose every naming
    /// subject has been erased — a literal always has its text.
    pub object_label: Option<String>,
    /// The object's entity id when the object IS an entity; `None` for a
    /// literal value.
    ///
    #[serde(with = "crate::wire::opt_byte_array16")]
    pub object_entity_id: Option<[u8; 16]>,
    pub confidence: f32,
    /// Whether the source affirms the statement or denies it. A `Negative`
    /// statement says what its subject does not hold.
    pub polarity: Polarity,
    /// When the statement's EVENT happened, in unix nanos — the reified
    /// Time slot of an Event-kind statement. Absent from the wire map for
    /// a statement with no event time.
    #[serde(skip_serializing_if = "Option::is_none", default)]
    pub event_at_unix_nanos: Option<u64>,
}

/// A typed relation attached to a recall hit by [`GraphEnrichment`], flattened
/// to the two endpoint names and the connecting predicate.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct EnrichedRelation {
    /// The source endpoint's display name, or `None` when every subject who
    /// named that entity has been erased. The edge is still real.
    pub from_name: Option<String>,
    pub predicate: String,
    /// The target endpoint's display name, or `None` when every subject who
    /// named that entity has been erased. The edge is still real.
    pub to_name: Option<String>,
    pub polarity: TracePolarity,
    pub modality: TraceModality,
}

// ===========================================================================
// FORGET.
// ===========================================================================

/// FORGET (`0x0024`).
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct ForgetRequest {
    pub memory_id: WireMemoryId,
    pub mode: ForgetMode,
    #[serde(with = "crate::wire::opt_byte_array16")]
    pub txn_id: Option<WireUuid>,
    /// Effective identity this forget runs as. `None` (omitted on the wire)
    /// means the op runs as the connection's own key-bound identity.
    #[serde(skip_serializing_if = "Option::is_none", default)]
    pub act_as: Option<ActAs>,
}

/// FORGET_RESP (`0x00A4`).
#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct ForgetResponse {
    pub memory_id: WireMemoryId,
    pub was_already_forgotten: bool,
    pub edges_removed: u32,
    /// Restore deadline in Unix nanoseconds for a soft tombstone.
    pub restore_until: Option<u64>,
}

// ===========================================================================
// LINK / UNLINK.
// ===========================================================================

/// LINK (`0x0025`). Creates (or reweights) an edge between two memories.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct LinkRequest {
    pub source: WireMemoryId,
    pub target: WireMemoryId,
    pub kind: EdgeKindWire,
    /// `[0, 1]` for most kinds; `[-1, 1]` for `Contradicts`.
    pub weight: f32,
    #[serde(with = "crate::wire::opt_byte_array16")]
    pub txn_id: Option<WireUuid>,
    /// Effective identity this link runs as. `None` (omitted on the wire)
    /// means the op runs as the connection's own key-bound identity.
    #[serde(skip_serializing_if = "Option::is_none", default)]
    pub act_as: Option<ActAs>,
}

/// LINK_RESP (`0x00A5`).
#[derive(Clone, Copy, Debug, PartialEq, Serialize, Deserialize)]
pub struct LinkResponse {
    pub source: WireMemoryId,
    pub target: WireMemoryId,
    pub kind: EdgeKindWire,
    pub weight: f32,
    pub created_at_unix_nanos: u64,
    /// `true` if the edge already existed (LINK overwrote its weight);
    /// `false` if newly created.
    pub already_existed: bool,
}

/// UNLINK (`0x0026`). Removes the edge identified by the
/// `(source, kind, target)` triple.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct UnlinkRequest {
    pub source: WireMemoryId,
    pub target: WireMemoryId,
    pub kind: EdgeKindWire,
    #[serde(with = "crate::wire::opt_byte_array16")]
    pub txn_id: Option<WireUuid>,
    /// Effective identity this unlink runs as. `None` (omitted on the wire)
    /// means the op runs as the connection's own key-bound identity.
    #[serde(skip_serializing_if = "Option::is_none", default)]
    pub act_as: Option<ActAs>,
}

/// UNLINK_RESP (`0x00A6`).
#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct UnlinkResponse {
    pub source: WireMemoryId,
    pub target: WireMemoryId,
    pub kind: EdgeKindWire,
    /// `true` if the edge existed and was removed; `false` if it didn't
    /// exist (UNLINK is idempotent — non-existent = no-op).
    pub removed: bool,
}

// ===========================================================================
// MEMORY_LIST.
// ===========================================================================

/// Sort key for `MEMORY_LIST`.
#[derive(
    Clone, Copy, Debug, Eq, PartialEq, serde_repr::Serialize_repr, serde_repr::Deserialize_repr,
)]
#[repr(u8)]
pub enum MemoryListSortWire {
    Created = 0,
}

/// Sort direction for `MEMORY_LIST`.
#[derive(
    Clone, Copy, Debug, Eq, PartialEq, serde_repr::Serialize_repr, serde_repr::Deserialize_repr,
)]
#[repr(u8)]
pub enum MemoryListDirWire {
    Asc = 0,
    Desc = 1,
}

/// Lifecycle predicate for `MEMORY_LIST` and `RECALL`.
#[derive(Clone, Copy, Debug, Default, Eq, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum MemoryListStateWire {
    #[default]
    Current,
    Superseded,
    Forgotten,
}

/// Settlement predicate for `MEMORY_LIST`.
#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum MemoryListPipelineWire {
    Settled,
    Processing,
    Failed,
}

/// `MEMORY_LIST` (0x0027) — a scoped keyset page in creation order.
/// A resume cursor is valid only for the scope, order and filters that minted it.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct MemoryListRequest {
    pub sort: MemoryListSortWire,
    pub dir: MemoryListDirWire,
    /// Page size, validated server-side to `1..=100`.
    pub limit: u32,
    /// Empty on the first page; otherwise the opaque `next_cursor`.
    pub cursor: Vec<u8>,
    /// Empty selects all kinds.
    pub kinds: Vec<MemoryKindWire>,
    /// Literal lexical query over memory text and speaker.
    #[serde(skip_serializing_if = "Option::is_none", default)]
    pub q: Option<String>,
    #[serde(default)]
    pub state: MemoryListStateWire,
    #[serde(skip_serializing_if = "Option::is_none", default)]
    pub pipeline: Option<MemoryListPipelineWire>,
    #[serde(skip_serializing_if = "Option::is_none", default)]
    pub speaker: Option<String>,
    #[serde(
        with = "crate::wire::opt_byte_array16",
        default,
        skip_serializing_if = "Option::is_none"
    )]
    pub entity: Option<WireUuid>,
    #[serde(skip_serializing_if = "Option::is_none", default)]
    pub session: Option<WireSessionId>,
    /// Empty selects all IDs. A nonempty set may contain at most 100 IDs.
    #[serde(skip_serializing_if = "Vec::is_empty", default)]
    pub ids: Vec<WireMemoryId>,
    /// Inclusive lower ingestion bound in unix nanoseconds.
    #[serde(skip_serializing_if = "Option::is_none", default)]
    pub ingested_from: Option<u64>,
    /// Inclusive upper ingestion bound in unix nanoseconds.
    #[serde(skip_serializing_if = "Option::is_none", default)]
    pub ingested_to: Option<u64>,
    /// Effective identity this list runs as, on behalf of the
    /// authenticated connection principal. `None` (the common case, and
    /// omitted on the wire) means the op runs as the connection's own
    /// key-bound identity. The list is scoped to the effective
    /// `(namespace, space)`, so it enumerates only that tenant's memories.
    #[serde(skip_serializing_if = "Option::is_none", default)]
    pub act_as: Option<ActAs>,
}

/// Lifecycle fields present on a memory read row.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(tag = "state", rename_all = "snake_case")]
#[serde(try_from = "MemoryLifecycleFields")]
pub enum MemoryLifecycleWire {
    Current,
    Superseded {
        superseded_by: WireMemoryId,
    },
    Forgotten {
        forgotten_at: u64,
        #[serde(skip_serializing_if = "Option::is_none", default)]
        restore_until: Option<u64>,
    },
}

#[derive(serde::Deserialize)]
struct MemoryLifecycleFields {
    state: MemoryLifecycleState,
    superseded_by: Option<WireMemoryId>,
    forgotten_at: Option<u64>,
    restore_until: Option<u64>,
}

#[derive(serde::Deserialize)]
#[serde(rename_all = "snake_case")]
enum MemoryLifecycleState {
    Current,
    Superseded,
    Forgotten,
}

impl TryFrom<MemoryLifecycleFields> for MemoryLifecycleWire {
    type Error = &'static str;

    fn try_from(fields: MemoryLifecycleFields) -> Result<Self, Self::Error> {
        match (
            fields.state,
            fields.superseded_by,
            fields.forgotten_at,
            fields.restore_until,
        ) {
            (MemoryLifecycleState::Current, None, None, None) => Ok(Self::Current),
            (MemoryLifecycleState::Superseded, Some(superseded_by), None, None) => {
                Ok(Self::Superseded { superseded_by })
            }
            (MemoryLifecycleState::Forgotten, None, Some(forgotten_at), restore_until) => {
                Ok(Self::Forgotten {
                    forgotten_at,
                    restore_until,
                })
            }
            _ => Err("memory lifecycle fields do not match state"),
        }
    }
}

/// Provenance and memory link counts for a memory read row.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct MemoryRowCounts {
    pub statements: u64,
    pub entities: u64,
    /// Entities of the built-in Person type or of the `person` kind,
    /// included in `entities`.
    pub people: u64,
    pub relations: u64,
    pub links_in: u64,
    pub links_out: u64,
}

/// Stage of the per-memory pipeline.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum MemoryPipelineStageWire {
    Embedding,
    Extraction,
    EntityResolution,
    StatementIndexing,
    LexicalPublication,
    StatementVectors,
    AutoEdges,
    TemporalEdges,
}

/// Failure cause of a memory pipeline stage.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum MemoryPipelineCauseWire {
    PermanentProviderFailure,
    RetryExhausted,
    PublicationFailed,
    InvalidData,
}

/// Settlement summary for a memory read row.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(tag = "state", rename_all = "snake_case")]
pub enum MemoryPipelineWire {
    Settled,
    Processing {
        #[serde(skip_serializing_if = "Option::is_none", default)]
        stage: Option<MemoryPipelineStageWire>,
    },
    Failed {
        stage: MemoryPipelineStageWire,
        cause: MemoryPipelineCauseWire,
    },
    Unknown {
        reason: UnknownReason,
    },
}

/// One memory in a `MEMORY_LIST` page.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct MemoryListItem {
    pub memory_id: WireMemoryId,
    /// Owner space (16-byte storage key) the row belongs to.
    #[serde(with = "crate::wire::cbor::byte_array16")]
    pub space_id: [u8; 16],
    /// Session (conversation) the memory was encoded under; `0` = default.
    pub session_id: WireSessionId,
    pub session_ordinal: Option<u64>,
    pub speaker: Option<String>,
    pub text: String,
    /// Raw memory-kind byte (0 = Episodic, 1 = Semantic, 2 = Consolidated).
    pub kind: u8,
    pub lifecycle: MemoryLifecycleWire,
    pub ingested_at: u64,
    /// Source creation time at its stated precision.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub created_at: Option<CreatedAt>,
    /// Point-in-time salience snapshot (it decays).
    pub salience_now: f32,
    pub salience_initial: f32,
    pub counts: Known<MemoryRowCounts>,
    pub pipeline: MemoryPipelineWire,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub source: Option<MemorySourceWire>,
}

/// Cardinality of the selected result set.
#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(tag = "exactness", rename_all = "snake_case")]
pub enum MemoryListTotalWire {
    Exact { value: u64 },
    Estimate { value: u64 },
    Unknown,
}

/// Response body for `MEMORY_LIST` (`0x00A7`). Each request returns one page.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct MemoryListResponseFrame {
    pub items: Vec<MemoryListItem>,
    /// Empty when exhausted; otherwise the keyset token to resume with.
    pub next_cursor: Vec<u8>,
    pub total: MemoryListTotalWire,
    /// Creation time reached when the visit budget stopped the page.
    #[serde(skip_serializing_if = "Option::is_none", default)]
    pub scanned_through: Option<u64>,
}

/// Nonempty caller-supplied correlation identifier, at most 128 UTF-8 bytes.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(try_from = "String")]
pub struct ClientRequestId(String);

impl ClientRequestId {
    pub const MAX_BYTES: usize = 128;

    #[must_use]
    pub fn as_str(&self) -> &str {
        &self.0
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, thiserror::Error)]
pub enum ClientRequestIdError {
    #[error("client_request_id must not be empty")]
    Empty,
    #[error(
        "client_request_id is {len} bytes, exceeding the {} byte limit",
        ClientRequestId::MAX_BYTES
    )]
    TooLong { len: usize },
}

impl TryFrom<String> for ClientRequestId {
    type Error = ClientRequestIdError;

    fn try_from(value: String) -> Result<Self, Self::Error> {
        if value.is_empty() {
            return Err(ClientRequestIdError::Empty);
        }
        if value.len() > Self::MAX_BYTES {
            return Err(ClientRequestIdError::TooLong { len: value.len() });
        }
        Ok(Self(value))
    }
}

/// Attribution stored with a memory. Session attribution is carried by the row.
#[derive(Clone, Default, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct MemorySourceWire {
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub client_request_id: Option<ClientRequestId>,
    #[serde(
        default,
        skip_serializing_if = "Option::is_none",
        with = "crate::wire::opt_byte_array16"
    )]
    pub key_id: Option<WireUuid>,
}

impl std::fmt::Debug for MemorySourceWire {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("MemorySourceWire")
            .field("client_request_id", &self.client_request_id)
            .finish_non_exhaustive()
    }
}

fn lifecycle_memory_id<'de, D: serde::Deserializer<'de>>(
    deserializer: D,
) -> Result<WireMemoryId, D::Error> {
    let raw = <WireMemoryId as Deserialize>::deserialize(deserializer)?;
    let slot_version = (raw >> 16) & u128::from(u32::MAX);
    let reserved = raw & u128::from(u16::MAX);
    if slot_version == 0 || reserved != 0 {
        return Err(serde::de::Error::custom("invalid memory_id"));
    }
    Ok(raw)
}

fn lifecycle_page_limit<'de, D: serde::Deserializer<'de>>(
    deserializer: D,
) -> Result<u32, D::Error> {
    let limit = <u32 as Deserialize>::deserialize(deserializer)?;
    if !(1..=100).contains(&limit) {
        return Err(serde::de::Error::custom("limit must be between 1 and 100"));
    }
    Ok(limit)
}

const fn history_default_limit() -> u32 {
    50
}

const fn related_default_limit() -> u32 {
    5
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct MemoryHistoryRequest {
    #[serde(deserialize_with = "lifecycle_memory_id")]
    pub memory_id: WireMemoryId,
    #[serde(
        default = "history_default_limit",
        deserialize_with = "lifecycle_page_limit"
    )]
    pub limit: u32,
    /// Empty on the first page.
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub cursor: Vec<u8>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub act_as: Option<ActAs>,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum MemoryHistoryKind {
    Stored,
    FactAdded,
    FactSuperseded,
    FactRetracted,
    RelationAdded,
    RelationSuperseded,
    Linked,
    Unlinked,
    Superseded,
    Forgotten,
    Restored,
    Reextracted,
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct MemoryHistoryEntry {
    /// Change record time in Unix nanoseconds.
    pub at: u64,
    pub change: MemoryHistoryKind,
    #[serde(
        default,
        skip_serializing_if = "Option::is_none",
        with = "crate::wire::opt_byte_array16"
    )]
    pub object_id: Option<WireUuid>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub by_memory: Option<WireMemoryId>,
    /// The subject a `Subject` change acted as; absent for any other actor.
    #[serde(
        default,
        skip_serializing_if = "Option::is_none",
        with = "crate::wire::opt_byte_array16"
    )]
    pub actor: Option<WireUuid>,
    /// Absent when the change recorded no actor.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub actor_kind: Option<MemoryHistoryActorKind>,
}

/// Who made a history change.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum MemoryHistoryActorKind {
    /// Brain's extraction derived the change from the memory's text.
    Extraction,
    /// A caller's write; `actor` names the subject it acted as.
    Subject,
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct MemoryHistoryResponse {
    /// Entries in chronological order.
    pub items: Vec<MemoryHistoryEntry>,
    /// Empty when the page exhausts the results.
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub next_cursor: Vec<u8>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub truncated_before: Option<u64>,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum MemoryRelatedGroupKind {
    SharedEntity,
    SharedRelation,
    Contradicts,
    Supersedes,
    SupersededBy,
    SameExchange,
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize)]
pub struct MemoryRelatedRequest {
    pub memory_id: WireMemoryId,
    pub limit: u32,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub group: Option<MemoryRelatedGroupKind>,
    /// A continuation cursor belongs to exactly one group.
    #[serde(skip_serializing_if = "Vec::is_empty")]
    pub cursor: Vec<u8>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub act_as: Option<ActAs>,
}

impl<'de> Deserialize<'de> for MemoryRelatedRequest {
    fn deserialize<D: serde::Deserializer<'de>>(deserializer: D) -> Result<Self, D::Error> {
        #[derive(Deserialize)]
        #[serde(deny_unknown_fields)]
        struct Fields {
            #[serde(deserialize_with = "lifecycle_memory_id")]
            memory_id: WireMemoryId,
            #[serde(
                default = "related_default_limit",
                deserialize_with = "lifecycle_page_limit"
            )]
            limit: u32,
            group: Option<MemoryRelatedGroupKind>,
            #[serde(default)]
            cursor: Vec<u8>,
            act_as: Option<ActAs>,
        }

        let Fields {
            memory_id,
            limit,
            group,
            cursor,
            act_as,
        } = <Fields as Deserialize>::deserialize(deserializer)?;
        if group.is_none() && !cursor.is_empty() {
            return Err(serde::de::Error::custom("cursor requires a related group"));
        }
        Ok(Self {
            memory_id,
            limit,
            group,
            cursor,
            act_as,
        })
    }
}

/// One related memory, listed once per group.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct MemoryRelatedItem {
    pub memory: MemoryListItem,
    /// Every entity or relation-pair id the memory shares with the anchor
    /// memory in a shared group; empty in the other groups.
    #[serde(
        default,
        skip_serializing_if = "Vec::is_empty",
        with = "crate::wire::cbor::vec_byte_array16"
    )]
    pub via: Vec<WireUuid>,
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct MemoryRelatedGroup {
    pub group: MemoryRelatedGroupKind,
    /// Distinct related memories when `count_exact`; otherwise the group's
    /// evidence pair count, an upper bound on them.
    pub count: u64,
    pub count_exact: bool,
    /// Items in descending strength order.
    pub items: Vec<MemoryRelatedItem>,
    /// Empty when the page exhausts the results.
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub next_cursor: Vec<u8>,
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct MemoryRelatedResponse {
    pub groups: Vec<MemoryRelatedGroup>,
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct MemorySupersedeRequest {
    #[serde(deserialize_with = "lifecycle_memory_id")]
    pub memory_id: WireMemoryId,
    pub text: String,
    pub session_id: WireSessionId,
    /// Source metadata for the replacement, supplied separately from its text.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub source_context: Option<SourceContext>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub act_as: Option<ActAs>,
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct MemorySupersedeResponse {
    pub memory_id: WireMemoryId,
    pub superseded_id: WireMemoryId,
    pub lsn: u64,
    pub pending_stages: Vec<StageKind>,
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct RestoreRequest {
    #[serde(deserialize_with = "lifecycle_memory_id")]
    pub memory_id: WireMemoryId,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub act_as: Option<ActAs>,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum RestoreOutcome {
    Restored,
    AlreadyActive,
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct RestoreResponse {
    pub memory_id: WireMemoryId,
    pub outcome: RestoreOutcome,
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct ReextractRequest {
    #[serde(deserialize_with = "lifecycle_memory_id")]
    pub memory_id: WireMemoryId,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub act_as: Option<ActAs>,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum ReextractOutcome {
    Queued,
    AlreadyExtracted,
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct ReextractResponse {
    pub memory_id: WireMemoryId,
    pub outcome: ReextractOutcome,
    pub write_lsn: u64,
}

/// `MEMORY_GET_REQ`. Reads canonical detail for one memory.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct MemoryGetRequest {
    pub memory_id: WireMemoryId,
    #[serde(skip_serializing_if = "Option::is_none", default)]
    pub act_as: Option<ActAs>,
}

/// Outcome of a stage in the durable pipeline.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(tag = "state", rename_all = "snake_case")]
pub enum MemoryPipelineStageStateWire {
    Queued,
    Started,
    Retrying,
    Completed,
    Failed { cause: MemoryPipelineCauseWire },
    Skipped,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct MemoryPipelineStageRecordWire {
    pub stage: MemoryPipelineStageWire,
    #[serde(flatten)]
    pub state: MemoryPipelineStageStateWire,
    pub attempt: u64,
    /// Unix nanoseconds the stage reached `state`.
    pub at: Option<u64>,
    /// Unix nanoseconds the stage became runnable in this attempt. `at −
    /// queued_at` is the stage's span, waiting included. Omitted when the
    /// attempt recorded no queue time for the stage.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub queued_at: Option<u64>,
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct MemoryPipelineDetailWire {
    /// The attempt ended with all required work complete.
    pub settled: bool,
    /// The attempt ended with nothing outstanding and a failed stage; only an
    /// operator repair continues the write.
    pub halted: bool,
    pub stages: Vec<MemoryPipelineStageRecordWire>,
}

/// Full memory row and durable pipeline from one snapshot.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct MemoryGetResponse {
    pub memory: MemoryListItem,
    pub text_len: u32,
    pub lsn: u64,
    /// Ingestion time in Unix nanoseconds.
    pub stored_at: u64,
    #[serde(skip_serializing_if = "Option::is_none", default)]
    pub supersedes: Option<WireMemoryId>,
    #[serde(skip_serializing_if = "Option::is_none", default)]
    pub superseded_by: Option<WireMemoryId>,
    pub pipeline: Known<MemoryPipelineDetailWire>,
}

/// `MEMORY_SIMILAR_REQ`. Searches using a memory's stored embedding.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct MemorySimilarRequest {
    pub memory_id: WireMemoryId,
    #[serde(skip_serializing_if = "Option::is_none", default)]
    pub limit: Option<u32>,
    #[serde(skip_serializing_if = "Option::is_none", default)]
    pub min_score: Option<f32>,
    #[serde(default)]
    pub same_speaker: bool,
    #[serde(skip_serializing_if = "Option::is_none", default)]
    pub act_as: Option<ActAs>,
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct MemorySimilarItem {
    pub memory: MemoryListItem,
    pub score: f32,
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct MemorySimilarResponse {
    pub items: Vec<MemorySimilarItem>,
    /// The search budget stopped the query before it could complete.
    pub incomplete: bool,
}

// ===========================================================================
// MEMORY_FEEDBACK — the caller's verdicts on recalled memories.
// ===========================================================================

/// Most items one `MEMORY_FEEDBACK_REQ` may carry.
pub const MEMORY_FEEDBACK_MAX_ITEMS: usize = 64;

/// Most current claims one `MEMORY_FEEDBACK_RESP` names in `wrong_claims`.
pub const MEMORY_FEEDBACK_MAX_WRONG_CLAIMS: usize = 32;

/// What the caller did with one recalled memory.
///
/// `Wrong` is a ranking signal, not a correction: the reply names the claims
/// the memory evidences, and a claim changes only by an explicit
/// `STATEMENT_SUPERSEDE` or `STATEMENT_RETRACT`. A verdict byte the server
/// does not name refuses the whole frame.
#[derive(
    Clone, Copy, Debug, Eq, PartialEq, serde_repr::Serialize_repr, serde_repr::Deserialize_repr,
)]
#[repr(u8)]
pub enum FeedbackVerdictWire {
    /// The memory contributed to the caller's answer.
    Used = 0,
    /// The memory was recalled and not used.
    NotUsed = 1,
    /// The memory states something the caller found to be false.
    Wrong = 2,
}

/// One memory's verdict inside a [`MemoryFeedbackRequest`].
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct MemoryFeedbackItem {
    pub memory_id: WireMemoryId,
    pub verdict: FeedbackVerdictWire,
    /// The claim the verdict is about, when the caller can name one.
    #[serde(
        with = "crate::wire::opt_byte_array16",
        default,
        skip_serializing_if = "Option::is_none"
    )]
    pub statement_id: Option<WireUuid>,
}

/// A feedback frame outside the bounds `MEMORY_FEEDBACK` accepts. A frame
/// that breaks one is refused whole, at construction and at decode.
#[derive(thiserror::Error, Clone, Debug, PartialEq, Eq)]
pub enum MemoryFeedbackBoundError {
    #[error("items must name at least one memory")]
    NoItems,
    #[error("items carries {count} entries; at most {MEMORY_FEEDBACK_MAX_ITEMS} are accepted")]
    TooManyItems { count: usize },
    #[error("memory {memory_id:#x} appears in items more than once")]
    DuplicateMemory { memory_id: WireMemoryId },
    #[error(
        "recorded plus unknown is {count}; at most {MEMORY_FEEDBACK_MAX_ITEMS} items are answered"
    )]
    TooManyOutcomes { count: usize },
    #[error(
        "wrong_claims carries {count} claims; at most {MEMORY_FEEDBACK_MAX_WRONG_CLAIMS} are named"
    )]
    TooManyWrongClaims { count: usize },
}

/// `MEMORY_FEEDBACK_REQ` (0x0029) — the caller's verdicts on memories a
/// recall returned. When the envelope carries an idempotency key, a repeat is
/// answered from the first application's receipt and counts once.
///
/// Holds 1..=[`MEMORY_FEEDBACK_MAX_ITEMS`] items, each naming a distinct
/// memory. [`MemoryFeedbackRequest::new`] and the decoder refuse anything
/// else.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(
    try_from = "MemoryFeedbackRequestFields",
    into = "MemoryFeedbackRequestFields"
)]
pub struct MemoryFeedbackRequest {
    recall_request_id: Option<WireUuid>,
    items: Vec<MemoryFeedbackItem>,
    act_as: Option<ActAs>,
}

impl MemoryFeedbackRequest {
    /// Build a feedback request, refusing empty or oversized `items`, and a
    /// memory named twice.
    pub fn new(
        recall_request_id: Option<WireUuid>,
        items: Vec<MemoryFeedbackItem>,
        act_as: Option<ActAs>,
    ) -> Result<Self, MemoryFeedbackBoundError> {
        if items.is_empty() {
            return Err(MemoryFeedbackBoundError::NoItems);
        }
        if items.len() > MEMORY_FEEDBACK_MAX_ITEMS {
            return Err(MemoryFeedbackBoundError::TooManyItems { count: items.len() });
        }
        let mut ids = [0 as WireMemoryId; MEMORY_FEEDBACK_MAX_ITEMS];
        let ids = &mut ids[..items.len()];
        for (slot, item) in ids.iter_mut().zip(&items) {
            *slot = item.memory_id;
        }
        ids.sort_unstable();
        if let Some(pair) = ids.windows(2).find(|pair| pair[0] == pair[1]) {
            return Err(MemoryFeedbackBoundError::DuplicateMemory { memory_id: pair[0] });
        }
        Ok(Self {
            recall_request_id,
            items,
            act_as,
        })
    }

    /// The recall whose results this feedback judges, when the caller kept it.
    #[must_use]
    pub fn recall_request_id(&self) -> Option<WireUuid> {
        self.recall_request_id
    }

    /// The verdicts, one per distinct memory.
    #[must_use]
    pub fn items(&self) -> &[MemoryFeedbackItem] {
        &self.items
    }

    /// Effective identity this feedback runs as; `None` runs it as the
    /// connection's own key-bound identity.
    #[must_use]
    pub fn act_as(&self) -> Option<&ActAs> {
        self.act_as.as_ref()
    }

    /// Replace the effective identity. The items are untouched, so the
    /// request stays within its bounds.
    pub fn set_act_as(&mut self, act_as: Option<ActAs>) {
        self.act_as = act_as;
    }
}

/// Wire form of [`MemoryFeedbackRequest`]; decoding goes through
/// [`MemoryFeedbackRequest::new`].
#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct MemoryFeedbackRequestFields {
    #[serde(
        with = "crate::wire::opt_byte_array16",
        default,
        skip_serializing_if = "Option::is_none"
    )]
    recall_request_id: Option<WireUuid>,
    items: Vec<MemoryFeedbackItem>,
    #[serde(skip_serializing_if = "Option::is_none", default)]
    act_as: Option<ActAs>,
}

impl TryFrom<MemoryFeedbackRequestFields> for MemoryFeedbackRequest {
    type Error = MemoryFeedbackBoundError;

    fn try_from(fields: MemoryFeedbackRequestFields) -> Result<Self, Self::Error> {
        Self::new(fields.recall_request_id, fields.items, fields.act_as)
    }
}

impl From<MemoryFeedbackRequest> for MemoryFeedbackRequestFields {
    fn from(request: MemoryFeedbackRequest) -> Self {
        Self {
            recall_request_id: request.recall_request_id,
            items: request.items,
            act_as: request.act_as,
        }
    }
}

/// `MEMORY_FEEDBACK_RESP` (0x00A9) — what one feedback request recorded.
///
/// `recorded` counts the items applied; `unknown` names the memories absent
/// from the caller's `(namespace, space)`, which are not recorded. Together
/// they answer at most [`MEMORY_FEEDBACK_MAX_ITEMS`] items. `wrong_claims`
/// names at most [`MEMORY_FEEDBACK_MAX_WRONG_CLAIMS`] current claims that the
/// `Wrong` memories evidence, for the caller to supersede or retract.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(
    try_from = "MemoryFeedbackResponseFields",
    into = "MemoryFeedbackResponseFields"
)]
pub struct MemoryFeedbackResponse {
    recorded: u32,
    unknown: Vec<WireMemoryId>,
    wrong_claims: Vec<WireUuid>,
    recorded_at_unix_nanos: u64,
}

impl MemoryFeedbackResponse {
    /// Build a feedback reply, refusing more answered items than a request
    /// may carry and more than [`MEMORY_FEEDBACK_MAX_WRONG_CLAIMS`] claims.
    pub fn new(
        recorded: u32,
        unknown: Vec<WireMemoryId>,
        wrong_claims: Vec<WireUuid>,
        recorded_at_unix_nanos: u64,
    ) -> Result<Self, MemoryFeedbackBoundError> {
        let count = (recorded as usize).saturating_add(unknown.len());
        if count > MEMORY_FEEDBACK_MAX_ITEMS {
            return Err(MemoryFeedbackBoundError::TooManyOutcomes { count });
        }
        if wrong_claims.len() > MEMORY_FEEDBACK_MAX_WRONG_CLAIMS {
            return Err(MemoryFeedbackBoundError::TooManyWrongClaims {
                count: wrong_claims.len(),
            });
        }
        Ok(Self {
            recorded,
            unknown,
            wrong_claims,
            recorded_at_unix_nanos,
        })
    }

    /// Items applied.
    #[must_use]
    pub fn recorded(&self) -> u32 {
        self.recorded
    }

    /// Memories absent from the caller's space; not recorded.
    #[must_use]
    pub fn unknown(&self) -> &[WireMemoryId] {
        &self.unknown
    }

    /// Current claims the `Wrong` memories evidence.
    #[must_use]
    pub fn wrong_claims(&self) -> &[WireUuid] {
        &self.wrong_claims
    }

    /// When the feedback was first applied; a repeat answers the same time.
    #[must_use]
    pub fn recorded_at_unix_nanos(&self) -> u64 {
        self.recorded_at_unix_nanos
    }
}

/// Wire form of [`MemoryFeedbackResponse`]; decoding goes through
/// [`MemoryFeedbackResponse::new`].
#[derive(Clone, Debug, Serialize, Deserialize)]
struct MemoryFeedbackResponseFields {
    recorded: u32,
    unknown: Vec<WireMemoryId>,
    #[serde(with = "crate::wire::cbor::vec_byte_array16")]
    wrong_claims: Vec<WireUuid>,
    recorded_at_unix_nanos: u64,
}

impl TryFrom<MemoryFeedbackResponseFields> for MemoryFeedbackResponse {
    type Error = MemoryFeedbackBoundError;

    fn try_from(fields: MemoryFeedbackResponseFields) -> Result<Self, Self::Error> {
        Self::new(
            fields.recorded,
            fields.unknown,
            fields.wrong_claims,
            fields.recorded_at_unix_nanos,
        )
    }
}

impl From<MemoryFeedbackResponse> for MemoryFeedbackResponseFields {
    fn from(response: MemoryFeedbackResponse) -> Self {
        Self {
            recorded: response.recorded,
            unknown: response.unknown,
            wrong_claims: response.wrong_claims,
            recorded_at_unix_nanos: response.recorded_at_unix_nanos,
        }
    }
}

// ===========================================================================
// MEMORY_SPEAKERS — the speakers a space's live memories name.
// ===========================================================================

/// Largest `limit` one `MEMORY_SPEAKERS_REQ` may ask for.
pub const MEMORY_SPEAKERS_MAX_LIMIT: u32 = 100;

/// Most speaker registry rows one `MEMORY_SPEAKERS` page scans; a page stops
/// there and returns a `next_cursor` even when it holds fewer than `limit`
/// names.
pub const MEMORY_SPEAKERS_MAX_SCAN: usize = 1024;

/// `MEMORY_SPEAKERS_REQ` (0x002E) — a page of the speaker names live memories
/// in the effective space carry, in an order that is stable and opaque.
/// `limit` is validated server-side to `1..=MEMORY_SPEAKERS_MAX_LIMIT`.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct MemorySpeakersRequest {
    pub limit: u32,
    /// Empty on the first page; otherwise the opaque `next_cursor`.
    pub cursor: Vec<u8>,
    #[serde(skip_serializing_if = "Option::is_none", default)]
    pub act_as: Option<ActAs>,
}

/// `MEMORY_SPEAKERS_RESP` (0x00AE) — one page of speaker names, each exactly
/// what the `MEMORY_LIST` `speaker` filter accepts.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct MemorySpeakersResponse {
    pub speakers: Vec<String>,
    /// Empty at the end of the registry; otherwise resume from it.
    pub next_cursor: Vec<u8>,
}

// ===========================================================================
// GRAPH_FETCH — full-space typed-graph export.
// ===========================================================================

/// Classifier returned by GRAPH_FETCH.
#[derive(
    Clone, Copy, Debug, Eq, PartialEq, serde_repr::Serialize_repr, serde_repr::Deserialize_repr,
)]
#[repr(u8)]
pub enum GraphNodeKindWire {
    Entity = 0,
    Statement = 1,
    Memory = 2,
}

/// One graph node. `id` is the 16-byte entity / statement / memory id; `kind`
/// says which id-space it is (0 = Entity, 1 = Statement, 2 = Memory).
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct GraphNode {
    #[serde(with = "crate::wire::cbor::byte_array16")]
    pub id: [u8; 16],
    pub kind: GraphNodeKindWire,
    pub label: String,
    /// Declared entity type qname (e.g. `acme:Person`); `None` for an entity
    /// of open type and for every other node.
    pub type_qname: Option<String>,
    /// Open entity kind (`person`, `organization`, …); `None` for an entity
    /// created without labelled evidence and for every other node.
    pub entity_kind: Option<String>,
    /// A statement node's claim state; `None` for every other node.
    pub state: Option<ClaimStateWire>,
}

/// The statement a `Fact` or `HasStatement` edge projects.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct GraphStatementRef {
    #[serde(with = "crate::wire::cbor::byte_array16")]
    pub statement_id: [u8; 16],
    /// The predicate's registry qname.
    pub predicate: String,
    pub state: ClaimStateWire,
    /// Whether the source affirms the claim or denies it; a denied claim is
    /// never a value of its subject.
    pub polarity: Polarity,
}

/// Classifier returned by GRAPH_FETCH.
#[derive(
    Clone, Copy, Debug, Eq, PartialEq, serde_repr::Serialize_repr, serde_repr::Deserialize_repr,
)]
#[repr(u8)]
pub enum GraphEdgeKindWire {
    Relation = 0,
    Fact = 1,
    HasStatement = 2,
    Mentions = 3,
    Caused = 4,
    FollowedBy = 5,
    DerivedFrom = 6,
    SimilarTo = 7,
    Contradicts = 8,
    Supports = 9,
    References = 10,
    PartOf = 11,
    Supersedes = 12,
    /// The target is the next memory of the source's thread; `label` is
    /// `"continued_by"`.
    ContinuedBy = 13,
}

/// One graph edge. `kind`: 0 = Relation, 1 = Fact, 2 = HasStatement,
/// 3 = Mentions, 4..=13 = the memory↔memory builtin kinds in `EdgeKind` order
/// (`4 + EdgeKind as u8`), i.e. 4 = Caused, 5 = FollowedBy, 6 = DerivedFrom,
/// 7 = SimilarTo, 8 = Contradicts, 9 = Supports, 10 = References, 11 = PartOf,
/// 12 = Supersedes, 13 = ContinuedBy.
/// Relation edges carry their projection identity and all three qualifiers;
/// `Fact` and `HasStatement` edges carry the statement they project.
#[derive(Clone, Debug, PartialEq)]
pub struct GraphEdge {
    pub from_id: [u8; 16],
    pub to_id: [u8; 16],
    pub kind: GraphEdgeKindWire,
    /// Readable predicate, open label or relation type; empty for `Mentions`.
    pub label: String,
    pub statement: Option<GraphStatementRef>,
    pub relation: Option<RelationIdentity>,
    pub polarity: Option<Polarity>,
    pub modality: Option<Modality>,
    pub recurrence: Option<Recurrence>,
}

#[derive(Serialize, Deserialize)]
#[serde(remote = "GraphEdge", deny_unknown_fields)]
struct GraphEdgeFields {
    #[serde(with = "crate::wire::cbor::byte_array16")]
    from_id: [u8; 16],
    #[serde(with = "crate::wire::cbor::byte_array16")]
    to_id: [u8; 16],
    kind: GraphEdgeKindWire,
    label: String,
    #[serde(
        default,
        skip_serializing_if = "Option::is_none",
        deserialize_with = "present_qualifier"
    )]
    statement: Option<GraphStatementRef>,
    #[serde(
        default,
        skip_serializing_if = "Option::is_none",
        deserialize_with = "present_qualifier"
    )]
    relation: Option<RelationIdentity>,
    #[serde(
        default,
        skip_serializing_if = "Option::is_none",
        deserialize_with = "present_qualifier"
    )]
    polarity: Option<Polarity>,
    #[serde(
        default,
        skip_serializing_if = "Option::is_none",
        deserialize_with = "present_qualifier"
    )]
    modality: Option<Modality>,
    #[serde(
        default,
        skip_serializing_if = "Option::is_none",
        deserialize_with = "present_qualifier"
    )]
    recurrence: Option<Recurrence>,
}

impl GraphEdge {
    fn validate_qualifiers(&self) -> Result<(), &'static str> {
        let is_statement = matches!(
            self.kind,
            GraphEdgeKindWire::Fact | GraphEdgeKindWire::HasStatement
        );
        if is_statement != self.statement.is_some() {
            return Err(
                "fact and has_statement graph edges carry their statement, and only they do",
            );
        }
        match (
            self.kind == GraphEdgeKindWire::Relation,
            &self.relation,
            self.polarity,
            self.modality,
            self.recurrence,
        ) {
            (true, Some(_), Some(_), Some(_), Some(_)) | (false, None, None, None, None) => Ok(()),
            (true, ..) => {
                Err("relation graph edges require identity, polarity, modality and recurrence")
            }
            (false, ..) => Err("only relation graph edges can carry identity or qualification"),
        }
    }
}

impl Serialize for GraphEdge {
    fn serialize<S: serde::Serializer>(&self, serializer: S) -> Result<S::Ok, S::Error> {
        self.validate_qualifiers()
            .map_err(serde::ser::Error::custom)?;
        GraphEdgeFields::serialize(self, serializer)
    }
}

impl<'de> Deserialize<'de> for GraphEdge {
    fn deserialize<D: serde::Deserializer<'de>>(deserializer: D) -> Result<Self, D::Error> {
        let edge = GraphEdgeFields::deserialize(deserializer)?;
        edge.validate_qualifiers()
            .map_err(serde::de::Error::custom)?;
        Ok(edge)
    }
}

/// GRAPH_FETCH (`0x0163`) — a paginated export of the caller's whole
/// `(namespace, space)` typed graph as a node/edge set. Default layer is the
/// concept map (entity nodes + Relation/Fact edges); `include_statements` adds
/// value-object statement nodes, `include_memories` adds source-memory nodes,
/// `include_memory_edges` adds the stored memory↔memory links between them.
/// The export is one ordered sequence of rows (nodes and edges); a page holds
/// at most `limit` rows and no row appears on two pages. The cursor is opaque,
/// bound to the layer toggles and the validity filter.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct GraphFetchRequest {
    /// Most rows (nodes + edges) per page, validated server-side to `1..=500`.
    pub limit: u32,
    /// Empty on first page; opaque continuation token otherwise.
    pub cursor: Vec<u8>,
    /// Emit value-object statement nodes + their `HasStatement` edges.
    pub include_statements: bool,
    /// Emit source memory nodes + their `Mentions` edges.
    pub include_memories: bool,
    /// Emit the stored memory↔memory edges (`SimilarTo`, `FollowedBy`, …)
    /// of each memory, a symmetric kind once per pair. Requires
    /// `include_memories`; setting it alone is rejected.
    pub include_memory_edges: bool,
    /// Include tombstoned statements/relations. Default false.
    pub include_tombstoned: bool,
    /// Keep only relations and statements whose validity window passes.
    pub validity: ValidityFilterWire,
    /// Effective identity this export runs as. `None` (omitted on the wire)
    /// runs as the connection's own key-bound identity.
    #[serde(skip_serializing_if = "Option::is_none", default)]
    pub act_as: Option<ActAs>,
}

/// One GRAPH_FETCH_RESP frame (`0x01E3`): at most `limit` rows, none repeated
/// from another page; join edges to nodes by id. Empty `next_cursor` means
/// exhausted.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct GraphFetchResponseFrame {
    pub nodes: Vec<GraphNode>,
    pub edges: Vec<GraphEdge>,
    pub next_cursor: Vec<u8>,
    pub is_final: bool,
}

// ===========================================================================
// PLAN.
// ===========================================================================

/// Plan-strategy hint. Integer discriminant on the wire.
#[derive(
    Clone, Copy, Debug, Eq, PartialEq, serde_repr::Serialize_repr, serde_repr::Deserialize_repr,
)]
#[repr(u8)]
pub enum PlanStrategy {
    Auto = 0,
    AStar = 1,
    Mcts = 2,
    AttractorRollout = 3,
}

/// Plan endpoint specification. Externally-tagged enum (CBOR map keyed by
/// the variant name), matching the server.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub enum PlanState {
    ByMemoryId(WireMemoryId),
    ByText(String),
    ByVector { offset: u32, dim: u16 },
}

/// Plan budget.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct PlanBudget {
    pub max_steps: u32,
    pub max_wall_time_ms: u32,
    pub max_branches_explored: u32,
}

/// PLAN (`0x0022`).
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct PlanRequest {
    pub start: PlanState,
    pub goal: PlanState,
    pub budget: PlanBudget,
    pub strategy_hint: Option<PlanStrategy>,
    pub session_filter: Option<Vec<WireSessionId>>,
    #[serde(with = "crate::wire::opt_byte_array16")]
    pub txn_id: Option<WireUuid>,
    /// Opt-in per-stage observability. When `true`, the final response frame
    /// carries a populated `trace: PlanTrace` describing every node the
    /// bidirectional BFS visited (in both directions) and every meeting
    /// point found, including the ones dropped by the `max_paths` cap. When
    /// `false` (the default) the field is absent and the plan pays nothing.
    /// Mirrors `RecallRequest.trace`.
    #[serde(default)]
    pub trace: bool,
    /// Effective identity this plan runs as. `None` (omitted on the wire)
    /// means the op runs as the connection's own key-bound identity.
    #[serde(skip_serializing_if = "Option::is_none", default)]
    pub act_as: Option<ActAs>,
}

/// Plan terminal status, set on the final frame only. Integer discriminant.
#[derive(
    Clone, Copy, Debug, Eq, PartialEq, serde_repr::Serialize_repr, serde_repr::Deserialize_repr,
)]
#[repr(u8)]
pub enum PlanStatus {
    GoalReached = 0,
    BudgetExhausted = 1,
    NoPathFound = 2,
    Cancelled = 3,
}

/// Transition kind between plan steps. Externally-tagged enum, matching the
/// server (`Other` carries a free-form string).
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub enum TransitionKind {
    Initial,
    Causal,
    Temporal,
    Similarity,
    Other(String),
}

/// One step in a plan.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct PlanStep {
    pub step_index: u32,
    pub memory_id: WireMemoryId,
    pub text: String,
    pub transition_kind: TransitionKind,
    pub confidence: f32,
    pub estimated_distance_to_goal: f32,
}

/// One streaming PLAN_RESP frame (`0x00A2`). The last frame carries
/// `is_final = true` and a populated `plan_status`.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct PlanResponseFrame {
    pub steps: Vec<PlanStep>,
    pub is_final: bool,
    pub plan_status: Option<PlanStatus>,
    /// Per-stage bidirectional-search trace. Populated only on the final
    /// frame and only when the request set `trace = true`; `None` otherwise
    /// (and omitted from the wire map so `trace = false` plans pay
    /// nothing). Mirrors `RecallResponseFrame.trace`.
    #[serde(skip_serializing_if = "Option::is_none", default)]
    pub trace: Option<PlanTrace>,
}

/// Per-stage observability for one PLAN, surfaced on the final frame when
/// the request opted in with `trace = true`. `trace = true` means full
/// detail — there is no separate knob — so every field below is populated
/// whenever this struct is present at all. Surfaces the full bidirectional
/// BFS visited-map contents from both directions (not just a scalar
/// explored-node count) and every meeting point found, flagging which
/// survived the `max_paths` cap.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct PlanTrace {
    /// Every node the bidirectional BFS visited, in both directions.
    pub explored: Vec<PlanTraceNode>,
    /// Every meeting point the BFS found, flagging which ones survived the
    /// `max_paths` cap and made it into the returned path(s).
    pub meeting_points: Vec<PlanTraceMeetingPoint>,
}

/// Which direction of the bidirectional BFS a `PlanTraceNode` was visited
/// from. Integer discriminant on the wire.
#[derive(
    Clone, Copy, Debug, Eq, PartialEq, serde_repr::Serialize_repr, serde_repr::Deserialize_repr,
)]
#[repr(u8)]
pub enum PlanTraceDirection {
    /// Visited by the forward search, rooted at `start`.
    Forward = 0,
    /// Visited by the backward search, rooted at `goal`.
    Backward = 1,
}

/// One node the bidirectional BFS visited, from either direction.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct PlanTraceNode {
    pub memory_id: WireMemoryId,
    pub text: String,
    pub direction: PlanTraceDirection,
    pub depth: u32,
    /// The edge this node was reached through. `None` for the root
    /// (`start` in the forward direction, `goal` in the backward
    /// direction).
    pub parent_edge: Option<WireMemoryId>,
    /// The goal-proximity alignment score computed for this node, when one
    /// was computed.
    pub alignment_score: Option<f32>,
}

/// One meeting point the bidirectional BFS found where the forward and
/// backward frontiers connected.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct PlanTraceMeetingPoint {
    pub memory_id: WireMemoryId,
    pub text: String,
    /// `true` when this meeting point survived the `max_paths` cap and
    /// contributed a path to the response; `false` when it was found but
    /// dropped by the cap.
    pub included_in_result: bool,
}

// ===========================================================================
// REASON.
// ===========================================================================

/// What to reason about. Externally-tagged enum, matching the server.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub enum ObservationInput {
    ByMemoryId(WireMemoryId),
    ByText(String),
}

/// REASON (`0x0023`).
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct ReasonRequest {
    pub observation: ObservationInput,
    pub depth: u32,
    pub confidence_threshold: f32,
    pub session_filter: Option<Vec<WireSessionId>>,
    pub max_inferences: u32,
    pub budget_wall_time_ms: u32,
    #[serde(with = "crate::wire::opt_byte_array16")]
    pub txn_id: Option<WireUuid>,
    /// Opt-in per-stage observability. When `true`, the final response frame
    /// carries a populated `trace: ReasonTrace` describing the full
    /// base-candidate set, every edge the outward walk considered (and why
    /// each was pruned), the un-collapsed per-item score components, and
    /// whether topic-alignment centroid computation ran. When `false` (the
    /// default) the field is absent and the reason pays nothing. Mirrors
    /// `RecallRequest.trace`.
    #[serde(default)]
    pub trace: bool,
    /// Effective identity this reason runs as. `None` (omitted on the wire)
    /// means the op runs as the connection's own key-bound identity.
    #[serde(skip_serializing_if = "Option::is_none", default)]
    pub act_as: Option<ActAs>,
}

/// Reason terminal status, set on the final frame only. Integer discriminant.
#[derive(
    Clone, Copy, Debug, Eq, PartialEq, serde_repr::Serialize_repr, serde_repr::Deserialize_repr,
)]
#[repr(u8)]
pub enum ReasonStatus {
    Complete = 0,
    BudgetExhausted = 1,
    DepthLimitReached = 2,
    Cancelled = 3,
}

/// Inference kind. Externally-tagged enum, matching the server (`Other`
/// carries a free-form string).
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub enum InferenceKind {
    CausalExplanation,
    EvidenceAccumulation,
    AnalogicalInference,
    Other(String),
}

/// One inference step.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct InferenceStep {
    pub step_index: u32,
    pub claim: String,
    pub supporting_memories: Vec<WireMemoryId>,
    pub contradicting_memories: Vec<WireMemoryId>,
    pub confidence: f32,
    pub inference_kind: InferenceKind,
}

/// One streaming REASON_RESP frame (`0x00A3`). The last frame carries
/// `is_final = true` and a populated `reason_status`.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct ReasonResponseFrame {
    pub inferences: Vec<InferenceStep>,
    pub is_final: bool,
    pub reason_status: Option<ReasonStatus>,
    /// Per-stage read-pipeline trace. Populated only on the final frame and
    /// only when the request set `trace = true`; `None` otherwise (and
    /// omitted from the wire map so `trace = false` reasons pay nothing).
    /// Mirrors `RecallResponseFrame.trace`.
    #[serde(skip_serializing_if = "Option::is_none", default)]
    pub trace: Option<ReasonTrace>,
}

/// Per-stage observability for one REASON, surfaced on the final frame when
/// the request opted in with `trace = true`. `trace = true` means full
/// detail — there is no separate knob — so every field below is populated
/// whenever this struct is present at all. Mirrors `RecallTrace`'s
/// per-stage-detail precedent, applied to the outward evidence walk instead
/// of the retriever fan-out.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct ReasonTrace {
    /// The full HNSW hit set the base observation resolved to, not just the
    /// subset that seeded the walk.
    pub base: ReasonTraceBase,
    /// Everything the outward evidence walk touched: considered edges and
    /// every prune reason, one bucket per prune point.
    pub walk: ReasonTraceWalk,
    /// Un-collapsed score components for every surviving evidence item.
    pub scoring: Vec<ReasonTraceScoreBreakdown>,
    /// Whether topic-alignment centroid computation ran, and why not when
    /// it didn't.
    pub centroid: ReasonTraceCentroid,
}

/// The base observation's resolved candidate set, before any evidence walk,
/// together with the hits the stance pass found could not count towards
/// either side of the aggregate.
///
/// `undetermined` and `unrelated` are what distinguish the two ways a REASON
/// reaches confidence `0.0` with no evidence listed: the topic is covered but
/// no agreement could be read, or the space holds nothing on the topic at all.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct ReasonTraceBase {
    pub candidates: Vec<ReasonTraceCandidate>,
    /// Base hits on the observation's topic whose agreement with it could not
    /// be established, because one of the two texts asserts no state the
    /// other can agree or disagree with. A caller may conclude that the topic
    /// is covered here and nothing more — never agreement, and never that the
    /// topic is unknown.
    ///
    /// Ids only: every one appears in `candidates`, which carries its text
    /// and score. Empty for a `ByMemoryId` observation, whose resolved seed
    /// IS the observation and so is never classified against it.
    pub undetermined: Vec<WireMemoryId>,
    /// Base hits that are not about the observation's topic. They bear on
    /// nothing the observation claims, so a base set that is entirely
    /// unrelated means the space holds no evidence on the topic either way.
    ///
    /// Shares `undetermined`'s id and `ByMemoryId` rules.
    pub unrelated: Vec<WireMemoryId>,
}

/// One base-candidate hit surfaced in a REASON trace.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct ReasonTraceCandidate {
    pub memory_id: WireMemoryId,
    pub text: String,
    pub score: f32,
}

/// Everything the outward evidence walk considered and every reason an edge
/// or item was pruned before becoming a surviving `InferenceStep`.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct ReasonTraceWalk {
    /// Every edge the walk visited at each node, before any pruning — the
    /// direct analogue of `RecallTraceRetriever.candidates`.
    pub considered: Vec<ReasonTraceEdgeCandidate>,
    /// Edges pruned by the edge-kind filter.
    pub dropped_by_edge_kind: Vec<ReasonTraceEdgeCandidate>,
    /// Edges pruned because the target memory was tombstoned.
    pub dropped_by_tombstone: Vec<ReasonTraceIdWithText>,
    /// Edges pruned because the target memory was already visited.
    pub dropped_by_visited: Vec<ReasonTraceIdWithText>,
    /// Evidence items pruned by `confidence_threshold`.
    pub dropped_by_confidence: Vec<ReasonTraceScoredId>,
    /// Supporting-evidence items dropped by the per-inference trim cap.
    pub dropped_by_max_supporting: Vec<ReasonTraceIdWithText>,
    /// Contradicting-evidence items dropped by the per-inference trim cap.
    pub dropped_by_max_contradicting: Vec<ReasonTraceIdWithText>,
}

/// One edge the outward walk visited, considered or dropped.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct ReasonTraceEdgeCandidate {
    pub memory_id: WireMemoryId,
    pub text: String,
    pub edge_kind: EdgeKindWire,
    pub depth: u32,
    pub from_memory_id: WireMemoryId,
    pub raw_score: f32,
}

/// A memory id plus its stored text, with no other payload — the shared
/// shape for the walk's plain id-dropped buckets (tombstone / visited /
/// trim-cap) so an opaque id is never surfaced without the content that
/// explains the drop.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct ReasonTraceIdWithText {
    pub memory_id: WireMemoryId,
    pub text: String,
}

/// A memory id paired with the score it was dropped at.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct ReasonTraceScoredId {
    pub memory_id: WireMemoryId,
    pub text: String,
    pub score: f32,
}

/// The un-collapsed multiplicative score components combined into one
/// `InferenceStep.confidence` value.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct ReasonTraceScoreBreakdown {
    pub memory_id: WireMemoryId,
    pub text: String,
    pub base_similarity: f32,
    pub decay: f32,
    pub weight_product: f32,
    pub alignment: f32,
    /// Structural-fit nudge from VSA analogical inference (bind/bundle/
    /// `analogy_query` over the item's statement-graph triple against the
    /// observation's own triple). Neutral `1.0` when no triple is
    /// resolvable for the item — a re-rank nudge only, never a gate.
    pub analogical_fit: f32,
    pub final_score: f32,
}

/// Whether topic-alignment centroid computation ran for this REASON. The
/// server's centroid step silently skips several paths (singleton base,
/// text-only observation, missing text, embed error); this makes that
/// outcome visible on the wire instead of a debug-log-only signal.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct ReasonTraceCentroid {
    pub computed: bool,
    /// Populated when `computed = false`; empty otherwise.
    pub skipped_reason: Option<String>,
}

// ===========================================================================
// ERROR.
// ===========================================================================

/// Coarse category carried in an ERROR payload.
#[derive(
    Clone, Copy, Debug, Eq, PartialEq, serde_repr::Serialize_repr, serde_repr::Deserialize_repr,
)]
#[repr(u8)]
pub enum ErrorCategoryWire {
    Protocol = 0,
    Authentication = 1,
    Authorization = 2,
    Validation = 3,
    NotFound = 4,
    Conflict = 5,
    ResourceExhausted = 6,
    Internal = 7,
    Unavailable = 8,
    /// The shard needs a human. A failure in this category is **not
    /// retryable and not transient**: the condition latched and only operator
    /// action (in practice a process restart) clears it.
    ///
    /// This is deliberately its own category rather than `Unavailable`.
    /// `Unavailable` invites a retry loop, and retrying here cannot ever
    /// succeed — it just bills the caller and hides the outage. Note that
    /// [`crate::error::BrainError::is_retryable`] is an *allowlist* over
    /// `ResourceExhausted | Unavailable`, so this category is non-retryable
    /// by construction, not by a rule that has to be remembered.
    OperatorIntervention = 9,
}

/// Stable numeric code carried in an ERROR payload.
#[derive(
    Clone, Copy, Debug, Eq, PartialEq, serde_repr::Serialize_repr, serde_repr::Deserialize_repr,
)]
#[repr(u16)]
pub enum ErrorCodeWire {
    // Protocol.
    BadMagic = 0x0001,
    BadHeaderCrc = 0x0002,
    BadPayloadCrc = 0x0003,
    BadOpcode = 0x0004,
    BadFrame = 0x0006,
    OversizePayload = 0x0007,
    ReservedFieldNonZero = 0x0008,
    MalformedPayload = 0x000A,
    // Connection / handshake.
    NoSuchAuthMethod = 0x0021,
    Unauthenticated = 0x0022,
    NotAuthenticated = 0x0023,
    AuthBackendUnavailable = 0x0024,
    SessionExpired = 0x0025,
    // Authorization.
    PermissionDenied = 0x0030,
    AdminPermissionRequired = 0x0031,
    WrongShard = 0x0032,
    ActAsDenied = 0x0033,
    // Validation.
    /// A request field was rejected. The **only** validation code for
    /// field-level refusals: which field, and why, is carried in
    /// [`ErrorResponse::details`] rather than in the code, so branch on
    /// `(InvalidArgument, details.field.as_deref())` and never on a code.
    ///
    /// [`ErrorDetails::field`] is set when the refusal is an input over its
    /// byte cap (also filling `expected` and `actual`) or a planner parameter
    /// out of range (`field` only). Every other refusal arrives here with
    /// `details` absent and the `message` as the only description — a wrong
    /// vector dimension, a non-finite vector element, a vector outside the
    /// unit-norm tolerance and a `model_fingerprint` mismatch among them.
    /// [`crate::error::BrainError::invalid_field`] lists the field names.
    ///
    /// A space that was never created arrives here without `details` and with
    /// the message prefix `"space not found"`. Test it with
    /// [`crate::error::BrainError::is_space_not_found`].
    ///
    /// An over-cap RECALL `max_results` is not a refusal at all: the server
    /// clamps it. See [`RecallRequest::max_results`].
    InvalidArgument = 0x0040,
    InspectRowTooLarge = 0x0043,
    BadSessionId = 0x0044,
    PredicateNotInSchema = 0x004B,
    RelationTypeNotInSchema = 0x004C,
    /// The request requires a space and did not name one.
    SpaceRequired = 0x004D,
    /// The command is unsupported on an exact space.
    ExactSpaceUnsupported = 0x004E,
    InvalidInspectCursor = 0x004F,
    // Not found.
    MemoryNotFound = 0x0050,
    ContextNotFound = 0x0051,
    SubscriptionNotFound = 0x0052,
    SnapshotNotFound = 0x0053,
    TxnNotFound = 0x0054,
    // Conflict.
    IdempotencyConflict = 0x0060,
    TransactionConflict = 0x0061,
    TransactionTimeout = 0x0062,
    StreamIdInUse = 0x0063,
    SubscriptionLsnTooOld = 0x0064,
    CardinalityViolation = 0x0065,
    /// The write's namespace has no usable LLM provider credential.
    /// **Terminal** — do not retry; the tenant must register a key.
    LlmCredentialMissing = 0x0066,
    StaleInspectCursor = 0x0067,
    /// A keyless LLM credential PUT named no installed credential, or a
    /// different dialect, label or Base URL. **Terminal** — resend with a key.
    LlmCredentialBaseUrlKeyRequired = 0x0068,
    // Resource exhausted.
    OutOfSlots = 0x0070,
    OutOfDisk = 0x0071,
    OutOfMemory = 0x0072,
    RateLimited = 0x0073,
    StreamLimitExceeded = 0x0074,
    // `ConnectionLimitExceeded` (0x0075) was removed. It could never be
    // delivered: a connection over the server's accept cap is dropped at
    // accept, before TLS and before the handshake, so there is no stream to
    // carry an error frame. A client sees the socket close, not a code.
    TransactionLimitExceeded = 0x0076,
    TransactionTooLarge = 0x0077,
    // Internal.
    Internal = 0x0080,
    StorageError = 0x0081,
    IndexError = 0x0082,
    EmbeddingError = 0x0083,
    MetadataError = 0x0084,
    Cancelled = 0x0085,
    // Unavailable.
    ShardUnavailable = 0x0090,
    Overloaded = 0x0091,
    Restarting = 0x0092,
    Maintenance = 0x0093,
    RetrieverDegraded = 0x0094,
    /// The namespace's LLM credential could not be resolved right now: the
    /// sealed credential store could not be read, or opening the sealed secret
    /// failed transiently. **Retryable.**
    LlmCredentialUnavailable = 0x0095,
    // Operator intervention.
    /// The shard's write-ahead log latched into a terminal faulted state.
    ///
    /// Category [`ErrorCategoryWire::OperatorIntervention`], and
    /// **deliberately not retryable**: the shard will keep answering this way
    /// until the process is restarted, so a retry loop cannot make progress.
    /// Surface it to a human as an outage needing operator action — do not
    /// fold it in with [`Self::ShardUnavailable`] or [`Self::Restarting`],
    /// which do clear on their own.
    ShardStorageFaulted = 0x00A0,
    /// An internal failure the shard cannot recover from, and the answer
    /// every caller of a space whose storage failed its repair check gets,
    /// the first included, until an operator restarts its shard. Like
    /// [`Self::ShardStorageFaulted`], this needs operator action and must not
    /// be retried.
    UnrecoverableInternal = 0x00A1,
    /// The configured endpoint serves a different vector space. Operations
    /// that require that endpoint are refused for the life of the process.
    /// An operator must restore the matching endpoint and restart Brain.
    VectorSpaceMismatch = 0x00A2,
    // Typed-graph.
    // `SchemaInvalid` (0x0120) was removed. A schema that fails validation is
    // not reported as an error code: the response body carries a structured
    // per-problem list instead (`validation_errors`, a
    // [`SchemaValidationErrorWire`] each, with code, message and source
    // span), which a single code could not express.
    EntityNotFound = 0x0130,
    EntityTypeMismatch = 0x0131,
    EntityAmbiguous = 0x0132,
    EntityMergeConflict = 0x0133,
    StatementNotFound = 0x0140,
    StatementObjectTypeMismatch = 0x0141,
    StatementContradictsExisting = 0x0142,
    QueryTimeout = 0x0160,
    QueryOverBudget = 0x0161,
    ExtractorDisabled = 0x0170,
    ExtractorBudgetExceeded = 0x0171,
    ExtractionFailed = 0x0172,
}

/// Structured detail attached to an error.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct ErrorDetails {
    pub field: Option<String>,
    pub expected: Option<String>,
    pub actual: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub lifecycle_reason: Option<MemoryLifecycleReason>,
}

/// Machine-readable reason for a memory lifecycle conflict in the request's scope.
#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum MemoryLifecycleReason {
    AlreadySuperseded,
    Forgotten,
    HardForgotten,
    RestoreWindowClosed,
}

/// ERROR (`0x00FF`).
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct ErrorResponse {
    pub code: ErrorCodeWire,
    pub category: ErrorCategoryWire,
    pub message: String,
    pub details: Option<ErrorDetails>,
    pub retry_after_ms: Option<u32>,
}

// ===========================================================================
// Typed-graph payloads exercised by the corpus.
// ===========================================================================

/// Statement kind. The fieldless variants encode as a CBOR **string** unit
/// variant (plain serde, not an integer discriminant); `Custom(u8)` encodes
/// as a single-entry CBOR map `{"Custom": <byte>}` — the server does the
/// same. The storage-byte mapping is `0 = Fact`, `1 = Preference`,
/// `2 = Event`, `3 = Attribute`, `4 = Relation`, `5 = Directive`, and any
/// byte `>= 6` is a `Custom(byte)`.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub enum StatementKindWire {
    Fact,
    Preference,
    Event,
    Attribute,
    Relation,
    Directive,
    Custom(u8),
}

impl StatementKindWire {
    /// The storage discriminant byte for this kind.
    #[must_use]
    pub fn to_storage_byte(self) -> u8 {
        match self {
            StatementKindWire::Fact => 0,
            StatementKindWire::Preference => 1,
            StatementKindWire::Event => 2,
            StatementKindWire::Attribute => 3,
            StatementKindWire::Relation => 4,
            StatementKindWire::Directive => 5,
            StatementKindWire::Custom(b) => b,
        }
    }

    /// The kind for a storage discriminant byte. Bytes `>= 6` map to
    /// `Custom(byte)`.
    #[must_use]
    pub fn from_storage_byte(byte: u8) -> Self {
        match byte {
            0 => StatementKindWire::Fact,
            1 => StatementKindWire::Preference,
            2 => StatementKindWire::Event,
            3 => StatementKindWire::Attribute,
            4 => StatementKindWire::Relation,
            5 => StatementKindWire::Directive,
            b => StatementKindWire::Custom(b),
        }
    }
}

/// Scalar object value. Externally-tagged.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub enum StatementValueWire {
    Text(String),
    Integer(i64),
    Float(f64),
    Bool(bool),
    UnixNanos(u64),
    Blob(Vec<u8>),
    /// A stated time in its single ISO 8601 / EDTF form: a time of day
    /// (`"T09:30"`), a date (`"2026-12-21"`, `"XXXX-03-03"`), a date and time
    /// or a period (`"T10:05/T10:19"`).
    Time(StatedTime),
}

/// Statement object. Each id variant is a CBOR byte string.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub enum StatementObjectWire {
    EntityRef(#[serde(with = "crate::wire::cbor::byte_array16")] WireUuid),
    Value(StatementValueWire),
    MemoryRef(#[serde(with = "crate::wire::cbor::byte_array16")] [u8; 16]),
    StatementRef(#[serde(with = "crate::wire::cbor::byte_array16")] WireUuid),
}

/// Evidence reference: an array of byte-string memory ids, at most eight.
///
/// **A list is the only form.** The engine's own evidence type also has an
/// overflow pointer into an internal id space, and that id has no wire form:
/// a tenant surface never emits an engine id. A write naming one is refused
/// and a read dereferences the pointer before projecting, so the variant had
/// no reachable use.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub enum EvidenceRefWire {
    Inline(#[serde(with = "crate::wire::cbor::vec_byte_array16")] Vec<[u8; 16]>),
}

/// ENTITY_CREATE (`0x0130`).
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct EntityCreateRequest {
    pub entity_type_id: u32,
    pub canonical_name: String,
    pub aliases: Vec<String>,
    pub attributes_blob: Vec<u8>,
    /// Session that first mentions this entity; `0` = default session.
    /// First-mention provenance only — entity identity is session-agnostic.
    #[serde(default)]
    pub session_id: WireSessionId,
    /// Effective identity this entity-create runs as. `None` (omitted on the
    /// wire) means the op runs as the connection's own key-bound identity.
    #[serde(skip_serializing_if = "Option::is_none", default)]
    pub act_as: Option<ActAs>,
}

/// ENTITY_UPDATE (`0x0132`). Replace an entity's name, aliases, and
/// attribute blob wholesale — the way an agent revises what it knows about a
/// thing as new detail arrives.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct EntityUpdateRequest {
    #[serde(with = "crate::wire::cbor::byte_array16")]
    pub entity_id: WireUuid,
    pub canonical_name: String,
    pub aliases: Vec<String>,
    pub attributes_blob: Vec<u8>,
    /// Effective identity this update runs as. `None` (omitted on the
    /// wire) means the op runs as the connection's own key-bound identity.
    #[serde(skip_serializing_if = "Option::is_none", default)]
    pub act_as: Option<ActAs>,
}

/// ENTITY_UPDATE_RESP (`0x01B2`). The post-update view.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct EntityUpdateResponse {
    pub entity: EntityView,
}

/// ENTITY_RENAME (`0x0133`). The replaced canonical spelling becomes an alias.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct EntityRenameRequest {
    #[serde(with = "crate::wire::cbor::byte_array16")]
    pub entity_id: WireUuid,
    pub new_canonical_name: String,
    /// Effective identity this rename runs as. `None` (omitted on the
    /// wire) means the op runs as the connection's own key-bound identity.
    #[serde(skip_serializing_if = "Option::is_none", default)]
    pub act_as: Option<ActAs>,
}

/// ENTITY_RENAME_RESP (`0x01B3`). The post-rename view.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct EntityRenameResponse {
    pub entity: EntityView,
}

/// ENTITY_MERGE (`0x0134`). Fold `merged` into `survivor` when they turn out
/// to be the same real-world entity. The merge is reversible within a grace
/// window (see the response), so a wrong merge is recoverable rather than
/// destructive.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct EntityMergeRequest {
    #[serde(with = "crate::wire::cbor::byte_array16")]
    pub survivor: WireUuid,
    #[serde(with = "crate::wire::cbor::byte_array16")]
    pub merged: WireUuid,
    pub confidence: f32,
    pub reason: String,
    /// Effective identity this merge runs as. `None` (omitted on the
    /// wire) means the op runs as the connection's own key-bound identity.
    #[serde(skip_serializing_if = "Option::is_none", default)]
    pub act_as: Option<ActAs>,
}

/// ENTITY_MERGE_RESP (`0x01B4`). `audit_id` is the merge record (not an
/// entity id); `grace_period_seconds` is how long an unmerge can still undo it.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct EntityMergeResponse {
    #[serde(with = "crate::wire::cbor::byte_array16")]
    pub audit_id: WireUuid,
    pub grace_period_seconds: u64,
}

/// ENTITY_UNMERGE (`0x0135`). Undo a merge, restoring the folded-away entity
/// as its own row again. Only valid inside the merge's grace window.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct EntityUnmergeRequest {
    #[serde(with = "crate::wire::cbor::byte_array16")]
    pub merged_entity: WireUuid,
    /// Effective identity this unmerge runs as. `None` (omitted on the
    /// wire) means the op runs as the connection's own key-bound identity.
    #[serde(skip_serializing_if = "Option::is_none", default)]
    pub act_as: Option<ActAs>,
}

/// ENTITY_UNMERGE_RESP (`0x01B5`). The id the restored entity now lives under.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct EntityUnmergeResponse {
    #[serde(with = "crate::wire::cbor::byte_array16")]
    pub restored_entity_id: WireUuid,
}

/// ENTITY_TOMBSTONE (`0x0138`). Retire an entity with a reason for the audit
/// trail. Tombstoning is soft — the row survives (recoverable) but drops out
/// of resolution and traversal.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct EntityTombstoneRequest {
    #[serde(with = "crate::wire::cbor::byte_array16")]
    pub entity_id: WireUuid,
    pub reason: String,
    /// Effective identity this tombstone runs as. `None` (omitted on the
    /// wire) means the op runs as the connection's own key-bound identity.
    #[serde(skip_serializing_if = "Option::is_none", default)]
    pub act_as: Option<ActAs>,
}

/// ENTITY_TOMBSTONE_RESP (`0x01B8`). When the retirement took effect.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct EntityTombstoneResponse {
    pub tombstoned_at_unix_nanos: u64,
}

/// ENTITY_CREATE_RESP (`0x01B0`). The id is a plain CBOR array of bytes,
/// not a byte string — the server's response struct omits `serde_bytes`
/// on this field.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct EntityCreateResponse {
    #[serde(with = "crate::wire::cbor::byte_array16")]
    pub entity_id: WireUuid,
}

/// STATEMENT_CREATE (`0x0140`).
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct StatementCreateRequest {
    pub kind: StatementKindWire,
    #[serde(with = "crate::wire::cbor::byte_array16")]
    pub subject: WireUuid,
    pub predicate: String,
    pub object: StatementObjectWire,
    pub confidence: f32,
    pub evidence: EvidenceRefWire,
    pub extractor_id: u32,
    pub valid_from_unix_nanos: u64,
    pub valid_to_unix_nanos: u64,
    pub event_at_unix_nanos: u64,
    pub schema_version: u32,
    /// Conversation/run this statement belongs to; `0` = default session.
    /// A grouping key, not an isolation boundary.
    #[serde(default)]
    pub session_id: WireSessionId,
    /// Effective identity this statement-create runs as. `None` (omitted on
    /// the wire) means the op runs as the connection's own key-bound identity.
    #[serde(skip_serializing_if = "Option::is_none", default)]
    pub act_as: Option<ActAs>,
}

/// STATEMENT_CREATE_RESP (`0x01C0`). All ids encode as CBOR byte strings
/// (major type 2), matching the server's uniform 16-byte id encoding.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct StatementCreateResponse {
    #[serde(with = "crate::wire::cbor::byte_array16")]
    pub statement_id: WireUuid,
    #[serde(with = "crate::wire::cbor::byte_array16")]
    pub auto_superseded: WireUuid,
    #[serde(with = "crate::wire::cbor::byte_array16")]
    pub chain_root: WireUuid,
}

/// STATEMENT_SUPERSEDE (`0x0142`). Replace an existing claim with a revised
/// one, keeping both linked on the same supersession chain so history stays
/// intact — the way an agent updates a belief without erasing what it used to
/// hold.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct StatementSupersedeRequest {
    #[serde(with = "crate::wire::cbor::byte_array16")]
    pub old_statement_id: WireUuid,
    pub new_statement: StatementCreateRequest,
    /// Effective identity this supersede runs as. `None` (omitted on the
    /// wire) means the op runs as the connection's own key-bound identity.
    ///
    /// The server reads the selector off this outer request, not off
    /// `new_statement` — setting it there has no effect.
    #[serde(skip_serializing_if = "Option::is_none", default)]
    pub act_as: Option<ActAs>,
}

/// STATEMENT_SUPERSEDE_RESP (`0x01C2`). The new statement plus its chain root
/// and monotonically-increasing version.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct StatementSupersedeResponse {
    #[serde(with = "crate::wire::cbor::byte_array16")]
    pub new_statement_id: WireUuid,
    #[serde(with = "crate::wire::cbor::byte_array16")]
    pub chain_root: WireUuid,
    pub version: u32,
}

/// STATEMENT_TOMBSTONE (`0x0143`). Retire a statement with a coded reason for
/// the audit trail. Soft: the row survives (recoverable) but stops answering.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct StatementTombstoneRequest {
    #[serde(with = "crate::wire::cbor::byte_array16")]
    pub statement_id: WireUuid,
    pub reason: u8,
    pub reason_message: String,
    /// Effective identity this tombstone runs as. `None` (omitted on the
    /// wire) means the op runs as the connection's own key-bound identity.
    #[serde(skip_serializing_if = "Option::is_none", default)]
    pub act_as: Option<ActAs>,
}

/// STATEMENT_TOMBSTONE_RESP (`0x01C3`). When the retirement took effect.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct StatementTombstoneResponse {
    pub tombstoned_at_unix_nanos: u64,
}

/// STATEMENT_RETRACT (`0x0144`). Assert a claim was wrong (not merely
/// superseded). Retraction schedules a hard-zero after a window, so a genuine
/// mistake can be scrubbed rather than left tombstoned forever.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct StatementRetractRequest {
    #[serde(with = "crate::wire::cbor::byte_array16")]
    pub statement_id: WireUuid,
    pub reason: u8,
    pub reason_message: String,
    /// Effective identity this retraction runs as. `None` (omitted on the
    /// wire) means the op runs as the connection's own key-bound identity.
    #[serde(skip_serializing_if = "Option::is_none", default)]
    pub act_as: Option<ActAs>,
}

/// STATEMENT_RETRACT_RESP (`0x01C4`). When it was retracted, and when the
/// scheduled hard-zero will scrub it.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct StatementRetractResponse {
    pub retracted_at_unix_nanos: u64,
    pub will_zero_at_unix_nanos: u64,
}

/// STATEMENT_RESOLVE_CONFLICT (`0x0147`). Name the claim that stands in a
/// contested cell. Every other contesting claim is superseded by the survivor,
/// the survivor becomes current again, and the conflict row records who closed
/// it. Leaving a contested cell is always an operation, never an inference —
/// recall will keep returning the disagreement until someone resolves it.
///
/// The survivor's id identifies the contest: the cell is read from the
/// survivor's own `(subject, predicate)` row, so a caller cannot name a claim
/// in one cell and close another.
///
/// Refused when the id names no statement in the caller's own namespace and
/// space (`StatementNotFound` — a claim belonging to another tenant is
/// indistinguishable from one that does not exist), when the survivor is not
/// one of the contesting claims, when the key lacks `RESOLVE`, and when the
/// acting identity's trust tier is below the **highest** tier present in the
/// contest — so defeating a `Curated` claim needs `Curated`, whichever side of
/// the contest that claim is on. Both authorization refusals arrive as
/// [`ErrorCodeWire::PermissionDenied`].
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct StatementResolveConflictRequest {
    #[serde(with = "crate::wire::cbor::byte_array16")]
    pub survivor_statement_id: WireUuid,
    /// Audit note recorded with the resolution. Capped at 4 KiB; over the cap
    /// is [`ErrorCodeWire::InvalidArgument`] naming `reason_message`.
    pub reason_message: String,
    /// Effective identity this resolution runs as. `None` (omitted on the
    /// wire) means the op runs as the connection's own key-bound identity.
    #[serde(skip_serializing_if = "Option::is_none", default)]
    pub act_as: Option<ActAs>,
}

/// STATEMENT_RESOLVE_CONFLICT_RESP (`0x01C7`). When the contest was closed,
/// and how many contesting claims the survivor displaced.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct StatementResolveConflictResponse {
    pub resolved_at_unix_nanos: u64,
    pub superseded_count: u32,
}

/// STATEMENT_VOID (`0x0148`). Retroactive invalidation: the claim was never
/// true, which is a different end from having stopped being true. The claim's
/// interval is **excluded** from every world-time read rather than superseded,
/// so a voided claim is gone from history rather than dated.
///
/// A void also gives back every `valid_to` the voided claim imposed. A winning
/// claim truncates the rows it beat; voiding the winner without that revert
/// would leave the losers cut short by an interval that never existed, and
/// both ends of the cell would read as not current.
///
/// Excluding an interval is strictly more destructive than superseding one, so
/// this carries the same gate as the other currency-moving ops: `RESOLVE` plus
/// the highest trust tier present in the cell — the displaced claims included,
/// because the void moves them too. Refused with
/// [`ErrorCodeWire::StatementNotFound`] for an id outside the caller's
/// namespace and space, and [`ErrorCodeWire::PermissionDenied`] for either
/// half of the gate.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct StatementVoidRequest {
    #[serde(with = "crate::wire::cbor::byte_array16")]
    pub statement_id: WireUuid,
    /// Why the interval was never valid. Audit-only; capped at 4 KiB.
    pub reason_message: String,
    /// Effective identity this void runs as. `None` (omitted on the wire)
    /// means the op runs as the connection's own key-bound identity.
    #[serde(skip_serializing_if = "Option::is_none", default)]
    pub act_as: Option<ActAs>,
}

/// STATEMENT_VOID_RESP (`0x01C8`). When the interval was excluded, and how
/// many rows got back a `valid_to` the voided claim had set. Zero is the
/// normal case for a claim that beat nobody.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct StatementVoidResponse {
    pub voided_at_unix_nanos: u64,
    pub reverted_valid_to_count: u32,
}

/// STATEMENT_RETIER (`0x0149`). Change the provenance tier a claim carries.
///
/// A tier is immutable once written, so changing one is an explicit audited
/// operation rather than a later write — otherwise rewriting a claim becomes
/// an upgrade path to any tier the writer wants.
///
/// Two bounds, not one: the caller passes the currency-moving gate (`RESOLVE`
/// plus the highest tier in the contest), **and** the target tier may not
/// exceed the acting identity's own. A writer may lower a tier and may never
/// raise one above its own ceiling. Note the gate is `RESOLVE`, not `ADMIN`: a
/// key that mints keys is not the same authority as one that may defeat a
/// curated claim.
///
/// Refused with [`ErrorCodeWire::StatementNotFound`] outside the caller's
/// namespace and space, [`ErrorCodeWire::PermissionDenied`] for either bound,
/// [`ErrorCodeWire::InvalidArgument`] when `new_tier` names no tier, and
/// [`ErrorCodeWire::IdempotencyConflict`] when the claim already carries the
/// tier asked for.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct StatementRetierRequest {
    #[serde(with = "crate::wire::cbor::byte_array16")]
    pub statement_id: WireUuid,
    /// Target trust tier: `0` Reported, `1` Observed, `2` Asserted,
    /// `3` Curated.
    pub new_tier: u8,
    /// Audit note recorded with the change. Capped at 4 KiB.
    pub reason_message: String,
    /// Effective identity this re-tier runs as. `None` (omitted on the wire)
    /// means the op runs as the connection's own key-bound identity.
    #[serde(skip_serializing_if = "Option::is_none", default)]
    pub act_as: Option<ActAs>,
}

/// STATEMENT_RETIER_RESP (`0x01C9`). When the tier changed, and the tier the
/// row carried before — same encoding as
/// [`StatementRetierRequest::new_tier`].
#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct StatementRetierResponse {
    pub retiered_at_unix_nanos: u64,
    pub previous_tier: u8,
}

/// STATEMENT_HISTORY (`0x0145`). Walk every version on a claim's supersession
/// chain. A read, so it carries no `request_id`. Keyset-paginated on the
/// immutable chain `version`: `limit` in `1..=1000`, `cursor` opaque — empty on
/// the first page, then the `next_cursor` echoed from the previous response.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct StatementHistoryRequest {
    #[serde(with = "crate::wire::cbor::byte_array16")]
    pub anchor_id: WireUuid,
    pub include_tombstoned: bool,
    pub limit: u32,
    pub cursor: Vec<u8>,
    /// Effective identity this history read runs as. `None` (omitted on the
    /// wire) means the op runs as the connection's own key-bound identity.
    #[serde(skip_serializing_if = "Option::is_none", default)]
    pub act_as: Option<ActAs>,
}

/// STATEMENT_HISTORY_RESP (`0x01C5`), one streamed frame. `is_final` marks the
/// last frame; `total_versions` is the chain length. `next_cursor` is the opaque
/// keyset token to resume from, empty when the chain is exhausted.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct StatementHistoryResponseFrame {
    pub items: Vec<StatementView>,
    #[serde(with = "crate::wire::cbor::byte_array16")]
    pub chain_root: WireUuid,
    pub total_versions: u32,
    pub next_cursor: Vec<u8>,
    pub is_final: bool,
}

/// RELATION_CREATE (`0x0150`).
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct RelationCreateRequest {
    pub relation_type: String,
    /// Intended sense of an open relation surface.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub definition: Option<String>,
    #[serde(with = "crate::wire::cbor::byte_array16")]
    pub from_entity: WireUuid,
    #[serde(with = "crate::wire::cbor::byte_array16")]
    pub to_entity: WireUuid,
    pub properties_blob: Vec<u8>,
    pub evidence: EvidenceRefWire,
    pub extractor_id: u32,
    pub confidence: f32,
    pub valid_from_unix_nanos: u64,
    pub valid_to_unix_nanos: u64,
    /// Conversation/run this relation belongs to; `0` = default session.
    /// A grouping key, not an isolation boundary.
    #[serde(default)]
    pub session_id: WireSessionId,
    /// Effective identity this relation-create runs as. `None` (omitted on the
    /// wire) means the op runs as the connection's own key-bound identity.
    #[serde(skip_serializing_if = "Option::is_none", default)]
    pub act_as: Option<ActAs>,
}

/// RELATION_CREATE_RESP (`0x01D0`).
#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct RelationCreateResponse {
    #[serde(with = "crate::wire::cbor::byte_array16")]
    pub relation_id: WireUuid,
}

/// The scope a `SCHEMA_UPLOAD` declares AT. Integer discriminant on the wire.
///
/// Declarations resolve narrowest-first — `(namespace, space)` →
/// `(namespace, base)` → `(system, base)` — so a space overlay adds
/// definitions one space can see without touching what the rest of the
/// namespace sees.
///
/// Deliberately a two-state selector and **not** a space identifier: the
/// scope is the caller's own effective space, so there is nothing here to
/// point at someone else's space with. It is also deliberately separate from
/// `act_as` — nearly every request names a space, so reading the scope off
/// `act_as.space` would silently turn every ordinary namespace-wide
/// declaration into a per-space overlay.
#[derive(
    Clone,
    Copy,
    Debug,
    Default,
    Eq,
    PartialEq,
    serde_repr::Serialize_repr,
    serde_repr::Deserialize_repr,
)]
#[repr(u8)]
pub enum SchemaScope {
    /// The tenant's namespace-wide base: every space in the namespace
    /// resolves these declarations.
    #[default]
    Namespace = 0,
    /// An overlay at the caller's effective space. Only that space resolves
    /// these declarations; sibling spaces keep seeing the namespace base.
    Space = 1,
}

/// SCHEMA_UPLOAD (`0x0120`).
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct SchemaUploadRequest {
    pub schema_document: String,
    pub dry_run: bool,
    /// Run as a tenant on a shared-pool connection (see [`ActAs`]).
    #[serde(skip_serializing_if = "Option::is_none", default)]
    pub act_as: Option<ActAs>,
    /// Where this document declares: the namespace base, or an overlay at the
    /// caller's effective space. See [`SchemaScope`].
    ///
    /// ALWAYS ON THE WIRE — no `serde(default)`, no `skip_serializing_if`.
    /// The server declares it the same way, so a client that omits it sends a
    /// map the server cannot decode. A caller states its scope.
    pub scope: SchemaScope,
}

/// One structured schema issue, including its stable code and source location.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct SchemaValidationErrorWire {
    pub code: String,
    pub message: String,
    pub line: u32,
    pub column: u32,
    pub length: u32,
    pub severity: u8,
}

/// SCHEMA_UPLOAD_RESP (`0x01A0`).
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct SchemaUploadResponse {
    pub namespace: String,
    pub schema_version: u32,
    pub validation_errors: Vec<SchemaValidationErrorWire>,
}

/// Target kinds for a [`SchemaDropRequest`]. `target_kind` MUST be one of
/// these; the server rejects any other discriminant with `InvalidRequest`.
///
/// Entity types are deliberately absent: they are global in the storage
/// model, so dropping one would race rows in other namespaces that reference
/// the same shared type — the same reason `SCHEMA_REPLACE` never drops them.
pub mod schema_drop_target {
    /// Drop a declared predicate.
    pub const PREDICATE: u8 = 0;
    /// Drop a declared relation_type.
    pub const RELATION_TYPE: u8 = 1;
}

/// `SCHEMA_DROP` (`0x0125`) — surgical narrow of a single declared type.
///
/// The per-type counterpart to the namespace-wide `SCHEMA_REPLACE`: removes one
/// declared predicate or relation_type from the active schema set, then bumps
/// the namespace to a new version whose document no longer declares it. Existing
/// rows on the dropped type survive as orphans — readable as plain memories, no
/// longer enriched from the typed-graph tables.
///
/// `force` is required only when the target still has live (non-tombstoned)
/// rows: `false` with live rows present is rejected with `Conflict` and mutates
/// nothing. A type with no live rows drops without `force`.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct SchemaDropRequest {
    /// Namespace the target lives in. MUST equal the caller's own namespace,
    /// or the server rejects with `Unauthorized`.
    pub namespace: String,
    /// One of [`schema_drop_target`]. Any other value → `InvalidRequest`.
    pub target_kind: u8,
    /// Local name of the predicate / relation_type to drop (the qname is
    /// `{namespace}:{target_name}`).
    pub target_name: String,
    /// Confirmation flag required only when the target still has live rows.
    pub force: bool,
    /// Run as a tenant on a shared-pool connection (see [`ActAs`]).
    #[serde(skip_serializing_if = "Option::is_none", default)]
    pub act_as: Option<ActAs>,
    /// Which scope this operation narrows: the namespace base, or an overlay
    /// at the caller's effective space. See [`SchemaScope`].
    ///
    /// A narrowing reaches exactly the declarations the named scope made.
    /// Dropping at the base leaves every space's own overlay standing;
    /// dropping in a space leaves the tenant's base standing, because a space
    /// may not narrow vocabulary its siblings resolve.
    ///
    /// ALWAYS ON THE WIRE — no `serde(default)`, no `skip_serializing_if`.
    /// The server declares it the same way, so a client that omits it sends a
    /// map the server cannot decode. A caller states its scope.
    pub scope: SchemaScope,
}

/// `SCHEMA_DROP_RESP` (`0x01A5`).
///
/// `schema_version` is the new active version after the narrow, or `0` when
/// nothing was dropped or the drop was rejected. `dropped` is `true` only when
/// a declared row was actually removed. `live_rows` is the count of live rows
/// found referencing the target — non-zero with `dropped == false` means the
/// drop was refused for lack of `force`.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct SchemaDropResponse {
    pub namespace: String,
    pub schema_version: u32,
    pub target_kind: u8,
    pub target_name: String,
    pub dropped: bool,
    pub live_rows: u32,
    pub validation_errors: Vec<SchemaValidationErrorWire>,
}

/// `SCHEMA_REPLACE` (`0x0127`) — destructive namespace swap.
///
/// Unlike `SCHEMA_UPLOAD`, this DROPS every declared row in the namespace
/// before the new document lands. Entities whose type disappears survive as
/// orphans: still readable as plain memories, no longer enriched from the
/// typed-graph tables.
///
/// `force_drop_existing` MUST be `true` — the server rejects `false` with
/// `InvalidRequest`. It is a confirmation step for an irreversible operation,
/// not a mode switch, which is why the SDK does not default it.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct SchemaReplaceRequest {
    /// Schema DSL source. Must declare the same namespace as the connection's,
    /// or the server rejects with `InvalidRequest`.
    pub schema_document: String,
    /// MUST be `true`.
    pub force_drop_existing: bool,
    /// Run as a tenant on a shared-pool connection (see [`ActAs`]).
    #[serde(skip_serializing_if = "Option::is_none", default)]
    pub act_as: Option<ActAs>,
    /// Which scope this operation narrows: the namespace base, or an overlay
    /// at the caller's effective space. See [`SchemaScope`].
    ///
    /// A narrowing reaches exactly the declarations the named scope made.
    /// Dropping at the base leaves every space's own overlay standing;
    /// dropping in a space leaves the tenant's base standing, because a space
    /// may not narrow vocabulary its siblings resolve.
    ///
    /// ALWAYS ON THE WIRE — no `serde(default)`, no `skip_serializing_if`.
    /// The server declares it the same way, so a client that omits it sends a
    /// map the server cannot decode. A caller states its scope.
    pub scope: SchemaScope,
}

/// `SCHEMA_REPLACE_RESP` (`0x01A7`).
///
/// `dropped_count` is how many declared rows were removed before the new
/// schema took effect. `schema_version` is always greater than the
/// pre-replace version.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct SchemaReplaceResponse {
    pub namespace: String,
    pub schema_version: u32,
    pub dropped_count: u32,
    pub validation_errors: Vec<SchemaValidationErrorWire>,
}

/// Why a stream was cancelled. Carried by [`CancelStreamRequest`].
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub enum CancellationReason {
    /// The caller no longer needs the results — the ordinary case when a
    /// consumer breaks out of a `recall` loop early.
    ClientUnneeded,
    /// A client-side deadline elapsed.
    Timeout,
    /// Anything else, with a free-text explanation.
    Other(String),
}

/// `CANCEL_STREAM` (`0x0050`) — stop an in-flight stream.
///
/// Sent on a NEW stream id, naming the stream to cancel in
/// `target_stream_id`; the server answers `CANCEL_STREAM_ACK` and stops
/// emitting frames for the target. Without this a consumer that abandons a
/// streamed `recall` leaves the server producing frames nobody reads.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct CancelStreamRequest {
    pub target_stream_id: u32,
    pub reason: CancellationReason,
}

/// `CANCEL_STREAM_ACK` (`0x00D0`).
#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct CancelStreamAck {
    pub target_stream_id: u32,
    pub cancelled_at_unix_nanos: u64,
}

/// Time window for a query. `None` bounds are open-ended.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct TimeRangeWire {
    pub from_unix_ms: Option<u64>,
    pub to_unix_ms: Option<u64>,
}

/// Retriever family selector, as carried inside [`RetrieverSelectionWire`].
///
/// Encodes as the **variant-name string**, not the discriminant. `#[repr(u8)]`
/// is a memory-layout hint; serde ignores it because this derives plain
/// `Serialize`, not `serde_repr::Serialize_repr`. So
/// `Explicit([Semantic, Graph])` goes on the wire as
/// `{"Explicit": ["Semantic", "Graph"]}`.
///
/// The discriminants are kept because the server pins them for its own storage,
/// and because [`RetrieverNameWire`] — the response-side twin that really is an
/// integer — shares them. Reading `#[repr(u8)]` as "this is an integer on the
/// wire" is what previously made the Python and TypeScript SDKs send `0`/`2`
/// here, which the server cannot deserialize.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[repr(u8)]
pub enum RetrieverWire {
    Semantic = 0,
    Lexical = 1,
    Graph = 2,
}

/// Auto-routing vs explicit retriever list. Externally tagged (`"Auto"`
/// string or `{"Explicit": [...]}` map), matching the server.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub enum RetrieverSelectionWire {
    Auto,
    Explicit(Vec<RetrieverWire>),
}

/// Per-query fusion override.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct FusionConfigWire {
    pub k: u32,
    pub semantic_weight: f32,
    pub lexical_weight: f32,
    pub graph_weight: f32,
}

/// The retriever/fusion selection carried by a query. Embedded by the
/// `QUERY_EXPLAIN` / `QUERY_TRACE` debug ops.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct QueryRequest {
    pub text: String,
    #[serde(with = "crate::wire::opt_byte_array16")]
    pub entity_anchor: Option<WireUuid>,
    pub kind_filter: Vec<u8>,
    pub predicate_filter: Vec<String>,
    /// Sessions to scope the query to. `None` or empty = no restriction
    /// (every session in the caller's space). Mirrors
    /// [`RecallRequest::session_filter`].
    ///
    /// **Newly capped** at [`SESSION_FILTER_MAX_ENTRIES`]. This was unbounded
    /// on `QUERY`; a longer filter is now refused with `InvalidArgument`.
    pub session_filter: Option<Vec<WireSessionId>>,
    pub time_filter: Option<TimeRangeWire>,
    pub as_of_record_time_unix_nanos: Option<u64>,
    pub confidence_min: Option<f32>,
    pub include_tombstoned: bool,
    pub include_superseded: bool,
    pub limit: u32,
    pub retrievers: RetrieverSelectionWire,
    pub fusion_config: Option<FusionConfigWire>,
}

/// MATERIALIZE_PROCEDURAL (`0x0164`).
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct MaterializeProceduralRequest {
    #[serde(with = "crate::wire::cbor::byte_array16")]
    pub space_id: WireUuid,
    /// Sessions to scope the materialization to. `None` or empty = no
    /// restriction.
    ///
    /// **Newly capped** at [`SESSION_FILTER_MAX_ENTRIES`]. This was unbounded
    /// on `MATERIALIZE_PROCEDURAL`; a longer filter is now refused with
    /// `InvalidArgument`.
    pub session_filter: Option<Vec<WireSessionId>>,
    pub top_k: u32,
    pub min_confidence: f32,
    pub categories: Vec<String>,
    /// Effective identity this materialization runs as. `None` (omitted on the
    /// wire) means the op runs as the connection's own key-bound identity.
    #[serde(skip_serializing_if = "Option::is_none", default)]
    pub act_as: Option<ActAs>,
}

/// MATERIALIZE_PROCEDURAL_RESP (`0x01E4`).
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct MaterializeProceduralResponse {
    pub system_block: String,
    /// Each id encodes as a CBOR byte string (major type 2) inside the
    /// array, matching the server's uniform 16-byte id encoding.
    #[serde(with = "crate::wire::cbor::vec_byte_array16")]
    pub statement_ids: Vec<WireUuid>,
    pub total_candidates: u32,
    pub trimmed_by_budget: bool,
}

// ===========================================================================
// SPACE registry — SPACE_CREATE / SPACE_LIST / SPACE_DELETE.
// ===========================================================================

/// One space row in a [`SpaceListResponse`]. `space_id` is the
/// human-readable structured space string from the registry (a CBOR text
/// string), not the derived 16-byte storage id.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct SpaceView {
    pub space: String,
    pub created_at_unix_nanos: u64,
    pub last_active_unix_nanos: u64,
    pub memory_count: u64,
    pub session_count: u32,
}

/// Extraction setting selected when provisioning a space.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum ExtractionMode {
    #[default]
    Enabled,
    Disabled,
}

impl ExtractionMode {
    #[must_use]
    pub fn is_enabled(&self) -> bool {
        matches!(self, Self::Enabled)
    }
}

/// SPACE_CREATE (`0x0070`). Provisions the caller's effective space
/// explicitly; idempotent (a create for an existing space returns the
/// existing row with `created = false`).
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct SpaceCreateRequest {
    /// Opaque caller metadata blob (quota hints, labels). `None` for a bare
    /// provision (omitted on the wire).
    #[serde(skip_serializing_if = "Option::is_none", default)]
    pub metadata: Option<Vec<u8>>,
    #[serde(skip_serializing_if = "Option::is_none", default)]
    pub act_as: Option<ActAs>,
    #[serde(default, skip_serializing_if = "ExtractionMode::is_enabled")]
    pub extraction: ExtractionMode,
}

/// SPACE_CREATE_RESP (`0x00F0`). `space` is the human-readable structured
/// space string this create resolved to (a CBOR text string).
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct SpaceCreateResponse {
    pub space: String,
    /// `false` on an idempotent replay of an existing space.
    pub created: bool,
    pub created_at_unix_nanos: u64,
    pub last_active_unix_nanos: u64,
    pub memory_count: u64,
    pub session_count: u32,
}

/// Largest `limit` one `SPACE_LIST_REQ` may ask for.
pub const SPACE_LIST_MAX_LIMIT: u32 = 1000;

/// Most space strings one `SPACE_LIST_REQ` may name in `spaces`.
pub const SPACE_LIST_MAX_SPACES: usize = 200;

/// SPACE_LIST (`0x0071`). One page of the caller's namespace's spaces, in
/// the namespace's stable space order. `limit` is validated server-side to
/// `1..=SPACE_LIST_MAX_LIMIT`.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct SpaceListRequest {
    pub limit: u32,
    /// Empty on the first page; otherwise the opaque `next_cursor`.
    pub cursor: Vec<u8>,
    /// Empty lists every space. Otherwise `1..=SPACE_LIST_MAX_SPACES`
    /// distinct space strings, each as `act_as.space` names a space: the
    /// page holds only those of them that exist in the caller's namespace,
    /// still in space order and paged by `limit` and `cursor`. A string
    /// naming no space of the caller's namespace is absent from the page,
    /// not refused. Brain refuses more than `SPACE_LIST_MAX_SPACES`, a
    /// repeated string, or one `act_as.space` refuses, naming `spaces`.
    #[serde(skip_serializing_if = "Vec::is_empty", default)]
    pub spaces: Vec<String>,
    #[serde(skip_serializing_if = "Option::is_none", default)]
    pub act_as: Option<ActAs>,
}

/// SPACE_LIST_RESP (`0x00F1`). A page can hold fewer than `limit` spaces,
/// even none, and still carry a `next_cursor`.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct SpaceListResponse {
    pub spaces: Vec<SpaceView>,
    /// Empty when the listing is exhausted; otherwise resume from it.
    pub next_cursor: Vec<u8>,
    /// `true` when the listing covers every shard. Brain lists only the
    /// caller-shard's spaces, so this is `false` until cross-shard
    /// scatter-gather lands — treat `false` as "partial".
    pub cross_shard_complete: bool,
}

/// SPACE_DELETE (`0x0072`). GDPR erasure of the caller's effective space:
/// removes every row under `(namespace, space)`. Hard/immediate.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct SpaceDeleteRequest {
    #[serde(skip_serializing_if = "Option::is_none", default)]
    pub act_as: Option<ActAs>,
}

/// SPACE_DELETE_RESP (`0x00F2`). `space` is the human-readable structured
/// space string this delete targeted (a CBOR text string).
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct SpaceDeleteResponse {
    pub space: String,
    /// `false` when the space had no registry row.
    pub existed: bool,
    /// Number of memories tombstoned by the cascade.
    pub memories_forgotten: u64,
}

// ===========================================================================
// SESSION registry — SESSION_CREATE / SESSION_LIST / SESSION_DELETE.
// ===========================================================================

/// One session row in a [`SessionListResponse`].
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct SessionView {
    pub session_id: WireSessionId,
    pub created_at_unix_nanos: u64,
    pub last_active_unix_nanos: u64,
    #[serde(skip_serializing_if = "Option::is_none", default)]
    pub title: Option<String>,
    pub memory_count: u32,
}

/// SESSION_CREATE (`0x0073`). Provisions a session under the caller's
/// effective space explicitly; idempotent.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct SessionCreateRequest {
    pub session_id: WireSessionId,
    /// Optional human label for the session.
    ///
    /// Capped at [`SESSION_TITLE_MAX_BYTES`] (256) — **down from 1024**. A
    /// title between 257 and 1024 bytes that an older server accepted is now
    /// refused with `InvalidArgument` and `details.field == "title"`. The cap
    /// counts UTF-8 bytes, not characters.
    #[serde(skip_serializing_if = "Option::is_none", default)]
    pub title: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none", default)]
    pub act_as: Option<ActAs>,
}

/// SESSION_CREATE_RESP (`0x00F3`). `space_id` is the derived 16-byte storage
/// id (a CBOR byte string).
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct SessionCreateResponse {
    #[serde(with = "crate::wire::cbor::byte_array16")]
    pub space_id: WireUuid,
    pub session_id: WireSessionId,
    /// `false` on an idempotent replay of an existing session.
    pub created: bool,
    pub created_at_unix_nanos: u64,
    pub last_active_unix_nanos: u64,
    pub memory_count: u32,
}

/// `SESSION_GET_REQ`. Reads one session in the effective space.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct SessionGetRequest {
    pub session_id: WireSessionId,
    #[serde(skip_serializing_if = "Option::is_none", default)]
    pub act_as: Option<ActAs>,
}

/// Largest `limit` one `SESSION_LIST_REQ` may ask for.
pub const SESSION_LIST_MAX_LIMIT: u32 = 1000;

/// SESSION_LIST (`0x0074`). One page of one `(namespace, space)`'s sessions,
/// most recently active first. `limit` is validated server-side to
/// `1..=SESSION_LIST_MAX_LIMIT`.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct SessionListRequest {
    pub limit: u32,
    /// Empty on the first page; otherwise the opaque `next_cursor`.
    pub cursor: Vec<u8>,
    #[serde(skip_serializing_if = "Option::is_none", default)]
    pub act_as: Option<ActAs>,
}

/// SESSION_LIST_RESP (`0x00F4`). `space_id` is the derived 16-byte storage id
/// (a CBOR byte string).
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct SessionListResponse {
    #[serde(with = "crate::wire::cbor::byte_array16")]
    pub space_id: WireUuid,
    pub sessions: Vec<SessionView>,
    /// Empty when the listing is exhausted; otherwise resume from it.
    pub next_cursor: Vec<u8>,
}

/// SESSION_DELETE (`0x0075`). Removes a session's memories + graph rows.
/// Defaults to soft (7-day grace); `hard = true` zeroes immediately. The
/// default session (`session_id = 0`) is non-deletable.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct SessionDeleteRequest {
    pub session_id: WireSessionId,
    /// `true` ⇒ hard tombstone (immediate); `false` (default) ⇒ soft.
    #[serde(default)]
    pub hard: bool,
    #[serde(skip_serializing_if = "Option::is_none", default)]
    pub act_as: Option<ActAs>,
}

/// SESSION_DELETE_RESP (`0x00F5`). `space_id` is the derived 16-byte storage
/// id (a CBOR byte string).
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct SessionDeleteResponse {
    #[serde(with = "crate::wire::cbor::byte_array16")]
    pub space_id: WireUuid,
    pub session_id: WireSessionId,
    /// `false` when the session had no registry row.
    pub existed: bool,
    /// Number of memories tombstoned by the cascade.
    pub memories_forgotten: u64,
}

// ===========================================================================
// TXN_BEGIN / TXN_COMMIT / TXN_ABORT.
// ===========================================================================

/// TXN_BEGIN (`0x0040`). The client mints the `txn_id`; the server binds the
/// transaction to it for the duration of the session.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct TxnBeginRequest {
    #[serde(with = "crate::wire::cbor::byte_array16")]
    pub txn_id: WireUuid,
    pub timeout_seconds: u32,
    /// Effective identity every write buffered in this transaction commits as.
    /// Delegation is fixed at begin. Commit and abort may restate the same identity.
    #[serde(skip_serializing_if = "Option::is_none", default)]
    pub act_as: Option<ActAs>,
}

/// TXN_BEGIN_RESP (`0x00C0`).
#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct TxnBeginResponse {
    #[serde(with = "crate::wire::cbor::byte_array16")]
    pub txn_id: WireUuid,
    pub timeout_seconds: u32,
    pub started_at_unix_nanos: u64,
}

/// TXN_COMMIT (`0x0041`).
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct TxnCommitRequest {
    #[serde(with = "crate::wire::cbor::byte_array16")]
    pub txn_id: WireUuid,
    /// Optional selector for the identity fixed at begin.
    #[serde(skip_serializing_if = "Option::is_none", default)]
    pub act_as: Option<ActAs>,
}

/// TXN_COMMIT_RESP (`0x00C1`).
#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct TxnCommitResponse {
    #[serde(with = "crate::wire::cbor::byte_array16")]
    pub txn_id: WireUuid,
    pub committed_at_unix_nanos: u64,
    pub operations_applied: u32,
}

/// TXN_ABORT (`0x0042`).
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct TxnAbortRequest {
    #[serde(with = "crate::wire::cbor::byte_array16")]
    pub txn_id: WireUuid,
    /// Optional selector for the identity fixed at begin.
    #[serde(skip_serializing_if = "Option::is_none", default)]
    pub act_as: Option<ActAs>,
}

/// TXN_ABORT_RESP (`0x00C2`).
#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct TxnAbortResponse {
    #[serde(with = "crate::wire::cbor::byte_array16")]
    pub txn_id: WireUuid,
    pub operations_discarded: u32,
}

// ===========================================================================
// SUBSCRIBE / UNSUBSCRIBE + the subscription event union.
// ===========================================================================

/// Subscription event kind. Integer discriminant on the wire (mirrors the
/// server's `EventType`). `Forgotten` carries its body in `journal`.
/// Typed-graph variants carry their body in `graph_payload`.
#[derive(
    Clone, Copy, Debug, Eq, PartialEq, serde_repr::Serialize_repr, serde_repr::Deserialize_repr,
)]
#[repr(u8)]
pub enum EventType {
    // Cognitive events.
    Encoded = 0,
    Forgotten = 1,
    Reclaimed = 2,
    KindChanged = 3,

    // Typed-graph events (graph_payload populated).
    EntityCreated = 16,
    EntityUpdated = 17,
    EntityRenamed = 18,
    EntityMerged = 19,
    EntityUnmerged = 20,
    EntityTombstoned = 21,
    StatementCreated = 22,
    StatementSuperseded = 23,
    StatementTombstoned = 24,
    RelationCreated = 25,
    RelationSuperseded = 26,
    SchemaUpdated = 29,
    RelationTombstoned = 30,

    // Unified-edge change feed (edge_payload populated).
    EdgeAdded = 31,
    EdgeRemoved = 32,
    EdgeSuperseded = 33,
    Lifecycle = 34,
    Lagged = 35,
    Superseded = 36,
    Restored = 37,
}

/// Vector-similarity subscription filter.
#[derive(Clone, Copy, Debug, PartialEq, Serialize, Deserialize)]
pub struct SimilarityFilter {
    pub reference_memory_id: WireMemoryId,
    pub threshold: f32,
}

/// Selects which events a subscription receives. Every field except `spaces`
/// may be left `None`/empty to mean "no constraint".
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct SubscriptionFilter {
    pub session_filter: Option<Vec<WireSessionId>>,
    pub kinds: Option<Vec<MemoryKindWire>>,
    pub similar_to: Option<SimilarityFilter>,
    /// The space whose events the subscriber wants, named by its resolved id.
    /// The server accepts only the caller's effective space (the `act_as`
    /// target when the subscription carries one) and refuses `None`, an empty
    /// list, or any other id: a shard is multi-tenant, so an unfiltered feed
    /// would carry other tenants' events. Resolve the id with
    /// [`crate::client::derive_space_id`].
    #[serde(with = "crate::wire::cbor::opt_vec_byte_array16")]
    pub spaces: Option<Vec<WireUuid>>,
    /// Restrict ordinary business events to these memories. Journal events
    /// always cover the entire authorized space.
    pub memory_ids: Option<Vec<WireMemoryId>>,
}

/// SUBSCRIBE (`0x0030`). Opens a long-lived push stream; the server emits
/// `SUBSCRIBE_EVENT` (`0x00B0`) frames on the subscription's stream id until
/// the client sends `UNSUBSCRIBE` (`0x0031`).
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct SubscribeRequest {
    pub filter: SubscriptionFilter,
    pub include_history: bool,
    pub from_cursor: Option<SubscriptionCursor>,
    pub max_inflight: u32,
    /// Effective identity this subscription runs as, on behalf of the
    /// authenticated connection principal. `None` (the common case, and
    /// omitted on the wire) means the op runs as the connection's own
    /// key-bound identity.
    #[serde(skip_serializing_if = "Option::is_none", default)]
    pub act_as: Option<ActAs>,
}

/// Side-channel payload on an `EdgeAdded` / `EdgeRemoved` / `EdgeSuperseded`
/// event. Covers both memory-graph edges and typed-graph relations.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct EdgeEventPayload {
    /// `0` = Memory, `1` = Entity.
    pub from_kind: u8,
    #[serde(with = "crate::wire::cbor::byte_array16")]
    pub from_id: WireUuid,
    pub to_kind: u8,
    #[serde(with = "crate::wire::cbor::byte_array16")]
    pub to_id: WireUuid,
    /// `0` = Builtin memory-graph kind, `1` = Mentions, `2` = Typed relation.
    pub edge_kind_tag: u8,
    pub edge_kind_byte: u8,
    /// `Some(_)` for typed-relation events.
    pub relation_type_id: Option<u32>,
    pub weight: f32,
    #[serde(with = "crate::wire::opt_byte_array16")]
    pub relation_id: Option<WireUuid>,
    #[serde(with = "crate::wire::opt_byte_array16")]
    pub superseded_relation_id: Option<WireUuid>,
    /// `0` = EXPLICIT, `1` = AUTO_DERIVED.
    pub origin: u8,
}

/// SUBSCRIBE_EVENT (`0x00B0`) — a single server-push event frame.
/// Write progress is carried by lifecycle journal events.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct SubscriptionEvent {
    pub event_type: EventType,
    /// Omitted when the event has no associated memory.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub memory_id: Option<WireMemoryId>,
    pub session_id: WireSessionId,
    pub text: String,
    pub kind: MemoryKindWire,
    pub salience: f32,
    pub timestamp_unix_nanos: u64,
    pub lsn: u64,
    /// `None` for cognitive events; `Some(_)` for typed-graph events.
    pub graph_payload: Option<GraphEventPayload>,
    /// `Some(_)` for `EdgeAdded` / `EdgeRemoved` / `EdgeSuperseded`.
    pub edge_payload: Option<EdgeEventPayload>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub journal: Option<Box<SubscriptionJournalEvent>>,
}

#[derive(
    Clone, Copy, Debug, Eq, PartialEq, serde_repr::Serialize_repr, serde_repr::Deserialize_repr,
)]
#[repr(u8)]
pub enum LifecycleStage {
    Extraction = 0,
    EntityResolution = 1,
    StatementIndexing = 2,
    LexicalPublication = 3,
    StatementVectors = 4,
    AutoEdges = 5,
    TemporalEdges = 6,
    /// The memory's embedding, written after the acknowledgement.
    Embedding = 7,
}

#[derive(
    Clone, Copy, Debug, Eq, PartialEq, serde_repr::Serialize_repr, serde_repr::Deserialize_repr,
)]
#[repr(u8)]
pub enum LifecycleFailureCause {
    PermanentProviderFailure = 0,
    RetryExhausted = 1,
    PublicationFailed = 2,
    InvalidData = 3,
}

/// An exclusive resume position in one exact space generation.
#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct SubscriptionCursor {
    #[serde(with = "crate::wire::cbor::byte_array16")]
    pub generation: WireUuid,
    pub position: u64,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(tag = "type", content = "data", rename_all = "snake_case")]
pub enum SubscriptionJournalEvent {
    Lifecycle(LifecycleEvent),
    Lagged(LaggedEvent),
    LiveLagged(LiveLaggedEvent),
    Superseded(SupersededEvent),
    Forgotten(ForgottenEvent),
    Restored(RestoredEvent),
}

#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize, Deserialize)]
pub struct LifecycleEvent {
    pub cursor: SubscriptionCursor,
    /// Omitted when the journal entry has no known memory.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub memory_id: Option<WireMemoryId>,
    /// WAL position of the pipeline write or history change.
    pub write_lsn: u64,
    pub member: u32,
    pub attempt: u64,
    pub state: LifecycleState,
}

/// What one extraction verdict derived from its memory.
#[derive(Clone, Copy, Debug, Default, Eq, PartialEq, Serialize, Deserialize)]
pub struct ExtractionYield {
    pub entities: u32,
    pub statements: u32,
    pub relations: u32,
    /// Extracted statements and relations the space's schema or merges left out.
    pub dropped: u32,
    /// Model tokens the verdict's compose attempt spent. Absent when no model
    /// call was made or the provider reported no usage.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub usage: Option<DerivationUsage>,
}

/// Model tokens one derivation attempt spent, as its provider reported them.
#[derive(Clone, Copy, Debug, Default, Eq, PartialEq, Serialize, Deserialize)]
pub struct DerivationUsage {
    /// Every input token, cached ones included.
    pub prompt_tokens: u64,
    /// The input tokens served from the provider's prompt cache.
    pub cached_tokens: u64,
    pub completion_tokens: u64,
    pub reasoning_tokens: u64,
}

/// Records a memory being superseded by another memory.
#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize, Deserialize)]
pub struct SupersededEvent {
    pub cursor: SubscriptionCursor,
    pub memory_id: WireMemoryId,
    /// The memory that replaces the superseded memory.
    pub superseded_by: WireMemoryId,
}

/// Records a memory being forgotten.
#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize, Deserialize)]
pub struct ForgottenEvent {
    pub cursor: SubscriptionCursor,
    pub memory_id: WireMemoryId,
    /// `Soft` stays restorable within the grace window. `Hard` is final.
    pub mode: ForgetMode,
}

/// Records a forgotten memory being restored.
#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize, Deserialize)]
pub struct RestoredEvent {
    pub cursor: SubscriptionCursor,
    pub memory_id: WireMemoryId,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(tag = "state", rename_all = "snake_case")]
pub enum LifecycleState {
    Accepted,
    RepairStarted,
    Queued {
        obligation: LifecycleObligation,
    },
    Started {
        obligation: LifecycleObligation,
    },
    Retrying {
        obligation: LifecycleObligation,
    },
    Completed {
        obligation: LifecycleObligation,
        count: u64,
        /// What an extraction verdict derived. Present only on an extraction
        /// completion; `count` stays the obligation's own count.
        #[serde(default, skip_serializing_if = "Option::is_none")]
        extracted: Option<ExtractionYield>,
    },
    Skipped {
        obligation: LifecycleObligation,
    },
    Replaced {
        obligation: LifecycleObligation,
        replacement: LifecycleObligation,
    },
    /// A stage failed; the write will not settle in this attempt. Independent
    /// stages may still drain.
    Failed {
        stage: LifecycleStage,
        cause: LifecycleFailureCause,
    },
    /// The attempt ended with all required work complete.
    Settled,
    /// The attempt ended with nothing outstanding and a stage failure
    /// recorded, the failure named here. Sent once per such attempt; only an
    /// operator repair (`RepairStarted`) continues the write.
    Halted {
        stage: LifecycleStage,
        cause: LifecycleFailureCause,
    },
    /// A durable history change for the memory.
    HistoryChanged {
        ordinal: u16,
    },
}

#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize, Deserialize)]
pub struct LifecycleObligation {
    pub stage: LifecycleStage,
    #[serde(with = "crate::wire::cbor::byte_array16")]
    pub item: WireUuid,
    pub token: u64,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize, Deserialize)]
pub struct LaggedEvent {
    pub cursor: SubscriptionCursor,
    pub first_missed: u64,
    pub last_missed: u64,
}

/// Live business events the subscriber lost because it fell behind its
/// shard's live feed. The live feed has no replay: the caller refetches the
/// affected state. `cursor` is the journal position already reached; no
/// journal entry was lost.
#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize, Deserialize)]
pub struct LiveLaggedEvent {
    pub cursor: SubscriptionCursor,
    pub missed: u64,
}

/// UNSUBSCRIBE (`0x0031`). `target_stream_id` is the stream id of the
/// subscription to tear down.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct UnsubscribeRequest {
    pub target_stream_id: u32,
}

/// UNSUBSCRIBE_RESP (`0x00B1`).
#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct UnsubscribeResponse {
    pub target_stream_id: u32,
    pub final_cursor: Option<SubscriptionCursor>,
}

// ---------------------------------------------------------------------------
// Typed-graph subscription event bodies.
// ---------------------------------------------------------------------------

/// Typed payload for a typed-graph SUBSCRIBE event. Externally-tagged enum
/// (CBOR map keyed by the variant name), matching the server. Discriminated
/// at the application level by [`SubscriptionEvent::event_type`].
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub enum GraphEventPayload {
    EntityCreated(EntityCreatedEvent),
    EntityUpdated(EntityUpdatedEvent),
    EntityRenamed(EntityRenamedEvent),
    EntityMerged(EntityMergedEvent),
    EntityUnmerged(EntityUnmergedEvent),
    EntityTombstoned(EntityTombstonedEvent),
    StatementCreated(StatementCreatedEvent),
    StatementSuperseded(StatementSupersededEvent),
    StatementTombstoned(StatementTombstonedEvent),
    RelationCreated(RelationCreatedEvent),
    RelationSuperseded(RelationSupersededEvent),
    RelationTombstoned(RelationTombstonedEvent),
    SchemaUpdated(SchemaUpdatedEvent),
}

/// [`GraphEventPayload::EntityCreated`] body: a new typed entity was created.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct EntityCreatedEvent {
    #[serde(with = "crate::wire::cbor::byte_array16")]
    pub entity_id: WireUuid,
    pub entity_type_id: u32,
    pub canonical_name: String,
}

/// [`GraphEventPayload::EntityUpdated`] body: an entity's attributes changed;
/// `embedding_version_changed` flags whether its vector was re-embedded.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct EntityUpdatedEvent {
    #[serde(with = "crate::wire::cbor::byte_array16")]
    pub entity_id: WireUuid,
    pub entity_type_id: u32,
    /// The entity's canonical name, or `None` when every subject who named it
    /// has been erased. A subscriber keying a display cache on this must key
    /// on `entity_id` and treat `None` as "the name is gone", not as a rename
    /// to the empty string.
    pub canonical_name: Option<String>,
    pub embedding_version_changed: bool,
}

/// [`GraphEventPayload::EntityRenamed`] body: an entity's canonical name
/// changed; `old_moved_to_alias` says whether the old name was kept as an alias.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct EntityRenamedEvent {
    #[serde(with = "crate::wire::cbor::byte_array16")]
    pub entity_id: WireUuid,
    /// The name the entity carried before the rename, or `None` when that
    /// spelling is no longer readable because every subject who supplied it
    /// has been erased.
    pub old_canonical_name: Option<String>,
    /// The name the entity carries after the rename, or `None` when no
    /// readable spelling is left. A subscriber must not fall back to the old
    /// name on `None`: the entity is unnamed, not unchanged.
    pub new_canonical_name: Option<String>,
    pub old_moved_to_alias: bool,
}

/// [`GraphEventPayload::EntityMerged`] body: two entities were unified into
/// `survivor`; reports how many statements and relations were rerouted.
#[derive(Clone, Copy, Debug, PartialEq, Serialize, Deserialize)]
pub struct EntityMergedEvent {
    #[serde(with = "crate::wire::cbor::byte_array16")]
    pub survivor: WireUuid,
    #[serde(with = "crate::wire::cbor::byte_array16")]
    pub merged: WireUuid,
    #[serde(with = "crate::wire::cbor::byte_array16")]
    pub audit_id: WireUuid,
    pub confidence: f32,
    pub statements_rerouted: u32,
    pub relations_rerouted: u32,
}

/// [`GraphEventPayload::EntityUnmerged`] body: a prior merge was reversed,
/// splitting `restored_entity_id` back out of `from_survivor`.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct EntityUnmergedEvent {
    #[serde(with = "crate::wire::cbor::byte_array16")]
    pub restored_entity_id: WireUuid,
    #[serde(with = "crate::wire::cbor::byte_array16")]
    pub from_survivor: WireUuid,
    #[serde(with = "crate::wire::cbor::byte_array16")]
    pub audit_id: WireUuid,
}

/// [`GraphEventPayload::EntityTombstoned`] body: an entity was soft-deleted, with
/// the operator-supplied reason.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct EntityTombstonedEvent {
    #[serde(with = "crate::wire::cbor::byte_array16")]
    pub entity_id: WireUuid,
    pub reason: String,
}

/// [`GraphEventPayload::StatementCreated`] body: a new typed statement was
/// asserted about `subject`.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct StatementCreatedEvent {
    #[serde(with = "crate::wire::cbor::byte_array16")]
    pub statement_id: WireUuid,
    /// 1=Fact, 2=Preference, 3=Event.
    pub kind: u8,
    #[serde(with = "crate::wire::cbor::byte_array16")]
    pub subject: WireUuid,
    pub predicate: String,
    pub confidence: f32,
    /// Whether the source affirms the statement or denies it.
    pub polarity: Polarity,
}

/// [`GraphEventPayload::StatementSuperseded`] body: `new_statement_id` replaced
/// `old_statement_id`; `chain_root` identifies the supersession chain's origin.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct StatementSupersededEvent {
    #[serde(with = "crate::wire::cbor::byte_array16")]
    pub old_statement_id: WireUuid,
    #[serde(with = "crate::wire::cbor::byte_array16")]
    pub new_statement_id: WireUuid,
    #[serde(with = "crate::wire::cbor::byte_array16")]
    pub chain_root: WireUuid,
}

/// [`GraphEventPayload::StatementTombstoned`] body: a statement was soft-deleted,
/// with the operator-supplied reason.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct StatementTombstonedEvent {
    #[serde(with = "crate::wire::cbor::byte_array16")]
    pub statement_id: WireUuid,
    pub reason: String,
}

/// [`GraphEventPayload::RelationCreated`] body: a new typed relation was created
/// from `from` to `to`.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct RelationCreatedEvent {
    #[serde(with = "crate::wire::cbor::byte_array16")]
    pub relation_id: WireUuid,
    pub relation_type: String,
    #[serde(with = "crate::wire::cbor::byte_array16")]
    pub from: WireUuid,
    #[serde(with = "crate::wire::cbor::byte_array16")]
    pub to: WireUuid,
}

/// [`GraphEventPayload::RelationSuperseded`] body: `new_relation_id` replaced
/// `old_relation_id`.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct RelationSupersededEvent {
    #[serde(with = "crate::wire::cbor::byte_array16")]
    pub old_relation_id: WireUuid,
    #[serde(with = "crate::wire::cbor::byte_array16")]
    pub new_relation_id: WireUuid,
}

/// [`GraphEventPayload::RelationTombstoned`] body: a relation was soft-deleted,
/// with the operator-supplied reason.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct RelationTombstonedEvent {
    #[serde(with = "crate::wire::cbor::byte_array16")]
    pub relation_id: WireUuid,
    pub reason: String,
}

/// [`GraphEventPayload::SchemaUpdated`] body: a namespace's schema advanced from
/// `from_version` to `to_version` (via SCHEMA_UPLOAD or SCHEMA_REPLACE).
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct SchemaUpdatedEvent {
    pub namespace: String,
    pub from_version: u32,
    pub to_version: u32,
}

// ===========================================================================
// GET_CAPABILITIES.
// ===========================================================================

/// GET_CAPABILITIES (`0x0032`). Empty request — capabilities are
/// server-side state, so the client has nothing to send. Kept as a
/// struct (not a unit type) so the encoding matches every other request
/// body (a CBOR map, here empty).
#[derive(Clone, Debug, Default, PartialEq, Eq, Serialize, Deserialize)]
pub struct GetCapabilitiesRequest {
    /// Run as a tenant on a shared-pool connection: the server then filters
    /// `schema_namespaces` to the effective namespace. Absent → `0xA0`.
    #[serde(skip_serializing_if = "Option::is_none", default)]
    pub act_as: Option<ActAs>,
}

/// Capability snapshot returned by the server.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct Capabilities {
    /// True when the cross-encoder reranker is loaded on this shard.
    pub rerank: bool,
    /// True when the LLM extractor tier is enabled.
    pub llm_extractor: bool,
    /// True when the classifier (GLiNER) extractor tier is enabled.
    pub classifier_extractor: bool,
    /// True when the pattern extractor tier is enabled.
    pub pattern_extractor: bool,
    /// User schema namespaces currently active on the shard (excludes the
    /// always-on `brain` system namespace).
    pub schema_namespaces: Vec<String>,
    /// Embedding vector dimensionality the shard's embedder produces.
    pub vector_dim: u16,
}

/// GET_CAPABILITIES_RESP (`0x00B2`).
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct GetCapabilitiesResponse {
    pub capabilities: Capabilities,
}

// ===========================================================================
// EXTRACTOR_LIST.
// ===========================================================================

/// Largest `limit` one `EXTRACTOR_LIST_REQ` may ask for.
pub const EXTRACTOR_LIST_MAX_LIMIT: u32 = 1000;

/// EXTRACTOR_LIST (`0x0124`). One page of the extractors the effective scope
/// resolves, ordered by qualified name. `limit` is validated server-side to
/// `1..=EXTRACTOR_LIST_MAX_LIMIT`.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct ExtractorListRequest {
    pub limit: u32,
    /// Empty on the first page; otherwise the opaque `next_cursor`.
    pub cursor: Vec<u8>,
    /// Effective identity this listing runs as. `None` (omitted on the
    /// wire) means the op runs as the connection's own key-bound identity.
    #[serde(skip_serializing_if = "Option::is_none", default)]
    pub act_as: Option<ActAs>,
}

/// One registered extractor row in [`ExtractorListResponseFrame`].
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct ExtractorListItem {
    pub extractor_id: u32,
    pub namespace: String,
    pub name: String,
    /// `0`=pattern, `1`=classifier, `2`=llm.
    pub kind: u8,
    pub schema_version: u32,
    pub created_at_unix_nanos: u64,
}

/// EXTRACTOR_LIST_RESP (`0x01A4`). One page of extractors; a page can hold
/// fewer than `limit` rows, even none, and still carry a `next_cursor`.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct ExtractorListResponseFrame {
    pub items: Vec<ExtractorListItem>,
    /// Empty when the listing is exhausted; otherwise resume from it.
    pub next_cursor: Vec<u8>,
}

// ===========================================================================
// ENTITY_GET / ENTITY_LIST.
// ===========================================================================

/// Read-side view of an entity. Mirrors the server's `EntityView`.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct EntityView {
    #[serde(with = "crate::wire::cbor::byte_array16")]
    pub entity_id: WireUuid,
    pub entity_type_id: u32,
    /// The entity's open, coarse kind: the detection label key of the
    /// evidence that created it (`person`, `organization`, `place`, `thing`
    /// or a user label). `None` when no labelled evidence created it.
    pub kind: Option<String>,
    /// The entity's canonical name, or `None` when no readable spelling is
    /// left: the name lives on the mentions that supplied it, and every
    /// contributing subject has been erased. The row still exists, still has
    /// its type, its aliases and its edges; only the name is unrecoverable.
    pub canonical_name: Option<String>,
    /// The folded form of `canonical_name` used for name lookup. `None` for
    /// the same reason `canonical_name` is: there is no readable name to fold.
    pub normalized_name: Option<String>,
    pub aliases: Vec<String>,
    pub attributes_blob: Vec<u8>,
    pub mention_count: u32,
    /// When the entity was first mentioned. An entity row carries no time of
    /// its own; this is read from a readable mention, so it is `None` for the
    /// same reason the name is — every contributing subject was erased. Never
    /// render `None` as the epoch: the entity was not created in 1970.
    pub created_at_unix_nanos: Option<u64>,
    /// When the entity was last mentioned, read from a readable mention and
    /// `None` when none is readable.
    pub updated_at_unix_nanos: Option<u64>,
    /// `[0; 16]` when not merged; consumers treat all-zero as None.
    #[serde(with = "crate::wire::cbor::byte_array16")]
    pub merged_into: WireUuid,
    pub embedding_version: u32,
    pub flags: u32,
}

/// ENTITY_GET (`0x0131`).
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct EntityGetRequest {
    #[serde(with = "crate::wire::cbor::byte_array16")]
    pub entity_id: WireUuid,
    /// Effective identity this get runs as. `None` (omitted on the wire) means
    /// the op runs as the connection's own key-bound identity. Honored only when
    /// the connection principal holds the `ACT_AS` grant and the target
    /// namespace is in its `may_act` allowlist.
    #[serde(skip_serializing_if = "Option::is_none", default)]
    pub act_as: Option<ActAs>,
}

/// ENTITY_GET_RESP (`0x01B1`).
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct EntityGetResponse {
    pub entity: EntityView,
    /// Merge audit trail: the chain of redirect ids the GET walked through to
    /// reach `entity` (the surviving row), in order, EXCLUDING the survivor
    /// itself. Empty on a direct hit (the requested id was live). For
    /// `A → B → C`, `ENTITY_GET(A)` returns `entity = C` and
    /// `resolved_from = [A, B]`. Each id is a 16-byte CBOR byte string.
    #[serde(with = "crate::wire::cbor::vec_byte_array16")]
    pub resolved_from: Vec<WireUuid>,
    /// Live entities of the caller's `(namespace, space)` that a merge
    /// proposal pairs with `entity`, on either side: at most 8, distinct, never
    /// `entity` itself. A non-empty list invites `ENTITY_MERGE`; a merge or
    /// tombstone of either side removes the pair. Empty when no proposal names
    /// the entity. Each id is a 16-byte CBOR byte string.
    #[serde(with = "crate::wire::cbor::vec_byte_array16")]
    pub duplicate_candidates: Vec<WireUuid>,
}

/// ENTITY_LIST (`0x0137`). An empty `name_prefix` means no name filter, and
/// `mention_count_min = 0` means no lower bound. `entity_type_id = 0`
/// enumerates every type of the space. `limit = 0` is rejected rather than
/// treated as unlimited.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct EntityListRequest {
    /// The entity type id to enumerate; `0` enumerates every type of the
    /// space. Pages are keyset-ordered and the cursor is bound to the space.
    pub entity_type_id: u32,
    /// Empty = no name filter.
    pub name_prefix: String,
    /// Open kind to keep (`person`, `organization`, …); empty = every kind.
    pub kind: String,
    /// Minimum mention count; `0` = no lower bound.
    pub mention_count_min: u32,
    pub include_tombstoned: bool,
    pub include_merged: bool,
    /// Page size, validated server-side to `1..=1000`; `0` is rejected.
    pub limit: u32,
    /// Empty on first page; opaque continuation token otherwise.
    pub cursor: Vec<u8>,
    /// Effective identity this list runs as. `None` (omitted on the wire) means
    /// the op runs as the connection's own key-bound identity. Honored only when
    /// the connection principal holds the `ACT_AS` grant and the target
    /// namespace is in its `may_act` allowlist.
    #[serde(skip_serializing_if = "Option::is_none", default)]
    pub act_as: Option<ActAs>,
}

/// One entity in an ENTITY_LIST response batch.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct EntityListItem {
    pub entity: EntityView,
}

/// One streaming ENTITY_LIST_RESP frame (`0x01B7`). The last frame carries
/// `is_final = true`. Mirrors `RecallResponseFrame`'s streaming shape.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct EntityListResponseFrame {
    pub items: Vec<EntityListItem>,
    /// Empty `next_cursor` on the final frame means "exhausted"; non-empty
    /// means "more pages available, resume with this".
    pub next_cursor: Vec<u8>,
    pub cumulative_count: u32,
    pub is_final: bool,
}

// ===========================================================================
// ENTITY_RESOLVE.
// ===========================================================================

/// ENTITY_RESOLVE (`0x0136`). Resolves a candidate name to an existing entity
/// (and optionally creates one). The server currently requires
/// `entity_type_hint != 0` and resolves by exact canonical name (tier 1).
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct EntityResolveRequest {
    pub candidate_name: String,
    pub resolution_context: String,
    /// `0` = no hint; otherwise an entity type id.
    pub entity_type_hint: u32,
    pub allow_create: bool,
    /// Effective identity this resolve runs as. `None` (omitted on the wire)
    /// means the op runs as the connection's own key-bound identity. Honored
    /// only when the connection principal holds the `ACT_AS` grant and the
    /// target namespace is in its `may_act` allowlist.
    #[serde(skip_serializing_if = "Option::is_none", default)]
    pub act_as: Option<ActAs>,
}

/// Resolution outcome. Integer discriminant on the wire (`1`-based, mirroring
/// the server's `ResolutionOutcomeWire`).
#[derive(
    Clone, Copy, Debug, Eq, PartialEq, serde_repr::Serialize_repr, serde_repr::Deserialize_repr,
)]
#[repr(u8)]
pub enum ResolutionOutcomeWire {
    Resolved = 1,
    Created = 2,
    Ambiguous = 3,
    NotFound = 4,
}

/// ENTITY_RESOLVE_RESP (`0x01B6`).
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct EntityResolveResponse {
    pub outcome: ResolutionOutcomeWire,
    /// Which tier resolved (1..=5; 0 if unresolved).
    pub tier: u8,
    pub confidence: f32,
    /// Populated when `outcome == Resolved | Created` (single id);
    /// `[0; 16]` for `Ambiguous | NotFound`.
    #[serde(with = "crate::wire::cbor::byte_array16")]
    pub resolved_entity: WireUuid,
    /// Populated when `outcome == Ambiguous`; ranked by score.
    #[serde(with = "crate::wire::cbor::vec_byte_array16")]
    pub candidate_ids: Vec<WireUuid>,
    /// `[0; 16]` unless an ambiguity audit was written.
    #[serde(with = "crate::wire::cbor::byte_array16")]
    pub audit_id: WireUuid,
}

// ===========================================================================
// STATEMENT_GET / STATEMENT_LIST.
// ===========================================================================

/// Read-side projection of a statement. Absent identifiers use `[0; 16]`.
/// Absent timestamps use `None`.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct StatementView {
    #[serde(with = "crate::wire::cbor::byte_array16")]
    pub statement_id: WireUuid,
    pub kind: StatementKindWire,
    #[serde(with = "crate::wire::cbor::byte_array16")]
    pub subject: WireUuid,
    #[serde(with = "crate::wire::cbor::byte_array16")]
    pub subject_pending_audit_id: WireUuid,
    pub predicate: String,
    pub object: StatementObjectWire,
    /// The entity subject's name and kind, read in the snapshot that read
    /// the claim. For a literal subject (`flags & 4 != 0`) `name` carries the
    /// subject's words and `kind` is `None`; empty for a pending or memory
    /// subject.
    pub subject_caption: EntityCaptionWire,
    /// The entity object's name and kind, read in the snapshot that read the
    /// claim; empty for an object that is not an entity.
    pub object_caption: EntityCaptionWire,
    /// Whether the claim affirms its object (`positive`) or denies it
    /// (`negative`): a denied value is one the subject does not hold.
    pub polarity: Polarity,
    pub confidence: f32,
    pub evidence: EvidenceRefWire,
    pub extractor_id: u32,
    pub extracted_at_unix_nanos: u64,
    pub schema_version: u32,
    pub valid_from_unix_nanos: Option<u64>,
    pub valid_to_unix_nanos: Option<u64>,
    pub event_at_unix_nanos: Option<u64>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub assertion_times: Vec<CitedAssertionTime>,
    /// When an event happened as its source states it (`"T10:05"`,
    /// `"T10:05/T10:19"`, `"2026-12-21"`), whether or not it names an
    /// instant; `None` for a claim that is no event or states no time.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub event_time: Option<StatedTime>,
    pub version: u32,
    #[serde(with = "crate::wire::cbor::byte_array16")]
    pub superseded_by: WireUuid,
    #[serde(with = "crate::wire::cbor::byte_array16")]
    pub supersedes: WireUuid,
    #[serde(with = "crate::wire::cbor::byte_array16")]
    pub chain_root: WireUuid,
    pub tombstoned: bool,
    pub tombstoned_at_unix_nanos: u64,
    pub tombstone_reason: u8,
    pub flags: u32,
    /// `true` iff this statement is stateful.
    pub is_stateful: bool,
    /// The claim's stored state.
    ///
    /// `Contested` is the marker that makes a disagreement addressable: no
    /// claim in the cell is current, every contesting claim carries it, and
    /// [`StatementResolveConflictRequest`] names the survivor by the
    /// `statement_id` of one of them. A caller must not read `Unspecified` —
    /// what a peer that carries no state decodes to — as `Current`.
    ///
    /// Distinct from [`Self::flags`], which discriminates the subject's kind
    /// and carries no currency.
    #[serde(default)]
    pub state: ClaimStateWire,
}

/// STATEMENT_GET (`0x0141`).
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct StatementGetRequest {
    #[serde(with = "crate::wire::cbor::byte_array16")]
    pub statement_id: WireUuid,
    /// If `true` and the row is superseded, the server returns the current
    /// statement in the chain (with `returned_via_supersession = true`).
    pub follow_supersession: bool,
    /// Effective identity this get runs as. `None` (omitted on the wire) means
    /// the op runs as the connection's own key-bound identity. Honored only when
    /// the connection principal holds the `ACT_AS` grant and the target
    /// namespace is in its `may_act` allowlist.
    #[serde(skip_serializing_if = "Option::is_none", default)]
    pub act_as: Option<ActAs>,
}

/// STATEMENT_GET_RESP (`0x01C1`).
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct StatementGetResponse {
    pub statement: StatementView,
    /// `true` iff `follow_supersession` redirected to a later chain entry.
    pub returned_via_supersession: bool,
}

/// STATEMENT_LIST (`0x0146`). `kind == 0` means no kind filter, `min_confidence
/// = 0` means no lower bound, and either zero time bound means no bound.
/// `limit = 0` is rejected rather than treated as unlimited. Other fields are
/// selectors, filters, or toggles according to their individual values.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct StatementListRequest {
    #[serde(with = "crate::wire::cbor::byte_array16")]
    pub subject: WireUuid,
    pub predicate: String,
    /// `0` = no kind filter; otherwise `1 = Fact / 2 = Preference / 3 = Event`.
    pub kind: u8,
    /// Minimum confidence; `0` = no lower bound.
    pub min_confidence: f32,
    /// `0` = no lower bound.
    pub time_range_start_unix_nanos: u64,
    /// `0` = no upper bound.
    pub time_range_end_unix_nanos: u64,
    pub only_current: bool,
    pub include_tombstoned: bool,
    /// Page size; `0` is rejected rather than treated as unlimited.
    pub limit: u32,
    pub cursor: Vec<u8>,
    /// Effective identity this list runs as. `None` (omitted on the wire) means
    /// the op runs as the connection's own key-bound identity. Honored only when
    /// the connection principal holds the `ACT_AS` grant and the target
    /// namespace is in its `may_act` allowlist.
    #[serde(skip_serializing_if = "Option::is_none", default)]
    pub act_as: Option<ActAs>,
}

/// One streaming STATEMENT_LIST_RESP frame (`0x01C6`).
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct StatementListResponseFrame {
    pub items: Vec<StatementView>,
    pub next_cursor: Vec<u8>,
    pub cumulative_count: u32,
    pub is_final: bool,
}

// ===========================================================================
// RELATION_LIST_FROM / RELATION_LIST_TO.
// ===========================================================================

/// Upper bound on the sources one relation read lists; `evidence.count` still
/// counts every memory behind the relation.
pub const MAX_RELATION_EVIDENCE_SOURCES: usize = 32;

/// What every relation read names a relation by: list rows, RELATION_GET,
/// traversal steps and graph exports carry the same identity, direction rule
/// and evidence.
#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct RelationIdentity {
    #[serde(with = "crate::wire::cbor::byte_array16")]
    pub relation_id: WireUuid,
    /// Canonical relation type, qualified by its schema namespace.
    pub relation_type: String,
    /// The predicate surface, sense, target role and canonical predicate of
    /// a `brain:related_to` edge.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub open_label: Option<OpenRelationLabel>,
    /// Whether the relation reads the same from either endpoint. A symmetric
    /// relation is listed from both endpoints and traversed in either
    /// direction; a directed one only from `from` to `to`.
    pub symmetric: bool,
    pub evidence: RelationEvidence,
}

/// The memories and assertions behind a relation.
#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct RelationEvidence {
    /// Every distinct memory evidencing the relation.
    pub count: u32,
    /// The first [`MAX_RELATION_EVIDENCE_SOURCES`] sources in evidence order:
    /// each assertion that projected the relation, or the memory alone when
    /// no assertion did.
    pub sources: Vec<RelationSource>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub assertion_times: Vec<CitedAssertionTime>,
}

/// One memory, and the assertion of it when one projected the relation.
#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct RelationSource {
    pub memory_id: WireMemoryId,
    #[serde(
        default,
        skip_serializing_if = "Option::is_none",
        deserialize_with = "present_qualifier"
    )]
    pub assertion_id: Option<AssertionId>,
}

#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct OpenRelationLabel {
    pub text: String,
    pub definition: String,
    /// The part the target entity plays in the assertion that projects the
    /// edge; `None` on an authored edge, whose target is the surface's object.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub role: Option<RelationRole>,
    /// The source endpoint’s role when the edge projects an assertion.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub source_role: Option<RelationRole>,
    /// The canonical predicate id the edge states; two projected edges between
    /// the same endpoints stating the same predicate in the same role are one
    /// relation. `None` on an authored edge.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub predicate: Option<u32>,
}

/// The participant slot an edge's target fills and, when one names it, the
/// role's name. A `qualifier` role always carries its name.
#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct RelationRole {
    pub slot: GenericRelationSlot,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub name: Option<String>,
}

/// The structural slot of an edge's target in the assertion that projects it.
#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
#[repr(u8)]
pub enum GenericRelationSlot {
    Object = 0,
    Recipient = 1,
    Participant = 2,
    Destination = 3,
    Location = 4,
    Origin = 5,
    /// A labelled qualifier; its role name labels it.
    Qualifier = 6,
    Subject = 7,
    Content = 8,
    About = 9,
    Time = 10,
    Reason = 11,
    Manner = 12,
    Condition = 13,
    Quantity = 14,
}

/// An entity edge: its identity, qualification, endpoints in the direction
/// the fact reads, validity and history. Optional supersession and validity
/// fields use zero sentinels.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct RelationView {
    pub identity: RelationIdentity,
    #[serde(with = "crate::wire::cbor::byte_array16")]
    pub chain_root: WireUuid,
    pub polarity: Polarity,
    pub modality: Modality,
    pub recurrence: Recurrence,
    #[serde(with = "crate::wire::cbor::byte_array16")]
    pub from_entity: WireUuid,
    #[serde(with = "crate::wire::cbor::byte_array16")]
    pub to_entity: WireUuid,
    /// `from_entity`'s name and kind, read in the snapshot that read the edge.
    pub from_caption: EntityCaptionWire,
    /// `to_entity`'s name and kind, read in the snapshot that read the edge.
    pub to_caption: EntityCaptionWire,
    pub properties_blob: Vec<u8>,
    pub extractor_id: u32,
    pub extracted_at_unix_nanos: u64,
    pub confidence: f32,
    pub valid_from_unix_nanos: u64,
    pub valid_to_unix_nanos: u64,
    pub version: u32,
    #[serde(with = "crate::wire::cbor::byte_array16")]
    pub superseded_by: WireUuid,
    #[serde(with = "crate::wire::cbor::byte_array16")]
    pub supersedes: WireUuid,
    pub tombstoned: bool,
    pub tombstoned_at_unix_nanos: u64,
}

/// An entity endpoint's readable name and open kind, as the read that
/// returned the row naming the entity saw them. Mirrors the server's
/// `EntityCaptionWire`.
///
/// `name` is the entity's canonical name; `None` when no readable mention
/// names it or the entity row is gone. `kind` is its open kind (`person`,
/// `organization`, `place`, `thing` or a user detection label); `None` when
/// no labelled evidence created it.
#[derive(Clone, Debug, Default, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct EntityCaptionWire {
    pub name: Option<String>,
    pub kind: Option<String>,
}

/// RELATION_LIST_FROM (`0x0154`). `relation_type_filter == ""` → any type;
/// `label_filter == ""` → any open label; `validity` keeps the edges whose
/// validity window passes it.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct RelationListFromRequest {
    #[serde(with = "crate::wire::cbor::byte_array16")]
    pub from_entity: WireUuid,
    pub relation_type_filter: String,
    pub label_filter: String,
    pub validity: ValidityFilterWire,
    pub include_superseded: bool,
    pub include_tombstoned: bool,
    pub limit: u32,
    pub cursor: Vec<u8>,
    /// Effective identity this list runs as. `None` (omitted on the wire) means
    /// the op runs as the connection's own key-bound identity.
    #[serde(skip_serializing_if = "Option::is_none", default)]
    pub act_as: Option<ActAs>,
}

/// One streaming RELATION_LIST_FROM_RESP frame (`0x01D4`).
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct RelationListFromResponseFrame {
    pub items: Vec<RelationView>,
    pub next_cursor: Vec<u8>,
    pub cumulative_count: u32,
    pub is_final: bool,
}

/// RELATION_LIST_TO (`0x0155`). Identical shape to LIST_FROM but filters on
/// `to_entity`.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct RelationListToRequest {
    #[serde(with = "crate::wire::cbor::byte_array16")]
    pub to_entity: WireUuid,
    pub relation_type_filter: String,
    pub label_filter: String,
    pub validity: ValidityFilterWire,
    pub include_superseded: bool,
    pub include_tombstoned: bool,
    pub limit: u32,
    pub cursor: Vec<u8>,
    /// Effective identity this list runs as. `None` (omitted on the wire) means
    /// the op runs as the connection's own key-bound identity.
    #[serde(skip_serializing_if = "Option::is_none", default)]
    pub act_as: Option<ActAs>,
}

/// One streaming RELATION_LIST_TO_RESP frame (`0x01D5`).
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct RelationListToResponseFrame {
    pub items: Vec<RelationView>,
    pub next_cursor: Vec<u8>,
    pub cumulative_count: u32,
    pub is_final: bool,
}

// ===========================================================================
// SCHEMA_GET / SCHEMA_LIST / SCHEMA_VALIDATE.
// ===========================================================================

/// SCHEMA_GET (`0x0121`). `version == 0` → active version.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct SchemaGetRequest {
    pub namespace: String,
    pub version: u32,
    /// Run as a tenant on a shared-pool connection (see [`ActAs`]).
    #[serde(skip_serializing_if = "Option::is_none", default)]
    pub act_as: Option<ActAs>,
}

/// SCHEMA_GET_RESP (`0x01A1`).
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct SchemaGetResponse {
    pub namespace: String,
    pub schema_version: u32,
    /// The merged schema for this version, rendered back to DSL from the
    /// stored AST so the output is re-uploadable, falling back to the stored
    /// upload text when the AST cannot be rendered.
    ///
    /// The only carrier of the schema in this response.
    pub schema_document: String,
    pub uploaded_at_unix_nanos: u64,
}

/// SCHEMA_LIST (`0x0122`). `limit == 0` → unlimited (server-capped).
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct SchemaListRequest {
    pub namespace: String,
    pub limit: u32,
    pub cursor: Vec<u8>,
    /// Run as a tenant on a shared-pool connection (see [`ActAs`]).
    #[serde(skip_serializing_if = "Option::is_none", default)]
    pub act_as: Option<ActAs>,
}

/// One entry in a SCHEMA_LIST response.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct SchemaListItemWire {
    pub schema_version: u32,
    pub uploaded_at_unix_nanos: u64,
    pub has_source_text: bool,
}

/// One streaming SCHEMA_LIST_RESP frame (`0x01A2`). Items are newest first.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct SchemaListResponseFrame {
    pub namespace: String,
    pub items: Vec<SchemaListItemWire>,
    pub total: u32,
    pub next_cursor: Vec<u8>,
    pub is_final: bool,
}

/// SCHEMA_VALIDATE (`0x0123`). Dry-run; never touches storage.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct SchemaValidateRequest {
    pub schema_document: String,
    /// Run as a tenant on a shared-pool connection (see [`ActAs`]).
    #[serde(skip_serializing_if = "Option::is_none", default)]
    pub act_as: Option<ActAs>,
    /// Explicit validation scope. Omission lets Brain resolve the scope.
    #[serde(skip_serializing_if = "Option::is_none", default)]
    pub scope: Option<SchemaScope>,
}

/// SCHEMA_VALIDATE_RESP (`0x01A3`).
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct SchemaValidateResponse {
    /// Namespace parsed from the document; `""` if parse failed before
    /// reaching `namespace`.
    pub namespace: String,
    /// `current_active + 1` if validation passed; `0` otherwise.
    pub would_be_version: u32,
    pub validation_errors: Vec<SchemaValidationErrorWire>,
}

// ---------------------------------------------------------------------------
// Keepalive (PING / PONG / SERVER_PING / CLIENT_PONG).
//
// Field names are the CBOR map keys on the wire, so they must match the
// server's `brain-protocol` definitions byte-for-byte.
// ---------------------------------------------------------------------------

/// BYE (`0x001F`) — end the session cleanly.
///
/// A goodbye is a CBOR map, **not** an empty payload: zero bytes does not
/// decode as a `ByeRequest`. The server tolerates zero bytes rather than
/// rejecting, and the corpus `req_bye` vector pins the correct form.
#[derive(Clone, Debug, Default, PartialEq, Eq, Serialize, Deserialize)]
pub struct ByeRequest {
    /// Serialized unconditionally, as `null` when absent — the server declares
    /// this field with no serde attributes, and every other `Option` in this
    /// SDK mirrors the server's declaration exactly so the manifest comparison
    /// stays free of exceptions. A reason-less goodbye is therefore
    /// `{"reason": null}`, not an empty map; the server accepts either, since
    /// serde visits `none` for a missing `Option` field.
    pub reason: Option<String>,
}

/// PING (`0x0010`, client→server) — RTT probe.
#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize, Deserialize)]
pub struct PingRequest {
    pub client_timestamp_unix_nanos: u64,
}

/// PONG (`0x0090`, server→client) — reply to PING, echoes the client's
/// timestamp and adds the server's so the client can measure RTT.
#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize, Deserialize)]
pub struct PongResponse {
    pub client_timestamp_unix_nanos: u64,
    pub server_timestamp_unix_nanos: u64,
}

/// SERVER_PING (`0x0091`, server→client) — the server's idle-timer
/// heartbeat. The client MUST answer with `CLIENT_PONG` or the server
/// closes the connection after its ping timeout.
#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize, Deserialize)]
pub struct ServerPingResponse {
    pub server_timestamp_unix_nanos: u64,
}

/// CLIENT_PONG (`0x0011`, client→server) — reply to `SERVER_PING`,
/// echoing the server's timestamp plus the client's own.
#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize, Deserialize)]
pub struct ClientPongRequest {
    pub server_timestamp_unix_nanos: u64,
    pub client_timestamp_unix_nanos: u64,
}

// ---------------------------------------------------------------------------
// Relation lifecycle + traversal — fetch one (get), revise (supersede), retire
// (tombstone), or walk the graph from an entity (traverse).
// ---------------------------------------------------------------------------

/// RELATION_GET (`0x0151`). `follow_supersession` returns the current head of a
/// superseded relation's chain rather than the (retired) id asked for.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct RelationGetRequest {
    #[serde(with = "crate::wire::cbor::byte_array16")]
    pub relation_id: WireUuid,
    pub follow_supersession: bool,
    /// Effective identity this get runs as. `None` (omitted on the wire) means
    /// the op runs as the connection's own key-bound identity.
    #[serde(skip_serializing_if = "Option::is_none", default)]
    pub act_as: Option<ActAs>,
}

/// RELATION_GET_RESP (`0x01D1`). `returned_via_supersession` flags that the
/// view is the chain head, not the exact id requested.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct RelationGetResponse {
    pub relation: RelationView,
    pub returned_via_supersession: bool,
}

/// RELATION_SUPERSEDE (`0x0152`). Revise a relation, keeping both on one chain.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct RelationSupersedeRequest {
    #[serde(with = "crate::wire::cbor::byte_array16")]
    pub old_relation_id: WireUuid,
    pub new_relation: RelationCreateRequest,
    /// Effective identity this supersede runs as. `None` (omitted on the
    /// wire) means the op runs as the connection's own key-bound identity.
    ///
    /// The server reads the selector off this outer request, not off
    /// `new_relation` — setting it there has no effect.
    #[serde(skip_serializing_if = "Option::is_none", default)]
    pub act_as: Option<ActAs>,
}

/// RELATION_SUPERSEDE_RESP (`0x01D2`). New id + monotonic version.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct RelationSupersedeResponse {
    #[serde(with = "crate::wire::cbor::byte_array16")]
    pub new_relation_id: WireUuid,
    pub version: u32,
}

/// RELATION_TOMBSTONE (`0x0153`). Soft-retire a relation with a reason.
///
/// `reason` is the same closed audit set `STATEMENT_TOMBSTONE` takes —
/// `1=SourceMemoryForgotten / 2=UserRequest / 3=SchemaInvalidation /
/// 4=ExtractorRetraction` — and `reason_message` is the free-text note.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct RelationTombstoneRequest {
    #[serde(with = "crate::wire::cbor::byte_array16")]
    pub relation_id: WireUuid,
    pub reason: u8,
    pub reason_message: String,
    /// Effective identity this tombstone runs as. `None` (omitted on the
    /// wire) means the op runs as the connection's own key-bound identity.
    #[serde(skip_serializing_if = "Option::is_none", default)]
    pub act_as: Option<ActAs>,
}

/// RELATION_TOMBSTONE_RESP (`0x01D3`).
#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct RelationTombstoneResponse {
    pub tombstoned_at_unix_nanos: u64,
}

/// The validity windows a relation or graph read admits. A fact with no
/// recorded validity passes every filter.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case", deny_unknown_fields)]
pub enum ValidityFilterWire {
    /// Every window.
    #[default]
    Any,
    /// Windows that hold at this instant.
    AsOf { at_unix_nanos: u64 },
    /// Windows overlapping `[from, to)`; at least one bound, `from < to`.
    Window {
        #[serde(default, skip_serializing_if = "Option::is_none")]
        from_unix_nanos: Option<u64>,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        to_unix_nanos: Option<u64>,
    },
}

/// How a traversal step walked its edge.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum StepDirectionWire {
    /// From the edge's stored source to its stored target.
    Forward,
    /// From the edge's stored target back to its stored source.
    Reverse,
}

/// One hop in a traversal path, in walk order: `from` is the entity the walk
/// left, `to` the entity it reached, `direction` how it walked the edge.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct TraversalStepWire {
    pub identity: RelationIdentity,
    #[serde(with = "crate::wire::cbor::byte_array16")]
    pub from: WireUuid,
    #[serde(with = "crate::wire::cbor::byte_array16")]
    pub to: WireUuid,
    pub direction: StepDirectionWire,
    pub polarity: Polarity,
    pub modality: Modality,
    pub recurrence: Recurrence,
    pub depth: u32,
}

/// One path the traversal found, as an ordered list of steps.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct TraversalPathWire {
    pub steps: Vec<TraversalStepWire>,
}

/// RELATION_TRAVERSE (`0x0156`). Multi-hop walk of the relation graph from
/// `start_entity`. `direction` is outgoing/incoming/both; `max_nodes` caps the
/// entities reached; `relation_types`, `labels` and `validity` select edges.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct RelationTraverseRequest {
    #[serde(with = "crate::wire::cbor::byte_array16")]
    pub start_entity: WireUuid,
    pub relation_types: Vec<String>,
    pub labels: Vec<String>,
    pub direction: u8,
    pub max_depth: u32,
    pub max_nodes: u32,
    pub validity: ValidityFilterWire,
    pub include_superseded: bool,
    /// Follow every relation whatever its polarity and modality. Without it
    /// the walk follows affirmed actual or habitual relations, and affirmed
    /// planned or scheduled ones whose stated start has come by the `as_of`
    /// instant, else by the time of the read.
    pub include_qualified: bool,
    /// Effective identity this traversal runs as. `None` (omitted on the wire)
    /// means the op runs as the connection's own key-bound identity. Honored
    /// only when the connection principal holds the `ACT_AS` grant and the
    /// target namespace is in its `may_act` allowlist.
    #[serde(skip_serializing_if = "Option::is_none", default)]
    pub act_as: Option<ActAs>,
}

/// One entity a traversal reached, or its start.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct TraversalNodeWire {
    #[serde(with = "crate::wire::cbor::byte_array16")]
    pub entity_id: WireUuid,
    pub name: Option<String>,
    pub kind: Option<String>,
}

/// RELATION_TRAVERSE_RESP (`0x01D6`). `truncated` is true when `max_nodes`
/// or an expansion's row cap cut the walk; `total_paths` equals
/// `paths.len()` and is a lower bound when truncated.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct RelationTraverseResponseFrame {
    pub paths: Vec<TraversalPathWire>,
    pub nodes: Vec<TraversalNodeWire>,
    pub total_paths: u32,
    pub truncated: bool,
    pub is_final: bool,
}

// ---------------------------------------------------------------------------
// Query introspection debug surface — the plan (explain) and execution trace.
// ---------------------------------------------------------------------------

/// QUERY_EXPLAIN (`0x0161`). Ask for the plan of a query without running it.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct QueryExplainRequest {
    pub query: QueryRequest,
    /// Effective identity this explain runs as. `None` (omitted on the
    /// wire) means the op runs as the connection's own key-bound identity.
    #[serde(skip_serializing_if = "Option::is_none", default)]
    pub act_as: Option<ActAs>,
}

/// QUERY_EXPLAIN_RESP (`0x01E1`). The plan plus an estimated cost.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct QueryExplainResponse {
    pub plan_text: String,
    pub estimated_cost_ms: f32,
}

/// QUERY_TRACE (`0x0162`). Run a query and return its per-stage execution trace.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct QueryTraceRequest {
    pub query: QueryRequest,
    /// Effective identity this trace runs as. `None` (omitted on the
    /// wire) means the op runs as the connection's own key-bound identity.
    #[serde(skip_serializing_if = "Option::is_none", default)]
    pub act_as: Option<ActAs>,
}

/// QUERY_TRACE_RESP (`0x01E2`). The trace plus total latency.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct QueryTraceResponse {
    pub trace_text: String,
    pub total_latency_ms: f64,
}

#[cfg(test)]
mod error_code_tests {
    use super::*;
    use crate::wire::cbor::{from_cbor_bytes, to_cbor_bytes};

    #[test]
    fn rejects_foreign_error_discriminants() {
        assert!(from_cbor_bytes::<ErrorCodeWire>(&to_cbor_bytes(&0xfffe_u16)).is_err());
        assert!(from_cbor_bytes::<ErrorCategoryWire>(&to_cbor_bytes(&42_u8)).is_err());
    }
}

// ---------------------------------------------------------------------------
// Tenant LLM provider credentials (0x0076-0x0079)
// ---------------------------------------------------------------------------

/// How a registered credential fared against its provider.
///
/// Every variant is a *successful* verification: a key the provider rejects is
/// an answer, not an error. A namespace with no credential is refused with
/// [`ErrorCodeWire::LlmCredentialMissing`] instead of an outcome.
#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum VerifyOutcome {
    /// The provider accepted the models request or the fallback completion.
    Ok,
    /// The provider rejected the key. Register a new one.
    Unauthorized,
    /// The provider endpoint or the registered model was not found.
    NotFound,
    /// The provider could not be reached. Says nothing about the key.
    Unreachable,
    /// The provider destination or a redirect was refused by egress policy.
    RefusedByPolicy,
    /// The TLS connection to the provider failed.
    TlsError,
    /// The check did not finish within its deadline.
    Timeout,
    /// The provider rate limited the check.
    RateLimited,
}

impl VerifyOutcome {
    /// Every variant paired with the string the server emits.
    ///
    const WIRE: &'static [(VerifyOutcome, &'static str)] = &[
        (VerifyOutcome::Ok, "ok"),
        (VerifyOutcome::Unauthorized, "unauthorized"),
        (VerifyOutcome::NotFound, "not_found"),
        (VerifyOutcome::Unreachable, "unreachable"),
        (VerifyOutcome::RefusedByPolicy, "refused_by_policy"),
        (VerifyOutcome::TlsError, "tls_error"),
        (VerifyOutcome::Timeout, "timeout"),
        (VerifyOutcome::RateLimited, "rate_limited"),
    ];

    /// The wire string for this outcome.
    #[must_use]
    pub fn as_wire(self) -> &'static str {
        Self::WIRE
            .iter()
            .find(|(v, _)| *v == self)
            .map_or("unreachable", |(_, s)| *s)
    }

    /// Parse a wire string, or `None` for one this build does not know.
    #[must_use]
    pub fn from_wire(s: &str) -> Option<Self> {
        Self::WIRE.iter().find(|(_, w)| *w == s).map(|(v, _)| *v)
    }
}

/// What a read reports about an installed credential.
///
/// The `fingerprint` is a display suffix made from the provider key's last four
/// characters, not a hash or opaque identifier. It is therefore a small amount
/// of key material and must be treated as sensitive in logs and dashboards.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct LlmCredentialView {
    /// The wire dialect: `"openai"` or `"anthropic"`.
    pub kind: String,
    /// The tenant's own label for this credential, shown back to them.
    pub provider: String,
    /// The endpoint requests are sent to.
    pub base_url: String,
    /// The model extraction runs on.
    pub model: String,
    /// The key's last four characters with a leading `…` (for example, `…4f2a`).
    /// This is a small, sensitive piece of key material, not an opaque ID.
    pub fingerprint: String,
    pub created_at_unix_nanos: u64,
    /// Always `false`: a credential belongs to a namespace and there is no
    /// narrower scope for a read to resolve from.
    pub inherited: bool,
}

/// LLM_CREDENTIAL_PUT (`0x0076`). Registers or replaces the authenticated
/// namespace's key, or updates the model of the installed credential.
///
/// The only wire shape that carries a plaintext provider key. The server
/// refuses it unless the connection is TLS, mTLS or loopback, seals it on
/// arrival bound to the namespace and provider, and never returns it.
///
/// Omitting `api_key` changes only the model: `kind`, `provider` and
/// `base_url` must then match the installed credential after URL
/// normalisation, and the stored key, fingerprint and creation time are kept.
/// A keyless request with no installed credential, or naming a different
/// dialect, label or URL, is refused with
/// [`ErrorCodeWire::LlmCredentialBaseUrlKeyRequired`].
#[derive(Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct LlmCredentialPutRequest {
    /// The wire dialect this endpoint speaks: `"openai"` or `"anthropic"`.
    /// It decides how the request is framed and how the key is presented,
    /// and nothing else.
    pub kind: String,
    /// The tenant's own label for this credential, free text, shown back to
    /// them.
    pub provider: String,
    /// Everything a request path is appended to, e.g.
    /// `https://acme-eu.openai.azure.example/openai/v1`. A model-only update
    /// must name the installed endpoint.
    pub base_url: String,
    /// Model this key should serve.
    pub model: String,
    /// The provider key. Omit to change only the model of the matching
    /// installed credential. A supplied key is sealed on arrival and never
    /// returned.
    #[serde(skip_serializing_if = "Option::is_none", default)]
    pub api_key: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none", default)]
    pub act_as: Option<ActAs>,
}

/// Redacting `Debug`, written by hand rather than derived.
///
/// A derived `Debug` on this type is one log line away from putting a live
/// provider key in a file, and request logging is exactly the kind of thing
/// added later by someone who has not read this file.
impl core::fmt::Debug for LlmCredentialPutRequest {
    fn fmt(&self, f: &mut core::fmt::Formatter<'_>) -> core::fmt::Result {
        f.debug_struct("LlmCredentialPutRequest")
            .field("kind", &self.kind)
            .field("provider", &self.provider)
            .field("base_url", &self.base_url)
            .field("model", &self.model)
            .field("api_key", &self.api_key.as_ref().map(|_| "[redacted]"))
            .finish_non_exhaustive()
    }
}

/// LLM_CREDENTIAL_PUT_RESP (`0x00F6`).
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct LlmCredentialPutResponse {
    /// The wire dialect used by the credential.
    pub kind: String,
    /// The tenant's own label for this credential.
    pub provider: String,
    /// The endpoint requests are sent to.
    pub base_url: String,
    pub model: String,
    /// The provider key's last four characters with a leading `…`; this is
    /// sensitive key material rather than an opaque identifier.
    pub fingerprint: String,
    pub created_at_unix_nanos: u64,
    /// `true` when an installed credential was rotated or its model updated,
    /// so a caller can tell a first registration from a change.
    pub replaced: bool,
}

/// LLM_CREDENTIAL_GET (`0x0077`).
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct LlmCredentialGetRequest {
    #[serde(skip_serializing_if = "Option::is_none", default)]
    pub act_as: Option<ActAs>,
}

/// LLM_CREDENTIAL_GET_RESP (`0x00F7`).
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct LlmCredentialGetResponse {
    /// `None` until the namespace registers one — the state every namespace
    /// starts in.
    pub credential: Option<LlmCredentialView>,
}

/// LLM_CREDENTIAL_DELETE (`0x0078`). Removes the authenticated namespace's key.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct LlmCredentialDeleteRequest {
    #[serde(skip_serializing_if = "Option::is_none", default)]
    pub act_as: Option<ActAs>,
}

/// LLM_CREDENTIAL_DELETE_RESP (`0x00F8`).
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct LlmCredentialDeleteResponse {
    /// `false` when the namespace had no key installed. Reported rather than
    /// always succeeding, because a caller revoking during an incident needs
    /// to tell "revoked" from "there was nothing there".
    pub existed: bool,
}

/// LLM_CREDENTIAL_VERIFY (`0x0079`). Exercises the registered key against its
/// provider's models endpoint, with a minimal completion as fallback. Refused
/// with [`ErrorCodeWire::LlmCredentialMissing`] when nothing is registered.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct LlmCredentialVerifyRequest {
    #[serde(skip_serializing_if = "Option::is_none", default)]
    pub act_as: Option<ActAs>,
}

/// LLM_CREDENTIAL_VERIFY_RESP (`0x00F9`).
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct LlmCredentialVerifyResponse {
    pub outcome: VerifyOutcome,
    /// The installed provider and model used for this check.
    pub provider: String,
    pub model: String,
    /// Brain's description of the failure, drawn from a fixed set. Never the
    /// provider's words and never key material.
    #[serde(skip_serializing_if = "Option::is_none", default)]
    pub detail: Option<String>,
}

// ---------------------------------------------------------------------------
// Tenant embedding credentials (0x007A-0x007C)
//
// A second, separate key from the LLM one. Every write Brain accepts and every
// semantic read it serves costs one embedding call, so under bring-your-own-key
// the embedding spend is the one that scales with traffic.
//
// **A tenant brings a key, never a model.** Nothing in this family carries a
// model or a dimension: [`EmbedCredentialPutRequest::provider`] names an entry
// in the operator's embedding-provider registry, and that entry fixes the
// endpoint, the model, the width and the vector space. A shard's HNSW indexes
// hold vectors from exactly one model and are shared by every tenant on that
// shard, so two tenants embedding with different models would build index edges
// out of cross-model distances — repairable only by a rebuild. Registration is
// therefore refused unless the named provider's vector space is the one this
// shard is bound to, and refused again when that space could not be measured
// at all rather than assumed.
// ---------------------------------------------------------------------------

/// What a read reports about an installed embedding credential.
///
/// Carries no key material: a plaintext key goes in exactly once, on
/// [`EmbedCredentialPutRequest`], and nothing that comes back out can
/// reconstruct it. The `fingerprint` is a display-safe tail — enough to tell
/// which key is installed, too little to narrow a search for the rest.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct EmbedCredentialView {
    /// The embedding-provider registry entry this key authenticates against.
    pub provider: String,
    /// The embedding model that entry fixes. Reported so a tenant can see
    /// what their key pays for; never chosen by the tenant.
    pub model: String,
    /// The vector space the provider produces, which is the one this shard's
    /// index is bound to. Reported because it is the thing a tenant's key may
    /// not change.
    pub vector_space: String,
    /// The key's last four characters with a leading `…` (for example,
    /// `…4f2a`).
    pub fingerprint: String,
    pub created_at_unix_nanos: u64,
    /// `true` when the answer came from the namespace base rather than the
    /// caller's own space, so a caller can tell an owned credential from an
    /// inherited one before deciding whether removing it affects other spaces.
    pub inherited: bool,
}

/// EMBED_CREDENTIAL_PUT (`0x007A`). Registers or replaces the authenticated
/// namespace's embedding key. The namespace is the one the API key is bound
/// to, never anything in the body, so a key can only register its own
/// tenant's credential.
///
/// Refused with [`ErrorCodeWire::PermissionDenied`] unless the connection is
/// TLS, mTLS or loopback — the seal protects the key at rest, and refusing
/// protects it in flight. Refused with [`ErrorCodeWire::InvalidArgument`] for
/// an unknown provider name (the message lists what the operator configured),
/// for an `api_key` under eight characters or carrying leading or trailing
/// whitespace, for a key the provider rejected, and for an endpoint whose
/// measured vector space is not this shard's or could not be measured at all.
/// A deployment with no credential store, no provider registry or no probe
/// wired answers `InvalidArgument` as well.
///
/// The key is sealed on arrival, bound to the namespace, the provider and the
/// embedding purpose; the plaintext is not retained.
#[derive(Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct EmbedCredentialPutRequest {
    /// The name of an entry in the operator's embedding-provider registry.
    /// That entry fixes the endpoint, the model, the width and the vector
    /// space; this request chooses none of them.
    pub provider: String,
    /// The provider key. Sealed on arrival and never returned.
    pub api_key: String,
    /// Effective identity this registration runs as. `None` (omitted on the
    /// wire) means the op runs as the connection's own key-bound identity.
    #[serde(skip_serializing_if = "Option::is_none", default)]
    pub act_as: Option<ActAs>,
}

/// Redacting `Debug`, written by hand rather than derived.
///
/// A derived `Debug` on this type is one log line away from putting a live
/// provider key in a file, and request logging is exactly the kind of thing
/// added later by someone who has not read this file.
impl core::fmt::Debug for EmbedCredentialPutRequest {
    fn fmt(&self, f: &mut core::fmt::Formatter<'_>) -> core::fmt::Result {
        f.debug_struct("EmbedCredentialPutRequest")
            .field("provider", &self.provider)
            .field("api_key", &"[redacted]")
            .finish_non_exhaustive()
    }
}

/// EMBED_CREDENTIAL_PUT_RESP (`0x00FA`).
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct EmbedCredentialPutResponse {
    pub provider: String,
    /// The model the registry entry fixes, so a tenant sees what their key
    /// will be billed for.
    pub model: String,
    /// The vector space the key was accepted against.
    pub vector_space: String,
    /// The key's last four characters with a leading `…`.
    pub fingerprint: String,
    pub created_at_unix_nanos: u64,
    /// `true` when this displaced an embedding key already registered for this
    /// namespace, so a caller can tell a first registration from a rotation.
    pub replaced: bool,
    /// How the key fared against the provider at registration. Always
    /// [`EmbedCredentialProbeOutcome::Ok`]: registration measures the provider's vector
    /// space with the key, and a provider that could not be reached measures
    /// nothing, so the request is refused before a response exists. A tenant
    /// holding this response holds a key the provider has proven.
    pub probe: EmbedCredentialProbeOutcome,
}

/// How an embedding credential fared during registration.
#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum EmbedCredentialProbeOutcome {
    Ok,
    NoCredential,
    Unauthorized,
    ModelUnavailable,
    Unreachable,
}

/// EMBED_CREDENTIAL_GET (`0x007B`). Reports the embedding credential the
/// authenticated namespace resolves, narrowest scope first.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct EmbedCredentialGetRequest {
    /// Effective identity this read runs as. `None` (omitted on the wire)
    /// means the op runs as the connection's own key-bound identity.
    #[serde(skip_serializing_if = "Option::is_none", default)]
    pub act_as: Option<ActAs>,
}

/// EMBED_CREDENTIAL_GET_RESP (`0x00FB`).
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct EmbedCredentialGetResponse {
    /// `None` when the namespace has registered no embedding key. Whether
    /// writes still land in that state is the operator's no-credential policy,
    /// not a property of this response.
    pub credential: Option<EmbedCredentialView>,
}

/// EMBED_CREDENTIAL_DELETE (`0x007C`). Revokes the authenticated namespace's
/// embedding key.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct EmbedCredentialDeleteRequest {
    /// Effective identity this revocation runs as. `None` (omitted on the
    /// wire) means the op runs as the connection's own key-bound identity.
    #[serde(skip_serializing_if = "Option::is_none", default)]
    pub act_as: Option<ActAs>,
}

/// EMBED_CREDENTIAL_DELETE_RESP (`0x00FC`).
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct EmbedCredentialDeleteResponse {
    /// `false` when the namespace had no embedding key installed. Reported
    /// rather than always succeeding, because a caller revoking during an
    /// incident needs to tell "revoked" from "there was nothing there".
    pub existed: bool,
}

/// Largest `limit` one `ENTITY_TYPE_LIST_REQ` may ask for.
pub const ENTITY_TYPE_LIST_MAX_LIMIT: u32 = 1000;

/// ENTITY_TYPE_LIST (`0x0139`). One page of the entity types the caller can
/// use, each with the numeric id every other entity op takes, ordered by
/// type name. `limit` is validated server-side to
/// `1..=ENTITY_TYPE_LIST_MAX_LIMIT`.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct EntityTypeListRequest {
    pub limit: u32,
    /// Empty on the first page; otherwise the opaque `next_cursor`.
    pub cursor: Vec<u8>,
    /// Effective identity this listing runs as. `None` (omitted on the
    /// wire) means the op runs as the connection's own key-bound identity.
    #[serde(skip_serializing_if = "Option::is_none", default)]
    pub act_as: Option<ActAs>,
}

/// One entity type in [`EntityTypeListResponseFrame`].
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct EntityTypeListItem {
    /// What every other entity op means by `entity_type_id`.
    pub entity_type_id: u32,
    /// `<namespace>:<Name>` — `brain:Person` for a built-in, the caller's
    /// own namespace for a type they declared or the extractor coined.
    pub type_qname: String,
    /// False when the type was coined from a write rather than declared in
    /// a schema document.
    pub declared: bool,
    pub created_at_unix_nanos: u64,
}

/// ENTITY_TYPE_LIST_RESP (`0x01B9`). One page of entity types as the
/// caller's scope resolves them; a page can hold fewer than `limit` rows,
/// even none, and still carry a `next_cursor`.
#[derive(Clone, Debug, Default, PartialEq, Eq, Serialize, Deserialize)]
pub struct EntityTypeListResponseFrame {
    pub items: Vec<EntityTypeListItem>,
    /// Empty when the listing is exhausted; otherwise resume from it.
    pub next_cursor: Vec<u8>,
}

#[cfg(test)]
mod credential_redaction_tests {
    use super::{AuthCredentials, MtlsClaim};

    #[test]
    fn debug_hides_the_auth_token() {
        let token = b"live-token-DO-NOT-LOG".to_vec();
        let leaked = format!("{token:?}");
        let shown = format!("{:?}", AuthCredentials::Token(token));
        assert!(!shown.contains(&leaked), "{shown}");
        assert!(shown.contains("Token"), "{shown}");
        assert!(shown.contains("[redacted]"), "{shown}");
    }

    #[test]
    fn debug_hides_the_cert_fingerprint_and_keeps_the_subject() {
        let claim = MtlsClaim {
            cert_fingerprint: [0xAB; 32],
            asserted_subject: "svc/ingest".to_string(),
        };
        let leaked = format!("{:?}", claim.cert_fingerprint);
        let shown = format!("{:?}", AuthCredentials::Mtls(claim));
        assert!(!shown.contains(&leaked), "{shown}");
        assert!(shown.contains("svc/ingest"), "{shown}");
    }
}

#[cfg(test)]
mod delegation_parity_tests {
    use super::permissions as p;

    /// The engine's own bit values, transcribed from
    /// `brain/crates/brain-metadata/src/tables/api_keys.rs` (`pub mod
    /// permissions`). The engine decides what each bit means and which of
    /// them may be delegated; this SDK only reports that decision, so a
    /// disagreement is this SDK being wrong.
    const ENGINE_ENCODE: u32 = 1 << 0;
    const ENGINE_RECALL: u32 = 1 << 1;
    const ENGINE_FORGET: u32 = 1 << 2;
    const ENGINE_LINK: u32 = 1 << 3;
    const ENGINE_SCHEMA_UPLOAD: u32 = 1 << 4;
    const ENGINE_ADMIN: u32 = 1 << 5;
    const ENGINE_ACT_AS: u32 = 1 << 6;
    const ENGINE_LLM_CREDENTIAL: u32 = 1 << 7;
    const ENGINE_RESOLVE: u32 = 1 << 8;
    const ENGINE_INTROSPECT: u32 = 1 << 9;
    const ENGINE_SCHEMA_ADMIN: u32 = 1 << 10;
    const ENGINE_MAINTENANCE: u32 = 1 << 11;

    #[test]
    fn every_bit_value_and_delegability_match_the_engine() {
        let bits = [
            ("ENCODE", p::ENCODE, ENGINE_ENCODE, true),
            ("RECALL", p::RECALL, ENGINE_RECALL, true),
            ("FORGET", p::FORGET, ENGINE_FORGET, true),
            ("LINK", p::LINK, ENGINE_LINK, true),
            (
                "SCHEMA_UPLOAD",
                p::SCHEMA_UPLOAD,
                ENGINE_SCHEMA_UPLOAD,
                true,
            ),
            ("ADMIN", p::ADMIN, ENGINE_ADMIN, false),
            ("ACT_AS", p::ACT_AS, ENGINE_ACT_AS, false),
            (
                "LLM_CREDENTIAL",
                p::LLM_CREDENTIAL,
                ENGINE_LLM_CREDENTIAL,
                false,
            ),
            ("RESOLVE", p::RESOLVE, ENGINE_RESOLVE, true),
            ("INTROSPECT", p::INTROSPECT, ENGINE_INTROSPECT, true),
            ("SCHEMA_ADMIN", p::SCHEMA_ADMIN, ENGINE_SCHEMA_ADMIN, true),
            ("MAINTENANCE", p::MAINTENANCE, ENGINE_MAINTENANCE, true),
        ];
        for (name, bit, engine_bit, delegable) in bits {
            assert_eq!(bit, engine_bit, "{name}");
            assert_eq!(p::DELEGABLE & bit != 0, delegable, "{name}");
            assert_eq!(p::NON_DELEGABLE & bit != 0, !delegable, "{name}");
            let expected = if delegable { engine_bit } else { 0 };
            assert_eq!(p::delegated(p::ALL, bit), expected, "{name}");
            assert_eq!(p::delegated(bit, p::ALL), expected, "{name}");
        }
    }

    #[test]
    fn bundles_match_the_engine() {
        assert_eq!(p::STANDARD_SPACE, 0x000f);
        assert_eq!(p::READ_ONLY, 0x0202);
        assert_eq!(p::READ_WRITE, 0x021f);
        assert_eq!(p::FULL, 0x0ebf);
    }

    #[test]
    fn all_is_the_union_of_every_declared_bit() {
        assert_eq!(
            p::ALL,
            ENGINE_ENCODE
                | ENGINE_RECALL
                | ENGINE_FORGET
                | ENGINE_LINK
                | ENGINE_SCHEMA_UPLOAD
                | ENGINE_ADMIN
                | ENGINE_ACT_AS
                | ENGINE_LLM_CREDENTIAL
                | ENGINE_RESOLVE
                | ENGINE_INTROSPECT
                | ENGINE_SCHEMA_ADMIN
                | ENGINE_MAINTENANCE,
            "a bit was added to this SDK without being added to ALL, or the \
             engine declares a bit this SDK does not"
        );
    }

    #[test]
    fn admin_act_as_and_llm_credential_are_the_bits_that_may_not_be_delegated() {
        assert_eq!(
            p::NON_DELEGABLE,
            ENGINE_ADMIN | ENGINE_ACT_AS | ENGINE_LLM_CREDENTIAL
        );
        assert_eq!(p::DELEGABLE, p::ALL & !p::NON_DELEGABLE);
        assert_eq!(p::DELEGABLE & p::NON_DELEGABLE, 0);
        assert_eq!(p::DELEGABLE | p::NON_DELEGABLE, p::ALL);
    }

    /// The literal the engine computes for `DELEGABLE`. Pinned rather than
    /// derived, so that adding a bit to this SDK that the engine does not
    /// consider delegable fails here instead of widening a delegation.
    #[test]
    fn the_delegable_set_is_the_engine_s() {
        assert_eq!(
            p::DELEGABLE,
            ENGINE_ENCODE
                | ENGINE_RECALL
                | ENGINE_FORGET
                | ENGINE_LINK
                | ENGINE_SCHEMA_UPLOAD
                | ENGINE_RESOLVE
                | ENGINE_INTROSPECT
                | ENGINE_SCHEMA_ADMIN
                | ENGINE_MAINTENANCE,
            "the delegable set no longer matches brain-metadata's \
             `permissions::DELEGABLE`"
        );
    }

    #[test]
    fn a_delegation_that_names_nothing_receives_nothing() {
        assert_eq!(p::delegated(p::ALL, 0), 0);
    }

    #[test]
    fn a_delegate_never_exceeds_its_delegator() {
        assert_eq!(p::delegated(p::STANDARD_SPACE, p::ALL), p::STANDARD_SPACE);
        assert_eq!(p::delegated(0, p::ALL), 0);
    }

    #[test]
    fn a_non_delegable_bit_never_survives_a_hop() {
        let hop1 = p::delegated(p::ALL, p::ALL);
        assert_eq!(hop1 & p::NON_DELEGABLE, 0);
        assert_eq!(p::delegated(hop1, p::ALL) & p::NON_DELEGABLE, 0);
    }

    #[test]
    fn the_standard_space_set_is_delegable_in_full() {
        assert_eq!(p::STANDARD_SPACE & !p::DELEGABLE, 0);
        assert_eq!(
            p::delegated(p::ALL, p::STANDARD_SPACE),
            p::STANDARD_SPACE,
            "a delegation naming the standard space set must convey it"
        );
    }
}

/// List open Fact-vs-Fact contradictions awaiting operator reconciliation.
/// A `limit` of zero requests the server default. Requires `can_admin`.
#[derive(Clone, Copy, Debug, PartialEq, Eq, serde::Serialize, serde::Deserialize)]
pub struct AdminListPendingContradictionsRequest {
    pub limit: u32,
}

/// Two or more current Facts with distinct objects for the same subject and predicate.
#[derive(Clone, Debug, PartialEq, Eq, serde::Serialize, serde::Deserialize)]
pub struct ContradictionAuditView {
    #[serde(with = "crate::wire::cbor::byte_array16")]
    pub audit_id: WireUuid,
    #[serde(with = "crate::wire::cbor::byte_array16")]
    pub subject_id: WireUuid,
    pub predicate_id: u32,
    #[serde(with = "crate::wire::cbor::vec_byte_array16")]
    pub contradicting_statement_ids: Vec<WireUuid>,
    pub detected_at_unix_nanos: u64,
    /// Zero means Pending; the listing returns only Pending rows.
    pub outcome: u8,
}

/// Open contradictions bounded by the request limit, returned in a single frame.
#[derive(Clone, Debug, PartialEq, Eq, serde::Serialize, serde::Deserialize)]
pub struct AdminListPendingContradictionsResponse {
    pub contradictions: Vec<ContradictionAuditView>,
}

/// `ADMIN_LIST_MERGE_PROPOSALS` (0x0170) request — list the caller's
/// Pending entity-merge proposals. A `limit` of 0 means the server
/// default.
#[derive(Clone, Copy, Debug, PartialEq, Eq, serde::Serialize, serde::Deserialize)]
pub struct AdminListMergeProposalsRequest {
    pub limit: u32,
}

/// One queued entity-merge proposal: a candidate pair the resolver scored
/// in the review band — close enough not to discard, not close enough to
/// merge. `source` and `candidate` are not survivor and merged; which
/// survives is decided only if the proposal is approved.
#[derive(Clone, Copy, Debug, PartialEq, serde::Serialize, serde::Deserialize)]
pub struct MergeProposalView {
    #[serde(with = "crate::wire::cbor::byte_array16")]
    pub proposal_id: WireUuid,
    #[serde(with = "crate::wire::cbor::byte_array16")]
    pub source_entity: WireUuid,
    #[serde(with = "crate::wire::cbor::byte_array16")]
    pub candidate_entity: WireUuid,
    /// Resolver score at the time the proposal was parked.
    pub confidence: f32,
    pub tier_that_proposed: u8,
    /// Proposal status byte; the listing returns Pending rows only.
    pub status: u8,
    pub proposed_at_unix_nanos: u64,
    /// Score the last resolver sweep computed, and when. Zero when no
    /// sweep has visited the proposal yet — together they are what shows
    /// an operator why a proposal is sticking in Pending.
    pub last_recheck_confidence: f32,
    pub last_recheck_unix_nanos: u64,
    /// Zero while the proposal is Pending.
    pub resolved_at_unix_nanos: u64,
}

/// `ADMIN_LIST_MERGE_PROPOSALS` (0x01F0) response — the caller's Pending
/// set, bounded by the request `limit`. One frame: the review queue is
/// small, so it is not streamed.
#[derive(Clone, Debug, PartialEq, serde::Serialize, serde::Deserialize)]
pub struct AdminListMergeProposalsResponse {
    pub proposals: Vec<MergeProposalView>,
}

/// `ADMIN_APPROVE_MERGE` (0x0171) request — apply a Pending proposal.
/// The underlying entity merge and the proposal's terminal stamp land in
/// one transaction. Refused when the proposal is unknown to the caller's
/// scope or already terminal.
#[derive(Clone, Copy, Debug, PartialEq, Eq, serde::Serialize, serde::Deserialize)]
pub struct AdminApproveMergeRequest {
    #[serde(with = "crate::wire::cbor::byte_array16")]
    pub proposal_id: WireUuid,
}

/// `ADMIN_APPROVE_MERGE` (0x01F1) response — the proposal decided and the
/// merge-log row the merge wrote.
#[derive(Clone, Copy, Debug, PartialEq, Eq, serde::Serialize, serde::Deserialize)]
pub struct AdminApproveMergeResponse {
    #[serde(with = "crate::wire::cbor::byte_array16")]
    pub proposal_id: WireUuid,
    #[serde(with = "crate::wire::cbor::byte_array16")]
    pub audit_id: WireUuid,
}

/// `ADMIN_REJECT_MERGE` (0x0172) request — stamp a Pending proposal
/// Rejected. The source and candidate entities are left untouched.
/// Refused when the proposal is unknown to the caller's scope or already
/// terminal.
#[derive(Clone, Copy, Debug, PartialEq, Eq, serde::Serialize, serde::Deserialize)]
pub struct AdminRejectMergeRequest {
    #[serde(with = "crate::wire::cbor::byte_array16")]
    pub proposal_id: WireUuid,
}

/// `ADMIN_REJECT_MERGE` (0x01F2) response — the proposal stamped.
#[derive(Clone, Copy, Debug, PartialEq, Eq, serde::Serialize, serde::Deserialize)]
pub struct AdminRejectMergeResponse {
    #[serde(with = "crate::wire::cbor::byte_array16")]
    pub proposal_id: WireUuid,
}

#[derive(Clone, Debug, Default, Eq, PartialEq, Serialize, Deserialize)]
pub struct SpaceStateRequest {
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub act_as: Option<ActAs>,
}

#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
pub struct SpaceStateResponse {
    pub counts: Known<SpaceCounts>,
    pub by_kind: Known<MemoryKindCounts>,
    pub stored_bytes: Known<StoreClassBytes>,
    pub stats_epoch: u64,
    /// The configured extraction mode, including while statistics rebuild.
    pub extraction: ExtractionMode,
}

#[derive(Clone, Debug, Default, Eq, PartialEq, Serialize, Deserialize)]
pub struct SpaceStatusRequest {
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub act_as: Option<ActAs>,
}

#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
pub struct SpaceStatusResponse {
    pub accepted_write_lsn: u64,
    pub settled_through_lsn: u64,
    pub settled: bool,
    /// Every write is settled and no derivation stage has work queued or in
    /// flight, consolidation and schema re-derivation included. Only work
    /// started by a later write or schema change makes it false again.
    pub quiescent: bool,
    /// Writes whose memory still waits for its embedding.
    pub embedding_pending: u64,
    pub extraction_pending: u64,
    pub entity_resolution_pending: u64,
    pub statement_indexing_pending: u64,
    pub lexical_publication_pending: u64,
    pub statement_vectors_queued: u64,
    pub statement_vectors_in_flight: u64,
    /// Memories queued for their similarity and temporal links.
    pub links_pending: u64,
    pub auto_edges_pending: u64,
    pub temporal_edges_pending: u64,
    /// Memories queued for consolidation, including those a running pass
    /// holds until it commits.
    pub consolidation_pending: u64,
    pub failed_writes: u64,
    /// Open entities waiting under the identity keys their referring roles
    /// carried. Each resolves whenever identity arrives for one of its keys;
    /// neither verdict waits for them.
    pub open_references: u64,
    /// Open references with a review proposal pending against the
    /// confirmed entities holding their key. Neither verdict waits for them.
    pub ambiguous_references: u64,
    /// Referring roles the space's current publications keep as their words
    /// because they carry no key any identity could resolve. They never
    /// become entities and close only when the memory publishes again
    /// without them or is forgotten; neither verdict waits for them.
    pub unkeyed_references: u64,
    /// Facts refused when they were composed, such as a malformed
    /// extraction. They are not failed writes.
    pub refused_facts: u64,
    pub first_failure: Option<SpaceStatusFailure>,
    pub latest_failure: Option<SpaceStatusFailure>,
    pub schema_rederivation: SchemaRederivationStatus,
    /// Memories queued for embedding and extraction, as the space last
    /// measured them.
    pub processing_lag: u64,
    /// The lag the space may reach before new writes wait for it to drain.
    pub processing_lag_budget: u64,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum SchemaRederivationState {
    Idle,
    Running,
    Complete,
    Failed,
}

#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
pub struct SchemaRederivationStatus {
    #[serde(with = "schema_generation_id")]
    pub schema_generation_id: SchemaGenerationId,
    pub state: SchemaRederivationState,
    pub scan_complete: bool,
    pub examined: u64,
    pub replaced: u64,
    pub skipped: u64,
    pub pending: u64,
    pub failed: u64,
}

#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
pub struct SpaceStatusFailure {
    pub write_lsn: u64,
    pub member: u32,
    pub stage: LifecycleStage,
    pub cause: LifecycleFailureCause,
    /// When the failure was recorded, in Unix nanoseconds.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub at_unix_nanos: Option<u64>,
    /// The memory whose derivation failed, when the failure names one.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub memory_id: Option<WireMemoryId>,
}

#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(tag = "state", rename_all = "snake_case")]
pub enum Known<T> {
    Exact { value: T },
    Unknown { reason: UnknownReason },
}

#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum UnknownReason {
    Rebuilding,
    Unavailable,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize, Deserialize)]
pub struct SpaceCounts {
    pub memories: Count,
    pub entities: Count,
    pub relations: Count,
    pub sessions: Count,
    pub statements: Count,
    /// Soft-forgotten memories whose restore deadline has not passed.
    pub forgotten: Count,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize, Deserialize)]
pub struct MemoryKindCounts {
    pub episodic: Count,
    pub semantic: Count,
    pub consolidated: Count,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(tag = "state", rename_all = "snake_case")]
pub enum Count {
    Exact { value: u64 },
    Unindexed,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize, Deserialize)]
pub struct StoreClassBytes {
    pub records: u64,
    pub vectors: u64,
    pub lexical: u64,
    pub graph: u64,
}

#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
pub struct ReceiptLookupRequest {
    pub by: ReceiptLookupBy,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub act_as: Option<ActAs>,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case", try_from = "LookupKeys")]
pub enum ReceiptLookupBy {
    IdempotencyKey(#[serde(with = "super::cbor::byte_array16")] [u8; 16]),
    ServerRequestId(ServerRequestId),
}

#[derive(Deserialize)]
struct LookupKeys {
    #[serde(default, with = "super::envelope::optional_id")]
    idempotency_key: Option<[u8; 16]>,
    #[serde(default)]
    server_request_id: Option<ServerRequestId>,
}

impl TryFrom<LookupKeys> for ReceiptLookupBy {
    type Error = &'static str;

    fn try_from(keys: LookupKeys) -> Result<Self, Self::Error> {
        match (keys.idempotency_key, keys.server_request_id) {
            (Some(key), None) => Ok(Self::IdempotencyKey(key)),
            (None, Some(id)) => Ok(Self::ServerRequestId(id)),
            _ => Err("receipt lookup requires exactly one selector"),
        }
    }
}

#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(tag = "state", rename_all = "snake_case")]
pub enum ReceiptLookupResponse {
    Found { receipt: Box<Receipt> },
    InFlight,
    NotFound,
}

use super::envelope::{Receipt, ServerRequestId};

#[cfg(test)]
mod query_hedge_tests {
    use super::RecallTraceEmbed;
    use crate::wire::cbor::{from_cbor_bytes, to_cbor_bytes};

    /// The hedge flags are absent from the wire when false, so a trace whose
    /// hedge never fired encodes exactly as before, and present when true.
    #[test]
    fn hedge_flags_are_absent_when_false_and_round_trip_when_true() {
        let quiet = RecallTraceEmbed {
            cue_latency_ms: 1.0,
            query_latency_ms: 2.0,
            query_reused_cue: false,
            query_hedge_fired: false,
            query_hedge_won: false,
            semantic_unavailable: false,
        };
        let bytes = to_cbor_bytes(&quiet);
        assert!(!bytes.windows(5).any(|w| w == b"hedge"));
        assert_eq!(from_cbor_bytes::<RecallTraceEmbed>(&bytes).unwrap(), quiet);

        let hedged = RecallTraceEmbed {
            query_hedge_fired: true,
            query_hedge_won: true,
            ..quiet
        };
        let decoded: RecallTraceEmbed = from_cbor_bytes(&to_cbor_bytes(&hedged)).unwrap();
        assert!(decoded.query_hedge_fired && decoded.query_hedge_won);
    }
}

#[cfg(test)]
mod memory_feedback_tests {
    use super::*;
    use crate::wire::cbor::{from_cbor_bytes, to_cbor_bytes, CborError};

    fn item(memory_id: WireMemoryId, verdict: FeedbackVerdictWire) -> MemoryFeedbackItem {
        MemoryFeedbackItem {
            memory_id,
            verdict,
            statement_id: None,
        }
    }

    fn items(count: usize) -> Vec<MemoryFeedbackItem> {
        (0..count)
            .map(|i| item(1000 + i as WireMemoryId, FeedbackVerdictWire::Used))
            .collect()
    }

    fn decode_fields(
        fields: &MemoryFeedbackRequestFields,
    ) -> Result<MemoryFeedbackRequest, CborError> {
        from_cbor_bytes(&to_cbor_bytes(fields))
    }

    fn fields(items: Vec<MemoryFeedbackItem>) -> MemoryFeedbackRequestFields {
        MemoryFeedbackRequestFields {
            recall_request_id: None,
            items,
            act_as: None,
        }
    }

    #[test]
    fn feedback_request_round_trips_every_verdict_and_optional_field() {
        let mut request = MemoryFeedbackRequest::new(
            Some([7; 16]),
            vec![
                item(11, FeedbackVerdictWire::Used),
                item(12, FeedbackVerdictWire::NotUsed),
                MemoryFeedbackItem {
                    memory_id: u128::MAX,
                    verdict: FeedbackVerdictWire::Wrong,
                    statement_id: Some([9; 16]),
                },
            ],
            None,
        )
        .unwrap();
        request.set_act_as(Some(ActAs {
            namespace: "tenant".into(),
            space: "main".into(),
            subject: String::new(),
            grant: permissions::ENCODE,
        }));
        assert_eq!(request.act_as().unwrap().namespace, "tenant");
        assert_eq!(request.items().len(), 3);
        assert_eq!(request.recall_request_id(), Some([7; 16]));
        let back: MemoryFeedbackRequest = from_cbor_bytes(&to_cbor_bytes(&request)).unwrap();
        assert_eq!(back, request);

        let bare = MemoryFeedbackRequest::new(None, items(1), None).unwrap();
        let value: ciborium::value::Value = from_cbor_bytes(&to_cbor_bytes(&bare)).unwrap();
        let keys: Vec<_> = value
            .as_map()
            .unwrap()
            .iter()
            .filter_map(|(key, _)| key.as_text())
            .collect();
        assert_eq!(keys, ["items"], "absent optionals are omitted on the wire");
    }

    #[test]
    fn feedback_request_bounds_refuse_at_construction_and_at_decode() {
        let max = MemoryFeedbackRequest::new(None, items(MEMORY_FEEDBACK_MAX_ITEMS), None);
        assert!(max.is_ok());
        assert_eq!(
            MemoryFeedbackRequest::new(None, Vec::new(), None),
            Err(MemoryFeedbackBoundError::NoItems)
        );
        assert_eq!(
            MemoryFeedbackRequest::new(None, items(MEMORY_FEEDBACK_MAX_ITEMS + 1), None),
            Err(MemoryFeedbackBoundError::TooManyItems {
                count: MEMORY_FEEDBACK_MAX_ITEMS + 1
            })
        );
        let duplicate = vec![
            item(5, FeedbackVerdictWire::Used),
            item(6, FeedbackVerdictWire::NotUsed),
            item(5, FeedbackVerdictWire::Wrong),
        ];
        assert_eq!(
            MemoryFeedbackRequest::new(None, duplicate.clone(), None),
            Err(MemoryFeedbackBoundError::DuplicateMemory { memory_id: 5 })
        );

        for refused in [
            fields(Vec::new()),
            fields(items(MEMORY_FEEDBACK_MAX_ITEMS + 1)),
            fields(duplicate),
        ] {
            assert!(matches!(decode_fields(&refused), Err(CborError::Decode(_))));
        }
    }

    #[test]
    fn feedback_request_decode_refuses_unknown_fields_and_verdicts() {
        let frame = to_cbor_bytes(&MemoryFeedbackRequest::new(None, items(1), None).unwrap());
        let mut value: ciborium::value::Value = from_cbor_bytes(&frame).unwrap();
        value
            .as_map_mut()
            .unwrap()
            .push(("future".into(), ciborium::value::Value::Bool(true)));
        assert!(from_cbor_bytes::<MemoryFeedbackRequest>(&to_cbor_bytes(&value)).is_err());

        let mut value: ciborium::value::Value = from_cbor_bytes(&frame).unwrap();
        let entries = value.as_map_mut().unwrap();
        let items = entries[0].1.as_array_mut().unwrap();
        for (key, verdict) in items[0].as_map_mut().unwrap() {
            if key.as_text() == Some("verdict") {
                *verdict = ciborium::value::Value::Integer(3.into());
            }
        }
        assert!(from_cbor_bytes::<MemoryFeedbackRequest>(&to_cbor_bytes(&value)).is_err());
    }

    #[test]
    fn feedback_response_round_trips_and_refuses_out_of_bounds_answers() {
        let response = MemoryFeedbackResponse::new(2, vec![99], vec![[3; 16]], 1_700).unwrap();
        let back: MemoryFeedbackResponse = from_cbor_bytes(&to_cbor_bytes(&response)).unwrap();
        assert_eq!(back, response);
        assert_eq!(
            (
                back.recorded(),
                back.unknown(),
                back.wrong_claims(),
                back.recorded_at_unix_nanos()
            ),
            (2, &[99][..], &[[3; 16]][..], 1_700)
        );

        assert_eq!(
            MemoryFeedbackResponse::new(64, vec![1], Vec::new(), 0),
            Err(MemoryFeedbackBoundError::TooManyOutcomes { count: 65 })
        );
        assert_eq!(
            MemoryFeedbackResponse::new(0, Vec::new(), vec![[0; 16]; 33], 0),
            Err(MemoryFeedbackBoundError::TooManyWrongClaims { count: 33 })
        );
        let over = MemoryFeedbackResponseFields {
            recorded: 0,
            unknown: Vec::new(),
            wrong_claims: vec![[0; 16]; MEMORY_FEEDBACK_MAX_WRONG_CLAIMS + 1],
            recorded_at_unix_nanos: 0,
        };
        assert!(matches!(
            from_cbor_bytes::<MemoryFeedbackResponse>(&to_cbor_bytes(&over)),
            Err(CborError::Decode(_))
        ));
    }

    /// The same bytes the Python and TypeScript mirrors pin for these values.
    #[test]
    fn feedback_and_speakers_bytes_match_the_binding_pins() {
        let request = MemoryFeedbackRequest::new(
            Some([7; 16]),
            vec![
                item(11, FeedbackVerdictWire::Used),
                MemoryFeedbackItem {
                    memory_id: 12,
                    verdict: FeedbackVerdictWire::Wrong,
                    statement_id: Some([9; 16]),
                },
            ],
            None,
        )
        .unwrap();
        let response = MemoryFeedbackResponse::new(1, vec![99], vec![[3; 16]], 1700).unwrap();
        let speakers = MemorySpeakersRequest {
            limit: 50,
            cursor: vec![1, 2],
            act_as: None,
        };
        let page = MemorySpeakersResponse {
            speakers: vec!["Ada".into()],
            next_cursor: Vec::new(),
        };
        let hex = |bytes: Vec<u8>| -> String {
            use std::fmt::Write as _;
            bytes.iter().fold(String::new(), |mut out, b| {
                let _ = write!(out, "{b:02x}");
                out
            })
        };
        assert_eq!(hex(to_cbor_bytes(&request)), FEEDBACK_REQUEST_HEX);
        assert_eq!(hex(to_cbor_bytes(&response)), FEEDBACK_RESPONSE_HEX);
        assert_eq!(hex(to_cbor_bytes(&speakers)), SPEAKERS_REQUEST_HEX);
        assert_eq!(hex(to_cbor_bytes(&page)), SPEAKERS_RESPONSE_HEX);
    }

    const FEEDBACK_REQUEST_HEX: &str = "a271726563616c6c5f726571756573745f69645007070707070707070707070707070707656974656d7382a2696d656d6f72795f69640b677665726469637400a3696d656d6f72795f69640c6776657264696374026c73746174656d656e745f69645009090909090909090909090909090909";
    const FEEDBACK_RESPONSE_HEX: &str = "a4687265636f726465640167756e6b6e6f776e8118636c77726f6e675f636c61696d73815003030303030303030303030303030303767265636f726465645f61745f756e69785f6e616e6f731906a4";
    const SPEAKERS_REQUEST_HEX: &str = "a2656c696d6974183266637572736f72820102";
    const SPEAKERS_RESPONSE_HEX: &str = "a268737065616b65727381634164616b6e6578745f637572736f7280";

    #[test]
    fn speakers_request_and_response_round_trip() {
        let mut request = MemorySpeakersRequest::new(MEMORY_SPEAKERS_MAX_LIMIT);
        let first: ciborium::value::Value = from_cbor_bytes(&to_cbor_bytes(&request)).unwrap();
        assert_eq!(
            first.as_map().unwrap().len(),
            2,
            "act_as is omitted when unset"
        );
        request.cursor = vec![0xAB; 32];
        let back: MemorySpeakersRequest = from_cbor_bytes(&to_cbor_bytes(&request)).unwrap();
        assert_eq!(back, request);

        let response = MemorySpeakersResponse {
            speakers: vec!["Ada".into(), "Grace".into()],
            next_cursor: Vec::new(),
        };
        let back: MemorySpeakersResponse = from_cbor_bytes(&to_cbor_bytes(&response)).unwrap();
        assert_eq!(back, response);
    }
}
