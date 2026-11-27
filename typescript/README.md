# @brain-db/sdk

The TypeScript client for the [Brain](https://github.com/arc-labs-ai/brain-db) memory database.

Brain stores what your application learns and hands it back when something is relevant. This package is how a TypeScript program talks to it: write memories, recall them by meaning, and read and shape the typed graph Brain builds out of them.

```bash
npm install @brain-db/sdk
```

**ESM only.** `package.json` sets `"type": "module"`, and its `exports` map declares an `import` condition and no `require` one for both `.` and `./http` — so `require()` of either entry fails with `ERR_PACKAGE_PATH_NOT_EXPORTED`. Use `import`, or `await import()` from CommonJS. `engines` asks for **Node >= 24**. A `Subscription` is disposable, and Node 24 is the first release where `Symbol.asyncDispose` is V8's own spec symbol rather than a symbol Node defines for itself during bootstrap, and the first where `await using` parses natively.

## Quickstart

```typescript
import { BrainClient, EncodeBuilder, RecallBuilder, ForgetBuilder } from "@brain-db/sdk";

// Auth is mandatory — there is no anonymous mode.
const client = await BrainClient.connect("127.0.0.1", 9090, {
  auth: { kind: "token", token: new TextEncoder().encode("brain_...") },
});

const stored = await client.encode(new EncodeBuilder("the user prefers dark mode").build());

const answer = await client.recall(new RecallBuilder("ui preferences").maxResults(5).build());
for (const memory of answer.memories) {
  console.log(memory.text);
}

await client.forget(new ForgetBuilder(stored.memoryId).build());
await client.close();
```

`answer.answerKind` is `Single`, `Many` or `None`. **`None` is an explicit "nothing I hold answers this"** — not an error, and not a nearest match returned out of politeness.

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
const brain = brainHttpClientFromEnv();
```

A space never appears in a URL. A space is created by being written to, so a
typo in a connection string would silently open an empty tenant instead of
failing. Spaces are named per request. The URL path can assert only the
namespace; it cannot grant access or select a space.

The existing programmatic constructors still work and are the right choice for
tests and embedded use. Use `BrainClient.connect` with a `ClientConfig` when
the application already has its host, port, and credential; use the URL parser
for configuration.

## What you can do

Every verb that streams has a `*Frames()` sibling handing back raw frames instead of the drained projection.

| | Verbs |
|---|---|
| **Memories** | `encode` · `recall` · `forget` · `link` / `unlink` · `encodeVectorDirect` |
| **Ask** | `plan` · `reason` · `queryExplain` / `queryTrace` |
| **Entities** | `createEntity` · `getEntity` · `resolveEntity` · `listEntities` · `updateEntity` · `renameEntity` · `mergeEntities` / `unmergeEntity` · `tombstoneEntity` |
| **Statements** | `createStatement` · `getStatement` · `listStatements` · `statementHistory` · `supersedeStatement` · `retractStatement` · `tombstoneStatement` |
| **Relations** | `createRelation` · `getRelation` · `listRelationsFrom` / `listRelationsTo` · `traverseRelations` · `supersedeRelation` · `tombstoneRelation` |
| **Schema** | `uploadSchema` · `getSchema` · `listSchemas` · `validateSchema` · `replaceSchema` · `dropSchema` · `materializeProcedural` |
| **Transactions** | `txnBegin` · `txnCommit` · `txnAbort` |
| **Change feed** | `subscribe` → an async-iterable `Subscription` · `cancelStream` |
| **Inspect** | `memoryList` · `memoryInspect` · `graphFetch` · `capabilities` · `extractorList` · `ping` |
| **Spaces & sessions** | `createSpace` / `listSpaces` / `deleteSpace` · `createSession` / `listSessions` / `deleteSession` |

## Concurrency

One connection, many requests. `MuxConnection` owns the socket and runs a single `data` pump that demultiplexes responses by `streamId`, so **every verb is concurrency-safe** and requests run in flight at once over one shared connection.

`Pool` opens a fixed set of connections and hands them out round-robin; `Pool.getHealthy()` replaces a member whose socket has died before handing it out, and concurrent callers landing on the same dead slot share one reconnect. A verb call on an already-dropped connection is not transparently retried — open a fresh one.

`withRetry` + `RetryPolicy` give exponential backoff with full jitter, honoring a server-sent `retryAfterMs` as the floor.

## Disposable subscriptions

A `Subscription` owns an entry in its connection's route table and keeps the server pushing until it is torn down. It implements both disposal protocols, so a scope can own one:

```typescript
import { deriveSpaceId } from "@brain-db/sdk";

// The server refuses an unfiltered feed: a shard is multi-tenant, so a
// subscription names the caller's own space and nothing else.
await using feed = await client.subscribe({
  filter: {
    sessionFilter: null,
    kinds: null,
    similarTo: null,
    spaces: [deriveSpaceId("acme", "default")],
    memoryIds: null,
  },
  includeHistory: false,
  fromLsn: null,
  maxInflight: 64,
});

for await (const event of feed) {
  console.log(event.eventType, event.memoryId, event.lsn);
}
```

Leaving the scope sends UNSUBSCRIBE and then drops the route. `using feed = …` without the `await` is the synchronous half: it drops the route, but nothing tells the server to stop pushing, so prefer `await using` wherever the caller can await.

`await using` is syntax, not a library feature, and **Node 24 is the first release that parses it** — on anything older it is a `SyntaxError` raised when the module loads, before a line of it runs. At this package's floor no transpiler is involved: TypeScript and esbuild will happily downlevel it, but hand-written JavaScript on a supported Node needs neither.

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

The client above speaks Brain's **BRN0 wire protocol** straight to a socket, with no dependency on Brain's internal code. That is the one to use when you can open a TCP connection, and the only one with streaming, transactions and typed-graph management.

When Brain sits behind an HTTP edge — the Arc cloud gateway, or a self-hosted `brain-edge` — use `BrainHttpClient`. Same verb names, field names and error shape as the Rust and Python SDKs; the canonical contract is [`contract/http-routes.json`](https://github.com/arc-labs-ai/brain-sdk/blob/main/contract/http-routes.json). No third-party dependency — native `fetch`.

```typescript
import { BrainHttpClient } from "@brain-db/sdk/http";

// Reads BRAIN_URL, including its credential and edge endpoint.
const brain = brainHttpClientFromEnv();
const stored = await brain.encode({ text: "the kettle whistled" });
const answer = await brain.recall({ query: "what whistled?", maxResults: 3 });
const who = await brain.whoami(); // namespace + spaceId + permissions
```

Field names are **camelCase in and out** — `maxResults`, not `max_results`. The client snake_cases bodies and query strings at the seam, because that is what the edge deserializes. A snake_case key passed in is an excess property that never reaches the wire, so the server silently applies its default instead.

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

The wire codec is checked byte-for-byte against the shared conformance corpus: all 158 `.bin`/`.json` cases decode and re-encode to identical bytes, so this SDK and Brain cannot drift on the wire. CRC32C is implemented in software; the one runtime dependency is `cborg`.

Integration suites run against a real server when `BRAIN_SDK_IT_DATA` is set and skip otherwise. Set `BRAIN_SDK_IT_REQUIRED=1` wherever a server is meant to be reachable, so a misconfigured one fails instead of reading as green.

Live HTTP edge smoke tests cover identity, capabilities, and an encode/recall/list/forget lifecycle across all three SDKs. From the repo root:

```bash
BRAIN_SDK_IT_HTTP=https://edge.example BRAIN_SDK_IT_HTTP_KEY=brain_… scripts/edge-it.sh
```

The package exports its own release version as `SDK_VERSION`; `test/version` holds it in lockstep with `package.json`. The wire protocol is specified in [`brain-db`'s `spec/04_wire_protocol/`](https://github.com/arc-labs-ai/brain-db/tree/main/spec/04_wire_protocol).

License: Apache-2.0.
