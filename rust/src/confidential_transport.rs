//! The confidential-transport rule for provider keys.
//!
//! A provider API key leaves this process only over a confidential
//! connection: TLS, or plaintext to a loopback peer. Every other connection
//! refuses the call before a byte of the key is written, on the native wire
//! and over HTTP alike, with [`INSECURE_TRANSPORT_MESSAGE`].

#![allow(unreachable_pub)]

use std::net::IpAddr;

use crate::transport::BrainStream;

/// The refusal for a provider key over a plaintext, non-loopback connection.
pub const INSECURE_TRANSPORT_MESSAGE: &str =
    "refusing to send a provider key over a plaintext connection to a non-loopback host; connect with TLS";

/// Whether a connection may carry a provider key.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Confidentiality {
    /// TLS, or plaintext to a loopback peer.
    Confidential,
    /// Plaintext to a peer that is not loopback, or whose address is unknown.
    Exposed,
}

impl Confidentiality {
    /// The confidentiality of a connected native stream. A plain stream whose
    /// peer address cannot be read is exposed.
    pub fn of_stream(stream: &BrainStream) -> Self {
        let confidential = match stream {
            BrainStream::Tls(_) => true,
            BrainStream::Plain(stream) => stream
                .peer_addr()
                .is_ok_and(|peer| is_loopback_ip(peer.ip())),
            #[cfg(test)]
            BrainStream::Mock { peer, tls, .. } => *tls || is_loopback_ip(*peer),
        };
        if confidential {
            Self::Confidential
        } else {
            Self::Exposed
        }
    }

    /// Whether a provider key may be sent over this connection.
    pub const fn allows_provider_keys(self) -> bool {
        matches!(self, Self::Confidential)
    }
}

/// Whether a URL host names the loopback interface: `localhost`, or an IP
/// literal that is a loopback peer by [`is_loopback_ip`]. An IPv6 literal is
/// given without brackets.
pub fn is_loopback_host(host: &str) -> bool {
    host == "localhost" || host.parse::<IpAddr>().is_ok_and(is_loopback_ip)
}

/// Whether an address is loopback, including an IPv4 loopback address carried
/// as an IPv4-mapped IPv6 address. Hosts and connected peers share this rule.
fn is_loopback_ip(ip: IpAddr) -> bool {
    ip.is_loopback()
        || matches!(ip, IpAddr::V6(ip) if ip.to_ipv4_mapped().is_some_and(|ip| ip.is_loopback()))
}

#[cfg(test)]
mod tests {
    use super::{is_loopback_host, is_loopback_ip, Confidentiality};
    use crate::transport::BrainStream;

    fn mock(peer: &str, tls: bool) -> BrainStream {
        let (stream, _server) = tokio::io::duplex(64);
        BrainStream::Mock {
            stream,
            peer: peer.parse().expect("mock peer IP"),
            tls,
        }
    }

    #[test]
    fn tls_is_confidential_whatever_the_peer() {
        let channel = Confidentiality::of_stream(&mock("203.0.113.7", true));
        assert_eq!(channel, Confidentiality::Confidential);
        assert!(channel.allows_provider_keys());
    }

    #[test]
    fn plaintext_to_a_loopback_peer_is_confidential() {
        for peer in ["127.0.0.1", "127.8.9.10", "::1", "::ffff:127.0.0.1"] {
            let channel = Confidentiality::of_stream(&mock(peer, false));
            assert_eq!(channel, Confidentiality::Confidential, "{peer}");
            assert!(channel.allows_provider_keys(), "{peer}");
        }
    }

    #[test]
    fn plaintext_to_a_remote_peer_refuses_provider_keys() {
        for peer in ["203.0.113.7", "10.0.0.1", "::ffff:10.0.0.1", "2001:db8::1"] {
            let channel = Confidentiality::of_stream(&mock(peer, false));
            assert_eq!(channel, Confidentiality::Exposed, "{peer}");
            assert!(!channel.allows_provider_keys(), "{peer}");
        }
    }

    #[test]
    fn loopback_hosts_are_localhost_and_loopback_literals_only() {
        for host in ["localhost", "127.0.0.1", "127.1.2.3", "::1"] {
            assert!(is_loopback_host(host), "{host}");
        }
        for host in ["example.com", "localhost.example", "10.0.0.1", "[::1]", ""] {
            assert!(!is_loopback_host(host), "{host}");
        }
    }

    #[test]
    fn host_and_peer_loopback_verdicts_agree_for_mapped_ipv4() {
        for (literal, loopback) in [
            ("::ffff:127.0.0.1", true),
            ("::1", true),
            ("127.0.0.2", true),
            ("128.0.0.1", false),
            ("::ffff:10.0.0.1", false),
        ] {
            let peer = Confidentiality::of_stream(&mock(literal, false));
            assert_eq!(is_loopback_host(literal), loopback, "host {literal}");
            assert_eq!(
                is_loopback_ip(literal.parse().unwrap()),
                loopback,
                "ip {literal}"
            );
            assert_eq!(peer.allows_provider_keys(), loopback, "peer {literal}");
        }
        // `localhost` is a name, never a peer address; brackets belong to the
        // URL, and callers strip them before asking.
        assert!(is_loopback_host("localhost"));
        assert!(!is_loopback_host("[::1]"));
        assert!(is_loopback_host(
            "[::1]".trim_start_matches('[').trim_end_matches(']')
        ));
    }
}
