//! [`BrainHttpClient`] — the async HTTP tier of the Brain SDK.
//!
//! Talks JSON to the Brain HTTP edge (`brain-edge` self-hosted, or the Arc cloud
//! gateway). Same verb surface and field names as the Python and TypeScript HTTP
//! clients. For the native wire protocol (streaming, transactions, typed-graph
//! management), use [`crate::BrainClient`] instead.

use std::time::Duration;

use tokio::time::Instant;

use serde::de::DeserializeOwned;
use serde::Serialize;

use crate::error::INSECURE_TRANSPORT_MESSAGE;
use crate::url::is_loopback;

use reqwest::header::{HeaderName, HeaderValue};

use super::error::BrainHttpError;
use super::protocol_error;
use super::retry::HttpRetryPolicy;
use super::sse::Subscription;
use super::types::{
    Capabilities, CreateEntityInput, CreateEntityResult, CreateRelationInput, CreateRelationResult,
    CreateSessionInput, CreateSpaceInput, CreateStatementInput, CreateStatementResult,
    DeleteSessionQuery, DropSchemaQuery, DropSchemaResult, EncodeInput, EncodeResult,
    EncodeVectorInput, EntityDetail, ForgetInput, ForgetResult, GetRelationQuery,
    GetStatementQuery, GraphFetchQuery, GraphPage, LinkInput, LinkResult, ListEntitiesQuery,
    ListEntitiesResult, ListEntityTypesQuery, ListEntityTypesResult, ListExtractorsQuery,
    ListExtractorsResult, ListRelationsQuery, ListRelationsResult, ListSchemasQuery,
    ListSchemasResult, ListSessionsQuery, ListSessionsResult, ListSpacesQuery, ListSpacesResult,
    ListStatementsQuery, ListStatementsResult, LlmCredential, LlmCredentialCheck,
    LlmCredentialDeleted, LlmProviderDefaults, MaterializeProceduralInput,
    MaterializeProceduralResult, MemoryDetail, MemoryFeedbackInput, MemoryFeedbackResult,
    MemoryHistoryPage, MemoryHistoryQuery, MemoryInspect, MemoryInspectQuery, MemoryListPage,
    MemoryListQuery, MemoryReextractResult, MemoryRelatedPage, MemoryRelatedQuery,
    MemoryRestoreResult, MemorySpeakersPage, MemorySpeakersQuery, MemorySupersedeInput,
    MemorySupersedeResult, MergeEntitiesInput, MergeEntitiesResult, PlanInput, PlanResult,
    PutLlmCredentialInput, PutLlmCredentialResult, QueryExplainResult, QueryInput,
    QueryTraceResult, ReasonInput, ReasonResult, RecallInput, RecallResult, RelationDetail,
    RenameEntityInput, ResolveEntityInput, ResolveEntityResult, RetireStatementQuery,
    RetractStatementResult, Schema, SchemaGetQuery, SchemaReplaceInput, SchemaReplaceResult,
    SchemaUploadInput, SchemaUploadResult, SchemaValidateInput, SchemaValidateResult,
    SessionDetail, SessionErased, SessionProvision, SimilarPage, SimilarQuery, SpaceErased,
    SpaceProvision, SpaceState, SpaceStatus, StatementDetail, StatementHistoryQuery,
    StatementHistoryResult, SubscribeQuery, SupersedeRelationResult, SupersedeStatementResult,
    TombstoneEntityQuery, TombstoneRelationQuery, TombstoneResult, TraverseInput, TraverseResult,
    UnlinkInput, UnlinkResult, UnmergeEntityResult, UpdateEntityInput, WaitSettledError, Whoami,
};

/// The default edge base URL (self-host).
pub const DEFAULT_BASE_URL: &str = "http://127.0.0.1:8080";

/// The default per-request timeout: a hung Brain must not hang the caller.
pub const DEFAULT_TIMEOUT: Duration = Duration::from_secs(30);

/// Configuration produced by consuming a [`crate::BrainUrl`]. The credential
/// is private so callers can pass this seam to the client without a raw-key
/// getter.
pub struct BrainHttpClientConfig {
    pub(crate) api_key: String,
    pub(crate) base_url: String,
    pub(crate) timeout: Duration,
}

impl BrainHttpClientConfig {
    /// The endpoint requests are appended to, without the credential.
    #[must_use]
    pub fn base_url(&self) -> &str {
        &self.base_url
    }
}

/// Redacting `Debug`, written by hand rather than derived.
///
/// This struct holds a live credential. A derived `Debug` is one log line away
/// from putting it in a file, and request logging is exactly the kind of thing
/// added later by someone who has not read this file.
impl core::fmt::Debug for BrainHttpClientConfig {
    fn fmt(&self, f: &mut core::fmt::Formatter<'_>) -> core::fmt::Result {
        f.debug_struct("BrainHttpClientConfig")
            .field("api_key", &"<redacted>")
            .field("base_url", &self.base_url)
            .field("timeout", &self.timeout)
            .finish()
    }
}

/// Build the underlying `reqwest` client with a request timeout. Falls back to
/// the default client if the builder rejects the config (never happens for a
/// plain timeout, but we avoid a panic either way).
fn build_http(timeout: Duration) -> reqwest::Client {
    reqwest::Client::builder()
        .timeout(timeout)
        .build()
        .unwrap_or_else(|_| reqwest::Client::new())
}

fn provider_key_http(base: &str, timeout: Duration) -> Result<reqwest::Client, BrainHttpError> {
    // A redirect can replay the body to a different origin. A plaintext
    // loopback request must also go directly to the local server.
    let builder = reqwest::Client::builder()
        .timeout(timeout)
        .redirect(reqwest::redirect::Policy::none());
    let builder = match reqwest::Url::parse(base) {
        Ok(url) if url.scheme() == "https" => builder.https_only(true),
        Ok(url)
            if url.scheme() == "http"
                && url.host_str().is_some_and(|host| {
                    is_loopback(host.trim_start_matches('[').trim_end_matches(']'))
                }) =>
        {
            builder.no_proxy()
        }
        _ => {
            return Err(BrainHttpError {
                metadata: None,
                status: 0,
                code: "insecure_transport".into(),
                message: INSECURE_TRANSPORT_MESSAGE.into(),
                field_errors: Vec::new(),
                engine_code: None,
            });
        }
    };
    builder.build().map_err(|err| {
        BrainHttpError::transport(format!(
            "building provider credential HTTP client failed: {err}"
        ))
    })
}

/// Percent-encode one path segment.
///
/// Ids are caller data. An id carrying `/`, `?`, `#` — or the two dots of a
/// parent reference — would otherwise rewrite the route instead of addressing a
/// row, so everything outside the unreserved set is escaped. `.` is escaped
/// too, which `..` needs and which no id is harmed by.
fn segment(value: &str) -> String {
    let mut out = String::with_capacity(value.len());
    for &b in value.as_bytes() {
        match b {
            b'A'..=b'Z' | b'a'..=b'z' | b'0'..=b'9' | b'-' | b'_' | b'~' => out.push(b as char),
            // `write!` into the buffer directly; `format!` would allocate a
            // String per escaped byte.
            _ => {
                use std::fmt::Write as _;
                let _ = write!(out, "%{b:02X}");
            }
        }
    }
    out
}

/// Parse a `Retry-After` header expressed as integer seconds. HTTP-date form is
/// ignored (returns `None`), leaving the computed backoff in force.
fn parse_retry_after(headers: &reqwest::header::HeaderMap) -> Option<Duration> {
    headers
        .get(reqwest::header::RETRY_AFTER)
        .and_then(|v| v.to_str().ok())
        .and_then(|s| s.trim().parse::<u64>().ok())
        .map(Duration::from_secs)
}

// --- request scope: `X-Brain-Space` and `X-Brain-Subject` -------------------

/// The header naming the space a request addresses.
const SPACE_HEADER: HeaderName = HeaderName::from_static("x-brain-space");

/// The header naming the end user a request acts for.
const SUBJECT_HEADER: HeaderName = HeaderName::from_static("x-brain-subject");

/// The header naming the client that sent a request.
const CLIENT_HEADER: HeaderName = HeaderName::from_static("x-brain-client");

/// This SDK's `X-Brain-Client` value: `<client>/<version>`.
const CLIENT: &str = concat!("brain-sdk-rust/", env!("CARGO_PKG_VERSION"));

/// The most characters a space slug may hold.
const SPACE_SLUG_MAX_LEN: usize = 63;

/// A space named by its UUID or by its slug.
///
/// A slug is lowercase ASCII `a-z0-9`, `-`, `.`, `_`, 1–63 characters,
/// starting with a letter or digit. A value that parses as a UUID names the
/// space by id.
#[derive(Clone, Debug)]
struct SpaceHeader(HeaderValue);

impl SpaceHeader {
    /// Accept `raw` as written: a space UUID or a slug.
    ///
    /// # Errors
    ///
    /// [`BrainHttpError`] with `status: 0` and `code: "config"` for anything
    /// else.
    fn parse(raw: &str) -> Result<Self, BrainHttpError> {
        if uuid::Uuid::try_parse(raw).is_ok() || is_slug(raw) {
            HeaderValue::from_str(raw)
                .map(Self)
                .map_err(|_| invalid_space())
        } else {
            Err(invalid_space())
        }
    }

