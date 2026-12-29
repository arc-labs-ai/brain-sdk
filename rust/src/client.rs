//! The high-level client: connect, handshake, and serve the cognitive and typed-graph
//! verbs over a multiplexed connection.
//!
//! [`BrainClient::connect`] opens a TCP connection, runs the handshake, and
//! returns a client bound to the session the server granted. The client sits on
//! a [`MuxConnection`], so every verb takes `&self` and many requests run in
//! flight at once over the one connection — share a `BrainClient` across tasks
//! Each call returns its value and receipt. Use [`crate::retry::with_retry`]
//! with one logical call to reuse its idempotency key.

use crate::wire::types::{
    InspectCollection, ReceiptLookupRequest, ReceiptLookupResponse, SpaceStateRequest,
    SpaceStateResponse, SpaceStatusRequest, SpaceStatusResponse,
};
use crate::{Answered, CallOptions, ResponseEnvelope};
use std::collections::{BTreeMap, HashSet};
use std::net::SocketAddr;
use std::sync::{Arc, Once};
use std::time::{Duration, SystemTime, UNIX_EPOCH};

use rustls::pki_types::pem::PemObject;
use rustls::pki_types::{CertificateDer, ServerName};
use rustls::{ClientConfig as RustlsClientConfig, RootCertStore};
use tokio::net::TcpStream;
use tokio::time::Instant;
use tokio_rustls::TlsConnector;

use crate::confidential_transport::Confidentiality;
use crate::error::{BrainError, Result, WaitSettledError};
use crate::mux::HandshakeOutcome;
use crate::mux::{MuxConnection, Subscription};
use crate::transport::BrainStream;
use crate::wire::cbor::{f32_slice_to_le_bytes, from_cbor_bytes, to_cbor_bytes};
use crate::wire::opcode::Opcode;
use crate::wire::types::{
    AdminApproveMergeRequest, AdminApproveMergeResponse, AdminListMergeProposalsRequest,
    AdminListMergeProposalsResponse, AdminListPendingContradictionsRequest,
    AdminListPendingContradictionsResponse, AdminRejectMergeRequest, AdminRejectMergeResponse,
    AnswerShapeWire, AuthCredentials, AuthMethod, AuthPayload, CancelStreamAck,
    CancelStreamRequest, CancellationReason, ClaimView, EmbedCredentialDeleteRequest,
    EmbedCredentialDeleteResponse, EmbedCredentialGetRequest, EmbedCredentialGetResponse,
    EmbedCredentialPutRequest, EmbedCredentialPutResponse, EncodeRequest, EncodeResponse,
    EncodeVectorDirectRequest, EntityCreateRequest, EntityCreateResponse, EntityGetRequest,
    EntityGetResponse, EntityListItem, EntityListRequest, EntityListResponseFrame,
    EntityMergeRequest, EntityMergeResponse, EntityRenameRequest, EntityRenameResponse,
    EntityResolveRequest, EntityResolveResponse, EntityTombstoneRequest, EntityTombstoneResponse,
    EntityTypeListRequest, EntityTypeListResponseFrame, EntityUnmergeRequest,
    EntityUnmergeResponse, EntityUpdateRequest, EntityUpdateResponse, ExtractorListRequest,
    ExtractorListResponseFrame, ForgetRequest, ForgetResponse, GetCapabilitiesRequest,
    GetCapabilitiesResponse, GraphEdge, GraphFetchRequest, GraphFetchResponseFrame, GraphNode,
    HelloCapabilities, HelloPayload, InferenceStep, LinkRequest, LinkResponse,
    LlmCredentialDeleteRequest, LlmCredentialDeleteResponse, LlmCredentialGetRequest,
    LlmCredentialGetResponse, LlmCredentialPutRequest, LlmCredentialPutResponse,
    LlmCredentialVerifyRequest, LlmCredentialVerifyResponse, MaterializeProceduralRequest,
    MaterializeProceduralResponse, MemoryFeedbackRequest, MemoryFeedbackResponse, MemoryGetRequest,
    MemoryGetResponse, MemoryHistoryRequest, MemoryHistoryResponse, MemoryInspectRequest,
    MemoryInspectResponse, MemoryListRequest, MemoryListResponseFrame, MemoryRelatedRequest,
    MemoryRelatedResponse, MemoryResult, MemorySimilarRequest, MemorySimilarResponse,
    MemorySpeakersRequest, MemorySpeakersResponse, MemorySupersedeRequest, MemorySupersedeResponse,
    MtlsClaim, Paths, PingRequest, PlanRequest, PlanResponseFrame, PlanStep, PongResponse,
    QueryExplainRequest, QueryExplainResponse, QueryTraceRequest, QueryTraceResponse,
    ReasonRequest, ReasonResponseFrame, RecallDegradedWire, RecallRequest, RecallResponseFrame,
    ReextractRequest, ReextractResponse, RelationCreateRequest, RelationCreateResponse,
    RelationGetRequest, RelationGetResponse, RelationListFromRequest,
    RelationListFromResponseFrame, RelationListToRequest, RelationListToResponseFrame,
    RelationSupersedeRequest, RelationSupersedeResponse, RelationTombstoneRequest,
    RelationTombstoneResponse, RelationTraverseRequest, RelationTraverseResponseFrame,
    RelationView, RestoreRequest, RestoreResponse, SchemaDropRequest, SchemaDropResponse,
    SchemaGetRequest, SchemaGetResponse, SchemaListItemWire, SchemaListRequest,
    SchemaListResponseFrame, SchemaReplaceRequest, SchemaReplaceResponse, SchemaUploadRequest,
    SchemaUploadResponse, SchemaValidateRequest, SchemaValidateResponse, ServerFeatures,
    SessionCreateRequest, SessionCreateResponse, SessionDeleteRequest, SessionDeleteResponse,
    SessionGetRequest, SessionListRequest, SessionListResponse, SessionView, Sets,
    SpaceCreateRequest, SpaceCreateResponse, SpaceDeleteRequest, SpaceDeleteResponse,
    SpaceListRequest, SpaceListResponse, SpacePermissions, StatementCreateRequest,
    StatementCreateResponse, StatementGetRequest, StatementGetResponse, StatementHistoryRequest,
    StatementHistoryResponseFrame, StatementListRequest, StatementListResponseFrame,
    StatementResolveConflictRequest, StatementResolveConflictResponse, StatementRetierRequest,
    StatementRetierResponse, StatementRetractRequest, StatementRetractResponse,
    StatementSupersedeRequest, StatementSupersedeResponse, StatementTombstoneRequest,
    StatementTombstoneResponse, StatementView, StatementVoidRequest, StatementVoidResponse,
    SubscribeRequest, TraversalPathWire, TxnAbortRequest, TxnAbortResponse, TxnBeginRequest,
    TxnBeginResponse, TxnCommitRequest, TxnCommitResponse, UnlinkRequest, UnlinkResponse, WaitMode,
};

/// Default `client_id` advertised in HELLO.
const DEFAULT_CLIENT_ID: &str = "brain-db-sdk-rust";

/// Default deadline for an ENCODE that asked to block on derivation
/// ([`WaitMode::Derived`]), as distinct from the flat `request_timeout` every
/// other verb runs under.
///
/// A write has two halves. The synchronous half is durable the instant it
/// acks. The asynchronous half — knowledge-graph extraction, the one stage
/// a space write leaves pending — runs afterwards
/// and makes LLM provider round trips, and a derived write is the caller blocking on *that*. Measured
/// against a live server: three derived encodes in isolation took 26.9s end to
/// end (~9s each); under concurrent load a single write's visibility latency
/// ranged 1.9s to 22.5s; and a ten-way concurrent burst put three of the ten
/// past 30s, the slowest at 45.5s. Under the flat 30s default those three
/// failed as a client-side `Timeout` that had nothing to do with the server,
/// and a derived write is the only way to get read-your-writes or a populated
/// `EncodeTrace` — so the correct call was the one that broke.
///
/// 120s is ~2.5x the slowest write yet observed, which is the headroom a
/// provider hiccup on an already-saturated derivation queue needs. Do NOT fold
/// this back into `request_timeout`: a read
/// is milliseconds and a derived write is seconds to tens of seconds, and one
/// number raised to cover both leaves every read hanging for two minutes on a
/// dead connection.
pub const DEFAULT_DERIVED_WRITE_TIMEOUT: Duration = Duration::from_secs(120);

/// How the client authenticates after WELCOME. Auth is mandatory: there is no
/// anonymous mode. The credential is the connection's whole identity — the
/// server resolves `(namespace, space, permissions)` from it and refuses any
/// connection it cannot resolve.
#[derive(Clone)]
pub enum Auth {
    /// A shared bearer token.
    Token(Vec<u8>),
    /// An mTLS subject claim.
    Mtls(MtlsClaim),
}

/// Redacting `Debug`, written by hand rather than derived.
///
/// The token IS the connection's identity, so anything that prints it hands
/// the reader a working credential. Configs get dumped into startup banners
/// and connection-failure messages, which is exactly where this would land.
/// The mTLS variant prints through [`MtlsClaim`], which redacts itself.
impl std::fmt::Debug for Auth {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            Auth::Token(_) => f.debug_tuple("Token").field(&"[redacted]").finish(),
            Auth::Mtls(claim) => f.debug_tuple("Mtls").field(claim).finish(),
        }
    }
}

impl Auth {
    fn method(&self) -> AuthMethod {
        match self {
            Auth::Token(_) => AuthMethod::Token,
            Auth::Mtls(_) => AuthMethod::Mtls,
        }
    }

    fn credentials(self) -> AuthCredentials {
        match self {
            Auth::Token(t) => AuthCredentials::Token(t),
            Auth::Mtls(c) => AuthCredentials::Mtls(c),
        }
    }
}

/// Connection configuration. Build one with [`ClientConfig::new`], which takes
/// the mandatory credential and fills the rest with sensible defaults (wire
/// version 1, streaming advertised). There is no `Default`: a connection with
/// no credential cannot exist.
///
/// The derived `Debug` is safe to keep: the credential redacts itself in
/// [`Auth`], so every field here can stay visible. Any new field that carries
/// secret material must redact at its own type, not here.
#[derive(Clone, Debug)]
pub struct ClientConfig {
    /// Free-form client identifier sent in HELLO.
    pub client_id: String,
    /// Capabilities advertised in HELLO.
    pub capabilities: HelloCapabilities,
    /// How to authenticate after WELCOME. Mandatory — the credential is the
    /// connection's identity; the server assigns the space and namespace.
    pub auth: Auth,
    /// Deadline for the TCP connect. `None` waits indefinitely.
    pub connect_timeout: Option<Duration>,
    /// Per-response read deadline applied after connecting.
    pub request_timeout: Option<Duration>,
    /// Deadline for a derived ENCODE only — the one verb that waits on the
    /// asynchronous half of a write. Everything else keeps `request_timeout`;
    /// see [`DEFAULT_DERIVED_WRITE_TIMEOUT`] for the measurements behind it.
    pub derived_write_timeout: Option<Duration>,
    /// Retry policy for native overload refusals.
    pub retry: crate::RetryPolicy,
    /// Optional TLS transport settings. `None` keeps plaintext TCP as the
    /// default for compatibility with existing deployments.
    pub tls: Option<TlsConfig>,
}

/// TLS settings for the raw Brain wire connection.
#[derive(Clone, Debug)]
pub struct TlsConfig {
    /// An additional PEM-encoded CA certificate or self-signed root.
    pub additional_root_pem: Option<String>,
    /// Expected certificate name for SNI and hostname verification. Defaults
    /// to the address passed to [`BrainClient::connect_with`].
    pub server_name: Option<String>,
}

fn install_rustls_provider() {
    static PROVIDER: Once = Once::new();
    PROVIDER.call_once(|| {
        let _ = rustls::crypto::ring::default_provider().install_default();
    });
}

/// Adds every `CERTIFICATE` block in `pem` to `roots` and returns how many
/// were added. Blocks of any other PEM type are skipped. Refuses malformed
/// PEM, a certificate the trust store cannot parse, and PEM holding no
/// certificate at all; on refusal the caller must not use `roots`.
fn add_additional_roots(roots: &mut RootCertStore, pem: &str) -> Result<usize> {
    let mut added = 0;
    for cert in CertificateDer::pem_slice_iter(pem.as_bytes()) {
        let cert = cert.map_err(|e| {
            BrainError::Protocol(format!("invalid additional TLS root certificate: {e}"))
        })?;
        roots.add(cert).map_err(|e| {
            BrainError::Protocol(format!("invalid additional TLS root certificate: {e}"))
        })?;
        added += 1;
    }
    if added == 0 {
        return Err(BrainError::Protocol(
            "additional TLS root PEM contained no certificates".to_string(),
        ));
    }
    Ok(added)
}

