# brain-db-sdk (Rust)

The Rust client for the [Brain](https://github.com/arc-labs-ai/brain-db) memory database.

Brain stores what your application learns and hands it back when something is relevant. This crate is how a Rust program talks to it: write memories, recall them by meaning, and read and shape the typed graph Brain builds out of them.

```toml
[dependencies]
brain-db-sdk = "0.4"
```

MSRV 1.75, edition 2021, no cargo features — everything below builds unconditionally. The client is async and needs a **tokio** runtime; the wire codec itself is runtime-agnostic.

## Quickstart

```rust
use brain_db_sdk::wire::types::{InspectCollection, MemoryInspectRequest, SpaceCreateRequest};
use brain_db_sdk::{Auth, BrainClient, CallOptions, EncodeBuilder, ForgetBuilder, RecallBuilder};

// Auth is mandatory — there is no anonymous mode.
let client = BrainClient::connect(addr, Auth::Token(b"brain_...".to_vec())).await?;
let options = CallOptions::default();

// A space refuses every read and write until it is created. Idempotent.
client
    .create_space(
        &SpaceCreateRequest { metadata: None, act_as: None },
        &options,
    )
    .await?;

let request = EncodeBuilder::new("The pump stopped.").wait_derived().build();
let stored = client.encode(&request, &options).await?.value;

let query = RecallBuilder::new("what happened to the pump?").max_results(5).build();
let answer = client.recall(&query, &options).await?.value;
for hit in &answer.memories {
    println!("{} {} {:?}", hit.text, hit.ingested_at, hit.created_at);
    if let Some(assertion) = &hit.promoted_assertion {
        println!("{:?}", assertion.time);
    }
}

let request = MemoryInspectRequest {
    memory_id: stored.memory_id,
    act_as: None,
    trace: true,
    limit: Some(32),
    cursors: None,
};
let rows = client
    .memory_inspect_all(&request, InspectCollection::ASSERTIONS, &options)
    .await?;
for row in rows {
    println!("{} {:?} {:?}", row.text, row.span, row.fallback);
    if let Some(predicate) = &row.predicate {
        println!("{} — {}", predicate.base_form, predicate.definition);
    }
}

client.forget(&ForgetBuilder::new(stored.memory_id).build(), &options).await?;
client.close().await?;
```

## The shape of an answer

A recall comes back on two channels, and the difference between them is the
whole model: **`claims` is the answer** — the value Brain's cell index returned
— and **`memories` is the evidence** for it. The recall above declares no
shape, so it answers `Passages`: no claim, and the memories *are* the answer.

Declare the `(subject, predicate)` cell the question is about and the claim
channel fills in:

```rust
use brain_db_sdk::wire::types::WantWire;

let answer = client
    .recall(
        &RecallBuilder::new("what plan is acme on?")
            .want(WantWire::Singular)
            .cell(acme_id, "billing:plan")
            .build(),
        &options,
    )
    .await?
    .value;

for claim in &answer.claims {
    println!("{} (tier {})", claim.object_label, claim.tier);
}
```

`answer.shape` says what kind of answer this is:

| | |
|---|---|
| `Singular` | one claim, current and in force, with its evidence |
| `Set` | every current claim in the cell — complete, not sampled, paged by `claims_next_cursor` |
| `Contested` | the cell is disputed and nothing in it is current; every contesting claim is in `claims`, and you close the contest by naming a survivor to `resolve_statement_conflict` |
| `Scalar` | a number over the filter set, with the filter stated |
| `Empty` | nothing, explicitly |
| `Passages` | bounded memories — what an omitted `want` resolves to |

**`Empty` is an explicit "nothing I hold answers this"** — not an error, and not
a nearest match returned out of politeness. It is read from the cell index, so
it can never be retrieval coming up short. `is_explicitly_empty()` tests for
it, and `empty_reason` says which kind of nothing: `NoCell` (nothing was ever
recorded at that subject and predicate), `NoCurrentClaim` (something was, and
`emptied_by_state` names the state that ended it), or `NotInForce` (a current
claim exists but is outside the read's world time — a lapsed lease, a future
plan). A `Passages` answer carrying no memories is a different answer: a
question Brain could not locate.

`shape_disposition` says how the shape was reached — `Honoured` if the `want`
was delivered as asked, `Displaced` if the truth state overrode it (asked
`Singular`, cell contested, answered `Contested`), `NotDeclared` if no `want`
was set. A shape is never approximated: `Singular` or `Set` asked for without a
`.cell()` is refused `InvalidArgument` rather than quietly answered with
`Passages`.

`recall()` drains the stream into a `RecallAnswer`, which carries `shape`,
`claims`, `memories`, the read's `settled_through_lsn` and `accepted_write_lsn`,
`premise` when the recall checked whether the entities the cue names hold
the facts that answer it, and `degraded` when it answered without part of the
read pipeline — `Some(RecallDegradedWire::SemanticUnavailable)` means the cue
was not embedded and the answer comes from term, entity and structured matches
only; `None` means the recall ran whole. `RecallAnswer::from_frames` is the
same drain over frames you already hold. The rest — `shape_disposition`, `empty_reason`,
`emptied_by_state`, `cell`, `claims_next_cursor`, and `evidence_complete`
(true exactly when the required read finished, the checked answer was not
stopped, and no gap names missing evidence — a filter, `exclude`, the budget,
the diversity penalty or a declining lane dropped no cited memory, and every
listed set is whole; false means *this is true and I could not show you why*.
A traced recall's `resolution.gaps` lists each gap, and a gap always makes it
false, while a stopped checked answer shows in `checked_answer` with no gap) — is on the streamed frames, so reach for
`recall_frames()` when you need them.

Attach native provenance with `EncodeBuilder::source_context`. `created_at`
carries the source clock when known. `source_kind` (`SourceKindWire`),
`creator_kind` (`AgentKindWire`), `participants` (at most `MAX_PARTICIPANTS`),
`audience_group`, `on_behalf_of` and `organization` declare the utterance; each
is omitted from the wire when undeclared. Brain assigns `ingested_at` in Unix
nanoseconds. A promoted native hit or exchange member carries the selected
assertion's qualified ID and optional `promoted_assertion.time`. Traced
inspect returns assertion and receipt pages with optional continuations. Each row's `span` cites a
half-open UTF-8 byte range in the memory text. A declared predicate resolves
to an active schema ID. An open predicate keeps its base form, definition and
structural slots. An unstructured row has no predicate and keeps cited
content, references when present and optional source creation time.

## Connecting

The URL is the configuration form for a Brain connection. There are two forms:

```text
brain://brain_REPLACE_WITH_YOUR_KEY@host:18080/acme  # Form A
brain://brain_REPLACE_WITH_YOUR_KEY@host:18080       # Form B
```

Form A is a namespace-bound key. The `/acme` path is an assertion checked
against the key, never a grant. Form B is a service principal: it names its
target namespace and space with `act_as` on each request. A missing target is
refused; it is never defaulted.

Use `brain+https://` for the HTTP edge. The defaults are port `18080` for
`brain://` and `443` for `brain+https://`; `brain+https://` with
`sslmode=disable` defaults to port `80`. `sslmode=verify-full` is the default;
the only accepted values are `verify-full`, `require`, and `disable`.
`disable` is accepted only for `localhost`, `127.0.0.0/8`, or `::1`.

Keep the URL in `BRAIN_URL`, rather than putting a credential on a command
line where it lands in shell history and the process title. An explicit URL
argument wins; `BRAIN_URL` is the fallback. The parser is already exposed for
both cases:

```rust
use brain_db_sdk::{BrainUrl, BRAIN_URL_ENV};

let url = BrainUrl::parse("brain://brain_REPLACE_WITH_YOUR_KEY@host:18080/acme")?;
let from_env = BrainUrl::from_env()?; // reads BRAIN_URL_ENV ("BRAIN_URL")
let (host, port, config) = url.into_parts();
// Resolve host:port as needed, then pass `config` to BrainClient::connect_with.
```

A space never appears in a URL. A space exists only once `create_space`
(SPACE_CREATE) has run for it — which also creates its namespace when that is
new — and every read or write before then is refused with `InvalidArgument`
(`is_space_not_found()`). Reads answer from the caller's space only. Spaces
are named per request. The URL path can assert only the
namespace; it cannot grant access or select a space.

The existing programmatic constructors still work and are the right choice for
tests and embedded use. Use `BrainClient::connect` or `connect_with` when the
application already has its host, port, and `ClientConfig`; use `BrainUrl` for
configuration.

## What you can do

| | Verbs |
|---|---|
| **Memories** | `encode` · `recall` · `forget` · `link` / `unlink` · `encode_vector_direct`¹ |
| **Ask** | `plan` · `reason` · `query_explain` / `query_trace`¹ |
| **Entities** | `create_entity` · `get_entity` · `resolve_entity`¹ · `list_entities` · `entity_type_list` · `update_entity` · `rename_entity` · `merge_entities` / `unmerge_entity` · `tombstone_entity` |
| **Statements** | `create_statement` · `get_statement` · `list_statements` · `statement_history` · `supersede_statement` · `retract_statement` · `tombstone_statement` |
| **Claim currency** | `resolve_statement_conflict` · `void_statement` · `retier_statement` — each needs the `RESOLVE` capability *and* a trust tier at least the highest in the contest |
| **Relations** | `create_relation`² · `get_relation` · `list_relations_from` / `list_relations_to` · `traverse_relations` · `supersede_relation`² · `tombstone_relation` |
| **Schema** | `upload_schema` · `get_schema` · `list_schemas` · `validate_schema` · `replace_schema` · `drop_schema` · `materialize_procedural` |
| **Transactions** | `txn_begin` · `txn_commit` · `txn_abort` |
| **Change feed** | `subscribe` → [`Subscription`] |
| **Inspect** | `memory_list` · `memory_inspect` · `memory_inspect_all` · `graph_fetch` · `capabilities` · `extractor_list` · `ping` |
| **Spaces & sessions** | `create_space` / `list_spaces` / `delete_space` · `create_session` / `list_sessions` / `delete_session` |
| **Provider keys** | `put_llm_credential` / `get_llm_credential` / `delete_llm_credential` / `verify_llm_credential` · `put_embed_credential` / `get_embed_credential` / `delete_embed_credential` — two separate keys: extraction bills to the first, every write and every semantic read to the second |

¹ Refused on an exact space with `ExactSpaceUnsupported`; `is_unsupported_on_exact_space()` tests for it. There `resolve_entity` is refused only when `allow_create` is set: an exact space's graph is written by extraction, `create_entity` and `create_relation`. Entity, relation and statement edits commit in the space.
² Needs 1–8 active evidence memories from the caller's space, as 16-byte ids: `memory_id_bytes(encoded.memory_id)` converts an ENCODE or MEMORY_LIST memory id to those big-endian bytes, and `memory_id_from_bytes` converts back; a request (or a `supersede_relation` replacement) with a non-empty `properties_blob` is refused on an exact space with `ExactSpaceUnsupported`. `create_entity` returns the existing id for a name the space already holds, never a conflict. It needs no subject (the entity is then the tenant's) and takes up to 8 `aliases`, each non-blank and at most 256 bytes; a breach is refused naming `aliases`.

