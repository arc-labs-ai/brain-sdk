"""Projection across Rust comments, literals, and labels."""

import unittest

from .support import (
    HELPER_CONVERSION,
    assert_syntax_error,
    declaration,
    field,
    parse_source,
)


class LiteralTests(unittest.TestCase):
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
