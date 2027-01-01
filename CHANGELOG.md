# Changelog

## Unreleased

Pending release. The version is not settled yet — see
`.release-please-manifest.json`.


### ⚠ BREAKING CHANGES

* **memories:** Rust and Python add `memory_get`, `session_get` and `memory_similar`. TypeScript adds `memoryGet`, `sessionGet` and `memorySimilar`. All three native SDKs mirror the new request and response types, including memory detail with pipeline stages, session views and ranked similar peers. They also mirror the changed list filters, rows and tagged totals, recall filters and matched questions, inspect sections and space-state census. Update callers that use retired list sort options, filters or row and page fields.
* **wire:** drop thirteen `ErrorCodeWire` variants the server no longer defines or emits: `BadFlagCombination` (0x0009), `MalformedVector` (0x000B), `MissingRequiredField` (0x0041), `TextTooLarge` (0x0042), `TextEmpty` (0x0043), `BadMemoryKind` (0x0045), `BadEdgeKind` (0x0046), `BadStrategyHint` (0x0047), `TopKOutOfRange` (0x0048), `BudgetTooLarge` (0x0049), `BadModelFingerprint` (0x004A), `ConnectionLimitExceeded` (0x0075), `SchemaInvalid` (0x0120)
* **wire:** add `ErrorCodeWire::ShardStorageFaulted` (0x00A0), for a shard whose write-ahead log has latched into a terminal faulted state
* **wire:** add `ErrorCategoryWire::OperatorIntervention` (9) and `ErrorCategoryWire::Unknown` (0xFF)
* **rust:** neither `ErrorCodeWire` nor `ErrorCategoryWire` is `#[non_exhaustive]`, so a `match` over either must be updated — an arm naming a removed code no longer compiles, and an exhaustive match must cover the added variants


### Server settings

* Memory reads reflect the server’s `[memory] forget_grace` (604800 seconds by default) and `[memory] list_visit_budget` (4096 candidates per page by default). Continue listing whenever a cursor is returned, including after an empty page.

### Fixes

* **wire:** an unrecognised error category no longer destroys the whole error frame. `ErrorCategoryWire` now decodes through a custom `Deserialize` that maps any unknown discriminant to `Unknown`. Through 0.4.4 it derived `Deserialize_repr` over categories 0..=8 only, so an ERROR frame carrying category 9 (`OperatorIntervention`) failed to decode and the entire payload — message, code and retry hint — was lost as a malformed response, exactly when the operator needed to read it


### Migration

* a caller that matched any of the thirteen removed codes should match `ErrorCodeWire::InvalidArgument` instead; the server reports those conditions under it
* a match over `ErrorCategoryWire` needs arms for `OperatorIntervention` and `Unknown`; treat both as not retryable, which is already what `BrainError::is_retryable` does

## [0.4.7](https://github.com/arc-labs-ai/brain-sdk/compare/v0.4.6...v0.4.7) (2027-01-01)


### Features

