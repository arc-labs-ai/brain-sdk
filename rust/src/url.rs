//! Parsing and redacted rendering for Brain connection URLs.

use std::fmt;
use std::net::{IpAddr, Ipv6Addr};
use std::time::Duration;

use crate::client::{Auth, ClientConfig, TlsConfig};
use crate::error::{BrainError, Result};
use crate::http::BrainHttpClientConfig;

/// The documented environment variable used by [`BrainUrl::from_env`].
pub const BRAIN_URL_ENV: &str = "BRAIN_URL";

/// Stable machine-readable reasons for refusing a connection URL.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum UrlErrorCode {
    /// The scheme is absent or unsupported.
    UnsupportedScheme,
    /// No credential was supplied.
    MissingCredential,
    /// The credential has the wrong prefix.
    CredentialPrefix,
    /// A username/password two-slot form was used.
    CredentialTwoSlot,
    /// The credential contains percent encoding.
    CredentialEncoding,
    /// The credential secret is shorter than the corpus minimum.
    CredentialTooShort,
    /// A second path segment attempted to name a space.
    SpaceInPath,
    /// The reserved space query parameter was used.
    SpaceParam,
    /// The sslmode value is not accepted.
    SslmodeUnsupported,
    /// Plaintext was requested for a non-loopback host.
    PlaintextRemoteHost,
    /// The port is absent, malformed, zero, or out of range.
    InvalidPort,
    /// The host is absent or malformed.
    MissingHost,
    /// The namespace is not one legal path segment.
    InvalidNamespace,
    /// A query parameter is not recognized.
    UnknownParam,
    /// A query parameter occurs more than once.
    DuplicateParam,
    /// A URL fragment was supplied.
    FragmentPresent,
    /// A timeout is malformed or zero.
    InvalidTimeout,
}

impl UrlErrorCode {
    /// The corpus spelling of this refusal code.
    #[must_use]
    pub const fn as_str(self) -> &'static str {
        match self {
            Self::UnsupportedScheme => "unsupported_scheme",
            Self::MissingCredential => "missing_credential",
            Self::CredentialPrefix => "credential_prefix",
            Self::CredentialTwoSlot => "credential_two_slot",
            Self::CredentialEncoding => "credential_encoding",
            Self::CredentialTooShort => "credential_too_short",
            Self::SpaceInPath => "space_in_path",
            Self::SpaceParam => "space_param",
            Self::SslmodeUnsupported => "sslmode_unsupported",
            Self::PlaintextRemoteHost => "plaintext_remote_host",
            Self::InvalidPort => "invalid_port",
            Self::MissingHost => "missing_host",
            Self::InvalidNamespace => "invalid_namespace",
            Self::UnknownParam => "unknown_param",
            Self::DuplicateParam => "duplicate_param",
            Self::FragmentPresent => "fragment_present",
            Self::InvalidTimeout => "invalid_timeout",
        }
    }
}

impl fmt::Display for UrlErrorCode {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(self.as_str())
    }
}

/// Endpoint selected by the URL scheme.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Endpoint {
    /// Brain.s native wire: CBOR payloads in `BRN0` frames over TCP.
    Wire,
    /// The HTTP edge, which speaks JSON over HTTP.
    Http,
}

/// Transport security selected by `sslmode`.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum SslMode {
    /// TLS, with the peer.s certificate chain and name both verified.
    VerifyFull,
    /// TLS is mandatory; satisfied by the same verified transport as
    /// [`SslMode::VerifyFull`], so it is a floor rather than a relaxation.
    Require,
    /// Plaintext TCP. Accepted only for a loopback host, where there is no
    /// network for a credential to cross.
    Disable,
}

impl SslMode {
    /// Canonical `sslmode` value.
    #[must_use]
    pub const fn as_str(self) -> &'static str {
        match self {
            Self::VerifyFull => "verify-full",
            Self::Require => "require",
            Self::Disable => "disable",
        }
    }
}

/// A parsed Brain connection URL. Its credential is intentionally private.
#[derive(Clone)]
pub struct BrainUrl {
    endpoint: Endpoint,
    credential: String,
    host: String,
    port: u16,
    namespace: Option<String>,
    sslmode: SslMode,
    connect_timeout: Option<Duration>,
    request_timeout: Option<Duration>,
}