async fn connect_tls(
    stream: TcpStream,
    tls: &TlsConfig,
    addr: &SocketAddr,
) -> Result<tokio_rustls::client::TlsStream<TcpStream>> {
    install_rustls_provider();
    let mut roots = RootCertStore::empty();
    let native = rustls_native_certs::load_native_certs();
    for cert in native.certs {
        roots
            .add(cert)
            .map_err(|e| BrainError::Protocol(format!("invalid system trust certificate: {e}")))?;
    }
    if let Some(pem) = &tls.additional_root_pem {
        add_additional_roots(&mut roots, pem)?;
    }
    let mut config = RustlsClientConfig::builder_with_protocol_versions(&[&rustls::version::TLS13])
        .with_root_certificates(roots)
        .with_no_client_auth();
    config.alpn_protocols.push(b"brain/1".to_vec());
    let config = Arc::new(config);
    let name = tls
        .server_name
        .clone()
        .unwrap_or_else(|| addr.ip().to_string());
    let server_name = ServerName::try_from(name)
        .map_err(|e| BrainError::Protocol(format!("invalid TLS server name: {e}")))?;
    TlsConnector::from(config)
        .connect(server_name, stream)
        .await
        .map_err(|e| BrainError::Io(std::io::Error::other(e)))
}

impl ClientConfig {
    /// A config for the given credential with default transport settings.
    #[must_use]
    pub fn new(auth: Auth) -> Self {
        Self {
            client_id: DEFAULT_CLIENT_ID.to_string(),
            capabilities: HelloCapabilities { streaming: true },
            auth,
            connect_timeout: Some(Duration::from_secs(10)),
            request_timeout: Some(Duration::from_secs(30)),
            derived_write_timeout: Some(DEFAULT_DERIVED_WRITE_TIMEOUT),
            retry: crate::RetryPolicy::default(),
            tls: None,
        }
    }
}

/// The connection the server granted at handshake time.
#[derive(Clone, Debug)]
pub struct ConnectionInfo {
    /// Identity the server resolved from the credential. The client never
    /// claims one; this is who the connection turned out to be.
    pub space_id: [u8; 16],
    /// The name the key binds its space by — the string `space_id` derives
    /// from in `namespace`, which a delegated request names as
    /// `act_as.space` for the same space. `None` for a key minted by storage
    /// id, whose space has no name.
    pub space_name: Option<Arc<str>>,
    /// Free-form server build identifier from WELCOME, for diagnostics.
    pub server_id: String,
    /// Per-connection identifier the server minted at WELCOME.
    pub connection_id: [u8; 16],
    /// Shard this connection's space lives on. Routing detail, surfaced for
    /// diagnostics; a client never chooses it.
    pub bound_shard_id: u16,
    /// What this credential is allowed to do. Checked server-side on every
    /// request — reading it here only lets a caller fail early.
    pub permissions: SpacePermissions,
    /// Owning tenant the server bound this connection to (server-derived from
    /// auth). Empty when the connection resolves to the reserved `brain`
    /// system namespace. Read-only — the client never sends a namespace.
    pub namespace: String,
    /// Negotiated limits from WELCOME (max payload, max concurrent streams,
    /// idle timeout).
    pub server_features: ServerFeatures,
}

/// The drained result of a RECALL. Brain recall is not always top-k: it
/// answers "remember this" the way a real memory does.
///
/// Two channels, and the difference between them is the answer model.
/// `claims` is the **answer** — the value the cell index returned — and
/// `memories` is the **evidence** for it. A `Passages` answer has no claim and
/// its memories are the answer; a `Singular` answer is one claim plus however
/// many memories evidence it.
#[derive(Clone, Debug, PartialEq)]
pub struct RecallAnswer {
    /// The shape the answer came back in.
    pub shape: AnswerShapeWire,
    /// The claims the resolution returned: one for `Singular`, a page of the
    /// complete current set for `Set`, every contesting claim for
    /// `Contested`, and none for any other shape.
    pub claims: Vec<ClaimView>,
    /// The recalled memories, in the order the server streamed them.
    pub memories: Vec<MemoryResult>,
    /// What each holder the cue binds has under the spans the cue binds, read
    /// past the hit limit; from the final frame.
    pub sets: Sets,
    /// The graph paths the cue's chain of relations walked from its bound
    /// subjects, complete paths first; from the final frame.
    pub paths: Paths,
    /// Result of an explicit event query.
    pub event_result: Option<crate::wire::types::EventResultWire>,
    /// Result of an opt-in checked relationship query, from the final frame.
    pub checked_answer: Option<Box<crate::wire::types::CheckedAnswerWire>>,
    /// The space's settled watermark when the read started: every write at or
    /// below this LSN is fully visible to this read (meaning, links, facts).
    /// A memory matched by text can be newer.
    pub settled_through_lsn: u64,
    /// The space's newest accepted write when the read started.
    pub accepted_write_lsn: u64,
    /// Whether the entities the cue names hold the facts that answer it, from
    /// the final frame. `None` when the recall did not check: a cell, event or
    /// scalar answer, or a cue that names no known entity.
    pub premise: Option<crate::wire::types::PremiseWire>,
    /// The part of the read pipeline this answer was read without or read
    /// only in part, as the read reported it, from the final frame. `None`
    /// when the recall ran whole. When several parts degraded, the one that
    /// lost the most information is reported. `SemanticUnavailable` means the
    /// cue had no eligible cached query vector and recall used local term,
    /// entity and structured matches. `SemanticPartial` and
    /// `SemanticApproximate` mean the semantic lane ran but scored only part
    /// of the space, or took its candidates from the approximate index, so a
    /// memory it did not reach can be missing. `SlotsPartial` means binding
    /// the cue's subject slots stopped at its share before every slot was
    /// bound, so a memory reached only through an unbound slot can be missing.
    pub degraded: Option<RecallDegradedWire>,
}

impl RecallAnswer {
    /// Drains the streamed `RECALL_RESP` frames of one recall into its answer.
    ///
    /// The shape, claims and watermarks are decided before retrieval runs,
    /// so the last frame's are every frame's. The degradation is reported by
    /// the read itself and is taken from the last frame; `memories` is
    /// concatenated across the frames in order. No frames at all is a
    /// `Passages` answer with nothing in it, since `Passages` is what an
    /// undeclared want resolves to.
    #[must_use]
    pub fn from_frames(frames: Vec<RecallResponseFrame>) -> Self {
        let mut answer = Self {
            shape: AnswerShapeWire::Passages,
            claims: Vec::new(),
            memories: Vec::new(),
            sets: Sets::default(),
            paths: Paths::default(),
            event_result: None,
            checked_answer: None,
            settled_through_lsn: 0,
            accepted_write_lsn: 0,
            premise: None,
            degraded: None,
        };
        for frame in frames {
            answer.shape = frame.shape;
            answer.claims = frame.claims;
            answer.sets = frame.sets;
            answer.paths = frame.paths;
            answer.settled_through_lsn = frame.settled_through_lsn;
            answer.accepted_write_lsn = frame.accepted_write_lsn;
            answer.degraded = frame.degraded;
            if frame.is_final {
                answer.checked_answer = frame.checked_answer;
            }
            if frame.premise.is_some() {
                answer.premise = frame.premise;
            }
            if let Some(result) = frame.event_result {
                answer.event_result = Some(result);
            }
            answer.memories.extend(frame.memories);
        }
        answer
    }

    /// True when the answer contains no claims, memories, or explicit result.
    ///
    /// Not the same question as [`Self::is_explicitly_empty`]: this one asks
    /// whether anything came back, that one asks whether the engine looked at
    /// a cell and found no current claim.
    #[must_use]
    pub fn is_empty(&self) -> bool {
        self.claims.is_empty()
            && self.memories.is_empty()
            && self.event_result.is_none()
            && self.checked_answer.is_none()
    }

    /// Whether this is the explicit "nothing" a cell-index read produces, as
    /// opposed to a `Passages` answer that happens to carry no memories.
    #[must_use]
    pub fn is_explicitly_empty(&self) -> bool {
        self.shape == AnswerShapeWire::Empty
    }

    /// The claims disputing a contested cell, each addressable by
    /// `STATEMENT_RESOLVE_CONFLICT`. Empty for every other shape.
    #[must_use]
    pub fn contesting_claims(&self) -> &[ClaimView] {
        if self.shape == AnswerShapeWire::Contested {
            &self.claims
        } else {
            &[]
        }
    }

    /// The recalled memory hits.
    #[must_use]
    pub fn memories(&self) -> &[MemoryResult] {
        &self.memories
    }
}

/// A connected, handshaken Brain client over a multiplexed connection. Verbs
/// take `&self` and are safe to call concurrently from many tasks.
pub struct BrainClient {
    conn: MuxConnection<BrainStream>,
    connection: ConnectionInfo,
    /// Whether this connection may carry a provider key.
    confidentiality: Confidentiality,
    /// Deadline a [`WaitMode::Derived`] ENCODE runs under, carried from the
    /// config so [`Self::encode`] can apply it per request.
    derived_write_timeout: Option<Duration>,
}

impl std::fmt::Debug for BrainClient {
    /// Prints the session, never the socket or the credential.
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("BrainClient")
            .field("space_id", &hex16(&self.connection.space_id))
            .field("namespace", &self.connection.namespace)
            .finish_non_exhaustive()
    }
}

/// Lowercase hex of a 16-byte id, for `Debug` output.
fn hex16(id: &[u8; 16]) -> String {
    id.iter().fold(String::with_capacity(32), |mut s, b| {
        use std::fmt::Write as _;
        let _ = write!(s, "{b:02x}");
        s
    })
}

/// An admin bearer token. Its value is redacted from debug output.
#[derive(Clone)]
pub struct OperatorCredentials(Vec<u8>);

impl OperatorCredentials {
    /// Supply a token with the server's `can_admin` permission.
    /// The server validates the permission when an admin call is made.
    #[must_use]
    pub fn token(token: Vec<u8>) -> Self {
        Self(token)
    }
}

impl std::fmt::Debug for OperatorCredentials {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_tuple("OperatorCredentials")
            .field(&"[redacted]")
            .finish()
    }
}

/// A connection for admin operations, authenticated with operator credentials.
///
/// Ordinary clients do not expose operator methods:
/// ```compile_fail
/// use brain_db_sdk::{BrainClient, wire::types::AdminListMergeProposalsRequest};
/// async fn list(client: &BrainClient) {
///     client.list_merge_proposals(&AdminListMergeProposalsRequest { limit: 10 }).await;
/// }
/// ```
/// ```compile_fail
/// use brain_db_sdk::{BrainClient, wire::types::AdminApproveMergeRequest};
/// async fn approve(client: &BrainClient, request: &AdminApproveMergeRequest) {
///     client.approve_merge(request).await;
/// }
/// ```
/// ```compile_fail
/// use brain_db_sdk::{BrainClient, wire::types::AdminRejectMergeRequest};
/// async fn reject(client: &BrainClient, request: &AdminRejectMergeRequest) {
///     client.reject_merge(request).await;
/// }
/// ```
/// ```compile_fail
/// use brain_db_sdk::{BrainClient, wire::types::AdminListPendingContradictionsRequest};
/// async fn list(client: &BrainClient) {
///     client.list_pending_contradictions(&AdminListPendingContradictionsRequest { limit: 10 }).await;
/// }
/// ```
/// Opening an operator connection requires an explicit operator credential:
/// ```compile_fail
/// use brain_db_sdk::{Auth, OperatorClient};
/// async fn connect(addr: std::net::SocketAddr, ordinary_auth: Auth) {
///     OperatorClient::connect(addr, ordinary_auth).await;
/// }
/// ```
/// ```no_run
/// use brain_db_sdk::{CallOptions, OperatorClient, OperatorCredentials};
/// use brain_db_sdk::wire::types::{AdminListMergeProposalsRequest, AdminListPendingContradictionsRequest};
/// # async fn example() -> brain_db_sdk::Result<()> {
/// let credentials = OperatorCredentials::token(b"admin-token".to_vec());
/// let client = OperatorClient::connect("127.0.0.1:9000".parse().unwrap(), credentials).await?;
/// client.list_merge_proposals(&AdminListMergeProposalsRequest { limit: 10 }, &CallOptions::default()).await?;
/// client.list_pending_contradictions(&AdminListPendingContradictionsRequest { limit: 10 }, &CallOptions::default()).await?;
/// # Ok(())
/// # }
/// ```
#[derive(Debug)]
pub struct OperatorClient {
    client: BrainClient,
}

impl OperatorClient {
    /// Connect and authenticate with an operator token using default settings.
    pub async fn connect(addr: SocketAddr, credentials: OperatorCredentials) -> Result<Self> {
        let config = ClientConfig::new(Auth::Token(credentials.0.clone()));
        Self::connect_with(addr, config, credentials).await
    }

    /// Connect with explicit transport settings and operator credentials.
    /// `credentials` supplies AUTH; `config.auth` is replaced before connecting.
    pub async fn connect_with(
        addr: SocketAddr,
        mut config: ClientConfig,
        credentials: OperatorCredentials,
    ) -> Result<Self> {
        config.auth = Auth::Token(credentials.0);
        Ok(Self {
            client: BrainClient::connect_with(addr, config).await?,
        })
    }

