# Protocol manifest fixtures

Fixture names describe the expected projection or refusal. A control ends in
`-control`. All test files below live in `tools/tests/protocol/`.

| Folder | Coverage | Readers |
| --- | --- | --- |
| `attributes/` | Serde metadata and conversions across attribute spacing and line boundaries | `test_conversions.py`, `test_metadata.py` |
| `comments/` | Comment delimiters around declarations, attributes and opcodes | `test_comments.py` |
| `conversions/` | Supported metadata and refused public or nested Serde conversions | `test_conversions.py` |
| `declarations/` | Empty input and inline struct fields | `test_traversal.py` |
| `declarations/*manual*.rs` | Selected shared types with manual Serde codecs | `tests/cli.rs` in the Rust manifest crate |
| `literals/` | Strings, byte and character literals, labels and lifetimes | `test_literals.py` |
| `malformed/` | Syntax refusals and the valid companion used to check file isolation | `test_malformed.py`, `test_serde_isolation.py`, `test_traversal.py` |
| `wire/` | SDK wire oracle and pinned protocol projection | `test_pin.py` |

The root `rustfmt.toml` applies the fixture formatting policy to all folders.

## Provenance

Every fixture below comes from task 176 (`176-sdk-revendor`) unless its row
names another task. The probe column identifies the original review or probe
collection and its input.