Relation and relation-bearing graph reads expose `polarity` and `modality`.
Default graph traversal follows affirmed actual or habitual relations.

`encode`, `recall` and `forget` get ergonomic builders ([`EncodeBuilder`] / [`RecallBuilder`] / [`ForgetBuilder`] — the only three in [`verbs`]); every other verb takes a struct from [`wire::types`]. Every streaming verb has a `*_frames()` sibling that hands back raw frames instead of the drained projection.

For delegated ENCODE, call `EncodeBuilder::act_as(namespace, space, subject)`
with a non-empty subject. Subjectless RECALL delegation uses
`RecallBuilder::act_as(namespace, space)`.

## Concurrency

Every verb takes `&self`, so **one connection serves many requests at once**. [`MuxConnection`] runs a background reader that demultiplexes responses by `stream_id`; share a client across tasks behind an `Arc` rather than opening a socket per task.

[`Pool`] round-robins across several connections, and its `get_healthy()` replaces a member whose socket has died before handing it out — so a long-lived pool survives a server restart.

## Retry

Native requests automatically retry engine overload (0x0091), and HTTP requests retry 503 with engine code `overloaded` and 429 with `Retry-After` or code `rate_limited`. Each write attempt sends the same idempotency key. The client waits for the server hint or exponential backoff with up to 20% additional jitter, defaults to five total attempts and ten seconds of cumulative backoff, and returns the last refusal if the next retry cannot fit. Configure these limits through `ClientConfig::retry` or `with_retry_policy` for HTTP. Use `with_retry` to opt into retries for other native transient failures.

