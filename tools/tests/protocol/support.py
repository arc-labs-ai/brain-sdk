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
COMPANION = FIXTURES / "malformed/kept-companion-control.rs"


def helper_source(pre, attr='#[serde(from = "Inner")]', post=""):
    return (pre + attr + post + "\nstruct WireFields {\n    recorded: u32,\n}\n"
            '#[serde(try_from = "WireFields", into = "WireFields")]\n'
            "pub struct PublicType {\n    private_state: usize,\n}\n")


def public_source(pre, attr='#[serde(from = "X")]', post="", kw="pub struct"):
    return pre + attr + post + "\n" + kw + " Ordinary {\n    pub incoming: u32,\n}\n"


def ordinary_projection(serde, field_serde=None):
    return {"Ordinary": declaration(field("incoming", **(field_serde or {})), **serde)}


OPCODE_SOURCE = (
    "pub enum Opcode {\n    A = 0x01,\n    /* B = 0x02, */\n    // C = 0x03,\n"
    "    /* /* D = 0x04 */ E = 0x05 */\n    F = 0x06, // '\n}\n"
)


class ProjectionAssertions(unittest.TestCase):
    def assert_projection(self, manifest, structs=None, enums=None, opcodes=None, errors=()):
        self.assertEqual(manifest, {
            "structs": structs or {}, "enums": enums or {},
            "opcodes": opcodes or {}, "unparsed": list(errors),
        })

    def assert_fixture_source(self, name, source):
        path = FIXTURES / name
        self.assertEqual(path.read_bytes(), source.encode("utf-8"))
        return path

    def assert_conversion_refusal(self, path, item, error):
        self.assert_projection(collect([path]), errors=[f"{path.name}: struct {item}: {error}"])

    def assert_conversion_fixtures(self, cases, item, error):
        for name, source in cases.items():
            with self.subTest(path=name):
                path = self.assert_fixture_source(name, source)
                self.assert_conversion_refusal(path, item, error)

    def assert_struct_fixtures(self, cases):
        for name, structs in cases:
            with self.subTest(path=name):
                self.assert_projection(collect([FIXTURES / name]), structs)

    def assert_kept_fixtures(self, cases, projection_key):
        for name, (source, expected) in cases.items():
            with self.subTest(path=name):
                path = self.assert_fixture_source(name, source)
                self.assert_projection(collect([path]), **{projection_key: expected})

    def assert_opcode_fixtures(self, cases):
        for name, source in cases.items():
            with self.subTest(path=name):
                path = self.assert_fixture_source(name, source)
                self.assert_projection(
                    collect([path]), opcodes={"A": 1, "F": 6}, enums={"Opcode": {
                        "encoding": "tagged", "repr": None, "serde": {},
                        "variants": [
                            {"name": "A", "discriminant": 1},
                            {"name": "F", "discriminant": 6},
                        ],
                    }},
                )
