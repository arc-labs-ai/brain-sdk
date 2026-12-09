"""Regression tests for protocol manifest extraction."""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from protocol_manifest import parse_source, serde_arguments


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
        self.assertEqual(manifest["unparsed"], ["struct PublicType: unfinished: Vec<"])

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
        nested = 'rename_all(serialize = "camelCase", deserialize = "snake_case")'
        self.assertEqual(list(serde_arguments(f"{nested}, default")), [nested, " default"])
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
                    "serde": {"rename": r'wire, from = \"Inner\"', "default": True},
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

    def test_unterminated_serde_attribute_omits_its_item(self):
        for source, item in (
            ('#[serde(rename = "a)]\npub struct PublicType {}', "struct PublicType"),
            ('#[serde(\n    rename = "a)]\npub struct PublicType {}', "struct PublicType"),
            ('#[serde(rename = r#"a)]\npub enum Example {}', "enum Example"),
            (
                'pub struct PublicType {\n    #[serde(rename = "a)]\n    pub incoming: u32,\n}',
                "struct PublicType",
            ),
            (
                '#[serde(try_from = "WireFields", into = "WireFields")]\npub struct PublicType {}\n'
                '#[serde(rename = r#"a)]\n#[serde(from = "Inner")]\nstruct WireFields {}',
                "struct PublicType",
            ),
        ):
            with self.subTest(item=item, source=source):
                self.assertEqual(parse_source(source), {
                    "structs": {},
                    "enums": {},
                    "unparsed": [f"{item}: unterminated serde attribute"],
                })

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


class SourceScannerTests(unittest.TestCase):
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
                        "serde": {"rename": r'escaped \" // /*'},
                    }],
                    "serde": {"rename": '/* #[serde(from = "Fake")] */ // "# } )]'},
                },
            },
            "enums": {},
            "unparsed": [],
        })

    def test_cli_isolates_files_with_unfinished_lexical_spans(self):
        cli = Path(__file__).with_name("protocol_manifest.py")
        with tempfile.TemporaryDirectory(prefix="manifest-lexical-") as directory:
            directory = Path(directory)
            good = directory / "good.rs"
            good.write_text("pub enum Opcode { GOOD = 0x2 }\n")
            for suffix, error in (
                ('/* " /* nested */', "unterminated block comment"),
                ('const BROKEN: &str = r#"/*', "unterminated literal"),
            ):
                with self.subTest(error=error):
                    bad = directory / "bad.rs"
                    bad.write_text(
                        "pub struct Broken {}\npub enum Opcode { BAD = 0x1 }\n" + suffix
                    )
                    output = subprocess.check_output(
                        [sys.executable, "-B", str(cli), str(bad), str(good)]
                    )
                    self.assertEqual(json.loads(output), {
                        "structs": {},
                        "enums": {"Opcode": {
                            "encoding": "tagged",
                            "repr": None,
                            "serde": {},
                            "variants": [{"name": "GOOD", "discriminant": 2}],
                        }},
                        "opcodes": {"GOOD": 2},
                        "unparsed": [f"bad.rs: line 3: {error}"],
                    })


if __name__ == "__main__":
    unittest.main()