impl fmt::Display for BrainUrl {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(
            f,
            "{}://{}@{}:{}",
            self.scheme(),
            self.redacted_credential(),
            self.url_host(),
            self.port
        )?;
        if let Some(ns) = &self.namespace {
            write!(f, "/{ns}")?;
        }
        write!(f, "?sslmode={}", self.sslmode.as_str())?;
        if let Some(ms) = millis(self.connect_timeout) {
            write!(f, "&connect_timeout_ms={ms}")?;
        }
        if let Some(ms) = millis(self.request_timeout) {
            write!(f, "&request_timeout_ms={ms}")?;
        }
        Ok(())
    }
}

impl fmt::Debug for BrainUrl {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        fmt::Display::fmt(self, f)
    }
}

impl BrainUrl {
    /// Parse a Brain connection URL.
    pub fn parse(input: &str) -> Result<Self> {
        if input.is_empty() {
            return Err(url_err(
                UrlErrorCode::UnsupportedScheme,
                "scheme is required",
            ));
        }
        let (scheme, rest) = input.split_once("://").ok_or_else(|| {
            url_err(
                UrlErrorCode::UnsupportedScheme,
                "scheme must be brain or brain+https",
            )
        })?;
        let endpoint = match scheme.to_ascii_lowercase().as_str() {
            "brain" => Endpoint::Wire,
            "brain+https" => Endpoint::Http,
            _ => {
                return Err(url_err(
                    UrlErrorCode::UnsupportedScheme,
                    "unsupported scheme; expected brain or brain+https",
                ))
            }
        };
        if rest.contains('#') {
            return Err(url_err(
                UrlErrorCode::FragmentPresent,
                "fragment is not allowed in a connection URL",
            ));
        }
        let (main, query) = rest
            .split_once('?')
            .map_or((rest, None), |(a, b)| (a, Some(b)));
        let (authority, path) = main
            .split_once('/')
            .map_or((main, None), |(a, b)| (a, Some(b)));
        let (userinfo, hostport) = authority
            .rsplit_once('@')
            .ok_or_else(|| url_err(UrlErrorCode::MissingCredential, "credential is required"))?;
        let credential = parse_credential(userinfo)?;
        let (host, explicit_port) = parse_host_port(hostport)?;
        let namespace = parse_namespace(path)?;
        let params = Params::parse(query)?;
        let sslmode = params.sslmode.unwrap_or(SslMode::VerifyFull);
        if sslmode == SslMode::Disable && !is_loopback(&host) {
            return Err(url_err(
                UrlErrorCode::PlaintextRemoteHost,
                "sslmode=disable is allowed only for a loopback host",
            ));
        }
        let port = explicit_port.unwrap_or(match (endpoint, sslmode) {
            (Endpoint::Http, SslMode::Disable) => 80,
            (Endpoint::Http, _) => 443,
            (Endpoint::Wire, _) => 18080,
        });
        Ok(Self {
            endpoint,
            credential,
            host,
            port,
            namespace,
            sslmode,
            connect_timeout: params.connect_timeout,
            request_timeout: params.request_timeout,
        })
    }

    /// Parse the URL from `BRAIN_URL`.
    pub fn from_env() -> Result<Self> {
        Self::parse(
            &std::env::var(BRAIN_URL_ENV)
                .map_err(|_| url_err(UrlErrorCode::UnsupportedScheme, "BRAIN_URL is not set"))?,
        )
    }
    /// The selected endpoint.
    #[must_use]
    pub const fn endpoint(&self) -> Endpoint {
        self.endpoint
    }
    /// The normalized host.
    #[must_use]
    pub fn host(&self) -> &str {
        &self.host
    }
    /// The resolved port.
    #[must_use]
    pub const fn port(&self) -> u16 {
        self.port
    }
    /// The optional namespace assertion.
    #[must_use]
    pub fn namespace(&self) -> Option<&str> {
        self.namespace.as_deref()
    }
    /// The selected SSL mode.
    #[must_use]
    pub const fn sslmode(&self) -> SslMode {
        self.sslmode
    }
    /// The optional connect timeout.
    #[must_use]
    pub const fn connect_timeout(&self) -> Option<Duration> {
        self.connect_timeout
    }
    /// The optional request timeout.
    #[must_use]
    pub const fn request_timeout(&self) -> Option<Duration> {
        self.request_timeout
    }