    /// List pending entity-merge proposals. Requires `can_admin`.
    /// A limit of zero requests the server default.
    pub async fn list_merge_proposals(
        &self,
        request: &AdminListMergeProposalsRequest,
        options: &CallOptions,
    ) -> Result<Answered<AdminListMergeProposalsResponse>> {
        self.client
            .unary(
                Opcode::AdminListMergeProposalsReq,
                Opcode::AdminListMergeProposalsResp,
                "ADMIN_LIST_MERGE_PROPOSALS_RESP",
                request,
                options,
            )
            .await
    }

    /// Approve a pending proposal and merge its entities. Requires `can_admin`.
    /// Unknown, out-of-scope, or terminal proposals are refused.
    /// Reuse the same call option key when retrying.
    pub async fn approve_merge(
        &self,
        request: &AdminApproveMergeRequest,
        options: &CallOptions,
    ) -> Result<Answered<AdminApproveMergeResponse>> {
        self.client
            .unary(
                Opcode::AdminApproveMergeReq,
                Opcode::AdminApproveMergeResp,
                "ADMIN_APPROVE_MERGE_RESP",
                request,
                options,
            )
            .await
    }

    /// Reject a pending proposal, leaving its entities untouched. Requires `can_admin`.
    /// Unknown, out-of-scope, or terminal proposals are refused.
    /// Reuse the same call option key when retrying.
    pub async fn reject_merge(
        &self,
        request: &AdminRejectMergeRequest,
        options: &CallOptions,
    ) -> Result<Answered<AdminRejectMergeResponse>> {
        self.client
            .unary(
                Opcode::AdminRejectMergeReq,
                Opcode::AdminRejectMergeResp,
                "ADMIN_REJECT_MERGE_RESP",
                request,
                options,
            )
            .await
    }

    /// List open Fact-vs-Fact contradictions awaiting reconciliation.
    /// Requires an operator token with `can_admin`; permission refusals return
    /// [`BrainError::AdminPermissionRequired`]. A zero limit requests the server default.
    pub async fn list_pending_contradictions(
        &self,
        request: &AdminListPendingContradictionsRequest,
        options: &CallOptions,
    ) -> Result<Answered<AdminListPendingContradictionsResponse>> {
        self.client
            .unary(
                Opcode::AdminListPendingContradictionsReq,
                Opcode::AdminListPendingContradictionsResp,
                "ADMIN_LIST_PENDING_CONTRADICTIONS_RESP",
                request,
                options,
            )
            .await
    }

    /// Read the server-granted connection identity and permissions.
    #[must_use]
    pub fn connection_info(&self) -> &ConnectionInfo {
        &self.client.connection
    }

    /// Send BYE and close the operator connection.
    pub async fn close(self) -> Result<()> {
        self.client.close().await
    }
}

impl BrainClient {
    /// Connect to `addr` with the given credential and default transport
    /// settings, then run the handshake. The credential is mandatory — the
    /// server resolves the connection's identity from it.
    pub async fn connect(addr: SocketAddr, auth: Auth) -> Result<Self> {
        Self::connect_with(addr, ClientConfig::new(auth)).await
    }

    /// Connect to `addr` with an explicit configuration and run the handshake.
    pub async fn connect_with(addr: SocketAddr, config: ClientConfig) -> Result<Self> {
        let stream = match config.connect_timeout {
            Some(timeout) => tokio::time::timeout(timeout, TcpStream::connect(addr))
                .await
                .map_err(|_| BrainError::Timeout(timeout))??,
            None => TcpStream::connect(addr).await?,
        };
        // Small request/response frames benefit from disabling Nagle; the
        // transport already writes each frame in one call.
        stream.set_nodelay(true)?;

        let stream = match config.tls.as_ref() {
            None => BrainStream::Plain(stream),
            Some(tls) => BrainStream::Tls(Box::new(connect_tls(stream, tls, &addr).await?)),
        };

        Self::handshake_over(stream, config).await
    }

    /// Run the handshake over an already-connected stream, returning the live
    /// multiplexed client. Factored out so the path is exercised by in-process
    /// tests over a loopback socket.
    async fn handshake_over(stream: BrainStream, config: ClientConfig) -> Result<Self> {
        let confidentiality = Confidentiality::of_stream(&stream);
        let hello = HelloPayload {
            client_id: config.client_id,
            protocol_version: 1,
            capabilities: config.capabilities,
        };
        let auth = AuthPayload {
            method: config.auth.method(),
            credentials: config.auth.credentials(),
        };

        let (conn, HandshakeOutcome { welcome, auth_ok }) =
            MuxConnection::handshake(stream, hello, auth, config.request_timeout).await?;

        let connection = ConnectionInfo {
            space_id: auth_ok.space_id,
            space_name: auth_ok.space_name.map(Arc::from),
            server_id: welcome.server_id,
            connection_id: welcome.connection_id,
            bound_shard_id: auth_ok.bound_shard_id,
            permissions: auth_ok.permissions,
            namespace: auth_ok.namespace,
            server_features: welcome.server_features,
        };
        Ok(Self {
            conn: conn.with_retry_policy(config.retry),
            connection,
            confidentiality,
            derived_write_timeout: config.derived_write_timeout,
        })
    }

    /// Whether this connection is dead (the server closed it, e.g. on
    /// restart, or the socket failed). Requests on it fail at once; reconnect.
    #[must_use]
    pub fn is_closed(&self) -> bool {
        self.conn.is_closed()
    }

    /// The negotiated connection.
    #[must_use]
    pub fn connection(&self) -> &ConnectionInfo {
        &self.connection
    }

    /// The space id this connection acts as.
    #[must_use]
    pub fn space_id(&self) -> [u8; 16] {
        self.connection.space_id
    }

    /// The owning tenant the server bound this connection to (server-derived
    /// from auth). Empty when the connection resolves to the reserved `brain`
    /// system namespace. Read-only — the client never sends a namespace.
    #[must_use]
    pub fn namespace(&self) -> &str {
        &self.connection.namespace
    }

    /// Store an utterance and optional source context (ENCODE). Brain assigns
    /// the ingestion clock. The request can enroll the write in a transaction.
    ///
    /// The acknowledgement means the write is durable and its memory is
    /// readable by text at once. Its meaning (vector similarity), similarity
    /// and temporal links, and extracted facts follow: `pending_stages` lists
    /// that work and `processing_lag` counts the space's memories still queued
    /// for it. To read the write fully settled, send it with
    /// [`WaitMode::Derived`], wait until SPACE_STATUS `settled_through_lsn`
    /// reaches the acknowledged `lsn` ([`Self::wait_settled`]), or follow its
    /// lifecycle journal events on SUBSCRIBE.
    ///
    /// A space whose processing lag stays above its budget refuses the write
    /// with `Overloaded` and `retry_after_ms`. A write carrying an idempotency
    /// key is retried no sooner than that hint, within the retry budget.
    ///
    /// A request built with [`WaitMode::Derived`] blocks on the asynchronous
    /// half of the write and runs under `derived_write_timeout` instead of the
    /// flat `request_timeout`; see [`ClientConfig::derived_write_timeout`].
    pub async fn encode(
        &self,
        request: &EncodeRequest,
        options: &CallOptions,
    ) -> Result<Answered<EncodeResponse>> {
        self.unary_with_timeout(
            Opcode::EncodeReq,
            Opcode::EncodeResp,
            "ENCODE_RESP",
            request,
            options,
            self.encode_timeout(request),
        )
        .await
    }

    /// The deadline this one ENCODE waits under.
    ///
    /// [`WaitMode::Ack`] returns on durability — milliseconds — and keeps the
    /// connection default (`None` defers to it). [`WaitMode::Derived`] waits
    /// out graph extraction, so it gets
    /// `derived_write_timeout`. Reading it off the request is what lets the two
    /// populations differ without a second argument on every verb.
    fn encode_timeout(&self, request: &EncodeRequest) -> Option<Duration> {
        match request.wait {
            WaitMode::Derived => self.derived_write_timeout,
            WaitMode::Ack => None,
        }
    }

    /// Retrieve a memory by cue. RECALL streams one or more `RECALL_RESP`
    /// frames terminated by EOS; this drains them into one [`RecallAnswer`]
    /// with [`RecallAnswer::from_frames`].
    ///
    /// The shape and the claims are decided by a cell-index lookup before
    /// retrieval runs, so every frame of one recall carries them identically
    /// and taking the last frame's is taking them all. `memories` is
    /// concatenated across every frame in order. For the raw streamed frames
    /// (cumulative counts, `estimated_remaining`, the empty reason), use
    /// [`Self::recall_frames`].
    pub async fn recall(
        &self,
        request: &RecallRequest,
        options: &CallOptions,
    ) -> Result<Answered<RecallAnswer>> {
        let frames = self.recall_frames(request, options).await?;
        Ok(frames.map(RecallAnswer::from_frames))
    }

    /// Retrieve each decoded `RECALL_RESP` frame with its original pagination
    /// fields, source creation times, ingestion clocks and promoting assertions.
    /// The last frame carries the EOS flag.
    pub async fn recall_frames(
        &self,
        request: &RecallRequest,
        options: &CallOptions,
    ) -> Result<Answered<Vec<RecallResponseFrame>>> {
        let frames: Answered<Vec<RecallResponseFrame>> = self
            .streamed(
                Opcode::RecallReq,
                Opcode::RecallResp,
                "RECALL_RESP",
                request,
                options,
            )
            .await?;
        if frames.value.iter().enumerate().any(|(index, frame)| {
            frame.checked_answer.is_some()
                && (index + 1 != frames.value.len()
                    || !frame.is_final
                    || frame.event_result.is_some())
        }) {
            return Err(BrainError::Protocol(
                "a checked answer belongs on a final non-event recall frame".into(),
            ));
        }
        Ok(frames)
    }

    /// Forget a memory (soft tombstone or hard zeroing, per the request).
    pub async fn forget(
        &self,
        request: &ForgetRequest,
        options: &CallOptions,
    ) -> Result<Answered<ForgetResponse>> {
        self.unary(
            Opcode::ForgetReq,
            Opcode::ForgetResp,
            "FORGET_RESP",
            request,
            options,
        )
        .await
    }

    /// Create or reweight an edge between two memories (LINK). Returns
    /// whether the edge already existed (LINK overwrote its weight).
    pub async fn link(
        &self,
        request: &LinkRequest,
        options: &CallOptions,
    ) -> Result<Answered<LinkResponse>> {
        self.unary(
            Opcode::LinkReq,
            Opcode::LinkResp,
            "LINK_RESP",
            request,
            options,
        )
        .await
    }

    /// Remove an edge identified by `(source, kind, target)` (UNLINK).
    /// Idempotent: removing a non-existent edge succeeds with
    /// `removed = false`.
    pub async fn unlink(
        &self,
        request: &UnlinkRequest,
        options: &CallOptions,
    ) -> Result<Answered<UnlinkResponse>> {
        self.unary(
            Opcode::UnlinkReq,
            Opcode::UnlinkResp,
            "UNLINK_RESP",
            request,
            options,
        )
        .await
    }

    /// Plan a path from `start` to `goal` (PLAN), flattening every streamed
    /// frame's `steps` into one ordered list. For the raw streamed frames
    /// (`is_final`, terminal `plan_status`), use [`Self::plan_frames`].
    pub async fn plan(
        &self,
        request: &PlanRequest,
        options: &CallOptions,
    ) -> Result<Answered<Vec<PlanStep>>> {
        let frames = self.plan_frames(request, options).await?;
        Ok(frames.map(|frames| {
            let mut steps = Vec::new();
            for frame in frames {
                steps.extend(frame.steps);
            }
            steps
        }))
    }

    /// Plan a path, returning each decoded PLAN_RESP frame as streamed
    /// (preserving `is_final` and the terminal `plan_status`).
    pub async fn plan_frames(
        &self,
        request: &PlanRequest,
        options: &CallOptions,
    ) -> Result<Answered<Vec<PlanResponseFrame>>> {
        self.streamed(
            Opcode::PlanReq,
            Opcode::PlanResp,
            "PLAN_RESP",
            request,
            options,
        )
        .await
    }

    /// Reason about an observation (REASON), flattening every streamed
    /// frame's `inferences` into one ordered list. For the raw streamed
    /// frames (`is_final`, terminal `reason_status`), use
    /// [`Self::reason_frames`].
    pub async fn reason(
        &self,
        request: &ReasonRequest,
        options: &CallOptions,
    ) -> Result<Answered<Vec<InferenceStep>>> {
        let frames = self.reason_frames(request, options).await?;
        Ok(frames.map(|frames| {
            let mut inferences = Vec::new();
            for frame in frames {
                inferences.extend(frame.inferences);
            }
            inferences
        }))
    }

    /// Reason about an observation, returning each decoded REASON_RESP frame
    /// as streamed (preserving `is_final` and the terminal `reason_status`).
    pub async fn reason_frames(
        &self,
        request: &ReasonRequest,
        options: &CallOptions,
    ) -> Result<Answered<Vec<ReasonResponseFrame>>> {
        self.streamed(
            Opcode::ReasonReq,
            Opcode::ReasonResp,
            "REASON_RESP",
            request,
            options,
        )
        .await
    }

