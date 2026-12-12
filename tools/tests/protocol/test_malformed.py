"""File refusals and isolation for malformed Rust input."""

from .support import (
    COMPANION,
    FIXTURES,
    OPCODE_SOURCE,
    ProjectionAssertions,
    assert_file_isolated,
    assert_syntax_error,
    collect,
    declaration,
    field,
    helper_source,
    parse_source,
)


class MalformedInputTests(ProjectionAssertions):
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

    def test_malformed_fixtures_preserve_companion(self):
        malformed = FIXTURES / "malformed"
        paths = [
            malformed / "refused-orphan-serde-attribute.rs",
            malformed / "refused-unterminated-constant-control.rs",
            malformed / "refused-unterminated-variant-rename.rs",
            malformed / "refused-truncated-struct.rs",
            malformed / "refused-inner-doc-after-helper-attribute.rs",
        ]
        for pattern in ("refused-unterminated-open-*.rs", "refused-unterminated-serde-*.rs"):
            matches = sorted(malformed.glob(pattern))
            self.assertTrue(matches, pattern)
            paths.extend(matches)
        companion = collect([COMPANION])
        for path in paths:
            with self.subTest(path=path.name):
                assert_file_isolated(self, collect([path, COMPANION]), path.name, companion)

    def test_valid_companion_projection(self):
        self.assert_projection(
            collect([COMPANION]), {"Good": declaration(field("x", "u8"))},
            enums={"Opcode": {
                "encoding": "tagged", "repr": None, "serde": {},
                "variants": [{"name": "Z", "discriminant": 127}],
            }},
            opcodes={"Z": 127},
        )

    def test_inner_doc_after_helper_attribute_omits_file(self):
        name = "malformed/refused-inner-doc-after-helper-attribute.rs"
        source = helper_source('/** doc " */\n', post='\n/*! inner " */')
        self.assert_fixture_source(name, source)
        manifest = parse_source(source)
        self.assertEqual(manifest["structs"], {})
        self.assertEqual(manifest["enums"], {})
        assert_syntax_error(self, manifest, "input.rs")

    def test_unterminated_lexical_fixtures_omit_file(self):
        cases = {
            "malformed/refused-unterminated-open-block.rs": "/* never closed\n" + OPCODE_SOURCE,
            "malformed/refused-unterminated-open-byte-string.rs": OPCODE_SOURCE + 'const S: &[u8] = b"abc;\n',
            "malformed/refused-unterminated-open-char.rs": OPCODE_SOURCE + "const C: char = '\\';\n",
            "malformed/refused-unterminated-open-nested-block.rs": "/* /* */\n" + OPCODE_SOURCE,
            "malformed/refused-unterminated-open-raw-string.rs": OPCODE_SOURCE + 'const S: &str = r#"abc";\n',
            "malformed/refused-unterminated-open-string.rs": OPCODE_SOURCE + 'const S: &str = "never closed;\n',
        }
        for name, source in cases.items():
            with self.subTest(path=name):
                source += "pub struct Leak {\n    pub y: u8,\n}\n"
                self.assert_fixture_source(name, source)
                manifest = parse_source(source)
                self.assertEqual(manifest["structs"], {})
                self.assertEqual(manifest["enums"], {})
                assert_syntax_error(self, manifest, "input.rs")