    /// The header value.
    fn value(&self) -> &HeaderValue {
        &self.0
    }
}

/// The end user a request acts for: printable ASCII, non-empty, with no
/// surrounding whitespace.
#[derive(Clone)]
struct SubjectHeader(HeaderValue);

impl SubjectHeader {
    /// Accept `raw` as written.
    ///
    /// # Errors
    ///
    /// [`BrainHttpError`] with `status: 0` and `code: "config"` for an empty
    /// value, one with surrounding whitespace, or one holding a character
    /// outside printable ASCII.
    fn parse(raw: &str) -> Result<Self, BrainHttpError> {
        let printable = raw.bytes().all(|b| (0x20..0x7f).contains(&b));
        if raw.is_empty() || raw.trim() != raw || !printable {
            return Err(invalid_subject());
        }
        HeaderValue::from_str(raw)
            .map(Self)
            .map_err(|_| invalid_subject())
    }

    /// The header value.
    fn value(&self) -> &HeaderValue {
        &self.0
    }
}

/// The subject names an end user, so it is not printed.
impl std::fmt::Debug for SubjectHeader {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str("SubjectHeader(<redacted>)")
    }
}

fn is_slug(raw: &str) -> bool {
    let bytes = raw.as_bytes();
    let first_ok = bytes
        .first()
        .is_some_and(|b| b.is_ascii_lowercase() || b.is_ascii_digit());
    let rest_ok = bytes
        .iter()
        .all(|b| b.is_ascii_lowercase() || b.is_ascii_digit() || matches!(b, b'-' | b'.' | b'_'));
    first_ok && rest_ok && bytes.len() <= SPACE_SLUG_MAX_LEN
}

fn invalid_space() -> BrainHttpError {
    BrainHttpError::config(
        "space must be a space UUID or a slug: lowercase a-z, 0-9, '-', '.', '_', \
         1-63 characters, starting with a letter or digit",
    )
}

fn invalid_subject() -> BrainHttpError {
    BrainHttpError::config(
        "subject must be non-empty printable ASCII with no surrounding whitespace",
    )
}

/// What a route addresses, which decides the scope headers it carries.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum RouteLevel {
    /// One space: the request carries `X-Brain-Space` when the client names
    /// one.
    Space,
    /// The whole namespace (the provider credential): the request never
    /// carries `X-Brain-Space`, which the gateway refuses there with
    /// `400 scope.space_not_applicable`.
    Namespace,
}

/// The connection a request goes out on and the level of its route.
#[derive(Clone, Copy)]
struct Route<'a> {
    http: &'a reqwest::Client,
    level: RouteLevel,
}

struct CallHeaders<'a> {
    idempotency_key: Option<&'a str>,
    trace: Option<&'a crate::TraceContext>,
    strict_response: bool,
}

/// An async HTTP client for the Brain edge.
#[derive(Clone)]
pub struct BrainHttpClient {
    base: String,
    api_key: String,
    http: reqwest::Client,
    provider_http: Result<reqwest::Client, BrainHttpError>,
    retry: HttpRetryPolicy,
    space: Option<SpaceHeader>,
    subject: Option<SubjectHeader>,
    idempotency_key: Option<String>,
    #[cfg(test)]
    request_log: Option<std::sync::Arc<std::sync::Mutex<Vec<reqwest::Request>>>>,
}

/// Redacting `Debug`, written by hand rather than derived.
///
/// The client holds the bearer key for the lifetime of the process, which
/// makes it the likeliest credential in the SDK to reach a log: clients get
/// printed in connection errors, in assertion failures and in panic payloads
/// long after this file was last read. The base URL and retry policy stay
/// visible — they are what a reader is actually trying to see.
impl std::fmt::Debug for BrainHttpClient {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("BrainHttpClient")
            .field("base", &self.base)
            .field("api_key", &"[redacted]")
            .field("retry", &self.retry)
            .field("space", &self.space)
            .finish_non_exhaustive()
    }
}

impl BrainHttpClient {
    /// Build an HTTP client directly from a parsed connection URL.
    pub fn from_url(url: crate::BrainUrl) -> Result<Self, crate::BrainError> {
        Ok(Self::from_config(url.into_http_options()?))
    }

    /// Build an HTTP client directly from `BRAIN_URL`.
    pub fn from_env() -> Result<Self, crate::BrainError> {
        Self::from_url(crate::BrainUrl::from_env()?)
    }

    pub(crate) fn from_config(config: BrainHttpClientConfig) -> Self {
        Self::configured(config.api_key, config.base_url, config.timeout)
    }

    /// Authenticate as `api_key` against `base_url`. Uses the
    /// [`DEFAULT_TIMEOUT`] request timeout and the default [`HttpRetryPolicy`].
    ///
    /// Key first, URL second — matching the Python and TypeScript clients,
    /// which both take the key as the required argument and the URL as the
    /// optional one. Both parameters are `impl Into<String>`, so a swapped call
    /// compiles cleanly and sends the base URL as the bearer token; keeping the
    /// three SDKs in one order is the only thing that makes that mistake hard.
    /// [`Self::localhost`] covers the common case in one argument.
    #[must_use]
    pub fn new(api_key: impl Into<String>, base_url: impl Into<String>) -> Self {
        Self::configured(api_key.into(), base_url.into(), DEFAULT_TIMEOUT)
    }

    fn configured(api_key: String, mut base: String, timeout: Duration) -> Self {
        base.truncate(base.trim_end_matches('/').len());
        let provider_http = provider_key_http(&base, timeout);
        Self {
            base,
            api_key,
            http: build_http(timeout),
            provider_http,
            retry: HttpRetryPolicy::default(),
            space: None,
            subject: None,
            idempotency_key: None,
            #[cfg(test)]
            request_log: None,
        }
    }

    /// Like [`Self::new`], but refuses a credential or base URL that cannot
    /// work, instead of failing later as a confusing `401` or a request to
    /// nowhere.
    ///
    /// This exists because [`Self::new`] cannot report the problem: it returns
    /// `Self`, and changing that is a breaking change. The Python and
    /// TypeScript clients validate from their single constructor — Python
    /// raises and TypeScript throws — so until `new` can, this is where a Rust
    /// caller gets the same guarantee. Both reject an empty key with
    /// `status: 0` and `code: "config"`, which this mirrors.
    ///
    /// Two checks:
    ///
    /// - **`api_key` is non-empty.** An empty key is sent as `Authorization:
    ///   Bearer ` and comes back as an opaque `401`, which reads as bad
    ///   credentials rather than no credentials.
    /// - **`base_url` has an `http` or `https` scheme.** `reqwest` cannot
    ///   speak anything else, so this is not the SSRF guard it is in Python —
    ///   where `urllib` would honour `file://`. Here it earns its place by
    ///   catching the argument swap [`Self::new`] warns about: an `api_key` in
    ///   the URL position has no scheme, so `try_new("https://edge", key)`
    ///   fails loudly rather than sending your URL as the bearer token.
    ///
    /// # Errors
    ///
    /// [`BrainHttpError`] with `status: 0` and `code: "config"`.
    pub fn try_new(
        api_key: impl Into<String>,
        base_url: impl Into<String>,
    ) -> Result<Self, BrainHttpError> {
        let api_key = api_key.into();
        if api_key.is_empty() {
            return Err(BrainHttpError::config("api_key is required"));
        }
        // A credential read from an env file with a trailing newline is the
        // ordinary way a control character gets into a bearer token, and the
        // three SDKs disagreed about it: reqwest and `fetch` refuse to build
        // the request, while Python's `urllib` sent a NUL inside the
        // Authorization header, where a proxy may truncate the value.
        //
        // HTAB is deliberately allowed: RFC 7230 permits it in a field value
        // and reqwest sends it, so rejecting it here would make this
        // constructor stricter than the request path it guards.
        // `is_ascii_control` covers C0 and DEL and stops short of the
        // 0x80-0xFF obs-text range, which carries a key like `brain_ekey`
        // with a non-ASCII letter in it.
        if api_key.chars().any(|c| c.is_ascii_control() && c != '\t') {
            // The message names no part of the key, because it is a credential.
            return Err(BrainHttpError::config(
                "api_key must not contain control characters",
            ));
        }
        // Trimmed before parsing *and* before use. Python's `urlparse` strips
        // surrounding whitespace, so it accepts `" https://edge"`; without this
        // Rust alone rejected a base_url read from an env var or config file
        // with a stray space or newline. Trimming for storage too — which
        // Python does not do — keeps reqwest from being handed a URL that
        // passed validation and then fails at request time.
        let base_url = base_url.into();
        let base_url = base_url.trim();
        // A scheme must match RFC 3986's grammar, which is also why Python
        // reports `"https ://x"` as having *no* scheme rather than a scheme of
        // `"https "`: a space cannot appear in one, so there is no scheme at
        // all. Reproducing that keeps the two messages identical.
        let scheme = base_url.split_once("://").map(|(s, _)| s).filter(|s| {
            let mut chars = s.chars();
            chars.next().is_some_and(char::is_alphabetic)
                && chars.all(|c| c.is_ascii_alphanumeric() || matches!(c, '+' | '-' | '.'))
        });
        match scheme.map(str::to_ascii_lowercase).as_deref() {
            Some("http" | "https") => {}
            other => {
                // `None` covers both "no `://` at all" and "the text before it
                // is not a scheme"; both read as "no scheme", as in Python.
                let named = other.unwrap_or("no");
                return Err(BrainHttpError::config(format!(
                    "base_url must be http:// or https://, got {named} scheme"
                )));
            }
        }
        Ok(Self::new(api_key, base_url))
    }

