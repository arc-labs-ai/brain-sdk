"""File fixtures for Rust comments and literals."""

from .support import (
    COMMENT_FIXTURES,
    FIXTURES,
    HELPER_CONVERSION,
    PUBLIC_FROM,
    ProjectionAssertions,
    assert_syntax_error,
    collect,
    parse_source,
)


class LiteralFixtureTests(ProjectionAssertions):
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