    /// Consume the URL into the existing client configuration seam.
    #[must_use]
    pub fn into_parts(self) -> (String, u16, ClientConfig) {
        let mut config = ClientConfig::new(Auth::Token(self.credential.into_bytes()));
        config.connect_timeout = self.connect_timeout;
        config.request_timeout = self.request_timeout;
        config.tls = match self.sslmode {
            SslMode::Disable => None,
            SslMode::VerifyFull | SslMode::Require => Some(TlsConfig {
                additional_root_pem: None,
                server_name: Some(self.host.clone()),
            }),
        };
        (self.host, self.port, config)
    }

    /// Consume this URL into the HTTP client's configuration seam.
    pub fn into_http_options(self) -> Result<BrainHttpClientConfig> {
        if self.endpoint != Endpoint::Http {
            return Err(url_err(
                UrlErrorCode::UnsupportedScheme,
                "the wire scheme addresses the native data plane; brain+https:// addresses the HTTP edge",
            ));
        }
        let host = if self.host.contains(':') {
            format!("[{}]", self.host)
        } else {
            self.host.clone()
        };
        Ok(BrainHttpClientConfig {
            api_key: self.credential,
            base_url: format!(
                "{}://{}:{}",
                if self.sslmode == SslMode::Disable {
                    "http"
                } else {
                    "https"
                },
                host,
                self.port
            ),
            timeout: self.request_timeout.unwrap_or(crate::http::DEFAULT_TIMEOUT),
        })
    }

    fn scheme(&self) -> &'static str {
        match self.endpoint {
            Endpoint::Wire => "brain",
            Endpoint::Http => "brain+https",
        }
    }
    fn redacted_credential(&self) -> String {
        format!("brain_{}…", &self.credential[6..14])
    }
    fn url_host(&self) -> String {
        if self.host.parse::<Ipv6Addr>().is_ok() {
            format!("[{}]", self.host)
        } else {
            self.host.clone()
        }
    }
}

fn millis(value: Option<Duration>) -> Option<u128> {
    value.map(|d| d.as_millis())
}
fn url_err(code: UrlErrorCode, message: impl Into<String>) -> BrainError {
    BrainError::Url {
        code,
        message: message.into(),
    }
}

struct Params {
    sslmode: Option<SslMode>,
    connect_timeout: Option<Duration>,
    request_timeout: Option<Duration>,
}
impl Params {
    fn parse(query: Option<&str>) -> Result<Self> {
        let mut p = Self {
            sslmode: None,
            connect_timeout: None,
            request_timeout: None,
        };
        let Some(query) = query else { return Ok(p) };
        if query.is_empty() {
            return Ok(p);
        }
        for pair in query.split('&') {
            let (key, value) = pair.split_once('=').ok_or_else(|| {
                url_err(
                    UrlErrorCode::UnknownParam,
                    "connection URL parameters require key=value",
                )
            })?;
            match key {
                "sslmode" => {
                    if p.sslmode.is_some() {
                        return Err(url_err(
                            UrlErrorCode::DuplicateParam,
                            "duplicate parameter sslmode",
                        ));
                    }
                    p.sslmode = Some(match value { "verify-full" => SslMode::VerifyFull, "require" => SslMode::Require, "disable" => SslMode::Disable, _ => return Err(url_err(UrlErrorCode::SslmodeUnsupported, "sslmode must be verify-full, require, or disable (default verify-full)")) });
                }
                "connect_timeout_ms" => {
                    p.connect_timeout = Some(parse_timeout(
                        value,
                        "connect_timeout_ms",
                        p.connect_timeout.is_some(),
                    )?);
                }
                "request_timeout_ms" => {
                    p.request_timeout = Some(parse_timeout(
                        value,
                        "request_timeout_ms",
                        p.request_timeout.is_some(),
                    )?);
                }
                "space" => {
                    return Err(url_err(
                        UrlErrorCode::SpaceParam,
                        "space is selected per request, not in a connection URL",
                    ))
                }
                "namespace" => {
                    return Err(url_err(
                        UrlErrorCode::UnknownParam,
                        "namespace belongs in the path, not a query parameter",
                    ))
                }
                _ => {
                    return Err(url_err(
                        UrlErrorCode::UnknownParam,
                        format!("unknown parameter '{key}'"),
                    ))
                }
            }
        }
        Ok(p)
    }
}