    /// Build a client against [`DEFAULT_BASE_URL`].
    #[must_use]
    pub fn localhost(api_key: impl Into<String>) -> Self {
        Self::new(api_key, DEFAULT_BASE_URL)
    }

    /// Override the per-request timeout (default [`DEFAULT_TIMEOUT`]). A timeout
    /// surfaces as a transport [`BrainHttpError`], not a panic.
    #[must_use]
    pub fn with_timeout(mut self, timeout: Duration) -> Self {
        self.http = build_http(timeout);
        self.provider_http = provider_key_http(&self.base, timeout);
        self
    }

    /// A client that names `space` in `X-Brain-Space` on every request.
    ///
    /// `space` is a space UUID or a slug (lowercase `a-z0-9`, `-`, `.`, `_`,
    /// 1–63 characters, starting with a letter or digit). A namespace key
    /// must name a space on every memory route and may address any space in
    /// its namespace; a space key accepts only its own space. Call it per
    /// request to address one space for that request only.
    ///
    /// # Errors
    ///
    /// [`BrainHttpError`] with `status: 0` and `code: "config"` for a value
    /// that is neither a UUID nor a slug.
    pub fn with_space(&self, space: &str) -> Result<Self, BrainHttpError> {
        let space = SpaceHeader::parse(space)?;
        Ok(Self {
            space: Some(space),
            ..self.clone()
        })
    }

    /// A client that names `subject` in `X-Brain-Subject` on every request:
    /// the end user the memory belongs to, so extraction attributes it to
    /// one stable person.
    ///
    /// # Errors
    ///
    /// [`BrainHttpError`] with `status: 0` and `code: "config"` for an empty
    /// value, one with surrounding whitespace, or one outside printable
    /// ASCII.
    pub fn with_subject(&self, subject: &str) -> Result<Self, BrainHttpError> {
        let subject = SubjectHeader::parse(subject)?;
        Ok(Self {
            subject: Some(subject),
            ..self.clone()
        })
    }

    /// Attach `X-Brain-Client`, the client's `X-Brain-Subject`, and its
    /// `X-Brain-Space` on a space-level route, when set.
    fn scoped(
        &self,
        mut rb: reqwest::RequestBuilder,
        level: RouteLevel,
    ) -> reqwest::RequestBuilder {
        rb = rb.header(CLIENT_HEADER, CLIENT);
        if let (RouteLevel::Space, Some(space)) = (level, &self.space) {
            rb = rb.header(SPACE_HEADER, space.value().clone());
        }
        if let Some(subject) = &self.subject {
            rb = rb.header(SUBJECT_HEADER, subject.value().clone());
        }
        rb
    }

    /// Use a caller-provided key for one logical HTTP write and its retries.
    pub fn with_idempotency_key(mut self, key: impl Into<String>) -> Result<Self, BrainHttpError> {
        let key = key.into();
        if !(1..=255).contains(&key.len()) || !key.bytes().all(|byte| (0x21..=0x7e).contains(&byte))
        {
            return Err(BrainHttpError::config(
                "idempotency key must be 1–255 visible ASCII characters",
            ));
        }
        self.idempotency_key = Some(key);
        Ok(self)
    }

    /// Override the retry policy for overload and idempotent requests; see
    /// [`HttpRetryPolicy`] for the retryable failures. Pass [`HttpRetryPolicy::none`] to disable.
    #[must_use]
    pub fn with_retry_policy(mut self, policy: HttpRetryPolicy) -> Self {
        self.retry = policy;
        self
    }

    /// Store a memory. Retried: Brain dedupes on
    /// `(space, session, BLAKE3(text))`, so a repeat after an ambiguous
    /// failure returns the first attempt's `memory_id` with
    /// `was_deduplicated` set rather than storing the text twice.
    ///
    /// An acknowledged write is durable and readable by text at once. Its
    /// meaning (vector similarity), similarity and temporal links, and
    /// extracted facts follow: `pending_stages` lists that work and
    /// `processing_lag` counts the space's memories still queued for it. To
    /// read the write fully settled, send `wait: derived`, call
    /// [`Self::wait_settled`] with the returned `lsn` (SPACE_STATUS
    /// `settled_through_lsn` reaches it), or follow its lifecycle events on the
    /// subscription feed.
    ///
    /// A space whose processing lag stays above its budget answers 503
    /// `overloaded` with `Retry-After`; the client retries no sooner than that
    /// hint, within its retry budget.
    pub async fn encode(&self, input: &EncodeInput) -> Result<EncodeResult, BrainHttpError> {
        self.send(reqwest::Method::POST, "/v1/memories", Some(input), true)
            .await
    }

    /// Recall memories for a cue. Idempotent and retried: `recall`, `plan`,
    /// `reason`, `traverse_relations`, `query_explain`, `query_trace` and
    /// `validate_schema` are POSTs only because their filters need a body.
    /// None of them changes anything, so a transient 503/429 is absorbed
    /// rather than raised at the caller.
    pub async fn recall(&self, input: &RecallInput) -> Result<RecallResult, BrainHttpError> {
        self.send(reqwest::Method::POST, "/v1/recall", Some(input), true)
            .await
    }

    /// Forget a memory.
    pub async fn forget(&self, input: &ForgetInput) -> Result<ForgetResult, BrainHttpError> {
        // A DELETE whose result type MODELS the repeat is safe to retry: `forget` answers `was_already_forgotten` and `unlink` answers `removed: false` when there was nothing there.
        // Repeating one reaches the same end state, so a transient 503/429 on a cleanup path should be absorbed rather than raised at the caller.
        self.send(reqwest::Method::DELETE, "/v1/memories", Some(input), true)
            .await
    }

    /// Create/overwrite a directed edge between two memories.
    pub async fn link(&self, input: &LinkInput) -> Result<LinkResult, BrainHttpError> {
        self.send(reqwest::Method::POST, "/v1/links", Some(input), false)
            .await
    }

    /// Remove a directed edge (idempotent).
    pub async fn unlink(&self, input: &UnlinkInput) -> Result<UnlinkResult, BrainHttpError> {
        // Idempotent for the same reason `forget` is: `removed: false` is the
        // documented answer when the edge was not there.
        self.send(reqwest::Method::DELETE, "/v1/links", Some(input), true)
            .await
    }

    /// Plan a path from a start state to a goal state.
    pub async fn plan(&self, input: &PlanInput) -> Result<PlanResult, BrainHttpError> {
        self.send(reqwest::Method::POST, "/v1/plan", Some(input), true)
            .await
    }

    /// Infer over the graph from an observation.
    pub async fn reason(&self, input: &ReasonInput) -> Result<ReasonResult, BrainHttpError> {
        self.send(reqwest::Method::POST, "/v1/reason", Some(input), true)
            .await
    }

    /// The identity Brain resolves from the credential. Idempotent GET — retried.
    pub async fn whoami(&self) -> Result<Whoami, BrainHttpError> {
        self.send::<(), _>(reqwest::Method::GET, "/v1/whoami", None, true)
            .await
    }

    /// What the connected shard supports. Idempotent GET — retried.
    pub async fn capabilities(&self) -> Result<Capabilities, BrainHttpError> {
        self.send::<(), _>(reqwest::Method::GET, "/v1/capabilities", None, true)
            .await
    }

    // --- reads ---------------------------------------------------------------
    //
    // Every read below is idempotent and therefore retried, and every one of
    // them takes its filters as a query struct whose unset fields are simply
    // not sent, so the edge's own defaults stay in force. Ids are interpolated
    // through `segment`, so an id carrying a slash or a query marker addresses
    // a row rather than reshaping the route.

    /// Search the selected space's memories in creation order.
    /// Continue with the same filters and the cursor from the page metadata.
    pub async fn memory_list(
        &self,
        query: &MemoryListQuery,
    ) -> Result<MemoryListPage, BrainHttpError> {
        self.send_with_query::<(), _, _>(
            reqwest::Method::GET,
            "/v1/memories",
            Some(query),
            None,
            true,
        )
        .await
    }

    /// Read one memory in the selected space.
    pub async fn memory_get(&self, memory_id: &str) -> Result<MemoryDetail, BrainHttpError> {
        let id = segment(memory_id);
        self.send::<(), _>(
            reqwest::Method::GET,
            &format!("/v1/memories/{id}"),
            None,
            true,
        )
        .await
    }

    /// Queue extraction for a memory.
    pub async fn memory_reextract(
        &self,
        memory_id: &str,
    ) -> Result<MemoryReextractResult, BrainHttpError> {
        let id = segment(memory_id);
        self.send::<(), _>(
            reqwest::Method::POST,
            &format!("/v1/memories/{id}/reextract"),
            None,
            true,
        )
        .await
    }