```rust
use brain_db_sdk::{with_retry, RetryPolicy};

let req = ForgetBuilder::new(stored.memory_id).build();
let resp = with_retry(&RetryPolicy::default(), |options| {
    let client = &client;
    let req = &req;
    async move { client.forget(req, &options).await }
}).await?;
```

## Configuration

`connect` uses `ClientConfig::new(auth)`: streaming advertised, a 10s connect timeout and a 30s per-request read timeout — except a `WaitMode::Derived` encode, which waits on the asynchronous half of the write under `derived_write_timeout` (`DEFAULT_DERIVED_WRITE_TIMEOUT`, 120s). Pass a tuned config to `connect_with`. There is deliberately no `Default`: a connection with no credential cannot exist.

## Two transports

The client above speaks Brain's **BRNF wire protocol** straight to a socket, with no dependency on Brain's internal code. That is the one to use when you can open a TCP connection to Brain, and the only one with streaming, transactions and typed-graph management.

When Brain sits behind an HTTP edge — the Arc cloud gateway, or a self-hosted `brain-edge` — use [`BrainHttpClient`] instead. Same verb names, field names and error shape as the Python and TypeScript SDKs; the canonical contract is [`contract/http-routes.json`](https://github.com/arc-labs-ai/brain-sdk/blob/main/contract/http-routes.json).

This example uses `serde_json` to construct the typed `SourceContext` from
HTTP JSON.

```rust
use brain_db_sdk::http::{EncodeInput, RecallInput, SourceContext, WaitMode};
use brain_db_sdk::BrainHttpClient;

let brain = BrainHttpClient::from_env()?;
let source_context: SourceContext = serde_json::from_str(r#"{
    "created_at": {
        "value": {"instant": "1668125160000000000"},
        "precision": "minute",
        "zone": {"offset": 0}
    },
    "creator": "Ari",
    "audience": [{"agent": "Sam", "primary": true}],
    "source": {"id": "log-42", "title": "Shift log", "part_of": "site-log"},
    "lang": "en",
    "region": "US",
    "source_kind": "log",
    "creator_kind": "person",
    "participants": ["Ari", "Sam"]
}"#)?;
let stored = brain.encode(&EncodeInput {
    text: "The pump stopped yesterday.".into(),
    source_context: Some(source_context),
    wait: WaitMode::Derived,
    ..Default::default()
}).await?;
println!("{}", stored.ingested_at);
let answer = brain.recall(&RecallInput {
    query: "what happened to the pump?".into(),
    max_results: Some(3),
    ..Default::default()
}).await?;
if let Some(premise) = &answer.premise {
    println!("{:?} asked {:?} found {:?}", premise.state, premise.asked, premise.found);
}
for hit in &answer.memories {
    println!("{} {:?}", hit.ingested_at, hit.created_at);
    if let Some(assertion) = &hit.assertion {
        println!("{:?} {:?}", assertion.id, assertion.time);
    }
}
```

`BrainHttpClient::from_env()` consumes the parsed `BRAIN_URL` into the HTTP client; a
`brain://` wire URL is rejected because it addresses the native data plane.

Open the HTTP change feed with `client.subscribe(&SubscribeQuery::default())`
and read events with `Subscription::next`. Drop the stream to close it.
Reopen with `client.subscribe_resuming(&query, event_id)` using the last
`Subscription::last_event_id()`.

Failures surface as [`BrainHttpError`] (`status` + `code`); idempotent verbs retry under [`HttpRetryPolicy`], overridable with `.with_retry_policy(…)`, and the 30s `DEFAULT_TIMEOUT` with `.with_timeout(…)`. A call is cancelled by dropping its future, so a deadline shared by several calls is `tokio::time::timeout_at` around each one; the TypeScript client's per-call `signal` has no other Rust counterpart.

### Spaces and subjects

A key has one scope. A **space key** is bound to one space: it may name nothing or its own space, and naming another is `403 scope.space_forbidden`. A **namespace key** addresses any space in its namespace and must name one on every memory request (`400 scope.space_required` otherwise). With the `space:create` capability, naming an unknown slug creates that space on first use; without it the answer is `404 space.not_found`, and past the plan's space limit `403 space.limit_reached`.

```rust
// Client-wide: every request names this space and acts for this user.
let brain = BrainHttpClient::from_env()?.with_space("work-notes")?.with_subject("user-42")?;
// Per request: a scoped copy; `brain` is unchanged.
let hits = brain.with_space("journal")?.recall(&RecallInput { query: "q".into(), ..Default::default() }).await?;
```

`with_space` sends `X-Brain-Space`: a space UUID or a slug (lowercase `a-z0-9`, `-`, `.`, `_`, 1–63 characters, starting with a letter or digit); anything else is refused before sending with `status: 0`, `code: "config"`. `with_subject` sends `X-Brain-Subject`, one stable id per end user, so extraction attributes memories to one person. The provider-credential calls belong to the namespace and never send `X-Brain-Space`, even from a scoped client. Each refusal has a predicate on `BrainHttpError`: `is_space_required()`, `is_space_invalid()`, `is_space_forbidden()`, `is_space_not_found()`, `is_space_limit_reached()` and `is_space_not_applicable()` (`400 scope.space_not_applicable`: a space header on a namespace-level route).

Every request sends `X-Brain-Client: brain-sdk-rust/<version>`.

Wire failures surface as [`BrainError`], whose `is_retryable()` drives the retry combinator. Both [`BrainError`] and [`BrainHttpError`] expose `is_unsupported_on_exact_space()` for operations refused on that space. The native predicate matches `ErrorCodeWire::ExactSpaceUnsupported` (`0x004E`). The HTTP predicate matches HTTP 400 with `engine_code: "exact_space_unsupported"`.

Use `is_space_not_found()` to identify a missing space, create it and repeat the request. This predicate matches native `InvalidArgument` or HTTP 400 with `engine_code: "invalid_argument"` when the error message starts with `space not found`. It also matches the gateway's `404 space.not_found` on HTTP.

Four server codes get their own predicates, because a caller has to treat them differently and the category alone does not say which: `is_act_as_denied()`, `is_llm_credential_missing()` (terminal — no key is registered, so retrying cannot help), `is_llm_credential_unavailable()` (retryable — the sealed credential store could not be read) and `is_shard_storage_faulted()` (terminal until an operator restarts the shard, so surface it as an outage and not as a blip). Python spells these as `ServerError` subclasses and TypeScript as `isActAsDenied`-style functions.

## Tests

```bash
cargo test            # 239 tests across 40 suites, with no server running
cargo clippy --all-targets
```

The wire codec is checked byte-for-byte against the shared conformance corpus: all 181 `.bin`/`.json` cases decode and re-encode to identical bytes, so this SDK and Brain cannot drift on the wire. The rest is mock-server round-trips — handshake, streaming recall, retry recovery, concurrent multiplexing, typed-graph verbs.

Integration suites run against a real server when `BRAIN_SDK_IT_DATA` is set and skip otherwise (`scripts/it-server.sh up` boots one and exports the vars; `BRAIN_SDK_IT_ADMIN`, `BRAIN_SDK_IT_ADMIN_SECRET` and `BRAIN_SDK_IT_NAMESPACE` all have defaults). Set `BRAIN_SDK_IT_REQUIRED=1` wherever a server is meant to be reachable, so a misconfigured one fails instead of reading as green.

Live HTTP edge smoke tests cover identity, capabilities, and an encode/recall/list/forget lifecycle across all three SDKs. From the repo root:

```bash
BRAIN_SDK_IT_HTTP=https://edge.example BRAIN_SDK_IT_HTTP_KEY=brain_… scripts/edge-it.sh
```

The crate exports its own release version as `SDK_VERSION`, taken from `CARGO_PKG_VERSION` so it cannot disagree with `Cargo.toml`.

The wire protocol is specified in [`brain-db`'s `spec/04_wire_protocol/`](https://github.com/arc-labs-ai/brain-db/tree/main/spec/04_wire_protocol).

License: Apache-2.0.

[`BrainHttpClient`]: https://github.com/arc-labs-ai/brain-sdk/blob/main/rust/src/http/client.rs
[`BrainHttpError`]: https://github.com/arc-labs-ai/brain-sdk/blob/main/rust/src/http/error.rs
[`HttpRetryPolicy`]: https://github.com/arc-labs-ai/brain-sdk/blob/main/rust/src/http/retry.rs
[`BrainClient`]: https://github.com/arc-labs-ai/brain-sdk/blob/main/rust/src/client.rs
[`BrainError`]: https://github.com/arc-labs-ai/brain-sdk/blob/main/rust/src/error.rs
[`MuxConnection`]: https://github.com/arc-labs-ai/brain-sdk/blob/main/rust/src/mux.rs
[`Subscription`]: https://github.com/arc-labs-ai/brain-sdk/blob/main/rust/src/mux.rs
[`Pool`]: https://github.com/arc-labs-ai/brain-sdk/blob/main/rust/src/pool.rs
[`verbs`]: https://github.com/arc-labs-ai/brain-sdk/blob/main/rust/src/verbs.rs
[`EncodeBuilder`]: https://github.com/arc-labs-ai/brain-sdk/blob/main/rust/src/verbs.rs
[`RecallBuilder`]: https://github.com/arc-labs-ai/brain-sdk/blob/main/rust/src/verbs.rs
[`ForgetBuilder`]: https://github.com/arc-labs-ai/brain-sdk/blob/main/rust/src/verbs.rs
[`wire::types`]: https://github.com/arc-labs-ai/brain-sdk/blob/main/rust/src/wire/types.rs
