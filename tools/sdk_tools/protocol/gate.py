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

from ..shared import SDK_ROOT, load_manifest, print_discrepancies
from . import bindings_compare, rust_compare
from .binding_sources import extract_python, extract_typescript
from .process import capture, diagnose
from .provenance import read_provenance, verify_recorded
from .refresh import engine_checkout, refresh
from .wire_projection import server_wire_projection, view_names, wire_projection

MANIFEST = Path("conformance/protocol.json")
SOURCE = Path("conformance/SOURCE.txt")
RUST_WIRE = Path("rust/src/wire")
RUST_VALUES = Path("rust/src/assertion_values.rs")
_RUST_INSPECT_PAGE = Path("rust/src/assertion_values/inspect_paging.rs")
_RUST_PATH = Path("rust/src/assertion_values/fact_field_path.rs")

_PYTHON_WIRE = (
    "python/src/brain_db_sdk/_assertion_receipt.py",
    "python/src/brain_db_sdk/wire/types.py",
    "python/src/brain_db_sdk/wire/opcode.py",
    "python/src/brain_db_sdk/wire/frame.py",
)
_TYPESCRIPT_WIRE = (
    "typescript/src/assertion-receipt.ts",
    "typescript/src/wire/types.ts",
    "typescript/src/wire/lifecycle.ts",
    "typescript/src/wire/recall-trace.ts",
    "typescript/src/wire/source-kind.ts",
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


def generate(root: Path, *sources: Path, select: tuple[str, ...] = ()) -> subprocess.CompletedProcess[bytes]:
    return capture(
        root, "protocol", "cargo", "run", "--quiet", "--locked",
        "--manifest-path", "tools/protocol-manifest/Cargo.toml",
        "--target-dir", os.environ.get("CARGO_TARGET_DIR") or "rust/target/protocol-manifest",
        "--", "--wire-helpers", *(arg for name in select for arg in ("--select", name)), *sources,
    )


def rust_declarations(root: Path) -> tuple[int, dict]:
    combined: dict = {"structs": {}, "enums": {}, "opcodes": {}}
    for source, label, select in (
        (RUST_WIRE, "manifest", ()),
        (RUST_VALUES, "assertion values", ()),
        (_RUST_PATH, "assertion path", ("FactFieldPath",)),
        (_RUST_INSPECT_PAGE, "inspect page", ("InspectPage",)),
    ):
        generated = generate(root, source, select=select)
        if generated.returncode:
            return generated.returncode, {}
        step = f"Rust SDK {label}"
        try:
            declarations = json.loads(generated.stdout)
            diagnostics = declarations["unparsed"]
            if not isinstance(diagnostics, list):
                raise TypeError("unparsed must be a list of diagnostics")
            if diagnostics:
                print(f"error: {step} has unparsed declarations", file=sys.stderr)
                for diagnostic in diagnostics:
                    print(diagnostic, file=sys.stderr)
                return 1, {}
            for kind, entries in combined.items():
                incoming = declarations[kind]
                if overlap := entries.keys() & incoming.keys():
                    raise ValueError(f"duplicate {kind} in {source}: {', '.join(sorted(overlap))}")
                entries.update(incoming)
            if select and set(declarations["structs"]) != set(select):
                raise ValueError(f"expected declarations in {source}: {', '.join(select)}")
        except (AttributeError, LookupError, TypeError, ValueError, RecursionError) as error:
            return diagnose(f"protocol: {step}", error), {}
    aliases = {}
    for source in (RUST_WIRE / "types.rs", RUST_VALUES):
        try:
            aliases.update(re.findall(
                r"^pub type (\w+)\s*=\s*(\[[^\]\n]+\]|[^;\n]+);",
                (root / source).read_text(),
                re.MULTILINE,
            ))
        except (OSError, UnicodeError) as error:
            return diagnose(f"protocol: {source}", error), {}
    event_source = RUST_WIRE / "event_operator.rs"
    try:
        if predicate := re.search(r"^type PredicateId = (.*);$", (root / event_source).read_text(), re.MULTILINE):
            aliases["PredicateId"] = predicate[1]
    except (OSError, UnicodeError) as error:
        return diagnose(f"protocol: {event_source}", error), {}
    if (memory_id := aliases.get("WireMemoryId")) and memory_id.strip() != "u128":
        return diagnose(f"protocol: {RUST_WIRE / 'types.rs'}", "WireMemoryId must encode as u128"), {}
    combined["aliases"] = aliases
    # Aliases the server declares under the same name: the Rust comparison
    # matches them by name, and the bindings see the type they stand for.
    binding_aliases = {}
    for source in (RUST_WIRE / "hit_evidence.rs", RUST_WIRE / "checked_answer.rs"):
        try:
            binding_aliases.update(re.findall(
                r"^pub type (\w+)\s*=\s*([^;\n]+);", (root / source).read_text(), re.MULTILINE,
            ))
        except (OSError, UnicodeError) as error:
            return diagnose(f"protocol: {source}", error), {}
    combined["binding_aliases"] = binding_aliases
    return 0, combined


def _compare_rust(server: dict, sdk: dict) -> int:
    server_names = server["structs"] | server["enums"]
    sdk_names = sdk["structs"] | sdk["enums"]
    server = server_wire_projection(server, sdk)
    sdk = wire_projection(sdk, view_names(sdk_names, server_names))
    problems = rust_compare.compare(server, sdk)
    for name, own in sdk["structs"].items():
        if (pinned := server["structs"].get(name)) and own.get("newtype") != pinned.get("newtype"):
            problems.append(
                f"STRUCT {name}: newtype server={pinned.get('newtype')!r} sdk={own.get('newtype')!r}"
            )
    for name, own in sdk["enums"].items():
        if pinned := server["enums"].get(name):
            for detail in rust_compare.cmp_serde(pinned["serde"], own["serde"]):
                problems.append(f"ENUM {name}: {detail}")
            for attr in ("tag", "content", "untagged"):
                if pinned["serde"].get(attr) != own["serde"].get(attr):
                    problems.append(f"ENUM {name}: serde({attr}) differs")
    print(
        f"SDK declares {len(sdk['structs'])} structs / {len(sdk['enums'])} enums / "
        f"{len(sdk['opcodes'])} opcodes against the server's "
        f"{len(server['structs'])} / {len(server['enums'])} / {len(server['opcodes'])}"
    )
    return print_discrepancies(problems)


def _compare_binding(sdk: dict, language: str, source: bytes) -> int:
    with io.TextIOWrapper(io.BytesIO(source)) as stream:
        extract = extract_python if language == "python" else extract_typescript
        binding = extract(stream.read())
    sdk = wire_projection(sdk, {}, keep_skipped=True)
    sdk["aliases"] = {**sdk.get("aliases", {}), **sdk.get("binding_aliases", {})}
    views = view_names(sdk["structs"], binding["structs"])
    reference = bindings_compare.with_flatten_metadata(
        {
            **sdk,
            "structs": {views.get(name, name): entry for name, entry in sdk["structs"].items()},
        },
        (SDK_ROOT / "rust/src/wire/types.rs").read_text(),
    )
    problems, compared = bindings_compare.compare(reference, binding, language)
    print(
        f"{language}: extracted {len(binding['structs'])} types / {len(binding['enums'])} enums; "
        f"compared {compared} against the Rust reference"
    )
    return print_discrepancies(problems)


def _compare(step: str, report: Callable[..., int], *args: object) -> int:
    try:
        return report(*args)
    except (AttributeError, LookupError, RecursionError, SyntaxError, TypeError, ValueError) as error:
        return diagnose(step, error)


def run(argv: list[str]) -> int:
    strict = argv[:1] == ["--strict-provenance"]
    if strict:
        argv = argv[1:]
    if argv[:1] == ["--refresh"]:
        return refresh(SDK_ROOT, engine_checkout(SDK_ROOT, argv[1] if len(argv) > 1 else ""), generate)

    try:
        provenance = read_provenance(SDK_ROOT / SOURCE)
    except UnicodeError as error:
        return diagnose(f"protocol: {SOURCE}", error)
    print("── Vendored protocol baseline")
    print(f"   provenance: {provenance.summary(SOURCE)}")
    if provenance.status == "uncommitted":
        print("   !!! This gate compares SDKs with an uncommitted baseline, not a released server.")
    if strict and not provenance.is_safe:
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
    if strict:
        if refusal := verify_recorded(provenance, SDK_ROOT, MANIFEST, engine_checkout(SDK_ROOT, "")):
            print(f"error: --strict-provenance: {refusal}", file=sys.stderr)
            return 2
        print(f"   verified: {MANIFEST} sha256 and commit {provenance.commit}")
    try:
        server = load_manifest(manifest)
        diagnostics = server["unparsed"]
        if not isinstance(diagnostics, list):
            raise TypeError("unparsed must be a list of diagnostics")
    except (OSError, LookupError, TypeError, ValueError, RecursionError) as error:
        return diagnose(f"protocol: {MANIFEST}", error)
    if diagnostics:
        print(f"error: {MANIFEST} has unparsed declarations. Re-vendor:\n"
              "  ./tools/check protocol --refresh /path/to/brain", file=sys.stderr)
        for diagnostic in diagnostics:
            print(diagnostic, file=sys.stderr)
        return 1

    status, sdk = rust_declarations(SDK_ROOT)
    if status:
        return status

    sources = []
    for filenames in (_PYTHON_WIRE, _TYPESCRIPT_WIRE):
        result = capture(SDK_ROOT, "protocol: read bindings", "cat", *filenames)
        if result.returncode:
            return result.returncode
        sources.append(result.stdout)
    python, typescript = sources

    print(f"── Rust SDK vs server (commit: {provenance.commit or 'unknown'})")
    rust_status = _compare("protocol: Rust comparison", _compare_rust, server, sdk)
    print()
    print("── Python vs Rust SDK")
    python_status = _compare("protocol: Python comparison", _compare_binding, sdk, "python", python)
    print()
    print("── TypeScript vs Rust SDK")
    typescript_status = _compare(
        "protocol: TypeScript comparison", _compare_binding, sdk, "typescript", typescript
    )

    print()
    if rust_status or python_status or typescript_status:
        sys.stdout.flush()
        print(_DRIFT, file=sys.stderr)
        return 1
    print("All three SDKs agree with the server's wire types.")
    return 0