    /// Restore a forgotten memory to the active set.
    pub async fn memory_restore(
        &self,
        memory_id: &str,
    ) -> Result<MemoryRestoreResult, BrainHttpError> {
        let id = segment(memory_id);
        self.send::<(), _>(
            reqwest::Method::POST,
            &format!("/v1/memories/{id}/restore"),
            None,
            true,
        )
        .await
    }

    /// Record the caller's verdicts on memories a recall returned. Retried:
    /// every attempt carries one idempotency key, so a repeat counts once.
    pub async fn memory_feedback(
        &self,
        input: &MemoryFeedbackInput,
    ) -> Result<MemoryFeedbackResult, BrainHttpError> {
        self.send(
            reqwest::Method::POST,
            "/v1/memories/feedback",
            Some(input),
            true,
        )
        .await
    }

    /// Read a page of the speakers the selected space's current memories
    /// name. Continue with the cursor from the page metadata.
    pub async fn list_memory_speakers(
        &self,
        query: &MemorySpeakersQuery,
    ) -> Result<MemorySpeakersPage, BrainHttpError> {
        self.send_with_query::<(), _, _>(
            reqwest::Method::GET,
            "/v1/memories/speakers",
            Some(query),
            None,
            true,
        )
        .await
    }

    /// Replace a memory with revised text and keep its predecessor in history.
    pub async fn memory_supersede(
        &self,
        memory_id: &str,
        input: &MemorySupersedeInput,
    ) -> Result<MemorySupersedeResult, BrainHttpError> {
        let id = segment(memory_id);
        self.send(
            reqwest::Method::POST,
            &format!("/v1/memories/{id}/supersede"),
            Some(input),
            true,
        )
        .await
    }

    /// Read a page of changes to one memory.
    pub async fn memory_history(
        &self,
        memory_id: &str,
        query: &MemoryHistoryQuery,
    ) -> Result<MemoryHistoryPage, BrainHttpError> {
        let id = segment(memory_id);
        self.send_with_query::<(), _, _>(
            reqwest::Method::GET,
            &format!("/v1/memories/{id}/history"),
            Some(query),
            None,
            true,
        )
        .await
    }

    /// Read related memories grouped by relationship.
    pub async fn memory_related(
        &self,
        memory_id: &str,
        query: &MemoryRelatedQuery,
    ) -> Result<MemoryRelatedPage, BrainHttpError> {
        let id = segment(memory_id);
        self.send_with_query::<(), _, _>(
            reqwest::Method::GET,
            &format!("/v1/memories/{id}/related"),
            Some(query),
            None,
            true,
        )
        .await
    }

    /// Find similar memories in the selected space.
    ///
    /// # Errors
    ///
    /// Returns a configuration error for a limit outside 1–100 or a minimum
    /// score outside 0–1, and propagates HTTP and decoding errors.
    pub async fn memory_similar(
        &self,
        memory_id: &str,
        query: &SimilarQuery,
    ) -> Result<SimilarPage, BrainHttpError> {
        query.validate()?;
        let id = segment(memory_id);
        self.send_with_query::<(), _, _>(
            reqwest::Method::GET,
            &format!("/v1/memories/{id}/similar"),
            Some(query),
            None,
            true,
        )
        .await
    }

    /// Read the available statements, entities, relations, links, questions,
    /// keywords, indexing, and exchange sections of one memory.
    /// Each returned section describes its total and truncation. The response
    /// also lists pending sections and includes the vector when requested.
    pub async fn memory_inspect(
        &self,
        memory_id: &str,
        query: &MemoryInspectQuery,
    ) -> Result<MemoryInspect, BrainHttpError> {
        query.validate()?;
        let id = segment(memory_id);
        self.send_with_query::<(), _, _>(
            reqwest::Method::GET,
            &format!("/v1/memories/{id}/inspect"),
            Some(query),
            None,
            true,
        )
        .await
    }

    /// Entities in the typed graph, filtered by the query.
    pub async fn list_entities(
        &self,
        query: &ListEntitiesQuery,
    ) -> Result<ListEntitiesResult, BrainHttpError> {
        self.send_with_query::<(), _, _>(
            reqwest::Method::GET,
            "/v1/entities",
            Some(query),
            None,
            true,
        )
        .await
    }

    /// One entity by id.
    pub async fn get_entity(&self, entity_id: &str) -> Result<EntityDetail, BrainHttpError> {
        let id = segment(entity_id);
        self.send::<(), _>(
            reqwest::Method::GET,
            &format!("/v1/entities/{id}"),
            None,
            true,
        )
        .await
    }

    /// The relations incident to one entity.
    pub async fn list_relations(
        &self,
        entity_id: &str,
        query: &ListRelationsQuery,
    ) -> Result<ListRelationsResult, BrainHttpError> {
        let id = segment(entity_id);
        self.send_with_query::<(), _, _>(
            reqwest::Method::GET,
            &format!("/v1/entities/{id}/relations"),
            Some(query),
            None,
            true,
        )
        .await
    }

    /// One page of the space's typed graph, as a node/edge set.
    pub async fn graph_fetch(&self, query: &GraphFetchQuery) -> Result<GraphPage, BrainHttpError> {
        self.send_with_query::<(), _, _>(reqwest::Method::GET, "/v1/graph", Some(query), None, true)
            .await
    }

    /// One relation by id.
    pub async fn get_relation(
        &self,
        relation_id: &str,
        query: &GetRelationQuery,
    ) -> Result<RelationDetail, BrainHttpError> {
        let id = segment(relation_id);
        self.send_with_query::<(), _, _>(
            reqwest::Method::GET,
            &format!("/v1/relations/{id}"),
            Some(query),
            None,
            true,
        )
        .await
    }

    /// Statements in the typed graph, filtered by the query.
    pub async fn list_statements(
        &self,
        query: &ListStatementsQuery,
    ) -> Result<ListStatementsResult, BrainHttpError> {
        self.send_with_query::<(), _, _>(
            reqwest::Method::GET,
            "/v1/statements",
            Some(query),
            None,
            true,
        )
        .await
    }

    /// One statement by id.
    pub async fn get_statement(
        &self,
        statement_id: &str,
        query: &GetStatementQuery,
    ) -> Result<StatementDetail, BrainHttpError> {
        let id = segment(statement_id);
        self.send_with_query::<(), _, _>(
            reqwest::Method::GET,
            &format!("/v1/statements/{id}"),
            Some(query),
            None,
            true,
        )
        .await
    }

    /// The active schema document for a namespace, or a specific version of it.
    pub async fn get_schema(&self, query: &SchemaGetQuery) -> Result<Schema, BrainHttpError> {
        self.send_with_query::<(), _, _>(
            reqwest::Method::GET,
            "/v1/schema",
            Some(query),
            None,
            true,
        )
        .await
    }

    // --- writes --------------------------------------------------------------
    //
    // Writes that mint or move a row retry overload and rate-limit refusals.
    // ENCODE also retries ambiguous failures using its idempotency key.
    //
    // `validate_schema` is a write-shaped route that changes nothing — the edge
    // parses the document and answers — so it is safe to repeat and is retried
    // like a read.
    //
    // `replace_schema` is the destructive one. It drops every declared row in
    // the namespace before the new document lands. Its confirmation flag has
    // no default.

    /// Check a schema document and report what an upload would do. A dry run
    /// that changes nothing, so it is idempotent and retried.
    pub async fn validate_schema(
        &self,
        input: &SchemaValidateInput,
    ) -> Result<SchemaValidateResult, BrainHttpError> {
        self.send(
            reqwest::Method::POST,
            "/v1/schema/validate",
            Some(input),
            true,
        )
        .await
    }

    /// Upload a schema document as the namespace's next version.
    pub async fn upload_schema(
        &self,
        input: &SchemaUploadInput,
    ) -> Result<SchemaUploadResult, BrainHttpError> {
        self.send(reqwest::Method::POST, "/v1/schema", Some(input), false)
            .await
    }

    /// Replace the namespace's schema, dropping every declared row first.
    /// Irreversible. A retry after an ambiguous failure would drop what the
    /// first one just wrote.
    pub async fn replace_schema(
        &self,
        input: &SchemaReplaceInput,
    ) -> Result<SchemaReplaceResult, BrainHttpError> {
        self.send(reqwest::Method::PUT, "/v1/schema", Some(input), false)
            .await
    }

    // Entity writes. `create_entity` and `resolve_entity` both mint entities;
    // the difference is that `resolve_entity` first tries to match the name
    // against what is already there, and creates only when `allow_create` says
    // it may. `traverse_relations` takes a body only
    // because the walk it describes does not fit in a query string; it changes
    // nothing and is retried like any other read.

    /// Create an entity in the typed graph. Needs no subject: without one the
    /// entity is owned by the tenant and starts with `mention_count` 0.
    pub async fn create_entity(
        &self,
        input: &CreateEntityInput,
    ) -> Result<CreateEntityResult, BrainHttpError> {
        self.send(reqwest::Method::POST, "/v1/entities", Some(input), false)
            .await
    }

    /// Resolve a candidate name against the typed graph, optionally creating
    /// the entity when nothing matches.
    pub async fn resolve_entity(
        &self,
        input: &ResolveEntityInput,
    ) -> Result<ResolveEntityResult, BrainHttpError> {
        self.send(
            reqwest::Method::POST,
            "/v1/entities/resolve",
            Some(input),
            false,
        )
        .await
    }

