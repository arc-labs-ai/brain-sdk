//! The change feed over Server-Sent Events.
//!
//! [`Subscription`] is drained with `next().await`, deliberately the same
//! shape the native wire client's subscription has — a caller moving between
//! the two tiers rewrites the construction, not the loop.
//!
//! Unsubscribing is dropping the handle. The edge tears the Brain-side
//! subscription down when the HTTP response closes, which is what dropping
//! this does, so there is no teardown call to forget.

use futures_util::{Stream, StreamExt};

use super::error::BrainHttpError;
use super::protocol_error;
use super::types::{
    ForgottenEvent, HttpReceipt, LaggedEvent, LifecycleEvent, LiveLaggedEvent, RestoredEvent,
    SubscriptionClosed, SubscriptionEvent, SupersededEvent,
};

/// What arrived on the feed.
#[derive(Clone, Debug)]
pub enum FeedItem {
    /// Accounting for opening the subscription.
    Receipt(Box<HttpReceipt>),
    /// A change.
    Event(Box<SubscriptionEvent>),
    /// An accepted write's lifecycle transition.
    Lifecycle(LifecycleEvent),
    /// A memory was superseded by another memory.
    Superseded(SupersededEvent),
    /// A forgotten memory was restored.
    Restored(RestoredEvent),
    /// A memory was forgotten.
    Forgotten(ForgottenEvent),
    /// The reader fell behind journal retention. The stream can continue.
    Lagged(LaggedEvent),
    /// The reader fell behind the live feed and lost live business events.
    /// The journal lost nothing and the stream continues; the live feed has
    /// no replay, so refetch the affected state.
    LiveLagged(LiveLaggedEvent),
    /// The feed closed. Always the last item, and it carries where the feed
    /// got to so the next connection can resume exactly rather than guess.
    Closed(SubscriptionClosed),
}

type ResponseStream = Box<dyn Stream<Item = reqwest::Result<bytes::Bytes>> + Send + Unpin>;

/// A live change feed.
///
/// Holds the HTTP response open, so a caller that stops draining it
/// backpressures the edge — which backpressures Brain — rather than letting
/// events pile up unbounded.
pub struct Subscription {
    /// Brain-assigned identity for the subscription opening.
    pub server_request_id: Option<crate::ServerRequestId>,
    stream: Option<ResponseStream>,
    /// Bytes received but not yet forming a complete frame.
    buf: Vec<u8>,
    /// Field accumulator for the frame being built.
    event_name: Option<String>,
    data: String,
    last_id: Option<String>,
    frame_id: Option<String>,
}

impl std::fmt::Debug for Subscription {
    /// Hand-written: the boxed stream is not `Debug`.
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("Subscription")
            .field("last_id", &self.last_id)
            .field("closed", &self.stream.is_none())
            .finish_non_exhaustive()
    }
}

impl Subscription {
    pub(crate) fn new(resp: reqwest::Response) -> Self {
        Self {
            server_request_id: super::client::response_request_id(resp.headers()),
            stream: Some(Box::new(resp.bytes_stream())),
            buf: Vec::new(),
            event_name: None,
            data: String::new(),
            last_id: None,
            frame_id: None,
        }
    }

    /// The most recent successfully decoded event's opaque ID.
    #[must_use]
    pub fn last_event_id(&self) -> Option<&str> {
        self.last_id.as_deref()
    }

    /// The next item, or `None` once the feed has ended.
    ///
    /// # Errors
    /// A transport failure, or a frame whose JSON does not decode.
    pub async fn next(&mut self) -> Option<Result<FeedItem, BrainHttpError>> {
        while self.stream.is_some() {
            if let Some(item) = self.take_frame() {
                if matches!(&item, Ok(FeedItem::Closed(_)) | Err(_)) {
                    self.close();
                }
                return Some(item);
            }
            match self.stream.as_mut()?.next().await {
                Some(Ok(chunk)) => self.buf.extend_from_slice(&chunk),
                Some(Err(e)) => {
                    self.close();
                    return Some(Err(BrainHttpError::transport(format!(
                        "read subscription stream: {e}"
                    ))));
                }
                None => {
                    let incomplete = !self.buf.is_empty() || !self.data.is_empty();
                    self.close();
                    return incomplete.then(|| Err(protocol_error("truncated subscription frame")));
                }
            }
        }
        None
    }

