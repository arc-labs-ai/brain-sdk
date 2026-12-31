from __future__ import annotations

import copy
import tempfile
import unittest
from pathlib import Path

from sdk_tools.http_contract.bindings import (
    py_kind,
    py_types,
    py_wire_name,
    rust_kind,
    rust_types,
    strip_comments,
    ts_kind,
    ts_types,
)
from sdk_tools.http_contract.fields import (
    Report,
    compare_route,
    contract_fields,
    contract_kind,
    kinds_agree,
)
from sdk_tools.http_contract.routes import TS_JSON, TYPES

from .fixtures import CONTRACT, RUST_TYPES, TS_TYPES
from .support import build_drift_free_tree, build_tree, findings, run_gate


DECIMAL_CODECS = """
const DECIMAL_REQUEST_KEYS = new Set(["session"]);
const DECIMAL_RESPONSE_KEYS = new Set(["sessionId"]);
"""


class TestPieces(unittest.TestCase):
    """The small decisions, where a regression is cheapest to catch."""

    def test_flatten_expands_rather_than_comparing_a_name(self):
        fields = contract_fields(CONTRACT["dtos"], "SupersedeThingBody")
        self.assertEqual({"label"}, set(fields))

    def test_flatten_expands_an_optional_response_dto(self):
        dtos = {
            "Relation": {"fields": [
                {"name": "typed", "shape": "opt(Typed)", "serde": {"flatten": True}}
            ]},
            "Typed": {"fields": [{"name": "version", "shape": "int"}]},
        }
        self.assertEqual({"version": ("int", {"version"})}, contract_fields(dtos, "Relation"))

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

    def test_python_from_dict_exposes_the_subclass_returned_for_a_typed_label(self):
        parsed = py_types("""
class Relation:
    label: RelationLabel

    def from_dict(cls, row):
        if "typed" in row["label"]:
            return TypedRelation(**row)
        return cls(**row)

class TypedRelation(Relation):
    version: int

class UnusedRelation(Relation):
    local_only: bool
""")
        self.assertEqual({"label": "?", "version": "int"}, parsed["Relation"])

    def test_rust_skip_fields_never_reach_the_wire(self):
        parsed = rust_types(strip_comments(RUST_TYPES))
        self.assertNotIn("local_only", parsed["RecallInput"])
        self.assertEqual("type", next(k for k in parsed["ListWidgetsQuery"] if k != "limit"))

    def test_rust_response_uses_flattened_wire_fields_behind_serde_conversions(self):
        parsed = rust_types("""
pub enum Identity {
    Typed,
}
validated_by! { Identity => IdentityFields }
struct IdentityFields {
    /// An ID returned by `Relation::get`.
    relation_id: Option<String>,
}
pub struct Relation {
    pub identity: Identity,
}
validated_by! { Relation => RelationFields }
http_object! {
    struct RelationFields {
        #[serde(flatten)]
        identity: Identity,
        #[serde(flatten)]
        extra: Option<Extra>,
    }
}
pub struct Extra {
    #[serde(deserialize_with = "ingested_at_nanos")]
    pub ingested_at: u64,
}
pub struct GraphEdge {
    #[serde(flatten)]
    label: UntaggedLabel,
}
""")
        self.assertEqual({"relation_id": "string"}, parsed["IdentityFields"])
        self.assertEqual(
            {"relation_id": "string", "ingested_at": "string"}, parsed["Relation"]
        )
        self.assertNotIn("GraphEdge", parsed)

    def test_rust_http_object_declares_its_struct_with_serde_attributes(self):
        parsed = rust_types(strip_comments("""
http_object! {
    /// `tombstone_entity` result.
    #[derive(Clone, Debug)]
    pub struct TombstoneResult {
        /// Brain-assigned request identifier from the response header.
        #[serde(default, skip_serializing_if = "Option::is_none")]
        pub server_request_id: Option<crate::ServerRequestId>,
        #[serde(rename = "at")]
        pub tombstoned_at_unix_nanos: u64,
        #[serde(default)]
        #[serde(deserialize_with = "object_shape::wire")]
        pub polarity: Option<String>,
        #[serde(skip)]
        pub local_only: bool,
    }
}

http_object! {
    #[serde(untagged)]
    enum Label {
        Display { label: String },
    }
}
"""))
        self.assertEqual(
            {"server_request_id": "?", "at": "int", "polarity": "string"},
            parsed["TombstoneResult"],
        )
        self.assertNotIn("Label", parsed)

    def test_typescript_cursor_record_spreads_its_wire_keys_into_the_query(self):
        parsed = ts_types("""
export type InspectCollection =
  | "assertions"
  | "detect_findings";
export interface InspectQuery {
  trace?: boolean;
  cursors?: Partial<Record<InspectCollection, string>>;
}
""")
        self.assertEqual(
            {"trace": "bool", "assertions": "string", "detect_findings": "string"},
            parsed["InspectQuery"],
        )

    def test_typescript_uses_the_json_decoders_string_shape_for_a_bigint(self):
        parsed = ts_types(
            """
export interface WriteResult {
  ingestedAt: bigint;
  sessionId: bigint;
}
""",
            'if (key === "ingestedAt") { out[key] = decimalU64(v, key); }',
        )
        self.assertEqual(
            {"ingested_at": "string", "session_id": "bigint"}, parsed["WriteResult"]
        )

    def test_typescript_relation_records_include_fields_from_both_identity_arms(self):
        parsed = ts_types("""
interface Endpoints {
  fromEntity: string;
}
export interface Typed extends Endpoints {
  relationId: string;
  ordinal?: never;
}
export interface Projected {
  assertionId: string;
  ordinal: number;
}
export type Relation = Typed | (Endpoints & Projected);
""")
        self.assertEqual({
            "from_entity": "string",
            "relation_id": "string",
            "assertion_id": "string",
            "ordinal": "number",
        }, parsed["Relation"])

    def test_sse_checks_event_fields_and_both_subscription_methods(self):
        route = {
            "method": "GET", "path": "/v1/subscribe", "streaming": "sse",
            "query": "SubscribeQuery", "response": "SubscriptionEventDto",
        }
        dtos = {
            "SubscribeQuery": {"fields": [{"name": "max_inflight", "shape": "opt(int)"}]},
            "SubscriptionEventDto": {"fields": [{"name": "lsn", "shape": "int"}]},
        }
        bindings = [
            {"method": "subscribe", "req": ["SubscribeQuery"], "resp": "Subscription"},
            {"method": "subscribe_resuming", "req": ["ResumeQuery"], "resp": "Subscription"},
        ]
        sdk = {
            "bindings": {("GET", "/v1/subscribe"): bindings},
            "types": {"SubscribeQuery": {"max_inflight": "int"}, "ResumeQuery": {},
                      "SubscriptionEvent": {"lsn": "string"}},
        }
        report = Report()
        compare_route(report, route, dtos, {"rust": sdk})
        self.assertEqual({"rust": 1}, report.bound)
        self.assertEqual([], report.advisory)
        findings = report.findings["rust"]
        self.assertEqual(3, len(findings))
        self.assertEqual(2, sum("lsn: edge int / sdk string" in row for row in findings))
        self.assertEqual(1, sum("edge-only" in row and "max_inflight" in row for row in findings))
    def test_rust_projects_private_and_restricted_fields(self):
        parsed = rust_types("""
pub struct InspectQuery {
    #[serde(skip_serializing_if = "Option::is_none")]
    as_of: Option<u64>,
    #[serde(rename = "limit")]
    pub(crate) section_limit: u32,
    #[serde(serialize_with = "as_decimal_opt")]
    session: Option<u64>,
}
""")
        self.assertEqual({"as_of": "int", "limit": "int", "session": "string"}, parsed["InspectQuery"])

    def test_rust_skips_private_fields_with_serde_skip(self):
        parsed = rust_types("""
pub struct Event {
    pub id: u64,
    #[serde(skip)]
    cursor: String,
}
""")
        self.assertEqual({"id": "int"}, parsed["Event"])

    def test_rust_tuple_and_fieldless_structs_have_no_fields(self):
        parsed = rust_types("""
pub struct DecimalU64(u64);
pub struct Named {
    value: u64,
}
pub struct Empty {
}
""")
        self.assertEqual({}, parsed.get("DecimalU64", {}))
        self.assertEqual({}, parsed.get("Empty", {}))
        self.assertEqual({"value": "int"}, parsed["Named"])

    def test_uncommitted_baseline_is_reported_and_strict_mode_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = build_drift_free_tree(Path(tmp))
            (root / TS_JSON).write_text(DECIMAL_CODECS)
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

    def test_rust_projects_multiline_decimal_serializers(self):
        parsed = rust_types("""
pub struct Input {
    #[serde(
        skip_serializing_if = "Option::is_none",
        serialize_with = "as_decimal_opt"
    )]
    pub session: Option<u64>,
    #[serde(serialize_with = "as_decimal_vec_opt")]
    pub sessions: SessionIds,
}
""")
        self.assertEqual({"session": "string", "sessions": "list"}, parsed["Input"])

    def test_python_projects_decimal_get_decoder(self):
        parsed = py_types("""
class Result:
    x: int

    @classmethod
    def from_dict(cls, d):
        return cls(x=_decimal_uint(d.get("x"), "x"))
""")
        self.assertEqual({"x": "string"}, parsed["Result"])

    def test_typescript_projects_only_directional_decimal_keys(self):
        contract = copy.deepcopy(CONTRACT)
        route = next(
            route for route in contract["routes"] if route["path"] == "/v1/recall"
        )
        contract["dtos"][route["request_body"]]["fields"].extend(
            [
                {"name": "session", "shape": "string"},
                {"name": "occurred_at_unix_nanos", "shape": "string"},
            ]
        )
        contract["dtos"][route["response"]]["fields"].extend(
            [
                {"name": "session", "shape": "int"},
                {"name": "session_id", "shape": "string"},
            ]
        )
        typescript = TS_TYPES.replace(
            "export interface RecallInput {",
            "export interface RecallInput {\n  session: bigint;\n  occurredAtUnixNanos: bigint;",
        ).replace(
            "export interface RecallResult {",
            "export interface RecallResult {\n  session: bigint;\n  sessionId: bigint;",
        )
        with tempfile.TemporaryDirectory() as tmp:
            root = build_tree(Path(tmp), contract=contract)
            (root / TS_JSON).write_text(DECIMAL_CODECS)
            (root / TYPES["typescript"]).write_text(typescript)
            _, out = run_gate(root)
        relevant = {
            row
            for row in findings(out)
            if row[0] == "typescript"
            and row[2] == "POST /v1/recall"
            and row[4].split(":")[0] in {"session", "session_id", "occurred_at_unix_nanos"}
        }
        self.assertEqual(
            {
                (
                    "typescript",
                    "shape",
                    "POST /v1/recall",
                    "request",
                    "occurred_at_unix_nanos: edge string / sdk bigint",
                ),
            },
            relevant,
            out,
        )

    def test_missing_typescript_decimal_set_is_unusable(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = build_drift_free_tree(Path(tmp))
            for direction in ("REQUEST", "RESPONSE"):
                with self.subTest(direction=direction):
                    codecs = DECIMAL_CODECS.replace(
                        f"DECIMAL_{direction}_KEYS", "OTHER_KEYS"
                    )
                    (root / TS_JSON).write_text(codecs)
                    code, out = run_gate(root)
                    self.assertEqual(1, code, out)
                    self.assertRegex(out, r"typescript[^\n]*\[UNUSABLE\]")
                    self.assertIn(f"missing DECIMAL_{direction}_KEYS Set literal", out)