    /// Create a typed entity (ENTITY_CREATE).
    ///
    /// Idempotent by name: creating an entity whose name already exists in
    /// the space returns the existing entity's id rather than a conflict.
    pub async fn create_entity(
        &self,
        request: &EntityCreateRequest,
        options: &CallOptions,
    ) -> Result<Answered<EntityCreateResponse>> {
        self.unary(
            Opcode::EntityCreateReq,
            Opcode::EntityCreateResp,
            "ENTITY_CREATE_RESP",
            request,
            options,
        )
        .await
    }

    /// Replace an entity's name, aliases, and attributes (ENTITY_UPDATE).
    pub async fn update_entity(
        &self,
        request: &EntityUpdateRequest,
        options: &CallOptions,
    ) -> Result<Answered<EntityUpdateResponse>> {
        self.unary(
            Opcode::EntityUpdateReq,
            Opcode::EntityUpdateResp,
            "ENTITY_UPDATE_RESP",
            request,
            options,
        )
        .await
    }

    /// Rename an entity, optionally keeping the old name as an alias
    /// (ENTITY_RENAME).
    pub async fn rename_entity(
        &self,
        request: &EntityRenameRequest,
        options: &CallOptions,
    ) -> Result<Answered<EntityRenameResponse>> {
        self.unary(
            Opcode::EntityRenameReq,
            Opcode::EntityRenameResp,
            "ENTITY_RENAME_RESP",
            request,
            options,
        )
        .await
    }

    /// Merge two entities that are the same real-world thing (ENTITY_MERGE).
    /// Reversible within the returned grace window via [`Self::unmerge_entity`].
    pub async fn merge_entities(
        &self,
        request: &EntityMergeRequest,
        options: &CallOptions,
    ) -> Result<Answered<EntityMergeResponse>> {
        self.unary(
            Opcode::EntityMergeReq,
            Opcode::EntityMergeResp,
            "ENTITY_MERGE_RESP",
            request,
            options,
        )
        .await
    }

    /// Undo a merge within its grace window (ENTITY_UNMERGE).
    pub async fn unmerge_entity(
        &self,
        request: &EntityUnmergeRequest,
        options: &CallOptions,
    ) -> Result<Answered<EntityUnmergeResponse>> {
        self.unary(
            Opcode::EntityUnmergeReq,
            Opcode::EntityUnmergeResp,
            "ENTITY_UNMERGE_RESP",
            request,
            options,
        )
        .await
    }

    /// Retire an entity with an audit reason (ENTITY_TOMBSTONE). Soft: the row
    /// survives but drops out of resolution and traversal.
    pub async fn tombstone_entity(
        &self,
        request: &EntityTombstoneRequest,
        options: &CallOptions,
    ) -> Result<Answered<EntityTombstoneResponse>> {
        self.unary(
            Opcode::EntityTombstoneReq,
            Opcode::EntityTombstoneResp,
            "ENTITY_TOMBSTONE_RESP",
            request,
            options,
        )
        .await
    }

    /// Create a statement (STATEMENT_CREATE). The response reports any
    /// auto-superseded prior statement and the supersession chain root.
    pub async fn create_statement(
        &self,
        request: &StatementCreateRequest,
        options: &CallOptions,
    ) -> Result<Answered<StatementCreateResponse>> {
        self.unary(
            Opcode::StatementCreateReq,
            Opcode::StatementCreateResp,
            "STATEMENT_CREATE_RESP",
            request,
            options,
        )
        .await
    }

    /// Create a relation between two entities (RELATION_CREATE).
    ///
    /// `evidence` must name 1 to 8 active memories in the caller's space;
    /// [`memory_id_bytes`] converts a memory id to its evidence bytes. A
    /// request carrying a non-empty `properties_blob` is refused on an exact
    /// space with `ExactSpaceUnsupported` (`0x004E`); see
    /// [`BrainError::is_unsupported_on_exact_space`].
    pub async fn create_relation(
        &self,
        request: &RelationCreateRequest,
        options: &CallOptions,
    ) -> Result<Answered<RelationCreateResponse>> {
        self.unary(
            Opcode::RelationCreateReq,
            Opcode::RelationCreateResp,
            "RELATION_CREATE_RESP",
            request,
            options,
        )
        .await
    }

    /// Upload a schema document (SCHEMA_UPLOAD). With `dry_run` set the server
    /// validates without applying; the response carries any validation errors
    pub async fn upload_schema(
        &self,
        request: &SchemaUploadRequest,
        options: &CallOptions,
    ) -> Result<Answered<SchemaUploadResponse>> {
        self.unary(
            Opcode::SchemaUploadReq,
            Opcode::SchemaUploadResp,
            "SCHEMA_UPLOAD_RESP",
            request,
            options,
        )
        .await
    }

    /// Fetch one relation by id (RELATION_GET). `follow_supersession` returns
    /// the current chain head when the id has been superseded.
    pub async fn get_relation(
        &self,
        request: &RelationGetRequest,
        options: &CallOptions,
    ) -> Result<Answered<RelationGetResponse>> {
        self.unary(
            Opcode::RelationGetReq,
            Opcode::RelationGetResp,
            "RELATION_GET_RESP",
            request,
            options,
        )
        .await
    }

    /// Revise a relation, keeping both on one chain (RELATION_SUPERSEDE).
    ///
    /// A replacement carrying a non-empty `properties_blob` is refused on an
    /// exact space with `ExactSpaceUnsupported` (`0x004E`); see
    /// [`BrainError::is_unsupported_on_exact_space`].
    pub async fn supersede_relation(
        &self,
        request: &RelationSupersedeRequest,
        options: &CallOptions,
    ) -> Result<Answered<RelationSupersedeResponse>> {
        self.unary(
            Opcode::RelationSupersedeReq,
            Opcode::RelationSupersedeResp,
            "RELATION_SUPERSEDE_RESP",
            request,
            options,
        )
        .await
    }

    /// Soft-retire a relation with a reason (RELATION_TOMBSTONE).
    pub async fn tombstone_relation(
        &self,
        request: &RelationTombstoneRequest,
        options: &CallOptions,
    ) -> Result<Answered<RelationTombstoneResponse>> {
        self.unary(
            Opcode::RelationTombstoneReq,
            Opcode::RelationTombstoneResp,
            "RELATION_TOMBSTONE_RESP",
            request,
            options,
        )
        .await
    }

    /// Multi-hop walk of the relation graph from an entity (RELATION_TRAVERSE),
    /// flattening every streamed frame's `paths`. For the raw frames (with
    /// `truncated` / `total_paths`), use [`Self::traverse_relations_frames`].
    pub async fn traverse_relations(
        &self,
        request: &RelationTraverseRequest,
        options: &CallOptions,
    ) -> Result<Answered<Vec<TraversalPathWire>>> {
        let frames = self.traverse_relations_frames(request, options).await?;
        Ok(frames.map(|frames| {
            let mut paths = Vec::new();
            for frame in frames {
                paths.extend(frame.paths);
            }
            paths
        }))
    }

    /// Traverse the relation graph, returning each decoded RELATION_TRAVERSE
    /// frame.
    pub async fn traverse_relations_frames(
        &self,
        request: &RelationTraverseRequest,
        options: &CallOptions,
    ) -> Result<Answered<Vec<RelationTraverseResponseFrame>>> {
        self.streamed(
            Opcode::RelationTraverseReq,
            Opcode::RelationTraverseResp,
            "RELATION_TRAVERSE_RESP",
            request,
            options,
        )
        .await
    }

    /// Return a query's plan without running it (QUERY_EXPLAIN).
    pub async fn query_explain(
        &self,
        request: &QueryExplainRequest,
        options: &CallOptions,
    ) -> Result<Answered<QueryExplainResponse>> {
        self.unary(
            Opcode::QueryExplainReq,
            Opcode::QueryExplainResp,
            "QUERY_EXPLAIN_RESP",
            request,
            options,
        )
        .await
    }

    /// Run a query and return its per-stage execution trace (QUERY_TRACE).
    pub async fn query_trace(
        &self,
        request: &QueryTraceRequest,
        options: &CallOptions,
    ) -> Result<Answered<QueryTraceResponse>> {
        self.unary(
            Opcode::QueryTraceReq,
            Opcode::QueryTraceResp,
            "QUERY_TRACE_RESP",
            request,
            options,
        )
        .await
    }

    /// Store a pre-computed embedding with its source text and optional
    /// context (ENCODE_VECTOR_DIRECT). The CBOR request also carries any
    /// transaction ID. The trailing raw f32 section carries the vector.
    pub async fn encode_vector_direct(
        &self,
        request: &EncodeVectorDirectRequest,
        options: &CallOptions,
    ) -> Result<Answered<EncodeResponse>> {
        let mut body = to_cbor_bytes(request);
        body.extend_from_slice(&f32_slice_to_le_bytes(&request.vector));
        self.unary_payload(
            Opcode::EncodeVectorDirectReq,
            Opcode::EncodeVectorDirectResp,
            "ENCODE_VECTOR_DIRECT_RESP",
            body,
            options,
            None,
        )
        .await
    }

    /// Materialize a procedural-memory system block (MATERIALIZE_PROCEDURAL).
    pub async fn materialize_procedural(
        &self,
        request: &MaterializeProceduralRequest,
        options: &CallOptions,
    ) -> Result<Answered<MaterializeProceduralResponse>> {
        self.unary(
            Opcode::MaterializeProceduralReq,
            Opcode::MaterializeProceduralResp,
            "MATERIALIZE_PROCEDURAL_RESP",
            request,
            options,
        )
        .await
    }

    /// Introspect the connected shard's live capabilities (GET_CAPABILITIES):
    /// whether the reranker is loaded, which extractor tiers are enabled, the
    /// active user schema namespaces, and the embedding dimensionality.
    pub async fn capabilities(
        &self,
        request: &GetCapabilitiesRequest,
        options: &CallOptions,
    ) -> Result<Answered<GetCapabilitiesResponse>> {
        self.unary(
            Opcode::GetCapabilitiesReq,
            Opcode::GetCapabilitiesResp,
            "GET_CAPABILITIES_RESP",
            request,
            options,
        )
        .await
    }

    /// Read one page of the extractors the effective scope resolves
    /// (EXTRACTOR_LIST), ordered by qualified name: id, namespace, name,
    /// kind, schema version, and creation time. Read-only introspection —
    /// extraction is always-on and cannot be toggled. A page can be short or
    /// empty and still carry a cursor; resume with the returned cursor until
    /// it is empty.
    pub async fn extractor_list(
        &self,
        request: &ExtractorListRequest,
        options: &CallOptions,
    ) -> Result<Answered<ExtractorListResponseFrame>> {
        self.unary(
            Opcode::ExtractorListReq,
            Opcode::ExtractorListResp,
            "EXTRACTOR_LIST_RESP",
            request,
            options,
        )
        .await
    }

    /// Read one page of the entity types the caller's scope resolves
    /// (ENTITY_TYPE_LIST), ordered by type name: the built-ins, the tenant's
    /// declared types, and any the extractor coined — each with the
    /// `entity_type_id` that `ENTITY_CREATE` and `ENTITY_LIST` take. A page
    /// can be short or empty and still carry a cursor; resume with the
    /// returned cursor until it is empty.
    pub async fn entity_type_list(
        &self,
        request: &EntityTypeListRequest,
        options: &CallOptions,
    ) -> Result<Answered<EntityTypeListResponseFrame>> {
        self.unary(
            Opcode::EntityTypeListReq,
            Opcode::EntityTypeListResp,
            "ENTITY_TYPE_LIST_RESP",
            request,
            options,
        )
        .await
    }

    /// Fetch one entity by id (ENTITY_GET).
    pub async fn get_entity(
        &self,
        request: &EntityGetRequest,
        options: &CallOptions,
    ) -> Result<Answered<EntityGetResponse>> {
        self.unary(
            Opcode::EntityGetReq,
            Opcode::EntityGetResp,
            "ENTITY_GET_RESP",
            request,
            options,
        )
        .await
    }

    /// Read the available anatomy of one memory in the effective space.
    /// Request the vector explicitly. A traced read includes scoped source
    /// context, assertion pages and derivation receipts when available.
    /// Missing and foreign memories return NotFound.
    pub async fn memory_inspect(
        &self,
        request: &MemoryInspectRequest,
        options: &CallOptions,
    ) -> Result<Answered<MemoryInspectResponse>> {
        self.unary(
            Opcode::MemoryInspectReq,
            Opcode::MemoryInspectResp,
            "MEMORY_INSPECT_RESP",
            request,
            options,
        )
        .await
    }

