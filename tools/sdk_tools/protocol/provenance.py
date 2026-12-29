"""Read the committed-versus-working-tree state recorded beside a baseline."""

from __future__ import annotations

import errno
import hashlib
import re
import stat
from dataclasses import dataclass
from pathlib import Path
from subprocess import CompletedProcess

from .process import capture, capture_diagnostics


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


@dataclass(frozen=True)
class CheckoutRoot:
    path: Path


@dataclass(frozen=True)
class CheckoutAbsent:
    pass


@dataclass(frozen=True)
class CheckoutLaunchFailure:
    cause: OSError

    @property
    def status(self) -> int:
        return 127 if self.cause.errno == errno.ENOENT else 126


@dataclass(frozen=True)
class CheckoutInspectionFailure:
    cause: Exception | str
    git: CompletedProcess[bytes] | None = None

    @property
    def status(self) -> int:
        return (self.git.returncode if self.git else 0) or 1

    @property
    def diagnostic(self) -> str:
        return str(self.cause) or "Git returned no diagnostic"


def inspect_checkout(
    root: Path, repo: str,
) -> CheckoutRoot | CheckoutAbsent | CheckoutLaunchFailure | CheckoutInspectionFailure:
    """Require Git to resolve the directory as the root of a working tree."""
    path = root / repo
    try:
        if not stat.S_ISDIR(path.stat().st_mode):
            return CheckoutAbsent()
        expected = path.resolve(strict=True)
    except (FileNotFoundError, NotADirectoryError):
        return CheckoutAbsent()
    except (OSError, RuntimeError, ValueError) as error:
        return CheckoutInspectionFailure(error)
    try:
        found = capture_diagnostics(root, "git", "-C", repo, "rev-parse", "--show-toplevel")
    except OSError as error:
        return CheckoutLaunchFailure(error)
    if found.returncode:
        if found.returncode == 128 and re.fullmatch(
            rb"fatal: not a git repository \(or any of the parent directories\): \.git\n"
            rb"|fatal: not a git repository \(or any parent up to mount point [^\n]*\)\n"
            rb"Stopping at filesystem boundary \(GIT_DISCOVERY_ACROSS_FILESYSTEM not set\)\.\n",
            found.stderr,
        ):
            try:
                (expected / ".git").lstat()
            except FileNotFoundError:
                return CheckoutAbsent()
            except OSError as error:
                return CheckoutInspectionFailure(error, found)
        return CheckoutInspectionFailure(found.stderr.decode(errors="replace").rstrip("\n"), found)
    toplevel = found.stdout.rstrip(b"\n").decode(errors="replace")
    if not toplevel:
        return CheckoutInspectionFailure("Git returned an empty checkout root", found)
    try:
        if Path(toplevel).resolve(strict=True) != expected:
            return CheckoutAbsent()
    except (OSError, RuntimeError, ValueError) as error:
        return CheckoutInspectionFailure(error, found)
    return CheckoutRoot(expected)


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
    checkout = inspect_checkout(root, repo)
    if isinstance(checkout, CheckoutLaunchFailure):
        return f"git is required to look up the recorded commit: {checkout.cause}"
    if isinstance(checkout, CheckoutInspectionFailure):
        status = ""
        if checkout.git is not None and checkout.git.returncode != 0:
            status = f" (git exit {checkout.git.returncode})"
        return f"cannot inspect engine checkout '{repo}'{status}: {checkout.diagnostic}"
    if isinstance(checkout, CheckoutAbsent):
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

