"""Protocol manifest projection fixtures tests."""

from .support import (
    COMPANION,
    FIXTURES,
    HELPER_CONVERSION,
    PUBLIC_FROM,
    ProjectionAssertions,
    assert_file_isolated,
    collect,
    declaration,
    example_enum,
    field,
)


class ManifestProjectionFixtureTests(ProjectionAssertions):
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

    def test_separated_metadata(self):
        self.assert_projection(
            collect([FIXTURES / "attributes/kept-separated-rename-metadata.rs"]),
            {"Ordinary": declaration(field("incoming", rename="wire"), rename="container")},
            {"Example": example_enum()},
        )

    def test_conversion_refusal_fixtures(self):
        cases = (
            ("attributes/refused-helper-from-separated.rs", "Ordinary",
             "serde conversion struct Fields has its own conversion"),
            ("attributes/refused-public-from-adjacent-control.rs", "Ordinary", PUBLIC_FROM),
            ("attributes/refused-public-from-after-multiline-attribute.rs", "Ordinary", PUBLIC_FROM),
            ("attributes/refused-public-from-multiline-with-spaces.rs", "Ordinary", PUBLIC_FROM),
            ("attributes/refused-public-from-separated.rs", "Ordinary", PUBLIC_FROM),
            ("comments/refused-helper-from-after-block-control.rs", "PublicType", HELPER_CONVERSION),
            ("comments/refused-helper-from-after-block-quote.rs", "PublicType", HELPER_CONVERSION),
            ("comments/refused-public-from-after-balanced-block-quotes-control.rs", "Ordinary", PUBLIC_FROM),
            ("comments/refused-public-from-after-block-quote.rs", "Ordinary", PUBLIC_FROM),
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
                path = FIXTURES / relative
                self.assert_projection(
                    collect([path]), errors=[f"{path.name}: struct {item}: {error}"],
                )

    def test_kept_declarations_and_metadata(self):
        cases = (
            ("attributes/kept-field-rename-with-derive-control.rs",
             {"Plain": declaration(field("incoming", rename="wire"))}),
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
            ("conversions/kept-helper-rename-with-comma-and-from.rs", {
                "PublicType": declaration(field("recorded"), rename="wire, from = Inner"),
            }),
            ("conversions/kept-public-rename-with-comma-and-from.rs", {
                "PublicType": declaration(field("incoming"), rename="wire, from = Inner"),
            }),
            ("conversions/kept-public-rename-with-from-control.rs", {
                "PublicType": declaration(field("incoming"), rename="wire from = Inner"),
            }),
            ("declarations/kept-empty-input.rs", {}),
            ("declarations/kept-inline-two-fields.rs", {
                "PublicType": declaration(field("recorded"), field("unknown", "u64")),
            }),
        )
        for relative, structs in cases:
            with self.subTest(path=relative):
                self.assert_projection(collect([FIXTURES / relative]), structs)
        for name in ("comments/kept-enum-after-block-quote.rs", "comments/kept-enum-after-balanced-block-quotes-control.rs"):
            with self.subTest(path=name):
                self.assert_projection(collect([FIXTURES / name]), enums={"Example": example_enum()})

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