    /// Read every row of one traced collection from its first page.
    /// An unavailable assertion set or receipt stage yields an empty vector.
    pub async fn memory_inspect_all<T>(
        &self,
        request: &MemoryInspectRequest,
        collection: InspectCollection<T>,
        options: &CallOptions,
    ) -> Result<Vec<T>> {
        if request
            .cursors
            .as_ref()
            .is_some_and(|cursors| !cursors.is_empty())
        {
            return Err(BrainError::Protocol(
                "inspect read-all requires the first page".into(),
            ));
        }
        let mut request = request.clone();
        request.trace = true;
        let mut rows = Vec::new();
        let mut seen = HashSet::new();
        let mut total = None;
        loop {
            let response = self.memory_inspect(&request, options).await?.value;
            if response.memory_id != request.memory_id {
                return Err(BrainError::Protocol(
                    "inspect returned another memory".into(),
                ));
            }
            let page = response
                .assertion_inspect
                .and_then(|view| collection.take_page(view));
            let Some(page) = page else {
                return if total.is_none() {
                    Ok(rows)
                } else {
                    Err(BrainError::Protocol(
                        "inspect collection disappeared during paging".into(),
                    ))
                };
            };
            let next = page.next();
            let count = rows.len() + page.rows().len();
            let page_total = page.total();
            let expected = *total.get_or_insert(page_total);
            if page_total != expected
                || (next.is_none() && count != expected as usize)
                || next.is_some_and(|cursor| count >= expected as usize || !seen.insert(cursor))
            {
                return Err(BrainError::Protocol(
                    "inspect page made no progress or changed its total".into(),
                ));
            }
            rows.extend(page.into_rows());
            let Some(cursor) = next else { return Ok(rows) };
            request.cursors = Some(BTreeMap::from([(collection.key(), cursor)]));
        }
    }

    /// Resolve a candidate name to an entity (ENTITY_RESOLVE). The server
    /// currently requires `entity_type_hint != 0` and resolves by exact
    /// canonical name; `allow_create` lets it mint a new entity on a miss.
    pub async fn resolve_entity(
        &self,
        request: &EntityResolveRequest,
        options: &CallOptions,
    ) -> Result<Answered<EntityResolveResponse>> {
        self.unary(
            Opcode::EntityResolveReq,
            Opcode::EntityResolveResp,
            "ENTITY_RESOLVE_RESP",
            request,
            options,
        )
        .await
    }

    /// Fetch one statement by id (STATEMENT_GET). With `follow_supersession`
    /// set, the server may redirect to the current entry in the chain.
    pub async fn get_statement(
        &self,
        request: &StatementGetRequest,
        options: &CallOptions,
    ) -> Result<Answered<StatementGetResponse>> {
        self.unary(
            Opcode::StatementGetReq,
            Opcode::StatementGetResp,
            "STATEMENT_GET_RESP",
            request,
            options,
        )
        .await
    }

    /// Fetch one schema version (SCHEMA_GET). `version == 0` selects the active
    /// version.
    pub async fn get_schema(
        &self,
        request: &SchemaGetRequest,
        options: &CallOptions,
    ) -> Result<Answered<SchemaGetResponse>> {
        self.unary(
            Opcode::SchemaGetReq,
            Opcode::SchemaGetResp,
            "SCHEMA_GET_RESP",
            request,
            options,
        )
        .await
    }

    /// Validate a schema document without persisting it (SCHEMA_VALIDATE).
    pub async fn validate_schema(
        &self,
        request: &SchemaValidateRequest,
        options: &CallOptions,
    ) -> Result<Answered<SchemaValidateResponse>> {
        self.unary(
            Opcode::SchemaValidateReq,
            Opcode::SchemaValidateResp,
            "SCHEMA_VALIDATE_RESP",
            request,
            options,
        )
        .await
    }

    /// Replace a namespace's schema wholesale (SCHEMA_REPLACE).
    ///
    /// DESTRUCTIVE. Every declared row in the namespace is dropped before the
    /// new document lands; entities whose type disappears survive as orphans,
    /// readable as plain memories but no longer enriched from the typed-graph
    /// tables. Use [`Self::upload_schema`] for the additive, versioned path —
    /// this is the one you reach for when the shape itself is wrong.
    ///
    /// `force_drop_existing` MUST be `true`; the server rejects `false` with
    /// `InvalidRequest`. The SDK does not default it, so the destructive
    /// intent is written at the call site.
    pub async fn replace_schema(
        &self,
        request: &SchemaReplaceRequest,
        options: &CallOptions,
    ) -> Result<Answered<SchemaReplaceResponse>> {
        self.unary(
            Opcode::SchemaReplaceReq,
            Opcode::SchemaReplaceResp,
            "SCHEMA_REPLACE_RESP",
            request,
            options,
        )
        .await
    }

    /// Drop a single declared predicate or relation_type (SCHEMA_DROP).
    ///
    /// The surgical counterpart to [`Self::replace_schema`]: it narrows the
    /// active schema by one type rather than swapping the whole namespace.
    /// Existing rows on the dropped type survive as orphans, readable as plain
    /// memories but no longer enriched from the typed-graph tables.
    ///
    /// `force` is required only when the target still has live rows; the server
    /// rejects `false` in that case with `Conflict` and mutates nothing. The
    /// SDK does not default it, so the destructive intent is written at the
    /// call site.
    pub async fn drop_schema(
        &self,
        request: &SchemaDropRequest,
        options: &CallOptions,
    ) -> Result<Answered<SchemaDropResponse>> {
        self.unary(
            Opcode::SchemaDropReq,
            Opcode::SchemaDropResp,
            "SCHEMA_DROP_RESP",
            request,
            options,
        )
        .await
    }

    /// Register (or replace) this namespace's own LLM provider key.
    ///
    /// Brain's extraction stage calls an LLM, and under bring-your-own-key
    /// that call bills to the key registered here. A deployment holds no
    /// provider credential of its own, so this is what makes extraction able
    /// to run for a namespace — and until one is
    /// registered, ENCODE is refused with `LlmCredentialMissing`.
    ///
    /// The SDK refuses this request before sending unless the connection uses
    /// TLS (including mTLS) or the connected peer is loopback. The server seals
    /// the key on arrival and returns a display fingerprint.
    /// With `api_key` omitted only the model changes; a keyless request that
    /// would register a credential or change its dialect, label or Base URL
    /// fails with `LlmCredentialBaseUrlKeyRequired`.
    /// The HTTP credential-test route is an edge convenience; the wire
    /// protocol intentionally has no probe opcode.
    pub async fn put_llm_credential(
        &self,
        request: &LlmCredentialPutRequest,
        options: &CallOptions,
    ) -> Result<Answered<LlmCredentialPutResponse>> {
        if !self.confidentiality.allows_provider_keys() {
            return Err(BrainError::InsecureTransport);
        }
        self.unary(
            Opcode::LlmCredentialPutReq,
            Opcode::LlmCredentialPutResp,
            "LLM_CREDENTIAL_PUT_RESP",
            request,
            options,
        )
        .await
    }

    /// What this namespace has installed.
    ///
    /// Answers with the provider, the model and a display fingerprint, and
    /// never with anything a key can be rebuilt from. `credential` is `None`
    /// until the namespace registers one.
    pub async fn get_llm_credential(
        &self,
        request: &LlmCredentialGetRequest,
        options: &CallOptions,
    ) -> Result<Answered<LlmCredentialGetResponse>> {
        self.unary(
            Opcode::LlmCredentialGetReq,
            Opcode::LlmCredentialGetResp,
            "LLM_CREDENTIAL_GET_RESP",
            request,
            options,
        )
        .await
    }

    /// Revoke this namespace's key.
    ///
    /// Reports whether anything was removed rather than always succeeding, so
    /// a caller revoking during an incident can tell "revoked" from "there was
    /// nothing there".
    pub async fn delete_llm_credential(
        &self,
        request: &LlmCredentialDeleteRequest,
        options: &CallOptions,
    ) -> Result<Answered<LlmCredentialDeleteResponse>> {
        self.unary(
            Opcode::LlmCredentialDeleteReq,
            Opcode::LlmCredentialDeleteResp,
            "LLM_CREDENTIAL_DELETE_RESP",
            request,
            options,
        )
        .await
    }

    /// Exercise the registered key against its provider.
    ///
    /// Returns an outcome rather than failing: a key the provider rejects is a
    /// *successful* verification that says the key is bad. Worth calling right
    /// after registering one — the alternative first signal of a bad key is
    /// thin recall, several derivation stages later, where nobody is looking.
    /// A namespace with no credential fails with `LlmCredentialMissing`.
    pub async fn verify_llm_credential(
        &self,
        request: &LlmCredentialVerifyRequest,
        options: &CallOptions,
    ) -> Result<Answered<LlmCredentialVerifyResponse>> {
        self.unary(
            Opcode::LlmCredentialVerifyReq,
            Opcode::LlmCredentialVerifyResp,
            "LLM_CREDENTIAL_VERIFY_RESP",
            request,
            options,
        )
        .await
    }

    /// Register or replace this namespace's **embedding** key, which is a
    /// different key from the LLM one and the one every write and every
    /// semantic read bills to.
    ///
    /// The request names a provider and nothing else: the operator's registry
    /// entry fixes the model, its width and its vector space. A tenant cannot
    /// bring a model, because a shard's indexes are shared by every tenant on
    /// it and hold vectors from exactly one. The SDK refuses this request before
    /// sending unless the connection uses TLS (including mTLS) or the connected
    /// peer is loopback. The server also checks that the named provider's vector
    /// space matches the shard's.
    pub async fn put_embed_credential(
        &self,
        request: &EmbedCredentialPutRequest,
        options: &CallOptions,
    ) -> Result<Answered<EmbedCredentialPutResponse>> {
        if !self.confidentiality.allows_provider_keys() {
            return Err(BrainError::InsecureTransport);
        }
        self.unary(
            Opcode::EmbedCredentialPutReq,
            Opcode::EmbedCredentialPutResp,
            "EMBED_CREDENTIAL_PUT_RESP",
            request,
            options,
        )
        .await
    }

    /// What embedding credential this namespace resolves.
    ///
    /// Answers with the provider, the model, the vector space and a display
    /// fingerprint, and never with anything a key can be rebuilt from.
    /// `inherited` tells an owned credential from one resolved off the
    /// namespace base, which is what a caller needs before deciding whether
    /// removing it affects other spaces.
    pub async fn get_embed_credential(
        &self,
        request: &EmbedCredentialGetRequest,
        options: &CallOptions,
    ) -> Result<Answered<EmbedCredentialGetResponse>> {
        self.unary(
            Opcode::EmbedCredentialGetReq,
            Opcode::EmbedCredentialGetResp,
            "EMBED_CREDENTIAL_GET_RESP",
            request,
            options,
        )
        .await
    }

    /// Revoke this namespace's embedding key.
    ///
    /// Reports whether anything was removed rather than always succeeding, so
    /// a caller revoking during an incident can tell "revoked" from "there was
    /// nothing there".
    pub async fn delete_embed_credential(
        &self,
        request: &EmbedCredentialDeleteRequest,
        options: &CallOptions,
    ) -> Result<Answered<EmbedCredentialDeleteResponse>> {
        self.unary(
            Opcode::EmbedCredentialDeleteReq,
            Opcode::EmbedCredentialDeleteResp,
            "EMBED_CREDENTIAL_DELETE_RESP",
            request,
            options,
        )
        .await
    }

    /// Client-initiated liveness probe (PING → PONG).
    ///
    /// Distinct from the server's idle-timer SERVER_PING keepalive, which the
    /// mux auto-answers with CLIENT_PONG: this is an on-demand round-trip whose
    /// PONG routes back by stream id through the normal unary path.
    /// `client_timestamp_unix_nanos` defaults to the current wall clock when
    /// `None`; the PONG echoes it back alongside the server's timestamp, so the
    /// caller can measure RTT.
    pub async fn ping(&self, client_timestamp_unix_nanos: Option<u64>) -> Result<PongResponse> {
        let ts = client_timestamp_unix_nanos.unwrap_or_else(|| {
            // Saturating rather than `as`: nanos since the epoch is a u128 and
            // the cast would silently wrap. A clock before the epoch, or past
            // u64 nanos (year 2554), yields a clamped stamp instead of a
            // nonsense one — this is an RTT marker the server echoes back, so
            // a clamped value is harmless and a wrapped one is misleading.
            SystemTime::now()
                .duration_since(UNIX_EPOCH)
                .map_or(0, |d| u64::try_from(d.as_nanos()).unwrap_or(u64::MAX))
        });
        let request = PingRequest {
            client_timestamp_unix_nanos: ts,
        };
        // Connection-level, so stream 0 — NOT the unary path, which allocates
        // an odd op-stream id. Brain classifies PING/PONG alongside
        // HELLO/AUTH/BYE and answers anything else with
        // `connection-level opcode requires stream_id = 0`, so the unary form
        // this used to take could never complete a round trip.
        let mut frames = self
            .conn
            .request_on_connection(Opcode::Ping, to_cbor_bytes(&request))
            .await?;
        if frames.len() != 1 {
            return Err(BrainError::Protocol(format!(
                "expected a single PONG frame, got {}",
                frames.len()
            )));
        }
        let frame = frames.remove(0);
        if frame.opcode != Opcode::Pong as u16 {
            return Err(BrainError::Protocol(format!(
                "expected PONG ({:#06x}), got {:#06x}",
                Opcode::Pong as u16,
                frame.opcode
            )));
        }
        Ok(from_cbor_bytes(&frame.payload)?)
    }

