//! Client error taxonomy.
//!
//! Every fallible client call returns [`Result`]. A [`BrainError`] separates
//! the layers a caller reacts to differently: local I/O, a malformed frame or
//! payload off the wire, a protocol-sequence violation, a structured error the
//! server chose to return, version negotiation failure, a clean peer close, and
//! a timeout. The server-returned [`BrainError::Server`] carries the full
//! [`ErrorResponse`] so callers can branch on its stable code and category and
//! honor `retry_after_ms` — which the [`crate::retry`] combinator consumes to
//! back off retryable failures. A missing `can_admin` permission surfaces as
//! [`BrainError::AdminPermissionRequired`] with the full server response.

use crate::{Receipt, ResponseEnvelope, ServerRequestId};
use std::time::Duration;

use crate::wire::cbor::CborError;
use crate::wire::frame::FrameError;
use crate::wire::types::{ErrorCategoryWire, ErrorCodeWire, ErrorResponse, SpaceStatusFailure};

/// Result alias for client operations.
pub type Result<T> = std::result::Result<T, BrainError>;

pub(crate) const INSECURE_TRANSPORT_MESSAGE: &str =
    "refusing to send a provider key over a plaintext connection to a non-loopback host; connect with TLS";

/// Message prefix of the refusal for a space that was never created.
const SPACE_NOT_FOUND_PREFIX: &str = "space not found";

/// Outcome of waiting for one accepted-write watermark.
#[derive(Debug, thiserror::Error)]
pub enum WaitSettledError {
    /// The wait exceeded its deadline.
    #[error("settlement wait exceeded {0:?}")]
    Timeout(Duration),
    /// The caller cancelled the wait.
    #[error("settlement wait cancelled")]
    Cancelled,
    /// An accepted write failed before the target watermark settled.
    #[error("write {} (member {}) failed at {:?}: {:?}", .0.write_lsn, .0.member, .0.stage, .0.cause)]
    Failed(SpaceStatusFailure),
    /// A status request failed.
    #[error(transparent)]
    Request(#[from] BrainError),
}

/// A failure from any client operation.
#[derive(Debug, thiserror::Error)]
pub enum BrainError {
    /// A provider key was refused before sending over insecure transport.
    #[error("{INSECURE_TRANSPORT_MESSAGE}")]
    InsecureTransport,

    /// A connection URL was refused before any network operation.
    #[error("connection URL error [{code}]: {message}")]
    Url {
        /// Stable machine-readable connection-URL refusal code.
        code: crate::url::UrlErrorCode,
        /// Human-readable explanation of the refusal.
        message: String,
    },