    /// Close the response and release the subscription.
    pub fn close(&mut self) {
        self.stream = None;
        self.buf = Vec::new();
        self.data = String::new();
        self.event_name = None;
        self.frame_id = None;
    }

    /// Read the next event or close the subscription on cancellation.
    pub async fn next_cancellable(
        &mut self,
        cancellation: impl std::future::Future<Output = ()>,
    ) -> Option<Result<FeedItem, BrainHttpError>> {
        tokio::select! {
            biased;
            () = cancellation => {
                self.close();
                None
            }
            item = self.next() => item,
        }
    }

    /// Pull one complete SSE frame out of the buffer, if there is one.
    fn take_frame(&mut self) -> Option<Result<FeedItem, BrainHttpError>> {
        while let Some(end) = self.buf.iter().position(|b| *b == b'\n') {
            // `\r\n` is as legal as `\n`; servers and proxies differ.
            let mut line = self.buf.drain(..=end).collect::<Vec<_>>();
            line.pop();
            if line.last() == Some(&b'\r') {
                line.pop();
            }
            let line = match String::from_utf8(line) {
                Ok(line) => line,
                Err(error) => {
                    return Some(Err(protocol_error(format!("invalid SSE UTF-8: {error}"))))
                }
            };

            if line.is_empty() {
                // Blank line dispatches the frame.
                let id = self.frame_id.take();
                if self.data.is_empty() {
                    // A keep-alive comment produces no data; nothing to
                    // dispatch, keep reading.
                    self.event_name = None;
                    continue;
                }
                let name = self.event_name.take();
                let data = std::mem::take(&mut self.data);
                let item = Self::decode(name.as_deref(), &data, id.as_deref());
                match &item {
                    Ok(FeedItem::Closed(closed)) if closed.final_cursor.is_some() => {
                        self.last_id.clone_from(&closed.final_cursor);
                    }
                    Ok(_) if id.is_some() => self.last_id = id,
                    _ => {}
                }
                return Some(item);
            }
            // A comment — the keep-alive the edge sends on an idle feed.
            if line.starts_with(':') {
                continue;
            }
            let (field, value) = match line.split_once(':') {
                Some((f, v)) => (f, v.strip_prefix(' ').unwrap_or(v)),
                None => (line.as_str(), ""),
            };
            match field {
                "event" => self.event_name = Some(value.to_owned()),
                "id" => {
                    if value.contains('\0') {
                        return Some(Err(protocol_error("invalid SSE event ID")));
                    }
                    self.frame_id = Some(value.to_owned());
                }
                "data" => {
                    if !self.data.is_empty() {
                        self.data.push('\n');
                    }
                    self.data.push_str(value);
                }
                // `retry` and anything unknown are ignored, per the SSE spec.
                _ => {}
            }
        }
        None
    }

