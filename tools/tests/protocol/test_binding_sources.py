"""Check shared string types and their use in binding fields."""

import unittest

from sdk_tools.protocol.binding_sources import extract_python, extract_typescript, rust_shape


class SharedBindingTests(unittest.TestCase):
    def test_python_shared_string_newtype_and_literal(self):
        source = """
Path = NewType("Path", str)
Reason = Literal["bad_quote", "bad_source"]
Count = NewType("Count", int)

class Refusal(TypedDict):
    reason: Reason
    path: Path
    count: Count
"""
        fields = extract_python(source)["structs"]["Refusal"]["fields"]
        self.assertEqual(
            {field["name"]: field["shape"] for field in fields},
            {"reason": "str", "path": "str", "count": "scalar"},
        )

    def test_typescript_const_array_spreads_and_inline_indexed_access(self):
        source = """
export type Path = `facts[${number}]${string}`;
const known = ["Year", "Month"] as const;
const precisions = [...known, "Unknown"] as const;
const numeric = [1, 2] as const;
const mixed = [...numeric, "Unknown"] as const;
export type TimePrecision = (typeof precisions)[number];
export type MixedPrecision = (typeof mixed)[number];
export interface Projection {
  path: Path;
  source: (typeof known)[number];
  assertion: TimePrecision;
  mixed: MixedPrecision;
}
"""
        fields = extract_typescript(source)["structs"]["Projection"]["fields"]
        self.assertEqual(
            {field["name"]: field["shape"] for field in fields},
            {"path": "str", "source": "str", "assertion": "str", "mixed": "scalar"},
        )


class RustShapeTests(unittest.TestCase):
    def test_a_capped_list_and_an_alias_of_one_are_lists(self):
        ref = {"structs": {}, "aliases": {"HitClaims": "Capped<HitClaim, MAX_HIT_CLAIMS>"}}
        self.assertEqual(rust_shape("Capped<String, MAX_VALUE_CLASSES>", ref), "list(str)")
        self.assertEqual(rust_shape("HitClaims", ref), "list(scalar)")
        self.assertEqual(rust_shape("Option<HitClaims>", ref), "opt(list(scalar))")
