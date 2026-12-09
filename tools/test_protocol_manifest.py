"""Regression tests for protocol manifest extraction."""

import json
import os
import re
import shutil
import statistics
import subprocess
import tempfile
import unittest
from functools import cache
from pathlib import Path

SDK = Path(__file__).resolve().parents[1]
FIXTURES = SDK / "tools/protocol-manifest/tests/fixtures"
PIN = "1fcd9d611632623b817b864d40f5f926f47c5de8"
BASELINE_MEDIAN_SECONDS = 1.196
BASELINE_MAX_RSS_MB = 22.0
MAPS = ("structs", "enums", "opcodes")


@cache
def manifest_binary(release=False):
    target_dir = os.environ.get("CARGO_TARGET_DIR") or "rust/target/protocol-manifest"
    target = (SDK / target_dir).resolve()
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


class ConversionStructTests(unittest.TestCase):
    def test_resolves_the_serialized_fields_under_the_public_name(self):
        manifest = parse_source(
            """
#[derive(serde::Serialize, serde::Deserialize)]
#[serde(
    try_from = "WireFields",
    into = "WireFields"
)]
pub struct PublicType {
    private_state: usize,
}

#[derive(serde::Serialize, serde::Deserialize)]
#[serde(rename_all = "camelCase")]
struct WireFields {
    #[serde(
        with = "crate::cbor::opt_byte_array16",
        default,
        skip_serializing_if = "Option::is_none"
    )]
    optional_id: Option<WireUuid>,
    recorded: u32,
}

#[derive(thiserror::Error)]
pub enum BoundError {
    #[error(
        "too many records"
    )]
    TooMany { count: usize },
}
"""
        )
        self.assertEqual(manifest["unparsed"], [])
        self.assertEqual(
            manifest["structs"],
            {
                "PublicType": {
                    "serde": {"rename_all": "camelCase"},
                    "fields": [
                        {
                            "name": "optional_id",
                            "type": "Option<[u8; 16]>",
                            "serde": {
                                "with": "opt_byte_array16",
                                "default": True,
                                "skip_serializing_if": "Option::is_none",
                            },
                        },
                        {"name": "recorded", "type": "u32", "serde": {}},
                    ],
                }
            },
        )
        self.assertEqual(
            manifest["enums"]["BoundError"]["variants"],
            [
                {
                    "name": "TooMany",
                    "struct": [{"name": "count", "type": "usize", "serde": {}}],
                }
            ],
        )

    def test_refuses_an_unresolved_conversion_struct(self):
        manifest = parse_source(
            """
#[serde(try_from = "MissingFields", into = "MissingFields")]
pub struct PublicType {
    private_state: usize,
}
"""
        )
        self.assertEqual(manifest["structs"], {})
        self.assertEqual(
            manifest["unparsed"],
            ["struct PublicType: cannot resolve serde conversion struct MissingFields"],
        )

    def test_refuses_different_read_and_write_structs(self):
        manifest = parse_source(
            """
#[serde(try_from = "InputFields", into = "OutputFields")]
pub struct PublicType {
    private_state: usize,
}
"""
        )
        self.assertEqual(manifest["structs"], {})
        self.assertEqual(
            manifest["unparsed"],
            ["struct PublicType: serde try_from and into must name the same local struct"],
        )

    def test_refuses_ambiguous_or_nested_conversion_structs(self):
        wrapper = """
#[serde(try_from = "WireFields", into = "WireFields")]
pub struct PublicType {
    private_state: usize,
}
"""
        cases = (
            (
                "ambiguous helper",
                "struct WireFields {}\nstruct WireFields {}\n",
                "cannot resolve serde conversion struct WireFields",
            ),
            (
                "nested matched pair",
                '#[serde(try_from = "Inner", into = "Inner")]\nstruct WireFields {}\n',
                "serde conversion struct WireFields has its own conversion",
            ),
            (
                "nested from",
                '#[serde(from = "Inner")]\nstruct WireFields {}\n',
                "serde conversion struct WireFields has its own conversion",
            ),
            (
                "blank line before helper",
                '#[serde(try_from = "Inner")]\n\nstruct WireFields {}\n',
                "serde conversion struct WireFields has its own conversion",
            ),
            (
                "first argument on opening line",
                '#[serde(try_from = "Inner",\n    into = "Inner"\n)]\nstruct WireFields {}\n',
                "serde conversion struct WireFields has its own conversion",
            ),
            (
                "closing delimiter inside a quoted argument",
                '#[serde(\n    rename = "a)]b",\n    from = "Inner"\n)]\n'
                "struct WireFields {\n    recorded: u32,\n}\n",
                "serde conversion struct WireFields has its own conversion",
            ),
        )
        for layout, source, diagnostic in cases:
            with self.subTest(layout=layout):
                manifest = parse_source(wrapper + source)
                self.assertEqual(manifest["structs"], {})
                self.assertEqual(manifest["unparsed"], [f"struct PublicType: {diagnostic}"])

    def test_refuses_public_from_without_affecting_the_next_item(self):
        for args in ('from = "WireFields"', 'from = "WireFields", into = "WireFields"'):
            with self.subTest(args=args):
                manifest = parse_source(
                    f"""
#[serde({args})]
pub struct PublicType {{
    pub recorded: u32,
}}

pub struct Ordinary {{}}

struct WireFields {{}}
"""
                )
                self.assertEqual(manifest["structs"], {"Ordinary": {"fields": [], "serde": {}}})
                self.assertEqual(
                    manifest["unparsed"],
                    ["struct PublicType: unsupported serde from on public struct"],
                )

    def test_flags_a_truncated_conversion_field(self):
        manifest = parse_source(
            """
#[serde(try_from = "WireFields", into = "WireFields")]
pub struct PublicType {
    private_state: usize,
}

struct WireFields {
    unfinished: Vec<
}
"""
        )
        self.assertEqual(manifest["structs"], {})
        self.assertEqual(manifest["enums"], {})
        assert_syntax_error(self, manifest, "input.rs")

    def test_refuses_helper_conversions_after_quoted_parentheses(self):
        wrapper = """
#[serde(try_from = "WireFields", into = "WireFields")]
pub struct PublicType {
    private_state: usize,
}
"""
        for attribute in (
            r'#[serde(rename = "wire\")", from = "Inner")]',
            '#[serde(rename = "wire)",\n    try_from = "Inner"\n)]',
        ):
            with self.subTest(attribute=attribute):
                manifest = parse_source(wrapper + attribute + "\nstruct WireFields {}\n")
                self.assertEqual(manifest["structs"], {})
                self.assertEqual(
                    manifest["unparsed"],
                    ["struct PublicType: serde conversion struct WireFields has its own conversion"],
                )

    def test_refuses_public_from_after_quoted_parenthesis(self):
        manifest = parse_source(
            """
#[serde(rename = "wire)", from = "WireFields")]
pub struct PublicType {
    pub incoming: u32,
}
struct WireFields {}
"""
        )
        self.assertEqual(manifest["structs"], {})
        self.assertEqual(
            manifest["unparsed"],
            ["struct PublicType: unsupported serde from on public struct"],
        )

    def test_preserves_literal_metadata_and_ignores_nested_arguments(self):
        manifest = parse_source(
            r'''
#[serde(rename = "wire, from = \"Inner\"", rename_all(serialize = "camelCase", deserialize = "snake_case"), default)]
pub struct Ordinary {
    pub incoming: u32,
}

#[serde(try_from = "WireFields", into = "WireFields")]
pub struct PublicType {
    private_state: usize,
}
#[serde(rename = "helper, from = Inner")]
struct WireFields {
    recorded: u32,
}
'''
        )
        self.assertEqual(
            manifest["structs"],
            {
                "Ordinary": {
                    "fields": [{"name": "incoming", "type": "u32", "serde": {}}],
                    "serde": {"rename": 'wire, from = "Inner"', "default": True},
                },
                "PublicType": {
                    "fields": [{"name": "recorded", "type": "u32", "serde": {}}],
                    "serde": {"rename": "helper, from = Inner"},
                },
            },
        )
        self.assertEqual(manifest["unparsed"], [])

    def test_ignores_serde_syntax_in_a_non_serde_attribute(self):
        manifest = parse_source(
            r'''
#[doc = "Example \"syntax\": #[serde(from)]"]
pub struct PublicType {
    #[doc = "Example: #[serde(skip)]"]
    #[serde(rename = "wire")]
    pub incoming: u32,
}
'''
        )
        self.assertEqual(
            manifest["structs"],
            {
                "PublicType": {
                    "fields": [
                        {"name": "incoming", "type": "u32", "serde": {"rename": "wire"}}
                    ],
                    "serde": {},
                }
            },
        )
        self.assertEqual(manifest["unparsed"], [])


    def test_same_line_serde_attributes(self):
        manifest = parse_source("""
#[derive(Deserialize)] #[serde(from = "WireFields")]
pub struct PublicFrom {}

#[serde(try_from = "WireFields", into = "WireFields")]
pub struct HelperFrom {}
#[serde(rename = "helper")] #[serde(from = "Inner")]
struct WireFields {}

pub struct Ordinary {
    #[serde(rename = "wire")] #[serde(skip)]
    pub incoming: u32,
}

#[derive(Serialize)] #[serde(rename_all = "snake_case")]
pub enum Example {
    Variant,
}
""")
        self.assertEqual(manifest, {
            "structs": {
                "Ordinary": {
                    "fields": [
                        {"name": "incoming", "type": "u32", "serde": {"rename": "wire", "skip": True}}
                    ],
                    "serde": {},
                },
            },
            "enums": {
                "Example": {
                    "variants": [{"name": "Variant"}],
                    "repr": None,
                    "encoding": "tagged",
                    "serde": {"rename_all": "snake_case"},
                },
            },
            "unparsed": [
                "struct PublicFrom: unsupported serde from on public struct",
                "struct HelperFrom: serde conversion struct WireFields has its own conversion",
            ],
        })

    def test_raw_serde_literals(self):
        for literal, rename in (
            (r'r"wire, from = Inner\"', "wire, from = Inner\\"),
            ('r##"wire")]"#, from = Inner"##', 'wire")]"#, from = Inner'),
        ):
            with self.subTest(literal=literal):
                manifest = parse_source(f"""
#[serde(rename = {literal})]
pub struct Ordinary {{
    pub incoming: u32,
}}

#[serde(rename = {literal}, from = "WireFields")]
pub struct PublicFrom {{}}

#[serde(try_from = r"WireFields", into = r#"WireFields"#)]
pub struct HelperFrom {{}}
#[serde(rename = {literal}, from = "Inner")]
struct WireFields {{}}
""")
                self.assertEqual(manifest, {
                    "structs": {
                        "Ordinary": {
                            "fields": [{"name": "incoming", "type": "u32", "serde": {}}],
                            "serde": {"rename": rename},
                        },
                    },
                    "enums": {},
                    "unparsed": [
                        "struct PublicFrom: unsupported serde from on public struct",
                        "struct HelperFrom: serde conversion struct WireFields has its own conversion",
                    ],
                })

    def test_unterminated_serde_attribute_omits_its_file(self):
        for source in (
            '#[serde(rename = "a)]\npub struct PublicType {}',
            '#[serde(\n    rename = "a)]\npub struct PublicType {}',
            '#[serde(rename = r#"a)]\npub enum Example {}',
            'pub struct PublicType {\n    #[serde(rename = "a)]\n    pub incoming: u32,\n}',
            '#[serde(try_from = "WireFields", into = "WireFields")]\npub struct PublicType {}\n'
            '#[serde(rename = r#"a)]\n#[serde(from = "Inner")]\nstruct WireFields {}',
        ):
            with self.subTest(source=source):
                manifest = parse_source(source)
                self.assertEqual(manifest["structs"], {})
                self.assertEqual(manifest["enums"], {})
                assert_syntax_error(self, manifest, "input.rs")

    def test_char_and_byte_literals_preserve_comment_stripping(self):
        helper_conversion = """
const Q: char = '"';
#[serde(from = "Inner")]
// note
struct WireFields {
    recorded: u32,
}
#[serde(try_from = "WireFields", into = "WireFields")]
pub struct PublicType {}
"""
        self.assertEqual(parse_source(helper_conversion), {
            "structs": {},
            "enums": {},
            "unparsed": ["struct PublicType: serde conversion struct WireFields has its own conversion"],
        })

        valid_public = """
const Q: u8 = b'"';
#[derive(serde::Serialize)]
#[serde(rename = "wire")]
// #[serde(from = "X")]
pub struct PublicType {
    pub incoming: u32,
}
"""
        self.assertEqual(parse_source(valid_public), {
            "structs": {
                "PublicType": {
                    "fields": [{"name": "incoming", "type": "u32", "serde": {}}],
                    "serde": {"rename": "wire"},
                },
            },
            "enums": {},
            "unparsed": [],
        })

    def test_ordinary_struct_keeps_public_fields_across_continuation_lines(self):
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
                        {"name": "last", "type": "u64", "serde": {}},
                    ],
                }
            },
        )
        self.assertEqual(manifest["unparsed"], ["struct Ordinary: hidden: u32,"])


