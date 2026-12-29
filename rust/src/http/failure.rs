//! The client-side [`BrainHttpError`]s: configuration and transport failures
//! raised before or instead of an answer, and the error an HTTP problem body
//! decodes to.

#![allow(unreachable_pub)]

use super::error::{BrainHttpError, FieldError, HttpErrorMetadata};

/// A client-side configuration failure, raised before any request is
/// attempted. `status` is `0` and `code` is `"config"`, matching what the
/// Python and TypeScript clients raise for the same conditions.
pub fn config(message: impl Into<String>) -> BrainHttpError {
    BrainHttpError {
        status: 0,
        code: "config".into(),
        message: message.into(),
        field_errors: Vec::new(),
        engine_code: None,
        metadata: None,
    }
}

/// A transport-level failure (could not complete the request).
pub fn transport(message: impl Into<String>) -> BrainHttpError {
    BrainHttpError {
        status: 0,
        code: "transport".into(),
        message: message.into(),
        field_errors: Vec::new(),
        engine_code: None,
        metadata: None,
    }
}

/// Read the HTTP problem detail and any associated Brain receipt.
pub fn from_body(status: u16, body: &str) -> BrainHttpError {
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
    BrainHttpError {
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
