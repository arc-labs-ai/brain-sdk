"""Vendor a protocol manifest from committed server sources."""

from __future__ import annotations

import json
import re
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory

from ..shared import load_manifest

_PROTOCOL_SOURCE = "crates/brain-protocol/src"


def _status(returncode: int) -> int:
    return 128 - returncode if returncode < 0 else returncode


def _refuse(message: str) -> int:
    print(f"error: {message}", file=sys.stderr)
    return 1


def _extract(root: Path, git: list[str], commit: str, work: Path) -> int:
    sys.stdout.flush()
    sys.stderr.flush()
    with subprocess.Popen(
        [*git, "archive", commit, _PROTOCOL_SOURCE], cwd=root, stdout=subprocess.PIPE
    ) as archive:
        assert archive.stdout is not None
        with archive.stdout:
            with subprocess.Popen(["tar", "-x", "-C", work], cwd=root, stdin=archive.stdout) as tar:
                archive.stdout.close()
                tar_status = _status(tar.wait())
        archive_status = _status(archive.wait())
    return tar_status or archive_status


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


def refresh(
    root: Path, repo: str, generate: Callable[[Path, Path], subprocess.CompletedProcess[bytes]]
) -> int:
    if not (root / repo / ".git").is_dir():
        return _refuse(f"no git checkout at '{repo}'.\n"
                       "Pass the path: ./tools/check protocol --refresh /path/to/brain\n"
                       "or set BRAIN_REPO.")
    if not (root / repo / _PROTOCOL_SOURCE).is_dir():
        return _refuse(f"'{repo}' has no {_PROTOCOL_SOURCE} — is that the brain repo?")

    git = ["git", "-C", repo]

    def capture(*args: str) -> subprocess.CompletedProcess[bytes]:
        sys.stdout.flush()
        sys.stderr.flush()
        return subprocess.run([*git, *args], cwd=root, stdout=subprocess.PIPE)

    result = capture("status", "--porcelain", "--", _PROTOCOL_SOURCE)
    if result.returncode:
        return _status(result.returncode)
    dirty = result.stdout.rstrip(b"\n").decode()
    if dirty:
        return _refuse(f"{_PROTOCOL_SOURCE} has uncommitted changes in '{repo}':\n\n"
                       f"{dirty}\n\n"
                       "The manifest is a claim about what the server SHIPS. Commit the protocol\n"
                       "change first, then refresh — that ordering is the point, not a formality.")

    result = capture("rev-parse", "HEAD")
    if result.returncode:
        return _status(result.returncode)
    commit = result.stdout.rstrip(b"\n").decode()
    result = capture("show", "-s", "--format=%cs", commit)
    if result.returncode:
        return _status(result.returncode)
    date = result.stdout.rstrip(b"\n").decode()

    with TemporaryDirectory(prefix="protomanifest.") as directory:
        work = Path(directory)
        status = _extract(root, git, commit, work)
        if status:
            return status
        generated = generate(root, work / _PROTOCOL_SOURCE)
        if generated.returncode:
            return _status(generated.returncode)

    new = json.loads(generated.stdout.decode("utf-8"))
    unparsed = len(new["unparsed"])
    if unparsed:
        return _refuse(f"the generated manifest has {unparsed} unparsed declarations.\n"
                       "Fix tools/protocol-manifest to read them before vendoring — a manifest that\n"
                       "skipped part of the protocol is not a gate.")

    manifest = Path("conformance/protocol.json")
    source = root / "conformance/SOURCE.txt"
    try:
        old = load_manifest(root / manifest)
    except FileNotFoundError:
        old = {"structs": {}, "enums": {}, "opcodes": {}}
    _summarize(old, new)

    text = source.read_text()
    text = re.sub(r"^commit: .*$", f"commit: {commit}", text, count=1, flags=re.M)
    text = re.sub(r"^date: .*$", f"date: {date}", text, count=1, flags=re.M)
    _replace(root / manifest, generated.stdout)
    _replace(source, text.encode())

    print()
    print(f"Vendored {manifest} from {commit} ({date}).")
    print("Re-run ./tools/check protocol to confirm the SDKs agree.")
    return 0
