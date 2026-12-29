from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from sdk_tools.http_contract.check import _compare_borrowed, split_borrowed


def _ref(owner: str, shape: str) -> str:
    return f"{owner} references `{shape}`, which has no definition in this manifest"


class TestBorrowedShapes(unittest.TestCase):
    def test_scalar_newtype_preserves_the_borrowed_enums_json_payload(self):
        manifest = {"enums": {"Zone": {
            "serde": {"rename_all": "snake_case"},
            "variants": [{"name": "Offset", "payload": "int"}],
        }}}
        sdk = {
            "structs": {"ZoneOffset": {"newtype": "i32"}},
            "enums": {"Zone": {
                "encoding": "string",
                "serde": {"rename_all": "snake_case"},
                "variants": [{"name": "Offset", "payload": "ZoneOffset"}],
            }},
        }
        self.assertEqual((1, []), _compare_borrowed(manifest, sdk, {}))
        sdk["structs"]["ZoneOffset"]["newtype"] = "String"
        self.assertIn("Zone.offset", _compare_borrowed(manifest, sdk, {})[1][0])

    def test_a_validated_string_newtype_is_a_json_string(self):
        manifest = {"dtos": {"OpenedRoleView": {
            "fields": [{"name": "words", "serde": {}, "shape": "opt(string)"}],
            "serde": {},
        }}}
        sdk = {
            "structs": {
                "RefusalWords": {
                    "kind": "validated_string_newtype",
                    "fields": [],
                    "serde": {"try_from": "String", "into": "String"},
                },
                "OpenedRoleView": {
                    "fields": [{"name": "words", "type": "Option<RefusalWords>", "serde": {}}],
                    "serde": {},
                },
            },
            "enums": {},
        }
        self.assertEqual((1, []), _compare_borrowed(manifest, sdk, {}))
        sdk["structs"]["RefusalWords"]["serde"] = {"try_from": "u32"}
        self.assertIn("OpenedRoleView.words", _compare_borrowed(manifest, sdk, {})[1][0])

    def test_a_name_encoded_enum_ignores_its_native_discriminants(self):
        manifest = {"enums": {"GenericRelationSlot": {
            "serde": {"rename_all": "snake_case"},
            "variants": [{"name": "Object"}, {"name": "Qualifier"}],
        }}}
        sdk = {
            "structs": {},
            "enums": {"GenericRelationSlot": {
                "encoding": "tagged",
                "repr": "u8",
                "serde": {"rename_all": "snake_case"},
                "variants": [
                    {"name": "Object", "discriminant": 0},
                    {"name": "Qualifier", "discriminant": 6},
                ],
            }},
        }
        self.assertEqual((1, []), _compare_borrowed(manifest, sdk, {}))
        sdk["enums"]["GenericRelationSlot"]["variants"].pop()
        self.assertIn(
            "GenericRelationSlot.qualifier", _compare_borrowed(manifest, sdk, {})[1][0]
        )


class TestBorrowedWireTypes(unittest.TestCase):
    def setUp(self) -> None:
        self._dir = tempfile.TemporaryDirectory()
        self.root = Path(self._dir.name)
        wire = self.root / "rust/src/wire/types.rs"
        wire.parent.mkdir(parents=True)
        wire.write_text(
            "pub enum WaitMode {}\npub struct RecallTrace {}\npub enum Known {}\n"
        )

    def tearDown(self) -> None:
        self._dir.cleanup()

    def test_a_reference_to_a_declared_wire_type_is_borrowed(self):
        failures, borrowed = split_borrowed(
            [
                _ref("EncodeBody.wait", "WaitMode"),
                _ref("RecallResponseDto.trace", "Box<RecallTrace>"),
            ],
            self.root,
        )
        self.assertEqual(failures, [])
        self.assertEqual(borrowed, ["WaitMode", "RecallTrace"])

    def test_any_undeclared_name_keeps_the_reference_a_failure(self):
        missing = _ref("SpaceStateDto.counts", "Known<SpaceCounts>")
        failures, _ = split_borrowed([missing], self.root)
        self.assertEqual(failures, [missing])

    def test_other_parse_failures_are_never_borrowed(self):
        other = "EncodeBody: unsupported serde attribute"
        failures, borrowed = split_borrowed([other], self.root)
        self.assertEqual((failures, borrowed), ([other], []))


if __name__ == "__main__":
    unittest.main()