class ManifestCliRegressions(unittest.TestCase):
    @unittest.skipUnless(os.name == "posix", "requires Unix stdout descriptors")
    def test_cli_reports_stdout_write_failures(self):
        command = [manifest_binary(), FIXTURES / "combined-r1/failure-inputs/blank.rs"]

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

    def test_multiline_comment_preserves_field_line_boundary(self):
        cases = (
            ("field", "pub b: u32,", {}),
            ("field attribute", '#[serde(rename = "w")]\n    pub b: u32,', {"rename": "w"}),
        )
        for name, continuation, field_serde in cases:
            with self.subTest(name=name):
                manifest = parse_source(f"""
pub struct Ordinary {{
    pub a: u32, /* note
    */ {continuation}
}}
""")
                self.assertEqual(manifest, {
                    "structs": {
                        "Ordinary": {
                            "fields": [
                                {"name": "a", "type": "u32", "serde": {}},
                                {"name": "b", "type": "u32", "serde": field_serde},
                            ],
                            "serde": {},
                        },
                    },
                    "enums": {},
                    "unparsed": [],
                })

    def test_quoted_comments_preserve_public_and_helper_refusals(self):
        manifest = parse_source("""
/* " */
#[serde(from = "Incoming")]
// "
pub struct PublicFrom {}

/* " */
#[serde(from = "Incoming")]
// "
struct WireFields {}

#[serde(try_from = "WireFields", into = "WireFields")]
pub struct HelperFrom {}
""")
        self.assertEqual(manifest, {
            "structs": {},
            "enums": {},
            "unparsed": [
                "struct PublicFrom: unsupported serde from on public struct",
                "struct HelperFrom: serde conversion struct WireFields has its own conversion",
            ],
        })

    def test_nested_multiline_comments_preserve_metadata(self):
        manifest = parse_source("""
/* " // /* nested */
pub struct Ignored {}
#[serde(from = "Ignored")]
*/
#[serde(rename = "container")]
/* " */ // "
pub struct Ordinary {
    #[derive(Any)] #[serde(
        rename /* " */ = /* #[serde(skip)] */ "field"
    )]
    /* #[serde(skip)] */ // "
    pub incoming: u32,
}

#[/* comment */ serde /* comment */ (rename_all = "snake_case")]
/* " */ // "
pub enum Example {
    Variant,
}
""")
        self.assertEqual(manifest, {
            "structs": {
                "Ordinary": {
                    "fields": [{"name": "incoming", "type": "u32", "serde": {"rename": "field"}}],
                    "serde": {"rename": "container"},
                },
            },
            "enums": {
                "Example": {
                    "encoding": "tagged",
                    "repr": None,
                    "serde": {"rename_all": "snake_case"},
                    "variants": [{"name": "Variant"}],
                },
            },
            "unparsed": [],
        })

    def test_line_comment_cannot_open_a_block_comment(self):
        manifest = parse_source("""
 // /* "
#[serde(from = "Incoming")]
pub struct PublicFrom {}
""")
        self.assertEqual(manifest, {
            "structs": {},
            "enums": {},
            "unparsed": ["struct PublicFrom: unsupported serde from on public struct"],
        })

    def test_literals_keep_comment_spellings_and_delimiters(self):
        manifest = parse_source(r"""
const BYTE: u8 = b'/';
const CHAR: char = '"';
const BYTES: &[u8] = br#"// /* ") ] */"#;
const FAKE: &str = "pub struct Fake {}";
#[serde(rename = r##"/* #[serde(from = "Fake")] */ // "# } )]"##)]
pub struct Ordinary {
    #[serde(rename = "escaped \" // /*")]
    pub incoming: u32,
}
""")
        self.assertEqual(manifest, {
            "structs": {
                "Ordinary": {
                    "fields": [{
                        "name": "incoming",
                        "type": "u32",
                        "serde": {"rename": 'escaped " // /*'},
                    }],
                    "serde": {"rename": '/* #[serde(from = "Fake")] */ // "# } )]'},
                },
            },
            "enums": {},
            "unparsed": [],
        })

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

    def assert_projection(self, manifest, structs=None, enums=None, opcodes=None, errors=()):
        self.assertEqual(manifest, {
            "structs": structs or {}, "enums": enums or {},
            "opcodes": opcodes or {}, "unparsed": list(errors),
        })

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

    def test_lifetime_fixtures(self):
        for path, fields in (
            ("combined-r4-unicode-lifetime.rs", [field("incoming", "&'℘ str")]),
            ("mangu-r4/lifetime-forms.rs", [
                field("incoming", "&'a str"), field("raw", "&'r#fn str"),
                field("under", "&'_x9 [u8]"), field("ch", "char"),
            ]),
        ):
            with self.subTest(path=path):
                self.assert_projection(collect([FIXTURES / path]), {"Ordinary": declaration(*fields)})

    def test_separated_metadata(self):
        self.assert_projection(
            collect([FIXTURES / EDGE_FIXTURES / "separated-metadata.rs"]),
            {"Ordinary": declaration(field("incoming", rename="wire"), rename="container")},
            {"Example": example_enum()},
        )

    def test_conversion_refusal_fixtures(self):
        cases = (
            (f"{EDGE_FIXTURES}/separated-public.rs", "Ordinary", PUBLIC_FROM),
            (f"{EDGE_FIXTURES}/attached-zero-gap-control.rs", "Ordinary", PUBLIC_FROM),
            (f"{EDGE_FIXTURES}/separated-helper.rs", "Ordinary",
             "serde conversion struct Fields has its own conversion"),
            ("changu-r4-lexer-probe/realistic.rs", "Ordinary", PUBLIC_FROM),
            ("combined-r1/failure-inputs/missing-conversion.rs", "PublicType",
             "cannot resolve serde conversion struct WireFields"),
            ("combined-r1/failure-inputs/nested-try-from.rs", "PublicType", HELPER_CONVERSION),
            ("combined-r1/failure-inputs/nested-from.rs", "PublicType", HELPER_CONVERSION),
            ("mangu-r1/helper-from.rs", "PublicType",
             "serde conversion struct PublicFields has its own conversion"),
            ("mangu-r1/public-from.rs", "PublicOnlyFrom", PUBLIC_FROM),
            ("changu-r1/public-from.rs", "Pub", PUBLIC_FROM),
            ("nested-try-from-blank-line.rs", "PublicType", HELPER_CONVERSION),
            ("nested-try-from-multiline.rs", "PublicType", HELPER_CONVERSION),
            ("combined-r2-hidden-helper-from.rs", "PublicType", HELPER_CONVERSION),
            ("combined-r2-hidden-helper-from-control.rs", "PublicType", HELPER_CONVERSION),
            ("combined-r2-hidden-helper-wrapped-try-from.rs", "PublicType", HELPER_CONVERSION),
            ("combined-r2-hidden-public-from.rs", "PublicType", PUBLIC_FROM),
            ("combined-r3-block-control-helper.rs", "PublicType", HELPER_CONVERSION),
            ("combined-r3-block-quote-helper.rs", "PublicType", HELPER_CONVERSION),
            ("combined-r3-block-quote-public-balanced.rs", "Ordinary", PUBLIC_FROM),
            ("combined-r3-block-quote-required-public.rs", "Ordinary", PUBLIC_FROM),
            ("combined-r3-multiline-with-spaces.rs", "Ordinary", PUBLIC_FROM),
            ("combined-r3-non-serde-multiline-line-boundary.rs", "Ordinary", PUBLIC_FROM),
        )
        for relative, item, error in cases:
            with self.subTest(path=relative):
                path = FIXTURES / relative
                self.assert_projection(
                    collect([path]), errors=[f"{path.name}: struct {item}: {error}"],
                )

    def test_projection_fixtures(self):
        cases = (
            ("changu-r4-lexer-probe/realistic-control.rs",
             {"Plain": declaration(field("incoming", rename="wire"))}),
            ("combined-r1/failure-inputs/blank.rs", {}),
            ("combined-r1/failure-inputs/inline-two-fields.rs", {
                "PublicType": declaration(field("recorded"), field("unknown", "u64")),
            }),
            ("combined-r2-quoted-helper-false-from.rs", {
                "PublicType": declaration(field("recorded"), rename="wire, from = Inner"),
            }),
            ("combined-r2-quoted-public-false-from.rs", {
                "PublicType": declaration(field("incoming"), rename="wire, from = Inner"),
            }),
            ("combined-r2-quoted-public-false-from-control.rs", {
                "PublicType": declaration(field("incoming"), rename="wire from = Inner"),
            }),
            ("standalone-doc-false-from.rs", {"PublicType": declaration(field("incoming"))}),
            ("combined-r3-block-control-public.rs",
             {"Ordinary": declaration(field("incoming"), rename="wire")}),
            ("combined-r3-block-quote-public.rs",
             {"Ordinary": declaration(field("incoming"), rename="wire")}),
            ("combined-r3-block-quote-field.rs",
             {"Ordinary": declaration(field("incoming", rename="wire"))}),
            ("combined-r3-block-quote-field-balanced.rs",
             {"Ordinary": declaration(field("incoming", rename="wire"))}),
            ("combined-r3-split-multiline-doc.rs", {"Ordinary": declaration(field("incoming"))}),
        )
        for relative, structs in cases:
            with self.subTest(path=relative):
                self.assert_projection(collect([FIXTURES / relative]), structs)
        for name in ("combined-r3-block-quote-enum.rs", "combined-r3-block-quote-enum-balanced.rs"):
            with self.subTest(path=name):
                self.assert_projection(collect([FIXTURES / name]), enums={"Example": example_enum()})

    def test_malformed_fixtures_preserve_companion(self):
        paths = [
            FIXTURES / EDGE_FIXTURES / name
            for name in ("orphan-serde.rs", "orphan-serde-control.rs", "inside-enum-variant.rs")
        ]
        paths += [
            FIXTURES / "combined-r1/failure-inputs/truncated.rs",
            FIXTURES / COMMENT_FIXTURES / "refuse-helper-doc-block.rs",
        ]
        for pattern in ("unterminated-*.rs", "serde-unterminated-*.rs"):
            matches = sorted((FIXTURES / COMMENT_FIXTURES).glob(pattern))
            self.assertTrue(matches, pattern)
            paths.extend(matches)
        companion = collect([COMPANION])
        for path in paths:
            with self.subTest(path=path.name):
                assert_file_isolated(self, collect([path, COMPANION]), path.name, companion)

    def test_missing_file_exits_nonzero(self):
        path = FIXTURES / EDGE_FIXTURES / "missing.rs"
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

    def test_malformed_serde_arguments_omit_the_file(self):
        manifest = parse_source('#[serde(rename = "x" default)] pub struct Broken {}')
        self.assertEqual(manifest["structs"], {})
        self.assertEqual(manifest["enums"], {})
        assert_syntax_error(self, manifest, "input.rs")

    def test_malformed_serde_isolates_the_file(self):
        cases = {
            "outer": '#[serde(rename = "x" default)] pub struct Broken {}',
            "nested": '#[serde(rename_all(serialize = "x" deserialize = "y"))] '
                      'pub struct Broken {}',
            "private": '#[serde(from = )] struct Hidden {}',
            "conditional": '#[cfg_attr(any(), serde(rename = "x" default))] '
                           'pub struct Broken {}',
            "boolean-conditional": '#[cfg_attr(true, serde(rename = "x" default))] '
                                   'pub struct Broken {}',
            "empty-predicate": '#[cfg_attr(, derive(Debug))] pub struct Broken {}',
            "missing-predicate-comma": '#[cfg_attr(true)] pub struct Broken {}',
            "nested-conditional": '#[cfg_attr(any(), cfg_attr(all(), serde(from = )))] '
                                  'pub struct Broken {}',
            "later-conditional": '#[cfg_attr(any(), serde(rename = "x"), '
                                 'cfg_attr(all(), serde(rename = "y" default)))] '
                                 'pub struct Broken {}',
            "parameter": '#[allow(unused)] fn local(#[serde(rename = "x" default)] arg: u8) {}',
            "module": 'mod inline { #![serde(from = )] }',
            "field": 'pub struct Broken { #[serde(from = )] pub value: u8 }',
            "variant": 'pub enum Broken { #[serde(from = )] Value }',
            "foreign-plain": 'unsafe extern "C" { #[serde(from = )] fn local(); }',
            "foreign-safe": 'unsafe extern "C" { #[serde(from = )] safe fn local(); }',
            "foreign-safe-static": 'unsafe extern "C" { #[serde(from = )] safe static LOCAL: u8; }',
            "foreign-safe-conditional": 'unsafe extern "C" { '
                                        '#[cfg_attr(any(), serde(rename = "x"), serde(from = ))] '
                                        'safe fn local(); }',
            "foreign-plain-parameter": 'unsafe extern "C" { pub fn local('
                                       '#[cfg_attr(any(), serde(from = ))] arg: u8); }',
            "foreign-safe-parameter": 'unsafe extern "C" { pub safe fn local('
                                      '#[cfg_attr(any(), serde(from = ))] arg: u8); }',
            "foreign-safe-static-type": 'unsafe extern "C" { '
                                        'safe static LOCAL: fn(#[serde(from = )] u8); }',
            "declarative-macro": '#[serde(from = )] pub macro local() {}',
            "verbatim-item": 'fn local(#[serde(from = )] arg: u8);',
            "verbatim-trait-item": 'trait Local { pub fn local(#[serde(from = )] arg: u8); }',
            "verbatim-impl-item": 'impl Leak { fn local(#[serde(from = )] arg: u8); }',
            "verbatim-expr": 'fn local() { become { #[serde(from = )] fn nested() {} }; }',
            "verbatim-pattern": 'fn local() { let box Local { #[serde(from = )] field } = value; }',
            "verbatim-type": 'struct Local { nested: struct { #[serde(from = )] field: u8 } }',
            "verbatim-type-bound": 'fn local<T: const Trait<{ '
                                   '#[serde(from = )] fn nested() {} 1 }>>() {}',
            "verbatim-use": '#[serde(from = )] use {::core::fmt};',
        }
        contributions = "pub struct Leak {} pub enum Opcode { Leaked = 91 }"
        companion = collect([COMPANION])
        self.assertEqual(companion["unparsed"], [])
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "input.rs"
            path.write_text(contributions + """
#[cfg_attr(any(), unrelated(tokens without commas))]
pub struct Opaque {}
#[cfg_attr(true, derive(Debug))]
pub struct T { pub a: u8 }
#[cfg_attr(true, derive(Debug))]
struct Hidden { a: u8 }
#[cfg_attr(true, allow(dead_code))]
fn local() {}
opaque!(#[serde(from = )]);
pub macro local_macro() { #[serde(from = )] }
unsafe extern "C" {
    #[allow(dead_code)]
    pub safe fn local_safe(#[allow(unused)] arg: u8);
    safe static LOCAL: u8;
    unsafe static UNSAFE_LOCAL: u8;
}
fn empty_statement() { ; }
use {::core::fmt};
const TEXT: &str = r#"#[serde(from = )]"#;
// #[serde(from = )]
""", encoding="utf-8")
            control = collect([path, COMPANION])
            self.assertEqual(control["unparsed"], [])
            self.assertEqual(set(control["structs"]), set(companion["structs"]) | {
                "Leak", "Opaque", "T",
            })
            for key in MAPS:
                self.assertNotEqual(control[key], companion[key], key)

            for case, malformed in cases.items():
                with self.subTest(case=case):
                    path.write_text(f"{contributions}\n{malformed}\n", encoding="utf-8")
                    assert_file_isolated(self, collect([path, COMPANION]), path.name, companion)

    def test_nested_serde_validation_at_depth(self):
        depth = 1024
        companion = collect([COMPANION])
        self.assertEqual(companion["unparsed"], [])
        contributions = "pub struct Leak {} pub enum Opcode { Leaked = 91 }"
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "input.rs"
            path.write_text(contributions, encoding="utf-8")
            projected = collect([path, COMPANION])
            self.assertEqual(projected["unparsed"], [])
            for key in MAPS:
                self.assertNotEqual(projected[key], companion[key], key)

            prefix = "cfg_attr(any(), serde(rename = \"earlier\"), "
            for conditional in (False, True):
                for malformed in (False, True):
                    with self.subTest(conditional=conditional, malformed=malformed):
                        leaf = 'rename = "leaf"' + (" default" if malformed else ",")
                        if conditional:
                            arguments = prefix * depth + f"serde({leaf})" + ")" * depth
                        else:
                            nested = "nested(" * depth + leaf + ")" * depth
                            arguments = f'serde({nested}, rename = "outer",)'
                        path.write_text(
                            f"{contributions}\n#[{arguments}] pub struct Deep {{}}\n",
                            encoding="utf-8",
                        )
                        manifest = collect([path, COMPANION])
                        if malformed:
                            assert_file_isolated(self, manifest, path.name, companion)
                        elif conditional:
                            self.assertEqual(manifest, {
                                **projected,
                                "unparsed": [
                                    "input.rs: struct Deep: serde attribute under cfg_attr "
                                    "is not supported",
                                ],
                            })
                        else:
                            self.assertEqual(manifest, {
                                **projected,
                                "structs": {
                                    **projected["structs"],
                                    "Deep": declaration(rename="outer"),
                                },
                            })

    def test_invalid_serde_values_and_conditional_serde_refuse_items(self):
        for attribute, diagnostic in (
            ("#[serde(rename = 42)]", "invalid serde rename value"),
            ("#[serde(skip = true)]", "invalid serde skip value"),
            ('#[cfg_attr(feature = "wire", serde(rename = "wire"))]',
             "serde attribute under cfg_attr is not supported"),
            ('#[cfg_attr(false, serde(rename = "x"))]',
             "serde attribute under cfg_attr is not supported"),
        ):
            with self.subTest(attribute=attribute):
                manifest = parse_source(f"{attribute} pub struct Broken {{}} pub struct Good {{}}")
                self.assertEqual(manifest, {
                    "structs": {"Good": declaration()}, "enums": {},
                    "unparsed": [f"struct Broken: {diagnostic}"],
                })

    def test_adversarial_serde_arguments(self):
        PAIR = '#[serde(try_from = "WireFields", into = "WireFields")]\npub struct PublicType {\n    private_state: usize,\n}\n'
        HELPER_CONV = "struct PublicType: serde conversion struct WireFields has its own conversion"
        PUBLIC_FROM = "struct PublicType: unsupported serde from on public struct"


        def helper(attr: str) -> str:
            return PAIR + attr + "\nstruct WireFields {\n    recorded: u32,\n}\n"


        def public(attr: str) -> str:
            return attr + "\npub struct PublicType {\n    pub incoming: u32,\n}\n"


        REC = [{"name": "recorded", "type": "u32", "serde": {}}]
        INC = [{"name": "incoming", "type": "u32", "serde": {}}]

        cases = (
            (
                "helper quoted comma then from",
                helper('#[serde(rename = "a,b", from = "Inner")]'),
                ("refuse", HELPER_CONV),
            ),
            (
                "helper quoted open paren then from",
                helper('#[serde(rename = "a(b", from = "Inner")]'),
                ("refuse", HELPER_CONV),
            ),
            (
                "helper quoted close paren then from",
                helper('#[serde(rename = "a)b", from = "Inner")]'),
                ("refuse", HELPER_CONV),
            ),
            (
                "helper quoted )] then from",
                helper('#[serde(rename = "a)]b", from = "Inner")]'),
                ("refuse", HELPER_CONV),
            ),
            (
                "helper quoted brackets then from",
                helper('#[serde(rename = "a[b]", from = "Inner")]'),
                ("refuse", HELPER_CONV),
            ),
            (
                "helper quoted ] then try_from",
                helper('#[serde(rename = "a]", try_from = "Inner")]'),
                ("refuse", HELPER_CONV),
            ),
            (
                "helper escaped quote then from",
                helper(r'#[serde(rename = "a\"),", from = "Inner")]'),
                ("refuse", HELPER_CONV),
            ),
            (
                "helper escaped backslash then from",
                helper(r'#[serde(rename = "a\\", from = "Inner")]'),
                ("refuse", HELPER_CONV),
            ),
            (
                "helper from first then quoted )",
                helper('#[serde(from = "Inner", rename = "x)")]'),
                ("refuse", HELPER_CONV),
            ),
            ("helper into last", helper('#[serde(rename = "x,(", into = "Inner")]'), ("refuse", HELPER_CONV)),
            (
                "helper nested list then from",
                helper('#[serde(rename(serialize = "a)", deserialize = "b,"), from = "Inner")]'),
                ("refuse", HELPER_CONV),
            ),
            (
                "helper bound with generics then from",
                helper('#[serde(bound(deserialize = "T: From<U>"), from = "Inner")]'),
                ("refuse", HELPER_CONV),
            ),
            (
                "helper separate attr lines rename then from",
                helper('#[serde(rename = "x)")]\n#[serde(from = "Inner")]'),
                ("refuse", HELPER_CONV),
            ),
            (
                "helper from attr then derive",
                helper('#[serde(from = "Inner")]\n#[derive(Deserialize)]'),
                ("refuse", HELPER_CONV),
            ),
            (
                "helper doc then from",
                helper('/// docs with "quotes" and )]\n#[serde(from = "Inner")]'),
                ("refuse", HELPER_CONV),
            ),
            (
                "helper wrapped quoted comma then from",
                helper('#[serde(\n    rename = "a, b)",\n    from = "Inner"\n)]'),
                ("refuse", HELPER_CONV),
            ),
            (
                "helper wrapped escaped quote then try_from",
                helper('#[serde(\n    rename = "a\\")]",\n    try_from = "Inner",\n)]'),
                ("refuse", HELPER_CONV),
            ),
            ("helper no-space from", helper('#[serde(rename="a)",from="Inner")]'), ("refuse", HELPER_CONV)),
            (
                "helper url in rename then from",
                helper('#[serde(rename = "http://x)", from = "Inner")]'),
                ("refuse", HELPER_CONV),
            ),
            (
                "helper two attrs one line",
                helper('#[serde(rename = "x")] #[serde(from = "Inner")]'),
                ("refuse", HELPER_CONV),
            ),
            (
                "helper derive and serde one line",
                helper('#[derive(Deserialize)] #[serde(from = "Inner")]'),
                ("refuse", HELPER_CONV),
            ),
            (
                "helper raw string then from",
                helper('#[serde(rename = r"a)", from = "Inner")]'),
                ("refuse", HELPER_CONV),
            ),
            (
                "helper raw string backslash then from",
                helper('#[serde(rename = r"a\\", from = "Inner")]'),
                ("refuse", HELPER_CONV),
            ),
            (
                "helper raw hash string with quote then from",
                helper('#[serde(rename = r#"a"b"#, from = "Inner")]'),
                ("refuse", HELPER_CONV),
            ),
            (
                "helper raw hash string with )] then from",
                helper('#[serde(rename = r#"a")]"#, from = "Inner")]'),
                ("refuse", HELPER_CONV),
            ),
            (
                "helper CRLF wrapped from",
                helper('#[serde(\r\n    rename = "a",\r\n    from = "Inner"\r\n)]').replace("\n", "\r\n").replace("\r\r\n", "\r\n"),
                ("refuse", HELPER_CONV),
            ),
            (
                "public quoted comma then from",
                public('#[serde(rename = "a,b", from = "WireFields")]'),
                ("refuse", PUBLIC_FROM),
            ),
            (
                "public escaped quote then from",
                public(r'#[serde(rename = "a\",)", from = "WireFields")]'),
                ("refuse", PUBLIC_FROM),
            ),
            (
                "public separate lines from",
                public('#[serde(rename = "a)")]\n#[serde(from = "WireFields")]'),
                ("refuse", PUBLIC_FROM),
            ),
            (
                "public two attrs one line",
                public('#[serde(rename = "x")] #[serde(from = "WireFields")]'),
                ("refuse", PUBLIC_FROM),
            ),
            (
                "public raw hash string then from",
                public('#[serde(rename = r#"a")]"#, from = "WireFields")]'),
                ("refuse", PUBLIC_FROM),
            ),
            (
                "public rename comma from",
                public('#[serde(rename = "wire, from = Inner")]'),
                ("extract", {"rename": "wire, from = Inner"}, INC),
            ),
            (
                "public rename parens",
                public('#[serde(rename = "a(b), try_from = c)")]'),
                ("extract", {"rename": "a(b), try_from = c)"}, INC),
            ),
            (
                "public rename brackets",
                public('#[serde(rename = "a)]#[serde(from = X)]")]'),
                ("extract", {"rename": "a)]#[serde(from = X)]"}, INC),
            ),
            (
                "public rename escaped quote",
                public(r'#[serde(rename = "a\", from = \"X")]'),
                ("extract", {"rename": 'a", from = "X'}, INC),
            ),
            (
                "public default then rename",
                public('#[serde(default, rename = "x, into = Y")]'),
                ("extract", {"default": True, "rename": "x, into = Y"}, INC),
            ),
            (
                "public nested rename_all then rename",
                public('#[serde(rename_all(serialize = "a, from = b"), rename = "w")]'),
                ("extract", {"rename": "w"}, INC),
            ),
            (
                "public doc with serde from",
                public('#[doc = "x #[serde(from = \\"X\\")]"]'),
                ("extract", {}, INC),
            ),
            ("public line doc with serde from", public('/// #[serde(from = "X")]'), ("extract", {}, INC)),
            (
                "public raw rename comma",
                public('#[serde(rename = r"wire, from = Inner")]'),
                ("extract", {"rename": "wire, from = Inner"}, INC),
            ),
            (
                "public raw hash rename",
                public('#[serde(rename = r#"wi"re"#)]'),
                ("extract", {"rename": 'wi"re'}, INC),
            ),
            (
                "helper pair rename comma",
                helper('#[serde(deny_unknown_fields, rename = "x)(,from = y")]'),
                ("extract", {"rename": "x)(,from = y"}, REC),
            ),
            (
                "helper pair wrapped rename",
                helper('#[serde(\n    rename = "a, from = b)]",\n    deny_unknown_fields\n)]'),
                ("extract", {"rename": "a, from = b)]"}, REC),
            ),
            (
                "public pair order into first",
                '#[serde(into = "WireFields", try_from = "WireFields")]\npub struct PublicType {\n    s: usize,\n}\nstruct WireFields {\n    recorded: u32,\n}\n',
                ("extract", {}, REC),
            ),
            (
                "public pair split attrs",
                '#[serde(try_from = "WireFields")]\n#[serde(into = "WireFields")]\npub struct PublicType {\n    s: usize,\n}\nstruct WireFields {\n    recorded: u32,\n}\n',
                ("extract", {}, REC),
            ),
            (
                "field rename comma skip",
                'pub struct PublicType {\n    #[serde(rename = "a, skip")]\n    pub incoming: u32,\n}\n',
                ("extract", {}, [{"name": "incoming", "type": "u32", "serde": {"rename": "a, skip"}}]),
            ),
            (
                "field wrapped rename paren",
                'pub struct PublicType {\n    #[serde(\n        default,\n        rename = "a)"\n    )]\n    pub incoming: u32,\n}\n',
                ("extract", {}, [{"name": "incoming", "type": "u32", "serde": {"default": True, "rename": "a)"}}]),
            ),
            (
                "field two attrs one line keeps skip",
                'pub struct PublicType {\n    #[serde(rename = "x")] #[serde(skip)]\n    pub incoming: u32,\n}\n',
                ("extract", {}, [{"name": "incoming", "type": "u32", "serde": {"rename": "x", "skip": True}}]),
            ),
            ("public unterminated serde attr", public('#[serde(rename = "a)]'), ("syntax",)),
            ("helper unterminated serde attr then from", helper('#[serde(rename = r#"a)]'), ("syntax",)),
            (
                "enum two attrs one line keeps rename_all",
                '#[derive(Serialize)] #[serde(rename_all = "snake_case")]\npub enum PublicType {\n    A,\n}\n',
                ("enum", {"rename_all": "snake_case"}),
            ),
        )
        for name, source, expected in cases:
            with self.subTest(name=name):
                manifest = parse_source(source)
                kind, *value = expected
                if kind == "syntax":
                    self.assertEqual(manifest["structs"], {})
                    self.assertEqual(manifest["enums"], {})
                    assert_syntax_error(self, manifest, "input.rs")
                elif kind == "refuse":
                    self.assertEqual(manifest, {"structs": {}, "enums": {}, "unparsed": value})
                elif kind == "enum":
                    enum = {
                        "encoding": "tagged", "repr": None, "serde": value[0],
                        "variants": [{"name": "A"}],
                    }
                    self.assertEqual(manifest, {
                        "structs": {}, "enums": {"PublicType": enum}, "unparsed": [],
                    })
                else:
                    serde, fields = value
                    self.assertEqual(manifest, {
                        "structs": {"PublicType": {"fields": fields, "serde": serde}},
                        "enums": {}, "unparsed": [],
                    })

    def test_round_two_surface_cases(self):
        PAIR = '#[serde(try_from = "WireFields", into = "WireFields")]\npub struct PublicType {\n    private_state: usize,\n}\n'
        def helper(attr, pre=""):
            return pre + PAIR + attr + "\nstruct WireFields {\n    recorded: u32,\n}\n"
        cases = [
            (
                "char quote literal earlier, comment between from and helper",
                helper('#[serde(from = "Inner")]\n// note', pre="const Q: char = '\"';\n"),
                "refuse",
            ),
            (
                "char quote literal earlier, plain helper from",
                helper('#[serde(from = "Inner")]', pre="const Q: char = '\"';\n"),
                "refuse",
            ),
            (
                "char quote literal earlier, valid pair",
                helper('#[serde(deny_unknown_fields)]', pre="const Q: char = '\"';\n"),
                "extract",
            ),
            ("comment line between from and helper", helper('#[serde(from = "Inner")]\n// note'), "refuse"),
            ("misindented closing wrapped from", helper('  #[serde(\nfrom = "Inner",\n)]'), "refuse"),
            ("closing less indented in mod", helper('    #[serde(\n        from = "Inner",\n)]'), "refuse"),
            (
                "CRLF whole file helper from",
                helper('#[serde(\n    rename = "a, b)",\n    from = "Inner"\n)]').replace("\n", "\r\n"),
                "refuse",
            ),
            (
                "CRLF whole file valid pair",
                helper('#[serde(\n    rename = "x, from = y"\n)]').replace("\n", "\r\n"),
                "extract",
            ),
            ("raw doc with serde from", helper('#[doc = r#"#[serde(from = "X")]"#]'), "extract"),
            (
                "doc with quote then real from same line",
                helper('#[doc = "a)]"] #[serde(from = "Inner")]'),
                "refuse",
            ),
            ("block comment hides nothing", helper('/* x */\n#[serde(from = "Inner")]'), "refuse"),
            (
                "raw identifier field",
                PAIR + '#[serde(deny_unknown_fields)]\nstruct WireFields {\n    r#type: u32,\n}\n',
                "raw identifier",
            ),
        ]
        for name, source, outcome in cases:
            with self.subTest(name=name):
                manifest = parse_source(source)
                if outcome == "refuse":
                    expected = {"structs": {}, "unparsed": [f"struct PublicType: {HELPER_CONVERSION}"]}
                elif outcome == "raw identifier":
                    expected = {
                        "structs": {"PublicType": declaration()},
                        "unparsed": ["struct PublicType: r#type: u32,"],
                    }
                else:
                    serde = {"rename": "x, from = y"} if "\r\n" in source else {}
                    expected = {
                        "structs": {"PublicType": declaration(field("recorded"), **serde)},
                        "unparsed": [],
                    }
                self.assertEqual(manifest, {**expected, "enums": {}})

    def test_character_literal_prefix_cases(self):
        HELPER_FIRST = (
            "const Q: char = '\"';\n"
            '#[serde(from = "Inner")]\n'
            "// note\n"
            "struct WireFields {\n    recorded: u32,\n}\n"
            '#[serde(try_from = "WireFields", into = "WireFields")]\n'
            "pub struct PublicType {\n    private_state: usize,\n}\n"
        )
        VALID = (
            "fn q() -> u8 { b'\"' }\n"
            '#[serde(rename = "wire")]\n'
            "// #[serde(from = \"X\")]\n"
            "pub struct PublicType {\n    pub incoming: u32,\n}\n"
        )
        LIFETIME = (
            "fn f<'a>(x: &'a str) -> &'a str { x }\n"
            "const Q: char = '\\'';\n"
            '#[serde(from = "Inner")]\n'
            "// note\n"
            "struct WireFields {\n    recorded: u32,\n}\n"
            '#[serde(try_from = "WireFields", into = "WireFields")]\n'
            "pub struct PublicType {\n    private_state: usize,\n}\n"
        )
        for source in (HELPER_FIRST, LIFETIME):
            with self.subTest(source=source):
                self.assertEqual(parse_source(source), {
                    "structs": {}, "enums": {},
                    "unparsed": [f"struct PublicType: {HELPER_CONVERSION}"],
                })
        self.assertEqual(parse_source(VALID), {
            "structs": {"PublicType": declaration(field("incoming"), rename="wire")},
            "enums": {}, "unparsed": [],
        })

    def test_lifetime_and_label_prefix_cases(self):
        TAIL = ('#[serde(from = "Inner")]\n// note "odd\n'
                "struct WireFields {\n    recorded: u32,\n}\n"
                '#[serde(try_from = "WireFields", into = "WireFields")]\n'
                "pub struct PublicType {\n    private_state: usize,\n}\n")
        prefixes = {
            "generic lifetimes": "impl<'a, 'b> X<'a, 'b> for Y<'a> { fn f(&self) -> &'a str { \"x\" } }\n",
            "label": "fn g() { 'outer: loop { break 'outer; } }\n",
            "slash char then comment": "const S: char = '/'; // \"\n",
            "unicode char": "const E: char = '\\u{1F600}'; const A: char = 'é';\n",
            "backslash byte": "fn h(b: u8) -> bool { b == b'\\\\' || b == b'\"' }\n",
            "string with apostrophe": "const T: &str = \"it's\"; const U: char = '\\'';\n",
            "static lifetime": "static N: &'static str = \"n\";\n",
        }
        for name, prefix in prefixes.items():
            with self.subTest(name=name):
                self.assertEqual(parse_source(prefix + TAIL), {
                    "structs": {}, "enums": {},
                    "unparsed": [f"struct PublicType: {HELPER_CONVERSION}"],
                })

    def test_unclosed_serde_parentheses(self):
        wrapper = (
            '#[serde(try_from = "WireFields", into = "WireFields")]\n'
            "pub struct PublicType {\n    private_state: usize,\n}\n"
        )
        for attribute in (
            '#[serde(rename = "x", from = "Inner")',
            '#[serde(rename(serialize = "x"]\n#[serde(from = "Inner")]',
        ):
            with self.subTest(attribute=attribute):
                manifest = parse_source(
                    wrapper + attribute + "\nstruct WireFields {\n    recorded: u32,\n}\n"
                )
                self.assertEqual(manifest["structs"], {})
                self.assertEqual(manifest["enums"], {})
                assert_syntax_error(self, manifest, "input.rs")

    def test_comment_and_literal_probe_tables(self):
        def helper(pre, attr='#[serde(from = "Inner")]', post=""):
            return (pre + attr + post + "\nstruct WireFields {\n    recorded: u32,\n}\n"
                    '#[serde(try_from = "WireFields", into = "WireFields")]\n'
                    "pub struct PublicType {\n    private_state: usize,\n}\n")


        def public(pre, attr='#[serde(from = "X")]', post="", kw="pub struct"):
            return pre + attr + post + "\n" + kw + " Ordinary {\n    pub incoming: u32,\n}\n"


        def ordinary(serde, field_serde=None, name="incoming"):
            return {"Ordinary": {"fields": [{"name": name, "type": "u32", "serde": field_serde or {}}], "serde": serde}}


        REFUSE_HELPER = {
            "nested-block-quote": helper('/* a /* b " */ c " */\n', post='\n// tail "'),
            "nested-block-apostrophe": helper("/* it's /* don't */ ok' */\n", post="\n// it's"),
            "line-opens-block": helper("// /* not a block\n", post="\n// */ also not"),
            "line-opens-block-quote": helper('// /* " \n', post='\n// " */'),
            "block-holds-line": helper("/* // \" */\n", post='\n// "'),
            "block-escape-quote": helper('/* \\" */\n', post='\n// \\"'),
            "block-backslash-end": helper("/* \\*/\n", post="\n// \\"),
            "slash-star-slash": helper('/*/ " */\n', post='\n// "'),
            "empty-block": helper("/**/\n", post="\n/***/"),
            "doc-block": helper('/** doc " */\n', post='\n/*! inner " */'),
            "multiline-block-attr-text": helper('/*\n#[serde(rename = "x")]\n"\n*/\n', post='\n// "'),
            "raw-string-slash-star": helper('const S: &str = r#"/* " "#;\n', post='\n// "'),
            "string-slash-star": helper('const S: &str = "/*";\n', post='\n// "'),
            "string-escaped-backslash": helper('const S: &str = "\\\\"; /* " */\n', post='\n// "'),
            "byte-string": helper('const B: &[u8] = b"/*"; const R: &[u8] = br#"*/ "#;\n'),
            "char-slash-star": helper("const A: char = '/'; const B: char = '*'; const Q: char = '\"';\n", post='\n// "'),
            "byte-char-quote": helper("const Q: u8 = b'\"'; const S: u8 = b'/';\n", post='\n// "'),
            "lifetime-block": helper("fn f<'a>(x: &'a str) -> &'a str /* ' */ { x }\n", post="\n// '"),
            "label-block": helper("fn g() { 'outer: loop { break 'outer; } } /* \" */\n", post='\n// "'),
            "inline-in-attr": None,
            "inline-in-attr-quote": None,
            "trailing-line-on-attr": helper("", post=' // " /*'),
            "trailing-block-on-attr": helper("", post=' /* " */'),
            "raw-string-in-block": helper('/* r#" */\n', post='\n// "#'),
            "char-in-line": helper("// '\n", post="\n/* ' */"),
        }
        REFUSE_HELPER["inline-in-attr"] = helper("", attr='#[serde(/* x */ from = "Inner")]')
        REFUSE_HELPER["inline-in-attr-quote"] = helper("", attr='#[serde(rename = "w", /* " */ from /* , */ = "Inner")]')

        REFUSE_PUBLIC = {
            "nested-block-quote": public('/* /* " */ */\n', post='\n// "'),
            "line-opens-block": public("// /*\n", post="\n// */"),
            "pub-comment-struct": public("", kw="pub/**/struct"),
            "pub-comment-struct-quote": public("", kw='pub /* " */ struct'),
            "attr-split-by-block": public("", attr='#[serde(\n    /* " */\n    from = "X",\n)]'),
        }

        KEEP = {
            "comment-attr-before-rename": (public('/* #[serde(from = "X")] */\n// #[serde(from = "Y")]\n',
                                                  attr='#[serde(rename = "wire")]'), ordinary({"rename": "wire"})),
            "rename-holds-slash-star": (public("", attr='#[serde(rename = "a/*b")]', post='\n// "'),
                                        ordinary({"rename": "a/*b"})),
            "rename-holds-slashes": (public("", attr='#[serde(rename = "a//b")]'), ordinary({"rename": "a//b"})),
            "raw-rename-comment-markers": (public("", attr='#[serde(rename = r#"x//y/*"#)]'),
                                           ordinary({"rename": "x//y/*"})),
            "inline-comment-tokens": (public("", attr='#[serde(rename /* c */ = /* " */ "wire")]'),
                                      ordinary({"rename": "wire"})),
            "block-between-attr-and-item": (public("", attr='#[serde(rename = "wire")]', post='\n/* " */'),
                                            ordinary({"rename": "wire"})),
            "trailing-line-after-attr": (public("", attr='#[serde(rename = "wire")]', post=' // "'),
                                         ordinary({"rename": "wire"})),
            "field-rename-comments": ('/* " */\npub struct Ordinary {\n    /* " */\n    #[serde(rename = "wire")] // "\n'
                                      "    pub incoming: u32, // it's\n}\n", ordinary({}, {"rename": "wire"})),
            "field-lifetime": ("pub struct Ordinary<'a> {\n    // it's\n    pub incoming: &'a str, /* ' */\n}\n",
                               {"Ordinary": {"fields": [{"name": "incoming", "type": "&'a str", "serde": {}}], "serde": {}}}),
            "nested-multiline-comment": ('/* outer\n /* #[serde(from = "X")] " */\n #[serde(try_from = "Y")]\n*/\n'
                                         '#[serde(rename = "wire")]\npub struct Ordinary {\n    pub incoming: u32,\n}\n',
                                         ordinary({"rename": "wire"})),
        }

        KEEP_ENUM = {
            "enum-rename-all": ('/* /* " */ */\n#[serde(rename_all = "snake_case")]\n// "\npub enum Example {\n'
                                "    Variant, // '\n    /* Gone, */\n}\n",
                                {"Example": {"encoding": "tagged", "repr": None, "serde": {"rename_all": "snake_case"},
                                             "variants": [{"name": "Variant"}]}}),
        }

        OPCODES = ("pub enum Opcode {\n    A = 0x01,\n    /* B = 0x02, */\n    // C = 0x03,\n"
                   "    /* /* D = 0x04 */ E = 0x05 */\n    F = 0x06, // '\n}\n")

        UNTERMINATED = {
            "open-block": "/* never closed\n" + OPCODES,
            "open-nested-block": "/* /* */\n" + OPCODES,
            "open-string": OPCODES + 'const S: &str = "never closed;\n',
            "open-raw-string": OPCODES + 'const S: &str = r#"abc";\n',
            "open-byte-string": OPCODES + 'const S: &[u8] = b"abc;\n',
            "open-char": OPCODES + "const C: char = '\\';\n",
        }

        NOT_UNTERMINATED = {
            "lifetime-at-eof": OPCODES + "fn f<'a>(x: &'a u8) {}\n",
            "label-at-eof": OPCODES + "fn g() { 'l: loop { break 'l; } }\n",
            "line-comment-at-eof-no-newline": OPCODES + "// /* trailing",
            "string-with-close-marker": OPCODES + 'const S: &str = "*/";\n',
        }

        for prefix, cases, item, error in (
            ("refuse-helper", REFUSE_HELPER, "PublicType", HELPER_CONVERSION),
            ("refuse-public", REFUSE_PUBLIC, "Ordinary", PUBLIC_FROM),
        ):
            for name, source in cases.items():
                with self.subTest(group=prefix, name=name):
                    path = FIXTURES / COMMENT_FIXTURES / f"{prefix}-{name}.rs"
                    self.assertEqual(path.read_text(encoding="utf-8"), source)
                    if name == "doc-block":
                        manifest = parse_source(source)
                        self.assertEqual(manifest["structs"], {})
                        self.assertEqual(manifest["enums"], {})
                        assert_syntax_error(self, manifest, "input.rs")
                    else:
                        self.assert_projection(
                            collect([path]), errors=[f"{path.name}: struct {item}: {error}"],
                        )
        for cases, key in ((KEEP, "structs"), (KEEP_ENUM, "enums")):
            for name, (source, expected) in cases.items():
                with self.subTest(name=name):
                    path = FIXTURES / COMMENT_FIXTURES / f"keep-{name}.rs"
                    self.assertEqual(path.read_text(encoding="utf-8"), source)
                    self.assert_projection(collect([path]), **{key: expected})

        for name, source in {"opcodes-comments": OPCODES, **{
            f"not-unterminated-{name}": source for name, source in NOT_UNTERMINATED.items()
        }}.items():
            with self.subTest(name=name):
                path = FIXTURES / COMMENT_FIXTURES / f"{name}.rs"
                self.assertEqual(path.read_text(encoding="utf-8"), source)
                self.assert_projection(
                    collect([path]), opcodes={"A": 1, "F": 6}, enums={"Opcode": {
                        "encoding": "tagged", "repr": None, "serde": {},
                        "variants": [
                            {"name": "A", "discriminant": 1},
                            {"name": "F", "discriminant": 6},
                        ],
                    }},
                )

        for name, source in UNTERMINATED.items():
            with self.subTest(name=name):
                source += "pub struct Leak {\n    pub y: u8,\n}\n"
                path = FIXTURES / COMMENT_FIXTURES / f"unterminated-{name}.rs"
                self.assertEqual(path.read_text(encoding="utf-8"), source)
                manifest = parse_source(source)
                self.assertEqual(manifest["structs"], {})
                self.assertEqual(manifest["enums"], {})
                assert_syntax_error(self, manifest, "input.rs")

    def test_valid_companion_projection(self):
        self.assert_projection(
            collect([COMPANION]), {"Good": declaration(field("x", "u8"))},
            enums={"Opcode": {
                "encoding": "tagged", "repr": None, "serde": {},
                "variants": [{"name": "Z", "discriminant": 127}],
            }},
            opcodes={"Z": 127},
        )