    /// Cancel an in-flight stream (CANCEL_STREAM).
    ///
    /// `target_stream_id` is the id of the stream to stop — take it from the
    /// frames a streaming call is yielding (`*_frames` methods expose
    /// `stream_id`). The request travels on its OWN stream id, so it does not
    /// queue behind the frames it is cancelling; the server replies
    /// `CANCEL_STREAM_ACK` and stops emitting for the target.
    ///
    /// This is why it cannot use the `unary` helper's request/response pairing
    /// on a single stream: the acknowledgement and the cancelled stream are
    /// deliberately different streams.
    ///
    /// Cancelling a stream that already finished is not an error — the server
    /// acknowledges it regardless, so a racing consumer does not have to
    /// coordinate with the reader loop.
    pub async fn cancel_stream(
        &self,
        target_stream_id: u32,
        reason: CancellationReason,
    ) -> Result<CancelStreamAck> {
        let request = CancelStreamRequest {
            target_stream_id,
            reason,
        };
        let frame = self
            .conn
            .request_one(Opcode::CancelStream, to_cbor_bytes(&request))
            .await?;
        Self::expect_opcode(&frame, Opcode::CancelStreamAck, "CANCEL_STREAM_ACK")?;
        Ok(from_cbor_bytes(&frame.payload)?)
    }

    /// List entities (ENTITY_LIST), flattening every streamed frame's `items`
    /// into one ordered list. For the raw streamed frames (cursors, cumulative
    /// counts, `is_final`), use [`Self::list_entities_frames`].
    pub async fn list_entities(
        &self,
        request: &EntityListRequest,
        options: &CallOptions,
    ) -> Result<Answered<Vec<EntityListItem>>> {
        let frames = self.list_entities_frames(request, options).await?;
        Ok(frames.map(|frames| {
            let mut items = Vec::new();
            for frame in frames {
                items.extend(frame.items);
            }
            items
        }))
    }

    /// List entities, returning each decoded ENTITY_LIST_RESP frame as streamed
    /// (preserving `next_cursor`, `cumulative_count`, `is_final`).
    pub async fn list_entities_frames(
        &self,
        request: &EntityListRequest,
        options: &CallOptions,
    ) -> Result<Answered<Vec<EntityListResponseFrame>>> {
        self.streamed(
            Opcode::EntityListReq,
            Opcode::EntityListResp,
            "ENTITY_LIST_RESP",
            request,
            options,
        )
        .await
    }

    /// Search memories in the effective space in creation order.
    /// Resume with the returned cursor even when the page contains no items.
    pub async fn memory_list(
        &self,
        request: &MemoryListRequest,
        options: &CallOptions,
    ) -> Result<Answered<MemoryListResponseFrame>> {
        self.unary(
            Opcode::MemoryListReq,
            Opcode::MemoryListResp,
            "MEMORY_LIST_RESP",
            request,
            options,
        )
        .await
    }

    /// Read one memory and its durable pipeline in the effective space.
    pub async fn memory_get(
        &self,
        request: &MemoryGetRequest,
        options: &CallOptions,
    ) -> Result<Answered<MemoryGetResponse>> {
        self.unary(
            Opcode::MemoryGetReq,
            Opcode::MemoryGetResp,
            "MEMORY_GET_RESP",
            request,
            options,
        )
        .await
    }

    /// Find similar memories in the effective space using the target's stored embedding.
    pub async fn memory_similar(
        &self,
        request: &MemorySimilarRequest,
        options: &CallOptions,
    ) -> Result<Answered<MemorySimilarResponse>> {
        self.unary(
            Opcode::MemorySimilarReq,
            Opcode::MemorySimilarResp,
            "MEMORY_SIMILAR_RESP",
            request,
            options,
        )
        .await
    }

    /// Read a page of durable changes to a memory in the effective space.
    pub async fn memory_history(
        &self,
        request: &MemoryHistoryRequest,
        options: &CallOptions,
    ) -> Result<Answered<MemoryHistoryResponse>> {
        self.unary(
            Opcode::MemoryHistoryReq,
            Opcode::MemoryHistoryResp,
            "MEMORY_HISTORY_RESP",
            request,
            options,
        )
        .await
    }

    /// Read grouped related memories in the effective space.
    pub async fn memory_related(
        &self,
        request: &MemoryRelatedRequest,
        options: &CallOptions,
    ) -> Result<Answered<MemoryRelatedResponse>> {
        self.unary(
            Opcode::MemoryRelatedReq,
            Opcode::MemoryRelatedResp,
            "MEMORY_RELATED_RESP",
            request,
            options,
        )
        .await
    }

    /// Replace a memory in the effective space with a new memory.
    pub async fn memory_supersede(
        &self,
        request: &MemorySupersedeRequest,
        options: &CallOptions,
    ) -> Result<Answered<MemorySupersedeResponse>> {
        self.unary(
            Opcode::MemorySupersedeReq,
            Opcode::MemorySupersedeResp,
            "MEMORY_SUPERSEDE_RESP",
            request,
            options,
        )
        .await
    }

    /// Restore a soft-forgotten memory in the effective space.
    pub async fn restore(
        &self,
        request: &RestoreRequest,
        options: &CallOptions,
    ) -> Result<Answered<RestoreResponse>> {
        self.unary(
            Opcode::RestoreReq,
            Opcode::RestoreResp,
            "RESTORE_RESP",
            request,
            options,
        )
        .await
    }

    /// Request extraction for one memory in the effective space.
    pub async fn reextract(
        &self,
        request: &ReextractRequest,
        options: &CallOptions,
    ) -> Result<Answered<ReextractResponse>> {
        self.unary(
            Opcode::ReextractReq,
            Opcode::ReextractResp,
            "REEXTRACT_RESP",
            request,
            options,
        )
        .await
    }

    /// Record the caller's verdicts on recalled memories in the effective
    /// space. Memories absent from the space come back in `unknown`; a
    /// repeat with the same idempotency key counts once.
    pub async fn memory_feedback(
        &self,
        request: &MemoryFeedbackRequest,
        options: &CallOptions,
    ) -> Result<Answered<MemoryFeedbackResponse>> {
        self.unary(
            Opcode::MemoryFeedbackReq,
            Opcode::MemoryFeedbackResp,
            "MEMORY_FEEDBACK_RESP",
            request,
            options,
        )
        .await
    }

    /// Read one page of the speaker names live memories in the effective
    /// space carry. Resume with the returned cursor until it is empty.
    pub async fn memory_speakers(
        &self,
        request: &MemorySpeakersRequest,
        options: &CallOptions,
    ) -> Result<Answered<MemorySpeakersResponse>> {
        self.unary(
            Opcode::MemorySpeakersReq,
            Opcode::MemorySpeakersResp,
            "MEMORY_SPEAKERS_RESP",
            request,
            options,
        )
        .await
    }

    /// Export the caller's typed graph (GRAPH_FETCH), flattening every streamed
    /// frame's nodes + edges into two ordered lists. Nodes/edges may repeat
    /// across pages (completeness, not disjointness) — dedup by id if needed.
    /// For the raw streamed frames (cursors, `is_final`), use
    /// [`Self::graph_fetch_frames`].
    pub async fn graph_fetch(
        &self,
        request: &GraphFetchRequest,
        options: &CallOptions,
    ) -> Result<Answered<(Vec<GraphNode>, Vec<GraphEdge>)>> {
        let frames = self.graph_fetch_frames(request, options).await?;
        Ok(frames.map(|frames| {
            let mut nodes = Vec::new();
            let mut edges = Vec::new();
            for frame in frames {
                nodes.extend(frame.nodes);
                edges.extend(frame.edges);
            }
            (nodes, edges)
        }))
    }

    /// Export the typed graph, returning each decoded GRAPH_FETCH_RESP frame as
    /// streamed (preserving `next_cursor`, `is_final`).
    pub async fn graph_fetch_frames(
        &self,
        request: &GraphFetchRequest,
        options: &CallOptions,
    ) -> Result<Answered<Vec<GraphFetchResponseFrame>>> {
        self.streamed(
            Opcode::GraphFetchReq,
            Opcode::GraphFetchResp,
            "GRAPH_FETCH_RESP",
            request,
            options,
        )
        .await
    }

    /// List statements (STATEMENT_LIST), flattening every streamed frame's
    /// `items`. For the raw frames, use [`Self::list_statements_frames`].
    pub async fn list_statements(
        &self,
        request: &StatementListRequest,
        options: &CallOptions,
    ) -> Result<Answered<Vec<StatementView>>> {
        let frames = self.list_statements_frames(request, options).await?;
        Ok(frames.map(|frames| {
            let mut items = Vec::new();
            for frame in frames {
                items.extend(frame.items);
            }
            items
        }))
    }

    /// List statements, returning each decoded STATEMENT_LIST_RESP frame.
    pub async fn list_statements_frames(
        &self,
        request: &StatementListRequest,
        options: &CallOptions,
    ) -> Result<Answered<Vec<StatementListResponseFrame>>> {
        self.streamed(
            Opcode::StatementListReq,
            Opcode::StatementListResp,
            "STATEMENT_LIST_RESP",
            request,
            options,
        )
        .await
    }

    /// Replace a statement with a revised one (STATEMENT_SUPERSEDE), keeping
    /// both on the same chain so history is preserved.
    pub async fn supersede_statement(
        &self,
        request: &StatementSupersedeRequest,
        options: &CallOptions,
    ) -> Result<Answered<StatementSupersedeResponse>> {
        self.unary(
            Opcode::StatementSupersedeReq,
            Opcode::StatementSupersedeResp,
            "STATEMENT_SUPERSEDE_RESP",
            request,
            options,
        )
        .await
    }

    /// Retire a statement with a coded reason (STATEMENT_TOMBSTONE). Soft and
    /// recoverable.
    pub async fn tombstone_statement(
        &self,
        request: &StatementTombstoneRequest,
        options: &CallOptions,
    ) -> Result<Answered<StatementTombstoneResponse>> {
        self.unary(
            Opcode::StatementTombstoneReq,
            Opcode::StatementTombstoneResp,
            "STATEMENT_TOMBSTONE_RESP",
            request,
            options,
        )
        .await
    }

    /// Assert a statement was wrong (STATEMENT_RETRACT). Unlike a tombstone,
    /// retraction schedules a hard-zero so a genuine mistake gets scrubbed.
    pub async fn retract_statement(
        &self,
        request: &StatementRetractRequest,
        options: &CallOptions,
    ) -> Result<Answered<StatementRetractResponse>> {
        self.unary(
            Opcode::StatementRetractReq,
            Opcode::StatementRetractResp,
            "STATEMENT_RETRACT_RESP",
            request,
            options,
        )
        .await
    }

    /// Close a contested cell in favour of one claim
    /// (STATEMENT_RESOLVE_CONFLICT). Every other contesting claim is
    /// superseded by the survivor and the survivor becomes current again.
    ///
    /// The cell is read from the survivor's own row, so a caller cannot name
    /// a claim in one cell and close another. Needs the `RESOLVE` capability
    /// **and** a trust tier at least the highest present in the contest, so a
    /// connection whose `can_resolve` is set can still be refused a
    /// particular contest.
    pub async fn resolve_statement_conflict(
        &self,
        request: &StatementResolveConflictRequest,
        options: &CallOptions,
    ) -> Result<Answered<StatementResolveConflictResponse>> {
        self.unary(
            Opcode::StatementResolveConflictReq,
            Opcode::StatementResolveConflictResp,
            "STATEMENT_RESOLVE_CONFLICT_RESP",
            request,
            options,
        )
        .await
    }

    /// Declare a claim's interval never to have been valid (STATEMENT_VOID).
    ///
    /// "Was never true", which is a different end from "stopped being true":
    /// the interval is excluded from every world-time read rather than dated,
    /// and every `valid_to` the voided claim imposed on the claims it beat is
    /// given back. Same gate as [`Self::resolve_statement_conflict`].
    pub async fn void_statement(
        &self,
        request: &StatementVoidRequest,
        options: &CallOptions,
    ) -> Result<Answered<StatementVoidResponse>> {
        self.unary(
            Opcode::StatementVoidReq,
            Opcode::StatementVoidResp,
            "STATEMENT_VOID_RESP",
            request,
            options,
        )
        .await
    }

    /// Change the provenance tier a claim carries (STATEMENT_RETIER).
    ///
    /// A tier is immutable once written, so this is the only way to move one
    /// — otherwise rewriting a claim would become an upgrade path. Two
    /// bounds: the currency-moving gate, and a target tier no higher than the
    /// acting identity's own.
    pub async fn retier_statement(
        &self,
        request: &StatementRetierRequest,
        options: &CallOptions,
    ) -> Result<Answered<StatementRetierResponse>> {
        self.unary(
            Opcode::StatementRetierReq,
            Opcode::StatementRetierResp,
            "STATEMENT_RETIER_RESP",
            request,
            options,
        )
        .await
    }

