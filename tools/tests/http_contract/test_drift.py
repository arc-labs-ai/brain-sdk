from __future__ import annotations

from .support import FixtureCase


class TestRoutesStillChecked(FixtureCase):
    def test_every_manifest_route_is_checked_against_every_sdk(self):
        self.assertIn("exposes 4 tenant method+path combos", self.out)
        for lang in ("rust", "python", "typescript"):
            self.assertRegex(self.out, rf"{lang}\s+4/4 routes\s+\[ok\]")


class TestCatchesDrift(FixtureCase):
    def test_1_request_field_no_edge_dto_declares(self):
        """The include_trace case: a parameter the client sends into the void."""
        self.assert_every_sdk(
            "sdk-only", "POST /v1/recall", "request", "include_trace"
        )

    def test_1b_response_field_no_edge_dto_declares(self):
        self.assert_every_sdk("sdk-only", "POST /v1/recall", "response", "latency_ms")

    def test_2_edge_field_no_sdk_surfaces(self):
        """The subject_name/cursor case: a capability no SDK user can reach."""
        self.assert_every_sdk("edge-only", "POST /v1/recall", "request", "scope")

    def test_3_shape_disagreement(self):
        detail = "count: edge int / sdk string"
        self.assert_every_sdk("shape", "GET /v1/things/{id}", "response", detail)
        # ThingDto answers two routes, so it is compared on both — the report
        # names the route a caller would hit, not the DTO they cannot see.
        self.assert_every_sdk(
            "shape", "POST /v1/things/{id}/supersede", "response", detail
        )

    def test_exit_code_is_non_zero(self):
        self.assertEqual(1, self.code, self.out)


class TestStaysQuiet(FixtureCase):
    """The false positives that would get this gate switched off."""

    def _assert_silent(self, *names: str) -> None:
        for name in names:
            self.assertEqual(
                set(),
                self.fields_named(name),
                f"`{name}` must not be reported\n{self.out}",
            )

    def test_serde_alias_is_not_drift(self):
        # `query` is also accepted as `cue`; every SDK spells it `query`.
        self._assert_silent("query", "cue")

    def test_serde_rename_is_not_drift(self):
        # `widget_type` goes out as `type`; TypeScript declares `type`.
        self._assert_silent("widget_type", "type", "limit")
        self.assertEqual(
            set(), {f for f in self.found if f[2] == "GET /v1/widgets"}, self.out
        )

    def test_typescript_camel_case_is_not_drift(self):
        self._assert_silent("max_results", "next_cursor", "answer_kind", "widgets")

    def test_python_keyword_dodge_is_not_drift(self):
        # `from_` is `from` on the wire; it is a keyword, not a rename.
        self._assert_silent("from", "from_")

    def test_flattened_request_body_is_not_drift(self):
        # SupersedeThingBody has no `thing` key on the wire — only `label`.
        self._assert_silent("thing", "label")

    def test_client_side_only_type_is_not_drift(self):
        # The retry policy is never named by a route method, so it is never
        # reached — no allowlist entry keeps it out, the binding does.
        self._assert_silent("max_attempts", "base_url", "local_only")

    def test_transport_headers_are_not_request_fields(self):
        # Following `_request` would add `authorization` to every Python route.
        self._assert_silent("authorization", "accept", "headers")

    def test_path_segments_are_not_request_fields(self):
        # Python names the id as a keyword argument; it is a path segment, not
        # a body key, and reading the signature instead of the body says
        # otherwise on every parameterized route.
        self._assert_silent("thing_id", "id")

    def test_findings_are_only_the_planted_ones(self):
        planted = {"include_trace", "latency_ms", "scope", "count"}
        for found in self.found:
            self.assertIn(
                found[4].split(":")[0],
                planted,
                f"unplanted finding — a false positive: {found}\n{self.out}",
            )

    def test_each_planted_finding_appears_in_every_sdk(self):
        """A finding in one SDK and not the others means a parser, not drift."""
        by_detail: dict[tuple[str, str, str], set[str]] = {}
        for lang, kind, route, where, detail in self.found:
            by_detail.setdefault((kind, route, detail), set()).add(lang)
        for key, langs in by_detail.items():
            self.assertEqual(set(self.LANGS), langs, f"{key} seen only in {langs}")
