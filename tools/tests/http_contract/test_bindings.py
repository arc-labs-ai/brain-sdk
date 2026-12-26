from __future__ import annotations

import contextlib
import io
import json
import re
import tempfile
import textwrap
import unittest
from pathlib import Path

from sdk_tools.http_contract import check, routes
from sdk_tools.http_contract.bindings import strip_comments

from .fixtures import CONTRACT, RUST_CLIENT, RUST_TYPES
from .support import build_drift_free_tree, build_tree, run_gate


class TestBindingHazards(unittest.TestCase):
    def test_a_route_quoted_in_a_comment_does_not_bind_the_method(self):
        """Both clients mention a dead route in a comment above the live call."""
        with tempfile.TemporaryDirectory() as tmp:
            root = build_tree(Path(tmp))
            code, out = run_gate(root)
        # Had the comment bound, /v1/widgets would be unbound and the three
        # `type`/`limit`/`next_cursor` fields would read as edge-only.
        self.assertNotIn("no client method takes this route", out)
        self.assertNotIn("next_cursor", out)

    def test_a_route_quoted_in_a_docstring_does_not_bind_the_method(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = build_tree(Path(tmp))
            code, out = run_gate(root)
        self.assertNotIn("/v1/recall-v0", out)

    def test_a_url_scheme_on_the_call_line_does_not_eat_the_route(self):
        """`https://` is not a comment; the Rust fixture puts one on the call line."""
        stripped = strip_comments(RUST_CLIENT)
        self.assertIn('"/v1/widgets"', stripped)
        self.assertNotIn("api.example.invalid before", stripped)

    def test_two_matching_methods_are_compared_and_count_as_one_route(self):
        doubled = RUST_CLIENT.replace(
            "    pub async fn get_thing",
            '    pub async fn peek_thing(&self, thing_id: &str) -> Result<Thing, BrainHttpError> {\n'
            '        self.send(reqwest::Method::GET, &format!("/v1/things/{}", thing_id), None::<&()>, true).await\n'
            "    }\n\n    pub async fn get_thing",
        )
        with tempfile.TemporaryDirectory() as tmp:
            root = build_drift_free_tree(Path(tmp))
            (root / "rust/src/http/client.rs").write_text(doubled)
            code, out = run_gate(root)
        self.assertEqual(0, code, out)
        self.assertEqual(2, out.count("rust         4/4 routes"), out)

    def test_a_client_the_parser_cannot_read_is_unusable_not_clean(self):
        """A binder that recognises nothing finds nothing, which reads as green."""
        macro_client = """
impl BrainHttpClient {
    route!(recall, POST, "/v1/recall");
    route!(list_widgets, GET, "/v1/widgets");
    route!(get_thing, GET, "/v1/things/{}");
    route!(supersede_thing, POST, "/v1/things/{}/supersede");
}
"""
        with tempfile.TemporaryDirectory() as tmp:
            root = build_tree(Path(tmp), rust_client=macro_client)
            code, out = run_gate(root)
        self.assertEqual(1, code)
        self.assertIn("UNUSABLE", out)
        self.assertIn("this result means nothing", out)


class TestAdvisoryNotFailure(unittest.TestCase):
    def test_a_body_the_manifest_declares_no_dto_for_is_advisory(self):
        """The manifest is generated; an unmodelled extractor looks like this."""
        contract = json.loads(json.dumps(CONTRACT))
        for route in contract["routes"]:
            if route["path"] == "/v1/recall":
                route["request_body"] = None
        with tempfile.TemporaryDirectory() as tmp:
            root = build_tree(Path(tmp), contract=contract)
            code, out = run_gate(root)
        self.assertIn("declares no request DTO for this route", out)
        self.assertNotIn("include_trace", out)

    def test_an_undeclared_rust_response_type_fails_the_gate(self):
        """A Rust response struct the parser cannot read compares no fields."""
        contract = json.loads(json.dumps(CONTRACT))
        for route in contract["routes"]:
            if route["path"] == "/v1/things/{id}":
                route["response"] = "ListWidgetsResponseDto"
        rust = RUST_CLIENT.replace(
            "pub async fn get_thing(&self, thing_id: &str) -> Result<Thing, BrainHttpError>",
            "pub async fn get_thing(&self, thing_id: &str) -> Result<ThingStream, BrainHttpError>",
        )
        with tempfile.TemporaryDirectory() as tmp:
            root = build_tree(Path(tmp), contract=contract, rust_client=rust)
            code, out = run_gate(root)
        self.assertEqual(1, code)
        self.assertRegex(out, r"undeclared\s+GET /v1/things/\{id\}\s+response\s+ThingStream")

    def test_an_unparsed_rust_response_struct_fails_the_gate(self):
        """The struct exists in source but in a form the parser does not read."""
        rust = RUST_TYPES.replace("pub struct Thing {", "pub struct Thing<T> {")
        with tempfile.TemporaryDirectory() as tmp:
            root = build_tree(Path(tmp))
            (root / "rust/src/http/types.rs").write_text(rust)
            code, out = run_gate(root)
        self.assertEqual(1, code)
        self.assertRegex(out, r"undeclared\s+GET /v1/things/\{id\}\s+response\s+Thing\n")

    def test_a_clean_tree_of_http_object_types_exits_zero(self):
        """Every Rust struct wrapped in `http_object!` reads as declared."""
        rust = (
            RUST_TYPES.replace("    pub include_trace: Option<bool>,\n", "")
            .replace("    pub latency_ms: u64,\n", "")
            .replace("    pub count: String,", "    pub count: u32,")
        )
        rust = re.sub(
            r"^#\[derive\(Deserialize\)\]\n(pub struct \w+ \{.*?\n\})",
            lambda m: "http_object! {\n" + textwrap.indent(m[1], "    ") + "\n}",
            rust,
            flags=re.M | re.S,
        )
        self.assertIn("http_object! {\n    pub struct Thing {", rust)
        contract = json.loads(json.dumps(CONTRACT))
        contract["dtos"]["RecallBody"]["fields"] = [
            f for f in contract["dtos"]["RecallBody"]["fields"] if f["name"] != "scope"
        ]
        with tempfile.TemporaryDirectory() as tmp:
            root = build_tree(Path(tmp), contract=contract)
            (root / "rust/src/http/types.rs").write_text(rust)
            saved = dict(routes.CLIENTS)
            stdout = io.StringIO()
            try:
                routes.CLIENTS.clear()
                routes.CLIENTS["rust"] = saved["rust"]
                with contextlib.redirect_stdout(stdout):
                    code = check.main(["--root", str(root)])
            finally:
                routes.CLIENTS.clear()
                routes.CLIENTS.update(saved)
        self.assertEqual(0, code, stdout.getvalue())
        self.assertNotIn("not a declared type", stdout.getvalue())

    def test_a_clean_tree_exits_zero(self):
        """Without this the suite only ever proves the gate can say no."""
        rust = (
            RUST_TYPES.replace("    pub include_trace: Option<bool>,\n", "")
            .replace("    pub latency_ms: u64,\n", "")
            .replace("    pub count: String,", "    pub count: u32,")
        )
        contract = json.loads(json.dumps(CONTRACT))
        contract["dtos"]["RecallBody"]["fields"] = [
            f for f in contract["dtos"]["RecallBody"]["fields"] if f["name"] != "scope"
        ]
        with tempfile.TemporaryDirectory() as tmp:
            root = build_tree(Path(tmp), contract=contract)
            (root / "rust/src/http/types.rs").write_text(rust)
            # Only Rust is made clean, so the run is narrowed to it.
            saved = dict(routes.CLIENTS)
            try:
                routes.CLIENTS.clear()
                routes.CLIENTS["rust"] = saved["rust"]
                with contextlib.redirect_stdout(io.StringIO()):
                    code = check.main(["--root", str(root)])
            finally:
                routes.CLIENTS.clear()
                routes.CLIENTS.update(saved)
        self.assertEqual(0, code)
