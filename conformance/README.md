# Conformance corpus

The byte-level oracle every SDK codec is tested against.

Brain's reference implementation ships a golden corpus at
`brain-db/crates/brain-protocol/tests/conformance/corpus/` — `(*.bin, *.json)`
pairs plus `index.json`, one per opcode family / handshake frame / error
category / the vector-trailer case. Each pair is `(exact wire bytes, the
field-map those bytes decode to)`.

## How it's used

Every SDK's wire codec runs the same two-way check against this corpus:

1. **decode**: parse `<case>.bin` → assert the field-map equals `<case>.json`.
2. **encode**: build the value from `<case>.json` → assert the bytes equal `<case>.bin`.

If all three languages pass the same corpus, they agree on the wire byte-for-byte
— which is the whole point of independent re-implementation.

## Vendoring

The corpus is **copied in with a version pin**, not git-submoduled and not fetched
in CI, because cross-repo CI/coupling into the Brain repo is disallowed. The copy
records the Brain source revision and working-tree status; a refresh is a deliberate, reviewed step.
Target: `conformance/corpus/` here mirrors the Brain corpus, with `SOURCE.txt`
naming the upstream source.

## C1 telemetry fixtures

`c1-envelope-vectors.json` records the three golden CBOR envelopes from the
telemetry plan's C1 contract. These vectors are SDK fixtures with plan
provenance. The corpus source pins continue to describe the vendored bytes.

An operation payload is an envelope followed by the operation's body. Its
`.json` mirror is `{"envelope": ..., "body": ...}`; each SDK's harness decodes
the envelope with its own envelope codec and checks the body against `body`.
Handshake, keepalive and stream-control cases carry no envelope and mirror the
payload itself.

## Write-time receipt fixtures

`write-receipt-inspect.bin` and `write-receipt-derived-encode.bin` are SDK-owned
payload fixtures. They extend the corresponding vendored inspect and encode
body maps with the receipt fields, encoded by Brain DB's `brain-protocol`
codec at the protocol pin in `SOURCE.txt`. Each SDK decodes and re-encodes both vectors byte for
byte. The inspect fixture carries the assertion's cited time, precision explanation
with its `said_at` reference clock, and stated attribution in a page. Its receipt collections use `rows` and
`total`. Derived encode receipt collections include `returned`. The inspect
entries in `multihop-vectors.json` use the same paging fields, with a malformed
page total for the negative case. The committed engine corpus has its own
source pin and is refreshed from an engine revision.

`resp_recall_multihop_hype` in `multihop-vectors.json` is
`resp_recall_multihop` with one lane, disposition and rank row of the
answered-question lane (`hype`, generated-question bucket) added, encoded by
the engine's own `brain-protocol` codec at the protocol pin above. Each SDK
decodes the `hype` lane in all three row kinds and re-encodes the vector byte
for byte.

## Brain-encoded memory inspect bodies

`brain-encoded/memory-inspect-assertion-evidence.cbor` and
`brain-encoded/memory-inspect-compose-declined.cbor` are `MemoryInspectResponse`
bodies that brain-protocol's own serde accepted and re-encoded at brain-db
`b3c808b7`. The first carries cited assertion times on stored claims and
relations, a claim with no stated validity, a `generic` reference, and compose
refusals located at every fact field the engine names; the second carries a
compose stage that failed `declined`. Each SDK decodes both and re-encodes them
to the same CBOR value.

## Compose refusal details and opened roles in SDK-owned fixtures

`write-receipt-inspect.bin`, `write-receipt-derived-encode.bin` and both
`brain-encoded/` inspect bodies carry the compose receipt's current shape:
every compose refusal has a `detail` (`null` unless the reason is
`invalid_reference`) and every completed compose stage has `opened` with
`rows`, `total` and `returned`. The receipt fixtures open one described
subject (`standby generator`, `no_identity`); the `brain-encoded/` bodies open
none. Their synthetic `invalid_reference` rows carry a placeholder role detail
(`subject`, `described`, `blank`, no relation or words): those rows locate a
refusal at every fact field path and do not describe a real designation.
brain-protocol's own serde accepted each body and re-encoded it byte for byte
before it was written.
The two inspect entries in `multihop-vectors.json` carry the same shape with
no opened roles; `bad_resp_inspect_counts` is still refused by brain-protocol
for its page total alone.