class ManifestPinEvidence(unittest.TestCase):
    def setUp(self):
        repo = os.environ.get("BRAIN_REPO")
        if not repo:
            self.skipTest("BRAIN_REPO is unset")
        self.brain_repo = Path(repo).resolve()
        if not self.brain_repo.is_dir():
            self.skipTest(f"BRAIN_REPO is not a directory: {self.brain_repo}")
        pin = subprocess.run(
            ["git", "-C", self.brain_repo, "cat-file", "-t", PIN],
            capture_output=True, text=True,
        )
        if pin.returncode != 0:
            self.skipTest(f"Pinned commit {PIN} unavailable in BRAIN_REPO: {pin.stderr.strip()}")
        self.assertEqual(pin.stdout.strip(), "commit")

    def archive_pin(self, directory):
        source = "crates/brain-protocol/src"
        archive = subprocess.check_output(["git", "-C", self.brain_repo, "archive", PIN, source])
        subprocess.run(["tar", "-x", "-C", directory], input=archive, check=True)
        return Path(directory) / source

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
            tree = self.archive_pin(directory)
            memory = tree / "ops/memory.rs"
            with memory.open("ab") as sink:
                sink.write(b'\n#[serde(rename = r#"truncated\n')
            companion = collect(sorted(path for path in tree.rglob("*.rs") if path != memory))
            assert_file_isolated(self, collect([tree]), "memory.rs", companion)

    def test_comment_split_pin_refuses_conversion(self):
        with tempfile.TemporaryDirectory() as directory:
            tree = self.archive_pin(directory)
            self.insert_helper_attribute(
                tree / "ops/memory.rs", b'# /* gap */ [serde(from = "ReviewIncoming")]',
            )
            self.assert_pin_conversion(collect([tree]))

    def test_historical_pin_conversion_manifests(self):
        saved = FIXTURES / "combined-r3-db-block-comment-balanced-round2.json"
        reference = json.loads(saved.read_bytes())
        for name, variants in D4_ENUM_VARIANTS.items():
            reference["enums"][name]["variants"] = variants
        expected = (
            json.dumps(reference, ensure_ascii=False, sort_keys=True, indent=1) + "\n"
        ).encode("utf-8")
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
                tree = self.archive_pin(directory)
                memory = tree / "ops/memory.rs"
                self.insert_helper_attribute(memory, attribute)
                if name == "nested-conversion":
                    with memory.open("ab") as sink:
                        sink.write(nested_conversion_tail)
                output = subprocess.check_output([manifest_binary(), tree])
                self.assert_pin_conversion(json.loads(output))
                self.assertEqual(output, expected)

    def test_pinned_manifest_bytes(self):
        provenance = (SDK / "conformance/SOURCE.txt").read_text(encoding="utf-8")
        self.assertIn(f"commit: {PIN}", provenance.splitlines())
        binary = manifest_binary(release=True)
        with tempfile.TemporaryDirectory() as directory:
            source = self.archive_pin(directory)
            self.assertEqual(
                subprocess.check_output([binary, source]),
                (SDK / "conformance/protocol.json").read_bytes(),
            )
        self.assertEqual(
            subprocess.check_output([binary, SDK / "rust/src/wire"]),
            (FIXTURES / "combined-r1/sdk-wire.json").read_bytes(),
        )

    def test_clean_pin_resources(self):
        binary = manifest_binary(release=True)
        expected = (SDK / "conformance/protocol.json").read_bytes()
        wall_times = []
        rss_samples = []
        with tempfile.TemporaryDirectory() as directory:
            source = self.archive_pin(directory)
            command = ["/usr/bin/time", "-l", binary, source]
            for _ in range(3):
                result = subprocess.run(command, capture_output=True, check=True)
                self.assertEqual(result.stdout, expected)
                output = result.stderr.decode()
                wall = re.search(r"^\s*(\d+(?:\.\d+)?) real\b", output, re.MULTILINE)
                rss = re.search(r"^\s*(\d+)\s+maximum resident set size$", output, re.MULTILINE)
                self.assertIsNotNone(wall, output)
                self.assertIsNotNone(rss, output)
                wall_times.append(float(wall[1]))
                rss_samples.append(int(rss[1]))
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
            f"{BASELINE_MAX_RSS_MB:.1f} MB max RSS"
        )

    def test_gate_rejects_malformed_nested_serde(self):
        with tempfile.TemporaryDirectory() as directory:
            staged = Path(directory)
            for relative in (
                "tools/check_protocol.sh", "tools/baseline_provenance.py",
                "tools/compare_rust.py", "tools/compare_bindings.py",
                "conformance/SOURCE.txt", "conformance/protocol.json",
            ):
                destination = staged / relative
                destination.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(SDK / relative, destination)
            for relative in ("rust/src/wire", "python/src/brain_db_sdk/wire", "typescript/src/wire"):
                shutil.copytree(SDK / relative, staged / relative)
            (staged / "tools/protocol-manifest").symlink_to(
                SDK / "tools/protocol-manifest", target_is_directory=True,
            )

            def run_gate():
                return subprocess.run(
                    ["bash", "tools/check_protocol.sh", "--strict-provenance"],
                    cwd=staged, capture_output=True, text=True,
                    env={**os.environ, "BRAIN_REPO": str(self.brain_repo)},
                )

            clean = run_gate()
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
                    result = run_gate()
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
            for relative in (
                "tools/check_protocol.sh", "tools/baseline_provenance.py",
                "conformance/SOURCE.txt", "conformance/protocol.json",
            ):
                destination = staged / relative
                destination.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(SDK / relative, destination)
            (staged / "tools/protocol-manifest").symlink_to(
                SDK / "tools/protocol-manifest", target_is_directory=True,
            )
            malformed = staged / "rust/src/wire/malformed.rs"
            malformed.parent.mkdir(parents=True)
            malformed.write_text('pub struct Leak {}\n#[serde(rename = "broken)]', encoding="utf-8")
            result = subprocess.run(
                ["bash", "tools/check_protocol.sh", "--strict-provenance"],
                cwd=staged, capture_output=True, text=True,
                env={**os.environ, "BRAIN_REPO": str(self.brain_repo)},
            )
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("error: Rust SDK manifest has unparsed declarations", result.stderr)
        self.assertIn("malformed.rs: Rust syntax error: ", result.stderr)
        for heading in ("Rust SDK vs server", "Python vs Rust SDK", "TypeScript vs Rust SDK"):
            self.assertNotIn(heading, result.stdout + result.stderr)
        for binding in ("python/src/", "typescript/src/"):
            self.assertNotIn(binding, result.stderr)


if __name__ == "__main__":
    unittest.main(verbosity=2)