    fn decode(
        name: Option<&str>,
        data: &str,
        id: Option<&str>,
    ) -> Result<FeedItem, BrainHttpError> {
        let cursor = || {
            id.filter(|value| !value.is_empty())
                .map(str::to_owned)
                .ok_or_else(|| {
                    let frame = name.unwrap_or("message");
                    protocol_error(format!("subscription {frame} frame has no event ID"))
                })
        };
        let item = match name {
            Some("receipt") => HttpReceipt::decode_opening(data).map(FeedItem::Receipt),
            Some("closed") => SubscriptionClosed::decode(data).map(FeedItem::Closed),
            Some("lifecycle") => LifecycleEvent::decode(data, cursor()?).map(FeedItem::Lifecycle),
            Some("superseded") => {
                SupersededEvent::decode(data, cursor()?).map(FeedItem::Superseded)
            }
            Some("restored") => RestoredEvent::decode(data, cursor()?).map(FeedItem::Restored),
            Some("forgotten") => ForgottenEvent::decode(data, cursor()?).map(FeedItem::Forgotten),
            Some("lagged") => LaggedEvent::decode(data, cursor()?).map(FeedItem::Lagged),
            Some("live_lagged") => {
                LiveLaggedEvent::decode(data, cursor()?).map(FeedItem::LiveLagged)
            }
            _ => serde_json::from_str(data).map(|event| FeedItem::Event(Box::new(event))),
        };
        item.map_err(|error| {
            let frame = name.unwrap_or("message");
            protocol_error(format!("decode subscription frame ({frame}): {error}"))
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Drive the frame parser directly: it is the part with the logic, and it
    /// needs no socket.
    fn frames(chunks: &[&str]) -> Vec<Result<FeedItem, BrainHttpError>> {
        let mut sub = Subscription {
            server_request_id: None,
            stream: Some(Box::new(futures_util::stream::empty())),
            buf: Vec::new(),
            event_name: None,
            data: String::new(),
            last_id: None,
            frame_id: None,
        };
        let mut out = Vec::new();
        for c in chunks {
            sub.buf.extend_from_slice(c.as_bytes());
            while let Some(item) = sub.take_frame() {
                out.push(item);
            }
        }
        out
    }

    fn feed(chunks: &[&str]) -> Vec<FeedItem> {
        frames(chunks)
            .into_iter()
            .map(|item| item.expect("frame decodes"))
            .collect()
    }

    const EVENT: &str = r#"{"event_type":"encoded","memory_id":"5","session_id":"1","text":"hi","kind":"semantic","salience":0.5,"timestamp_unix_nanos":7,"lsn":"42"}"#;

    #[test]
    fn a_frame_split_across_chunks_still_arrives() {
        // A TCP read boundary falls wherever it falls; a parser that assumed
        // one chunk per frame would drop events under load and nowhere else.
        let items = feed(&["id: 42\ndata: ", EVENT, "\n\n"]);
        assert_eq!(items.len(), 1);
        let FeedItem::Event(e) = &items[0] else {
            panic!("expected an event")
        };
        assert_eq!(e.lsn, 42);
        assert_eq!(e.memory_id, "5");
    }

    #[test]
    fn several_frames_in_one_chunk_all_arrive() {
        let one = format!("id: 1\ndata: {EVENT}\n\nid: 2\ndata: {EVENT}\n\n");
        assert_eq!(feed(&[&one]).len(), 2);
    }

    #[test]
    fn keepalive_comments_are_not_events() {
        let items = feed(&[": keepalive\n\n", &format!("data: {EVENT}\n\n")]);
        assert_eq!(items.len(), 1, "the comment produced no item");
    }

    #[test]
    fn crlf_line_endings_parse() {
        let items = feed(&[&format!("id: 9\r\ndata: {EVENT}\r\n\r\n")]);
        assert_eq!(items.len(), 1);
    }

    #[test]
    fn the_opening_receipt_decodes_from_an_object_only() {
        let receipt = r#"{"op":"subscribe","server_request_id":"0123456789abcdef0123456789abcdef","replayed":false,"stages_us":{},"total_us":3,"outcome":{"kind":"ok"}}"#;
        let items = feed(&[&format!(
            "event: receipt\ndata: {{\"receipt\":{receipt}}}\n\n"
        )]);
        let [FeedItem::Receipt(opened)] = items.as_slice() else {
            panic!("expected the opening receipt")
        };
        assert_eq!(opened.op, "subscribe");

        for data in [
            format!("[{receipt}]"),
            r#"{"receipt":["subscribe","0123456789abcdef0123456789abcdef",false,{},3]}"#.to_owned(),
        ] {
            let items = frames(&[&format!("event: receipt\ndata: {data}\n\n")]);
            let [Err(error)] = items.as_slice() else {
                panic!("a positional opening was accepted: {data}")
            };
            assert!(error.to_string().contains("sequence"), "{data}: {error}");
        }
    }

    #[test]
    fn the_terminal_event_is_distinguished_by_its_name() {
        let items = feed(&[r#"event: closed
data: {"final_cursor":"generation:99","reason":"unsubscribed"}

"#]);
        let FeedItem::Closed(c) = &items[0] else {
            panic!("expected the close")
        };
        assert_eq!(c.final_cursor.as_deref(), Some("generation:99"));
        assert_eq!(c.reason, "unsubscribed");
    }

    #[tokio::test]
    async fn named_journal_frames_decode_and_advance_the_cursor() {
        use super::super::types::HttpForgetMode;

        let frames = r#"event: superseded
id: journal:1
data: {"memory_id":"340282366920938463463374607431768211455","superseded_by":"42"}

event: restored
id: journal:2
data: {"memory_id":"42"}

event: forgotten
id: journal:3
data: {"memory_id":"42","mode":"soft"}

"#;
        let mut sub = Subscription {
            server_request_id: None,
            stream: Some(Box::new(futures_util::stream::empty())),
            buf: frames.as_bytes().to_vec(),
            event_name: None,
            data: String::new(),
            last_id: None,
            frame_id: None,
        };
        let Some(Ok(FeedItem::Superseded(event))) = sub.next().await else {
            panic!("expected a superseded event");
        };
        assert_eq!(event.memory_id, u128::MAX);
        assert_eq!(event.superseded_by, 42);
        assert_eq!(event.cursor(), "journal:1");
        assert_eq!(sub.last_event_id(), Some("journal:1"));

        let Some(Ok(FeedItem::Restored(event))) = sub.next().await else {
            panic!("expected a restored event");
        };
        assert_eq!(event.memory_id, 42);
        assert_eq!(event.cursor(), "journal:2");
        assert_eq!(sub.last_event_id(), Some("journal:2"));

        let Some(Ok(FeedItem::Forgotten(event))) = sub.next().await else {
            panic!("expected a forgotten event");
        };
        assert_eq!(event.memory_id, 42);
        assert_eq!(event.mode, HttpForgetMode::Soft);
        assert_eq!(event.cursor(), "journal:3");
        assert_eq!(sub.last_event_id(), Some("journal:3"));

        for (frame, detail) in [
            (
                "event: forgotten\nid: journal:4\ndata: {\"memory_id\":\"42\",\"mode\":\"purge\"}\n\n",
                "unknown variant",
            ),
            (
                "event: forgotten\ndata: {\"memory_id\":\"42\",\"mode\":\"soft\"}\n\n",
                "no event ID",
            ),
        ] {
            sub.stream = Some(Box::new(futures_util::stream::empty()));
            sub.buf.extend_from_slice(frame.as_bytes());
            let error = sub.next().await.expect("frame arrives").unwrap_err();
            assert_eq!(error.code, "protocol");
            assert!(error.message.contains("forgotten"));
            assert!(error.message.contains(detail));
            assert_eq!(sub.last_event_id(), Some("journal:3"));
            assert!(sub.next().await.is_none());
        }
    }

    #[tokio::test]
    async fn a_live_feed_loss_frame_decodes_and_the_feed_continues() {
        let frames = r#"event: live_lagged
id: journal:42
data: {"missed":"7"}

event: restored
id: journal:43
data: {"memory_id":"42"}

"#;
        let mut sub = Subscription {
            server_request_id: None,
            stream: Some(Box::new(futures_util::stream::empty())),
            buf: frames.as_bytes().to_vec(),
            event_name: None,
            data: String::new(),
            last_id: None,
            frame_id: None,
        };
        let Some(Ok(FeedItem::LiveLagged(event))) = sub.next().await else {
            panic!("expected a live_lagged notice");
        };
        assert_eq!(event.missed, 7);
        assert_eq!(event.cursor(), "journal:42");
        assert_eq!(sub.last_event_id(), Some("journal:42"));
        let Some(Ok(FeedItem::Restored(event))) = sub.next().await else {
            panic!("expected the feed to continue after the notice");
        };
        assert_eq!(event.cursor(), "journal:43");

        for (frame, detail) in [
            (
                "event: live_lagged\ndata: {\"missed\":\"7\"}\n\n",
                "no event ID",
            ),
            (
                "event: live_lagged\nid: journal:44\ndata: {\"missed\":7}\n\n",
                "live_lagged",
            ),
        ] {
            sub.stream = Some(Box::new(futures_util::stream::empty()));
            sub.buf.extend_from_slice(frame.as_bytes());
            let error = sub.next().await.expect("frame arrives").unwrap_err();
            assert_eq!(error.code, "protocol");
            assert!(error.message.contains(detail), "{}", error.message);
            assert!(sub.next().await.is_none());
        }
    }

    #[test]
    fn the_last_id_is_remembered_for_resumption() {
        let mut sub = Subscription {
            server_request_id: None,
            stream: Some(Box::new(futures_util::stream::empty())),
            buf: format!("id: 7\ndata: {EVENT}\n\n").into_bytes(),
            event_name: None,
            data: String::new(),
            last_id: None,
            frame_id: None,
        };
        let _ = sub.take_frame();
        // Without this a caller that loses the connection mid-loop has to
        // have tracked every event's lsn itself just to know where it was.
        assert_eq!(sub.last_event_id(), Some("7"));
    }
}
