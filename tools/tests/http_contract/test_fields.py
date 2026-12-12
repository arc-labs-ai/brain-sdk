from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from sdk_tools.http_contract.bindings import (
    py_kind,
    py_wire_name,
    rust_kind,
    rust_types,
    strip_comments,
    ts_kind,
    ts_types,
)
from sdk_tools.http_contract.fields import contract_fields, contract_kind, kinds_agree

from .fixtures import CONTRACT, RUST_TYPES, TS_TYPES
from .support import build_drift_free_tree, run_gate


class TestPieces(unittest.TestCase):
    """The small decisions, where a regression is cheapest to catch."""

    def test_flatten_expands_rather_than_comparing_a_name(self):
        fields = contract_fields(CONTRACT["dtos"], "SupersedeThingBody")
        self.assertEqual({"label"}, set(fields))

    def test_alias_and_rename_both_count_as_spellings(self):
        fields = contract_fields(CONTRACT["dtos"], "RecallBody")
        self.assertIn("cue", fields["query"][1])
        widgets = contract_fields(CONTRACT["dtos"], "ListWidgetsQuery")
        self.assertIn("type", widgets)
        self.assertIn("widget_type", widgets["type"][1])

    def test_shapes_reduce_to_something_comparable(self):
        self.assertEqual("string", contract_kind("opt(string)"))
        self.assertEqual("list", contract_kind("list(WidgetDto)"))
        self.assertEqual("?", contract_kind("opt(TimeRangeDto)"))
        self.assertEqual("int", rust_kind("Option<u64>"))
        self.assertEqual("list", rust_kind("Vec<String>"))
        self.assertEqual("string", py_kind("Optional[str]"))
        self.assertEqual("list", ts_kind("string[]"))
        self.assertEqual("bigint", ts_kind("bigint"))
        self.assertEqual("bigint", ts_kind("bigint | null"))
        self.assertEqual("list", ts_kind("bigint[]"))

    def test_an_unmodelled_type_is_never_a_shape_finding(self):
        # One side being a nested DTO or a map is not evidence of anything.
        self.assertTrue(kinds_agree("?", "string"))
        self.assertTrue(kinds_agree("int", "?"))
        # TypeScript cannot tell the two numeric kinds apart, so it satisfies both.
        self.assertTrue(kinds_agree("int", "number"))
        self.assertTrue(kinds_agree("float", "number"))
        self.assertFalse(kinds_agree("string", "number"))
        # `bigint` is the TypeScript SDK's 64-bit integer, so it satisfies an
        # `int` and nothing else — it must not land in the undecidable bucket,
        # where a `bigint` declared against a `float` would go unreported.
        self.assertTrue(kinds_agree("int", "bigint"))
        self.assertFalse(kinds_agree("float", "bigint"))
        self.assertFalse(kinds_agree("string", "bigint"))

    def test_python_keyword_dodge_maps_back_to_the_wire_name(self):
        self.assertEqual("from", py_wire_name("from_"))
        self.assertEqual("_private", py_wire_name("_private"))
        self.assertEqual("subject", py_wire_name("subject"))

    def test_rust_skip_fields_never_reach_the_wire(self):
        parsed = rust_types(strip_comments(RUST_TYPES))
        self.assertNotIn("local_only", parsed["RecallInput"])
        self.assertEqual("type", next(k for k in parsed["ListWidgetsQuery"] if k != "limit"))

    def test_uncommitted_baseline_is_reported_and_strict_mode_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = build_drift_free_tree(Path(tmp))
            code, out = run_gate(root)
            self.assertEqual(0, code, out)
            self.assertIn("UNCOMMITTED / DIRTY source tree", out)
            self.assertIn("uncommitted baseline", out)

            strict_code, strict_out = run_gate(root, strict=True)
            self.assertEqual(2, strict_code, strict_out)
            self.assertIn("requires a committed baseline", strict_out)

    def test_typescript_comments_do_not_swallow_interface_members(self):
        # A doc comment reading `>= 1` once took the parser's depth negative and
        # dropped every member after it, silently.
        parsed = ts_types(strip_comments(TS_TYPES, backtick=True))
        self.assertEqual({"type", "limit"}, set(parsed["ListWidgetsQuery"]))