    /// Walk a claim's full version chain (STATEMENT_HISTORY), flattening every
    /// streamed frame's `items`. For the raw frames, use
    /// [`Self::statement_history_frames`].
    pub async fn statement_history(
        &self,
        request: &StatementHistoryRequest,
        options: &CallOptions,
    ) -> Result<Answered<Vec<StatementView>>> {
        let frames = self.statement_history_frames(request, options).await?;
        Ok(frames.map(|frames| {
            let mut items = Vec::new();
            for frame in frames {
                items.extend(frame.items);
            }
            items
        }))
    }

    /// Walk a claim's version chain, returning each decoded STATEMENT_HISTORY
    /// frame (with `total_versions` / `is_final`).
    pub async fn statement_history_frames(
        &self,
        request: &StatementHistoryRequest,
        options: &CallOptions,
    ) -> Result<Answered<Vec<StatementHistoryResponseFrame>>> {
        self.streamed(
            Opcode::StatementHistoryReq,
            Opcode::StatementHistoryResp,
            "STATEMENT_HISTORY_RESP",
            request,
            options,
        )
        .await
    }

    /// List relations originating from an entity (RELATION_LIST_FROM),
    /// flattening every streamed frame's `items`. For the raw frames, use
    /// [`Self::list_relations_from_frames`].
    pub async fn list_relations_from(
        &self,
        request: &RelationListFromRequest,
        options: &CallOptions,
    ) -> Result<Answered<Vec<RelationView>>> {
        let frames = self.list_relations_from_frames(request, options).await?;
        Ok(frames.map(|frames| {
            let mut items = Vec::new();
            for frame in frames {
                items.extend(frame.items);
            }
            items
        }))
    }

    /// List relations from an entity, returning each decoded
    /// RELATION_LIST_FROM_RESP frame.
    pub async fn list_relations_from_frames(
        &self,
        request: &RelationListFromRequest,
        options: &CallOptions,
    ) -> Result<Answered<Vec<RelationListFromResponseFrame>>> {
        self.streamed(
            Opcode::RelationListFromReq,
            Opcode::RelationListFromResp,
            "RELATION_LIST_FROM_RESP",
            request,
            options,
        )
        .await
    }

    /// List relations pointing to an entity (RELATION_LIST_TO), flattening every
    /// streamed frame's `items`. For the raw frames, use
    /// [`Self::list_relations_to_frames`].
    pub async fn list_relations_to(
        &self,
        request: &RelationListToRequest,
        options: &CallOptions,
    ) -> Result<Answered<Vec<RelationView>>> {
        let frames = self.list_relations_to_frames(request, options).await?;
        Ok(frames.map(|frames| {
            let mut items = Vec::new();
            for frame in frames {
                items.extend(frame.items);
            }
            items
        }))
    }

    /// List relations to an entity, returning each decoded
    /// RELATION_LIST_TO_RESP frame.
    pub async fn list_relations_to_frames(
        &self,
        request: &RelationListToRequest,
        options: &CallOptions,
    ) -> Result<Answered<Vec<RelationListToResponseFrame>>> {
        self.streamed(
            Opcode::RelationListToReq,
            Opcode::RelationListToResp,
            "RELATION_LIST_TO_RESP",
            request,
            options,
        )
        .await
    }

    /// List schema versions in a namespace (SCHEMA_LIST), flattening every
    /// streamed frame's `items`. For the raw frames, use
    /// [`Self::list_schemas_frames`].
    pub async fn list_schemas(
        &self,
        request: &SchemaListRequest,
        options: &CallOptions,
    ) -> Result<Answered<Vec<SchemaListItemWire>>> {
        let frames = self.list_schemas_frames(request, options).await?;
        Ok(frames.map(|frames| {
            let mut items = Vec::new();
            for frame in frames {
                items.extend(frame.items);
            }
            items
        }))
    }

    /// List schema versions, returning each decoded SCHEMA_LIST_RESP frame.
    pub async fn list_schemas_frames(
        &self,
        request: &SchemaListRequest,
        options: &CallOptions,
    ) -> Result<Answered<Vec<SchemaListResponseFrame>>> {
        self.streamed(
            Opcode::SchemaListReq,
            Opcode::SchemaListResp,
            "SCHEMA_LIST_RESP",
            request,
            options,
        )
        .await
    }

    /// Begin a transaction (TXN_BEGIN). The client mints `txn_id`; subsequent
    /// writes carry it to enroll in the transaction until commit or abort.
    pub async fn txn_begin(
        &self,
        request: &TxnBeginRequest,
        options: &CallOptions,
    ) -> Result<Answered<TxnBeginResponse>> {
        self.unary(
            Opcode::TxnBegin,
            Opcode::TxnBeginResp,
            "TXN_BEGIN_RESP",
            request,
            options,
        )
        .await
    }

    /// Commit a transaction (TXN_COMMIT). The response reports how many
    /// operations were applied.
    pub async fn txn_commit(
        &self,
        request: &TxnCommitRequest,
        options: &CallOptions,
    ) -> Result<Answered<TxnCommitResponse>> {
        self.unary(
            Opcode::TxnCommit,
            Opcode::TxnCommitResp,
            "TXN_COMMIT_RESP",
            request,
            options,
        )
        .await
    }

    /// Abort a transaction (TXN_ABORT), discarding its buffered operations.
    pub async fn txn_abort(
        &self,
        request: &TxnAbortRequest,
        options: &CallOptions,
    ) -> Result<Answered<TxnAbortResponse>> {
        self.unary(
            Opcode::TxnAbort,
            Opcode::TxnAbortResp,
            "TXN_ABORT_RESP",
            request,
            options,
        )
        .await
    }

    /// Provision the caller's effective space (SPACE_CREATE), creating its
    /// namespace when that is new. Idempotent: a create for an existing space
    /// returns the existing row with `created = false`.
    ///
    /// Required before any read or write in the space: until then every one
    /// is refused with `InvalidArgument` (`0x0040`); see
    /// [`BrainError::is_space_not_found`].
    pub async fn create_space(
        &self,
        request: &SpaceCreateRequest,
        options: &CallOptions,
    ) -> Result<Answered<SpaceCreateResponse>> {
        self.unary(
            Opcode::SpaceCreateReq,
            Opcode::SpaceCreateResp,
            "SPACE_CREATE_RESP",
            request,
            options,
        )
        .await
    }

    /// Read one page of the caller's namespace's spaces (SPACE_LIST).
    /// `cross_shard_complete` is `false` while the listing covers only the
    /// caller's shard. A page can be short or empty and still carry a cursor;
    /// resume with the returned cursor until it is empty.
    pub async fn list_spaces(
        &self,
        request: &SpaceListRequest,
        options: &CallOptions,
    ) -> Result<Answered<SpaceListResponse>> {
        self.unary(
            Opcode::SpaceListReq,
            Opcode::SpaceListResp,
            "SPACE_LIST_RESP",
            request,
            options,
        )
        .await
    }

    /// Erase the caller's effective space and every row under it
    /// (SPACE_DELETE). Hard/immediate GDPR erasure.
    pub async fn delete_space(
        &self,
        request: &SpaceDeleteRequest,
        options: &CallOptions,
    ) -> Result<Answered<SpaceDeleteResponse>> {
        self.unary(
            Opcode::SpaceDeleteReq,
            Opcode::SpaceDeleteResp,
            "SPACE_DELETE_RESP",
            request,
            options,
        )
        .await
    }

    /// Provision a session under the caller's effective space explicitly
    /// (SESSION_CREATE). Idempotent.
    pub async fn create_session(
        &self,
        request: &SessionCreateRequest,
        options: &CallOptions,
    ) -> Result<Answered<SessionCreateResponse>> {
        self.unary(
            Opcode::SessionCreateReq,
            Opcode::SessionCreateResp,
            "SESSION_CREATE_RESP",
            request,
            options,
        )
        .await
    }

    /// Read one session in the effective space.
    pub async fn session_get(
        &self,
        request: &SessionGetRequest,
        options: &CallOptions,
    ) -> Result<Answered<SessionView>> {
        self.unary(
            Opcode::SessionGetReq,
            Opcode::SessionGetResp,
            "SESSION_GET_RESP",
            request,
            options,
        )
        .await
    }

    /// Read one page of one space's sessions, most recently active first
    /// (SESSION_LIST). A first-class end-user feature — the client's session
    /// picker reads this. A page can be short or empty and still carry a
    /// cursor; resume with the returned cursor until it is empty.
    pub async fn list_sessions(
        &self,
        request: &SessionListRequest,
        options: &CallOptions,
    ) -> Result<Answered<SessionListResponse>> {
        self.unary(
            Opcode::SessionListReq,
            Opcode::SessionListResp,
            "SESSION_LIST_RESP",
            request,
            options,
        )
        .await
    }

    /// Delete a session's memories + graph rows (SESSION_DELETE). Soft by
    /// default (7-day grace); `hard = true` zeroes immediately. The default
    /// session (`session_id = 0`) is non-deletable.
    pub async fn delete_session(
        &self,
        request: &SessionDeleteRequest,
        options: &CallOptions,
    ) -> Result<Answered<SessionDeleteResponse>> {
        self.unary(
            Opcode::SessionDeleteReq,
            Opcode::SessionDeleteResp,
            "SESSION_DELETE_RESP",
            request,
            options,
        )
        .await
    }

    /// Open a long-lived change-feed subscription (SUBSCRIBE). Returns a
    /// [`Subscription`] handle the caller drains with `next().await`; call
    /// `unsubscribe().await` for a clean teardown. The server pushes
    /// `SUBSCRIBE_EVENT` frames until the subscription is torn down, so this
    /// does not block on a single response.
    pub async fn subscribe(
        &self,
        request: &SubscribeRequest,
        options: &CallOptions,
    ) -> Result<Answered<Subscription<BrainStream>>> {
        self.conn.subscribe(request, options).await
    }

    /// Send a CBOR-encoded request and decode every streamed response frame up
    /// to and including EOS, asserting each frame's opcode. The shape every
    /// LIST verb's `*_frames` method shares (mirrors [`Self::recall_frames`]).
    async fn streamed<Req: serde::Serialize, T: serde::de::DeserializeOwned>(
        &self,
        request_opcode: Opcode,
        response_opcode: Opcode,
        name: &str,
        request: &Req,
        options: &CallOptions,
    ) -> Result<Answered<Vec<T>>> {
        let payload = options.encode(request_opcode, to_cbor_bytes(request))?;
        let frames = self.conn.request(request_opcode, payload).await?;
        let mut out = Vec::with_capacity(frames.len());
        let mut frames = frames.into_iter();
        let first = frames
            .next()
            .ok_or_else(|| BrainError::Protocol("missing opening response".into()))?;
        Self::expect_opcode(&first, response_opcode, name)?;
        let (envelope, body) = ResponseEnvelope::decode_prefix(&first.payload)?;
        out.push(from_cbor_bytes(body)?);
        for frame in frames {
            Self::expect_opcode(&frame, response_opcode, name)?;
            let (_, body) = ResponseEnvelope::decode_prefix(&frame.payload)?;
            out.push(from_cbor_bytes(body)?);
        }
        Ok(envelope.answer(out))
    }

    async fn unary<Req: serde::Serialize, T: serde::de::DeserializeOwned>(
        &self,
        request_opcode: Opcode,
        response_opcode: Opcode,
        name: &str,
        request: &Req,
        options: &CallOptions,
    ) -> Result<Answered<T>> {
        self.unary_with_timeout(
            request_opcode,
            response_opcode,
            name,
            request,
            options,
            None,
        )
        .await
    }

    async fn unary_with_timeout<Req: serde::Serialize, T: serde::de::DeserializeOwned>(
        &self,
        request_opcode: Opcode,
        response_opcode: Opcode,
        name: &str,
        request: &Req,
        options: &CallOptions,
        timeout: Option<Duration>,
    ) -> Result<Answered<T>> {
        self.unary_payload(
            request_opcode,
            response_opcode,
            name,
            to_cbor_bytes(request),
            options,
            timeout,
        )
        .await
    }

    async fn unary_payload<T: serde::de::DeserializeOwned>(
        &self,
        request_opcode: Opcode,
        response_opcode: Opcode,
        name: &str,
        body: Vec<u8>,
        options: &CallOptions,
        timeout: Option<Duration>,
    ) -> Result<Answered<T>> {
        let payload = options.encode(request_opcode, body)?;
        let frame = self
            .conn
            .request_one_with_timeout(request_opcode, payload, timeout)
            .await?;
        Self::expect_opcode(&frame, response_opcode, name)?;
        let (envelope, body) = ResponseEnvelope::decode_prefix(&frame.payload)?;
        Ok(envelope.answer(from_cbor_bytes(body)?))
    }

    fn expect_opcode(frame: &crate::wire::frame::Frame, opcode: Opcode, name: &str) -> Result<()> {
        if frame.opcode == opcode.as_u16() {
            Ok(())
        } else {
            Err(BrainError::Protocol(format!(
                "expected {name} ({:#06x}), got {:#06x}",
                opcode.as_u16(),
                frame.opcode
            )))
        }
    }

