//! Frames for loopback fixtures that exercise the native operation protocol.

use brain_db_sdk::transport::write_frame;
use tokio::net::TcpStream;

use brain_db_sdk::wire::cbor::{from_cbor_bytes, from_cbor_prefix, to_cbor_bytes};
use brain_db_sdk::wire::frame::{Frame, FLAG_EOS};
use brain_db_sdk::wire::opcode::Opcode;
use brain_db_sdk::{RequestEnvelope, ResponseEnvelope};
use serde::{de::DeserializeOwned, Serialize};

/// Decode the request envelope and its CBOR operation body.
///
/// # Panics
///
/// Panics if the envelope or body does not match the expected CBOR shape.
#[must_use]
pub fn request_body<T: DeserializeOwned>(frame: &Frame) -> T {
    let (_, used) =
        from_cbor_prefix::<RequestEnvelope>(&frame.payload).expect("decode request envelope");
    from_cbor_bytes(&frame.payload[used..]).expect("decode operation request")
}

/// Encode a fixture receipt for a successful or refused operation.
///
/// # Panics
///
/// Panics if the fixture receipt cannot be constructed or encoded.
#[must_use]
pub fn envelope(request_opcode: u16, stream_id: u32, error_code: Option<u16>) -> Vec<u8> {
    let id = format!("{stream_id:032x}");
    let outcome = match error_code {
        Some(code) => serde_json::json!({"kind": "refused", "code": code}),
        None => serde_json::json!({"kind": "ok"}),
    };
    let envelope: ResponseEnvelope = serde_json::from_value(serde_json::json!({
        "server_request_id": id,
        "receipt": {
            "op": request_opcode,
            "server_request_id": id,
            "replayed": false,
            "stages_us": {},
            "total_us": 0,
            "outcome": outcome
        }
    }))
    .expect("fixture response envelope");
    to_cbor_bytes(&envelope)
}

/// Build a successful operation response on the request stream.
///
/// # Panics
///
/// Panics if the receipt or response body cannot be encoded.
#[must_use]
pub fn reply<T: Serialize>(request: &Frame, opcode: Opcode, body: &T) -> Frame {
    let mut payload = envelope(request.opcode, request.stream_id, None);
    payload.extend(to_cbor_bytes(body));
    Frame::new(opcode.as_u16(), FLAG_EOS, request.stream_id, payload)
}

/// Write a successful EOS operation response.
///
/// # Panics
///
/// Panics if the response cannot be encoded or written to the socket.
pub async fn write_reply<T: Serialize>(
    sock: &mut TcpStream,
    request: &Frame,
    opcode: Opcode,
    body: &T,
) {
    write_frame(sock, &reply(request, opcode, body))
        .await
        .expect("write operation response");
}
