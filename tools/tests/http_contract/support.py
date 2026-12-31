"""Build synthetic SDK trees and capture HTTP contract findings."""

from __future__ import annotations

import json
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from sdk_tools.shared import SDK_ROOT

from .fixtures import CONTRACT, PY_CLIENT, PY_TYPES, RUST_CLIENT, RUST_TYPES, TS_CLIENT, TS_TYPES


def build_tree(
    directory: Path,
    contract: dict | None = None,
    rust_client: str = RUST_CLIENT,
    py_client: str = PY_CLIENT,
    ts_client: str = TS_CLIENT,
    source: str = "commit: test-commit+uncommitted (working tree)\ndate: 2026-11-16\n",
) -> Path:
    files = {
        "contract/http-routes.json": json.dumps(contract or CONTRACT, indent=2),
        "rust/src/http/types.rs": RUST_TYPES,
        "rust/src/http/client.rs": rust_client,
        "typescript/src/http/types.ts": TS_TYPES,
        "typescript/src/http/client.ts": ts_client,
        "python/src/brain_db_sdk/http/types.py": PY_TYPES,
        "python/src/brain_db_sdk/http/client.py": py_client,
        "contract/SOURCE.txt": source,
    }
    for rel, body in files.items():
        path = directory / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body)
    return directory


def build_drift_free_tree(directory: Path) -> Path:
    """Build the clean baseline needed to isolate provenance behavior."""
    contract = json.loads(json.dumps(CONTRACT))
    contract["dtos"]["RecallBody"]["fields"] = [
        f for f in contract["dtos"]["RecallBody"]["fields"] if f["name"] != "scope"
    ]
    rust = (
        RUST_TYPES.replace("    pub include_trace: Option<bool>,\n", "")
        .replace("    pub latency_ms: u64,\n", "")
        .replace("    pub count: String,", "    pub count: u32,")
    )
    typescript = (
        TS_TYPES.replace("  includeTrace?: boolean;\n", "")
        .replace("  latencyMs: number;\n", "")
        .replace("  count: string;", "  count: number;")
    )
    python = (
        PY_TYPES.replace("    latency_ms: int = 0\n", "")
        .replace("    count: str\n", "    count: int\n")
    )
    client = (
        PY_CLIENT.replace("        include_trace: Optional[bool] = None,\n", "")
        .replace(
            '            {"query": query, "max_results": max_results, "include_trace": include_trace}\n',
            '            {"query": query, "max_results": max_results}\n',
        )
    )
    root = build_tree(
        directory,
        contract=contract,
        rust_client=RUST_CLIENT,
        py_client=client,
        ts_client=TS_CLIENT,
    )
    (root / "rust/src/http/types.rs").write_text(rust)
    (root / "typescript/src/http/types.ts").write_text(typescript)
    (root / "python/src/brain_db_sdk/http/types.py").write_text(python)
    return root


def run_gate(root: Path, strict: bool = False) -> tuple[int, str]:
    strict_arg = ["--strict-provenance"] if strict else []
    proc = subprocess.run(
        [sys.executable, str(SDK_ROOT / "tools/check"), "http-contract", "--root", str(root), *strict_arg],
        capture_output=True,
        text=True,
    )
    return proc.returncode, proc.stdout + proc.stderr


HEADER = re.compile(r"^(rust|python|typescript)\s+\d+/\d+ routes")
FINDING = re.compile(r"^ {14}(\S+)\s+(\S+ \S+)\s+(request|response)\s+(.*?)\s*$")


def findings(out: str) -> set[tuple[str, str, str, str, str]]:
    """`(language, kind, route, where, detail)` for every reported finding.

    Parsed rather than grepped because the same finding appears once per SDK,
    word for word. Collapsing the three into one set — which is what a plain
    substring search over the output does — hides the single most useful
    signal in the report: whether one SDK is adrift or all three are, which is
    the difference between a client bug and a stale contract.
    """
    out_rows = set()
    lang = ""
    for line in out.splitlines():
        head = HEADER.match(line)
        if head:
            lang = head.group(1)
            continue
        row = FINDING.match(line)
        if row and lang:
            out_rows.add((lang, row.group(1), row.group(2), row.group(3), row.group(4)))
    return out_rows


class FixtureCase(unittest.TestCase):
    """One run of the gate over the synthetic tree, shared by the assertions."""

    LANGS = ("rust", "python", "typescript")

    @classmethod
    def setUpClass(cls) -> None:
        cls._tmp = tempfile.TemporaryDirectory()
        root = build_tree(Path(cls._tmp.name))
        cls.code, cls.out = run_gate(root)
        cls.found = findings(cls.out)

    @classmethod
    def tearDownClass(cls) -> None:
        cls._tmp.cleanup()

    def assert_every_sdk(self, kind: str, route: str, where: str, detail: str) -> None:
        for lang in self.LANGS:
            self.assertIn(
                (lang, kind, route, where, detail),
                self.found,
                f"{lang} did not report {kind} {route} {where} {detail}\n{self.out}",
            )

    def fields_named(self, name: str) -> set:
        """Return findings whose detail names the field."""
        return {f for f in self.found if f[4] == name or f[4].startswith(name + ":")}
