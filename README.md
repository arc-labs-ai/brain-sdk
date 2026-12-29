# brain-sdk

First-party client SDKs for the [Brain](https://github.com/arc-labs-ai/brain-db) memory database, in **Rust**, **Python** and **TypeScript**.

Brain stores what your application learns and hands it back when something is relevant. These are the clients your code uses to talk to it: write memories, recall them by meaning, and read and shape the typed graph Brain builds out of them.

```bash
cargo add brain-db-sdk        # Rust  — MSRV 1.75, needs a tokio runtime
pip install brain-db-sdk      # Python — 3.10+
npm install @brain-db/sdk     # TypeScript — Node 20+, ESM only
```

| Dir | Registry | Package | Import |
|---|---|---|---|
| [`rust/`](rust/) | crates.io | `brain-db-sdk` | `brain_db_sdk` |
| [`python/`](python/) | PyPI | `brain-db-sdk` | `brain_db_sdk` |
| [`typescript/`](typescript/) | npm | `@brain-db/sdk` | `@brain-db/sdk` |

Each package has its own README with a quickstart, the full verb surface, and its test commands.

## Writing source context and reading assertions

Pass the source content as `text` and send provenance in optional
`source_context`. This HTTP encode body records a source creation time at minute
precision, a creator and primary audience member, and the source record.

```json
{
  "text": "The pump stopped yesterday.",
  "source_context": {
    "created_at": {
      "value": {"instant": "1668125160000000000"},
      "precision": "minute",
      "zone": {"offset": 0}
    },
    "creator": "Ari",
    "audience": [{"agent": "Sam", "primary": true}],
    "source": {"id": "log-42", "title": "Shift log", "part_of": "site-log"},
    "lang": "en",
    "region": "US"
  }
}
```

Declare who takes part in the content and what kind of content it is with the
optional utterance keys. Brain binds "I", "you", "we" and a narrator to these
agents. A reference it cannot place is kept open: the completed compose receipt
lists it under `opened` with its cause (`no_agent` for an undeclared agent),
space status counts it in `open_references`, and it resolves when matching
identity arrives. A role kept as its words with no key any identity could
resolve (a pro-form nothing names) never becomes an entity: space status counts
it in `unkeyed_references` until the memory is republished without it or
forgotten. A role whose name or description cannot designate anyone is
refused with compose reason `invalid_reference` and a `detail` naming the role
and its cause. A fact that is
only the turn's own speech act (a greeting, thanks, a question asked) is
refused with compose reason `speech_act` and stored as neither statement nor
edge.

```json
{
  "text": "I moved to Lyon last spring.",
  "source_context": {
    "creator": "Nate",
    "source_kind": "conversation_turn",
    "creator_kind": "person",
    "participants": ["Joanna", "Nate"]
  }
}
```

| Key | Meaning |
| --- | --- |
| `source_kind` | `conversation_turn`, `document`, `email`, `note`, `log`, `tool_output`, `instructions`, `narrative` or `form`. |
| `creator_kind` | `person`, `agent`, `service`, `tool` or `device`. |
| `participants` | Everyone taking part, at most 64. With no primary `audience` member, the single participant other than the speaker is the addressee. |
| `audience_group` | A group the content addresses as its reader, such as `employees`. |
| `on_behalf_of` | The principal an agent creator acts for. |
| `organization` | The organization the creator speaks for. |

Each key is omitted when undeclared, and an unknown kind is refused.

A passage recall whose query names known entities reports `premise`: `state`
is `supported` (a matching fact has a named entity as its subject, bound by a
declared or model-derived resolution), `contradicted` (a stored claim
excludes it; `contradiction` says how: `other_subject` when another subject
holds the asked thing under a relation the schema declares one subject per
object, `value` when a one-valued property holds another value, or `denied`
when the named subjects' own claims deny it in more memories than affirm it),
`no_evidence` (the memories read are settled and nothing matched),
`contested`, or `unknown` (`unknown` says why: `unresolved`,
`extraction_pending`, `extraction_failed`, `read_fault`, or `other_holder`
when other subjects hold the asked fact under no relation excluding the named
one, with `found` and `claims` naming them). The absence of the named
subject's claims never contradicts a premise. Unknown is not "no": nothing
bound decides the premise and the memories read cannot show that nothing
matches. It carries the entity ids it `asked` about
and `found`, the `claims` the judgement rests on, each with the `basis` its
subject was decided by (`declared` with the source-context agent, `composer`
with its reference label, or `unrecorded`), and the `memories` it read with
their extraction state. The native frame carries the same check as `premise`
with `state` 1 to 5 and 16-byte ids; it is absent when the recall did not
check.

A recall that answered without part of its read pipeline reports `degraded`:
`semantic_unavailable` when the embedding endpoint was unreachable or has not
verified the deployment's vector space, so the query was not embedded and the
answer comes from term, entity and structured matches only (a later recall
reads the full pipeline once the endpoint answers); `graph_walk` when the walk
of the query's chain of relations stopped at the deadline before its last
relation, so `paths` includes partial paths stopped at `deadline`.
`degraded` is absent when the recall ran whole. HTTP clients read it as a
string reason and map a reason they do not know to `unknown`; the native recall
answer carries it as `RecallDegradedWire` (`SemanticUnavailable` 0,
`GraphWalk` 1), and the native decoder refuses a discriminant it does not know.

A recall whose query names a chain of relations from a subject it binds
carries `paths`, from the final frame: at most six, complete paths before
partial ones, each group by descending `score`, and empty (omitted on the
native wire) when no chain was walked. A path has its `anchor` (the entity it
starts from, the query operand it binds, and whether that subject was
`ambiguous`), at most eight `edges` (each claim crossed with its statement,
relation, `forward` or `backward` direction, `from` entity, `to` value and at
most two citing memories with their quotes), its `completion` and `answer`,
`score` (the product of its edge weights: support, not similarity) and
`truncated_steps`. A complete path's answer is its last edge's far end; a
partial path reached `reached` of the chain's `of` relations, stopped at
`deadline`, `rows`, `no_edge` or `kind_mismatch`, and answers nothing. Every
client refuses a path whose completion disagrees with its edges or answer,
or a list over a cap. A traced recall that planned a chain carries the walk's
trace as `walk`.

A recall may carry `time_window`, saying when the asked-about memories were
said: a range (`from_unix_nanos` inclusive and/or `until_unix_nanos`
exclusive) or only `reference_unix_nanos`, the instant the question is asked
at, against which the dates the cue writes are read. Each is signed Unix
nanoseconds, and an unset bound is omitted. Memories said inside rank higher,
and so do memories evidencing a claim whose own words date it inside (its
event time, else the start of its occurred time); none is removed. Brain refuses a window naming neither form or both, or an
empty range (`InvalidArgument`; HTTP 400). Rust builds one with
`RecallTimeWindowWire::range` or `::reference`, Python with
`RecallTimeWindow.range` or `.reference`, TypeScript with
`recallTimeWindowRange` or `recallTimeWindowReference`.

Omit `created_at` when the source time is unknown. Brain assigns `ingested_at`
when it accepts the memory and returns it in the write acknowledgment and on
memory reads. Keep it out of write requests. It records ingestion in Unix
nanoseconds. Source creation time can anchor a relative expression such as
“yesterday”. On a promoted recall hit or exchange member, HTTP returns
`assertion.id` and `assertion.time`. Native clients read the same selection
through `promoted_assertion` (`promotedAssertion` in TypeScript). A selection
can have null time, and the cited time text is returned when visible.

An HTTP recall hit promoted by a timed assertion can include these fields.

```json
{
  "memory_id": "42",
  "text": "The pump stopped yesterday.",
  "ingested_at": "1763200800000000000",
  "assertion": {
    "id": {"memory_id": "42", "generation": "1", "ordinal": 0},
    "time": {
      "start": {"known": {"instant": "1668038400000000000"}},
      "end": {"known": {"instant": "1668124800000000000"}},
      "precision": "day",
      "approximate": false,
      "span": {"start": 17, "end": 26},
      "anchor": null,
      "text": "yesterday"
    }
  }
}
```

Traced memory inspection returns bounded assertion rows and the extraction
receipt under `assertion_inspect`. Each row's `text` states the fact and its
`span` cites a half-open UTF-8 byte range in the memory's derivation text: the
stored text, then each nonblank attachment description after a blank line, so a
span may point past the stored text into a description. A fact quoted from a
description is held by the creator with attribution basis `shared`. A
quantity's `bound` is `exact`, `approximate`, `at_least` or `at_most`. For
example, an open assertion might include these fields.

```json
{
  "text": "The pump stopped on November 10, 2022.",
  "span": {"start": 0, "end": 27},
  "predicate": {
    "base_form": "stop",
    "definition": "cease operating",
    "text": "stopped",
    "span": {"start": 9, "end": 16},
    "lang": "en",
    "resolution": "open"
  },
  "fallback": "open"
}
```

| Inspect fallback | Meaning |
| --- | --- |
| `"declared"` | The predicate matched the active schema. `predicate.resolution` holds `{"declared": predicate_id}`. |
| `"open"` | The fact keeps its predicate sense and structural slots. `predicate.resolution` is `"open"`. |
| `{"unstructured": {"created_at": null}}` | The source fragment has no predicate. `predicate` is null and the row keeps cited content, references when present, and the source creation time when known. |

Relation and relation-bearing graph reads expose both `polarity` and
`modality`. For assertion-derived edges, default graph traversal follows
positive actual assertions, including recurring ones.

## Two transports

Every SDK can reach Brain two ways, and which you want depends on where Brain is.

**The native wire** — Brain's own interface, a binary protocol over TCP: a 31-byte `BRNF` frame header plus CBOR payloads. Each SDK re-implements it by hand, so a Brain server can be driven from any of the three languages with no server-side dependency. Use it when you can open a socket to Brain. It is the only transport with streaming recall, transactions and typed-graph management.

**The HTTP tier** — JSON over HTTP to a Brain HTTP edge: `brain-edge` self-hosted, or the Arc cloud gateway. Server-Sent Events carry the change feed. Same verb names and field names in all three languages, against one contract ([`contract/http-routes.json`](contract/http-routes.json)). Use it when Brain sits behind a gateway rather than on a socket you can open, and you authenticate with an API key.

Every HTTP request names its SDK in `X-Brain-Client`: `brain-sdk-ts/<version>`, `brain-sdk-python/<version>` or `brain-sdk-rust/<version>`. Every Brain client sends this header in one format: `<client>/<version>[ <host-app>]`, printable ASCII, at most 64 bytes, naming software and never a person.


### Custom provider API prefix over HTTP

Set the Base URL when registering a provider key for a compatible endpoint.
Omit it for the official provider endpoint. A changed provider or endpoint
requires a fresh API key, and a keyless request for one is refused with
`409 llm_credential.base_url_key_required`. Omit the key to change only the
model of the installed credential. Read the effective URL with the credential view and use the
view's policy flag to identify older endpoints that need replacement.

```rust
client.put_llm_credential(&PutLlmCredentialInput {
    provider: "openai".into(),
    base_url: Some("https://proxy.example/inference/v1".into()),
    api_key: Some(provider_key),
    ..Default::default()
}).await?;
```

```python
client.put_llm_credential(
    "openai", provider_key, base_url="https://proxy.example/inference/v1"
)
```

```typescript
await client.putLlmCredential({
  provider: "openai",
  apiKey: providerKey,
  baseUrl: "https://proxy.example/inference/v1",
});
```

Under decisions-v2, HTTPS is required in hosted mode. Canonical URLs use
a lowercase scheme and IDNA ASCII host, omit the DNS root dot and default
port, and keep the API path prefix without trailing slashes. Userinfo,
queries and fragments are refused. Official API hosts require a path prefix.
Hosted destinations exclude IPv4 0/8, 127/8, RFC1918, 169.254/16, 100.64/10,
224/4 and limited broadcast, plus IPv6 ::/96, ::1, fc00::/7, fe80::/10 and
ff00::/8. IPv4-mapped IPv6 uses the IPv4 rules. Localhost names are loopback
and mDNS names are refused. Metadata addresses 169.254.169.254,
100.100.100.200 and fd00:ec2::254 are always refused. Development mode can
allow HTTP, loopback and RFC1918/ULA.

## What they do

The surface is the same in all three, in each language's own casing:

| | |
|---|---|
| **Memories** | write, recall by meaning, forget, link and unlink |
| **Ask** | plan, reason, and explain or trace a query |
| **Typed graph** | entities, statements and relations — create, read, supersede, retract, tombstone |
| **Schema** | upload, validate, replace, drop, materialize procedural |
| **Transactions** | begin, commit, abort |
| **Change feed** | subscribe to changes as they land and track write progress through lifecycle events |
| **Spaces & sessions** | the per-request isolation unit, and conversation groupings |

Each client multiplexes: one connection carries many requests at once, demultiplexed by `stream_id`, so verbs are concurrency-safe. Each ships a round-robin pool whose healthy-member accessor replaces a connection whose peer has gone away, and a retry layer with exponential backoff and full jitter that honors a server-sent `retry_after_ms` as its floor.

## One wire, three implementations

The three SDKs share no code, so the thing that keeps them honest is a **conformance corpus** vendored from Brain's reference implementation. Each language decodes all 212 golden `.bin`/`.json` cases and re-encodes them to identical bytes. A change that would drift one SDK off the wire fails its own test suite rather than surfacing as a mystery at runtime.

The native transport uses 31-byte BRNF frame headers. HELLO sends `protocol_version = 1`. WELCOME returns the connection ID, shared capabilities and server limits. HTTP routes use the `/v1` prefix.

## Tests

Each SDK is verified independently against the corpus plus in-process mock-server round-trips — handshake, streaming recall, retry recovery, concurrent multiplexing, typed-graph verbs. None of these need a running Brain; the integration suites that do are skipped unless `BRAIN_SDK_IT_*` is set.

```bash
cd rust       && cargo test
cd python     && python3 -m venv .venv && .venv/bin/pip install -e '.[dev]' && .venv/bin/python -m pytest tests/ -q
cd typescript && npm install && npm test
```

The Python line installs the `dev` extra rather than naming packages one by one, and that matters: `pyproject.toml` sets `asyncio_mode = "auto"`, so without `pytest-asyncio` every `tests/aio_*` case fails on collection rather than skipping.

## License

Apache-2.0 — see [`LICENSE`](LICENSE). © 2026 Niraj Georgian.
