# SDK tools

## Commands

Run these commands from the SDK root (`brain-sdk/`).

| Command | Purpose |
| --- | --- |
| `./tools/check protocol` | Generate the Rust SDK manifest and check it against the vendored protocol manifest and the Python and TypeScript bindings. |
| `./tools/check protocol --strict-provenance` | Run the protocol gate after refusing a baseline whose `conformance/protocol.json` sha256 differs from the digest in `SOURCE.txt`, or whose recorded commit is not a full commit id in the engine checkout. |
| `./tools/check protocol --refresh [brain-checkout]` | Refresh the vendored protocol manifest and its provenance from a clean Brain checkout. |
| `./tools/check http-contract [contract/http-routes.json] [--root DIR] [--strict-provenance]` | Check SDK HTTP routes and shapes against the vendored contract. Supply a contract path or SDK root to override the defaults. |
| `./tools/check api-parity` | Check public API parity across the Rust, Python, and TypeScript SDKs. |
| `./tools/check provenance SOURCE.txt` | Read and report baseline provenance from the given source metadata file. |
| `cargo run --quiet --locked --manifest-path tools/protocol-manifest/Cargo.toml -- <file-or-directory> ...` | Generate a protocol manifest from Rust source files or directories. |

For a refresh, the checkout must be clean. The command uses the explicit
checkout path first, then a nonempty `BRAIN_REPO`, then the sibling `../brain-db`
checkout. `--strict-provenance` looks the recorded commit up in the same
checkout, found from `BRAIN_REPO` or the sibling. Relative paths are resolved
from the SDK root.

CI runs both tooling suites from the SDK root.

```sh
python3 -B -m unittest discover -s tools/tests -t tools
cargo test --locked --manifest-path tools/protocol-manifest/Cargo.toml
```

## Layout rules

1. Keep one entry point per tool. `tools/check` is the sole Python CLI and the
   only file with an `if __name__ == "__main__"` guard. The generator's
   `main.rs` only parses arguments and calls `protocol_manifest::run` through
   the `lib.rs` facade.
2. Group modules by concern. `sdk_tools.shared` owns common I/O, manifest
   loading, and diagnostics. `sdk_tools.protocol` owns the gate, manifest and
   binding comparisons, and provenance. `sdk_tools.http_contract` owns HTTP
   contract checks, and `sdk_tools.api_parity` owns SDK API comparisons. The
   Rust library groups argument parsing, file traversal, source projection,
   and output into separate modules. Projection separates attribute handling,
   conversions, enums and structs, and opcodes.
3. Keep modules single-purpose and at or below roughly 400 lines per source
   file. Keep shared code in one owning module and use its exposed interface.
4. Put Python tests under `tools/tests/` with one file per concern, mirroring
   the package layout. Share fixtures across tests that need them. Keep Rust
   tests under `tools/protocol-manifest/tests/` and use standard-library
   `unittest` discovery for Python without adding third-party dependencies.

`sdk_tools/` is a namespace package. Running `tools/check` puts its containing
directory, `tools/`, on `sys.path`, so Python can import new modules under
`sdk_tools/` without an `__init__.py` marker. Keep `__init__.py` files under
`tools/tests/` so `unittest` discovery imports test directories as regular
packages, including on Python 3.11 where discovery dropped namespace-package
support.

## Fixtures

- `tools/tests/fixtures/pinned-brain-protocol.zip` and its accompanying README
  hold and document the pinned upstream protocol source so SDK-only CI can
  verify the pin without a Brain checkout.
- `tools/tests/http_contract/fixtures.py` holds synthetic contracts and SDK
  sources as Python strings. Each HTTP test builds a temporary tree with one
  deliberate drift.
- The [protocol manifest fixtures](protocol-manifest/tests/fixtures/README.md)
  group Rust inputs and wire snapshots by behavior and list the Python tests
  that read each group. Name each input for its expected projection or refusal
  and end control names in `-control`.