    /// Walk the relation graph outward from one entity.
    pub async fn traverse_relations(
        &self,
        entity_id: &str,
        input: &TraverseInput,
    ) -> Result<TraverseResult, BrainHttpError> {
        let id = segment(entity_id);
        self.send(
            reqwest::Method::POST,
            &format!("/v1/entities/{id}/traverse"),
            Some(input),
            true,
        )
        .await
    }

    // --- space lifecycle -----------------------------------------------------
    //
    // All three act on the request's space: the one `X-Brain-Space` names
    // (see `with_space`), or a space key's own space when it names none.

    /// Provision the caller's space. Idempotent — read `created` to tell
    /// whether this call made it.
    pub async fn create_space(
        &self,
        input: &CreateSpaceInput,
    ) -> Result<SpaceProvision, BrainHttpError> {
        self.send(reqwest::Method::POST, "/v1/spaces", Some(input), true)
            .await
    }

    /// Read one page of the spaces in the caller's namespace. Continue with
    /// the cursor from the page metadata until it is absent.
    ///
    /// Check `meta.cross_shard_complete`: `false` means the listing covered one
    /// shard, and treating a partial listing as complete is how a caller
    /// concludes a space is gone.
    pub async fn list_spaces(
        &self,
        query: &ListSpacesQuery,
    ) -> Result<ListSpacesResult, BrainHttpError> {
        self.send_with_query::<(), _, _>(
            reqwest::Method::GET,
            "/v1/spaces",
            Some(query),
            None,
            true,
        )
        .await
    }

    /// Erase the caller's space and everything under it. Hard and immediate.
    pub async fn delete_space(&self) -> Result<SpaceErased, BrainHttpError> {
        // Retryable: a repeat reaches the same end state and answers
        // `existed: false`, which the result type models.
        self.send::<(), _>(reqwest::Method::DELETE, "/v1/spaces", None, true)
            .await
    }

    /// A space's current counts, logical stored bytes and statistics epoch.
    /// `space` is the space's id or its slug; the edge answers `404` for any
    /// space other than the request's own.
    pub async fn space_state(&self, space: &str) -> Result<SpaceState, BrainHttpError> {
        let space = segment(space);
        self.send::<(), _>(
            reqwest::Method::GET,
            &format!("/v1/spaces/{space}/state"),
            None,
            true,
        )
        .await
    }

    /// Read the settlement snapshot for the addressed space.
    pub async fn space_status(&self, space: &str) -> Result<SpaceStatus, BrainHttpError> {
        self.space_status_once(
            reqwest::Method::GET,
            &format!("/v1/spaces/{}/status", segment(space)),
        )
        .await
    }

    async fn space_status_once(
        &self,
        method: reqwest::Method,
        path: &str,
    ) -> Result<SpaceStatus, BrainHttpError> {
        let trace = crate::otel::current_context();
        self.send_once::<(), (), _>(
            Route {
                http: &self.http,
                level: RouteLevel::Space,
            },
            method,
            path,
            None,
            None,
            CallHeaders {
                idempotency_key: None,
                trace: trace.as_ref(),
                strict_response: true,
            },
        )
        .await
        .map_err(|(error, _)| *error)
    }

    /// Wait for the supplied LSN or capture the first snapshot's accepted watermark.
    ///
    /// The wait returns once `settled_through_lsn` reaches the target. A write
    /// whose derivation failed terminally is settled with its failure, so a
    /// failure never ends the wait: read `failed_writes`, `first_failure` and
    /// `latest_failure` on the returned snapshot.
    pub async fn wait_settled(
        &self,
        space: &str,
        timeout: Duration,
        accepted_write_lsn: Option<u64>,
    ) -> Result<SpaceStatus, WaitSettledError> {
        let deadline = Instant::now()
            .checked_add(timeout)
            .ok_or_else(|| protocol_error("settlement timeout exceeds monotonic clock range"))?;
        let path = format!("/v1/spaces/{}/status", segment(space));
        let mut target = accepted_write_lsn;
        let mut delay = Duration::from_millis(25);
        let mut transient_failures = 0;
        loop {
            if Instant::now() >= deadline {
                return Err(WaitSettledError::Timeout(timeout));
            }
            let outcome = tokio::time::timeout_at(
                deadline,
                self.space_status_once(reqwest::Method::GET, &path),
            )
            .await
            .map_err(|_| WaitSettledError::Timeout(timeout))?;
            let now = Instant::now();
            if now >= deadline {
                return Err(WaitSettledError::Timeout(timeout));
            }
            match outcome {
                Ok(status) => {
                    transient_failures = 0;
                    let target = *target.get_or_insert(status.accepted_write_lsn);
                    if status.settled_through_lsn >= target {
                        return Ok(status);
                    }
                }
                Err(error)
                    if transient_failures < 3
                        && (error.code == "transport"
                            || (error.status == 503
                                && error.engine_code.as_deref() == Some("overloaded"))) =>
                {
                    transient_failures += 1;
                }
                Err(error) => return Err(error.into()),
            }
            tokio::time::sleep_until(now + delay.min(deadline - now)).await;
            delay = (delay * 2).min(Duration::from_secs(1));
        }
    }

    /// Wait for settlement or cancel the active request or sleep.
    pub async fn wait_settled_cancellable(
        &self,
        space: &str,
        timeout: Duration,
        accepted_write_lsn: Option<u64>,
        cancellation: impl std::future::Future<Output = ()>,
    ) -> Result<SpaceStatus, WaitSettledError> {
        tokio::select! {
            biased;
            () = cancellation => Err(WaitSettledError::Cancelled),
            answer = self.wait_settled(space, timeout, accepted_write_lsn) => answer,
        }
    }

    // --- session lifecycle ---------------------------------------------------

    /// Provision a session in the caller's space. Idempotent on the
    /// client-chosen id.
    pub async fn create_session(
        &self,
        input: &CreateSessionInput,
    ) -> Result<SessionProvision, BrainHttpError> {
        self.send(reqwest::Method::POST, "/v1/sessions", Some(input), true)
            .await
    }

    /// Read one page of the sessions in the caller's space, most recently
    /// active first. Continue with the cursor from the page metadata until it
    /// is absent.
    pub async fn list_sessions(
        &self,
        query: &ListSessionsQuery,
    ) -> Result<ListSessionsResult, BrainHttpError> {
        self.send_with_query::<(), _, _>(
            reqwest::Method::GET,
            "/v1/sessions",
            Some(query),
            None,
            true,
        )
        .await
    }

    /// Read one session in the selected space.
    pub async fn get_session(&self, session_id: u64) -> Result<SessionDetail, BrainHttpError> {
        let id = segment(&session_id.to_string());
        self.send::<(), _>(
            reqwest::Method::GET,
            &format!("/v1/sessions/{id}"),
            None,
            true,
        )
        .await
    }

    /// Erase a session. Soft unless `hard` is set.
    pub async fn delete_session(
        &self,
        session_id: u64,
        query: &DeleteSessionQuery,
    ) -> Result<SessionErased, BrainHttpError> {
        self.send_with_query::<(), _, _>(
            reqwest::Method::DELETE,
            &format!("/v1/sessions/{session_id}"),
            Some(query),
            None,
            true,
        )
        .await
    }

    // --- entity authoring ----------------------------------------------------

    /// Replace an entity's name, aliases and attribute blob.
    ///
    /// A REPLACE, not a patch: an omitted `aliases` or `attributes` clears
    /// it. `get_entity` returns both so a read-modify-write round-trips.
    pub async fn update_entity(
        &self,
        entity_id: &str,
        input: &UpdateEntityInput,
    ) -> Result<EntityDetail, BrainHttpError> {
        let id = segment(entity_id);
        // Idempotent by nature: the same replace applied twice is the same
        // end state.
        self.send(
            reqwest::Method::PUT,
            &format!("/v1/entities/{id}"),
            Some(input),
            true,
        )
        .await
    }

    /// Change an entity's canonical name, keeping the old one as an alias
    /// unless told otherwise.
    pub async fn rename_entity(
        &self,
        entity_id: &str,
        input: &RenameEntityInput,
    ) -> Result<EntityDetail, BrainHttpError> {
        let id = segment(entity_id);
        self.send(
            reqwest::Method::POST,
            &format!("/v1/entities/{id}/rename"),
            Some(input),
            true,
        )
        .await
    }

    /// Fold another entity into this one. `entity_id` is the SURVIVOR.
    ///
    /// Reversible for `grace_period_seconds`, which the result carries so a
    /// caller need not know the deployment's configuration.
    pub async fn merge_entities(
        &self,
        survivor_id: &str,
        input: &MergeEntitiesInput,
    ) -> Result<MergeEntitiesResult, BrainHttpError> {
        let id = segment(survivor_id);
        // Single-shot: a merge creates an audit record, and a retried one
        // would create a second.
        self.send(
            reqwest::Method::POST,
            &format!("/v1/entities/{id}/merge"),
            Some(input),
            false,
        )
        .await
    }

