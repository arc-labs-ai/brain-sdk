//! The one error type the HTTP client returns.

use std::fmt;

/// Reasons the server can refuse a provider API prefix.
#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum LlmCredentialBaseUrlProblem {
    /// Malformed or missing URL.
    Invalid,
    /// URL scheme refused.
    Scheme,
    /// URL includes userinfo.
    Userinfo,
    /// URL includes a fragment.
    Fragment,
    /// URL includes a query.
    Query,
    /// The official API prefix is missing.
    Path,
    /// Loopback destination.
    Loopback,
    /// Private destination.
    Private,
    /// Link-local destination.
    LinkLocal,
    /// Carrier-grade NAT destination.
    Cgnat,
    /// Multicast destination.
    Multicast,
    /// Unspecified destination.
    Unspecified,
    /// Cloud metadata destination.
    Metadata,
    /// The provider attempted a redirect.
    Redirect,
    /// A keyless update would register a credential or change its provider
    /// or endpoint, which requires a fresh key (HTTP 409).
    KeyRequired,
}

/// One per-field problem from a validation failure, as the cloud gateway's
/// RFC 9457 body reports them in `errors[]`.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct FieldError {
    /// The request field that was rejected, e.g. `"email"`.
    pub field: String,
    /// A stable per-field code, when the server sends one.
    pub code: Option<String>,
    /// What is wrong with that field.
    pub message: String,
}

/// A Brain HTTP edge failure. Mirrors the Python/TypeScript `BrainHttpError`:
/// `status` (`0` for transport failures), `code`, `message`.
#[derive(Clone, Debug)]
pub struct BrainHttpError {
    /// HTTP status, or `0` for a transport failure.
    pub status: u16,
    /// Stable error code (`"transport"` for network failures).
    pub code: String,
    /// Human-readable message.
    pub message: String,
    /// Per-field problems on a validation failure, when the server reports
    /// them. Empty for every other failure.
    pub field_errors: Vec<FieldError>,
    /// Engine-specific code from the edge envelope, when present.
    pub engine_code: Option<String>,
    /// Brain operation metadata, when present in the response.
    pub metadata: Option<Box<HttpErrorMetadata>>,
}

/// Receipt and precondition facts attached to an HTTP error.
#[derive(Clone, Debug, Default)]
pub struct HttpErrorMetadata {
    /// Brain-assigned request identity.
    pub server_request_id: Option<crate::ServerRequestId>,
    /// Accounting facts, when Brain answered.
    pub receipt: Option<super::types::HttpReceipt>,
    /// Expected value on a failed precondition.
    pub expected: Option<serde_json::Value>,
    /// Actual value on a failed precondition.
    pub actual: Option<serde_json::Value>,
}

impl BrainHttpError {
    /// Decode a provider URL problem into its known reason: an HTTP 422 URL
    /// refusal, or the HTTP 409 refusal of a keyless provider or URL change.
    #[must_use]
    pub fn llm_credential_base_url_problem(&self) -> Option<LlmCredentialBaseUrlProblem> {
        use LlmCredentialBaseUrlProblem as Problem;
        let reason = self.code.strip_prefix("llm_credential.base_url_")?;
        if reason == "key_required" {
            return (self.status == 409).then_some(Problem::KeyRequired);
        }
        if self.status != 422 {
            return None;
        }
        Some(match reason {
            "invalid" => Problem::Invalid,
            "scheme" => Problem::Scheme,
            "userinfo" => Problem::Userinfo,
            "fragment" => Problem::Fragment,
            "query" => Problem::Query,
            "path" => Problem::Path,
            "loopback" => Problem::Loopback,
            "private" => Problem::Private,
            "link_local" => Problem::LinkLocal,
            "cgnat" => Problem::Cgnat,
            "multicast" => Problem::Multicast,
            "unspecified" => Problem::Unspecified,
            "metadata" => Problem::Metadata,
            "redirect" => Problem::Redirect,
            _ => return None,
        })
    }

    /// Brain-assigned request identity.
    #[must_use]
    pub fn server_request_id(&self) -> Option<crate::ServerRequestId> {
        self.metadata
            .as_ref()
            .and_then(|metadata| metadata.server_request_id)
    }

    /// Accounting facts attached to this response.
    #[must_use]
    pub fn receipt(&self) -> Option<&super::types::HttpReceipt> {
        self.metadata
            .as_ref()
            .and_then(|metadata| metadata.receipt.as_ref())
    }

    /// Set the identity read from the HTTP response headers.
    #[must_use]
    pub fn with_request_id(mut self, id: Option<crate::ServerRequestId>) -> Self {
        if let Some(id) = id {
            self.metadata
                .get_or_insert_with(Box::default)
                .server_request_id = Some(id);
        }
        self
    }

