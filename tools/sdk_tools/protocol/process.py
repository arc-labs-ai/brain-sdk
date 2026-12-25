"""Launch protocol tools with inherited diagnostics and shell exit statuses."""

from __future__ import annotations

import errno
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import BinaryIO, Union

Command = Sequence[Union[str, Path]]


def diagnose(step: str, cause: str | Exception) -> int:
    sys.stdout.flush()
    detail = str(cause).replace("\r", r"\r").replace("\n", r"\n")
    print(f"{step}: {detail}", file=sys.stderr, flush=True)
    return 1


def _status(returncode: int) -> int:
    return 128 - returncode if returncode < 0 else returncode


def _launch(root: Path, step: str, command: Command, **streams) -> subprocess.Popen[bytes] | int:
    sys.stdout.flush()
    sys.stderr.flush()
    try:
        return subprocess.Popen(command, cwd=root, **streams)
    except OSError as error:
        missing = error.errno == errno.ENOENT
        cause = "not found" if missing else error.strerror
        diagnose(step, f"{command[0]} {cause}")
        return 127 if missing else 126


def capture(
    root: Path, step: str, *command: str | Path, quiet: bool = False,
) -> subprocess.CompletedProcess[bytes]:
    """Run ``command`` from ``root`` with stdout captured; ``quiet`` discards its stderr."""
    streams = {"stdout": subprocess.PIPE}
    if quiet:
        streams["stderr"] = subprocess.DEVNULL
    child = _launch(root, step, command, **streams)
    if isinstance(child, int):
        return subprocess.CompletedProcess(command, child, b"")
    with child:
        output, _ = child.communicate()
        return subprocess.CompletedProcess(command, _status(child.returncode), output)


def _consume(root: Path, step: str, command: Command, pipe: BinaryIO | None) -> int:
    try:
        child = _launch(root, step, command, stdin=subprocess.DEVNULL if pipe is None else pipe)
    finally:
        if pipe is not None:
            pipe.close()
    if isinstance(child, int):
        return child
    with child:
        return _status(child.wait())


def pipeline(root: Path, step: str, producer: Command, consumer: Command) -> int:
    first = _launch(root, step, producer, stdout=subprocess.PIPE)
    if isinstance(first, int):
        return _consume(root, step, consumer, None) or first
    with first:
        second = _consume(root, step, consumer, first.stdout)
        first_status = _status(first.wait())
    return second or first_status