* recall trace gap reason SetIncomplete (5) ([da031d1](https://github.com/arc-labs-ai/brain-sdk/commit/da031d1a8570a312ab672f1c8f02363003e5ddc6))
* recall trace gap reason SetIncomplete (5) in the Rust, Python and TypeScript SDKs ([f2de1df](https://github.com/arc-labs-ai/brain-sdk/commit/f2de1df8966a0e87711e953fa89a9cdb6a07412a))


### Chores

* release 0.4.7 ([76b827a](https://github.com/arc-labs-ai/brain-sdk/commit/76b827a921703b213584bc2970564257e602f7c4))

## [0.4.6](https://github.com/arc-labs-ai/brain-sdk/compare/v0.4.5...v0.4.6) (2026-12-31)


### ⚠ BREAKING CHANGES

* **http:** sync the HTTP clients with brain-edge's one JSON contract

### Fixes

* **deps:** bump url to 2.5.9 for RUSTSEC-2026-0592 ([5419797](https://github.com/arc-labs-ai/brain-sdk/commit/541979706ebedc7ff292bc0e6ca814dcb3a5a86c))
* **http:** key-carrying Python HTTP requests never follow a redirect ([571daa6](https://github.com/arc-labs-ai/brain-sdk/commit/571daa65f80cd9a21330bd502e76b1bd8cb70023))
* **http:** never send the Brain key to another origin on a redirect ([2c82ba3](https://github.com/arc-labs-ai/brain-sdk/commit/2c82ba33772769f7f87c2722dbc5282d8e47ec83))
* **http:** one relation row shape across the SDKs ([101985d](https://github.com/arc-labs-ai/brain-sdk/commit/101985da4be30625ee8e4df860be86afc5604e44))
* **permissions:** mirror the engine's twelve capability bits ([9aa9be8](https://github.com/arc-labs-ai/brain-sdk/commit/9aa9be85ba72261c4e4da237b14180d975781f1f))
* **rust:** clear cargo audit, clippy redundant clone, TLS root PEM tests ([561bc55](https://github.com/arc-labs-ai/brain-sdk/commit/561bc5539ccad7caa317a5cf974ed650217fb4c1))
* **security:** redact URL credentials fully and refuse provider keys over plaintext ([268d39f](https://github.com/arc-labs-ai/brain-sdk/commit/268d39f4b829d62ae2a840ab6c145a526f771827))
* **typescript:** require Node 20, not 24, and test 20, 22 and 24 in CI ([76eed8f](https://github.com/arc-labs-ai/brain-sdk/commit/76eed8ff2ad3e41fbf0bf071ce98aed4859d83c6))
* **url:** keep the credential out of URL parse errors ([560f279](https://github.com/arc-labs-ai/brain-sdk/commit/560f27985e7cfaab8034fbae18b35380db1e1cf3))
* **verbs:** a delegated act_as names the verb's own permission bit ([93a889d](https://github.com/arc-labs-ai/brain-sdk/commit/93a889d4551b1e0e1089bf4c176131a2ada156b7))


### Features

* exchanges, write-time organization, occurrence model, speaker, contract sync ([eb217a6](https://github.com/arc-labs-ai/brain-sdk/commit/eb217a6f3b98bad798fa2e1fb05952f11df0fb72))
* **http:** per-call abort signal on every TypeScript HTTP request ([b49a68e](https://github.com/arc-labs-ai/brain-sdk/commit/b49a68efe41bee4b2e5f8ecb3f4992f28f45fdb3))
* **http:** sync the HTTP clients with brain-edge fb469ee ([a9c7271](https://github.com/arc-labs-ai/brain-sdk/commit/a9c7271a884f3d44611ce7a61daea748393539ec))
* **http:** sync the HTTP clients with brain-edge's one JSON contract ([2719c27](https://github.com/arc-labs-ai/brain-sdk/commit/2719c2706934f4e9a90fe900c2707883669790d4))
* memory reads and lifecycle in the Rust, Python and TypeScript SDKs ([6dd0df3](https://github.com/arc-labs-ai/brain-sdk/commit/6dd0df3ca5a68592cf470835e0d838bc14925486))
* **python:** an operator client reaches the admin operations the engine serves ([39603c2](https://github.com/arc-labs-ai/brain-sdk/commit/39603c2a9d35000603596d9459b908dcb099b157))
* **recall:** matched_statements and the statement retriever in the TypeScript and Python SDKs ([c095692](https://github.com/arc-labs-ai/brain-sdk/commit/c0956923b11b0eeb5b716f2df15ec6b280057809))
* **rust:** an operator client reaches the admin operations the engine serves ([24ba8f2](https://github.com/arc-labs-ai/brain-sdk/commit/24ba8f2f7f9b1b419743d6b9802672de6d50f604))
* **rust:** mirror endpoint captions and short_form on the wire types ([5e66cae](https://github.com/arc-labs-ai/brain-sdk/commit/5e66cae7b979df0b53daa8e1b8ddb9e8ccacf944))
* **sdk:** act for a named subject, the embed-credential plane, and the full recall trace ([7e64100](https://github.com/arc-labs-ai/brain-sdk/commit/7e6410042f138fd510a66833e7180dec4f74d438))
* **sdk:** six operations, the recall answer shape, and a re-vendored contract ([a8574c5](https://github.com/arc-labs-ai/brain-sdk/commit/a8574c55371e615609026d56577ac70085cf6e7b))
* **sdk:** the recall trace carries what each space's read did ([2e06333](https://github.com/arc-labs-ai/brain-sdk/commit/2e0633397261f8c3d12008baaba29f60bba8c6d2))
* **typescript:** an operator client reaches the admin operations the engine serves ([04ab1d4](https://github.com/arc-labs-ai/brain-sdk/commit/04ab1d48c6e18940da99e45c6f5044a531d82e59))
* **url:** parse the connection URL in all three SDKs against one corpus ([8cd5917](https://github.com/arc-labs-ai/brain-sdk/commit/8cd59179b32e22d14caf4bbc686e5f547904fe74))


### Chores

* release 0.4.6 ([02e6a3b](https://github.com/arc-labs-ai/brain-sdk/commit/02e6a3b840bfddc57b3972006f5581dd3c24742a))

## [0.4.5](https://github.com/arc-labs-ai/brain-sdk/compare/v0.4.4...v0.4.5) (2026-11-20)


### Fixes

* **release:** require the release token rather than falling back silently ([083799c](https://github.com/arc-labs-ai/brain-sdk/commit/083799c20a9f36bb412ff8aa52a0e864c4d2e5e7))
* **release:** require the release token rather than falling back silently ([be0cb68](https://github.com/arc-labs-ai/brain-sdk/commit/be0cb6838240ad3a37a15f8f89bb7b4db707aa0d))
* **wire:** stop an unknown error category destroying the whole ERROR frame ([009f736](https://github.com/arc-labs-ai/brain-sdk/commit/009f736290226f1b9576236ade7201635824b721))


### Features

* **rust:** carry the wire protocol over TLS as well as plain TCP ([164db74](https://github.com/arc-labs-ai/brain-sdk/commit/164db7428591888d4a9e95791b8013834d9f8a01))
* **sdk:** align the wire surface with brain, and fix BYOK docs and coverage ([ce20639](https://github.com/arc-labs-ai/brain-sdk/commit/ce206399773e3d9fb82faf64c4f9fc6def23ef7b))
* **subscribe:** long-lived subscriptions over the mux, in all three SDKs ([6759ab8](https://github.com/arc-labs-ai/brain-sdk/commit/6759ab8140d4f8154b89c0834112a757ddc3b1a0))

## [0.4.4](https://github.com/arc-labs-ai/brain-sdk/compare/v0.4.3...v0.4.4) (2026-11-13)


### Fixes

* **deps:** take the quinn-udp patch for RUSTSEC-2026-0538 ([998f2c5](https://github.com/arc-labs-ai/brain-sdk/commit/998f2c58a8b382353125f4a658d1396f80825b32))
* **python:** default a retire to UserRequest instead of 0 ([5c09883](https://github.com/arc-labs-ai/brain-sdk/commit/5c0988399235af06aa33db03b024c2992331fcf0))
* **python:** export the LLM credential errors ([6c6eb11](https://github.com/arc-labs-ai/brain-sdk/commit/6c6eb1102f2c759b73949f04aae3ffb4425fc40c))
* **sdk:** re-export every HTTP contract type from the http entry ([fb80843](https://github.com/arc-labs-ai/brain-sdk/commit/fb8084371eebe43320b6c6f500710d3d0aa1e765))
* **test:** give the schema requests the scope they now require ([5dfb9c0](https://github.com/arc-labs-ai/brain-sdk/commit/5dfb9c0656f1c7d8c61ba43d5c84cbe93ab8da7e))
* **wire:** track the relation tombstone reason and the dropped credential scope ([f7723ec](https://github.com/arc-labs-ai/brain-sdk/commit/f7723ecb28714e5f62fe42d635b9bceaaa8db483))


### Features

* **http:** expose the schema declaration scope ([38f1bef](https://github.com/arc-labs-ai/brain-sdk/commit/38f1befb2410bdbfb2c17100020b380eb39f7b2f))
* **sdk:** bind ENTITY_TYPE_LIST, and send a relation retirement's code ([40565c0](https://github.com/arc-labs-ai/brain-sdk/commit/40565c0c045e6277da1dda89a63e9a8c354f0b37))
* **sdk:** expose the edge-only request and response fields ([67d2b51](https://github.com/arc-labs-ai/brain-sdk/commit/67d2b512b8ae36508e8416d6ac6c33008dff3b7f))
* **wire:** carry the schema declaration scope ([538e60c](https://github.com/arc-labs-ai/brain-sdk/commit/538e60cda2aacbb29968f6242af0cdd3149227e6))
* **wire:** the LLM_CREDENTIAL ops and the extractor stage payload ([ca7a794](https://github.com/arc-labs-ai/brain-sdk/commit/ca7a79496e42c909d7cb18ce6819cf1b5abc54f5))
* **wire:** the LLM_CREDENTIAL ops, re-vendored from brain-db v0.4.1 ([f41fd64](https://github.com/arc-labs-ai/brain-sdk/commit/f41fd64cf8ea63298ec327e4caf2b1d1851b257c))

## [0.4.3](https://github.com/arc-labs-ai/brain-sdk/compare/v0.4.2...v0.4.3) (2026-11-03)


### Fixes

* **python:** surface a bad header value as BrainHttpError, not a raw ValueError ([56c0ae4](https://github.com/arc-labs-ai/brain-sdk/commit/56c0ae43da45d7e1d919be68759d20fa96b1bef3))
* **rust:** match Python's base_url verdicts exactly, and pin both with one table ([fe93bcf](https://github.com/arc-labs-ai/brain-sdk/commit/fe93bcfb9489a536cf02050a6b2f2cf8811ccabd))
* **sdk:** reject a control-character api_key at construction, in all three ([3c795d0](https://github.com/arc-labs-ai/brain-sdk/commit/3c795d06634c3d00910528615c3f9e725792d611))
* **typescript:** stop describeThrown reporting every real Error as {} ([066265b](https://github.com/arc-labs-ai/brain-sdk/commit/066265b080ddd53189d1ef119786244d64fce71c))


### Features

* **rust:** add try_new, so the HTTP client can reject a key or URL that cannot work ([be851ed](https://github.com/arc-labs-ai/brain-sdk/commit/be851edf7505c7d4358628d51267049df6757079))
* **rust:** give Pool a close, so a pooled connection can say goodbye ([52394d9](https://github.com/arc-labs-ai/brain-sdk/commit/52394d9b2247adb9446c1972fcec4459a54de801))
* **rust:** let a caller branch on the three server codes that need different handling ([ef29053](https://github.com/arc-labs-ai/brain-sdk/commit/ef29053ce8cf447fec606b214afb5ac02939130e))


### Tests and verification

* **rust:** sweep the whole code space rather than sample three cases ([3aee8cb](https://github.com/arc-labs-ai/brain-sdk/commit/3aee8cbf8c936935de8a86878c571b0de57a36dd))


### Build and tooling

* **release:** keep feat changes on the 0.4 line instead of cutting 0.5 ([ec2943d](https://github.com/arc-labs-ai/brain-sdk/commit/ec2943defa9a49ef13c19a145a7bc445e04ba39e))


### Documentation

* **python:** stop the pool claiming health-checking is unbuilt ([a0eaa23](https://github.com/arc-labs-ai/brain-sdk/commit/a0eaa238fa0e126d46ea46a09993f617956f4810))


### Chores

* release 0.4.3 ([65739d0](https://github.com/arc-labs-ai/brain-sdk/commit/65739d0ce2e8bda8cd42afd0bf25f9eaa4cfd8e5))

## [0.4.2](https://github.com/arc-labs-ai/brain-sdk/compare/v0.4.1...v0.4.2) (2026-11-03)


### Build and tooling

* **rust:** gate rustdoc, so doc links cannot rot unnoticed again ([ded8821](https://github.com/arc-labs-ai/brain-sdk/commit/ded8821799106ae3f379ab7053d9a1f5ae5a9460))


### Documentation

* **rust:** point six doc links at items that exist ([feef946](https://github.com/arc-labs-ai/brain-sdk/commit/feef946917fd1580e6320f4c87ec4941ffb1ac30))


### Chores

* release 0.4.2 to rebuild the Rust docs ([434d423](https://github.com/arc-labs-ai/brain-sdk/commit/434d423fbc13742677ee572c8b0592b8146bf416))

## [0.4.1](https://github.com/arc-labs-ai/brain-sdk/compare/v0.4.0...v0.4.1) (2026-11-03)


### Fixes

* **rust:** expose SDK_VERSION, and stop the crate docs calling pool health-checking unbuilt ([aa66358](https://github.com/arc-labs-ai/brain-sdk/commit/aa6635861a7c419d735ddfa02e357a83b41c5c23))
* **typescript:** reach the HTTP tier off Node, and export what the entry omitted ([c11fcb6](https://github.com/arc-labs-ai/brain-sdk/commit/c11fcb6b39da5ba891fafa5d675fa8adac416498))


### Documentation

* **sdk:** link where registries can follow, and correct counts that had drifted ([d42303b](https://github.com/arc-labs-ai/brain-sdk/commit/d42303b611112ac87b70637dacdd3c1e582a04b2))

## [0.4.0](https://github.com/arc-labs-ai/brain-sdk/compare/v0.3.1...v0.4.0) (2026-10-29)


### ⚠ BREAKING CHANGES

* an asyncio Python client, and the drift gates that keep three SDKs honest

### Fixes

* **python,typescript:** send PING on stream 0, where a connection-level opcode belongs ([f1e0453](https://github.com/arc-labs-ai/brain-sdk/commit/f1e04531d1aca78681a0c397f4df798e1e387e66))
* **python:** close the socket when a handshake fails ([266e487](https://github.com/arc-labs-ai/brain-sdk/commit/266e4871d9d817fc3648b8655c8ecd8f603ef239))
* **python:** decode act_as onto act_as, not onto the vector field ([a17ad6e](https://github.com/arc-labs-ai/brain-sdk/commit/a17ad6e4a2aca6349f8af392caab4ca80c828cfc))
* **python:** report the version that shipped, and raise a real error from the SSE decoder ([cceebbf](https://github.com/arc-labs-ai/brain-sdk/commit/cceebbf1b93e4256a650a2e3f96af220a8ab2920))
* **rust:** send PING on stream 0, where a connection-level opcode belongs ([0a65151](https://github.com/arc-labs-ai/brain-sdk/commit/0a65151d0ffb44e42cb851c74138458444705c45))


### Features

* an asyncio Python client, and the drift gates that keep three SDKs honest ([5833027](https://github.com/arc-labs-ai/brain-sdk/commit/5833027e0982f9a1b7b0d5f74669bb863f4a2b8c))
* decode the memory edges inspect returns, and drop its `found` flag ([a18ff00](https://github.com/arc-labs-ai/brain-sdk/commit/a18ff0012a108f08fbd1e3612db846ed217ef2b2))
* drop `found` from the native MemoryInspectResponse ([20413c8](https://github.com/arc-labs-ai/brain-sdk/commit/20413c8a24775a4c8af97ba8adf72a83733fb62c))
* **python:** add the asyncio client tier ([21ef0d9](https://github.com/arc-labs-ai/brain-sdk/commit/21ef0d9aaf5b9ab2f34d31456af3115e03b92c2d))
* **python:** cover the edge's whole HTTP surface ([d7c86e1](https://github.com/arc-labs-ai/brain-sdk/commit/d7c86e110de9747f5860347cf410940e702d7fbb))
* **rust:** cover the edge's whole HTTP surface ([c476c73](https://github.com/arc-labs-ai/brain-sdk/commit/c476c73e184f79d6501068ac3556f8f79d140778))
* **typescript:** cover the edge's whole HTTP surface ([5412846](https://github.com/arc-labs-ai/brain-sdk/commit/541284692d07c5f3cfdeef73f3b66d7a35becaa8))
* **wire:** carry act_as on every tenant-scoped request ([86d9fa9](https://github.com/arc-labs-ai/brain-sdk/commit/86d9fa92697299f15a294421660a3655ca9a7203))
* **wire:** carry the HyPE stage's failure reason ([3082bcd](https://github.com/arc-labs-ai/brain-sdk/commit/3082bcd613c89c684de1db240195f0f7284645b2))


### Documentation

* **http:** say that Brain v1.0 requires a type filter to list entities ([ea0fb65](https://github.com/arc-labs-ai/brain-sdk/commit/ea0fb65e9a25cb15bc721a0b0502279debc268c4))

## [0.3.1](https://github.com/arc-labs-ai/brain-sdk/compare/v0.3.0...v0.3.1) (2026-10-21)


### Fixes

* **release:** match the Cargo.lock entry the way release-please parses it ([ddcdd23](https://github.com/arc-labs-ai/brain-sdk/commit/ddcdd23cbaa56cfca26e875d809a9f8114aa7b03))

## [0.3.0](https://github.com/arc-labs-ai/brain-sdk/compare/v0.2.1...v0.3.0) (2026-10-21)


### ⚠ BREAKING CHANGES

* **wire:** `MemoryInspectResponse` gains `edges`. Decoding stays backward compatible, but anything constructing the struct positionally must supply it.

### Features

* **wire:** mirror MEMORY_INSPECT edges across all three SDKs ([a972c46](https://github.com/arc-labs-ai/brain-sdk/commit/a972c4699c113bc88ecfe9bebf14f95ef804be23))

## [0.2.1](https://github.com/arc-labs-ai/brain-sdk/compare/v0.2.0...v0.2.1) (2026-10-21)


### Fixes

* **release:** reconcile the lockfile before publishing to crates.io ([151ef0f](https://github.com/arc-labs-ai/brain-sdk/commit/151ef0fb815dd40275d34e5eee7c9d211b19c0e3))


### Build and tooling

* **deps:** clear the audit gate ([9a2aa0c](https://github.com/arc-labs-ai/brain-sdk/commit/9a2aa0c225869e6f3d8797260aa94f22afbf7559))
* **release:** make a stale lockfile loud, and correct the re-run comment ([c81434b](https://github.com/arc-labs-ai/brain-sdk/commit/c81434be67e5bd07bd3c40d5add0c976a35ac86c))
* **release:** make a stale lockfile loud, and correct the re-run comment ([ac2707d](https://github.com/arc-labs-ai/brain-sdk/commit/ac2707d4c5ff941712c112954a73b03ad4345d66))

## [0.2.0](https://github.com/arc-labs-ai/brain-sdk/compare/v0.1.0...v0.2.0) (2026-10-20)


### ⚠ BREAKING CHANGES

* **http:** `normalizeWhoami` and `WireWhoami` are removed from the TypeScript SDK. `whoami` now reports named permission booleans — `can_encode`, `can_recall`, `can_plan`, `can_reason`, `can_forget`, `can_admin`, `can_act_as` — decoded from the server's bitset, which Python and Rust had been exposing as a raw integer with no documented way to read it. No compatibility shim ships: a bitset left reachable is how a bitset comes back.

### Features

* **http:** match the gateway's field, error and retry contract ([0bb9d89](https://github.com/arc-labs-ai/brain-sdk/commit/0bb9d895f916e44fd492fa26f77d360e056d3f91))
* **wire:** vendor brain-db 0.2.0's protocol and enforce it in CI ([6195096](https://github.com/arc-labs-ai/brain-sdk/commit/61950960c10780d992af8bf90fa8d5026fe70ee1))


### Tests and verification

* **byok:** pin the credential error contract in all three SDKs ([a21115c](https://github.com/arc-labs-ai/brain-sdk/commit/a21115cfe9323bab094074b95a4d95288ebf9e0b))
* exercise all 25 operations live in every SDK ([d8a4d2a](https://github.com/arc-labs-ai/brain-sdk/commit/d8a4d2afba8ec3500511a2f2dc667614730b72b6))
* give every suite a topic folder, leaving the test root bare ([4b23fd8](https://github.com/arc-labs-ai/brain-sdk/commit/4b23fd88d1e621f3165ffa11b15496728171648e))


### Build and tooling

* check HTTP field parity against brain-edge and the gateway ([3d2e75d](https://github.com/arc-labs-ai/brain-sdk/commit/3d2e75d221fadc1d9b36595328fa3165e1b5f319))
* **deps:** clear the SDK's audit gate ([d655c22](https://github.com/arc-labs-ai/brain-sdk/commit/d655c220b687848797ffdac8fa4b21e790e57b11))

## 0.1.0 (2026-10-06)


### Fixes

* **ci:** make check_protocol.sh run on GNU mktemp; clear biome errors ([f9f1104](https://github.com/arc-labs-ai/brain-sdk/commit/f9f11041236616f169e96055802f4ced7cf3f1a1))
* complete the TypeScript codecs and mirror the server's ByeRequest ([9971c4e](https://github.com/arc-labs-ai/brain-sdk/commit/9971c4ead5cbf10c92e669ad9bf89229d9bf4121))
* enforce the negotiated payload limit, and stop Rust panicking on it ([8cb42ca](https://github.com/arc-labs-ai/brain-sdk/commit/8cb42cac33f266ef29b557b56981d9048d18b9b1))
* **python-sdk:** annotate two to_map dicts that broke the pyright gate ([6f69a78](https://github.com/arc-labs-ai/brain-sdk/commit/6f69a7826ccbd363d5b24ee4d95caf5a0adecda0))
* **python-sdk:** stop the pool reconnect test racing on Linux ([fc05a5c](https://github.com/arc-labs-ai/brain-sdk/commit/fc05a5c51c02aed88a80c10f17d368468b39bd2a))
* QueryRequest was missing session_filter in all three SDKs ([b603887](https://github.com/arc-labs-ai/brain-sdk/commit/b603887b71abbe757a5cc9f1a44a9ed3f2b78e23))
* RetrieverWire is a string on the wire; Python and TypeScript sent integers ([713bc4b](https://github.com/arc-labs-ai/brain-sdk/commit/713bc4b0d29c8686b7263f41c826ef0b79bca121))
* **retry:** add full jitter to exponential backoff ([9ba2656](https://github.com/arc-labs-ai/brain-sdk/commit/9ba2656ced0bc5a0da387107003dcabb3e036022))
* **rust-sdk:** make the crate pass its own clippy gate ([b752cb1](https://github.com/arc-labs-ai/brain-sdk/commit/b752cb191d87d50f840095fc850e3d1b69bf336c))
* **rust-sdk:** satisfy clippy::assert_is_empty (new in Rust 1.99) ([d45d0a9](https://github.com/arc-labs-ai/brain-sdk/commit/d45d0a9308b93b651bd8b50e90239d706f969496))


### Features

* allow_duplicates opt-out + wire-lockstep refresh (3 langs) ([b61bf83](https://github.com/arc-labs-ai/brain-sdk/commit/b61bf83ab1c1124c6e81c37caeca63901529b876))
* **auth:** mandatory key auth — identity from the credential, fail-closed ([72eb199](https://github.com/arc-labs-ai/brain-sdk/commit/72eb199815b1e187aaa1c57a8936a7d467ee492b))
* complete the HTTP surface in all three SDKs, and gate it ([9a55493](https://github.com/arc-labs-ai/brain-sdk/commit/9a554930fbfca2b19e431907de7827a885aab649))
* fixed corpos fixes ([7faba66](https://github.com/arc-labs-ai/brain-sdk/commit/7faba669a91024c77aa50ba32ab3e0940e8e7c42))
* fixed sdk methods ([165564d](https://github.com/arc-labs-ai/brain-sdk/commit/165564d2fc4351ab1e1ecfc9283ec4cc99b98409))
* **python:** add pyright, and ship the py.typed marker that made it matter ([a7b6f30](https://github.com/arc-labs-ai/brain-sdk/commit/a7b6f309a439a8f0aafaa356658761cdc7d6391c))
* **python:** add SCHEMA_REPLACE and CANCEL_STREAM ([77d1f47](https://github.com/arc-labs-ai/brain-sdk/commit/77d1f47c54dd1b84fc7d43081dfacc98b777a1af))
* **python:** answer SERVER_PING with CLIENT_PONG (keepalive) ([76b3507](https://github.com/arc-labs-ai/brain-sdk/commit/76b35072057a764b2bf6bf1126c3e922c07af5d8))
* **rust-sdk:** add client-initiated ping() for PING/PONG parity ([202f5f8](https://github.com/arc-labs-ai/brain-sdk/commit/202f5f8904f337fd8902a52aac6ef95936fc84b1))
* **rust:** add SCHEMA_REPLACE and CANCEL_STREAM ([9000ce2](https://github.com/arc-labs-ai/brain-sdk/commit/9000ce295c9bf02bb66c05fd0bd9ce9c5092e1b3))
* **rust:** answer SERVER_PING with CLIENT_PONG (keepalive) ([d6b679f](https://github.com/arc-labs-ai/brain-sdk/commit/d6b679fb6424bb83a6eeac45879b98350a8c9e6c))
* **sdk:** RECALL-sole-read lockstep + EXTRACTOR_LIST verb (3 langs) ([bf46417](https://github.com/arc-labs-ai/brain-sdk/commit/bf46417bed519d57111bf394578fb19e51de2f7e))
* **sdk:** reconnect dead pool members in Python and TypeScript ([a7f6fb7](https://github.com/arc-labs-ai/brain-sdk/commit/a7f6fb76ce360d335e3e5ef679b9edba21cb6053))
* **sdk:** wire parity with Brain — RECALL scope + StatementHistory pagination ([6e8eb17](https://github.com/arc-labs-ai/brain-sdk/commit/6e8eb17b84f718a49596f7c6a36fe4368c73fc3a))
* **tenancy:** derive_space_id client helper + finish Python ConnectionInfo ([90a1b19](https://github.com/arc-labs-ai/brain-sdk/commit/90a1b19c60fd2ffb0c8ed73692a0977b9a7332db))
* **tenancy:** space/session wire contract across all three SDKs ([c7750ed](https://github.com/arc-labs-ai/brain-sdk/commit/c7750ed1319bfdf13fac0c9ab97d1c5ea5e27f60))
* **ts-sdk:** add client-initiated ping() for PING/PONG parity ([3f62811](https://github.com/arc-labs-ai/brain-sdk/commit/3f62811fe85845f370217ec625469645192a5a27))
* **typescript:** add SCHEMA_REPLACE and CANCEL_STREAM, and unbreak the build ([789728c](https://github.com/arc-labs-ai/brain-sdk/commit/789728c8ae7844dad2cf1ff3a1fc16169faca900))
* **typescript:** answer SERVER_PING with CLIENT_PONG (keepalive) ([a74aaec](https://github.com/arc-labs-ai/brain-sdk/commit/a74aaec25f1ab5b5d813304a5d622258bdda4a57))
* **wire:** add act_as to TxnBeginRequest (delegated transactions) ([d358271](https://github.com/arc-labs-ai/brain-sdk/commit/d3582714d040f37256565d97f44da3a60df063c1))
* **wire:** add EntityGetResponse.resolved_from (ENTITY_GET merge-redirect chain) ([7e52a3f](https://github.com/arc-labs-ai/brain-sdk/commit/7e52a3f77fbefcbaeb2a910258795801e5747318))
* **wire:** add SCHEMA_DROP opcode ([e6d00be](https://github.com/arc-labs-ai/brain-sdk/commit/e6d00bec311cde813e15bc42da7653c9274d7989))
* **wire:** RecallTraceCandidate carries item_id + kind ([3a488b8](https://github.com/arc-labs-ai/brain-sdk/commit/3a488b8745059752a1e9800439539c4a7ba9271d))


### Performance

* **mux:** make TS read-pump consumption amortized-linear ([3a3764b](https://github.com/arc-labs-ai/brain-sdk/commit/3a3764be056f6e4018a4b1cb7882f0b49a4c90c4))


### Refactoring

* one API shape across the three SDKs ([a56cc3b](https://github.com/arc-labs-ai/brain-sdk/commit/a56cc3bbbc2e358e1d8636f8ac5f84002ed6a104))
* **tenancy:** finish naming lockstep — SpacePermissions, ConnectionInfo, resolution_context ([fd59db9](https://github.com/arc-labs-ai/brain-sdk/commit/fd59db92f7507054d2b99728a79dc91dc32b8b1b))


### Tests and verification

* add space/session/materialize integration suites across all SDKs ([a925a7e](https://github.com/arc-labs-ai/brain-sdk/commit/a925a7ea6d002a3ed090b6a5c625e8e0073f8b69))
* adversarial decode suite, and fix the recursion hole it found ([de06006](https://github.com/arc-labs-ai/brain-sdk/commit/de060067288c7e88e2b60f0d4d7bb84c574775ec))
* bring Python and TypeScript integration to parity with Rust ([08761ea](https://github.com/arc-labs-ai/brain-sdk/commit/08761ead36d0c4d624ddb486b71c3360176bcd6c))
* close the API-surface boundary and fix two cross-SDK divergences ([00bc331](https://github.com/arc-labs-ai/brain-sdk/commit/00bc331534a2a2d3aada8726be68bf79ebde9ceb))
* **conformance:** vendor + wire read-side response fixtures ([904072a](https://github.com/arc-labs-ai/brain-sdk/commit/904072a48102220d84a27c10c7e4f512c0a2724c))
* cover the HTTP tier, which had no tests in any of the three SDKs ([d3201de](https://github.com/arc-labs-ai/brain-sdk/commit/d3201dea138f5f079cbe9cea620610cb112680fe))
* drive the Rust conformance runner from index.json ([ea3a9e2](https://github.com/arc-labs-ai/brain-sdk/commit/ea3a9e2fe5e0b8b3387b1479b496de6f6920f0c9))
* encode_vector_direct in all three, and make the assertions actually prove something ([017a190](https://github.com/arc-labs-ai/brain-sdk/commit/017a190fe677df9270d348937374a6f338785627))
* gate the wire types against the server's own definitions ([d41c1ee](https://github.com/arc-labs-ai/brain-sdk/commit/d41c1eece38c63683d7a086b535e882c573da4ec))
* guard field names, which the byte-level corpus cannot ([5e2b8af](https://github.com/arc-labs-ai/brain-sdk/commit/5e2b8afefe74bb0f3831aa467d30550d7ab61ab0))
* make a skipped integration run fail loudly, and gate Python properly ([96da435](https://github.com/arc-labs-ai/brain-sdk/commit/96da435c7cd9c1a386dbb718436ac8cd840dcfa1))
* make the corpus coverage gap tracked instead of invisible ([f1807df](https://github.com/arc-labs-ai/brain-sdk/commit/f1807df585c1915e7baa29c8d6dba5e0316b2674))
* **py-sdk:** integration coverage for schema-drop/extractor-list/ping; add client.ping() ([46c0eb3](https://github.com/arc-labs-ai/brain-sdk/commit/46c0eb34d8745ae2b6a5622ae67ad8cdcd437ae4))
* run the integration tier for the first time, and fix what that exposed ([89b7b1c](https://github.com/arc-labs-ai/brain-sdk/commit/89b7b1c568149a3f67d3718b7df8f3f21639ed7f))
* **rust-sdk:** integration coverage for schema-drop, extractor-list, tcp memory list/inspect and graph-fetch ([ea924d2](https://github.com/arc-labs-ai/brain-sdk/commit/ea924d283d9096c09f434af509c700f41bf8c421))
* **sdk:** STATEMENT_HISTORY limit must be 1..=1000, not 0 ([62c5e92](https://github.com/arc-labs-ai/brain-sdk/commit/62c5e925f47136c7f85947558ac4f735ea528c6f))
* stop the TypeScript integration suite flaking on a 5s timeout ([d278d49](https://github.com/arc-labs-ai/brain-sdk/commit/d278d49695edba56e3e882dd064b870b822f3351))
* **ts-sdk:** integration coverage for schema-drop/list, extractor-list, txn-abort ([538bbe2](https://github.com/arc-labs-ai/brain-sdk/commit/538bbe2b22a9d152e33c7f424a5188236c499a75))
* vendor the complete corpus — every declared opcode is now pinned ([1d76304](https://github.com/arc-labs-ai/brain-sdk/commit/1d76304380abbc74ffd4acfdc5b11823ede12280))
* vendor the QUERY_EXPLAIN / QUERY_TRACE corpus vectors ([6534e8a](https://github.com/arc-labs-ai/brain-sdk/commit/6534e8a8c29a20e6a1feb57f53523f4df4497ed5))
* **wire:** assert shared types and opcodes agree with brain-protocol ([9910a05](https://github.com/arc-labs-ai/brain-sdk/commit/9910a05d6174573f469525ec45a94dac7b861a8f))


### Build and tooling

* add the TypeScript linter, and run the integration suites for real ([fee5bed](https://github.com/arc-labs-ai/brain-sdk/commit/fee5bed2906d54af266bcf8d1b1e78653addf609))
* automate the changelog and version bump with release-please ([cb8e789](https://github.com/arc-labs-ai/brain-sdk/commit/cb8e7891011cc8ecde1e13f0766854a2fd019ea5))
* gate dev PRs and keep one CI run per commit ([840d1cd](https://github.com/arc-labs-ai/brain-sdk/commit/840d1cd2392e56a6aebb4a108f65978e1a3eb4c4))
* gate the HTTP contract alongside the wire one ([4998e28](https://github.com/arc-labs-ai/brain-sdk/commit/4998e28a000b5ec7043581dd18a0ac6267af2976))
* GitHub Actions for Rust + Python + TypeScript ([bb8cfc9](https://github.com/arc-labs-ai/brain-sdk/commit/bb8cfc9d0d02d88a8747348f292fd4215b56a5c1))
* give the SDK release the same escape hatch as brain-db ([d6baab7](https://github.com/arc-labs-ai/brain-sdk/commit/d6baab77a7c6f6f2d8bb9b93fe7a78f49be96d09))
* ignore target/.git when used as a Docker named build context ([f398869](https://github.com/arc-labs-ai/brain-sdk/commit/f39886956d2fbb0aecfc742ae24b27783edbbb9f))
* lint all three SDKs in depth, every exclusion evidence-based ([79f972f](https://github.com/arc-labs-ai/brain-sdk/commit/79f972feedcc7ec0ea9061de639dccbec9c74dd1))
* publish via OIDC trusted publishing on all three registries ([b5e50ba](https://github.com/arc-labs-ai/brain-sdk/commit/b5e50ba72294253635dea727d2bdd29cd77f0afb))
* **python-sdk:** raise the supported floor from 3.9 to 3.10 ([4859a94](https://github.com/arc-labs-ai/brain-sdk/commit/4859a941a2263783ac0e7e096adf405cee62e7f9))
* replace ESLint with Biome for both linting and formatting ([e240aa0](https://github.com/arc-labs-ai/brain-sdk/commit/e240aa08ad482dc3855fb384a637f2d8717b4dbf))
* tag releases under a PAT so the SDK publish actually fires ([b95d9b4](https://github.com/arc-labs-ai/brain-sdk/commit/b95d9b41f34a2e69fc3d6a57ef9e96a59c90b765))
* tag-triggered release pipeline → crates.io / PyPI / npm ([1356eaf](https://github.com/arc-labs-ai/brain-sdk/commit/1356eaf53bab0bf754d1747a132b3c004d6b1b30))


### Documentation

* **conformance:** refresh corpus provenance to a reproducible pin ([8ca5f49](https://github.com/arc-labs-ai/brain-sdk/commit/8ca5f49f4f93c2dfc8e94a0582032f729febe89e))
* **conformance:** update corpus provenance to the 54-fixture pin ([737aece](https://github.com/arc-labs-ai/brain-sdk/commit/737aecef950cd25106818f84eb8d2950a5b4f438))
* correct CBOR float-encoding comment and pooling status ([34e8a44](https://github.com/arc-labs-ai/brain-sdk/commit/34e8a44b3d32b3e802087cebc0cf5fdb25d53dbd))
* drop top-level ARCHITECTURE/PLAN/RELEASING; keep README + LICENSE ([d67da8c](https://github.com/arc-labs-ai/brain-sdk/commit/d67da8c57b760524370e87f23daf06494cc1e23f))
* **readme:** drop links to the removed ARCHITECTURE.md / PLAN.md ([f5d7bfa](https://github.com/arc-labs-ai/brain-sdk/commit/f5d7bfafa5804f1085525536ce56d13e54d9e902))


### Chores

* **release:** cut 0.1.0 as the first release, not 1.0.0 ([089e9eb](https://github.com/arc-labs-ai/brain-sdk/commit/089e9eb5ca5ae47017ad0c9027bf18b14d21be94))
