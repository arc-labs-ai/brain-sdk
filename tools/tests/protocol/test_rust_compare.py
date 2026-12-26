"""Wire comparison for transparent Rust newtypes."""

import unittest

from sdk_tools.protocol import rust_compare


def manifest(structs, aliases=None):
    return {
        "structs": structs,
        "aliases": aliases if aliases is not None else {},
        "enums": {},
        "opcodes": {},
    }


def newtype(inner):
    return {"fields": [], "newtype": inner, "serde": {"transparent": True}}


class TransparentNewtypeTests(unittest.TestCase):
    def setUp(self):
        self.server = manifest({"X": newtype("Inner")})

    def test_matching_newtype(self):
        sdk = manifest({"X": newtype("Inner")})
        self.assertEqual(rust_compare.compare(self.server, sdk), [])

    def test_matching_alias(self):
        sdk = manifest({}, {"X": "Inner"})
        self.assertEqual(rust_compare.compare(self.server, sdk), [])

    def test_different_inner_type(self):
        for sdk in (manifest({"X": newtype("Other")}), manifest({}, {"X": "Other"})):
            with self.subTest(sdk=sdk):
                self.assertEqual(
                    rust_compare.compare(self.server, sdk),
                    ["STRUCT X: newtype server='Inner' sdk='Other'"],
                )

    def test_missing_newtype(self):
        self.assertEqual(
            rust_compare.compare(self.server, manifest({})),
            ["STRUCT X: newtype server='Inner' sdk=None"],
        )

    def test_field_compares_by_inner_type(self):
        self.server["structs"]["Response"] = {
            "fields": [{"name": "value", "type": "X", "serde": {}}],
            "serde": {},
        }
        sdk = manifest(
            {
                "Response": {
                    "fields": [{"name": "value", "type": "Inner", "serde": {}}],
                    "serde": {},
                },
            },
            {"X": "Inner"},
        )
        self.assertEqual(rust_compare.compare(self.server, sdk), [])

    def test_same_named_field_reports_only_the_newtype(self):
        for ty in ("X", "Option<X>"):
            with self.subTest(ty=ty):
                field = {"fields": [{"name": "value", "type": ty, "serde": {}}], "serde": {}}
                server = manifest({"X": newtype("Inner"), "Response": field})
                sdk = manifest({"X": newtype("Other"), "Response": field})
                self.assertEqual(
                    rust_compare.compare(server, sdk),
                    ["STRUCT X: newtype server='Inner' sdk='Other'"],
                )
