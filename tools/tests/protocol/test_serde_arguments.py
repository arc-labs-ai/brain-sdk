"""Serde argument validation and projection."""

import unittest

from .support import (
    HELPER_CONVERSION,
    assert_syntax_error,
    declaration,
    field,
    parse_source,
)


class SerdeArgumentTests(unittest.TestCase):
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

    def test_helper_conversions_across_token_boundaries(self):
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
