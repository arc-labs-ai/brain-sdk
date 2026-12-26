"""Check that public Rust getters expose their backing DTO fields."""

import unittest

from sdk_tools.api_parity.check import python_dataclass_fields, rust_struct_fields


class RustDtoFieldsTests(unittest.TestCase):
    def test_rust_recognizes_read_only_fields_through_public_getters(self):
        source = """
pub struct Event {
    pub position: u64,
    cursor: String,
    truncated: bool,
    hidden: u32,
}
impl Event {
    pub fn cursor(&self) -> &str {
        &self.cursor
    }
    pub const fn truncated(&self) -> bool {
        self.truncated
    }
    fn hidden(&self) -> u32 {
        self.hidden
    }
    pub fn another_name(&self) -> u32 {
        self.hidden
    }
}
"""
        self.assertEqual(rust_struct_fields(source), {"Event": {"position", "cursor", "truncated"}})

    def test_rust_recognizes_option_fields_through_as_ref_and_as_deref_getters(self):
        source = """
pub struct Path {
    edge: Option<Edge>,
    label: Option<String>,
    hidden: Option<Edge>,
}
impl Path {
    pub fn edge(&self) -> Option<&Edge> {
        self.edge.as_ref()
    }
    pub fn label(&self) -> Option<&str> {
        self.label.as_deref()
    }
    pub fn other(&self) -> Option<&Edge> {
        self.hidden.as_ref()
    }
}
"""
        self.assertEqual(rust_struct_fields(source), {"Path": {"edge", "label"}})


class PythonDataclassFieldsTests(unittest.TestCase):
    def test_python_keyword_field_reports_its_wire_name(self):
        source = """
class Step:
    from_: str
    to: str
    kind_: str
"""
        self.assertEqual(python_dataclass_fields(source), {"Step": {"from", "to", "kind_"}})