    /// Undo a merge. `entity_id` is the entity that was merged away.
    pub async fn unmerge_entity(
        &self,
        merged_entity_id: &str,
    ) -> Result<UnmergeEntityResult, BrainHttpError> {
        let id = segment(merged_entity_id);
        self.send::<(), _>(
            reqwest::Method::POST,
            &format!("/v1/entities/{id}/unmerge"),
            None,
            false,
        )
        .await
    }

    /// Tombstone an entity. The row stays and reads stop resolving to it,
    /// which is what keeps statements that referenced it interpretable.
    pub async fn tombstone_entity(
        &self,
        entity_id: &str,
        query: &TombstoneEntityQuery,
    ) -> Result<TombstoneResult, BrainHttpError> {
        let id = segment(entity_id);
        self.send_with_query::<(), _, _>(
            reqwest::Method::DELETE,
            &format!("/v1/entities/{id}"),
            Some(query),
            None,
            true,
        )
        .await
    }

    // --- statement authoring -------------------------------------------------

    /// Assert a claim.
    ///
    /// Brain may recognise it as a revision of an existing claim and supersede
    /// that one; `auto_superseded` says when it did.
    pub async fn create_statement(
        &self,
        input: &CreateStatementInput,
    ) -> Result<CreateStatementResult, BrainHttpError> {
        self.send(reqwest::Method::POST, "/v1/statements", Some(input), false)
            .await
    }

    /// Replace a claim with a revised one, keeping both and the link between
    /// them.
    pub async fn supersede_statement(
        &self,
        statement_id: &str,
        input: &CreateStatementInput,
    ) -> Result<SupersedeStatementResult, BrainHttpError> {
        let id = segment(statement_id);
        self.send(
            reqwest::Method::POST,
            &format!("/v1/statements/{id}/supersede"),
            Some(input),
            false,
        )
        .await
    }

    /// Retire a claim. The row stays; reads stop returning it.
    pub async fn tombstone_statement(
        &self,
        statement_id: &str,
        query: &RetireStatementQuery,
    ) -> Result<TombstoneResult, BrainHttpError> {
        let id = segment(statement_id);
        self.send_with_query::<(), _, _>(
            reqwest::Method::DELETE,
            &format!("/v1/statements/{id}"),
            Some(query),
            None,
            true,
        )
        .await
    }

    /// Withdraw a claim: stronger than a tombstone, because the content
    /// itself is scheduled to be zeroed.
    pub async fn retract_statement(
        &self,
        statement_id: &str,
        query: &RetireStatementQuery,
    ) -> Result<RetractStatementResult, BrainHttpError> {
        let id = segment(statement_id);
        self.send_with_query::<(), _, _>(
            reqwest::Method::POST,
            &format!("/v1/statements/{id}/retract"),
            Some(query),
            None,
            true,
        )
        .await
    }

    /// Every version of one claim, oldest first.
    pub async fn statement_history(
        &self,
        statement_id: &str,
        query: &StatementHistoryQuery,
    ) -> Result<StatementHistoryResult, BrainHttpError> {
        let id = segment(statement_id);
        self.send_with_query::<(), _, _>(
            reqwest::Method::GET,
            &format!("/v1/statements/{id}/history"),
            Some(query),
            None,
            true,
        )
        .await
    }

    // --- relation authoring --------------------------------------------------

    /// Assert a declared or open relation between two entities.
    pub async fn create_relation(
        &self,
        input: &CreateRelationInput,
    ) -> Result<CreateRelationResult, BrainHttpError> {
        self.send(reqwest::Method::POST, "/v1/relations", Some(input), false)
            .await
    }

    /// Replace an edge with a revised one.
    ///
    /// The replacement is a whole edge and it REPLACES the property blob,
    /// which is why `get_relation` returns `properties` — a revision that
    /// only meant to change validity can carry the old ones back.
    pub async fn supersede_relation(
        &self,
        relation_id: &str,
        input: &CreateRelationInput,
    ) -> Result<SupersedeRelationResult, BrainHttpError> {
        let id = segment(relation_id);
        self.send(
            reqwest::Method::POST,
            &format!("/v1/relations/{id}/supersede"),
            Some(input),
            false,
        )
        .await
    }

    /// Retire an edge.
    pub async fn tombstone_relation(
        &self,
        relation_id: &str,
        query: &TombstoneRelationQuery,
    ) -> Result<TombstoneResult, BrainHttpError> {
        let id = segment(relation_id);
        self.send_with_query::<(), _, _>(
            reqwest::Method::DELETE,
            &format!("/v1/relations/{id}"),
            Some(query),
            None,
            true,
        )
        .await
    }

    // --- schema introspection + drop -----------------------------------------

    /// The namespace's schema version history.
    ///
    /// Distinct from [`Self::get_schema`], which returns one document: this is
    /// what a caller about to upload needs in order to see what it is adding
    /// to.
    pub async fn list_schemas(
        &self,
        query: &ListSchemasQuery,
    ) -> Result<ListSchemasResult, BrainHttpError> {
        self.send_with_query::<(), _, _>(
            reqwest::Method::GET,
            "/v1/schemas",
            Some(query),
            None,
            true,
        )
        .await
    }

    /// Read one page of the extractors the selected scope resolves, ordered
    /// by qualified name. Read-only: extraction is always-on and cannot be
    /// toggled. Here so a caller reading `extractor_id` on a statement can
    /// find out what produced it. Continue with the cursor from the page
    /// metadata until it is absent.
    pub async fn list_extractors(
        &self,
        query: &ListExtractorsQuery,
    ) -> Result<ListExtractorsResult, BrainHttpError> {
        self.send_with_query::<(), _, _>(
            reqwest::Method::GET,
            "/v1/extractors",
            Some(query),
            None,
            true,
        )
        .await
    }

    /// Read one page of the entity types this caller can use, with their
    /// ids, ordered by type name. Continue with the cursor from the page
    /// metadata until it is absent.
    ///
    /// The id is a number the registry assigns, and nothing else reports it:
    /// a schema document names its types without ids, and a type the
    /// extractor coined is in no document at all. Read this to turn a
    /// `type_qname` seen on a recalled memory into the id `create_entity`
    /// takes as `entity_type_id` and `list_entities` takes as `type_id`.
    pub async fn list_entity_types(
        &self,
        query: &ListEntityTypesQuery,
    ) -> Result<ListEntityTypesResult, BrainHttpError> {
        self.send_with_query::<(), _, _>(
            reqwest::Method::GET,
            "/v1/entity-types",
            Some(query),
            None,
            true,
        )
        .await
    }

    /// Drop one declared predicate or relation type.
    ///
    /// `kind` is `predicate` or `relation_type`. Entity types are not
    /// droppable: they are global in the storage model, so dropping one
    /// would race rows in other namespaces.
    pub async fn drop_schema(
        &self,
        kind: &str,
        name: &str,
        query: &DropSchemaQuery,
    ) -> Result<DropSchemaResult, BrainHttpError> {
        let (k, n) = (segment(kind), segment(name));
        self.send_with_query::<(), _, _>(
            reqwest::Method::DELETE,
            &format!("/v1/schema/{k}/{n}"),
            Some(query),
            None,
            false,
        )
        .await
    }

    // --- memory extras -------------------------------------------------------

    /// Store a memory with a caller-supplied embedding.
    ///
    /// `model_fingerprint` is required: vectors from different models are not
    /// comparable, so a recall that mixed them would rank nonsense
    /// confidently.
    ///
    /// Retried under the policy, and safe to retry: Brain dedupes on
    /// `(space_id, session_id, BLAKE3(text))`, so a repeat after an ambiguous
    /// failure returns the first attempt's `memory_id` with
    /// `was_deduplicated` set rather than storing a second memory. Set
    /// [`EncodeVectorInput::deduplicate`] to `false` to store every call.
    pub async fn encode_vector(
        &self,
        input: &EncodeVectorInput,
    ) -> Result<EncodeResult, BrainHttpError> {
        self.send(
            reqwest::Method::POST,
            "/v1/memories/vector",
            Some(input),
            true,
        )
        .await
    }

    /// Render the caller's remembered directives into a system-prompt block.
    ///
    /// Check `trimmed_by_budget`: `true` means directives did not make it in,
    /// so the block is not the whole set.
    pub async fn materialize_procedural(
        &self,
        input: &MaterializeProceduralInput,
    ) -> Result<MaterializeProceduralResult, BrainHttpError> {
        self.send(
            reqwest::Method::POST,
            "/v1/procedural/materialize",
            Some(input),
            true,
        )
        .await
    }

    // --- query introspection -------------------------------------------------

    /// The plan Brain would run, and its estimated cost. Does NOT run it.
    pub async fn query_explain(
        &self,
        input: &QueryInput,
    ) -> Result<QueryExplainResult, BrainHttpError> {
        self.send(
            reqwest::Method::POST,
            "/v1/query/explain",
            Some(input),
            true,
        )
        .await
    }

    /// Run the query and report what happened, with the measured latency.
    /// Unlike [`Self::query_explain`], this costs what the query costs.
    pub async fn query_trace(
        &self,
        input: &QueryInput,
    ) -> Result<QueryTraceResult, BrainHttpError> {
        self.send(reqwest::Method::POST, "/v1/query/trace", Some(input), true)
            .await
    }

