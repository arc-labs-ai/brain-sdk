//! The change feed over Server-Sent Events.
//!
//! [`Subscription`] is drained with `next().await`, deliberately the same
//! shape the native wire client's subscription has — a caller moving between
//! the two tiers rewrites the construction, not the loop.
//!
//! Unsubscribing is dropping the handle. The edge tears the Brain-side
//! subscription down when the HTTP response closes, which is what dropping
//! this does, so there is no teardown call to forget.

pub use super::feed::{FeedItem, Subscription, MAX_FEED_EVENT_BYTES};
