"""Check the three SDK wire declarations against the vendored protocol."""

from __future__ import annotations

import io
import json
import os
import re
import subprocess
import sys
from pathlib import Path

from ..shared import SDK_ROOT, load_manifest
from . import bindings_compare, rust_compare
from .provenance import read_provenance
from .refresh import refresh

MANIFEST = Path("conformance/protocol.json")
SOURCE = Path("conformance/SOURCE.txt")

_PYTHON_WIRE = (
    "python/src/brain_db_sdk/wire/types.py",
    "python/src/brain_db_sdk/wire/opcode.py",
    "python/src/brain_db_sdk/wire/frame.py",
)
_TYPESCRIPT_WIRE = (
    "typescript/src/wire/types.ts",
    "typescript/src/wire/opcode.ts",
    "typescript/src/wire/frame.ts",
)

_DRIFT = """Protocol type drift detected, and it has two causes with opposite fixes:

  * The SDK is wrong — the server changed and the bindings did not.
    Fix the binding.
  * The manifest is stale — the server changed deliberately and this
    copy predates it. Re-vendor, from a committed protocol source:
        ./tools/check protocol --refresh /path/to/brain

Which one it is depends on whether the SDK change was intended, so this
cannot be decided here. Read the diff above and pick."""


def _capture(root: Path, *command: str | Path) -> subprocess.CompletedProcess[bytes]:
    sys.stdout.flush()
    sys.stderr.flush()
    result = subprocess.run(command, cwd=root, stdout=subprocess.PIPE)
    if result.returncode < 0:
        result.returncode = 128 - result.returncode
    return result


def generate(root: Path, source: Path) -> subprocess.CompletedProcess[bytes]:
    return _capture(
        root, "cargo", "run", "--quiet", "--locked",
        "--manifest-path", "tools/protocol-manifest/Cargo.toml",
        "--target-dir", os.environ.get("CARGO_TARGET_DIR") or "rust/target/protocol-manifest",
        "--", source,
    )


def run(argv: list[str]) -> int:
    strict = argv[:1] == ["--strict-provenance"]
    if strict:
        argv = argv[1:]
    if argv[:1] == ["--refresh"]:
        repo = (argv[1] if len(argv) > 1 else "") or os.environ.get("BRAIN_REPO")
        return refresh(SDK_ROOT, repo or str(SDK_ROOT.parent / "brain"), generate)

    provenance = read_provenance(SDK_ROOT / SOURCE).summary(SOURCE)
    print("── Vendored protocol baseline")
    print(f"   provenance: {provenance}")
    if "UNCOMMITTED / DIRTY" in provenance:
        print("   !!! This gate compares SDKs with an uncommitted baseline, not a released server.")
    if strict and not provenance.startswith("committed source tree ("):
        print("error: --strict-provenance requires a committed baseline.", file=sys.stderr)
        return 2

    manifest = SDK_ROOT / MANIFEST
    if not manifest.is_file():
        print(f"error: {MANIFEST} is missing. Vendor it:\n"
              "  ./tools/check protocol --refresh /path/to/brain", file=sys.stderr)
        return 1
    server = load_manifest(manifest)
    unparsed = len(server["unparsed"])
    if unparsed:
        print(f"error: {MANIFEST} lists {unparsed} unparsed declarations, so it does not\n"
              "describe the whole protocol and this gate would pass on a subset. Re-vendor:\n"
              "  ./tools/check protocol --refresh /path/to/brain", file=sys.stderr)
        return 1

    generated = generate(SDK_ROOT, Path("rust/src/wire"))
    if generated.returncode:
        return generated.returncode
    sdk = json.loads(generated.stdout.decode("utf-8"))
    if sdk["unparsed"]:
        print("error: Rust SDK manifest has unparsed declarations", file=sys.stderr)
        for diagnostic in sdk["unparsed"]:
            print(diagnostic, file=sys.stderr)
        return 1

    sources = []
    for filenames in (_PYTHON_WIRE, _TYPESCRIPT_WIRE):
        result = _capture(SDK_ROOT, "cat", *filenames)
        if result.returncode:
            return result.returncode
        with io.TextIOWrapper(io.BytesIO(result.stdout)) as stream:
            sources.append(stream.read())
    python, typescript = sources

    match = re.search(r"^commit: *(.*)$", (SDK_ROOT / SOURCE).read_bytes().decode(), re.M)
    commit = (match[1] if match else "") or "unknown"
    print(f"── Rust SDK vs server (commit: {commit})")
    rust_status = rust_compare.report(server, sdk)
    print()
    print("── Python vs Rust SDK")
    python_status = bindings_compare.report(sdk, "python", python)
    print()
    print("── TypeScript vs Rust SDK")
    typescript_status = bindings_compare.report(sdk, "typescript", typescript)

    print()
    if rust_status or python_status or typescript_status:
        sys.stdout.flush()
        print(_DRIFT, file=sys.stderr)
        return 1
    print("All three SDKs agree with the server's wire types.")
    return 0
