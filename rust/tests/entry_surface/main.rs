//! What the crate root actually hands a consumer.
//!
//! Everything here is reached through `brain_db_sdk::` and never through the
//! module that defines it. That distinction is the whole point: a unit test
//! imports from the defining module, so it still passes when the item is
//! missing from the root and a consumer cannot reach it.
//!
//! The omission this guards against is real and was found in the sibling SDK.
//! `LlmCredentialMissing` / `LlmCredentialUnavailable` were defined, raised by
//! the client, and absent from Python's package entry, so the one error a
//! caller must handle to react to "this tenant has no provider key" could not
//! be imported. Rust reaches the same capability through predicates on
//! `BrainError`, which is why the checks below exercise those from the root
//! rather than naming error types.
//!
//! In Rust most of this is a compile-time assertion: if a `pub use` is
//! dropped, this file stops building. The runtime cases cover what compiling
//! cannot — that a re-exported binding points at the thing it claims to.
//!
//! Mirrors `typescript/test/entry-surface` and
//! `python/tests/entry_surface`.

use std::time::Duration;

// Named one by one rather than glob-imported: a glob would keep compiling
// after an item was dropped from the root, which is the failure being
// guarded. A list is a decision, and removing a line from it is a reviewable
// act.
use brain_db_sdk::{
    derive_space_id, with_default_retry, with_retry, Auth, BrainClient, BrainError,
    BrainHttpClient, BrainHttpError, ClientConfig, ConnectionInfo, EncodeBuilder, ForgetBuilder,
    HandshakeOutcome, HttpRetryPolicy, MuxConnection, Pool, RecallAnswer, RecallBuilder,
    RetryPolicy, Subscription, DEFAULT_DERIVED_WRITE_TIMEOUT,
};

/// Every root item is nameable as a type or value. Dropping a `pub use` makes
/// this fail to compile, which is the strongest form this check can take.
#[allow(dead_code)]
fn the_root_surface_is_nameable() {
    fn takes_type<T>() {}
    takes_type::<BrainClient>();
    takes_type::<ClientConfig>();
    takes_type::<Auth>();
    takes_type::<ConnectionInfo>();
    takes_type::<RecallAnswer>();
    takes_type::<MuxConnection<tokio::net::TcpStream>>();
    takes_type::<HandshakeOutcome>();
    takes_type::<Subscription<tokio::net::TcpStream>>();
    takes_type::<Pool>();
    takes_type::<EncodeBuilder>();
    takes_type::<RecallBuilder>();
    takes_type::<ForgetBuilder>();
    takes_type::<BrainError>();
    takes_type::<RetryPolicy>();
    takes_type::<BrainHttpClient>();
    takes_type::<BrainHttpError>();
    takes_type::<HttpRetryPolicy>();

    let _: fn() -> brain_db_sdk::CallOptions = brain_db_sdk::CallOptions::for_retry;
    let _: Duration = DEFAULT_DERIVED_WRITE_TIMEOUT;
    let _ = derive_space_id;
    let _: brain_db_sdk::Result<()> = Ok(());
}

#[test]
fn the_credential_verdicts_are_reachable_from_the_root() {
    // The capability Python exposes as two exported error classes and
    // TypeScript as two exported predicates. Here it is two predicates on the
    // root-exported error, so a caller never has to reach into `error::`.
    let other = BrainError::Protocol("unrelated".into());
    assert!(!other.is_llm_credential_missing());
    assert!(!other.is_llm_credential_unavailable());
    assert!(!other.is_act_as_denied());
}

#[test]
fn the_retry_policy_is_constructible_from_the_root() {
    let none = RetryPolicy::none();
    assert_eq!(none.max_attempts, 1, "none() must be a single attempt");
    let default = RetryPolicy::default();
    assert!(default.max_attempts >= 1);
    assert!(default.base_delay <= default.max_delay);
}

