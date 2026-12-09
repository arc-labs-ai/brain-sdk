"""Protocol manifest projection fixtures tests."""

from .support import (
    COMMENT_FIXTURES,
    COMPANION,
    EDGE_FIXTURES,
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
            ("combined-r4-unicode-lifetime.rs", [field("incoming", "&'℘ str")]),
            ("mangu-r4/lifetime-forms.rs", [
                field("incoming", "&'a str"), field("raw", "&'r#fn str"),
                field("under", "&'_x9 [u8]"), field("ch", "char"),
            ]),
        ):
            with self.subTest(path=path):
                self.assert_projection(collect([FIXTURES / path]), {"Ordinary": declaration(*fields)})

    def test_separated_metadata(self):
        self.assert_projection(
            collect([FIXTURES / EDGE_FIXTURES / "separated-metadata.rs"]),
            {"Ordinary": declaration(field("incoming", rename="wire"), rename="container")},
            {"Example": example_enum()},
        )

    def test_conversion_refusal_fixtures(self):
        cases = (
            (f"{EDGE_FIXTURES}/separated-public.rs", "Ordinary", PUBLIC_FROM),
            (f"{EDGE_FIXTURES}/attached-zero-gap-control.rs", "Ordinary", PUBLIC_FROM),
            (f"{EDGE_FIXTURES}/separated-helper.rs", "Ordinary",
             "serde conversion struct Fields has its own conversion"),
            ("changu-r4-lexer-probe/realistic.rs", "Ordinary", PUBLIC_FROM),
            ("combined-r1/failure-inputs/missing-conversion.rs", "PublicType",
             "cannot resolve serde conversion struct WireFields"),
            ("combined-r1/failure-inputs/nested-try-from.rs", "PublicType", HELPER_CONVERSION),
            ("combined-r1/failure-inputs/nested-from.rs", "PublicType", HELPER_CONVERSION),
            ("mangu-r1/helper-from.rs", "PublicType",
             "serde conversion struct PublicFields has its own conversion"),
            ("mangu-r1/public-from.rs", "PublicOnlyFrom", PUBLIC_FROM),
            ("changu-r1/public-from.rs", "Pub", PUBLIC_FROM),
            ("nested-try-from-blank-line.rs", "PublicType", HELPER_CONVERSION),
            ("nested-try-from-multiline.rs", "PublicType", HELPER_CONVERSION),
            ("combined-r2-hidden-helper-from.rs", "PublicType", HELPER_CONVERSION),
            ("combined-r2-hidden-helper-from-control.rs", "PublicType", HELPER_CONVERSION),
            ("combined-r2-hidden-helper-wrapped-try-from.rs", "PublicType", HELPER_CONVERSION),
            ("combined-r2-hidden-public-from.rs", "PublicType", PUBLIC_FROM),
            ("combined-r3-block-control-helper.rs", "PublicType", HELPER_CONVERSION),
            ("combined-r3-block-quote-helper.rs", "PublicType", HELPER_CONVERSION),
            ("combined-r3-block-quote-public-balanced.rs", "Ordinary", PUBLIC_FROM),
            ("combined-r3-block-quote-required-public.rs", "Ordinary", PUBLIC_FROM),
            ("combined-r3-multiline-with-spaces.rs", "Ordinary", PUBLIC_FROM),
            ("combined-r3-non-serde-multiline-line-boundary.rs", "Ordinary", PUBLIC_FROM),
        )
        for relative, item, error in cases:
            with self.subTest(path=relative):
                path = FIXTURES / relative
                self.assert_projection(
                    collect([path]), errors=[f"{path.name}: struct {item}: {error}"],
                )

    def test_projection_fixtures(self):
        cases = (
            ("changu-r4-lexer-probe/realistic-control.rs",
             {"Plain": declaration(field("incoming", rename="wire"))}),
            ("combined-r1/failure-inputs/blank.rs", {}),
            ("combined-r1/failure-inputs/inline-two-fields.rs", {
                "PublicType": declaration(field("recorded"), field("unknown", "u64")),
            }),
            ("combined-r2-quoted-helper-false-from.rs", {
                "PublicType": declaration(field("recorded"), rename="wire, from = Inner"),
            }),
            ("combined-r2-quoted-public-false-from.rs", {
                "PublicType": declaration(field("incoming"), rename="wire, from = Inner"),
            }),
            ("combined-r2-quoted-public-false-from-control.rs", {
                "PublicType": declaration(field("incoming"), rename="wire from = Inner"),
            }),
            ("standalone-doc-false-from.rs", {"PublicType": declaration(field("incoming"))}),
            ("combined-r3-block-control-public.rs",
             {"Ordinary": declaration(field("incoming"), rename="wire")}),
            ("combined-r3-block-quote-public.rs",
             {"Ordinary": declaration(field("incoming"), rename="wire")}),
            ("combined-r3-block-quote-field.rs",
             {"Ordinary": declaration(field("incoming", rename="wire"))}),
            ("combined-r3-block-quote-field-balanced.rs",
             {"Ordinary": declaration(field("incoming", rename="wire"))}),
            ("combined-r3-split-multiline-doc.rs", {"Ordinary": declaration(field("incoming"))}),
        )
        for relative, structs in cases:
            with self.subTest(path=relative):
                self.assert_projection(collect([FIXTURES / relative]), structs)
        for name in ("combined-r3-block-quote-enum.rs", "combined-r3-block-quote-enum-balanced.rs"):
            with self.subTest(path=name):
                self.assert_projection(collect([FIXTURES / name]), enums={"Example": example_enum()})

    def test_malformed_fixtures_preserve_companion(self):
        paths = [
            FIXTURES / EDGE_FIXTURES / name
            for name in ("orphan-serde.rs", "orphan-serde-control.rs", "inside-enum-variant.rs")
        ]
        paths += [
            FIXTURES / "combined-r1/failure-inputs/truncated.rs",
            FIXTURES / COMMENT_FIXTURES / "refuse-helper-doc-block.rs",
        ]
        for pattern in ("unterminated-*.rs", "serde-unterminated-*.rs"):
            matches = sorted((FIXTURES / COMMENT_FIXTURES).glob(pattern))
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