| Fixture | Probe |
| --- | --- |
| `declarations/kept-manual-string.rs`, `declarations/refused-manual-numeric.rs` | Task 321 / selected string codec and numeric refusal |
| `attributes/kept-field-rename-with-derive-control.rs` | changu round 4 / lexer-probe / realistic-control.rs |
| `attributes/kept-separated-rename-metadata.rs` | combined round 4 / scanner-edge-fixtures / separated-metadata.rs |
| `attributes/refused-helper-from-separated.rs` | combined round 4 / scanner-edge-fixtures / separated-helper.rs |
| `attributes/refused-public-from-adjacent-control.rs` | combined round 4 / scanner-edge-fixtures / attached-zero-gap-control.rs |
| `attributes/refused-public-from-after-multiline-attribute.rs` | combined round 3 / non-serde-multiline-line-boundary.rs |
| `attributes/refused-public-from-multiline-with-spaces.rs` | combined round 3 / multiline-with-spaces.rs |
| `attributes/refused-public-from-separated.rs` | combined round 4 / scanner-edge-fixtures / separated-public.rs |
| `comments/kept-block-between-attr-and-item.rs` | fix 3 probes / keep-block-between-attr-and-item.rs |
| `comments/kept-comment-attr-before-rename.rs` | fix 3 probes / keep-comment-attr-before-rename.rs |
| `comments/kept-enum-after-balanced-block-quotes-control.rs` | combined round 3 / block-quote-enum-balanced.rs |
| `comments/kept-enum-after-block-quote.rs` | combined round 3 / block-quote-enum.rs |
| `comments/kept-enum-rename-all.rs` | fix 3 probes / keep-enum-rename-all.rs |
| `comments/kept-field-rename-after-balanced-block-quotes-control.rs` | combined round 3 / block-quote-field-balanced.rs |
| `comments/kept-field-rename-after-block-quote.rs` | combined round 3 / block-quote-field.rs |
| `comments/kept-field-rename-comments.rs` | fix 3 probes / keep-field-rename-comments.rs |
| `comments/kept-inline-comment-tokens.rs` | fix 3 probes / keep-inline-comment-tokens.rs |
| `comments/kept-nested-multiline-comment.rs` | fix 3 probes / keep-nested-multiline-comment.rs |
| `comments/kept-opcodes-around-comments.rs` | fix 3 probes / opcodes-comments.rs |
| `comments/kept-opcodes-with-line-comment-at-eof-no-newline-control.rs` | fix 3 probes / not-unterminated-line-comment-at-eof-no-newline.rs |
| `comments/kept-public-rename-after-block-control.rs` | combined round 3 / block-control-public.rs |
| `comments/kept-public-rename-after-block-quote.rs` | combined round 3 / block-quote-public.rs |
| `comments/kept-struct-after-multiline-doc-attribute.rs` | combined round 3 / split-multiline-doc.rs |
| `comments/kept-struct-with-from-in-doc-text.rs` | standalone-doc-false-from.rs |
| `comments/kept-trailing-line-after-attr.rs` | fix 3 probes / keep-trailing-line-after-attr.rs |
| `comments/refused-helper-block-backslash-end.rs` | fix 3 probes / refuse-helper-block-backslash-end.rs |
| `comments/refused-helper-block-escape-quote.rs` | fix 3 probes / refuse-helper-block-escape-quote.rs |
| `comments/refused-helper-block-holds-line.rs` | fix 3 probes / refuse-helper-block-holds-line.rs |
| `comments/refused-helper-char-in-line.rs` | fix 3 probes / refuse-helper-char-in-line.rs |
| `comments/refused-helper-empty-block.rs` | fix 3 probes / refuse-helper-empty-block.rs |
| `comments/refused-helper-from-after-block-control.rs` | combined round 3 / block-control-helper.rs |
| `comments/refused-helper-from-after-block-quote.rs` | combined round 3 / block-quote-helper.rs |
| `comments/refused-helper-inline-in-attr-quote.rs` | fix 3 probes / refuse-helper-inline-in-attr-quote.rs |
| `comments/refused-helper-inline-in-attr.rs` | fix 3 probes / refuse-helper-inline-in-attr.rs |
| `comments/refused-helper-line-opens-block-quote.rs` | fix 3 probes / refuse-helper-line-opens-block-quote.rs |
| `comments/refused-helper-line-opens-block.rs` | fix 3 probes / refuse-helper-line-opens-block.rs |
| `comments/refused-helper-multiline-block-attr-text.rs` | fix 3 probes / refuse-helper-multiline-block-attr-text.rs |
| `comments/refused-helper-nested-block-apostrophe.rs` | fix 3 probes / refuse-helper-nested-block-apostrophe.rs |
| `comments/refused-helper-nested-block-quote.rs` | fix 3 probes / refuse-helper-nested-block-quote.rs |
| `comments/refused-helper-raw-string-in-block.rs` | fix 3 probes / refuse-helper-raw-string-in-block.rs |
| `comments/refused-helper-slash-star-slash.rs` | fix 3 probes / refuse-helper-slash-star-slash.rs |
| `comments/refused-helper-trailing-block-on-attr.rs` | fix 3 probes / refuse-helper-trailing-block-on-attr.rs |
| `comments/refused-helper-trailing-line-on-attr.rs` | fix 3 probes / refuse-helper-trailing-line-on-attr.rs |
| `comments/refused-public-attr-split-by-block.rs` | fix 3 probes / refuse-public-attr-split-by-block.rs |
| `comments/refused-public-from-after-balanced-block-quotes-control.rs` | combined round 3 / block-quote-public-balanced.rs |
| `comments/refused-public-from-after-block-quote.rs` | combined round 3 / block-quote-required-public.rs |
| `comments/refused-public-line-opens-block.rs` | fix 3 probes / refuse-public-line-opens-block.rs |
| `comments/refused-public-nested-block-quote.rs` | fix 3 probes / refuse-public-nested-block-quote.rs |
| `comments/refused-public-pub-comment-struct-quote.rs` | fix 3 probes / refuse-public-pub-comment-struct-quote.rs |
| `comments/refused-public-pub-comment-struct.rs` | fix 3 probes / refuse-public-pub-comment-struct.rs |
| `conversions/kept-helper-rename-with-comma-and-from.rs` | combined round 2 / quoted-helper-false-from.rs |
| `conversions/kept-public-rename-with-comma-and-from.rs` | combined round 2 / quoted-public-false-from.rs |
| `conversions/kept-public-rename-with-from-control.rs` | combined round 2 / quoted-public-false-from-control.rs |
| `conversions/refused-helper-from-on-public-fields.rs` | mangu round 1 / helper-from.rs |
| `conversions/refused-helper-from-with-quoted-paren.rs` | combined round 2 / hidden-helper-from.rs |
| `conversions/refused-helper-from-with-rename-control.rs` | combined round 2 / hidden-helper-from-control.rs |
| `conversions/refused-helper-try-from-after-blank-line.rs` | nested-try-from-blank-line.rs |
| `conversions/refused-helper-try-from-multiline.rs` | nested-try-from-multiline.rs |
| `conversions/refused-helper-try-from-with-quoted-paren.rs` | combined round 2 / hidden-helper-wrapped-try-from.rs |
| `conversions/refused-missing-conversion.rs` | combined round 1 / failure-inputs / missing-conversion.rs |
| `conversions/refused-nested-from.rs` | combined round 1 / failure-inputs / nested-from.rs |
| `conversions/refused-nested-try-from.rs` | combined round 1 / failure-inputs / nested-try-from.rs |
| `conversions/refused-public-from-with-deserialize.rs` | changu round 1 / public-from.rs |
| `conversions/refused-public-from-with-quoted-paren.rs` | combined round 2 / hidden-public-from.rs |
| `conversions/refused-public-from-with-rename-and-derive.rs` | changu round 4 / lexer-probe / realistic.rs |
| `conversions/refused-public-from-with-serialize-deserialize.rs` | mangu round 1 / public-from.rs |
| `declarations/kept-empty-input.rs` | combined round 1 / failure-inputs / blank.rs |
| `declarations/kept-inline-two-fields.rs` | combined round 1 / failure-inputs / inline-two-fields.rs |
| `literals/kept-field-lifetime.rs` | fix 3 probes / keep-field-lifetime.rs |
| `literals/kept-opcodes-with-label-at-eof-control.rs` | fix 3 probes / not-unterminated-label-at-eof.rs |
| `literals/kept-opcodes-with-lifetime-at-eof-control.rs` | fix 3 probes / not-unterminated-lifetime-at-eof.rs |
| `literals/kept-opcodes-with-string-with-close-marker-control.rs` | fix 3 probes / not-unterminated-string-with-close-marker.rs |
| `literals/kept-raw-and-underscored-lifetimes.rs` | mangu round 4 / lifetime-forms.rs |
| `literals/kept-raw-rename-comment-markers.rs` | fix 3 probes / keep-raw-rename-comment-markers.rs |
| `literals/kept-rename-holds-slash-star.rs` | fix 3 probes / keep-rename-holds-slash-star.rs |
| `literals/kept-rename-holds-slashes.rs` | fix 3 probes / keep-rename-holds-slashes.rs |
| `literals/kept-unicode-lifetime.rs` | combined round 4 / unicode-lifetime.rs |
| `literals/refused-helper-byte-char-quote.rs` | fix 3 probes / refuse-helper-byte-char-quote.rs |
| `literals/refused-helper-byte-string.rs` | fix 3 probes / refuse-helper-byte-string.rs |
| `literals/refused-helper-char-slash-star.rs` | fix 3 probes / refuse-helper-char-slash-star.rs |
| `literals/refused-helper-label-block.rs` | fix 3 probes / refuse-helper-label-block.rs |
| `literals/refused-helper-lifetime-block.rs` | fix 3 probes / refuse-helper-lifetime-block.rs |
| `literals/refused-helper-raw-string-slash-star.rs` | fix 3 probes / refuse-helper-raw-string-slash-star.rs |
| `literals/refused-helper-string-escaped-backslash.rs` | fix 3 probes / refuse-helper-string-escaped-backslash.rs |
| `literals/refused-helper-string-slash-star.rs` | fix 3 probes / refuse-helper-string-slash-star.rs |
| `malformed/kept-companion-control.rs` | fix 3 probes / valid-companion.rs |
| `malformed/refused-inner-doc-after-helper-attribute.rs` | fix 3 probes / refuse-helper-doc-block.rs |
| `malformed/refused-orphan-serde-attribute.rs` | combined round 4 / scanner-edge-fixtures / orphan-serde.rs |
| `malformed/refused-truncated-struct.rs` | combined round 1 / failure-inputs / truncated.rs |
| `malformed/refused-unterminated-constant-control.rs` | combined round 4 / scanner-edge-fixtures / orphan-serde-control.rs |
| `malformed/refused-unterminated-open-block.rs` | fix 3 probes / unterminated-open-block.rs |
| `malformed/refused-unterminated-open-byte-string.rs` | fix 3 probes / unterminated-open-byte-string.rs |
| `malformed/refused-unterminated-open-char.rs` | fix 3 probes / unterminated-open-char.rs |
| `malformed/refused-unterminated-open-nested-block.rs` | fix 3 probes / unterminated-open-nested-block.rs |
| `malformed/refused-unterminated-open-raw-string.rs` | fix 3 probes / unterminated-open-raw-string.rs |
| `malformed/refused-unterminated-open-string.rs` | fix 3 probes / unterminated-open-string.rs |
| `malformed/refused-unterminated-serde-private.rs` | fix 3 probes / serde-unterminated-private.rs |
| `malformed/refused-unterminated-serde-public.rs` | fix 3 probes / serde-unterminated-public.rs |
| `malformed/refused-unterminated-variant-rename.rs` | combined round 4 / scanner-edge-fixtures / inside-enum-variant.rs |
| `wire/expected-sdk-wire.json` | combined round 1 / sdk-wire.json |
| `wire/pin-with-refused-helper-conversion.json` | combined round 3 / db-block-comment-balanced-round2.json |
| `wire/pinned-engine-wire.json` | task 301 (`301-recall-matched-statements`) / frozen byte copy of `conformance/protocol.json` at engine pin `85114aeb`, so the parser oracle test does not move when the vendored manifest is refreshed |
