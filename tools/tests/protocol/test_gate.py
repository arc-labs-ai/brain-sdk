"""Exercise the protocol CLI against staged SDK wire sources."""

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from .support import SDK, cargo_target_dir


def _stage_gate(staged):
    for relative in (
        "tools/check",
        "conformance/SOURCE.txt",
        "conformance/protocol.json",
        "tools/protocol-manifest/Cargo.toml",
        "tools/protocol-manifest/Cargo.lock",
    ):
        destination = staged / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(SDK / relative, destination)
    for relative in ("tools/sdk_tools", "tools/protocol-manifest/src"):
        shutil.copytree(SDK / relative, staged / relative)


def _run_gate(staged):
    return subprocess.run(
        [sys.executable, "tools/check", "protocol", "--strict-provenance"],
        cwd=staged, capture_output=True, text=True,
        env={**os.environ, "CARGO_TARGET_DIR": str(cargo_target_dir())},
    )


class ProtocolGateTests(unittest.TestCase):
    def test_gate_rejects_malformed_nested_serde(self):
        with tempfile.TemporaryDirectory() as directory:
            staged = Path(directory)
            _stage_gate(staged)
            for relative in ("rust/src/wire", "python/src/brain_db_sdk/wire", "typescript/src/wire"):
                shutil.copytree(SDK / relative, staged / relative)

            clean = _run_gate(staged)
            self.assertEqual(clean.returncode, 0, clean.stdout + clean.stderr)
            self.assertEqual(clean.stdout.count("discrepancies: 0"), 3, clean.stdout)
            wire = staged / "rust/src/wire/types.rs"
            source = wire.read_bytes()
            marker = b"pub struct HelloCapabilities {"
            self.assertEqual(source.count(marker), 1)
            attribute = b'#[serde(rename_all(serialize = "camelCase" deserialize = "snake_case"))]'
            mutations = {
                "dto": source.replace(marker, attribute + b"\n" + marker, 1),
                "safe-extern": source + (
                    b'\nunsafe extern "C" { safe fn probe('
                    b'#[cfg_attr(any(), serde(rename = "x" default))] arg: u8); }\n'
                ),
            }
            for case, mutated_source in mutations.items():
                with self.subTest(case=case):
                    wire.write_bytes(mutated_source)
                    result = _run_gate(staged)
                    output = result.stdout + result.stderr
                    self.assertEqual(result.returncode, 1, output)
                    self.assertIn("error: Rust SDK manifest has unparsed declarations", result.stderr)
                    diagnostics = [
                        line for line in result.stderr.splitlines() if "Rust syntax error: " in line
                    ]
                    self.assertEqual(len(diagnostics), 1, output)
                    self.assertTrue(diagnostics[0].startswith("types.rs: Rust syntax error: "), output)
                    for heading in ("Rust SDK vs server", "Python vs Rust SDK", "TypeScript vs Rust SDK"):
                        self.assertNotIn(heading, output)

    def test_gate_rejects_incomplete_sdk_manifest(self):
        with tempfile.TemporaryDirectory() as directory:
            staged = Path(directory)
            _stage_gate(staged)
            malformed = staged / "rust/src/wire/malformed.rs"
            malformed.parent.mkdir(parents=True)
            malformed.write_text('pub struct Leak {}\n#[serde(rename = "broken)]', encoding="utf-8")
            result = _run_gate(staged)
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("error: Rust SDK manifest has unparsed declarations", result.stderr)
        self.assertIn("malformed.rs: Rust syntax error: ", result.stderr)
        for heading in ("Rust SDK vs server", "Python vs Rust SDK", "TypeScript vs Rust SDK"):
            self.assertNotIn(heading, result.stdout + result.stderr)
        for binding in ("python/src/", "typescript/src/"):
            self.assertNotIn(binding, result.stderr)

