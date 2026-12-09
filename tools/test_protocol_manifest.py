"""Regression tests for protocol manifest extraction."""

import unittest

from protocol_manifest import parse_source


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


if __name__ == "__main__":
    unittest.main()
