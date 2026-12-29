"""Protocol manifest conversions tests."""

import unittest

from .support import (
    FIXTURES,
    HELPER_CONVERSION,
    PUBLIC_FROM,
    ProjectionAssertions,
    assert_syntax_error,
    declaration,
    field,
    parse_source,
)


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

    def test_read_conversion_can_omit_serialization_only_attributes(self):
        manifest = parse_source(
            """
#[derive(serde::Serialize, serde::Deserialize)]
#[serde(try_from = "PageFields<T>")]
pub struct Page<T> {
    rows: Vec<T>,
    #[serde(skip_serializing_if = "Option::is_none")]
    next: Option<Cursor>,
}

#[derive(serde::Deserialize)]
struct PageFields<T> {
    rows: Vec<T>,
    next: Option<Cursor>,
}
"""
        )
        self.assertEqual(manifest["unparsed"], [])
        self.assertEqual(
            manifest["structs"]["Page"]["fields"][1]["serde"],
            {"skip_serializing_if": "Option::is_none"},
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


class ConversionFixtureTests(ProjectionAssertions):
    def test_conversion_refusals_across_attribute_boundaries(self):
        cases = (
            ("attributes/refused-helper-from-separated.rs", "Ordinary",
             "serde conversion struct Fields has its own conversion"),
            ("attributes/refused-public-from-adjacent-control.rs", "Ordinary", PUBLIC_FROM),
            ("attributes/refused-public-from-after-multiline-attribute.rs", "Ordinary", PUBLIC_FROM),
            ("attributes/refused-public-from-multiline-with-spaces.rs", "Ordinary", PUBLIC_FROM),
            ("attributes/refused-public-from-separated.rs", "Ordinary", PUBLIC_FROM),
        )
        for relative, item, error in cases:
            with self.subTest(path=relative):
                self.assert_conversion_refusal(FIXTURES / relative, item, error)

    def test_unsupported_public_and_helper_conversions(self):
        cases = (
            ("conversions/refused-helper-from-on-public-fields.rs", "PublicType",
             "serde conversion struct PublicFields has its own conversion"),
            ("conversions/refused-helper-from-with-quoted-paren.rs", "PublicType", HELPER_CONVERSION),
            ("conversions/refused-helper-from-with-rename-control.rs", "PublicType", HELPER_CONVERSION),
            ("conversions/refused-helper-try-from-after-blank-line.rs", "PublicType", HELPER_CONVERSION),
            ("conversions/refused-helper-try-from-multiline.rs", "PublicType", HELPER_CONVERSION),
            ("conversions/refused-helper-try-from-with-quoted-paren.rs", "PublicType", HELPER_CONVERSION),
            ("conversions/refused-missing-conversion.rs", "PublicType",
             "cannot resolve serde conversion struct WireFields"),
            ("conversions/refused-nested-from.rs", "PublicType", HELPER_CONVERSION),
            ("conversions/refused-nested-try-from.rs", "PublicType", HELPER_CONVERSION),
            ("conversions/refused-public-from-with-deserialize.rs", "Pub", PUBLIC_FROM),
            ("conversions/refused-public-from-with-quoted-paren.rs", "PublicType", PUBLIC_FROM),
            ("conversions/refused-public-from-with-rename-and-derive.rs", "Ordinary", PUBLIC_FROM),
            ("conversions/refused-public-from-with-serialize-deserialize.rs", "PublicOnlyFrom", PUBLIC_FROM),
        )
        for relative, item, error in cases:
            with self.subTest(path=relative):
                self.assert_conversion_refusal(FIXTURES / relative, item, error)

    def test_conversion_keywords_in_rename_strings(self):
        cases = (
            ("conversions/kept-helper-rename-with-comma-and-from.rs", {
                "PublicType": declaration(field("recorded"), rename="wire, from = Inner"),
            }),
            ("conversions/kept-public-rename-with-comma-and-from.rs", {
                "PublicType": declaration(field("incoming"), rename="wire, from = Inner"),
            }),
            ("conversions/kept-public-rename-with-from-control.rs", {
                "PublicType": declaration(field("incoming"), rename="wire from = Inner"),
            }),
        )
        self.assert_struct_fixtures(cases)


class ConversionEnumTests(unittest.TestCase):
    ENUM = """
#[derive(serde::Serialize, serde::Deserialize)]
#[serde(rename_all = "snake_case", {conversion})]
pub enum Selector {{
    Key([u8; 16]),
    Id(u32),
}}
"""

    def test_enum_decoding_through_a_local_helper_keeps_its_variants(self):
        manifest = parse_source(
            self.ENUM.format(conversion='try_from = "SelectorFields"')
            + "\nstruct SelectorFields {\n    key: Option<u32>,\n    id: Option<u32>,\n}\n"
        )
        self.assertEqual(manifest["unparsed"], [])
        selector = manifest["enums"]["Selector"]
        self.assertEqual([v["name"] for v in selector["variants"]], ["Key", "Id"])
        self.assertEqual(selector["serde"]["try_from"], "SelectorFields")

    def test_enum_conversions_that_replace_the_encoding_are_refused(self):
        helper = "\nstruct SelectorFields {\n    key: Option<u32>,\n}\n"
        cases = (
            ('try_from = "Missing"', "", "cannot resolve serde conversion struct Missing"),
            ('from = "SelectorFields"', helper, "unsupported serde conversion on public enum"),
            ('into = "SelectorFields"', helper, "unsupported serde conversion on public enum"),
            (
                'try_from = "SelectorFields"',
                '\n#[serde(from = "Other")]' + helper,
                "serde conversion struct SelectorFields has its own conversion",
            ),
        )
        for conversion, tail, error in cases:
            with self.subTest(conversion=conversion, tail=tail):
                manifest = parse_source(self.ENUM.format(conversion=conversion) + tail)
                self.assertNotIn("Selector", manifest["enums"])
                self.assertEqual(manifest["unparsed"], [f"enum Selector: {error}"])
