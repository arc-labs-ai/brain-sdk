"""Protocol manifest traversal tests."""

import os
import subprocess
import tempfile
import unittest
from pathlib import Path

from .support import (
    FIXTURES,
    PUBLIC_FROM,
    ProjectionAssertions,
    assert_file_isolated,
    collect,
    declaration,
    field,
    manifest_binary,
    parse_source,
)


class ManifestTraversalTests(ProjectionAssertions):
    @unittest.skipUnless(os.name == "posix", "requires Unix stdout descriptors")
    def test_cli_reports_stdout_write_failures(self):
        command = [manifest_binary(), FIXTURES / "declarations/kept-empty-input.rs"]

        with self.subTest(sink="read-only /dev/null"):
            with open(os.devnull, "rb") as sink:
                result = subprocess.run(command, stdout=sink, stderr=subprocess.PIPE, text=True)
            self.assertNotEqual(result.returncode, 0, result.stderr)
            self.assertIn("stdout: ", result.stderr)

        with self.subTest(sink="pipe without a reader"):
            read_fd, write_fd = os.pipe()
            try:
                os.close(read_fd)
                result = subprocess.run(command, stdout=write_fd, stderr=subprocess.PIPE, text=True)
            finally:
                os.close(write_fd)
            self.assertNotEqual(result.returncode, 0, result.stderr)
            self.assertIn("stdout: ", result.stderr)

        with self.subTest(sink="writable /dev/null"):
            result = subprocess.run(
                command, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True,
            )
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_cli_isolates_files_with_unfinished_lexical_spans(self):
        with tempfile.TemporaryDirectory() as directory:
            directory = Path(directory)
            good = directory / "good.rs"
            good.write_text("pub enum Opcode { GOOD = 0x2 }\n", encoding="utf-8")
            expected = {
                "structs": {},
                "enums": {"Opcode": {
                    "encoding": "tagged", "repr": None, "serde": {},
                    "variants": [{"name": "GOOD", "discriminant": 2}],
                }},
                "opcodes": {"GOOD": 2},
            }
            for suffix in ('/* " /* nested */', 'const BROKEN: &str = r#"/*'):
                with self.subTest(suffix=suffix):
                    bad = directory / "bad.rs"
                    bad.write_text(
                        "pub struct Broken {}\npub enum Opcode { BAD = 0x1 }\n" + suffix,
                        encoding="utf-8",
                    )
                    assert_file_isolated(self, collect([bad, good]), "bad.rs", expected)

    def test_inline_modules_project_declarations_and_resolve_unique_helpers(self):
        source = """
mod nested {
    pub struct Visible { pub projected: u32 }
    struct WireFields { wire: String }
}

#[serde(try_from = "WireFields", into = "WireFields")]
pub struct Converted { state: usize }
"""
        visible = declaration(field("projected"))
        self.assertEqual(parse_source(source), {
            "structs": {
                "Visible": visible,
                "Converted": declaration(field("wire", "String")),
            },
            "enums": {},
            "unparsed": [],
        })
        self.assertEqual(parse_source(
            source + "mod other { struct WireFields { duplicate: bool } }"
        ), {
            "structs": {"Visible": visible},
            "enums": {},
            "unparsed": ["struct Converted: cannot resolve serde conversion struct WireFields"],
        })

    def test_opcode_requires_a_nonnegative_explicit_integer(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "input.rs"
            for variant, diagnostic in (
                ("A = -1", "requires a nonnegative integer discriminant"),
                ("A", "requires an explicit integer discriminant"),
            ):
                with self.subTest(variant=variant):
                    path.write_text(f"pub enum Opcode {{ {variant} }}", encoding="utf-8")
                    self.assert_projection(
                        collect([path]), errors=[f"input.rs: enum Opcode: variant A {diagnostic}"],
                    )

    def test_cli_merges_explicit_files_in_argument_order(self):
        with tempfile.TemporaryDirectory() as directory:
            first = Path(directory) / "z.rs"
            second = Path(directory) / "a.rs"
            first.write_text(
                "pub struct Shared { pub first: u32 } "
                "pub enum Choice { First } pub enum Opcode { A = 1 }",
                encoding="utf-8",
            )
            second.write_text(
                "pub struct Shared { pub second: bool } "
                "pub enum Choice { Second } pub enum Opcode { A = 2 }",
                encoding="utf-8",
            )
            self.assert_projection(
                collect([first, second]),
                structs={"Shared": declaration(field("first"))},
                enums={
                    "Choice": {
                        "encoding": "tagged", "repr": None, "serde": {},
                        "variants": [{"name": "First"}],
                    },
                    "Opcode": {
                        "encoding": "tagged", "repr": None, "serde": {},
                        "variants": [{"name": "A", "discriminant": 1}],
                    },
                },
                opcodes={"A": 2},
            )

    def test_cli_sorts_directory_paths_before_merging(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "sub").mkdir()
            (root / "b.rs").write_text(
                '#[serde(from = "Wire")] pub struct B {} '
                'pub struct Shared { pub second: bool }',
                encoding="utf-8",
            )
            (root / "a.rs").write_text(
                '#[serde(from = "Wire")] pub struct A {} '
                'pub struct Shared { pub first: u32 }',
                encoding="utf-8",
            )
            (root / "sub/c.rs").write_text(
                '#[serde(from = "Wire")] pub struct C {}', encoding="utf-8",
            )
            self.assert_projection(
                collect([root]),
                structs={"Shared": declaration(field("first"))},
                errors=[
                    f"a.rs: struct A: {PUBLIC_FROM}",
                    f"b.rs: struct B: {PUBLIC_FROM}",
                    f"c.rs: struct C: {PUBLIC_FROM}",
                ],
            )

    def test_missing_file_exits_nonzero(self):
        path = FIXTURES / "malformed/missing.rs"
        result = subprocess.run([manifest_binary(), path], capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(str(path), result.stderr)

    def test_unsupported_opcode_expression_is_omitted(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "input.rs"
            path.write_text("pub enum Opcode { Bad = 1 << 2 }", encoding="utf-8")
            manifest = collect([path])
        self.assertEqual(len(manifest["unparsed"]), 1)
        self.assertRegex(
            manifest["unparsed"][0],
            r"^input\.rs: enum Opcode: variant Bad has an unsupported discriminant:",
        )
        self.assert_projection(manifest, errors=manifest["unparsed"])

    def test_serde_struct_keeps_private_and_public_wire_fields(self):
        manifest = parse_source(
            """
#[derive(serde::Serialize)]
pub struct Ordinary {
    pub kept: Option<
        Vec<u8>,
    >,
    hidden: u32,
    pub last: u64,
}
"""
        )
        self.assertEqual(
            manifest["structs"],
            {
                "Ordinary": {
                    "serde": {},
                    "fields": [
                        {"name": "kept", "type": "Option< Vec<u8>, >", "serde": {}},
                        {"name": "hidden", "type": "u32", "serde": {}},
                        {"name": "last", "type": "u64", "serde": {}},
                    ],
                }
            },
        )
        self.assertEqual(manifest["unparsed"], [])

    def test_empty_input_and_inline_struct_fields(self):
        cases = (
            ("declarations/kept-empty-input.rs", {}),
            ("declarations/kept-inline-two-fields.rs", {
                "PublicType": declaration(field("recorded"), field("unknown", "u64")),
            }),
        )
        self.assert_struct_fixtures(cases)
