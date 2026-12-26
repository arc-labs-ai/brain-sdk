"""Protocol manifest metadata tests."""

import unittest

from .support import (
    FIXTURES,
    ProjectionAssertions,
    collect,
    declaration,
    example_enum,
    field,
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


class MetadataFixtureTests(ProjectionAssertions):
    def test_separated_metadata(self):
        self.assert_projection(
            collect([FIXTURES / "attributes/kept-separated-rename-metadata.rs"]),
            {"Ordinary": declaration(field("incoming", rename="wire"), rename="container")},
            {"Example": example_enum()},
        )

    def test_field_rename_with_derive(self):
        cases = (
            ("attributes/kept-field-rename-with-derive-control.rs",
             {"Plain": declaration(field("incoming", rename="wire"))}),
        )
        self.assert_struct_fixtures(cases)
