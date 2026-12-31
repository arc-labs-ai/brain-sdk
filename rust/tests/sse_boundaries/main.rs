//! Change-feed SSE frames preserve full-width loss counts and their event IDs.

use brain_db_sdk::http::{BrainHttpClient, FeedItem, SubscribeQuery, Subscription};
use tokio::io::{AsyncReadExt, AsyncWriteExt};
use tokio::net::TcpListener;

async fn feed(frames: String) -> Subscription {
    let socket = TcpListener::bind("127.0.0.1:0").await.unwrap();
    let addr = socket.local_addr().unwrap();
    tokio::spawn(async move {
        let (mut conn, _) = socket.accept().await.unwrap();
        let mut header = Vec::new();
        while !header.ends_with(b"\r\n\r\n") {
            header.push(conn.read_u8().await.unwrap());
        }
        let response = format!(
            "HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{frames}",
            frames.len()
        );
        conn.write_all(response.as_bytes()).await.unwrap();
    });
    BrainHttpClient::new("fixture-token", format!("http://{addr}"))
        .subscribe(&SubscribeQuery::default())
        .await
        .unwrap()
}

#[tokio::test]
async fn sse_live_loss_preserves_exact_counts_and_ignores_additional_fields() {
    let mut sub = feed(format!(
        "event: live_lagged\nid: journal:44\ndata: {{\"missed\":\"0\",\"extra\":null}}\n\n\
         event: live_lagged\nid: journal:57\ndata: {{\"missed\":\"{}\"}}\n\n",
        u64::MAX
    ))
    .await;
    for (cursor, missed) in [("journal:44", 0), ("journal:57", u64::MAX)] {
        let Some(Ok(FeedItem::LiveLagged(notice))) = sub.next().await else {
            panic!("expected live loss");
        };
        assert_eq!(notice.cursor(), cursor);
        assert_eq!(notice.missed, missed);
        assert_eq!(sub.last_event_id(), Some(cursor));
    }
}

#[tokio::test]
async fn sse_live_loss_requires_a_cursor_and_an_unsigned_decimal_count() {
    for (cursor, body) in [
        ("", r#"{"missed":"0"}"#),
        ("journal:44", "{}"),
        ("journal:44", r#"{"missed":null}"#),
        ("journal:44", r#"{"missed":""}"#),
        ("journal:44", r#"{"missed":0}"#),
        ("journal:44", r#"{"missed":"-1"}"#),
        ("journal:44", r#"{"missed":"18446744073709551616"}"#),
    ] {
        let mut sub = feed(format!(
            "event: live_lagged\nid: {cursor}\ndata: {body}\n\n"
        ))
        .await;
        assert!(
            matches!(sub.next().await, Some(Err(_))),
            "cursor {cursor:?}, body {body}"
        );
        assert_eq!(sub.last_event_id(), None);
    }
}