    /// A client-side configuration failure, raised before any request is
    /// attempted. `status` is `0` and `code` is `"config"`, matching what the
    /// Python and TypeScript clients raise for the same conditions.
    pub(crate) fn config(message: impl Into<String>) -> Self {
        Self {
            status: 0,
            code: "config".into(),
            message: message.into(),
            field_errors: Vec::new(),
            engine_code: None,
            metadata: None,
        }
    }

    /// A transport-level failure (could not complete the request).
    pub(crate) fn transport(message: impl Into<String>) -> Self {
        Self {
            status: 0,
            code: "transport".into(),
            message: message.into(),
            field_errors: Vec::new(),
            engine_code: None,
            metadata: None,
        }
    }

    /// Read the HTTP problem detail and any associated Brain receipt.
    pub(crate) fn from_body(status: u16, body: &str) -> Self {
        let (mut code, mut message) = ("http_error".to_string(), format!("HTTP {status}"));
        let mut field_errors = Vec::new();
        let mut engine_code = None;
        let mut receipt = None;
        let mut expected = None;
        let mut actual = None;
        match serde_json::from_str::<serde_json::Value>(body) {
            Ok(v) => {
                engine_code = v
                    .get("engine_code")
                    .and_then(|v| v.as_str())
                    .map(str::to_string);
                expected = v.get("expected").cloned();
                actual = v.get("actual").cloned();
                if let Some(value) = v.get("receipt") {
                    match serde_json::from_value(value.clone()) {
                        Ok(value) => receipt = Some(value),
                        Err(error) => message = format!("{message}: invalid receipt: {error}"),
                    }
                }
                if let Some(c) = v.get("code").and_then(|c| c.as_str()).or_else(|| {
                    v.get("type")
                        .and_then(|t| t.as_str())
                        .and_then(|t| t.rsplit('/').next())
                }) {
                    code = c.to_string();
                }
                if let Some(m) = v
                    .get("detail")
                    .and_then(|d| d.as_str())
                    .or_else(|| v.get("title").and_then(|t| t.as_str()))
                {
                    message = m.to_string();
                }
                field_errors = parse_field_errors(v.get("errors"));
                if !field_errors.is_empty() {
                    // "one or more fields are invalid" says nothing; name
                    // the fields.
                    message = field_errors
                        .iter()
                        .map(|e| format!("{}: {}", e.field, e.message))
                        .collect::<Vec<_>>()
                        .join("; ");
                }
            }
            // Not JSON — keep the raw text rather than a bare "HTTP 500".
            Err(_) if !body.is_empty() => message = body.to_string(),
            Err(_) => {}
        }
        Self {
            status,
            code,
            message,
            field_errors,
            engine_code,
            metadata: (receipt.is_some() || expected.is_some() || actual.is_some()).then(|| {
                Box::new(HttpErrorMetadata {
                    server_request_id: None,
                    receipt,
                    expected,
                    actual,
                })
            }),
        }
    }

    /// Whether the request named a space that does not exist: the gateway's
    /// `404 space.not_found` for a space the key may not create, or the
    /// engine's 400 `invalid_argument` whose message starts with
    /// `"space not found"` for a space that was never created.
    ///
    /// Every read and write in a space is refused this way until the space
    /// exists. Create it with [`crate::BrainHttpClient::create_space`], or use
    /// a namespace key with `space:create`, then repeat the request.
    #[must_use]
    pub fn is_space_not_found(&self) -> bool {
        self.is_gateway_refusal(404, "space.not_found")
            || self
                .invalid_argument_message()
                .is_some_and(|message| message.starts_with("space not found"))
    }

    /// Whether a namespace key sent a memory request without
    /// `X-Brain-Space`: `400 scope.space_required`. A namespace key has no
    /// default space; name one with [`crate::BrainHttpClient::with_space`].
    #[must_use]
    pub fn is_space_required(&self) -> bool {
        self.is_gateway_refusal(400, "scope.space_required")
    }

    /// Whether `X-Brain-Space` is neither a space UUID nor a slug:
    /// `400 scope.space_invalid`. [`crate::BrainHttpClient::with_space`]
    /// refuses such a value before sending, so this comes from a header set
    /// outside the SDK.
    #[must_use]
    pub fn is_space_invalid(&self) -> bool {
        self.is_gateway_refusal(400, "scope.space_invalid")
    }

    /// Whether a namespace-level route received `X-Brain-Space`:
    /// `400 scope.space_not_applicable`. The provider credential and the
    /// analytics routes belong to the namespace, not to one space.
    #[must_use]
    pub fn is_space_not_applicable(&self) -> bool {
        self.is_gateway_refusal(400, "scope.space_not_applicable")
    }

