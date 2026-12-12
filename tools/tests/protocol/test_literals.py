"""Projection across Rust literals, labels, and lifetimes."""

import unittest

from .support import (
    FIXTURES,
    HELPER_CONVERSION,
    OPCODE_SOURCE,
    ProjectionAssertions,
    collect,
    declaration,
    field,
    helper_source,
    ordinary_projection,
    parse_source,
    public_source,
)


class LiteralTests(unittest.TestCase):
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


class LiteralFixtureTests(ProjectionAssertions):
    def test_lifetime_fixtures(self):
        for path, fields in (
            ("literals/kept-unicode-lifetime.rs", [field("incoming", "&'℘ str")]),
            ("literals/kept-raw-and-underscored-lifetimes.rs", [
                field("incoming", "&'a str"), field("raw", "&'r#fn str"),
                field("under", "&'_x9 [u8]"), field("ch", "char"),
            ]),
        ):
            with self.subTest(path=path):
                self.assert_projection(collect([FIXTURES / path]), {"Ordinary": declaration(*fields)})

    def test_helper_conversion_refusals_with_literals(self):
        cases = {
            "literals/refused-helper-byte-char-quote.rs": helper_source("const Q: u8 = b'\"'; const S: u8 = b'/';\n", post='\n// "'),
            "literals/refused-helper-byte-string.rs": helper_source('const B: &[u8] = b"/*"; const R: &[u8] = br#"*/ "#;\n'),
            "literals/refused-helper-char-slash-star.rs": helper_source("const A: char = '/'; const B: char = '*'; const Q: char = '\"';\n", post='\n// "'),
            "literals/refused-helper-label-block.rs": helper_source("fn g() { 'outer: loop { break 'outer; } } /* \" */\n", post='\n// "'),
            "literals/refused-helper-lifetime-block.rs": helper_source("fn f<'a>(x: &'a str) -> &'a str /* ' */ { x }\n", post="\n// '"),
            "literals/refused-helper-raw-string-slash-star.rs": helper_source('const S: &str = r#"/* " "#;\n', post='\n// "'),
            "literals/refused-helper-string-escaped-backslash.rs": helper_source('const S: &str = "\\\\"; /* " */\n', post='\n// "'),
            "literals/refused-helper-string-slash-star.rs": helper_source('const S: &str = "/*";\n', post='\n// "'),
        }
        self.assert_conversion_fixtures(cases, "PublicType", HELPER_CONVERSION)

    def test_struct_projection_with_literals(self):
        cases = {
            "literals/kept-field-lifetime.rs": ("pub struct Ordinary<'a> {\n    // it's\n    pub incoming: &'a str, /* ' */\n}\n",
                               {"Ordinary": {"fields": [{"name": "incoming", "type": "&'a str", "serde": {}}], "serde": {}}}),
            "literals/kept-raw-rename-comment-markers.rs": (public_source("", attr='#[serde(rename = r#"x//y/*"#)]'),
                                           ordinary_projection({"rename": "x//y/*"})),
            "literals/kept-rename-holds-slash-star.rs": (public_source("", attr='#[serde(rename = "a/*b")]', post='\n// "'),
                                        ordinary_projection({"rename": "a/*b"})),
            "literals/kept-rename-holds-slashes.rs": (public_source("", attr='#[serde(rename = "a//b")]'), ordinary_projection({"rename": "a//b"})),
        }
        self.assert_kept_fixtures(cases, "structs")

    def test_opcode_projection_with_literals(self):
        cases = {
            "literals/kept-opcodes-with-label-at-eof-control.rs": OPCODE_SOURCE + "fn g() { 'l: loop { break 'l; } }\n",
            "literals/kept-opcodes-with-lifetime-at-eof-control.rs": OPCODE_SOURCE + "fn f<'a>(x: &'a u8) {}\n",
            "literals/kept-opcodes-with-string-with-close-marker-control.rs": OPCODE_SOURCE + 'const S: &str = "*/";\n',
        }
        self.assert_opcode_fixtures(cases)
