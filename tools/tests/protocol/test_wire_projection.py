"""Server declarations projected to the wire types the SDK compares."""

import unittest
from copy import deepcopy

from sdk_tools.protocol import rust_compare
from sdk_tools.protocol.wire_projection import remote_view_twins, wire_projection


def label_enum(serde):
    return {
        "encoding": "tagged",
        "repr": None,
        "serde": serde,
        "variants": [{"name": "Named"}, {"name": "ProForm"}],
    }


def server_manifest(view_variants=None):
    view = label_enum({"rename_all": "snake_case"})
    if view_variants is not None:
        view["variants"] = view_variants
    return {
        "structs": {
            "Opened": {
                "fields": [
                    {"name": "label", "type": "Label", "serde": {"with": "LabelCodec"}},
                ],
                "serde": {},
            },
        },
        "enums": {
            "LabelCodec": label_enum({"remote": "Label", "rename_all": "snake_case"}),
            "LabelView": view,
        },
        "opcodes": {},
    }


def sdk_manifest():
    return {
        "structs": {
            "Opened": {"fields": [{"name": "label", "type": "LabelView", "serde": {}}], "serde": {}},
        },
        "enums": {"LabelView": label_enum({"rename_all": "snake_case"})},
        "opcodes": {},
    }


def project_server(server, sdk):
    sdk_names = sdk["structs"].keys() | sdk["enums"].keys()
    views = {}
    projected = wire_projection(server, views)
    for kind, codec, remote in remote_view_twins(server, projected, sdk_names):
        del server[kind][codec]
        views[remote] = f"{remote}View"
    return wire_projection(server, views)


class RemoteViewTwinTests(unittest.TestCase):
    def test_remote_codec_reads_as_its_identical_declared_view(self):
        sdk = sdk_manifest()
        server = project_server(server_manifest(), sdk)
        self.assertNotIn("Label", server["enums"])
        self.assertEqual(
            server["structs"]["Opened"]["fields"],
            [{"name": "label", "type": "LabelView", "serde": {}}],
        )
        self.assertEqual(rust_compare.compare(server, wire_projection(sdk, {})), [])

    def test_differently_encoded_view_stays_a_separate_type(self):
        sdk = sdk_manifest()
        server = server_manifest(view_variants=[{"name": "Named"}])
        self.assertEqual(remote_view_twins(server, wire_projection(server, {}), sdk["structs"].keys() | sdk["enums"].keys()), [])
        problems = rust_compare.compare(project_server(server, sdk), wire_projection(sdk, {}))
        self.assertIn("STRUCT Opened.label: TYPE server='Label' sdk='LabelView'", problems)

    def test_sdk_declaring_the_remote_type_keeps_the_codec(self):
        sdk = sdk_manifest()
        sdk["enums"]["Label"] = deepcopy(sdk["enums"]["LabelView"])
        server = server_manifest()
        self.assertEqual(remote_view_twins(server, wire_projection(server, {}), sdk["enums"].keys()), [])


class ValidatedStringTests(unittest.TestCase):
    def test_validated_string_newtype_encodes_as_string(self):
        validated = {"kind": "validated_string_newtype", "fields": [], "serde": {"try_from": "String", "into": "String"}}
        handwritten = {"fields": [], "newtype": "String", "serde": {}}
        server = {"structs": {"WordsView": handwritten}, "enums": {}, "opcodes": {}}
        sdk = {"structs": {"Words": validated}, "enums": {}, "opcodes": {}}
        projected_sdk = wire_projection(sdk, {})
        projected_server = wire_projection(server, {"WordsView": "Words"})
        self.assertEqual(projected_sdk["structs"]["Words"]["newtype"], "String")
        self.assertEqual(projected_server["structs"]["Words"]["newtype"], "String")
        self.assertEqual(rust_compare.compare(projected_server, projected_sdk), [])


if __name__ == "__main__":
    unittest.main()