    /// Whether a space key named a space other than its own:
    /// `403 scope.space_forbidden`. A space key addresses only the space it
    /// was minted for; no retry succeeds with the same key and space.
    #[must_use]
    pub fn is_space_forbidden(&self) -> bool {
        self.is_gateway_refusal(403, "scope.space_forbidden")
    }

    /// Whether creating the named space on first use would exceed the
    /// namespace's space limit: `403 space.limit_reached`. Address an
    /// existing space, or delete one, before naming a new slug.
    #[must_use]
    pub fn is_space_limit_reached(&self) -> bool {
        self.is_gateway_refusal(403, "space.limit_reached")
    }

    /// Whether the server answered `status` with problem `code`.
    fn is_gateway_refusal(&self, status: u16, code: &str) -> bool {
        self.status == status && self.code == code
    }

    /// Whether the operation is refused on an exact space: HTTP 400 with
    /// engine code `exact_space_unsupported`.
    ///
    /// A created space refuses entity update, rename, merge, unmerge and
    /// tombstone; relation supersede and tombstone; statement supersede,
    /// tombstone, retract, void, conflict resolution and retier; and a
    /// relation create that carries properties. A claim is corrected by
    /// writing a new memory or creating a new statement. No retry or
    /// different argument makes the operation succeed on that space.
    #[must_use]
    pub fn is_unsupported_on_exact_space(&self) -> bool {
        self.status == 400 && self.engine_code.as_deref() == Some("exact_space_unsupported")
    }

    /// The message of a 400 the engine answered with `invalid_argument`.
    fn invalid_argument_message(&self) -> Option<&str> {
        (self.status == 400 && self.engine_code.as_deref() == Some("invalid_argument"))
            .then_some(self.message.as_str())
    }
}

/// The well-formed entries of an RFC 9457 `errors[]`. An entry without both a
/// `field` and a `message` is dropped rather than rendered as a half-empty
/// "`: `" line in the joined message.
fn parse_field_errors(errors: Option<&serde_json::Value>) -> Vec<FieldError> {
    let Some(items) = errors.and_then(|e| e.as_array()) else {
        return Vec::new();
    };
    items
        .iter()
        .filter_map(|e| {
            Some(FieldError {
                field: e.get("field")?.as_str()?.to_string(),
                code: e.get("code").and_then(|c| c.as_str()).map(str::to_string),
                message: e.get("message")?.as_str()?.to_string(),
            })
        })
        .collect()
}

impl fmt::Display for BrainHttpError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(f, "[{} {}] {}", self.status, self.code, self.message)
    }
}