    // --- BYOK provider credentials -------------------------------------------
    //
    // The provider credential belongs to the namespace: these calls never send
    // `X-Brain-Space`, even from a client scoped with `with_space`.

    /// Register (or replace) this tenant's provider key.
    ///
    /// Supply the provider API prefix in `input.base_url`. A new key without
    /// a prefix uses the official provider endpoint.
    /// The SDK requires an HTTPS or loopback connection to the Brain API.
    pub async fn put_llm_credential(
        &self,
        input: &PutLlmCredentialInput,
    ) -> Result<PutLlmCredentialResult, BrainHttpError> {
        self.send_namespace_level(
            self.provider_http.as_ref().map_err(Clone::clone)?,
            reqwest::Method::PUT,
            "/v1/llm-credential",
            Some(input),
            false,
        )
        .await
    }

    /// What is installed for this tenant. The fingerprint is the provider
    /// key's last four characters, verbatim, so it is a small amount of real
    /// key material and must be treated as sensitive rather than as an opaque
    /// identifier.
    pub async fn get_llm_credential(&self) -> Result<LlmCredential, BrainHttpError> {
        self.send_namespace_level::<(), _>(
            &self.http,
            reqwest::Method::GET,
            "/v1/llm-credential",
            None,
            true,
        )
        .await
    }

    /// Read the deployment's default model for each provider before registering a key.
    pub async fn get_llm_credential_defaults(&self) -> Result<LlmProviderDefaults, BrainHttpError> {
        self.send_namespace_level::<(), _>(
            &self.http,
            reqwest::Method::GET,
            "/v1/llm-credential/defaults",
            None,
            true,
        )
        .await
    }

    /// Remove this tenant's provider key. `deleted: false` means there was
    /// nothing there — which matters during an incident response.
    pub async fn delete_llm_credential(&self) -> Result<LlmCredentialDeleted, BrainHttpError> {
        self.send_namespace_level::<(), _>(
            &self.http,
            reqwest::Method::DELETE,
            "/v1/llm-credential",
            None,
            true,
        )
        .await
    }

    /// Re-check the key already stored. A key that worked at registration can
    /// be revoked or run out of credit later, where the first sign is
    /// otherwise an opaque upstream 401 on a write.
    pub async fn verify_llm_credential(&self) -> Result<LlmCredentialCheck, BrainHttpError> {
        self.send_namespace_level::<(), _>(
            &self.http,
            reqwest::Method::POST,
            "/v1/llm-credential/verify",
            None,
            true,
        )
        .await
    }

    // --- change feed ---------------------------------------------------------

    /// Open the caller's change feed.
    ///
    /// Drain events with [`Subscription::next`]. Dropping the handle closes
    /// the response and releases the subscription.
    ///
    /// Reopen a feed with [`Self::subscribe_resuming`] and the last event ID.
    pub async fn subscribe(&self, query: &SubscribeQuery) -> Result<Subscription, BrainHttpError> {
        self.open_stream(reqwest::Method::GET, "/v1/subscribe", query, None)
            .await
    }

    /// Reopen a feed after the supplied opaque SSE event ID.
    pub async fn subscribe_resuming(
        &self,
        query: &SubscribeQuery,
        last_event_id: &str,
    ) -> Result<Subscription, BrainHttpError> {
        self.open_stream(
            reqwest::Method::GET,
            "/v1/subscribe",
            query,
            Some(last_event_id),
        )
        .await
    }

    async fn open_stream(
        &self,
        method: reqwest::Method,
        path: &str,
        query: &SubscribeQuery,
        last_event_id: Option<&str>,
    ) -> Result<Subscription, BrainHttpError> {
        let url = format!("{}{path}", self.base);
        let mut request = self.scoped(
            self.http.request(method, &url).bearer_auth(&self.api_key),
            RouteLevel::Space,
        );
        if let Some(id) = last_event_id {
            let value = HeaderValue::from_bytes(id.as_bytes()).map_err(|error| {
                protocol_error(format!("invalid Last-Event-ID header: {error}"))
            })?;
            request = request.header("last-event-id", value);
        }
        let resp = trace_headers(request, crate::otel::current_context().as_ref())
            .query(query)
            .timeout(Duration::from_secs(u64::MAX / 2))
            .header(reqwest::header::ACCEPT, "text/event-stream")
            .send()
            .await
            .map_err(|e| BrainHttpError::transport(format!("subscribe to {url} failed: {e}")))?;

        let status = resp.status();
        if !status.is_success() {
            let request_id = response_request_id(resp.headers());
            let text = resp
                .text()
                .await
                .map_err(|e| BrainHttpError::transport(format!("read body from {url}: {e}")))?;
            return Err(
                BrainHttpError::from_body(status.as_u16(), &text).with_request_id(request_id)
            );
        }
        let content_type = resp
            .headers()
            .get(reqwest::header::CONTENT_TYPE)
            .map(HeaderValue::to_str)
            .transpose()
            .map_err(|error| {
                protocol_error(format!("invalid subscription Content-Type: {error}"))
                    .with_request_id(response_request_id(resp.headers()))
            })?
            .and_then(|value| value.split(';').next());
        if !content_type.is_some_and(|value| value.trim().eq_ignore_ascii_case("text/event-stream"))
        {
            return Err(
                protocol_error("subscription response must be text/event-stream")
                    .with_request_id(response_request_id(resp.headers())),
            );
        }
        Ok(Subscription::new(resp))
    }

    /// Send with overload retries and additional transient retries for idempotent verbs.
    async fn send<B, R>(
        &self,
        method: reqwest::Method,
        path: &str,
        body: Option<&B>,
        idempotent: bool,
    ) -> Result<R, BrainHttpError>
    where
        B: Serialize + ?Sized,
        R: DeserializeOwned,
    {
        self.send_with_query::<B, (), R>(method, path, None, body, idempotent)
            .await
    }

    /// [`Self::send`] with a query struct appended to the path. Its `None`
    /// fields skip (see `types`), so a default-constructed query sends no query
    /// string at all rather than a row of empty parameters.
    async fn send_with_query<B, Q, R>(
        &self,
        method: reqwest::Method,
        path: &str,
        query: Option<&Q>,
        body: Option<&B>,
        idempotent: bool,
    ) -> Result<R, BrainHttpError>
    where
        B: Serialize + ?Sized,
        Q: Serialize + ?Sized,
        R: DeserializeOwned,
    {
        self.send_using(
            Route {
                http: &self.http,
                level: RouteLevel::Space,
            },
            method,
            path,
            query,
            body,
            idempotent,
        )
        .await
    }

    /// [`Self::send`] for a namespace-level route: the request carries no
    /// `X-Brain-Space`, whatever space the client names.
    async fn send_namespace_level<B, R>(
        &self,
        http: &reqwest::Client,
        method: reqwest::Method,
        path: &str,
        body: Option<&B>,
        idempotent: bool,
    ) -> Result<R, BrainHttpError>
    where
        B: Serialize + ?Sized,
        R: DeserializeOwned,
    {
        self.send_using::<B, (), R>(
            Route {
                http,
                level: RouteLevel::Namespace,
            },
            method,
            path,
            None,
            body,
            idempotent,
        )
        .await
    }

    async fn send_using<B, Q, R>(
        &self,
        route: Route<'_>,
        method: reqwest::Method,
        path: &str,
        query: Option<&Q>,
        body: Option<&B>,
        idempotent: bool,
    ) -> Result<R, BrainHttpError>
    where
        B: Serialize + ?Sized,
        Q: Serialize + ?Sized,
        R: DeserializeOwned,
    {
        let write = http_write(&method, path);
        let key = self
            .idempotency_key
            .clone()
            .or_else(|| write.then(|| uuid::Uuid::new_v4().simple().to_string()));
        let trace = crate::otel::current_context();
        let mut attempt = 1u32;
        let mut remaining = self.retry.max_total_wait;
        loop {
            match self
                .send_once::<B, Q, R>(
                    route,
                    method.clone(),
                    path,
                    query,
                    body,
                    CallHeaders {
                        idempotency_key: key.as_deref(),
                        trace: trace.as_ref(),
                        strict_response: false,
                    },
                )
                .await
            {
                Ok(value) => return Ok(value),
                Err((err, retry_after)) => {
                    let refused_before_execution = err.status == 429
                        || (err.status == 503 && err.engine_code.as_deref() == Some("overloaded"));
                    if (write && key.as_deref().map_or(true, str::is_empty))
                        || !(idempotent || refused_before_execution)
                        || err.code == "protocol"
                        || !self.retry.should_retry(attempt, &err, retry_after)
                    {
                        return Err(*err);
                    }
                    let delay = if refused_before_execution {
                        self.retry.overload_delay(attempt, retry_after, remaining)
                    } else {
                        Some(self.retry.sleep_delay(attempt, retry_after))
                    };
                    let Some((delay, next)) = delay
                        .and_then(|delay| remaining.checked_sub(delay).map(|next| (delay, next)))
                    else {
                        return Err(*err);
                    };
                    remaining = next;
                    tokio::time::sleep(delay).await;
                    attempt += 1;
                }
            }
        }
    }

