"""Vendor a protocol manifest from committed server sources."""

from __future__ import annotations

import hashlib
import json
import os
import re
import sys
from collections.abc import Callable
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory

from ..shared import load_manifest
from .process import capture, diagnose, pipeline
from .provenance import CheckoutAbsent, CheckoutInspectionFailure, CheckoutLaunchFailure, inspect_checkout

_PROTOCOL_SOURCE = "crates/brain-protocol/src"
_CORE_SOURCE = "crates/brain-core/src"
_CORE_FILES = (
    "time/mod.rs", "nodes/source_context.rs", "nodes/relation.rs", "nodes/assertion.rs",
    "nodes/assertion_derivation/field_path.rs",
)
_ARCHIVE_SOURCES = (_PROTOCOL_SOURCE, *(f"{_CORE_SOURCE}/{path}" for path in _CORE_FILES))
_CORE_STRUCTS = (
    "CivilDateTime", "FactFieldPath", "OpenRelationLabel", "RelationRole", "SourceIdentity", "Span",
    "ZoneOffset",
)
_CORE_ENUMS = ("GenericRelationSlot", "Modality", "Polarity", "TimePoint", "TimePrecision")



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


def generate_committed_manifest(root: Path, archive: Path, generate: Callable) -> tuple[int, bytes]:
    primary = generate(root, archive / _PROTOCOL_SOURCE)
    if primary.returncode:
        return primary.returncode, b""
    core = archive / _CORE_SOURCE
    auxiliary = generate(
        root, *(core / path for path in _CORE_FILES), select=_CORE_STRUCTS + _CORE_ENUMS,
    )
    if auxiliary.returncode:
        return auxiliary.returncode, b""
    manifest = json.loads(primary.stdout)
    supplementary = json.loads(auxiliary.stdout)
    manifest["unparsed"].extend(supplementary["unparsed"])
    for kind, expected in (("structs", _CORE_STRUCTS), ("enums", _CORE_ENUMS)):
        actual = supplementary[kind]
        if set(actual) != set(expected) or actual.keys() & manifest[kind].keys():
            raise ValueError(f"unexpected core {kind} from the producer: {sorted(actual)}")
        manifest[kind].update(actual)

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

    dirty = _git_text(root, git, "status", "--porcelain", "--", _PROTOCOL_SOURCE)
    if isinstance(dirty, int):
        return dirty
    if dirty:
        return _refuse(f"{_PROTOCOL_SOURCE} has uncommitted changes in '{repo}':\n\n"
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
