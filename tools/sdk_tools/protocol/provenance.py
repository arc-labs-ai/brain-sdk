"""Read the committed-versus-working-tree state recorded beside a baseline."""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from pathlib import Path

from .process import capture


@dataclass(frozen=True)
class Provenance:
    status: str
    commit: str | None
    date: str | None
    digest: str | None = None

    @property
    def is_safe(self) -> bool:
        return self.status == "committed"

    def summary(self, source: Path) -> str:
        commit = self.commit or "unknown commit"
        date = f", date: {self.date}" if self.date else ""
        if self.status == "uncommitted":
            return f"UNCOMMITTED / DIRTY source tree (commit: {commit}{date}; source: {source})"
        if self.status == "committed":
            return f"committed source tree (commit: {commit}{date}; source: {source})"
        return f"UNKNOWN provenance (commit: {commit}{date}; source: {source})"


def read_provenance(path: Path) -> Provenance:
    try:
        text = path.read_text()
    except OSError:
        return Provenance("unknown", None, None)

    commit_match = re.search(r"^commit:\s*(\S+)", text, re.MULTILINE)
    date_match = re.search(r"^date:\s*(\S+)", text, re.MULTILINE)
    digest_match = re.search(r"^protocol\.json sha256:\s*(\S+)", text, re.MULTILINE)
    commit = commit_match.group(1) if commit_match else None
    date = date_match.group(1) if date_match else None
    digest = digest_match.group(1) if digest_match else None
    if commit and ("uncommitted" in commit.lower() or "dirty" in commit.lower()):
        status = "uncommitted"
    elif commit:
        status = "committed"
    else:
        status = "unknown"
    return Provenance(status, commit, date, digest)


def git_checkout_status(root: Path, repo: str, step: str) -> int:
    """Whether ``repo`` (resolved from ``root``) is the top level of a git working tree.

    A clone, a linked worktree and a gitfile checkout all qualify; a missing
    path, a plain directory and a subdirectory of another repository do not.
    Returns 0 for a checkout, git's launch status (126 or 127) when git cannot
    run, and 1 otherwise.
    """
    path = root / repo
    try:
        if not path.is_dir():
            return 1
        expected = path.resolve()
    except (OSError, RuntimeError):
        return 1
    found = capture(root, step, "git", "-C", repo, "rev-parse", "--show-toplevel", quiet=True)
    if found.returncode in (126, 127):
        return found.returncode
    if found.returncode:
        return 1
    toplevel = found.stdout.rstrip(b"\n").decode(errors="replace")
    try:
        return 0 if toplevel and Path(toplevel).resolve() == expected else 1
    except (OSError, RuntimeError):
        return 1


def verify_recorded(provenance: Provenance, root: Path, manifest: Path, repo: str) -> str | None:
    """Refuse a baseline whose recorded digest or commit does not hold.

    The manifest's sha256 must equal the digest recorded beside it, and the
    recorded commit must name a full commit object in the engine checkout at
    ``repo`` (resolved from ``root``). Returns the refusal, or None when both hold.
    """
    if not provenance.digest:
        return "SOURCE.txt records no protocol.json sha256."
    try:
        actual = hashlib.sha256((root / manifest).read_bytes()).hexdigest()
    except OSError as error:
        return f"cannot read {manifest}: {error.strerror or error}"
    if actual != provenance.digest:
        return (f"{manifest} sha256 is {actual}, but SOURCE.txt records {provenance.digest}.\n"
                "Re-vendor: ./tools/check protocol --refresh /path/to/brain-db")
    checkout = git_checkout_status(root, repo, "protocol: inspect engine checkout")
    if checkout in (126, 127):
        return "git is required to look up the recorded commit."
    if checkout:
        return (f"no engine git checkout at '{repo}' to look up commit {provenance.commit}.\n"
                "Set BRAIN_REPO to the brain-db checkout.")
    found = capture(
        root, "protocol: look up recorded commit",
        "git", "-C", repo, "rev-parse", "--verify", "--quiet", f"{provenance.commit}^{{commit}}",
    )
    if found.returncode in (126, 127):
        return "git is required to look up the recorded commit."
    if found.returncode or found.stdout.strip().decode(errors="replace") != provenance.commit:
        return (f"recorded commit {provenance.commit} is not a full commit id in '{repo}'.\n"
                "Fetch the engine repo, or re-vendor from a commit it holds.")
    return None

