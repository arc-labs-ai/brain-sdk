"""Declaration gate coverage for Rust fields projected into SDK bindings."""

import unittest

from sdk_tools.protocol.binding_sources import extract_python, extract_typescript
from sdk_tools.protocol.bindings_compare import (
    EQUIVALENT_TYPES,
    with_flatten_metadata,
    compare,
)


def field(name, ty, **serde):
    return {"name": name, "type": ty, "serde": serde}


def manifest(name, *fields, enums=None):
    return {"structs": {name: {"fields": fields}}, "enums": enums or {}}


class BindingsCompareTest(unittest.TestCase):
    def problems(self, ref, source, lang):
        extract = extract_python if lang == "python" else extract_typescript
        # Include the declarations used by each binding's equivalence checks.
        structs = dict(ref["structs"])
        for rust, binding in EQUIVALENT_TYPES[lang].items():
            if rust not in structs:
                structs[rust] = {"fields": []}
                if lang == "typescript":
                    source += f"\nexport interface {binding} {{\n}}\n"
                else:
                    source += f"\n@dataclass\nclass {binding}:\n    pass\n"
        ref = {**ref, "structs": structs}
        return compare(ref, extract(source), lang)[0]

    def test_default_only_key_preserves_element_shape_and_nullability(self):
        ref = manifest("Request", field("values", "Vec<bool>", default=True))
        source = "export interface Request {\n  values?: boolean[];\n}"
        self.assertEqual([], self.problems(ref, source, "typescript"))
        for annotation in ("number[]", "boolean[] | null"):
            with self.subTest(annotation=annotation):
                problems = self.problems(
                    ref, source.replace("boolean[]", annotation), "typescript"
                )
                self.assertTrue(
                    any("Request.values: SHAPE" in problem for problem in problems)
                )
        required = manifest("Request", field("values", "Vec<bool>"))
        self.assertTrue(
            any(
                "Request.values: SHAPE" in problem
                for problem in self.problems(required, source, "typescript")
            )
        )

    def test_python_string_enum_preserves_string_leaf(self):
        ref = manifest("Request", field("values", "Vec<String>"))
        source = """class Mode(str, Enum):
    ACTIVE = "active"

@dataclass
class Request:
    values: list[Mode]
"""
        self.assertEqual([], self.problems(ref, source, "python"))
        problems = self.problems(
            ref, source.replace("list[Mode]", "list[int]"), "python"
        )
        self.assertTrue(any("Request.values: SHAPE" in problem for problem in problems))

    def test_validated_string_newtype_preserves_leaf_and_wrappers(self):
        ref = manifest("Request", field("values", "Option<Vec<Label>>"))
        ref["structs"]["Label"] = {
            "kind": "validated_string_newtype",
            "serde": {"try_from": "String"},
            "fields": [],
        }
        for lang, source, correct, mismatches in (
            (
                "python",
                "@dataclass\nclass Request:\n    values: Optional[list[str]]\n",
                "Optional[list[str]]",
                ("Optional[list[int]]", "Optional[list[bytes]]", "list[str]"),
            ),
            (
                "typescript",
                "export interface Request {\n  values: string[] | null;\n}",
                "string[] | null",
                ("number[] | null", "Array<Uint8Array> | null", "string[]"),
            ),
        ):
            with self.subTest(lang=lang):
                self.assertEqual([], self.problems(ref, source, lang))
                for annotation in mismatches:
                    with self.subTest(annotation=annotation):
                        problems = self.problems(
                            ref, source.replace(correct, annotation), lang
                        )
                        self.assertEqual(1, len(problems))
                        self.assertIn(
                            "Request.values: SHAPE rust=opt(list(str))", problems[0]
                        )
                for definition in (
                    {"kind": "other", "serde": {"try_from": "String"}},
                    {"kind": "validated_string_newtype", "serde": {"try_from": "u64"}},
                ):
                    other_ref = {
                        **ref,
                        "structs": {
                            **ref["structs"],
                            "Label": {**definition, "fields": []},
                        },
                    }
                    self.assertIn(
                        f"MISSING TYPE Label: no {lang} declaration",
                        self.problems(other_ref, source, lang),
                    )

    def test_python_class_var_excludes_only_class_annotations(self):
        ref = manifest("Event", field("cursor", "u64"))
        source = """@dataclass
class Event:
    type: ClassVar[str] = "event"
    cursor: int
"""
        self.assertEqual([], self.problems(ref, source, "python"))
        self.assertEqual(
            ["Event: EXTRA fields ['extra']"],
            self.problems(ref, source + "    extra: str\n", "python"),
        )

    def test_python_none_union_preserves_option_and_element_shape(self):
        ref = manifest(
            "Request",
            field("values", "Option<Vec<String>>"),
            field("items", "Vec<Option<String>>"),
        )
        source = """class Mode(str, Enum):
    ACTIVE = "active"

@dataclass
class Request:
    values: list[Mode] | None
    items: list[None | str]
"""
        self.assertEqual([], self.problems(ref, source, "python"))
        self.assertEqual(
            ["Request.values: SHAPE rust=opt(list(str)) python=opt(list(num))"],
            self.problems(ref, source.replace("list[Mode]", "list[int]"), "python"),
        )
        self.assertEqual(
            ["Request.items: SHAPE rust=list(opt(str)) python=list(str)"],
            self.problems(ref, source.replace("None | str", "str"), "python"),
        )

    def test_flattened_tag_and_payload_remain_required_declarations(self):
        ref = manifest(
            "Record",
            field("outcome", "Outcome"),
            enums={
                "Outcome": {
                    "encoding": "tagged",
                    "variants": [
                        {"name": "Complete"},
                        {"name": "Failed", "struct": [field("reason", "String")]},
                    ],
                },
            },
        )
        rust = """#[serde(tag = "status", rename_all = "snake_case")]
pub enum Outcome {
    Complete,
    Failed { reason: String },
}
pub struct Record {
    #[serde(flatten)]
    pub outcome: Outcome,
}
"""
        projected = with_flatten_metadata(ref, rust)
        source = """@dataclass
class Record:
    status: str
    reason: Optional[str] = None
"""
        self.assertEqual([], self.problems(projected, source, "python"))
        self.assertEqual(
            ["Record: MISSING fields ['reason']"],
            self.problems(
                projected,
                source.replace("    reason: Optional[str] = None\n", ""),
                "python",
            ),
        )
        self.assertTrue(
            any(
                "Record.reason: SHAPE" in problem
                for problem in self.problems(
                    projected,
                    source.replace("Optional[str]", "Optional[bool]"),
                    "python",
                )
            )
        )
        self.assertIn(
            "Record: MISSING fields ['outcome']", self.problems(ref, source, "python")
        )

    def test_typescript_inline_variant_fields_preserve_payload_shape(self):
        ref = manifest(
            "Record", field("status", "String"), field("reason", "Option<String>")
        )
        source = """export type Record = {
} & (
  | { status: "complete" }
  | { status: "failed"; reason: string }
);
"""
        self.assertEqual([], self.problems(ref, source, "typescript"))
        self.assertEqual(
            ["Record.reason: SHAPE rust=opt(str) typescript=opt(bool)"],
            self.problems(
                ref, source.replace("reason: string", "reason: boolean"), "typescript"
            ),
        )

    def test_typescript_generic_interface_preserves_its_fields(self):
        ref = manifest("Section", field("rows", "Vec<T>"))
        source = "export interface Section<T> {\n  rows: T[];\n}"
        self.assertEqual([], self.problems(ref, source, "typescript"))
        self.assertEqual(
            ["Section.rows: SHAPE rust=list(scalar) typescript=scalar"],
            self.problems(ref, source.replace("T[]", "T"), "typescript"),
        )

    def test_list_frame_equivalence_checks_codec_payload_shape(self):
        ref = manifest("MemoryListResponseFrame", field("items", "Vec<String>"))
        source = "export interface MemoryListResponse {\n  items: string[];\n}"
        self.assertEqual([], self.problems(ref, source, "typescript"))
        self.assertEqual(
            ["MemoryListResponse.items: SHAPE rust=list(str) typescript=list(bool)"],
            self.problems(ref, source.replace("string[]", "boolean[]"), "typescript"),
        )
