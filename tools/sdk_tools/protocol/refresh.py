"""Vendor a protocol manifest from committed server sources."""

from __future__ import annotations

import hashlib
import json
import os
import re
import sys
from collections.abc import Callable, Iterator
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory

from ..shared import load_manifest
from .process import capture, diagnose, pipeline
from .provenance import CheckoutAbsent, CheckoutInspectionFailure, CheckoutLaunchFailure, inspect_checkout
from .wire_projection import tuple_member, type_parts

_PROTOCOL_SOURCE = "crates/brain-protocol/src"
_CORE_SOURCE = "crates/brain-core/src"
_ARCHIVE_SOURCES = (_PROTOCOL_SOURCE, _CORE_SOURCE)
# Distinguish same-named core types after the manifest renderer drops Rust paths.
_CORE_OWNERS = {
    "Modality": "nodes/assertion.rs",
    "Polarity": "nodes/assertion.rs",
}
_DIRECT_CORE_TYPES = {"Modality", "Polarity"}
# StatedTime's manual string codec is projected by wire_projection.py:185.
_MANUAL_WIRE_TYPES = {"StatedTime"}
_TIMING_SOURCE = "derivation_timing.rs"
_TIMING_TYPES = {"Stage": "DerivationTimingStage", "Outcome": "DerivationTimingOutcome"}
_CORE_DECLARATION = re.compile(r"^\s*pub\s+(?:struct|enum)\s+(\w+)", re.MULTILINE)


def engine_checkout(root: Path, argument: str) -> str:
    """The engine checkout: the explicit path, then a nonempty BRAIN_REPO, then the sibling brain-db."""
    return argument or os.environ.get("BRAIN_REPO") or str(root.parent / "brain-db")


def _refuse(message: str) -> int:
    print(f"error: {message}", file=sys.stderr)
    return 1


def _git_text(root: Path, git: list[str], *args: str) -> str | int:
    step = f"protocol refresh: git {args[0]}"
    result = capture(root, step, *git, *args)
    if result.returncode:
        return result.returncode
    try:
        return result.stdout.rstrip(b"\n").decode()
    except UnicodeError as error:
        return diagnose(step, error)


def _summarize(old: dict, new: dict) -> None:
    for kind in ("structs", "enums", "opcodes"):
        a, b = old.get(kind, {}), new.get(kind, {})
        added, removed = sorted(set(b) - set(a)), sorted(set(a) - set(b))
        changed = sorted(k for k in set(a) & set(b) if a[k] != b[k])
        print(f"  {kind:8} {len(b):4}  (+{len(added)} -{len(removed)} ~{len(changed)})")
        for label, names in (("added", added), ("removed", removed), ("changed", changed)):
            for name in names[:12]:
                print(f"      {label:7} {name}")
            if len(names) > 12:
                print(f"      {label:7} … and {len(names) - 12} more")


def _replace(path: Path, content: bytes) -> None:
    with NamedTemporaryFile(dir=path.parent, delete=False) as staged:
        pending = Path(staged.name)
        try:
            staged.write(content)
            staged.close()
            pending.chmod(path.stat().st_mode & 0o777 if path.exists() else 0o644)
            pending.replace(path)
        finally:
            pending.unlink(missing_ok=True)


def _field_types(fields: list[dict]) -> Iterator[str]:
    for field in fields:
        if not {"skip", "with", "serialize_with"} & field["serde"].keys():
            yield field["type"]


def _referenced_types(declarations: dict) -> set[str]:
    types = []
    for entry in declarations["structs"].values():
        types.extend(_field_types(entry["fields"]))
        if "newtype" in entry:
            types.append(entry["newtype"])
    for name, entry in declarations["enums"].items():
        for variant in entry["variants"]:
            if variant.get("serde", {}).get("skip"):
                continue
            types.extend(_field_types(variant.get("struct", [])))
            if "payload" in variant:
                for member in type_parts(variant["payload"]):
                    ty, codec = tuple_member(member)
                    # ExtractorField uses serde_json::Value (brain-protocol/src/schema/ast.rs:549,551).
                    if not codec and (name, ty) != ("ExtractorField", "Value"):
                        types.append(ty)
    return set(re.findall(r"\b[A-Za-z_]\w*\b", " ".join(types)))


def generate_committed_manifest(root: Path, archive: Path, generate: Callable) -> tuple[int, bytes]:
    primary = generate(root, archive / _PROTOCOL_SOURCE)
    if primary.returncode:
        return primary.returncode, b""
    manifest = json.loads(primary.stdout)
    core = archive / _CORE_SOURCE
    owners: dict[str, set[Path]] = {}
    # InspectDerivationStage uses core timing enums (brain-protocol/src/ops/memory/multihop_trace.rs:453–455).
    if timing := manifest["structs"].get("InspectDerivationStage"):
        for field in timing["fields"]:
            field["type"] = _TIMING_TYPES.get(field["type"], field["type"])

    for path in sorted(core.rglob("*.rs")):
        for name in _CORE_DECLARATION.findall(path.read_text()):
            if name in _CORE_OWNERS and path != core / _CORE_OWNERS[name]:
                continue
            public_name = _TIMING_TYPES.get(name, name) if path == core / _TIMING_SOURCE else name
            owners.setdefault(public_name, set()).add(path)

    declarations = manifest["structs"] | manifest["enums"]
    remotes = {entry["serde"]["remote"] for entry in declarations.values() if "remote" in entry["serde"]}
    seen = declarations.keys() | (remotes - _DIRECT_CORE_TYPES) | _MANUAL_WIRE_TYPES
    batch = manifest
    timing_source_names = {alias: name for name, alias in _TIMING_TYPES.items()}
    while names := sorted((_referenced_types(batch) & owners.keys()) - seen):
        paths = set()
        selection = {timing_source_names.get(name, name): name for name in names}
        for name in names:
            if len(owners[name]) != 1:
                raise ValueError(f"ambiguous core declaration: {name}")
            paths.update(owners[name])
        auxiliary = generate(root, *sorted(paths), select=tuple(selection))
        if auxiliary.returncode:
            return auxiliary.returncode, b""
        projected = json.loads(auxiliary.stdout)
        manifest["unparsed"].extend(projected["unparsed"])
        batch = {
            kind: {selection[name]: entry for name, entry in projected[kind].items() if name in selection}
            for kind in ("structs", "enums")
        }
        if missing := set(names) - batch["structs"].keys() - batch["enums"].keys():
            manifest["unparsed"].extend(f"missing core declaration: {name}" for name in sorted(missing))
        for kind, entries in batch.items():
            manifest[kind].update(entries)
        seen.update(names)

    return 0, (json.dumps(manifest, ensure_ascii=False, indent=1, sort_keys=True) + "\n").encode()


