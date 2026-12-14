"""Check the three SDK wire declarations against the vendored protocol."""

from __future__ import annotations

import io
import json
import os
import re
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

from ..shared import SDK_ROOT, load_manifest
from . import bindings_compare, rust_compare
from .process import capture, diagnose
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
    "typescript/src/wire/lifecycle.ts",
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


def generate(root: Path, source: Path) -> subprocess.CompletedProcess[bytes]:
    return capture(
        root, "protocol", "cargo", "run", "--quiet", "--locked",
        "--manifest-path", "tools/protocol-manifest/Cargo.toml",
        "--target-dir", os.environ.get("CARGO_TARGET_DIR") or "rust/target/protocol-manifest",
        "--", source,
    )


def _compare_binding(sdk: dict, language: str, source: bytes) -> int:
    with io.TextIOWrapper(io.BytesIO(source)) as stream:
        return bindings_compare.report(sdk, language, stream.read())


def _compare(step: str, report: Callable[..., int], *args: object) -> int:
    try:
        return report(*args)
    except (AttributeError, LookupError, SyntaxError, TypeError, ValueError) as error:
        return diagnose(step, error)


def run(argv: list[str]) -> int:
    strict = argv[:1] == ["--strict-provenance"]
    if strict:
        argv = argv[1:]
    if argv[:1] == ["--refresh"]:
        repo = (argv[1] if len(argv) > 1 else "") or os.environ.get("BRAIN_REPO")
        return refresh(SDK_ROOT, repo or str(SDK_ROOT.parent / "brain"), generate)

    try:
        provenance = read_provenance(SDK_ROOT / SOURCE).summary(SOURCE)
    except UnicodeError as error:
        return diagnose(f"protocol: {SOURCE}", error)
    print("── Vendored protocol baseline")
    print(f"   provenance: {provenance}")
    if "UNCOMMITTED / DIRTY" in provenance:
        print("   !!! This gate compares SDKs with an uncommitted baseline, not a released server.")
    if strict and not provenance.startswith("committed source tree ("):
        print("error: --strict-provenance requires a committed baseline.", file=sys.stderr)
        return 2

    manifest = SDK_ROOT / MANIFEST
    try:
        manifest_exists = manifest.is_file()
    except OSError as error:
        return diagnose(f"protocol: {MANIFEST}", error)
    if not manifest_exists:
        print(f"error: {MANIFEST} is missing. Vendor it:\n"
              "  ./tools/check protocol --refresh /path/to/brain", file=sys.stderr)
        return 1
    try:
        server = load_manifest(manifest)
        unparsed = len(server["unparsed"])
    except (OSError, LookupError, TypeError, ValueError, RecursionError) as error:
        return diagnose(f"protocol: {MANIFEST}", error)
    if unparsed:
        print(f"error: {MANIFEST} lists {unparsed} unparsed declarations, so it does not\n"
              "describe the whole protocol and this gate would pass on a subset. Re-vendor:\n"
              "  ./tools/check protocol --refresh /path/to/brain", file=sys.stderr)
        return 1

    generated = generate(SDK_ROOT, Path("rust/src/wire"))
    if generated.returncode:
        return generated.returncode
    try:
        sdk = json.loads(generated.stdout.decode("utf-8"))
        diagnostics = sdk["unparsed"]
        has_unparsed = len(diagnostics) != 0
    except (LookupError, TypeError, ValueError, RecursionError) as error:
        return diagnose("protocol: Rust SDK manifest", error)
    if has_unparsed:
        print("error: Rust SDK manifest has unparsed declarations", file=sys.stderr)
        for diagnostic in diagnostics:
            print(diagnostic, file=sys.stderr)
        return 1

    # The server protocol refers to assertion model enums from brain-core.
    # Their local mirrors also supply the names and encodings used by bindings.
    values = generate(SDK_ROOT, Path("rust/src/assertion_values.rs"))
    if values.returncode:
        return values.returncode
    try:
        assertion_values = json.loads(values.stdout)
        diagnostics = assertion_values["unparsed"]
        value_enums = assertion_values["enums"]
    except (LookupError, TypeError, ValueError, RecursionError) as error:
        return diagnose("protocol: Rust SDK assertion values", error)
    if diagnostics:
        print("error: Rust SDK assertion values have unparsed declarations", file=sys.stderr)
        for diagnostic in diagnostics:
            print(diagnostic, file=sys.stderr)
        return 1
    binding_reference = {**sdk, "enums": {**value_enums, **sdk["enums"]}}

    sources = []
    for filenames in (_PYTHON_WIRE, _TYPESCRIPT_WIRE):
        result = capture(SDK_ROOT, "protocol: read bindings", "cat", *filenames)
        if result.returncode:
            return result.returncode
        sources.append(result.stdout)
    python, typescript = sources

    try:
        provenance_bytes = (SDK_ROOT / SOURCE).read_bytes()
        match = re.search(r"^commit: *(.*)$", provenance_bytes.decode(), re.M)
    except (OSError, UnicodeError) as error:
        return diagnose(f"protocol: {SOURCE}", error)
    commit = (match[1] if match else "") or "unknown"
    print(f"── Rust SDK vs server (commit: {commit})")
    rust_status = _compare("protocol: Rust comparison", rust_compare.report, server, sdk)
    print()
    print("── Python vs Rust SDK")
    python_status = _compare("protocol: Python comparison", _compare_binding, binding_reference, "python", python)
    print()
    print("── TypeScript vs Rust SDK")
    typescript_status = _compare(
        "protocol: TypeScript comparison", _compare_binding, binding_reference, "typescript", typescript
    )

    print()
    if rust_status or python_status or typescript_status:
        sys.stdout.flush()
        print(_DRIFT, file=sys.stderr)
        return 1
    print("All three SDKs agree with the server's wire types.")
    return 0
