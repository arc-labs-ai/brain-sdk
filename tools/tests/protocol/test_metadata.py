"""Protocol manifest metadata tests."""

import unittest

from .support import (
    assert_syntax_error,
    parse_source,
)


class ManifestMetadataTests(unittest.TestCase):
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