#[tokio::test]
async fn it_retries_through_the_exported_combinator() {
    // Proves the binding is wired, not merely present: a re-export pointing
    // at the wrong module would still compile and still be callable.
    let policy = RetryPolicy {
        max_total_wait: Duration::from_secs(10),
        max_attempts: 3,
        base_delay: Duration::ZERO,
        max_delay: Duration::ZERO,
    };
    let calls = std::cell::Cell::new(0u32);
    let out: String = with_retry(&policy, |_| async {
        calls.set(calls.get() + 1);
        if calls.get() < 3 {
            // A socket-level failure, which the shared retry contract in
            // `tests/retry` classifies as retryable in all three SDKs.
            Err(BrainError::Io(std::io::Error::from(
                std::io::ErrorKind::ConnectionReset,
            )))
        } else {
            Ok("ok".to_string())
        }
    })
    .await
    .expect("the third attempt succeeds");
    assert_eq!(out, "ok");
    assert_eq!(calls.get(), 3, "it must have retried twice");
}

#[tokio::test]
async fn it_gives_up_on_a_non_retryable_error_without_rerunning() {
    let policy = RetryPolicy {
        max_total_wait: Duration::from_secs(10),
        max_attempts: 3,
        base_delay: Duration::ZERO,
        max_delay: Duration::ZERO,
    };
    let calls = std::cell::Cell::new(0u32);
    let err = with_retry(&policy, |_| async {
        calls.set(calls.get() + 1);
        Err::<(), _>(BrainError::Protocol("a bug, not a blip".into()))
    })
    .await
    .expect_err("a protocol fault is not retryable");
    assert!(matches!(err, BrainError::Protocol(_)));
    assert_eq!(calls.get(), 1, "a non-retryable error must not be re-run");
}

#[tokio::test]
async fn the_default_retry_entry_point_is_wired_too() {
    let calls = std::cell::Cell::new(0u32);
    let out: u8 = with_default_retry(|_| async {
        calls.set(calls.get() + 1);
        Ok(7u8)
    })
    .await
    .expect("one clean attempt");
    assert_eq!((out, calls.get()), (7, 1));
}

/// `source` with every comment, string or char literal's text and
/// `#[cfg(test)]` item removed, so the item scan reads only the code a
/// consumer compiles against. Newlines outside literals are kept, so a
/// declaration still starts its own line.
fn compiled_items(source: &str) -> String {
    let bytes = source.as_bytes();
    let mut code = String::with_capacity(source.len());
    let mut i = 0;
    while i < bytes.len() {
        let rest = &source[i..];
        if rest.starts_with("//") {
            i += rest.find('\n').unwrap_or(rest.len());
        } else if rest.starts_with("/*") {
            i += rest.find("*/").map_or(rest.len(), |end| end + 2);
        } else if let Some(skip) = raw_string_len(rest, code.chars().next_back()) {
            code.push_str("\"\"");
            i += skip;
        } else if bytes[i] == b'"' {
            let mut end = i + 1;
            while end < bytes.len() && bytes[end] != b'"' {
                end += if bytes[end] == b'\\' { 2 } else { 1 };
            }
            code.push_str("\"\"");
            i = end + 1;
        } else if bytes[i] == b'\'' && bytes.get(i + 1) == Some(&b'\\') {
            i += 2 + rest[2..].find('\'').map_or(rest.len() - 2, |end| end + 1);
            code.push_str("' '");
        } else if bytes[i] == b'\'' && rest.chars().nth(2) == Some('\'') {
            i += rest
                .char_indices()
                .nth(3)
                .map_or(rest.len(), |(end, _)| end);
            code.push_str("' '");
        } else {
            let ch = rest.chars().next().unwrap_or_default();
            code.push(ch);
            i += ch.len_utf8();
        }
    }
    while let Some(start) = code.find("#[cfg(test)]") {
        let open = code[start..].find('{').map_or(code.len(), |at| start + at);
        let mut depth = 0usize;
        let mut end = code.len();
        for (at, ch) in code[open..].char_indices() {
            match ch {
                '{' => depth += 1,
                '}' => {
                    depth -= 1;
                    if depth == 0 {
                        end = open + at + 1;
                        break;
                    }
                }
                _ => {}
            }
        }
        code.replace_range(start..end, "");
    }
    code
}