impl std::error::Error for BrainHttpError {}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_edge_problem_is_read() {
        let e = BrainHttpError::from_body(
            404,
            r#"{"type":"https://errors.arc-labs.ai/resource/not-found","code":"resource.not_found","detail":"no"}"#,
        );
        assert_eq!(
            (e.status, e.code.as_str(), e.message.as_str()),
            (404, "resource.not_found", "no")
        );
        assert_eq!(e.field_errors, [] as [FieldError; 0]);
        assert_eq!(e.engine_code, None);
    }

    #[test]
    fn edge_field_errors_and_engine_code_keep_the_engine_message() {
        let e = BrainHttpError::from_body(
            400,
            r#"{"type":"https://errors.arc-labs.ai/request/invalid","code":"request.invalid","engine_code":"invalid_argument","detail":"text must not be empty","errors":[{"field":"text","code":"invalid_argument","message":"text must not be empty"}]}"#,
        );
        assert_eq!(e.field_errors[0].field, "text");
        assert_eq!(e.engine_code.as_deref(), Some("invalid_argument"));
        assert_eq!(e.message, "text: text must not be empty");
    }

    #[test]
    fn problem_json_field_errors_replace_the_useless_summary() {
        // A 422 whose message is "one or more fields are invalid" tells the
        // caller nothing; the per-field entries are the whole point of it.
        let e = BrainHttpError::from_body(
            422,
            r#"{"code":"validation.failed","title":"Unprocessable",
                "detail":"one or more fields are invalid",
                "errors":[{"field":"email","code":"format","message":"must be valid"},
                          {"field":"name","message":"required"},
                          {"code":"orphan"}]}"#,
        );
        assert_eq!(e.code, "validation.failed");
        assert_eq!(e.message, "email: must be valid; name: required");
        assert_eq!(
            e.field_errors.len(),
            2,
            "the entry with no field is dropped"
        );
        assert_eq!(e.field_errors[0].code.as_deref(), Some("format"));
        assert_eq!(e.field_errors[1].code, None);
    }

    #[test]
    fn problem_json_without_field_errors_falls_back_to_detail_then_title() {
        let detail = BrainHttpError::from_body(
            409,
            r#"{"code":"resource.conflict","title":"T","detail":"D"}"#,
        );
        assert_eq!(detail.message, "D");
        let title = BrainHttpError::from_body(409, r#"{"code":"resource.conflict","title":"T"}"#);
        assert_eq!(title.message, "T");
        let neither = BrainHttpError::from_body(409, r#"{"code":"resource.conflict"}"#);
        assert_eq!(neither.message, "HTTP 409");
    }

    #[test]
    fn error_never_created_space_is_space_not_found() {
        let e = BrainHttpError::from_body(
            400,
            r#"{"type":"https://errors.arc-labs.ai/request/invalid","code":"request.invalid","engine_code":"invalid_argument","detail":"space not found: this space was never created; create it with SPACE_CREATE first"}"#,
        );
        assert!(e.is_space_not_found());
        assert!(!e.is_unsupported_on_exact_space());
    }

    #[test]
    fn error_exact_space_refusal_is_recognised() {
        let typed_body = r#"{"type":"https://errors.arc-labs.ai/request/invalid","code":"request.invalid","engine_code":"exact_space_unsupported","detail":"Cannot execute this command here."}"#;
        let typed = BrainHttpError::from_body(400, typed_body);
        assert!(typed.is_unsupported_on_exact_space());
        assert!(!typed.is_space_not_found());

        let wrong_status = BrainHttpError::from_body(404, typed_body);
        assert!(
            !wrong_status.is_unsupported_on_exact_space(),
            "wrong HTTP status"
        );

        let legacy = BrainHttpError::from_body(
            400,
            r#"{"type":"https://errors.arc-labs.ai/request/invalid","code":"request.invalid","engine_code":"invalid_argument","detail":"ENTITY_MERGE is not supported on an exact space"}"#,
        );
        assert!(
            !legacy.is_unsupported_on_exact_space(),
            "generic engine code"
        );

        let missing = BrainHttpError::from_body(
            400,
            r#"{"type":"https://errors.arc-labs.ai/request/invalid","code":"request.invalid","detail":"ENTITY_MERGE is not supported on an exact space"}"#,
        );
        assert!(
            !missing.is_unsupported_on_exact_space(),
            "missing engine code"
        );

        let space_required = BrainHttpError::from_body(
            400,
            r#"{"type":"https://errors.arc-labs.ai/request/invalid","code":"request.invalid","engine_code":"space_required","detail":"ENTITY_MERGE is not supported on an exact space"}"#,
        );
        assert!(
            !space_required.is_unsupported_on_exact_space(),
            "space required"
        );
    }

    #[test]
    fn error_engine_space_not_found_needs_the_invalid_argument_engine_code() {
        let no_engine_code = BrainHttpError::from_body(
            400,
            r#"{"type":"https://errors.arc-labs.ai/request/invalid","code":"request.invalid","detail":"space not found: x"}"#,
        );
        assert!(!no_engine_code.is_space_not_found());
        assert!(!BrainHttpError::transport("space not found").is_space_not_found());
    }

    fn problem(status: u16, code: &str) -> BrainHttpError {
        BrainHttpError::from_body(
            status,
            &format!(
                r#"{{"type":"about:blank","title":"T","status":{status},"code":"{code}","detail":"D"}}"#
            ),
        )
    }

    #[test]
    fn error_scope_refusals_are_recognised_by_status_and_code() {
        type Predicate = fn(&BrainHttpError) -> bool;
        let cases: [(u16, &str, Predicate); 6] = [
            (
                400,
                "scope.space_required",
                BrainHttpError::is_space_required,
            ),
            (400, "scope.space_invalid", BrainHttpError::is_space_invalid),
            (
                400,
                "scope.space_not_applicable",
                BrainHttpError::is_space_not_applicable,
            ),
            (
                403,
                "scope.space_forbidden",
                BrainHttpError::is_space_forbidden,
            ),
            (
                403,
                "space.limit_reached",
                BrainHttpError::is_space_limit_reached,
            ),
            (404, "space.not_found", BrainHttpError::is_space_not_found),
        ];
        for (i, (status, code, predicate)) in cases.iter().enumerate() {
            let e = problem(*status, code);
            assert!(predicate(&e), "{code}");
            for (j, (_, _, other)) in cases.iter().enumerate() {
                if i != j {
                    assert!(!other(&e), "{code} matched another predicate");
                }
            }
            assert!(
                !predicate(&problem(500, code)),
                "{code} at the wrong status"
            );
        }
        assert!(!problem(400, "scope.space_unknown").is_space_invalid());
        assert!(!BrainHttpError::transport("scope.space_invalid").is_space_invalid());
        assert!(!BrainHttpError::transport("scope.space_required").is_space_required());
    }

    #[test]
    fn a_non_json_body_is_kept_verbatim() {
        let e = BrainHttpError::from_body(502, "upstream exploded");
        assert_eq!(
            (e.code.as_str(), e.message.as_str()),
            ("http_error", "upstream exploded")
        );
    }
}
