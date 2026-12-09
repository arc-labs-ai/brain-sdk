"""Projection across Rust comment and documentation boundaries."""

from .support import (
    FIXTURES,
    HELPER_CONVERSION,
    OPCODE_SOURCE,
    PUBLIC_FROM,
    ProjectionAssertions,
    collect,
    declaration,
    example_enum,
    field,
    helper_source,
    ordinary_projection,
    parse_source,
    public_source,
)


class CommentTests(ProjectionAssertions):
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

    def test_conversion_refusals_after_block_comments(self):
        cases = (
            ("comments/refused-helper-from-after-block-control.rs", "PublicType", HELPER_CONVERSION),
            ("comments/refused-helper-from-after-block-quote.rs", "PublicType", HELPER_CONVERSION),
            ("comments/refused-public-from-after-balanced-block-quotes-control.rs", "Ordinary", PUBLIC_FROM),
            ("comments/refused-public-from-after-block-quote.rs", "Ordinary", PUBLIC_FROM),
        )
        for relative, item, error in cases:
            with self.subTest(path=relative):
                self.assert_conversion_refusal(FIXTURES / relative, item, error)

    def test_struct_and_field_metadata_after_comments(self):
        cases = (
            ("comments/kept-field-rename-after-balanced-block-quotes-control.rs",
             {"Ordinary": declaration(field("incoming", rename="wire"))}),
            ("comments/kept-field-rename-after-block-quote.rs",
             {"Ordinary": declaration(field("incoming", rename="wire"))}),
            ("comments/kept-public-rename-after-block-control.rs",
             {"Ordinary": declaration(field("incoming"), rename="wire")}),
            ("comments/kept-public-rename-after-block-quote.rs",
             {"Ordinary": declaration(field("incoming"), rename="wire")}),
            ("comments/kept-struct-after-multiline-doc-attribute.rs", {"Ordinary": declaration(field("incoming"))}),
            ("comments/kept-struct-with-from-in-doc-text.rs", {"PublicType": declaration(field("incoming"))}),
        )
        self.assert_struct_fixtures(cases)

    def test_enum_rename_after_block_comments(self):
        for name in ("comments/kept-enum-after-block-quote.rs", "comments/kept-enum-after-balanced-block-quotes-control.rs"):
            with self.subTest(path=name):
                self.assert_projection(collect([FIXTURES / name]), enums={"Example": example_enum()})

    def test_helper_conversion_refusals_with_comments(self):
        cases = {
            "comments/refused-helper-block-backslash-end.rs": helper_source("/* \\*/\n", post="\n// \\"),
            "comments/refused-helper-block-escape-quote.rs": helper_source('/* \\" */\n', post='\n// \\"'),
            "comments/refused-helper-block-holds-line.rs": helper_source("/* // \" */\n", post='\n// "'),
            "comments/refused-helper-char-in-line.rs": helper_source("// '\n", post="\n/* ' */"),
            "comments/refused-helper-empty-block.rs": helper_source("/**/\n", post="\n/***/"),
            "comments/refused-helper-inline-in-attr-quote.rs": helper_source("", attr='#[serde(rename = "w", /* " */ from /* , */ = "Inner")]'),
            "comments/refused-helper-inline-in-attr.rs": helper_source("", attr='#[serde(/* x */ from = "Inner")]'),
            "comments/refused-helper-line-opens-block-quote.rs": helper_source('// /* " \n', post='\n// " */'),
            "comments/refused-helper-line-opens-block.rs": helper_source("// /* not a block\n", post="\n// */ also not"),
            "comments/refused-helper-multiline-block-attr-text.rs": helper_source('/*\n#[serde(rename = "x")]\n"\n*/\n', post='\n// "'),
            "comments/refused-helper-nested-block-apostrophe.rs": helper_source("/* it's /* don't */ ok' */\n", post="\n// it's"),
            "comments/refused-helper-nested-block-quote.rs": helper_source('/* a /* b " */ c " */\n', post='\n// tail "'),
            "comments/refused-helper-raw-string-in-block.rs": helper_source('/* r#" */\n', post='\n// "#'),
            "comments/refused-helper-slash-star-slash.rs": helper_source('/*/ " */\n', post='\n// "'),
            "comments/refused-helper-trailing-block-on-attr.rs": helper_source("", post=' /* " */'),
            "comments/refused-helper-trailing-line-on-attr.rs": helper_source("", post=' // " /*'),
        }
        self.assert_conversion_fixtures(cases, "PublicType", HELPER_CONVERSION)

    def test_struct_projection_with_comments(self):
        cases = {
            "comments/kept-block-between-attr-and-item.rs": (public_source("", attr='#[serde(rename = "wire")]', post='\n/* " */'),
                                            ordinary_projection({"rename": "wire"})),
            "comments/kept-comment-attr-before-rename.rs": (public_source('/* #[serde(from = "X")] */\n// #[serde(from = "Y")]\n',
                                                  attr='#[serde(rename = "wire")]'), ordinary_projection({"rename": "wire"})),
            "comments/kept-field-rename-comments.rs": ('/* " */\npub struct Ordinary {\n    /* " */\n    #[serde(rename = "wire")] // "\n'
                                      "    pub incoming: u32, // it's\n}\n", ordinary_projection({}, {"rename": "wire"})),
            "comments/kept-inline-comment-tokens.rs": (public_source("", attr='#[serde(rename /* c */ = /* " */ "wire")]'),
                                      ordinary_projection({"rename": "wire"})),
            "comments/kept-nested-multiline-comment.rs": ('/* outer\n /* #[serde(from = "X")] " */\n #[serde(try_from = "Y")]\n*/\n'
                                         '#[serde(rename = "wire")]\npub struct Ordinary {\n    pub incoming: u32,\n}\n',
                                         ordinary_projection({"rename": "wire"})),
            "comments/kept-trailing-line-after-attr.rs": (public_source("", attr='#[serde(rename = "wire")]', post=' // "'),
                                         ordinary_projection({"rename": "wire"})),
        }
        self.assert_kept_fixtures(cases, "structs")

    def test_opcode_projection_with_comments(self):
        cases = {
            "comments/kept-opcodes-around-comments.rs": OPCODE_SOURCE,
            "comments/kept-opcodes-with-line-comment-at-eof-no-newline-control.rs": OPCODE_SOURCE + "// /* trailing",
        }
        self.assert_opcode_fixtures(cases)

    def test_public_conversion_refusals_with_comments(self):
        cases = {
            "comments/refused-public-attr-split-by-block.rs": public_source("", attr='#[serde(\n    /* " */\n    from = "X",\n)]'),
            "comments/refused-public-line-opens-block.rs": public_source("// /*\n", post="\n// */"),
            "comments/refused-public-nested-block-quote.rs": public_source('/* /* " */ */\n', post='\n// "'),
            "comments/refused-public-pub-comment-struct-quote.rs": public_source("", kw='pub /* " */ struct'),
            "comments/refused-public-pub-comment-struct.rs": public_source("", kw="pub/**/struct"),
        }
        self.assert_conversion_fixtures(cases, "Ordinary", PUBLIC_FROM)

    def test_enum_projection_with_comments(self):
        cases = {
            "comments/kept-enum-rename-all.rs": ('/* /* " */ */\n#[serde(rename_all = "snake_case")]\n// "\npub enum Example {\n'
                                "    Variant, // '\n    /* Gone, */\n}\n",
                                {"Example": {"encoding": "tagged", "repr": None, "serde": {"rename_all": "snake_case"},
                                             "variants": [{"name": "Variant"}]}}),
        }
        self.assert_kept_fixtures(cases, "enums")