    /// Read exact or unknown space counts and logical storage sizes.
    pub async fn space_state(
        &self,
        request: &SpaceStateRequest,
        options: &CallOptions,
    ) -> Result<Answered<SpaceStateResponse>> {
        self.unary(
            Opcode::SpaceStateReq,
            Opcode::SpaceStateResp,
            "SPACE_STATE_RESP",
            request,
            options,
        )
        .await
    }

    /// Read write settlement and schema re-derivation status for the
    /// key-bound or exact delegated space.
    pub async fn space_status(
        &self,
        request: &SpaceStatusRequest,
        options: &CallOptions,
    ) -> Result<Answered<SpaceStatusResponse>> {
        self.unary(
            Opcode::SpaceStatusReq,
            Opcode::SpaceStatusResp,
            "SPACE_STATUS_RESP",
            request,
            options,
        )
        .await
    }

    /// Wait for the supplied LSN, or for the accepted watermark in the first
    /// successful snapshot. This frontier covers accepted writes.
    /// The answer includes the snapshot and its receipt.
    ///
    /// The wait returns once `settled_through_lsn` reaches the target. A write
    /// whose derivation failed terminally is settled with its failure, so a
    /// failure never ends the wait: read `failed_writes`, `first_failure` and
    /// `latest_failure` on the returned snapshot.
    pub async fn wait_settled(
        &self,
        request: &SpaceStatusRequest,
        options: &CallOptions,
        timeout: Duration,
        accepted_write_lsn: Option<u64>,
    ) -> std::result::Result<Answered<SpaceStatusResponse>, WaitSettledError> {
        let deadline = Instant::now().checked_add(timeout).ok_or_else(|| {
            BrainError::Protocol("settlement timeout exceeds monotonic clock range".into())
        })?;
        let mut target = accepted_write_lsn;
        let mut delay = Duration::from_millis(25);
        let mut transient_failures = 0;
        loop {
            let remaining = deadline.saturating_duration_since(Instant::now());
            if remaining.is_zero() {
                return Err(WaitSettledError::Timeout(timeout));
            }
            let payload = options
                .encode(Opcode::SpaceStatusReq, to_cbor_bytes(request))
                .map_err(BrainError::from)?;
            let frame = tokio::time::timeout_at(
                deadline,
                self.conn.request_status_once(payload, remaining),
            )
            .await
            .map_err(|_| WaitSettledError::Timeout(timeout))?;
            if Instant::now() >= deadline {
                return Err(WaitSettledError::Timeout(timeout));
            }
            match frame {
                Ok(frame) => {
                    transient_failures = 0;
                    Self::expect_opcode(&frame, Opcode::SpaceStatusResp, "SPACE_STATUS_RESP")?;
                    let (envelope, body) = ResponseEnvelope::decode_prefix(&frame.payload)
                        .map_err(BrainError::from)?;
                    let status: SpaceStatusResponse =
                        from_cbor_bytes(body).map_err(BrainError::from)?;
                    let target = *target.get_or_insert(status.accepted_write_lsn);
                    if status.settled_through_lsn >= target {
                        return Ok(envelope.answer(status));
                    }
                }
                Err(error)
                    if (error.is_overloaded()
                        || matches!(error, BrainError::Io(_) | BrainError::Timeout(_)))
                        && transient_failures < 3 =>
                {
                    transient_failures += 1;
                }
                Err(error) => return Err(error.into()),
            }
            tokio::time::sleep_until(deadline.min(Instant::now() + delay)).await;
            delay = (delay * 2).min(Duration::from_secs(1));
        }
    }

    /// Wait for settlement or return `Cancelled` when the cancellation future resolves.
    pub async fn wait_settled_cancellable(
        &self,
        request: &SpaceStatusRequest,
        options: &CallOptions,
        timeout: Duration,
        accepted_write_lsn: Option<u64>,
        cancellation: impl std::future::Future<Output = ()>,
    ) -> std::result::Result<Answered<SpaceStatusResponse>, WaitSettledError> {
        tokio::select! {
            biased;
            () = cancellation => Err(WaitSettledError::Cancelled),
            answer = self.wait_settled(request, options, timeout, accepted_write_lsn) => answer,
        }
    }

    /// Recover an operation receipt by idempotency key or server request ID.
    pub async fn receipt_lookup(
        &self,
        request: &ReceiptLookupRequest,
        options: &CallOptions,
    ) -> Result<Answered<ReceiptLookupResponse>> {
        self.unary(
            Opcode::ReceiptLookupReq,
            Opcode::ReceiptLookupResp,
            "RECEIPT_LOOKUP_RESP",
            request,
            options,
        )
        .await
    }

    /// Send BYE and drop the connection.
    pub async fn close(self) -> Result<()> {
        self.conn.send_bye().await
    }
}

/// Root namespace UUID for space-id derivation: the 16 bytes of the ASCII
/// string `"brain-space-root"`. Must match the server's frozen seed.
const BRAIN_ROOT_NAMESPACE_UUID: uuid::Uuid = uuid::Uuid::from_bytes([
    0x6b, 0x72, 0x61, 0x69, 0x6e, 0x2d, 0x73, 0x70, 0x61, 0x63, 0x65, 0x2d, 0x72, 0x6f, 0x6f, 0x74,
]);

/// Derive the 16-byte storage space id from a structured space string, exactly
/// as the server does at request ingress: `UUIDv5(UUIDv5(ROOT, namespace),
/// space)`. Folding the namespace makes equal strings under different
/// namespaces diverge. Clients only ever *send* the space string; this is for
/// the rare cases that need the resolved id locally — e.g. a `SubscriptionFilter`
/// whose `spaces` names the effective space by its resolved id. The seed is
/// frozen and pinned by a golden test on both sides; changing it re-keys every
/// space.
#[must_use]
pub fn derive_space_id(namespace: &str, space: &str) -> [u8; 16] {
    let ns = uuid::Uuid::new_v5(&BRAIN_ROOT_NAMESPACE_UUID, namespace.as_bytes());
    *uuid::Uuid::new_v5(&ns, space.as_bytes()).as_bytes()
}

/// The 16 bytes RELATION_CREATE and STATEMENT_CREATE take as an evidence
/// memory id: the memory id from an ENCODE or MEMORY_LIST result, big-endian.
#[must_use]
pub fn memory_id_bytes(id: crate::wire::types::WireMemoryId) -> [u8; 16] {
    id.to_be_bytes()
}

/// The memory id 16 big-endian evidence bytes name, or `None` when `bytes`
/// is not exactly 16 bytes long. Inverse of [`memory_id_bytes`].
#[must_use]
pub fn memory_id_from_bytes(bytes: &[u8]) -> Option<crate::wire::types::WireMemoryId> {
    <[u8; 16]>::try_from(bytes).ok().map(u128::from_be_bytes)
}

#[cfg(test)]
mod memory_id_tests {
    use super::{memory_id_bytes, memory_id_from_bytes};

    #[test]
    fn memory_id_bytes_round_trip() {
        for id in [0, 1, 42, u128::from(u64::MAX) + 7, u128::MAX] {
            assert_eq!(memory_id_from_bytes(&memory_id_bytes(id)), Some(id));
        }
    }

    #[test]
    fn memory_id_bytes_are_big_endian() {
        let id = 0x0102_0304_0506_0708_090a_0b0c_0d0e_0f10_u128;
        assert_eq!(
            memory_id_bytes(id),
            [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16]
        );
        let mut one = [0u8; 16];
        one[15] = 1;
        assert_eq!(memory_id_bytes(1), one);
    }

    #[test]
    fn memory_id_from_bytes_refuses_a_wrong_length() {
        assert_eq!(memory_id_from_bytes(&[]), None);
        assert_eq!(memory_id_from_bytes(&[0; 15]), None);
        assert_eq!(memory_id_from_bytes(&[0; 17]), None);
    }
}

#[cfg(test)]
mod space_id_tests {
    use super::derive_space_id;

    #[test]
    fn derive_space_id_matches_server_golden() {
        // The same frozen vector the server pins in brain-core: changing the
        // seed on either side would break client/server agreement.
        let id = derive_space_id("acme", "support-bot:user123");
        assert_eq!(
            uuid::Uuid::from_bytes(id).to_string(),
            "119061cc-b6db-5cde-8edd-0cefa33452eb"
        );
    }

    #[test]
    fn same_space_diverges_across_namespaces() {
        assert_ne!(derive_space_id("ns_a", "u1"), derive_space_id("ns_b", "u1"));
    }
}

#[cfg(test)]
mod credential_redaction_tests {
    use super::{Auth, ClientConfig};
    use crate::wire::types::MtlsClaim;

    #[test]
    fn debug_hides_the_token_and_keeps_the_config_readable() {
        let token = b"live-token-DO-NOT-LOG".to_vec();
        // What a derived `Debug` would print: the bytes, not the text.
        let leaked = format!("{token:?}");
        let config = ClientConfig::new(Auth::Token(token));
        let shown = format!("{config:?}");
        assert!(!shown.contains(&leaked), "{shown}");
        assert!(shown.contains("[redacted]"), "{shown}");
        assert!(shown.contains("connect_timeout"), "{shown}");
    }

    #[test]
    fn debug_hides_the_mtls_fingerprint_and_keeps_the_subject() {
        let claim = MtlsClaim {
            cert_fingerprint: [0xAB; 32],
            asserted_subject: "svc/ingest".to_string(),
        };
        let leaked = format!("{:?}", claim.cert_fingerprint);
        let shown = format!("{:?}", Auth::Mtls(claim));
        assert!(!shown.contains(&leaked), "{shown}");
        assert!(shown.contains("svc/ingest"), "{shown}");
    }
}

#[cfg(test)]
mod additional_root_pem_tests {
    use super::add_additional_roots;
    use crate::BrainError;
    use rustls::RootCertStore;

    const ROOT_A: &str = include_str!("../tests/fixtures/tls_roots/root_a.pem");
    const ROOT_B: &str = include_str!("../tests/fixtures/tls_roots/root_b.pem");
    const PUBLIC_KEY: &str = include_str!("../tests/fixtures/tls_roots/root_a_public_key.pem");

    fn refusal(pem: &str) -> String {
        let mut roots = RootCertStore::empty();
        match add_additional_roots(&mut roots, pem) {
            Err(BrainError::Protocol(message)) => message,
            other => panic!("expected a protocol refusal, got {other:?}"),
        }
    }

    #[test]
    fn a_single_certificate_becomes_one_trusted_root() {
        let mut roots = RootCertStore::empty();
        assert_eq!(add_additional_roots(&mut roots, ROOT_A).unwrap(), 1);
        assert_eq!(roots.len(), 1);
    }

    #[test]
    fn every_certificate_in_a_bundle_becomes_a_trusted_root() {
        let mut roots = RootCertStore::empty();
        let bundle = format!("{ROOT_A}{ROOT_B}");
        assert_eq!(add_additional_roots(&mut roots, &bundle).unwrap(), 2);
        assert_eq!(roots.len(), 2);
    }

    #[test]
    fn a_non_certificate_block_in_a_bundle_is_skipped() {
        let mut roots = RootCertStore::empty();
        let bundle = format!("{PUBLIC_KEY}{ROOT_A}{PUBLIC_KEY}");
        assert_eq!(add_additional_roots(&mut roots, &bundle).unwrap(), 1);
        assert_eq!(roots.len(), 1);
    }

    #[test]
    fn pem_without_any_certificate_is_refused() {
        for pem in ["", "\n", "not pem at all\n", PUBLIC_KEY] {
            let message = refusal(pem);
            assert!(
                message.contains("contained no certificates"),
                "{pem:?}: {message}"
            );
        }
    }

    #[test]
    fn a_certificate_block_without_its_end_marker_is_refused() {
        let truncated = &ROOT_A[..ROOT_A.find("-----END").unwrap()];
        let message = refusal(truncated);
        assert!(
            message.starts_with("invalid additional TLS root certificate"),
            "{message}"
        );
    }

    #[test]
    fn a_certificate_block_with_invalid_base64_is_refused() {
        let corrupt = "-----BEGIN CERTIFICATE-----\n!!!!\n-----END CERTIFICATE-----\n";
        let message = refusal(corrupt);
        assert!(
            message.starts_with("invalid additional TLS root certificate"),
            "{message}"
        );
    }

    #[test]
    fn a_certificate_block_holding_no_certificate_is_refused() {
        let not_a_certificate = PUBLIC_KEY.replace("PUBLIC KEY", "CERTIFICATE");
        let message = refusal(&not_a_certificate);
        assert!(
            message.starts_with("invalid additional TLS root certificate"),
            "{message}"
        );
    }

    #[test]
    fn a_bad_certificate_after_a_good_one_refuses_the_bundle() {
        let mut roots = RootCertStore::empty();
        let truncated = &ROOT_B[..ROOT_B.find("-----END").unwrap()];
        let bundle = format!("{ROOT_A}{truncated}");
        assert!(matches!(
            add_additional_roots(&mut roots, &bundle),
            Err(BrainError::Protocol(_))
        ));
    }
}

#[cfg(test)]
#[path = "../tests/provider_key_wire/cases.rs"]
mod provider_key_transport_tests;

#[cfg(test)]
#[path = "admin_tests.rs"]
mod admin_tests;
