//! The HTTP client's configuration seam between a parsed connection URL and
//! [`crate::BrainHttpClient`].
//!
//! [`BrainHttpClientConfig`] is built only by [`crate::BrainUrl::into_http_options`]
//! and consumed only by [`crate::BrainHttpClient::from_url`]; a caller can
//! read its base URL and nothing else, so the credential it carries is never
//! handed back out.

#![allow(unreachable_pub)]

use std::time::Duration;

/// The credential, endpoint and timeout a connection URL resolves to.
///
/// Holds a live credential, so it has no `Debug`.
pub struct HttpSettings {
    /// The bearer credential.
    pub api_key: String,
    /// The endpoint requests are appended to.
    pub base_url: String,
    /// The per-request timeout.
    pub timeout: Duration,
}

/// Configuration produced by consuming a [`crate::BrainUrl`]. The credential
/// is private so callers can pass this seam to the client without a raw-key
/// getter.
pub struct BrainHttpClientConfig {
    settings: HttpSettings,
}

impl BrainHttpClientConfig {
    /// The endpoint requests are appended to, without the credential.
    #[must_use]
    pub fn base_url(&self) -> &str {
        &self.settings.base_url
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
            .field("base_url", &self.settings.base_url)
            .field("timeout", &self.settings.timeout)
            .finish()
    }
}

/// The configuration for resolved `settings`.
pub const fn from_settings(settings: HttpSettings) -> BrainHttpClientConfig {
    BrainHttpClientConfig { settings }
}

/// The settings `config` carries, consumed by the client it configures.
pub fn into_settings(config: BrainHttpClientConfig) -> HttpSettings {
    config.settings
}

#[cfg(test)]
mod tests {
    use super::{from_settings, into_settings, HttpSettings};
    use std::time::Duration;

    fn config() -> super::BrainHttpClientConfig {
        from_settings(HttpSettings {
            api_key: "brain_secret_key".into(),
            base_url: "https://edge.example:443".into(),
            timeout: Duration::from_secs(7),
        })
    }

    #[test]
    fn settings_round_trip_through_the_config_unchanged() {
        let config = config();
        assert_eq!(config.base_url(), "https://edge.example:443");
        let settings = into_settings(config);
        assert_eq!(settings.api_key, "brain_secret_key");
        assert_eq!(settings.base_url, "https://edge.example:443");
        assert_eq!(settings.timeout, Duration::from_secs(7));
    }

    #[test]
    fn debug_redacts_the_credential() {
        let rendered = format!("{:?}", config());
        assert!(!rendered.contains("brain_secret_key"), "{rendered}");
        assert!(rendered.contains("<redacted>"), "{rendered}");
        assert!(rendered.contains("https://edge.example:443"), "{rendered}");
    }
}