fn parse_timeout(value: &str, key: &str, duplicate: bool) -> Result<Duration> {
    if duplicate {
        return Err(url_err(
            UrlErrorCode::DuplicateParam,
            format!("duplicate parameter {key}"),
        ));
    }
    let ms = value.parse::<u64>().map_err(|_| {
        url_err(
            UrlErrorCode::InvalidTimeout,
            format!("{key} must be a whole number of milliseconds"),
        )
    })?;
    if ms == 0 {
        return Err(url_err(
            UrlErrorCode::InvalidTimeout,
            format!("{key} must be greater than zero"),
        ));
    }
    Ok(Duration::from_millis(ms))
}

fn parse_credential(value: &str) -> Result<String> {
    if value.contains('%') {
        return Err(url_err(
            UrlErrorCode::CredentialEncoding,
            "credential percent encoding is not allowed",
        ));
    }
    if value.contains(':') {
        return Err(url_err(
            UrlErrorCode::CredentialTwoSlot,
            "credential has no username; use one credential slot",
        ));
    }
    let body = value.strip_prefix("brain_").ok_or_else(|| {
        url_err(
            UrlErrorCode::CredentialPrefix,
            "credential must begin with brain_",
        )
    })?;
    if body.len() < 20
        || !body
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || b == b'-' || b == b'_')
    {
        return Err(url_err(
            UrlErrorCode::CredentialTooShort,
            "credential is truncated or too short",
        ));
    }
    Ok(value.to_string())
}

fn parse_host_port(value: &str) -> Result<(String, Option<u16>)> {
    if value.is_empty() {
        return Err(url_err(UrlErrorCode::MissingHost, "host is required"));
    }
    let (raw_host, raw_port) = if let Some(rest) = value.strip_prefix('[') {
        let (h, tail) = rest
            .split_once(']')
            .ok_or_else(|| url_err(UrlErrorCode::MissingHost, "host is malformed"))?;
        (h, tail.strip_prefix(':'))
    } else {
        match value.rsplit_once(':') {
            Some((h, p)) if !h.contains(':') => (h, Some(p)),
            _ => (value, None),
        }
    };
    if raw_host.is_empty() || raw_host.contains('%') {
        return Err(url_err(UrlErrorCode::MissingHost, "host is required"));
    }
    let host = raw_host.to_ascii_lowercase();
    if host.contains(':') && host.parse::<Ipv6Addr>().is_err() {
        return Err(url_err(UrlErrorCode::MissingHost, "host is malformed"));
    }
    let port = match raw_port {
        None => None,
        Some("") => return Err(url_err(UrlErrorCode::InvalidPort, "port is invalid")),
        Some(p) => Some(
            p.parse::<u16>()
                .map_err(|_| url_err(UrlErrorCode::InvalidPort, "port is invalid"))?,
        ),
    };
    if port == Some(0) {
        return Err(url_err(
            UrlErrorCode::InvalidPort,
            "port must be greater than zero",
        ));
    }
    Ok((host, port))
}

fn parse_namespace(path: Option<&str>) -> Result<Option<String>> {
    let Some(path) = path else { return Ok(None) };
    if path.is_empty() || path == "/" {
        return Ok(None);
    }
    if path.contains('/')
        || path.contains(':')
        || !path
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || b == b'-' || b == b'_')
    {
        return Err(url_err(
            if path.contains('/') || path.contains(':') {
                UrlErrorCode::SpaceInPath
            } else {
                UrlErrorCode::InvalidNamespace
            },
            "namespace must be one segment; spaces are selected per request",
        ));
    }
    Ok(Some(path.to_string()))
}

fn is_loopback(host: &str) -> bool {
    host == "localhost" || host.parse::<IpAddr>().is_ok_and(|ip| ip.is_loopback())
}
