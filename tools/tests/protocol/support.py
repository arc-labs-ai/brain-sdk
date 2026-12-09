"""Shared fixtures and assertions for protocol manifest tests."""

import json
import os
import subprocess
import tempfile
import unittest
from functools import cache
from pathlib import Path

from sdk_tools.shared import SDK_ROOT as SDK

FIXTURES = SDK / "tools/protocol-manifest/tests/fixtures"
PIN = "1fcd9d611632623b817b864d40f5f926f47c5de8"
BASELINE_MEDIAN_SECONDS = 1.196
BASELINE_MAX_RSS_MB = 22.0
MAPS = ("structs", "enums", "opcodes")


def cargo_target_dir():
    target_dir = os.environ.get("CARGO_TARGET_DIR") or "rust/target/protocol-manifest"
    return (SDK / target_dir).resolve()


@cache
def manifest_binary(release=False):
    target = cargo_target_dir()
    command = [
        "cargo", "build", "--quiet", "--locked", "--manifest-path",
        SDK / "tools/protocol-manifest/Cargo.toml", "--target-dir", target,
    ]
    if release:
        command.append("--release")
    subprocess.run(command, check=True)
    return target / ("release" if release else "debug") / "protocol-manifest"


def collect(paths):
    return json.loads(subprocess.check_output([manifest_binary(), *paths]))


def parse_source(source):
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "input.rs"
        path.write_text(source, encoding="utf-8")
        manifest = collect([path])
    manifest["unparsed"] = [
        entry if entry.startswith("input.rs: Rust syntax error: ")
        else entry.removeprefix("input.rs: ")
        for entry in manifest["unparsed"]
    ]
    del manifest["opcodes"]
    return manifest


def assert_syntax_error(test, manifest, filename):
    test.assertEqual(len(manifest["unparsed"]), 1)
    diagnostic = manifest["unparsed"][0]
    test.assertTrue(diagnostic.startswith(f"{filename}: Rust syntax error: "), diagnostic)


def assert_file_isolated(test, manifest, filename, companion):
    assert_syntax_error(test, manifest, filename)
    for key in MAPS:
        test.assertEqual(manifest[key], companion[key], key)


def field(name, rust_type="u32", **serde):
    return {"name": name, "type": rust_type, "serde": serde}


def declaration(*fields, **serde):
    return {"fields": list(fields), "serde": serde}


def example_enum():
    return {
        "encoding": "tagged", "repr": None, "variants": [{"name": "Variant"}],
        "serde": {"rename_all": "snake_case"},
    }


D4_ENUM_VARIANTS = {
    "AttrType": [
        {"name": "Text"},
        {"name": "Number"},
        {"name": "Bool"},
        {"name": "Date"},
        {"name": "Timestamp"},
        {"name": "Enum", "struct": [
            field("variants", "Vec<String>"),
        ]},
        {"name": "Ref", "struct": [
            field("target", "String"),
        ]},
    ],
    "ConditionExpr": [
        {"name": "Atom", "struct": [
            field("field", "Vec<String>"),
            field("op", "ConditionOp"),
            field("value", "ConditionValue"),
        ]},
        {"name": "Matches", "struct": [
            field("field", "Vec<String>"),
            field("regex", "String"),
        ]},
        {"name": "And", "payload": "Box<ConditionExpr>, Box<ConditionExpr>"},
        {"name": "Or", "payload": "Box<ConditionExpr>, Box<ConditionExpr>"},
    ],
    "ObjectTypeDecl": [
        {"name": "Value", "struct": [
            field("value_type", "AttrType"),
        ]},
        {"name": "Entity", "struct": [
            field("entity_type", "String"),
        ]},
        {"name": "Memory"},
        {"name": "Statement"},
        {"name": "Any"},
    ],
    "ParseError": [
        {"name": "Syntax", "struct": [
            field("line", "usize"),
            field("col", "usize"),
            field("message", "String"),
        ]},
        {"name": "InvalidNumber", "struct": [
            field("line", "usize"),
            field("col", "usize"),
            field("value", "String"),
        ]},
        {"name": "InvalidJson", "struct": [
            field("line", "usize"),
            field("col", "usize"),
            field("message", "String"),
        ]},
        {"name": "InvalidDuration", "struct": [
            field("line", "usize"),
            field("col", "usize"),
            field("value", "String"),
        ]},
        {"name": "InvalidCost", "struct": [
            field("line", "usize"),
            field("col", "usize"),
            field("message", "String"),
        ]},
        {"name": "MissingField", "struct": [
            field("line", "usize"),
            field("col", "usize"),
            field("field", "String"),
        ]},
    ],
}


PUBLIC_FROM = "unsupported serde from on public struct"
HELPER_CONVERSION = "serde conversion struct WireFields has its own conversion"
PIN_CONVERSION = (
    "memory.rs: struct MemoryFeedbackRequest: serde conversion struct "
    "MemoryFeedbackRequestFields has its own conversion"
)
EDGE_FIXTURES = "combined-r4-scanner-edge-fixtures"
COMMENT_FIXTURES = "fix-3-probe-files"
COMPANION = FIXTURES / COMMENT_FIXTURES / "valid-companion.rs"


class ProjectionAssertions(unittest.TestCase):
    def assert_projection(self, manifest, structs=None, enums=None, opcodes=None, errors=()):
        self.assertEqual(manifest, {
            "structs": structs or {}, "enums": enums or {},
            "opcodes": opcodes or {}, "unparsed": list(errors),
        })