    /// Local socket I/O failed.
    #[error("io error: {0}")]
    Io(#[from] std::io::Error),

    /// A frame off the wire failed to decode (bad magic / CRC / reserved
    /// bits / oversize). A frame error desynchronizes the byte stream, so
    /// the connection is no longer usable.
    #[error("frame codec error: {0}")]
    Frame(#[from] FrameError),

    /// A frame's CBOR payload failed to encode or decode.
    #[error("payload codec error: {0}")]
    Cbor(#[from] CborError),

    /// The peer broke the protocol sequence — e.g. an unexpected opcode
    /// where the handshake expects WELCOME, or a response on an unknown
    /// stream.
    #[error("protocol violation: {0}")]
    Protocol(String),

    /// The credential lacks the `can_admin` permission required by this call.
    #[error("admin permission required: credential lacks can_admin: {message}")]
    AdminPermissionRequired {
        /// Human-readable detail from the server.
        message: String,
        /// The full decoded ERROR payload.
        response: Box<ErrorResponse>,
        /// Metadata for errors on operation streams.
        envelope: Option<Box<ResponseEnvelope>>,
    },

    /// The server returned a structured ERROR frame in response to a
    /// request. The full payload is preserved for code/category branching.
    #[error("server error [{code:?} / {category:?}]: {message}")]
    Server {
        /// Specific error code; branch on this for programmatic handling.
        code: ErrorCodeWire,
        /// Coarse class of the failure, for deciding whether to retry at all.
        category: ErrorCategoryWire,
        /// Human-readable detail from the server.
        message: String,
        /// Server-supplied backoff hint, when it sent one.
        retry_after_ms: Option<u32>,
        /// The full decoded ERROR payload, kept so no field is lost to this
        /// projection.
        response: Box<ErrorResponse>,
        /// Metadata for errors on operation streams.
        envelope: Option<Box<ResponseEnvelope>>,
    },

    /// The peer closed the connection (read returned zero bytes).
    #[error("connection closed by peer")]
    Closed,

    /// An operation did not complete within its deadline.
    #[error("operation timed out after {0:?}")]
    Timeout(Duration),
}

impl BrainError {
    /// The machine-readable connection-URL refusal code, if this is a URL error.
    #[must_use]
    pub fn url_code(&self) -> Option<crate::url::UrlErrorCode> {
        match self {
            Self::Url { code, .. } => Some(*code),
            _ => None,
        }
    }

    /// Build a typed permission refusal or server error from an ERROR payload.
    #[must_use]
    pub fn from_server(response: ErrorResponse) -> Self {
        Self::from_response(response, None)
    }

    /// Build an error carrying the operation response metadata.
    #[must_use]
    pub fn from_operation(response: ErrorResponse, envelope: ResponseEnvelope) -> Self {
        Self::from_response(response, Some(Box::new(envelope)))
    }

    /// Brain-assigned ID for an operation error.
    #[must_use]
    pub fn server_request_id(&self) -> Option<ServerRequestId> {
        self.envelope().map(|envelope| envelope.server_request_id)
    }

    /// Brain receipt for an operation error.
    #[must_use]
    pub fn receipt(&self) -> Option<&Receipt> {
        self.envelope().map(|envelope| &envelope.receipt)
    }

    fn envelope(&self) -> Option<&ResponseEnvelope> {
        match self {
            Self::Server { envelope, .. } | Self::AdminPermissionRequired { envelope, .. } => {
                envelope.as_deref()
            }
            _ => None,
        }
    }

    fn from_response(response: ErrorResponse, envelope: Option<Box<ResponseEnvelope>>) -> Self {
        if response.code == ErrorCodeWire::AdminPermissionRequired {
            return Self::AdminPermissionRequired {
                message: response.message.clone(),
                response: Box::new(response),
                envelope,
            };
        }
        BrainError::Server {
            code: response.code,
            category: response.category,
            message: response.message.clone(),
            retry_after_ms: response.retry_after_ms,
            response: Box::new(response),
            envelope,
        }
    }

    /// Whether the engine refused admission due to overload.
    #[must_use]
    pub fn is_overloaded(&self) -> bool {
        matches!(
            self,
            Self::Server {
                code: ErrorCodeWire::Overloaded,
                ..
            }
        )
    }

    /// Whether retrying the operation could plausibly succeed. A transient
    /// transport drop or a resource-exhaustion / unavailable server verdict
    /// is retryable; a malformed-input or auth verdict is not. Consumed by
    /// [`crate::retry::with_retry`].
    ///
    /// # This is an allowlist on purpose
    ///
    /// Only `ResourceExhausted` and `Unavailable` are retryable; **every other
    /// category, including one this build has never heard of, is not**. Do not
    /// rewrite this as a denylist of non-retryable categories. The server adds
    /// categories over time, and a denylist would make each new one retryable
    /// by default — the worst possible default, because a category that is new
    /// *and* terminal would then be retried forever.
    ///
    /// [`ErrorCategoryWire::OperatorIntervention`] is exactly that case: it
    /// means a latched fault that only operator action clears, and it is
    /// correctly non-retryable here without needing its own arm. See
    /// [`Self::is_shard_storage_faulted`].
    #[must_use]
    pub fn is_retryable(&self) -> bool {
        match self {
            BrainError::Io(_) | BrainError::Closed | BrainError::Timeout(_) => true,
            BrainError::Server { category, .. } => matches!(
                category,
                ErrorCategoryWire::ResourceExhausted | ErrorCategoryWire::Unavailable
            ),
            _ => false,
        }
    }

    /// Whether this is an `act_as` authorization denial
    /// ([`ErrorCodeWire::ActAsDenied`], `0x0033`): the connection principal
    /// lacks the `can_act_as` grant, or the requested `act_as` namespace is
    /// outside its allowlist.
    ///
    /// Never retryable — the fix is a differently-scoped credential, not a
    /// repeat. Lets a pooled multi-tenant caller tell this apart from an
    /// ordinary permission denial.
    #[must_use]
    pub fn is_act_as_denied(&self) -> bool {
        self.has_code(ErrorCodeWire::ActAsDenied)
    }

    /// Whether the write's namespace has no usable BYOK provider credential
    /// ([`ErrorCodeWire::LlmCredentialMissing`], `0x0066`).
    ///
    /// **Terminal** — retrying cannot create a key. Brain refuses the write
    /// rather than storing a memory it cannot ground: extraction is mandatory,
    /// so an admitted write would land as text with no entities or statements,
    /// and recall would quietly degrade. Surface it as "register a provider
    /// key", not as a transient failure.
    #[must_use]
    pub fn is_llm_credential_missing(&self) -> bool {
        self.has_code(ErrorCodeWire::LlmCredentialMissing)
    }

    /// Whether a keyless LLM credential update was refused because it would
    /// register a credential or change its dialect, label or Base URL
    /// ([`ErrorCodeWire::LlmCredentialBaseUrlKeyRequired`], `0x0068`).
    ///
    /// **Terminal** — a stored key is never sent to a new host, so the fix is
    /// to resend the request with a provider key.
    #[must_use]
    pub fn is_llm_credential_base_url_key_required(&self) -> bool {
        self.has_code(ErrorCodeWire::LlmCredentialBaseUrlKeyRequired)
    }

    /// Whether the namespace's BYOK credential could not be resolved right now
    /// ([`ErrorCodeWire::LlmCredentialUnavailable`], `0x0095`) — the sealed
    /// credential store could not be read, or opening the sealed secret failed
    /// transiently.
    ///
    /// **Retryable**, and deliberately distinct from
    /// [`Self::is_llm_credential_missing`]: collapsing the two would either
    /// hammer an endpoint that can never succeed, or permanently fail a write
    /// whose tenant has a perfectly good key.
    #[must_use]
    pub fn is_llm_credential_unavailable(&self) -> bool {
        self.has_code(ErrorCodeWire::LlmCredentialUnavailable)
    }

    /// Whether the shard's write-ahead log has latched into a terminal
    /// faulted state, or the space's storage failed its repair check
    /// ([`ErrorCodeWire::ShardStorageFaulted`], `0x00A0`, category
    /// [`ErrorCategoryWire::OperatorIntervention`]).
    ///
    /// **Terminal, and not transient.** Every caller, the first included,
    /// gets this answer until an operator restarts the shard, so retrying
    /// cannot make progress — only operator action clears it. [`Self::is_retryable`] already returns
    /// `false` for it.
    ///
    /// Deliberately distinct from `ShardUnavailable` / `Restarting` /
    /// `Maintenance`, which sit in the `Unavailable` category and *do* clear on
    /// their own. Surface this one to a human as an outage needing attention
    /// rather than as a blip, and do not fold it into a generic "server busy"
    /// path.
    #[must_use]
    pub fn is_shard_storage_faulted(&self) -> bool {
        self.has_code(ErrorCodeWire::ShardStorageFaulted)
    }

    /// For a validation refusal, the name of the request field the server
    /// rejected — `Some("text")`, `Some("title")`, and so on — or `None` when
    /// this is not an `InvalidArgument` or the server named no field.
    ///
    /// # What the server names
    ///
    /// `InvalidArgument` (`0x0040`) is the only code for a field-level
    /// refusal, so branch on the `(code, field)` pair rather than on a
    /// dedicated code. Two kinds of refusal name a field in
    /// [`crate::wire::types::ErrorDetails`]:
    ///
    /// | refusal | `field` | `expected` / `actual` |
    /// |---|---|---|
    /// | a client-supplied input over its byte cap | the input's own name — `"title"`, `"alias"`, `"reason"`, `"query text"`, `"predicate qname"`, `"relation_type qname"`, `"schema_document"`, … | both set, as human strings (`"at most 256 bytes"` / `"300 bytes"`) |
    /// | a planner parameter out of range | `"text"`, `"kind"`, `"salience_hint"`, `"edges"`, `"edges[].weight"`, `"request_id"`, `"depth"`, `"confidence_threshold"`, `"max_inferences"`, `"k"`, `"budget.max_steps"`, `"budget.max_branches_explored"` | both `None` |
    ///
    /// Every other refusal carries no `ErrorDetails` at all, so this returns
    /// `None`. A wrong vector dimension, a non-finite vector element, a vector outside
    /// the unit-norm tolerance and a `model_fingerprint` mismatch all arrive
    /// that way, and so do the two space refusals, which have their own
    /// predicates: [`Self::is_space_not_found`] and
    /// [`Self::is_unsupported_on_exact_space`].
    ///
    /// Treat the set of field names as open: match the ones you handle and
    /// fall back to the `message` for the rest.
    #[must_use]
    pub fn invalid_field(&self) -> Option<&str> {
        match self {
            BrainError::Server {
                code: ErrorCodeWire::InvalidArgument,
                response,
                ..
            } => response.details.as_ref()?.field.as_deref(),
            _ => None,
        }
    }

    /// Whether the request named a space that was never created: an
    /// `InvalidArgument` (`0x0040`) whose message starts with
    /// `"space not found"`.
    ///
    /// Every read and write in a space is refused this way until the space
    /// exists. **Terminal** for the request as sent — call
    /// [`crate::BrainClient::create_space`] (SPACE_CREATE) once, then repeat it.
    #[must_use]
    pub fn is_space_not_found(&self) -> bool {
        self.invalid_argument_message()
            .is_some_and(|message| message.starts_with(SPACE_NOT_FOUND_PREFIX))
    }

    /// Whether the server returned `ExactSpaceUnsupported` (`0x004E`).
    ///
    /// A created space refuses ENTITY_UPDATE, ENTITY_RENAME, ENTITY_MERGE,
    /// ENTITY_UNMERGE, ENTITY_TOMBSTONE, RELATION_SUPERSEDE,
    /// RELATION_TOMBSTONE, STATEMENT_SUPERSEDE, STATEMENT_TOMBSTONE,
    /// STATEMENT_RETRACT, STATEMENT_VOID, STATEMENT_RESOLVE_CONFLICT,
    /// STATEMENT_RETIER, and a RELATION_CREATE that carries properties. Its
    /// graph is written by extraction, ENTITY_CREATE and RELATION_CREATE; a
    /// claim is corrected by writing a new memory or creating a new
    /// statement. **Terminal** — no retry or different argument makes the
    /// verb succeed on that space.
    #[must_use]
    pub fn is_unsupported_on_exact_space(&self) -> bool {
        matches!(
            self,
            Self::Server {
                code: ErrorCodeWire::ExactSpaceUnsupported,
                ..
            }
        )
    }

    /// The server message of an `InvalidArgument` refusal.
    fn invalid_argument_message(&self) -> Option<&str> {
        match self {
            BrainError::Server {
                code: ErrorCodeWire::InvalidArgument,
                message,
                ..
            } => Some(message),
            _ => None,
        }
    }

    /// Whether this is a server ERROR carrying exactly `code`.
    fn has_code(&self, wanted: ErrorCodeWire) -> bool {
        matches!(self, BrainError::Server { code, .. } if *code == wanted)
    }

    /// The server-requested cool-off before retrying, when the ERROR carried a
    /// `retry_after_ms`. The retry combinator prefers this over its own
    /// backoff schedule.
    #[must_use]
    pub fn retry_after(&self) -> Option<Duration> {
        match self {
            BrainError::Server {
                retry_after_ms: Some(ms),
                ..
            } => Some(Duration::from_millis(u64::from(*ms))),
            _ => None,
        }
    }
}

#[cfg(test)]
mod tests {
    use super::BrainError;
    use crate::wire::types::{ErrorCategoryWire, ErrorCodeWire, ErrorResponse};

    fn server(code: ErrorCodeWire, message: &str) -> BrainError {
        BrainError::from_server(ErrorResponse {
            code,
            category: ErrorCategoryWire::Validation,
            message: message.into(),
            details: None,
            retry_after_ms: None,
        })
    }

    #[test]
    fn error_never_created_space_is_space_not_found() {
        let e = server(
            ErrorCodeWire::InvalidArgument,
            "space not found: this space was never created; create it with SPACE_CREATE first",
        );
        assert!(e.is_space_not_found());
        assert!(!e.is_unsupported_on_exact_space());
        assert!(!e.is_retryable());
        assert_eq!(e.invalid_field(), None);
    }

    #[test]
    fn error_exact_space_refusals_are_recognised() {
        let exact_space_unsupported = ErrorCodeWire::ExactSpaceUnsupported;
        assert_eq!(
            exact_space_unsupported,
            ErrorCodeWire::ExactSpaceUnsupported
        );
        let refusal = server(exact_space_unsupported, "command refused");
        assert!(refusal.is_unsupported_on_exact_space());
        assert!(!refusal.is_space_not_found());

        let former_message = "ENTITY_MERGE is not supported on an exact space";
        assert!(
            !server(ErrorCodeWire::InvalidArgument, former_message).is_unsupported_on_exact_space()
        );

        let space_required = ErrorCodeWire::SpaceRequired;
        assert_eq!(space_required, ErrorCodeWire::SpaceRequired);
        assert!(!server(space_required, former_message).is_unsupported_on_exact_space());
    }

    #[test]
    fn error_space_predicates_reject_unrelated_errors() {
        assert!(!server(ErrorCodeWire::PermissionDenied, "space not found").is_space_not_found());
        assert!(!server(
            ErrorCodeWire::PermissionDenied,
            "ENTITY_MERGE is not supported on an exact space"
        )
        .is_unsupported_on_exact_space());
        let other = server(ErrorCodeWire::InvalidArgument, "text must not be empty");
        assert!(!other.is_space_not_found());
        assert!(!other.is_unsupported_on_exact_space());
        let embedded = server(
            ErrorCodeWire::InvalidArgument,
            "lookup failed: space not found",
        );
        assert!(!embedded.is_space_not_found(), "the prefix is anchored");
        assert!(!BrainError::Closed.is_space_not_found());
        assert!(!BrainError::Closed.is_unsupported_on_exact_space());
    }
}
