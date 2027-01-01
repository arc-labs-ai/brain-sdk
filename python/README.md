# brain-db-sdk (Python)

The Python client for the [Brain](https://github.com/arc-labs-ai/brain-db) memory database.

Brain stores what your application learns and hands it back when something is relevant. This package is how a Python program talks to it: write memories, recall them by meaning, and read and shape the typed graph Brain builds out of them.

```bash
pip install brain-db-sdk
```

Python 3.10+. One runtime dependency, `cbor2>=5.9` (a security floor, not a feature one). Ships `py.typed`, so annotations reach downstream type checkers.

## Quickstart

```python
from brain_db_sdk import (
    Auth,
    BrainClient,
    EncodeBuilder,
    ForgetBuilder,
    RecallBuilder,
    RetryPolicy,
    with_retry,
)
from brain_db_sdk.wire.types import (
    AudienceMember,
    CreatedAt,
    MemoryInspectRequest,
    Source,
    SourceContext,
    SpaceCreateRequest,
)

# Auth is mandatory — there is no anonymous mode.
with BrainClient.connect("127.0.0.1", 9090, Auth.token(b"brain_...")) as client:
    # Brain serves no read or write in a space before it is created.
    # Idempotent: creating an existing space returns it with created=False.
    client.create_space(SpaceCreateRequest())

    utterance = "The pump stopped yesterday."
    source = SourceContext(
        created_at=CreatedAt({"Instant": 1668125160000000000}, "Minute", {"offset": 0}),
        creator="Ari",
        audience=[AudienceMember(agent="Sam", primary=True)],
        source=Source(id="log-42", title="Shift log", part_of="site-log"),
        lang="en",
        region="US",
        source_kind="log",
        creator_kind="person",
        participants=["Ari", "Sam"],
    )
    stored = client.encode(EncodeBuilder(utterance).source(source).derived().build()).value

    query = RecallBuilder("what happened to the pump?").limit(5).build()
    answer = client.recall(query).value
    if answer.premise is not None:  # a PremiseStateWire discriminant and entity ids
        print(answer.premise.state, answer.premise.asked, answer.premise.found)
    for memory in answer.memories:
        print(memory.text, memory.ingested_at, memory.created_at)
        if memory.promoted_assertion is not None:
            print(memory.promoted_assertion.time)

    inspected = client.memory_inspect_all(
        MemoryInspectRequest(stored.memory_id, limit=32),
        collections=("assertions", "compose_outcomes"),
    )
    for row in inspected.rows["assertions"]:
        print(row.text, row.span, row.fallback)
        if row.predicate is not None:
            print(row.predicate["base_form"], row.predicate["definition"])

    # Reuse the same idempotency key for retries of this forget.
    req = ForgetBuilder(stored.memory_id).build()
    with_retry(lambda options: client.forget(req, options), RetryPolicy())
```

`created_at` carries the source clock when known. Brain assigns `ingested_at`
in Unix nanoseconds. A promoted recall hit or exchange member carries the
selected assertion's qualified ID and optional `promoted_assertion.time`.
Traced inspect returns assertion and receipt pages with optional continuations.
The row's `span` cites a half-open UTF-8 byte range in the memory
text. A declared predicate resolves to an active schema ID. An open predicate
keeps its base form, definition and structural slots. An unstructured row has
no predicate and keeps cited content, references when present and optional
source creation time.

A recall answer carries two channels. `answer.claims` is the **answer** — the value Brain's cell index returned for the `(subject, predicate)` cell the caller declared — and `answer.memories` is the **evidence** for it. `answer.shape` (an `AnswerShapeWire` discriminant) says how to read them: `PASSAGES` has no claim and its memories *are* the answer, `SINGULAR` / `SET` / `CONTESTED` carry claims, `SCALAR` carries a number over the filter set, and **`EMPTY` is an explicit "nothing I hold answers this"** — read from the cell index, so never a retrieval shortfall, not an error, and not a nearest match returned out of politeness. Declare a shape with `RecallBuilder.want(...)` and the cell it is about with `.cell(subject_id, "acme:sky_color")`; ask for neither and the answer is `PASSAGES`, which the response reports as not-declared rather than as something Brain inferred from the cue.

`answer.degraded` (a `RecallDegradedWire` discriminant) names the part of the read pipeline the answer was read without, and is `None` when the recall ran whole. `SEMANTIC_UNAVAILABLE` means the cue was not embedded — the embedding endpoint was unreachable or has not verified the deployment's vector space — so the answer comes from term, entity and structured matches only. `RecallAnswer.from_frames(frames)` is the same drain `recall()` applies, over frames you already hold.

Four fields are where a caller branches, and all four are on the same frame:

- **`shape_disposition`** — `NOT_DECLARED`, `HONOURED`, or `DISPLACED`. A `want` is never approximated. If the truth state displaced it (you asked `SINGULAR`, the cell is contested), the shape you got is named and so is the reason. A shape Brain *refuses* is an error response, so it never reaches here.
- **`empty_reason`** on an `EMPTY` answer — `NO_CELL` (nothing was ever written at this cell), `NO_CURRENT_CLAIM` (something was, and `emptied_by_state` names the `ClaimStateWire` that ended it — superseded, retracted, voided), or `NOT_IN_FORCE` (a current claim exists but the read's world time falls outside its validity window: a lapsed lease, a future plan). Three different situations for the caller: write it, go look at the history, or ask at a different time.
- **`evidence_complete`** — True exactly when the required read finished, the checked answer was not stopped (a stop shows in `checked_answer`), and no gap names missing evidence: a filter, `exclude`, the budget, the diversity penalty or a declining lane dropped no memory the answer cites, and every set the answer lists is whole. A traced recall lists each gap in `trace.resolution.gaps`; a gap always makes it false, but it can be false with no gap. It says nothing about the claim: a declared cell whose candidate generation came up short still answers from the index, and that is *not* the same as `EMPTY`.
- **`claims_next_cursor`** — a `SET` answer is complete and paged, never cut by `.limit(...)`, which bounds the page. Feed the cursor back through `.claims_page(cursor)` until it comes back empty.

Each claim is a `ClaimView`: `object_label`, an optional `object_entity_id`, its `state` and provenance `tier`, a confidence, the validity window, and the memory ids that are its evidence.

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
argument wins; `BRAIN_URL` is the fallback. The parser is exposed for both
cases:

```python
from brain_db_sdk import BrainUrl

url = BrainUrl.parse("brain://brain_REPLACE_WITH_YOUR_KEY@host:18080/acme")
from_env = BrainUrl.from_env()  # reads BRAIN_URL
host, port, config = url.to_parts()
# Pass host, port and config to BrainClient.connect_with(...).
```

A space never appears in a URL. A space is created only by `create_space`
(SPACE_CREATE, which also creates the namespace when it is new), and every read
and write in a space that was never created is refused with `InvalidArgument`
(`0x0040`) "space not found" — test for it with `is_space_not_found`. Spaces
are named per request. The URL path can assert only the namespace; it cannot
grant access or select a space. A memory operation without a resolved space
returns native `SPACE_REQUIRED` (`0x004D`) or HTTP 400 with problem code
`scope.space_required`.

The programmatic constructors are the right choice for tests and embedded use.
Use `BrainClient.connect` or `connect_with` when the application already has
its host, port, and `Auth`/`ClientConfig`; use `BrainUrl` for configuration.

## What you can do

68 verbs; the 12 whose responses stream also have a `_frames()` variant.

| | Verbs |
|---|---|
| **Memories** | `encode` · `recall` · `forget` · `link` / `unlink` · `encode_vector_direct` |
| **Ask** | `plan` · `reason` · `query_explain` / `query_trace` |
| **Typed graph** | `create_entity` · `create_statement` · `create_relation` · plus the read, supersede, retract and tombstone verbs for each (see [On a created space](#on-a-created-space)) |
| **Claim currency** | `resolve_statement_conflict` · `void_statement` · `retier_statement` |
| **Provider keys** | `put_llm_credential` / `get_llm_credential` / `delete_llm_credential` / `verify_llm_credential` · `put_embed_credential` / `get_embed_credential` / `delete_embed_credential` |
| **Schema** | `upload_schema` · `validate_schema` · `replace_schema` · `drop_schema` · `materialize_procedural` |
| **Transactions** | `txn_begin` · `txn_commit` · `txn_abort` |
| **Change feed** | `subscribe` → `Subscription` · `cancel_stream` |
| **Inspect** | `memory_list` · `memory_inspect` · `memory_inspect_all` · `graph_fetch` · `capabilities` · `extractor_list` · `entity_type_list` · `ping` |
| **Spaces & sessions** | `create_space` / `list_spaces` / `delete_space` · `create_session` / `list_sessions` / `delete_session` |

A **space** is the per-request isolation unit and a **session** groups a conversation; a trusted principal targets either with `act_as`. A space must be created with `create_space` before anything is read from or written to it; memory list and the statement, entity, graph and relation reads answer from the caller's space only.

### On a created space

A space's entities are created by extraction, `create_entity` and `create_relation`; `resolve_entity` with `allow_create` is refused there. Entity, relation and statement edits, and the claim-currency verbs, commit in the space. `encode_vector_direct`, `query_trace` and the merge-proposal and contradiction-audit admin verbs are refused there too. A refused operation returns native `EXACT_SPACE_UNSUPPORTED` (`0x004E`). HTTP exposes this refusal as status 400 with engine code `exact_space_unsupported`. Use `is_unsupported_on_exact_space(err)` for native errors and `brain_db_sdk.http.is_unsupported_on_exact_space(err)` for HTTP errors.

`create_relation` and `supersede_relation` are supported with valid evidence and an empty `properties_blob`. A non-empty `properties_blob` returns the same typed refusal for the unsupported argument.

| Refused | Served |
|---|---|
| `update_entity` · `rename_entity` · `merge_entities` · `unmerge_entity` · `tombstone_entity` | `create_entity` — a same-name create returns the existing `entity_id`, never a conflict. It needs no subject (the entity is then the tenant's) and takes up to 8 `aliases`, each non-blank and at most 256 bytes; a breach is refused naming `aliases` |
| `supersede_relation` · `tombstone_relation` | `create_relation` — `evidence` must name 1-8 memory ids active in the caller's space (`EvidenceRef.inline([memory_id_bytes(m) for m in ids])`) |
| `supersede_statement` · `tombstone_statement` · `retract_statement` · `void_statement` · `resolve_statement_conflict` · `retier_statement` | `create_statement` — its `evidence` names 1-8 active memory ids |

To correct a claim on a space, write a new memory or create a new statement; there is no in-place edit, retraction or tombstone.

`memory_id_bytes(memory_id)` turns the integer `memory_id` that `encode`, `memory_list` and `recall` report into the 16 big-endian bytes relation and statement evidence carries; `memory_id_from_bytes` is its inverse. Both refuse anything that is not a u128 or exactly 16 bytes:

```python
from brain_db_sdk import memory_id_bytes
from brain_db_sdk.wire.types import EvidenceRef, RelationCreateRequest, RelationGetRequest

note = client.encode(EncodeBuilder("Ada and Babbage built the engine together").build()).value
created = client.create_relation(
    RelationCreateRequest(
        relation_type="org:collaborated_with",
        from_entity=ada,
        to_entity=babbage,
        properties_blob=[],
        evidence=EvidenceRef.inline([memory_id_bytes(note.memory_id)]),
        extractor_id=0,
        confidence=0.9,
        valid_from_unix_nanos=0,
        valid_to_unix_nanos=(1 << 64) - 1,
        session_id=0,
    )
).value
relation = client.get_relation(
    RelationGetRequest(created.relation_id, follow_supersession=False)
).value.relation
print(relation.polarity, relation.modality)
```

Relation and relation-bearing graph reads carry these qualifications. Default
graph traversal follows affirmed actual or habitual relations.

A space write's `pending_stages` names only the extractor.

Entities, statements and relations share the **Typed graph** row because they share one key and one mental model — write them, read them, end them. **Claim currency** sits outside that row because it needs a capability the writing key does not have. **Provider keys** sits outside it because it is namespace-wide configuration that gates the write path rather than anything you reach along it: get these wrong and every `encode` is refused.

### Claim currency

The three verbs that decide which claim a cell reads as **current**. `resolve_statement_conflict` closes a contest by naming the survivor, and every other contesting claim is superseded by it; `void_statement` records that an interval was *never* valid — excluded from every world-time read, not ended — and hands back every `valid_to` the voided claim imposed on the rows it displaced; `retier_statement` changes a claim's provenance tier (`0` Reported, `1` Observed, `2` Asserted, `3` Curated), which is otherwise immutable after write.

All three commit on a created space. They are separated from the typed graph because they need a different key. Each requires the `RESOLVE` capability, **and** a trust tier at least the highest present in the contest — defeating a Curated claim needs Curated, whichever side of the contest it sits on. `RESOLVE` is in no permission bundle, so an `ENCODE` key reaches none of them. `retier_statement` carries a second bound on top: a writer may lower a tier and may never raise one above its own ceiling.

`client.connection.permissions.can_resolve` tells you the connection holds the capability. It cannot tell you a *particular* contest will be allowed, because the tier comparison is per-cell and the connection flag cannot express it. Treat a refusal as routine rather than as a misconfiguration. An unknown statement id reads as not found rather than forbidden — a space boundary should not confirm that a row exists elsewhere.

### Provider keys

Under bring-your-own-key a deployment holds no provider credential of its own, and there are **two keys, not one**. Extraction bills to the LLM credential; every write Brain accepts and every semantic read it serves costs an embedding call, which bills to the embedding credential. Having registered one does not cover the other.

```python
import os
from brain_db_sdk import new_id
from brain_db_sdk.wire.types import LlmCredentialPutRequest, LlmCredentialVerifyRequest

client.put_llm_credential(
    LlmCredentialPutRequest(
        kind="openai",  # wire dialect: "openai" or "anthropic"
        provider="acme-prod",  # your own label, shown back to you
        base_url="https://acme-eu.openai.azure.example/openai/v1",  # no default host
        model="gpt-6-luna",
        api_key=os.environ["ACME_PROVIDER_KEY"],
        request_id=new_id(),
    )
)
print(client.verify_llm_credential(LlmCredentialVerifyRequest(request_id=new_id())).outcome)
```

The LLM credential determines the endpoint and model Brain uses for provider requests. Supply the host for your provider, Azure deployment, or VPC proxy. The embedding credential names **only** a `provider`, an entry in the operator's registry, and that entry fixes the endpoint, the model, the width and the vector space. Registration is refused unless the measured vector space matches the one this shard's index is bound to, including when it could not be measured at all: a shard's indexes hold vectors from exactly one model and are read by every co-tenant, so a foreign space would cost all of them a rebuild. `EmbedCredentialPutResponse.probe` is always `ok` — registration measures the provider's vector space with the key, so a provider that could not be reached measures nothing and the request is refused before a response exists — and `get_embed_credential().credential.inherited` distinguishes an owned credential from one resolved off the namespace base — which is what you need before deciding whether revoking it affects other spaces.

The SDK raises `InsecureTransport` before sending either put unless the connection uses TLS (including mTLS) or the connected peer is loopback. Neither key is ever returned: a get answers with a fingerprint, which for the LLM credential is the last four characters verbatim and so is real key material, not an opaque id. Until an LLM credential is registered, `encode` is refused with `LlmCredentialMissing` — so register and `verify_llm_credential` at startup. To change only the model, send the installed `kind`, `provider` and `base_url` with `api_key=None`: the stored key, fingerprint and creation time are kept, and a keyless request that would register a credential or change any of those three raises `LlmCredentialBaseUrlKeyRequired`. Verification returns an outcome (`ok`, `unauthorized`, `not_found`, `unreachable`, `refused_by_policy`, `tls_error`, `timeout` or `rate_limited`) rather than raising, and raises `LlmCredentialMissing` when nothing is registered; a key the provider rejects is a *successful* verification reporting a bad key, and the alternative first signal is thin recall several derivation stages later, where nobody is looking.

Both of these families are on `BrainClient` and `AsyncBrainClient` alike, taking the same `brain_db_sdk.wire.types` request objects, where `new_id` mints the `request_id`. Neither is on `BrainHttpClient` in full — see [HTTP](#http).

## Which tier to use

Three clients ship here. Pick one per program, not per call.

| Tier | Use it when |
|---|---|
| `BrainClient` | ordinary synchronous code, a direct socket to Brain |
| `aio.AsyncBrainClient` | you already run an event loop — FastAPI, asyncio workers |
| `BrainHttpClient` | Brain is behind an HTTP edge (Arc cloud gateway, or self-hosted `brain-edge`) |

The first two speak Brain's **BRNF wire protocol** straight to a socket, with no dependency on Brain's internal code, and are the only ones with transactions, frame-level stream control and mTLS.

### asyncio

`AsyncBrainClient` is the asyncio twin of `BrainClient`: the same verbs with the same signatures, every one a coroutine, over the same multiplexed connection. A request in flight suspends its task instead of blocking a thread, so one connection carries thousands of concurrent requests on a single OS thread. No new dependency — just the standard library.

```python
import asyncio
from brain_db_sdk import Auth, EncodeBuilder, RecallBuilder
from brain_db_sdk.aio import AsyncBrainClient
from brain_db_sdk.wire.types import SourceContext, SpaceCreateRequest


async def main() -> None:
    async with await AsyncBrainClient.connect(
        "127.0.0.1", 9090, Auth.token(b"brain_...")
    ) as client:
        await client.create_space(SpaceCreateRequest())
        source = SourceContext(creator="Ada")
        await asyncio.gather(
            client.encode(EncodeBuilder("I work at Arc Labs").source(source).build()),
            client.encode(EncodeBuilder("Arc Labs builds Brain").build()),
            client.encode(EncodeBuilder("Brain is a memory database").build()),
        )
        answer = (await client.recall(RecallBuilder("where does Ada work?").build())).value
        for memory in answer.memories:
            print(memory.text, memory.ingested_at, memory.created_at)


asyncio.run(main())
```

`AsyncPool`, `AsyncSubscription` (drained with `async for`) and an awaiting `with_retry` come with it. Everything below the transport is shared rather than duplicated — the frame codec, payload types, builders, error taxonomy, retry curve and the `Auth` / `ClientConfig` / `ConnectionInfo` types are the same objects both tiers use. `tests/aio_parity` compares the two surfaces by reflection and fails the build if a verb, a signature or a default ever drifts.

Two things that will bite otherwise:

- **Don't mix tiers.** The sync client blocks the event loop from inside a coroutine; wrapping the async one in `asyncio.run` from sync code opens and tears down a loop per call, and raises outright if a loop is already running (FastAPI, Jupyter).
- **A connection belongs to the loop it was opened on.** That binding is checked on every call rather than left to chance, because a connection driven from a second loop does not raise — it waits forever on a future nothing will complete.

Native sync and asyncio requests retry engine overload (0x0091), and HTTP requests retry 503 with engine code `overloaded` and 429 with `Retry-After` or code `rate_limited`. Each write attempt sends the same idempotency key. The client uses the server hint or exponential backoff with up to 20% additional jitter. The defaults are five total attempts and ten seconds of cumulative backoff, configurable via `ClientConfig.retry` or the HTTP client's `retry` option. Exhaustion returns the last refusal.

### HTTP

Same verb names, field names and error shape as the Rust and TypeScript SDKs; the canonical contract is [`contract/http-routes.json`](https://github.com/arc-labs-ai/brain-sdk/blob/main/contract/http-routes.json). Pure `urllib`, no third-party dependency.

```python
from brain_db_sdk import BrainHttpClient
from brain_db_sdk.http.types import (
    AudienceMember,
    CreatedAt,
    InstantTimePoint,
    Source,
    SourceContext,
    TimePrecision,
)

# Reads BRAIN_URL and transfers its credential and HTTP endpoint.
brain = BrainHttpClient.from_env()
stored = brain.encode(
    text="The pump stopped yesterday.",
    source_context=SourceContext(
        created_at=CreatedAt(
            InstantTimePoint(1668125160000000000), TimePrecision.MINUTE, {"offset": 0}
        ),
        creator="Ari",
        audience=(AudienceMember(agent="Sam", primary=True),),
        source=Source(id="log-42", title="Shift log", part_of="site-log"),
        lang="en",
        region="US",
        source_kind="log",
        creator_kind="person",
        participants=("Ari", "Sam"),
    ),
    wait="derived",
)
answer = brain.recall(query="what happened to the pump?", max_results=3)
if answer.premise is not None:  # supported, contradicted or no_evidence
    print(answer.premise.state, answer.premise.asked, answer.premise.found)
for memory in answer.memories:
    print(memory.ingested_at, memory.created_at)
    if memory.assertion is not None:
        print(memory.assertion.id, memory.assertion.time)
who = brain.whoami()  # namespace + space_id + permissions
```

It covers the typed-graph verbs, an SSE `subscribe()` feed, its own `HttpRetryPolicy`, and the LLM credential surface — `put_llm_credential()` / `get_llm_credential()` / `delete_llm_credential()` / `verify_llm_credential()`, and `space_state(space)` for a space's current counts and stored bytes. For `put_llm_credential()`, which takes a provider key, the SDK raises `brain_db_sdk.http.InsecureTransport` before sending unless the base URL uses HTTPS or has a loopback host.

Three things the HTTP tier does not reach, and the choice of tier is where you meet them:

- **No claim-currency verbs.** `resolve_statement_conflict`, `void_statement` and `retier_statement` are wire-only. `retract_statement` is available over HTTP; closing a contest is not.
- **No embedding credential.** There is no `put_embed_credential` here, so a tenant whose embedding key is unset cannot set it over HTTP.
- **A narrower LLM credential.** `put_llm_credential(provider, api_key, model=None)` takes no `base_url` and no `kind`: the edge picks the endpoint. A tenant pointing at their own Azure deployment or VPC proxy needs the wire tier.

#### Spaces and subjects

A key has one scope. A **space key** is bound to one space: it may name nothing or its own space, and naming another is `403 scope.space_forbidden`. A **namespace key** addresses any space in its namespace and must name one on every memory request (`400 scope.space_required` otherwise). With the `space:create` capability, naming an unknown slug creates that space on first use; without it the answer is `404 space.not_found`, and past the plan's space limit `403 space.limit_reached`.

```python
from brain_db_sdk.http import BrainHttpClient

# Client-wide: every request names this space and acts for this user.
brain = BrainHttpClient(api_key, space="work-notes", subject="user-42")
# Per request: a scoped copy; `brain` is unchanged.
hits = brain.with_space("journal").recall("q")
```

`space=` / `with_space` send `X-Brain-Space`: a space UUID or a slug (lowercase `a-z0-9`, `-`, `.`, `_`, 1–63 characters, starting with a letter or digit); anything else raises `BrainHttpError` with `status` 0 and `code` `"config"` before sending. `subject=` / `with_subject` send `X-Brain-Subject`, one stable id per end user, so extraction attributes memories to one person. The provider-credential calls belong to the namespace and never send `X-Brain-Space`, even from a scoped client. Each refusal has a predicate in `brain_db_sdk.http`: `is_space_required`, `is_space_invalid`, `is_space_forbidden`, `is_space_not_found`, `is_space_limit_reached` and `is_space_not_applicable` (`400 scope.space_not_applicable`: a space header on a namespace-level route).

Every request sends `X-Brain-Client: brain-sdk-python/<version>`.

`BrainHttpClient` is synchronous (`urllib`): a call cannot be cancelled once sent, and `timeout=` (default 30s) bounds each attempt. It has no counterpart to the TypeScript client's per-call `signal`.

The sync and async tiers are at full parity with each other — same verbs, same signatures, enforced by `tests/aio_parity`. The HTTP tier is deliberately a subset, not a third copy.

## Concurrency

`BrainClient` is built on a `MuxConnection`: a background reader thread demultiplexes responses by `stream_id`, so **every verb is concurrency-safe** and many requests run in flight at once over one connection from multiple threads.

`Pool` opens a fixed set of connections and hands them out round-robin; `Pool.get_healthy()` checks the member it is about to hand out and dials a replacement in place if its socket has died.

## Layout

```
src/brain_db_sdk/
  wire/        frame + CBOR codec, opcodes, typed payloads (corpus-verified)
  errors.py    client error taxonomy (BrainError + subclasses)
  transport.py sync read/write of whole frames over a socket
  mux.py       handshake + MuxConnection (reader thread, demux by stream_id)
               + Subscription
  client.py    high-level BrainClient: connect, handshake, the whole verb surface
  verbs.py     ergonomic EncodeBuilder / RecallBuilder / ForgetBuilder
  memory_id.py memory_id_bytes / memory_id_from_bytes: ids in evidence form
  retry.py     RetryPolicy + with_retry (exponential backoff, server retry_after)
  pool.py      Pool: fixed-size round-robin connections, get_healthy()
  url.py       BrainUrl: the brain:// and brain+https:// configuration form
  aio/         the asyncio tier: AsyncBrainClient, AsyncPool, async transport+mux
  http/        the hosted-edge tier: BrainHttpClient, contract types, SSE feed
```

## Tests

```bash
python3 -m venv .venv && .venv/bin/pip install -e '.[dev]'
PYTHONPATH=src .venv/bin/python -m pytest tests/ -q
```

Install the `dev` extra, not individual packages: `pyproject.toml` sets `asyncio_mode = "auto"`, so without `pytest-asyncio` the ~265 `tests/aio_*` tests **fail** rather than skip. The extra also brings `ruff` and `pyright`.

The wire codec is checked byte-for-byte against the shared conformance corpus: all 181 `.bin`/`.json` cases decode and re-encode to identical bytes, so this SDK and Brain cannot drift on the wire. CRC32C is pure Python.

Integration suites run against a real server when `BRAIN_SDK_IT_DATA` is set and skip otherwise. Set `BRAIN_SDK_IT_REQUIRED=1` wherever a server is meant to be reachable, so a misconfigured one fails instead of reading as green.

Live HTTP edge smoke tests cover identity, capabilities, and an encode/recall/list/forget lifecycle across all three SDKs. From the repo root:

```bash
BRAIN_SDK_IT_HTTP=https://edge.example BRAIN_SDK_IT_HTTP_KEY=brain_… scripts/edge-it.sh
```

The package exports its own release version as `brain_db_sdk.__version__`, read from the installed distribution metadata so it cannot disagree with `pyproject.toml`.

The wire protocol is specified in [`brain-db`'s `spec/04_wire_protocol/`](https://github.com/arc-labs-ai/brain-db/tree/main/spec/04_wire_protocol).

License: Apache-2.0.
