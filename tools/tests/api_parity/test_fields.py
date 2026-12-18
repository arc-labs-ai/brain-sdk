"""Check that public Rust getters expose their backing DTO fields."""

import unittest

from sdk_tools.api_parity.check import rust_struct_fields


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
