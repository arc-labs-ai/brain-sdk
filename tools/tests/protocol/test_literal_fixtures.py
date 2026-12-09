"""File fixtures for Rust comments and literals."""

from .support import (
    FIXTURES,
    HELPER_CONVERSION,
    PUBLIC_FROM,
    ProjectionAssertions,
    assert_syntax_error,
    collect,
    parse_source,
)


class LiteralFixtureTests(ProjectionAssertions):
    def test_comments_and_literals_preserve_projection_and_refusals(self):
        def helper(pre, attr='#[serde(from = "Inner")]', post=""):
            return (pre + attr + post + "\nstruct WireFields {\n    recorded: u32,\n}\n"
                    '#[serde(try_from = "WireFields", into = "WireFields")]\n'
                    "pub struct PublicType {\n    private_state: usize,\n}\n")


        def public(pre, attr='#[serde(from = "X")]', post="", kw="pub struct"):
            return pre + attr + post + "\n" + kw + " Ordinary {\n    pub incoming: u32,\n}\n"


        def ordinary(serde, field_serde=None, name="incoming"):
            return {"Ordinary": {"fields": [{"name": name, "type": "u32", "serde": field_serde or {}}], "serde": serde}}


        REFUSE_HELPER = {
            "comments/refused-helper-block-backslash-end.rs": helper("/* \\*/\n", post="\n// \\"),
            "comments/refused-helper-block-escape-quote.rs": helper('/* \\" */\n', post='\n// \\"'),
            "comments/refused-helper-block-holds-line.rs": helper("/* // \" */\n", post='\n// "'),
            "comments/refused-helper-char-in-line.rs": helper("// '\n", post="\n/* ' */"),
            "comments/refused-helper-empty-block.rs": helper("/**/\n", post="\n/***/"),
            "comments/refused-helper-inline-in-attr-quote.rs": helper("", attr='#[serde(rename = "w", /* " */ from /* , */ = "Inner")]'),
            "comments/refused-helper-inline-in-attr.rs": helper("", attr='#[serde(/* x */ from = "Inner")]'),
            "comments/refused-helper-line-opens-block-quote.rs": helper('// /* " \n', post='\n// " */'),
            "comments/refused-helper-line-opens-block.rs": helper("// /* not a block\n", post="\n// */ also not"),
            "comments/refused-helper-multiline-block-attr-text.rs": helper('/*\n#[serde(rename = "x")]\n"\n*/\n', post='\n// "'),
            "comments/refused-helper-nested-block-apostrophe.rs": helper("/* it's /* don't */ ok' */\n", post="\n// it's"),
            "comments/refused-helper-nested-block-quote.rs": helper('/* a /* b " */ c " */\n', post='\n// tail "'),
            "comments/refused-helper-raw-string-in-block.rs": helper('/* r#" */\n', post='\n// "#'),
            "comments/refused-helper-slash-star-slash.rs": helper('/*/ " */\n', post='\n// "'),
            "comments/refused-helper-trailing-block-on-attr.rs": helper("", post=' /* " */'),
            "comments/refused-helper-trailing-line-on-attr.rs": helper("", post=' // " /*'),
            "literals/refused-helper-byte-char-quote.rs": helper("const Q: u8 = b'\"'; const S: u8 = b'/';\n", post='\n// "'),
            "literals/refused-helper-byte-string.rs": helper('const B: &[u8] = b"/*"; const R: &[u8] = br#"*/ "#;\n'),
            "literals/refused-helper-char-slash-star.rs": helper("const A: char = '/'; const B: char = '*'; const Q: char = '\"';\n", post='\n// "'),
            "literals/refused-helper-label-block.rs": helper("fn g() { 'outer: loop { break 'outer; } } /* \" */\n", post='\n// "'),
            "literals/refused-helper-lifetime-block.rs": helper("fn f<'a>(x: &'a str) -> &'a str /* ' */ { x }\n", post="\n// '"),
            "literals/refused-helper-raw-string-slash-star.rs": helper('const S: &str = r#"/* " "#;\n', post='\n// "'),
            "literals/refused-helper-string-escaped-backslash.rs": helper('const S: &str = "\\\\"; /* " */\n', post='\n// "'),
            "literals/refused-helper-string-slash-star.rs": helper('const S: &str = "/*";\n', post='\n// "'),
            "malformed/refused-inner-doc-after-helper-attribute.rs": helper('/** doc " */\n', post='\n/*! inner " */'),
        }

        REFUSE_PUBLIC = {
            "comments/refused-public-attr-split-by-block.rs": public("", attr='#[serde(\n    /* " */\n    from = "X",\n)]'),
            "comments/refused-public-line-opens-block.rs": public("// /*\n", post="\n// */"),
            "comments/refused-public-nested-block-quote.rs": public('/* /* " */ */\n', post='\n// "'),
            "comments/refused-public-pub-comment-struct-quote.rs": public("", kw='pub /* " */ struct'),
            "comments/refused-public-pub-comment-struct.rs": public("", kw="pub/**/struct"),
        }

        KEEP = {
            "comments/kept-block-between-attr-and-item.rs": (public("", attr='#[serde(rename = "wire")]', post='\n/* " */'),
                                            ordinary({"rename": "wire"})),
            "comments/kept-comment-attr-before-rename.rs": (public('/* #[serde(from = "X")] */\n// #[serde(from = "Y")]\n',
                                                  attr='#[serde(rename = "wire")]'), ordinary({"rename": "wire"})),
            "comments/kept-field-rename-comments.rs": ('/* " */\npub struct Ordinary {\n    /* " */\n    #[serde(rename = "wire")] // "\n'
                                      "    pub incoming: u32, // it's\n}\n", ordinary({}, {"rename": "wire"})),
            "comments/kept-inline-comment-tokens.rs": (public("", attr='#[serde(rename /* c */ = /* " */ "wire")]'),
                                      ordinary({"rename": "wire"})),
            "comments/kept-nested-multiline-comment.rs": ('/* outer\n /* #[serde(from = "X")] " */\n #[serde(try_from = "Y")]\n*/\n'
                                         '#[serde(rename = "wire")]\npub struct Ordinary {\n    pub incoming: u32,\n}\n',
                                         ordinary({"rename": "wire"})),
            "comments/kept-trailing-line-after-attr.rs": (public("", attr='#[serde(rename = "wire")]', post=' // "'),
                                         ordinary({"rename": "wire"})),
            "literals/kept-field-lifetime.rs": ("pub struct Ordinary<'a> {\n    // it's\n    pub incoming: &'a str, /* ' */\n}\n",
                               {"Ordinary": {"fields": [{"name": "incoming", "type": "&'a str", "serde": {}}], "serde": {}}}),
            "literals/kept-raw-rename-comment-markers.rs": (public("", attr='#[serde(rename = r#"x//y/*"#)]'),
                                           ordinary({"rename": "x//y/*"})),
            "literals/kept-rename-holds-slash-star.rs": (public("", attr='#[serde(rename = "a/*b")]', post='\n// "'),
                                        ordinary({"rename": "a/*b"})),
            "literals/kept-rename-holds-slashes.rs": (public("", attr='#[serde(rename = "a//b")]'), ordinary({"rename": "a//b"})),
        }

        KEEP_ENUM = {
            "comments/kept-enum-rename-all.rs": ('/* /* " */ */\n#[serde(rename_all = "snake_case")]\n// "\npub enum Example {\n'
                                "    Variant, // '\n    /* Gone, */\n}\n",
                                {"Example": {"encoding": "tagged", "repr": None, "serde": {"rename_all": "snake_case"},
                                             "variants": [{"name": "Variant"}]}}),
        }

        OPCODES = ("pub enum Opcode {\n    A = 0x01,\n    /* B = 0x02, */\n    // C = 0x03,\n"
                   "    /* /* D = 0x04 */ E = 0x05 */\n    F = 0x06, // '\n}\n")

        UNTERMINATED = {
            "malformed/refused-unterminated-open-block.rs": "/* never closed\n" + OPCODES,
            "malformed/refused-unterminated-open-byte-string.rs": OPCODES + 'const S: &[u8] = b"abc;\n',
            "malformed/refused-unterminated-open-char.rs": OPCODES + "const C: char = '\\';\n",
            "malformed/refused-unterminated-open-nested-block.rs": "/* /* */\n" + OPCODES,
            "malformed/refused-unterminated-open-raw-string.rs": OPCODES + 'const S: &str = r#"abc";\n',
            "malformed/refused-unterminated-open-string.rs": OPCODES + 'const S: &str = "never closed;\n',
        }

        NOT_UNTERMINATED = {
            "comments/kept-opcodes-with-line-comment-at-eof-no-newline-control.rs": OPCODES + "// /* trailing",
            "literals/kept-opcodes-with-label-at-eof-control.rs": OPCODES + "fn g() { 'l: loop { break 'l; } }\n",
            "literals/kept-opcodes-with-lifetime-at-eof-control.rs": OPCODES + "fn f<'a>(x: &'a u8) {}\n",
            "literals/kept-opcodes-with-string-with-close-marker-control.rs": OPCODES + 'const S: &str = "*/";\n',
        }

        for cases, item, error in (
            (REFUSE_HELPER, "PublicType", HELPER_CONVERSION),
            (REFUSE_PUBLIC, "Ordinary", PUBLIC_FROM),
        ):
            for name, source in cases.items():
                with self.subTest(path=name):
                    path = FIXTURES / name
                    self.assertEqual(path.read_text(encoding="utf-8"), source)
                    if name == "malformed/refused-inner-doc-after-helper-attribute.rs":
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
                    path = FIXTURES / name
                    self.assertEqual(path.read_text(encoding="utf-8"), source)
                    self.assert_projection(collect([path]), **{key: expected})

        for name, source in {"comments/kept-opcodes-around-comments.rs": OPCODES, **NOT_UNTERMINATED}.items():
            with self.subTest(name=name):
                path = FIXTURES / name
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
                path = FIXTURES / name
                self.assertEqual(path.read_text(encoding="utf-8"), source)
                manifest = parse_source(source)
                self.assertEqual(manifest["structs"], {})
                self.assertEqual(manifest["enums"], {})
                assert_syntax_error(self, manifest, "input.rs")
