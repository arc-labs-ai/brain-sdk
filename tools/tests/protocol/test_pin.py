"""Verify protocol manifest output against the pinned source fixture."""

import json
import os
import re
import statistics
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from zipfile import ZipFile

from sdk_tools.protocol.binding_sources import extract_python, extract_typescript
from sdk_tools.protocol.gate import generate
from sdk_tools.protocol.refresh import generate_committed_manifest
from sdk_tools.shared import camel_to_snake

from .support import (
    BASELINE_MAX_RSS_MB,
    BASELINE_MEDIAN_SECONDS,
    FIXTURES,
    PIN,
    PIN_CONVERSION,
    SDK,
    assert_file_isolated,
    collect,
    manifest_binary,
)

PIN_ARCHIVE = Path(__file__).resolve().parents[1] / "fixtures/pinned-brain-protocol.zip"


def archive_pin(directory):
    with ZipFile(PIN_ARCHIVE) as archive:
        archive.extractall(directory)
    return Path(directory) / "pinned-brain-protocol"


class ManifestPinEvidence(unittest.TestCase):
    def assert_pin_conversion(self, manifest):
        self.assertNotIn("MemoryFeedbackRequest", manifest["structs"])
        self.assertEqual(manifest["unparsed"], [PIN_CONVERSION])

    def insert_helper_attribute(self, memory, attribute):
        source = memory.read_bytes()
        marker = b"struct MemoryFeedbackRequestFields {"
        self.assertEqual(source.count(marker), 1)
        memory.write_bytes(source.replace(marker, attribute + b"\n" + marker, 1))

    def test_orphan_in_pin_preserves_other_files(self):
        with tempfile.TemporaryDirectory() as directory:
            tree = archive_pin(directory)
            memory = tree / "ops/memory.rs"
            with memory.open("ab") as sink:
                sink.write(b'\n#[serde(rename = r#"truncated\n')
            companion = collect(sorted(path for path in tree.rglob("*.rs") if path != memory))
            assert_file_isolated(self, collect([tree]), "memory.rs", companion)

    def test_comment_split_pin_refuses_conversion(self):
        with tempfile.TemporaryDirectory() as directory:
            tree = archive_pin(directory)
            self.insert_helper_attribute(
                tree / "ops/memory.rs", b'# /* gap */ [serde(from = "ReviewIncoming")]',
            )
            self.assert_pin_conversion(collect([tree]))

    def test_historical_pin_conversion_manifests(self):
        expected = (FIXTURES / "wire/pin-with-refused-helper-conversion.json").read_bytes()
        conversion = b'#[serde(from = "ReviewIncoming")]'
        nested_conversion_tail = (
            b"\n#[derive(serde::Deserialize)]\n"
            b"struct ReviewIncoming {\n"
            b"    replacement: u32,\n"
            b"}\n\n"
            b"impl From<ReviewIncoming> for MemoryFeedbackRequestFields {\n"
            b"    fn from(_: ReviewIncoming) -> Self {\n"
            b"        Self {\n"
            b"            request_id: [1; 16],\n"
            b"            recall_request_id: None,\n"
            b"            items: Vec::new(),\n"
            b"            act_as: None,\n"
            b"        }\n"
            b"    }\n"
            b"}\n"
        )
        for name, attribute in (
            ("nested-conversion", conversion),
            (
                "quoted-conversion",
                b'#[serde(deny_unknown_fields, from = "ReviewIncoming", rename = "feedback)")]',
            ),
            ("block-comment-balanced", b'/* example: " */\n' + conversion + b'\n// example: "'),
            ("block-comment-control", b'/* example:  */\n' + conversion + b'\n// note'),
            ("block-comment-quoted", b'/* example: " */\n' + conversion + b'\n// note'),
        ):
            with self.subTest(name=name), tempfile.TemporaryDirectory() as directory:
                tree = archive_pin(directory)
                memory = tree / "ops/memory.rs"
                self.insert_helper_attribute(memory, attribute)
                if name == "nested-conversion":
                    with memory.open("ab") as sink:
                        sink.write(nested_conversion_tail)
                output = subprocess.check_output([manifest_binary(), tree])
                self.assert_pin_conversion(json.loads(output))
                self.assertEqual(output, expected)

    def test_envelope_field_sets_match_server(self):
        server = json.loads((SDK / "conformance/protocol.json").read_bytes())["structs"]
        rust = collect([SDK / "rust/src/wire"])["structs"]
        python = extract_python(
            (SDK / "python/src/brain_db_sdk/wire/envelope.py").read_text(encoding="utf-8")
        )["structs"]
        typescript = extract_typescript(
            (SDK / "typescript/src/wire/envelope.ts").read_text(encoding="utf-8")
        )["structs"]

        for server_name, sdk_name in (
            ("RequestEnvelope", "CallOptions"),
            ("ResponseEnvelope", "ResponseEnvelope"),
        ):
            expected = {field["name"] for field in server[server_name]["fields"]}
            for sdk, declarations in (
                ("Rust", rust),
                ("Python", python),
                ("TypeScript", typescript),
            ):
                with self.subTest(sdk=sdk, envelope=server_name):
                    self.assertIn(sdk_name, declarations, f"missing declaration {sdk_name}")
                    actual = {field["name"] for field in declarations[sdk_name]["fields"]}
                    if sdk == "TypeScript":
                        actual = {camel_to_snake(name) for name in actual}
                    self.assertEqual(
                        actual, expected,
                        f"{sdk} {sdk_name} vs {server_name}: "
                        f"missing {sorted(expected - actual)}, extra {sorted(actual - expected)}",
                    )

    def test_pinned_manifest_bytes(self):
        binary = manifest_binary(release=True)
        with tempfile.TemporaryDirectory() as directory:
            source = archive_pin(directory)
            status, generated = generate_committed_manifest(SDK, Path(directory), generate)
            self.assertEqual(status, 0)
            self.assertEqual(generated, (SDK / "conformance/protocol.json").read_bytes())
            self.assertEqual(
                subprocess.check_output([binary, source]),
                (FIXTURES / "wire/pinned-engine-wire.json").read_bytes(),
            )
        self.assertEqual(
            subprocess.check_output([binary, SDK / "rust/src/wire"]),
            (FIXTURES / "wire/expected-sdk-wire.json").read_bytes(),
        )

    def test_clean_pin_resources(self):
        binary = manifest_binary(release=True)
        expected = (FIXTURES / "wire/pinned-engine-wire.json").read_bytes()
        wall_times = []
        rss_samples = []
        with tempfile.TemporaryDirectory() as directory:
            source = archive_pin(directory)
            if sys.platform == "darwin":
                command = ["/usr/bin/time", "-l", binary, source]
                wall_pattern = r"^\s*(\d+(?:\.\d+)?) real\b"
                rss_pattern = r"^\s*(\d+)\s+maximum resident set size$"
                rss_scale = 1
            else:
                command = ["/usr/bin/time", "-f", "%e %M", binary, source]
                wall_pattern = r"^(\d+(?:\.\d+)?) \d+$"
                rss_pattern = r"^\d+(?:\.\d+)? (\d+)$"
                rss_scale = 1024
            for _ in range(3):
                result = subprocess.run(
                    command, capture_output=True, check=True,
                    env={**os.environ, "LC_ALL": "C"},
                )
                self.assertEqual(result.stdout, expected)
                output = result.stderr.decode()
                wall = re.search(wall_pattern, output, re.MULTILINE)
                rss = re.search(rss_pattern, output, re.MULTILINE)
                self.assertIsNotNone(wall, output)
                self.assertIsNotNone(rss, output)
                wall_times.append(float(wall[1]))
                rss_samples.append(int(rss[1]) * rss_scale)
        print(f"Release profile, clean pin {PIN}, command {[str(part) for part in command]}")
        for index, (wall, rss) in enumerate(zip(wall_times, rss_samples), 1):
            print(f"Run {index}: {wall:.3f} s wall, {rss} bytes max RSS")
        maximum = max(rss_samples)
        print(
            f"Median {statistics.median(wall_times):.3f} s, "
            f"max RSS {maximum} bytes ({maximum / 1e6:.1f} MB)"
        )
        print(
            f"Task 176 baseline: {BASELINE_MEDIAN_SECONDS:.3f} s median, "
            f"{BASELINE_MAX_RSS_MB:.1f} MB max RSS",
            flush=True,
        )
