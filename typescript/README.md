# @brain-db/sdk

The TypeScript client for the [Brain](https://github.com/arc-labs-ai/brain-db) memory database.

Brain stores what your application learns and hands it back when something is relevant. This package is how a TypeScript program talks to it: write memories, recall them by meaning, and read and shape the typed graph Brain builds out of them.

```bash
npm install @brain-db/sdk
```

**ESM only.** `package.json` sets `"type": "module"`, and its `exports` map declares an `import` condition and no `require` one for both `.` and `./http` — so `require()` of either entry fails with `ERR_PACKAGE_PATH_NOT_EXPORTED`. Use `import`, or `await import()` from CommonJS. `engines` asks for **Node >= 20**, and CI runs the suite on 20, 22 and 24. A `Subscription` is disposable; `await using` it parses natively from Node 24, and on 20 and 22 it needs TypeScript or esbuild to downlevel it, or the explicit disposal call shown under the change feed.

## Quickstart

```typescript
import { BrainClient, EncodeBuilder, ForgetBuilder, RecallBuilder, WaitMode } from "@brain-db/sdk";

// Auth is mandatory — there is no anonymous mode.
const client = await BrainClient.connect("127.0.0.1", 9090, {
  auth: { kind: "token", token: new TextEncoder().encode("brain_...") },
});

// Create the space first: every read and write in a space that was never
// created is refused. Idempotent — `created` is false when it already existed.
await client.createSpace({ metadata: null });

const { value: stored } = await client.encode(
  new EncodeBuilder("The pump stopped.").wait(WaitMode.Derived).build(),
);

const { value: answer } = await client.recall(
  new RecallBuilder("what happened to the pump?").maxResults(5).build(),
);
for (const memory of answer.memories) {
  console.log(memory.text, memory.ingestedAt, memory.createdAt);
  if (memory.promotedAssertion) {
    console.log(memory.promotedAssertion.time);
  }
}

await client.forget(new ForgetBuilder(stored.memoryId).build());
await client.close();
```

That recall declared no shape, so it came back as `Passages` and its memories
*are* the answer. Declare one and the answer moves to `answer.claims` instead —
see below.

The native client uses `bigint` for memory IDs, including `stored.memoryId`.
Attach native provenance with `EncodeBuilder.source(context)`. `createdAt`
carries the source clock when known. Brain assigns `ingestedAt` in Unix
nanoseconds. A promoted native hit or exchange member carries the selected
assertion's qualified ID and optional `promotedAssertion.time`.

## What a recall answers

A recall comes back on two channels, and the difference between them is the
answer model. **`claims` is the answer** — the value Brain's cell index
returned — **and `memories` is the evidence for it.** A `Passages` answer holds
no claim and its memories are the answer; a `Singular` answer is one claim plus
however many memories support it.

`answer.shape` says which of those you got. A shape comes from what the caller
declared plus what the cell holds, and from nothing else: `maxResults` bounds
candidate generation and never appears in a response, so a thin candidate set
changes an answer's evidence, never its shape.

| `AnswerShapeWire` | `claims` holds |
|---|---|
| `Singular` | the cell's one current claim |
| `Set` | one page of the cell's complete current set |
| `Contested` | every contesting claim, each carrying `ClaimStateWire.Contested` |
| `Scalar` | nothing — the answer is a number over the stated filter set |
| `Empty` | nothing, explicitly: the index was read and no current claim is in force |
| `Passages` | nothing — the memories are the answer |

Ask for a shape with `.want()` and name the `(subject, predicate)` cell it is
about with `.cell()`. `Singular` and `Set` resolve over a cell, so asking for
one without a cell is refused rather than quietly downgraded to `Passages`.
`.cell()` is the truth-side address and is a different knob from `.subject()`,
which only seeds a rank lane; both halves of the cell or neither, because a
pair missing either half addresses nothing — `cellAddressesACell(cell)` is the
check on a `ResolvedCell` you assembled yourself. Declare neither and the
answer is
`Passages`, reported as `ShapeDispositionWire.NotDeclared` — choosing a shape
from the cue is an inference the engine is not allowed to make.

```typescript
import {
  AnswerShapeWire,
  RecallBuilder,
  WantWire,
  contestingClaims,
  newId,
} from "@brain-db/sdk";

const resolved = await client.resolveEntity({
  candidateName: "Ada Lovelace",
  resolutionContext: "",
  entityTypeHint: 0,
  allowCreate: false,
  requestId: newId(),
});

const answer = await client.recall(
  new RecallBuilder("where does she work?")
    .want(WantWire.Singular)
    .cell(resolved.resolvedEntity, "acme:employer")
    .build(),
);

switch (answer.shape) {
  case AnswerShapeWire.Singular:
    console.log(answer.claims[0]?.objectLabel);
    break;
  case AnswerShapeWire.Contested:
    // Brain never picks a winner; close it with resolveStatementConflict.
    for (const claim of contestingClaims(answer)) {
      console.log(claim.objectLabel, "tier", claim.tier);
    }
    break;
  case AnswerShapeWire.Empty:
    console.log("nothing current answers that");
    break;
  default:
    for (const memory of answer.memories) console.log(memory.text);
}
```

A `want` is honoured, refused, or displaced — never approximated. A refusal is
an error response; a displacement arrives as a normal answer with
`shapeDisposition === ShapeDispositionWire.Displaced` and `shape` naming the
state that displaced it. Asking `Singular` of a cell whose claims disagree
answers `Contested`, because picking one would be rank deciding truth.

**`Empty` is an explicit "nothing I hold answers this"** — read from the cell
index, so never a retrieval shortfall, never an error, and never a nearest
match returned out of politeness. `isExplicitlyEmpty(answer)` separates it from
a `Passages` answer that merely came back with no memories; the two are
different answers, and a top-k response structurally cannot tell them apart.
Which kind of nothing is on the frame:

| `EmptyReasonWire` | |
|---|---|
| `NoCell` | the index holds nothing at this `(subject, predicate)` |
| `NoCurrentClaim` | the cell exists and nothing in it is current — `emptiedByState` names the state that emptied it |
| `NotInForce` | a current claim exists but is outside the read's world time: a lapsed lease, a future plan |

`recall()` drains the stream into a `RecallAnswer`: `shape`, `claims`,
`memories`, `eventResult`, the read's `settledThroughLsn` and
`acceptedWriteLsn`, `premise`, and `degraded`. `degraded` is `null` when the
recall ran whole; `RecallDegradedWire.SemanticUnavailable` means the cue was
not embedded and the answer comes from term, entity and structured matches
only. `recallAnswerFromFrames(frames)` is the same drain over frames you
already hold. **Use `recallFrames()`** when you need `emptyReason`,
`emptiedByState`, the echoed `cell`, `evidenceComplete`, or the
`claimsNextCursor` that pages a `Set` back in through `.claimsCursor()`. Those
fields are decided by a cell-index lookup before retrieval runs, so every frame
of one recall carries them identically and the last frame's are all of them.

`evidenceComplete === false` means *this is true and I could not show you why*:
the required read did not finish, the checked answer was stopped (visible in
`checkedAnswer`), or a gap names missing evidence — a filter, `exclude`, the
token budget, the diversity penalty or a declining lane dropped a memory the
answer's claims cite, or a set the answer lists is not whole. A traced recall lists each gap in
`trace.resolution.gaps`; a gap always makes `evidenceComplete` false, but it can
be false with no gap. It never moves the shape.

Each `ClaimView` carries a `tier` — `0` Reported, `1` Observed, `2` Asserted,
`3` Curated — and a `confidence` that is reported and decides nothing. Tier is
the gate on every operation that moves a claim's currency; confidence is not a
rung on that ladder, because letting it arbitrate would mean the party that
writes most often wins.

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

```typescript
import { brainUrlFromEnv, parseBrainUrl } from "@brain-db/sdk";

const url = parseBrainUrl("brain://brain_REPLACE_WITH_YOUR_KEY@host:18080/acme");
const fromEnv = brainUrlFromEnv(); // reads BRAIN_URL
const { host, port, config } = url.toParts();
const client = await BrainClient.connect(host, port, config);
```

For an HTTP URL, build the client with `brainHttpClientFromUrl(url)` (or
`brainHttpClientFromEnv()` for `BRAIN_URL`). These live beside the parser
rather than on `BrainHttpClient`, because the HTTP tier must stay loadable
where `node:` is not:

```ts
import { brainHttpClientFromEnv } from "@brain-db/sdk";

const brain = brainHttpClientFromEnv();
```

Both constructors are on the package root rather than on `./http`, because they
share the parser with the wire client. A build that cannot load `node:` reaches
the HTTP client the other way — `new BrainHttpClient({ apiKey, baseUrl })` from
`@brain-db/sdk/http`.

A space never appears in a URL, and writing to a space does not create it:
`createSpace` (SPACE_CREATE) does, creating its namespace too when that is new.
Until it has run, every read and write in the space is refused with
`InvalidArgument` (`0x0040`) and the message `space not found: this space was
never created; create it with SPACE_CREATE first` — `isSpaceNotFound(err)` is
the check. Spaces are named per request. The URL path can assert only the
namespace; it cannot grant access or select a space.

The existing programmatic constructors still work and are the right choice for
tests and embedded use. Use `BrainClient.connect` with a `ClientConfig` when
the application already has its host, port, and credential; use the URL parser
for configuration.

## What you can do

Every verb that streams has a `*Frames()` sibling handing back raw frames instead of the drained projection.

| | Verbs |
|---|---|
| **Memories** | `encode` · `recall` · `forget` · `link` / `unlink` · `encodeVectorDirect`† |
| **Ask** | `plan` · `reason` · `queryExplain` / `queryTrace`† |
| **Entities** | `createEntity` (a same-name entity returns its existing id, never a conflict; needs no subject; up to 8 `aliases`, each non-blank and at most 256 bytes) · `getEntity` · `resolveEntity` (`allowCreate`†) · `listEntities` · `updateEntity` · `renameEntity` · `mergeEntities` / `unmergeEntity` · `tombstoneEntity` |
| **Statements** | `createStatement` · `getStatement` · `listStatements` · `statementHistory` · `supersedeStatement` · `retractStatement` · `tombstoneStatement` |
| **Claim currency** | `resolveStatementConflict` · `voidStatement` · `retierStatement` — each needs the `RESOLVE` capability *and* a trust tier at least the highest in the contest; `retierStatement` adds a second bound, that the target tier may not exceed the acting identity's own |
| **Relations** | `createRelation` (1–8 evidence memories; properties†) · `getRelation` · `listRelationsFrom` / `listRelationsTo` · `traverseRelations` · `supersedeRelation` (properties†) · `tombstoneRelation` |
| **Schema** | `uploadSchema` · `getSchema` · `listSchemas` · `validateSchema` · `replaceSchema` · `dropSchema` · `materializeProcedural` |
| **Transactions** | `txnBegin` · `txnCommit` · `txnAbort` |
| **Change feed** | `subscribe` → an async-iterable `Subscription` · `cancelStream` |
| **Inspect** | `memoryList` · `memoryInspect` · `memoryInspectAll` · `graphFetch` · `capabilities` · `entityTypeList` · `extractorList` · `ping` |
| **Spaces & sessions** | `createSpace` / `listSpaces` / `deleteSpace` · `createSession` / `listSessions` / `deleteSession` |
| **Provider keys** | `putLlmCredential` / `getLlmCredential` / `deleteLlmCredential` / `verifyLlmCredential` · `putEmbedCredential` / `getEmbedCredential` / `deleteEmbedCredential` — two separate keys: extraction bills to the first, every write and every semantic read to the second |

† Refused on a created space with wire code `ExactSpaceUnsupported` (`0x004E`).
On HTTP, the refusal uses status 400 and `engine_code: exact_space_unsupported`.
Use `isUnsupportedOnExactSpace(err)` from the corresponding client tier to
recognize the refusal. Retrying gives the same answer. A space's entities are
created by extraction, `createEntity` and `createRelation`, never by
`resolveEntity`; entity, relation and statement edits commit in the space.
`createRelation` and `supersedeRelation` refuse a non-empty `propertiesBlob` there, and `createRelation`'s
`evidence` must name 1 to 8 active memories in the caller's space — each id the
16-byte big-endian form of the `memoryId` `encode` returned. Memory listing and
the statement, entity, graph and relation reads answer from the caller's space
only.

`memoryIdBytes(id)` turns a `memoryId` from an `encode`, `memoryList` or
`recall` result into that evidence form; `memoryIdFromBytes(bytes)` is the
inverse. Each throws a `RangeError` for an id outside the u128 range or a
byte array that is not 16 long, and a `TypeError` for an argument of the
wrong type.

```typescript
import { memoryIdBytes } from "@brain-db/sdk";

const { value: stored } = await client.encode(new EncodeBuilder("Ada worked with Babbage").build());
const { value: created } = await client.createRelation({
  relationType: "org:collaborated_with",
  fromEntity: ada,
  toEntity: babbage,
  propertiesBlob: new Uint8Array(0),
  evidence: { kind: "Inline", ids: [memoryIdBytes(stored.memoryId)] },
  extractorId: 0,
  confidence: 0.8,
  validFromUnixNanos: 0n,
  validToUnixNanos: (1n << 64n) - 1n,
  sessionId: 0n,
});
const { value: { relation } } = await client.getRelation({
  relationId: created.relationId,
  followSupersession: false,
});
console.log(relation.polarity, relation.modality);
```

Relation and relation-bearing graph reads carry both qualifications. Default
graph traversal follows affirmed actual or habitual relations.

Both credential writes carry a plaintext provider key, so both are refused on a
connection the server does not judge confidential — TLS, mTLS, or loopback. And
until an LLM credential is registered, `encode` is refused outright with
`LlmCredentialMissing`; `isLlmCredentialMissing(err)` is the check for it.
`verifyLlmCredential` is refused the same way when nothing is registered, and
otherwise resolves with an outcome: `ok`, `unauthorized`, `not_found`,
`unreachable`, `refused_by_policy`, `tls_error`, `timeout` or `rate_limited`.
To change only the model, send the installed `kind`, `provider` and `baseUrl`
without `apiKey`; a keyless request that would register a credential or change
any of those three is refused, and `isLlmCredentialBaseUrlKeyRequired(err)` is
the check for it.

`encode`, `recall` and `forget` have ergonomic builders — `EncodeBuilder`,
`RecallBuilder`, `ForgetBuilder`, the only three. Every other verb takes a wire
struct from `@brain-db/sdk`'s wire types.

For delegated encode, call `new EncodeBuilder(text).actAs(namespace, space, subject)`
with a non-empty subject. Subjectless recall delegation uses
`new RecallBuilder(query).actAs(namespace, space)`.

## Concurrency

One connection, many requests. `MuxConnection` owns the socket and runs a single `data` pump that demultiplexes responses by `streamId`, so **every verb is concurrency-safe** and requests run in flight at once over one shared connection.

`Pool` opens a fixed set of connections and hands them out round-robin; `Pool.getHealthy()` replaces a member whose socket has died before handing it out, and concurrent callers landing on the same dead slot share one reconnect. A verb call on an already-dropped connection is not transparently retried — open a fresh one.

Native requests retry engine overload (0x0091), and HTTP requests retry 503 with engine code `overloaded` and 429 with `Retry-After` or code `rate_limited`. Each write attempt sends the same idempotency key. The client uses the server hint or exponential backoff with up to 20% additional jitter and returns the last refusal when the retry budget runs out. The `retry` client option controls `maxAttempts` and `maxTotalWaitMs`, which default to five total attempts and 10,000ms of cumulative backoff. Use `withRetry` for other native transient failures.

## Disposable subscriptions

A `Subscription` owns an entry in its connection's route table and keeps the server pushing until it is torn down. It implements both disposal protocols, so a scope can own one:

```typescript
import { deriveSpaceId } from "@brain-db/sdk";

// The server refuses an unfiltered feed: a shard is multi-tenant, so a
// subscription names the caller's own space and nothing else.
await using feed = (await client.subscribe({
  filter: {
    sessionFilter: null,
    kinds: null,
    similarTo: null,
    spaces: [deriveSpaceId("acme", "default")],
    memoryIds: null,
  },
  includeHistory: false,
  fromCursor: null,
  maxInflight: 64,
})).value;

for await (const event of feed) {
  console.log(event.eventType, event.memoryId, event.lsn);
}
```

Leaving the scope sends UNSUBSCRIBE and then drops the route. `using feed = …` without the `await` is the synchronous half: it drops the route, but nothing tells the server to stop pushing, so prefer `await using` wherever the caller can await.

`await using` is syntax, not a library feature, and **Node 24 is the first release that parses it** — on 20 and 22, hand-written JavaScript that uses it is a `SyntaxError` raised when the module loads, before a line of it runs. TypeScript and esbuild downlevel it for those releases.

Where the syntax is unavailable anyway — an older compile target, or a toolchain that will not emit it — the disposal method is a plain call:

```javascript
const feed = await client.subscribe(/* … */);
try {
  for await (const event of feed) {
    console.log(event.eventType, event.memoryId, event.lsn);
  }
} finally {
  await feed[Symbol.asyncDispose]();
}
```

`await feed.unsubscribe()` is the explicit form of that same round trip, and `feed.close()` drops the route without one.

## Two transports

The client above speaks Brain's **BRNF wire protocol** straight to a socket, with no dependency on Brain's internal code. That is the one to use when you can open a TCP connection, and the only one with streaming, transactions and typed-graph management.

When Brain sits behind an HTTP edge — the Arc cloud gateway, or a self-hosted `brain-edge` — use `BrainHttpClient`. Same verb names, field names and error shape as the Rust and Python SDKs; the canonical contract is [`contract/http-routes.json`](https://github.com/arc-labs-ai/brain-sdk/blob/main/contract/http-routes.json). No third-party dependency — native `fetch`.

```typescript
import { brainHttpClientFromEnv } from "@brain-db/sdk";

// Reads BRAIN_URL, including its credential and edge endpoint.
const brain = brainHttpClientFromEnv();
const stored = await brain.encode({
  text: "The pump stopped yesterday.",
  wait: "derived",
  sourceContext: {
    createdAt: {
      value: { instant: 1668125160000000000n },
      precision: "minute",
      zone: { offset: 0 },
    },
    creator: "Ari",
    audience: [{ agent: "Sam", primary: true }],
    source: { id: "log-42", title: "Shift log", partOf: "site-log" },
    lang: "en",
    region: "US",
    sourceKind: "log",
    creatorKind: "person",
    participants: ["Ari", "Sam"],
  },
});
const answer = await brain.recall({ query: "what happened to the pump?", maxResults: 3 });
if (answer.premise) {
  // "supported", "contradicted" or "no_evidence", with the entity ids checked.
  console.log(answer.premise.state, answer.premise.asked, answer.premise.found);
}
for (const memory of answer.memories) {
  console.log(memory.ingestedAt, memory.createdAt);
  if (memory.assertion) {
    console.log(memory.assertion.id, memory.assertion.time);
  }
}
const inspected = await brain.memoryInspect(stored.memoryId, { trace: true });
if (inspected.assertionInspect) {
  for (const row of inspected.assertionInspect.assertions.rows) {
    console.log(row.text, row.span, row.fallback);
    if (row.predicate) {
      console.log(row.predicate.baseForm, row.predicate.definition);
    }
  }
}
```

HTTP memory IDs such as `stored.memoryId` are strings. Pass them directly to
HTTP reads that take a memory ID.

Traced HTTP inspect returns a page of assertions and one page for each
completed receipt collection. To resume an HTTP collection, pass its `next`
token under the matching key in `cursors`. On a native `BrainClient`, call
`memoryInspectAll({ memoryId }, "assertions")` for every assertion row or
choose a receipt collection such as `"compose_outcomes"`. Each row's `span`
cites a half-open UTF-8 byte range in the memory text. A declared predicate
resolves to an active schema ID. An open predicate keeps its base form,
definition and structural slots. An unstructured row has no predicate and
keeps cited content, references when present and optional source creation time.

Field names are **camelCase in and out** — `maxResults`, not `max_results`. The client snake_cases bodies and query strings at the seam, because that is what the edge deserializes. A snake_case key passed in is an excess property that never reaches the wire, so the server silently applies its default instead.

### Spaces and subjects

A key has one scope. A **space key** is bound to one space: it may name nothing or its own space, and naming another is `403 scope.space_forbidden`. A **namespace key** addresses any space in its namespace and must name one on every memory request (`400 scope.space_required` otherwise). With the `space:create` capability, naming an unknown slug creates that space on first use; without it the answer is `404 space.not_found`, and past the plan's space limit `403 space.limit_reached`.

```typescript
import { BrainHttpClient } from "@brain-db/sdk/http";

// Client-wide: every request names this space and acts for this user.
const brain = new BrainHttpClient({ apiKey, space: "work-notes", subject: "user-42" });
// Per request: a scoped copy; `brain` is unchanged.
const hits = await brain.withSpace("journal").recall({ query: "q" });
```

`space` / `withSpace` send `X-Brain-Space`: a space UUID or a slug (lowercase `a-z0-9`, `-`, `.`, `_`, 1–63 characters, starting with a letter or digit); anything else throws before sending with `status: 0`, `code: "config"`. `subject` / `withSubject` send `X-Brain-Subject`, one stable id per end user, so extraction attributes memories to one person. The provider-credential calls belong to the namespace and never send `X-Brain-Space`, even from a scoped client. Each refusal has a predicate in `@brain-db/sdk/http` (prefixed `isHttp…` at the package root): `isSpaceRequired`, `isSpaceInvalid`, `isSpaceForbidden`, `isSpaceNotFound`, `isSpaceLimitReached` and `isSpaceNotApplicable` (`400 scope.space_not_applicable`: a space header on a namespace-level route).

Every request sends `X-Brain-Client: brain-sdk-ts/<version>`. A product built on the SDK names itself with `client` instead, in the same format (`<client>/<version>[ <host-app>]`, 1–64 printable ASCII); `userAgent` is sent separately as `User-Agent`.

### Cancelling a request

Every ordinary request takes a last `{ signal }` argument. The signal ends the attempt in flight, any retry and the wait before one; the client's `timeoutMs` still bounds each attempt. A request ended this way throws `BrainHttpError` with `status: 0` and `code: "aborted"` (its `cause` is the signal's reason) and is never retried. One signal can share a deadline across several calls:

```typescript
const deadline = AbortSignal.timeout(2_000);
const hits = await brain.recall({ query: "q", maxResults: 5 }, { signal: deadline });
await brain.forget({ memoryId: hits.memories[0].memoryId, hard: false }, { signal: deadline });
```

### Import from `@brain-db/sdk/http` on a runtime without `node:`

The package root re-exports both tiers, and the wire tier imports `node:net` and `node:crypto`. That is fine in Node and fatal anywhere else: a Workers, Deno, Bun or Next.js Edge build that imports `BrainHttpClient` **from the root** fails on a module its own code never mentions —

```text
Failed to load external module node:crypto:
TypeError: Native module not found: node:crypto
```

The `./http` subpath is the whole HTTP tier and nothing else. Its import closure touches no Node builtin, at runtime or in a type position, so it loads wherever `fetch` does. `test/http-standalone` asserts that and fails the build if an import ever puts it back.

Both entries export the same `BrainHttpClient`, so on Node the choice is only about how much you pull in. In a mixed codebase, import the wire client from the root and the HTTP client from `./http`.

## Layout

```
src/
  wire/         frame + CBOR codec, opcodes, typed payloads (corpus-verified)
  errors.ts     client error taxonomy (BrainError + subclasses)
  describe.ts   rendering a thrown value; shared by both tiers, so node-free
  transport.ts  FrameChannel: whole-frame reads + write over a socket
  connection.ts the HandshakeOutcome shape, named by both mux and client
  mux.ts        MuxConnection: socket + data pump, handshake, per-streamId routing
  client.ts     high-level BrainClient: connect, handshake, connection grant, verbs
  verbs.ts      Encode/Recall/Forget request builders
  url.ts        brain:// parser, BRAIN_URL, and the HTTP-client constructors
  retry.ts      RetryPolicy + withRetry (exponential backoff, full jitter)
  pool.ts       fixed-size round-robin Pool, plus reconnecting getHealthy()
  http/         the HTTP tier: BrainHttpClient, contract types, SSE
```

`MuxConnection` owns its socket and frames the byte stream itself; the standalone `FrameChannel` in `transport.ts` is the same job factored out for the test harnesses, and is not on the client's path.

## Tests

```bash
npm install
npm test          # vitest: corpus byte-exactness, handshake, verbs, mux, pool,
                  #   retry, entry surface, HTTP tier
npm run typecheck # tsc --noEmit (src + tests)
npm run lint      # biome check .
npm run build     # tsc -> dist/
```

The wire codec is checked byte-for-byte against the shared conformance corpus: all 181 `.bin`/`.json` cases decode and re-encode to identical bytes, so this SDK and Brain cannot drift on the wire. CRC32C is implemented in software; the one runtime dependency is `cborg`.

Integration suites run against a real server when `BRAIN_SDK_IT_DATA` is set and skip otherwise. Set `BRAIN_SDK_IT_REQUIRED=1` wherever a server is meant to be reachable, so a misconfigured one fails instead of reading as green.

Live HTTP edge smoke tests cover identity, capabilities, and an encode/recall/list/forget lifecycle across all three SDKs. From the repo root:

```bash
BRAIN_SDK_IT_HTTP=https://edge.example BRAIN_SDK_IT_HTTP_KEY=brain_… scripts/edge-it.sh
```

The package exports its own release version as `SDK_VERSION`; `test/version` holds it in lockstep with `package.json`. The wire protocol is specified in [`brain-db`'s `spec/04_wire_protocol/`](https://github.com/arc-labs-ai/brain-db/tree/main/spec/04_wire_protocol).

License: Apache-2.0.