def refresh(
    root: Path, repo: str, generate: Callable
) -> int:
    checkout = inspect_checkout(root, repo)
    if isinstance(checkout, CheckoutLaunchFailure):
        cause = "not found" if checkout.status == 127 else checkout.cause.strerror
        diagnose("protocol refresh: inspect checkout", f"git {cause}")
        return checkout.status
    if isinstance(checkout, CheckoutInspectionFailure):
        if checkout.git is None:
            return diagnose("protocol refresh: inspect checkout", checkout.cause)
        print(checkout.diagnostic, file=sys.stderr, flush=True)
        return checkout.status
    if isinstance(checkout, CheckoutAbsent):
        return _refuse(f"no git checkout at '{repo}'.\n"
                       "Pass the path: ./tools/check protocol --refresh /path/to/brain\n"
                       "or set BRAIN_REPO.")
    try:
        if not (root / repo / _PROTOCOL_SOURCE).is_dir():
            return _refuse(f"'{repo}' has no {_PROTOCOL_SOURCE} — is that the brain repo?")
    except OSError as error:
        return diagnose("protocol refresh: inspect checkout", error)

    git = ["git", "-C", repo]

    dirty = _git_text(root, git, "status", "--porcelain", "--", *_ARCHIVE_SOURCES)
    if isinstance(dirty, int):
        return dirty
    if dirty:
        return _refuse(f"Protocol manifest sources have uncommitted changes in '{repo}':\n\n"
                       f"{dirty}\n\n"
                       "The manifest is a claim about what the server SHIPS. Commit the protocol\n"
                       "change first, then refresh — that ordering is the point, not a formality.")

    commit = _git_text(root, git, "rev-parse", "HEAD")
    if isinstance(commit, int):
        return commit
    date = _git_text(root, git, "show", "-s", "--format=%cs", commit)
    if isinstance(date, int):
        return date

    if not (root / "conformance/SOURCE.txt").is_file():
        return _refuse("missing conformance/SOURCE.txt provenance")

    try:
        with TemporaryDirectory(prefix="protomanifest.") as directory:
            work = Path(directory)
            status = pipeline(
                root, "protocol refresh: archive",
                [*git, "archive", commit, *_ARCHIVE_SOURCES],
                ["tar", "-x", "-C", work],
            )
            if status:
                return status
            status, generated = generate_committed_manifest(root, work, generate)
            if status:
                return status
    except (OSError, LookupError, TypeError, ValueError, RecursionError) as error:
        return diagnose("protocol refresh: stage generated manifest", error)

    try:
        new = json.loads(generated)
        unparsed = len(new["unparsed"])
    except (LookupError, TypeError, ValueError, RecursionError) as error:
        return diagnose("protocol refresh: generated manifest", error)
    if unparsed:
        for diagnostic in new["unparsed"]:
            print(diagnostic, file=sys.stderr)
        return _refuse(f"the generated manifest has {unparsed} unparsed declarations.\n"
                       "Fix tools/protocol-manifest to read them before vendoring — a manifest that\n"
                       "skipped part of the protocol is not a gate.")

    manifest = Path("conformance/protocol.json")
    source = root / "conformance/SOURCE.txt"
    try:
        try:
            old = load_manifest(root / manifest)
        except FileNotFoundError:
            old = {}
        _summarize(old, new)
    except (OSError, AttributeError, LookupError, TypeError, ValueError, RecursionError) as error:
        return diagnose(f"protocol refresh: summarize {manifest}", error)

    try:
        text = source.read_text()
        text = re.sub(r"^commit: .*$", f"commit: {commit}", text, count=1, flags=re.MULTILINE)
        text = re.sub(r"^date: .*$", f"date: {date}", text, count=1, flags=re.MULTILINE)
        digest = hashlib.sha256(generated).hexdigest()
        line = f"protocol.json sha256: {digest}"
        if re.search(r"^protocol\.json sha256:", text, re.MULTILINE):
            text = re.sub(r"^protocol\.json sha256: .*$", line, text, count=1, flags=re.MULTILINE)
        else:
            text = text.replace(f"date: {date}\n", f"date: {date}\n{line}\n", 1)
        provenance = text.encode()
    except (OSError, UnicodeError, re.error) as error:
        return diagnose("protocol refresh: read conformance/SOURCE.txt", error)

    for path, content in ((root / manifest, generated), (source, provenance)):
        try:
            _replace(path, content)
        except OSError as error:
            return diagnose(f"protocol refresh: publish {path.relative_to(root)}", error)

    print()
    print(f"Vendored {manifest} from {commit} ({date}).")
    print("Re-run ./tools/check protocol to confirm the SDKs agree.")
    return 0