/// The byte length of the raw string literal (`r"…"`, `r#"…"#`, `br"…"`)
/// `rest` starts with, when it starts one that no identifier precedes.
fn raw_string_len(rest: &str, before: Option<char>) -> Option<usize> {
    if before.is_some_and(|ch| ch.is_alphanumeric() || ch == '_') {
        return None;
    }
    let body = rest.strip_prefix('b').unwrap_or(rest).strip_prefix('r')?;
    let hashes = body.len() - body.trim_start_matches('#').len();
    let opening = body[hashes..].strip_prefix('"')?;
    let closing = format!("\"{}", "#".repeat(hashes));
    let end = opening.find(&closing)?;
    Some(rest.len() - opening.len() + end + closing.len())
}

#[test]
fn compiled_items_ignore_literals_comments_and_test_modules() {
    let source = concat!(
        "pub struct Kept;\n",
        "// pub struct Commented;\n",
        "const S: &str = \"pub use crate::wire::types::{Quoted};\\\"{\";\n",
        "const R: &str = r#\"\npub struct Raw {\"#;\n",
        "const C: char = '{';\n",
        "fn f<'a>(x: &'a str) -> &'a str { x }\n",
        "#[cfg(test)]\nmod tests {\n    pub struct InTest { a: u8 }\n}\n",
        "pub enum After {}\n",
    );
    let code = compiled_items(source);
    let items: Vec<&str> = code
        .lines()
        .filter(|line| line.starts_with("pub "))
        .collect();
    assert_eq!(items, ["pub struct Kept;", "pub enum After {}"]);
    assert!(!code.contains("Quoted") && !code.contains("Raw") && !code.contains("InTest"));
}

/// Every contract type the HTTP tier defines is reachable from
/// `brain_db_sdk::http`, not only from `brain_db_sdk::http::types`.
///
/// The module's `pub use` list is hand-written, which is deliberate — adding
/// a name to a public entry point should be a reviewable act rather than
/// something a glob does silently. The cost is that the list does not grow
/// with the file it re-exports: every type added after the original
/// twenty-five-verb surface was left out of it, so a caller writing
/// `use brain_db_sdk::http::CreateStatementInput` got a compile error while
/// the Python and TypeScript SDKs export the same type from their single
/// entry point.
///
/// Comparing the two lists here keeps the decision explicit and the drift
/// impossible: the list stays hand-written, and omitting a name from it
/// fails this rather than a consumer's build.
#[test]
fn the_http_module_re_exports_every_type_it_defines() {
    fn re_exports<'a>(source: &'a str, prefix: &'static str) -> impl Iterator<Item = &'a str> {
        source
            .split(prefix)
            .skip(1)
            .filter_map(|rest| rest.split_once("};").map(|(names, _)| names))
            .flat_map(|names| names.split(',').map(str::trim))
            .map(|name| name.rsplit(" as ").next().unwrap_or(name))
            .filter(|name| !name.is_empty())
    }

    let types = compiled_items(include_str!(concat!(
        env!("CARGO_MANIFEST_DIR"),
        "/src/http/types.rs"
    )));
    let module = compiled_items(include_str!(concat!(
        env!("CARGO_MANIFEST_DIR"),
        "/src/http/mod.rs"
    )));
    let (types, module) = (types.as_str(), module.as_str());

    let defined: Vec<&str> = types
        .lines()
        .map(str::trim_start)
        .filter_map(|l| {
            l.strip_prefix("pub struct ")
                .or_else(|| l.strip_prefix("pub enum "))
                .or_else(|| l.strip_prefix("pub type "))
        })
        .map(|rest| {
            rest.split([' ', '{', '(', '<', ';'])
                .next()
                .unwrap_or("")
                .trim()
        })
        .filter(|n| !n.is_empty())
        .chain(re_exports(types, "pub use crate::wire::types::{"))
        .collect();
    assert!(
        defined.len() > 100,
        "parsed only {} public types — the parse, not the surface, is what broke",
        defined.len()
    );

    let exported: Vec<&str> = re_exports(module, "pub use types::{").collect();

    let missing: Vec<&&str> = defined.iter().filter(|n| !exported.contains(n)).collect();
    assert!(
        missing.is_empty(),
        "defined in http::types but not re-exported from http: {missing:?}"
    );
    let stale: Vec<&&str> = exported.iter().filter(|n| !defined.contains(n)).collect();
    assert!(
        stale.is_empty(),
        "re-exported from http but not defined: {stale:?}"
    );
}