    /// One request attempt. On failure returns the error plus an optional
    /// server `Retry-After` hint for the retry scheduler.
    async fn send_once<B, Q, R>(
        &self,
        route: Route<'_>,
        method: reqwest::Method,
        path: &str,
        query: Option<&Q>,
        body: Option<&B>,
        headers: CallHeaders<'_>,
    ) -> Result<R, (Box<BrainHttpError>, Option<Duration>)>
    where
        B: Serialize + ?Sized,
        Q: Serialize + ?Sized,
        R: DeserializeOwned,
    {
        let url = format!("{}{}", self.base, path);
        let mut rb = self.scoped(
            route.http.request(method, &url).bearer_auth(&self.api_key),
            route.level,
        );
        rb = trace_headers(rb, headers.trace);
        if let Some(key) = headers.idempotency_key {
            rb = rb.header("idempotency-key", key);
        }
        if let Some(q) = query {
            rb = rb.query(q);
        }
        if let Some(b) = body {
            rb = rb.json(b);
        }
        #[cfg(test)]
        if let Some(requests) = &self.request_log {
            let request = rb.build().expect("build request for mock HTTP transport");
            requests.lock().unwrap().push(request);
            return Err((
                Box::new(BrainHttpError::from_body(400, "mock response")),
                None,
            ));
        }
        let resp = rb.send().await.map_err(|e| {
            let message = format!("request to {url} failed: {e}");
            let error = if headers.strict_response && e.is_builder() {
                protocol_error(message)
            } else {
                BrainHttpError::transport(message)
            };
            (Box::new(error), None)
        })?;
        let status = resp.status();
        let retry_after = parse_retry_after(resp.headers());
        let server_request_id = response_request_id(resp.headers());
        let text = resp.text().await.map_err(|e| {
            (
                Box::new(BrainHttpError::transport(format!(
                    "read body from {url}: {e}"
                ))),
                None,
            )
        })?;
        if !status.is_success() {
            return Err((
                Box::new(
                    BrainHttpError::from_body(status.as_u16(), &text)
                        .with_request_id(server_request_id),
                ),
                retry_after,
            ));
        }
        let decoded = if let Some(request_id) = server_request_id {
            serde_json::from_str::<serde_json::Value>(&text).and_then(|mut value| {
                if let Some(object) = value.as_object_mut() {
                    object.insert(
                        "server_request_id".into(),
                        serde_json::Value::String(request_id.to_string()),
                    );
                }
                serde_json::from_value(value)
            })
        } else {
            serde_json::from_str(&text)
        };
        decoded.map_err(|e| {
            let message = format!("decode {url} response: {e}");
            let error = protocol_error(message).with_request_id(server_request_id);
            (Box::new(error), None)
        })
    }
}

fn trace_headers(
    mut request: reqwest::RequestBuilder,
    trace: Option<&crate::TraceContext>,
) -> reqwest::RequestBuilder {
    if let Some(trace) = trace {
        request = request.header("traceparent", trace.traceparent.as_slice());
        if let Some(state) = &trace.tracestate {
            request = request.header("tracestate", state);
        }
    }
    request
}

fn http_write(method: &reqwest::Method, path: &str) -> bool {
    match *method {
        reqwest::Method::GET | reqwest::Method::HEAD => false,
        reqwest::Method::POST => {
            !matches!(
                path,
                "/v1/recall"
                    | "/v1/plan"
                    | "/v1/reason"
                    | "/v1/schema/validate"
                    | "/v1/query/explain"
                    | "/v1/query/trace"
                    | "/v1/llm-credential/verify"
            ) && !path.ends_with("/traverse")
        }
        _ => true,
    }
}

/// Read the Brain-assigned id carried in an HTTP response.
#[must_use]
pub fn response_request_id(headers: &reqwest::header::HeaderMap) -> Option<crate::ServerRequestId> {
    let header = headers.get("brain-server-request-id")?;
    let Ok(text) = header.to_str() else {
        return None;
    };
    if text.len() != 32
        || !text
            .bytes()
            .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
    {
        return None;
    }
    match u128::from_str_radix(text, 16) {
        Ok(id) => Some(crate::ServerRequestId(id)),
        Err(_) => None,
    }
}

#[cfg(test)]
mod credential_redaction_tests {
    use super::BrainHttpClient;

    #[test]
    fn debug_hides_the_bearer_key_and_keeps_the_base_url() {
        let client = BrainHttpClient::new("sk-live-DO-NOT-LOG", "https://edge.example");
        let shown = format!("{client:?}");
        assert!(!shown.contains("sk-live-DO-NOT-LOG"), "{shown}");
        assert!(shown.contains("https://edge.example"), "{shown}");
        assert!(shown.contains("[redacted]"), "{shown}");
    }
}

#[cfg(test)]
#[path = "../../tests/provider_key_http/cases.rs"]
mod provider_key_transport_tests;

#[cfg(test)]
#[path = "../../tests/http_request_scope/cases.rs"]
mod http_request_scope_tests;

#[cfg(test)]
mod overload_tests {
    use super::*;
    use tokio::io::{AsyncBufReadExt, AsyncWriteExt, BufReader};
    use tokio::net::TcpListener;

    async fn exercise_overload(
        keyed: bool,
        refusals: usize,
        budget_ms: u64,
        expected: usize,
        rate_limited: bool,
    ) {
        let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let base = format!("http://{}", listener.local_addr().unwrap());
        let mut client =
            BrainHttpClient::new("brain_test", base).with_retry_policy(HttpRetryPolicy {
                max_total_wait: Duration::from_millis(budget_ms),
                ..HttpRetryPolicy::new(3, Duration::ZERO, Duration::ZERO)
            });
        if !keyed {
            client.idempotency_key = Some(String::new());
        }

        let serve = async {
            let mut first_key = None;
            let mut last_refusal = None::<tokio::time::Instant>;
            for attempt in 1..=expected {
                let (socket, _) = listener.accept().await.unwrap();
                if let Some(sent) = last_refusal {
                    assert!(sent.elapsed() >= Duration::from_secs(1));
                }
                let mut socket = BufReader::new(socket);
                let mut key = String::new();
                let mut line = String::new();
                loop {
                    assert_ne!(socket.read_line(&mut line).await.unwrap(), 0);
                    if line == "\r\n" {
                        break;
                    }
                    if let Some(header) = line.strip_prefix("idempotency-key:") {
                        key = header.trim().to_owned();
                    }
                    line.clear();
                }
                assert_eq!(!key.is_empty(), keyed);
                assert_eq!(first_key.get_or_insert_with(|| key.clone()), &key);

                let (status, hint, body) = if attempt <= refusals {
                    last_refusal = Some(tokio::time::Instant::now());
                    if rate_limited {
                        (
                            "429 Too Many Requests",
                            "retry-after: 1\r\n",
                            r#"{"code":"rate_limited","detail":"busy"}"#,
                        )
                    } else {
                        (
                            "503 Service Unavailable",
                            "retry-after: 1\r\n",
                            r#"{"engine_code":"overloaded","detail":"busy"}"#,
                        )
                    }
                } else {
                    ("200 OK", "", r#"{"entity_id":"42"}"#)
                };
                let response = format!(
                    "HTTP/1.1 {status}\r\n{hint}connection: close\r\ncontent-length: {}\r\n\r\n{body}",
                    body.len()
                );
                socket
                    .get_mut()
                    .write_all(response.as_bytes())
                    .await
                    .unwrap();
            }
            // Keep accepting during the client's next backoff to catch extra attempts.
            assert!(
                tokio::time::timeout(Duration::from_millis(1250), listener.accept())
                    .await
                    .is_err()
            );
        };
        let call = async {
            let result = client
                .create_entity(&CreateEntityInput {
                    entity_type_id: 1,
                    canonical_name: "fact".into(),
                    aliases: Vec::new(),
                })
                .await;
            if expected > refusals {
                assert_eq!(result.unwrap().entity_id, "42");
            } else {
                let err = result.unwrap_err();
                if rate_limited {
                    assert_eq!(err.status, 429);
                    assert_eq!(err.code, "rate_limited");
                } else {
                    assert_eq!(err.status, 503);
                    assert_eq!(err.engine_code.as_deref(), Some("overloaded"));
                }
            }
        };
        tokio::time::timeout(Duration::from_secs(6), async { tokio::join!(serve, call) })
            .await
            .unwrap();
    }

    #[tokio::test]
    async fn http_overload_reuses_the_write_key_and_honors_the_hint() {
        exercise_overload(true, 1, 3000, 2, false).await;
        exercise_overload(true, 1, 3000, 2, true).await;
    }

    #[tokio::test]
    async fn http_overload_returns_the_error_at_the_attempt_limit() {
        exercise_overload(true, 4, 5000, 3, false).await;
        exercise_overload(true, 4, 5000, 3, true).await;
    }

    #[tokio::test]
    async fn http_overload_returns_the_error_at_the_wait_limit() {
        exercise_overload(true, 4, 1500, 2, false).await;
        exercise_overload(true, 4, 1500, 2, true).await;
    }

    #[tokio::test]
    async fn http_overload_does_not_replay_a_keyless_write() {
        exercise_overload(false, 1, 3000, 1, false).await;
        exercise_overload(false, 1, 3000, 1, true).await;
    }
}
