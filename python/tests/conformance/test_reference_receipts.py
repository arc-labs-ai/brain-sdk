"""Reference resolution on the wire: a compose refusal names the role or link
it refused, a completed compose stage lists the roles its facts kept open,
space status counts open and ambiguous references and refused facts, and a
thread continuation is an edge kind of its own.

Every shape here is brain-protocol's (``ops/assertion_read.rs``,
``ops/space_state.rs``, ``shared/primitives.rs``, ``ops/graph.rs``)."""

from __future__ import annotations

import copy
import re
from typing import Any, get_args

import pytest

from brain_db_sdk import http
from brain_db_sdk._assertion_receipt import (
    AdmissionDiagnosticKind,
    DesignationFailure,
    decode_compose_refusal,
    decode_fact_field_path,
    decode_opened_role,
)
from brain_db_sdk.errors import ProtocolError
from brain_db_sdk.wire import types as t
from brain_db_sdk.wire.cbor import from_cbor, to_cbor

# Probate filing: a named role whose words are cited nowhere.
ROLE_REFUSAL: dict[str, Any] = {
    "reason": "invalid_reference",
    "path": "facts[3].roles[0]",
    "detail": {
        "kind": "role",
        "relation": "object",
        "slot": "subject",
        "label": "named",
        "words": "Ilse Varga",
        "cause": "uncited",
    },
}

# Ops log "the standby generator tripped", no identity declared.
OPENED_ROLE: dict[str, Any] = {
    "ordinal": 0,
    "path": "facts[0].roles[0]",
    "slot": "subject",
    "label": "described",
    "key": "description",
    "words": "standby generator",
    "cause": "no_identity",
}


def _rows(*rows: object) -> dict[str, Any]:
    return {"rows": list(rows), "total": len(rows), "returned": len(rows)}


def _page(*rows: object) -> dict[str, Any]:
    return {"rows": list(rows), "total": len(rows)}


def _receipt(compose: object) -> dict[str, Any]:
    return {
        "schema_generation_id": bytes(range(32)),
        "detect": "not_run",
        "compose": compose,
        "admit": "not_run",
    }


def _completed(*, opened: dict[str, Any] | None = None, page=_rows) -> dict[str, Any]:
    return {
        "completed": {
            "used": page(),
            "unused": page(),
            "outcomes": page(
                {"ordinal": 1, "outcome": "decoded"},
                {"ordinal": 4, "outcome": {"rejected": copy.deepcopy(ROLE_REFUSAL)}},
            ),
            "opened": _rows(dict(OPENED_ROLE)) if opened is None else opened,
        }
    }


# --- compose refusal detail -------------------------------------------------


def test_a_designation_refusal_names_its_relation_slot_label_words_and_cause() -> None:
    assert decode_compose_refusal(copy.deepcopy(ROLE_REFUSAL)) == ROLE_REFUSAL


def test_uncited_is_the_only_designation_failure() -> None:
    assert get_args(DesignationFailure) == ("uncited",)


@pytest.mark.parametrize("cause", get_args(DesignationFailure))
def test_every_designation_failure_reads_back(cause: str) -> None:
    # Ops log "pump P-7 lost pressure".
    refusal = copy.deepcopy(ROLE_REFUSAL)
    refusal["detail"].update(relation="lose", label="described", words="pump P-7", cause=cause)
    assert decode_compose_refusal(refusal)["detail"] == refusal["detail"]


def test_a_wordless_qualifier_refusal_keeps_its_null_relation_and_words() -> None:
    # Infrastructure ticket: a qualifier with neither relation nor words.
    refusal = copy.deepcopy(ROLE_REFUSAL)
    refusal["path"] = "facts[2].roles[4]"
    refusal["detail"].update(relation=None, slot="qualifiers", words=None, cause="uncited")
    detail = decode_compose_refusal(refusal)["detail"]
    assert detail is not None
    assert (detail["relation"], detail["words"]) == (None, None)


def test_non_ascii_refusal_words_read_back_whole() -> None:
    # Retail chat in French: a described object cited nowhere.
    refusal = copy.deepcopy(ROLE_REFUSAL)
    refusal["detail"].update(slot="object", label="described", words="la cliente épuisée")
    refusal["detail"]["cause"] = "uncited"
    assert decode_compose_refusal(refusal)["detail"] == refusal["detail"]


@pytest.mark.parametrize("cause", ["no_window_fact", "no_prior_fact"])
def test_a_link_refusal_names_its_relation_and_cause(cause: str) -> None:
    refusal = {
        "reason": "invalid_reference",
        "path": "facts[1].links",
        "detail": {"kind": "link", "relation": "appeal", "cause": cause},
    }
    assert decode_compose_refusal(copy.deepcopy(refusal)) == refusal


def test_a_refusal_other_than_invalid_reference_carries_a_null_detail() -> None:
    quote = {"reason": "quote_not_found", "path": "facts[1].quote", "detail": None}
    assert decode_compose_refusal(dict(quote)) == quote


def test_a_detail_that_disagrees_with_its_reason_is_refused() -> None:
    with pytest.raises(ValueError, match="refusal detail"):
        decode_compose_refusal({**ROLE_REFUSAL, "detail": None})
    with pytest.raises(ValueError, match="refusal detail"):
        decode_compose_refusal({**ROLE_REFUSAL, "reason": "quote_not_found"})


def test_a_refusal_without_its_detail_key_is_refused() -> None:
    with pytest.raises(ValueError, match="compose refusal fields"):
        decode_compose_refusal({"reason": "quote_not_found", "path": "facts[1].quote"})


@pytest.mark.parametrize(
    ("field", "value", "refusal"),
    [
        ("words", " Ilse Varga", "refused role words are blank"),
        ("words", "Ilse Varga\u3000", "refused role words are blank"),
        ("words", "Ilse Varga\x85", "refused role words are blank"),
        ("words", "   ", "refused role words are blank"),
        ("words", "", "refused role words are blank"),
        ("words", "x" * 256, "refused role words are blank"),
        ("words", "é" * 128, "refused role words are blank"),
        ("words", 7, "refused role words are blank"),
        ("relation", "", "refused relation words are blank"),
        ("cause", "unknown", "invalid designation failure"),
        ("cause", "no_referent", "invalid designation failure"),
        # A designation the composer can canonicalize is never refused.
        ("cause", "blank", "invalid designation failure"),
        ("cause", "named_without_name", "invalid designation failure"),
        ("cause", "described_with_name", "invalid designation failure"),
        ("cause", "undesignated", "invalid designation failure"),
        ("slot", "nowhere", "invalid refused role slot"),
        ("label", "someone", "invalid refused role label"),
        ("kind", "person", "invalid compose refusal detail kind"),
    ],
)
def test_a_malformed_role_refusal_detail_is_refused(
    field: str, value: object, refusal: str
) -> None:
    row = copy.deepcopy(ROLE_REFUSAL)
    row["detail"][field] = value
    with pytest.raises(ValueError, match=re.escape(refusal)):
        decode_compose_refusal(row)


def test_refusal_words_keep_255_bytes_and_any_non_white_space_edge() -> None:
    refusal = copy.deepcopy(ROLE_REFUSAL)
    refusal["detail"]["words"] = "d" * 255
    assert decode_compose_refusal(refusal)["detail"] == refusal["detail"]
    # Unicode White_Space excludes the byte-order mark, so brain-protocol keeps it.
    refusal["detail"]["words"] = "\ufeffIlse Varga"
    assert decode_compose_refusal(refusal)["detail"] == refusal["detail"]


@pytest.mark.parametrize("field", ["cause", "relation", "words", "slot", "label"])
def test_a_role_refusal_missing_a_field_is_refused(field: str) -> None:
    refusal = copy.deepcopy(ROLE_REFUSAL)
    del refusal["detail"][field]
    with pytest.raises(ValueError, match="role refusal fields"):
        decode_compose_refusal(refusal)


def test_a_role_refusal_with_an_extra_field_is_refused() -> None:
    refusal = copy.deepcopy(ROLE_REFUSAL)
    refusal["detail"]["extra"] = 1
    with pytest.raises(ValueError, match="role refusal fields"):
        decode_compose_refusal(refusal)


def test_a_link_refusal_missing_its_relation_is_refused() -> None:
    refusal = {
        "reason": "invalid_reference",
        "path": "facts[1].links",
        "detail": {"kind": "link", "cause": "no_window_fact"},
    }
    with pytest.raises(ValueError, match="link refusal fields"):
        decode_compose_refusal(refusal)


# --- opened roles -----------------------------------------------------------


def test_an_opened_role_names_its_key_kind_words_and_placement_cause() -> None:
    assert decode_opened_role(dict(OPENED_ROLE)) == OPENED_ROLE


@pytest.mark.parametrize(
    "cause", ["no_agent", "no_identity", "contradicted", "no_referent", "no_members"]
)
def test_every_placement_failure_reads_back(cause: str) -> None:
    assert decode_opened_role({**OPENED_ROLE, "cause": cause})["cause"] == cause


def test_an_opened_role_kept_as_its_words_or_without_words_has_a_null_key() -> None:
    # Chat "They are so cute", kept as its words.
    they = {**OPENED_ROLE, "label": "pro_form", "key": None, "words": "They"}
    assert decode_opened_role(dict(they)) == they
    wordless = {**they, "slot": "participant", "words": None, "cause": "no_members"}
    assert decode_opened_role(dict(wordless)) == wordless


def test_an_opened_name_key_keeps_its_non_ascii_words() -> None:
    # Lab note in German: a named nurse the context declares nowhere.
    nurse = {
        **OPENED_ROLE,
        "slot": "object",
        "label": "named",
        "key": "name",
        "words": "Schwester Jürgensen",
        "cause": "contradicted",
    }
    assert decode_opened_role(dict(nurse)) == nurse


@pytest.mark.parametrize(
    ("field", "value", "refusal"),
    [
        ("words", None, "an opened role's key has no words"),
        ("words", " standby generator", "opened role words are blank"),
        ("words", "", "opened role words are blank"),
        ("key", "words", "invalid referent key"),
        ("cause", "uncited", "invalid placement failure"),
        ("path", "facts[0].nowhere", "invalid compose fact field path"),
        ("label", "someone", "invalid opened role label"),
        ("slot", "nowhere", "invalid opened role slot"),
        ("ordinal", -1, "opened role ordinal must be a u32"),
        ("ordinal", 1 << 32, "opened role ordinal must be a u32"),
        ("ordinal", True, "opened role ordinal must be a u32"),
    ],
)
def test_a_malformed_opened_role_is_refused(field: str, value: object, refusal: str) -> None:
    with pytest.raises(ValueError, match=re.escape(refusal)):
        decode_opened_role({**OPENED_ROLE, field: value})


@pytest.mark.parametrize("field", ["key", "words", "cause", "ordinal", "path"])
def test_an_opened_role_missing_a_field_is_refused(field: str) -> None:
    row = dict(OPENED_ROLE)
    del row[field]
    with pytest.raises(ValueError, match="opened role fields"):
        decode_opened_role(row)


def test_an_opened_role_with_an_extra_field_is_refused() -> None:
    with pytest.raises(ValueError, match="opened role fields"):
        decode_opened_role({**OPENED_ROLE, "extra": True})


# --- native receipts --------------------------------------------------------


def test_a_completed_native_compose_stage_carries_refusal_detail_and_opened_roles() -> None:
    raw = _receipt(_completed())
    receipt = t.DerivationReceiptView.from_map(copy.deepcopy(raw))
    assert receipt.to_map() == raw
    assert from_cbor(to_cbor(receipt.to_map())) == raw
    assert to_cbor(receipt.to_map()) == to_cbor(raw)


def test_an_inspect_compose_stage_pages_its_outcomes_but_bounds_opened_as_receipt_rows() -> None:
    raw = _receipt(_completed(page=_page))
    receipt = t.InspectReceiptView.from_map(copy.deepcopy(raw))
    assert receipt.to_map() == raw
    assert to_cbor(receipt.to_map()) == to_cbor(raw)
    paged_opened = _receipt(_completed(page=_page, opened=_page(dict(OPENED_ROLE))))
    with pytest.raises((ValueError, KeyError)):
        t.InspectReceiptView.from_map(paged_opened)


@pytest.mark.parametrize("decoder", [t.DerivationReceiptView, t.InspectReceiptView])
def test_a_completed_compose_stage_without_opened_is_refused(decoder: Any) -> None:
    page = _rows if decoder is t.DerivationReceiptView else _page
    raw = _receipt(_completed(page=page))
    del raw["compose"]["completed"]["opened"]
    with pytest.raises(KeyError, match="opened"):
        decoder.from_map(raw)


def test_opened_rows_keep_their_total_and_at_most_64_rows() -> None:
    she = {**OPENED_ROLE, "label": "pro_form", "key": None, "words": "She", "cause": "no_referent"}
    truncated = {"rows": [dict(she) for _ in range(64)], "total": 67, "returned": 64}
    receipt = t.DerivationReceiptView.from_map(_receipt(_completed(opened=truncated)))
    compose = receipt.compose
    assert isinstance(compose, dict)
    assert "completed" in compose
    opened = compose["completed"]["opened"]
    assert (len(opened["rows"]), opened["total"], opened["returned"]) == (64, 67, 64)
    for bad in (
        {"rows": [dict(she) for _ in range(65)], "total": 65, "returned": 65},
        {"rows": [dict(she)], "total": 1, "returned": 0},
        {"rows": [dict(she)], "total": 0, "returned": 1},
    ):
        with pytest.raises(ValueError, match="receipt row counts"):
            t.DerivationReceiptView.from_map(_receipt(_completed(opened=bad)))


def test_a_native_compose_row_refusal_without_detail_is_refused() -> None:
    raw = _receipt(_completed())
    del raw["compose"]["completed"]["outcomes"]["rows"][1]["outcome"]["rejected"]["detail"]
    with pytest.raises(ValueError, match="compose refusal fields"):
        t.DerivationReceiptView.from_map(raw)


# --- admission diagnostics and field paths ----------------------------------


def test_an_ignored_agent_designation_replaces_the_unresolved_reference_diagnostic() -> None:
    kinds = get_args(AdmissionDiagnosticKind)
    assert "agent_designation_ignored" in kinds
    assert "unresolved_reference" not in kinds
    assert kinds.index("agent_designation_ignored") == kinds.index("replaced_value_denied") + 1


@pytest.mark.parametrize("kind", ["same_as_malformed", "same_as_no_entity"])
def test_a_dropped_same_as_claim_is_a_repair_reported_at_the_role_same_as(kind: str) -> None:
    # Ops ticket "db-7, which ops call Bluebird": the claim is dropped.
    assert kind in get_args(AdmissionDiagnosticKind)
    row = {"ordinal": 2, "kind": kind, "path": "facts[0].roles[1].same_as"}
    assert t._decode_admission_diagnostic(dict(row)) == row
    decoded = http.AdmissionDiagnostic.from_dict(dict(row))
    assert (decoded.ordinal, decoded.kind, decoded.path) == (2, kind, row["path"])
    pathless = {**row, "path": None}
    with pytest.raises(ValueError, match="invalid compose fact field path"):
        t._decode_admission_diagnostic(pathless)
    with pytest.raises(ValueError, match="invalid compose fact field path"):
        http.AdmissionDiagnostic.from_dict(pathless)


def test_a_role_same_as_is_a_fact_field_path_only_under_a_role() -> None:
    assert decode_fact_field_path("facts[511].roles[65535].same_as") == (
        "facts[511].roles[65535].same_as"
    )
    for path in (
        "facts[0].same_as",
        "facts[0].circumstances[0].same_as",
        "facts[0].roles[0].holder.same_as",
    ):
        with pytest.raises(ValueError, match="invalid compose fact field path"):
            decode_fact_field_path(path)


def test_a_role_description_is_a_fact_field_path_only_under_a_role() -> None:
    assert decode_fact_field_path("facts[1].roles[0].description") == (
        "facts[1].roles[0].description"
    )
    with pytest.raises(ValueError, match="invalid compose fact field path"):
        decode_fact_field_path("facts[0].description")


# --- space status -----------------------------------------------------------


def _native_status(**overrides: object) -> dict[str, Any]:
    status: dict[str, Any] = {
        "accepted_write_lsn": 7,
        "settled_through_lsn": 7,
        "settled": True,
        "quiescent": True,
        "embedding_pending": 0,
        "extraction_pending": 0,
        "entity_resolution_pending": 0,
        "statement_indexing_pending": 0,
        "lexical_publication_pending": 0,
        "statement_vectors_queued": 0,
        "statement_vectors_in_flight": 0,
        "links_pending": 0,
        "auto_edges_pending": 0,
        "temporal_edges_pending": 0,
        "consolidation_pending": 0,
        "failed_writes": 0,
        "open_references": (1 << 64) - 1,
        "ambiguous_references": 1 << 32,
        "unkeyed_references": 1 << 33,
        "refused_facts": 24,
        "first_failure": None,
        "latest_failure": None,
        "schema_rederivation": {
            "schema_generation_id": bytes(range(32)),
            "state": "idle",
            "scan_complete": True,
            "examined": 0,
            "replaced": 0,
            "skipped": 0,
            "pending": 0,
            "failed": 0,
        },
        "processing_lag": 0,
        "processing_lag_budget": 1_024,
    }
    status.update(overrides)
    return status


def test_native_space_status_carries_resolution_counts_that_hold_neither_verdict() -> None:
    wire = to_cbor(_native_status())
    status = t.decode_payload(t.SpaceStatusResponse, wire)
    assert (
        status.open_references,
        status.ambiguous_references,
        status.unkeyed_references,
        status.refused_facts,
    ) == ((1 << 64) - 1, 1 << 32, 1 << 33, 24)
    assert (status.settled, status.quiescent, status.failed_writes) == (True, True, 0)
    assert t.encode_payload(status) == wire
    keys = list(status.to_map())
    assert keys[keys.index("failed_writes") + 1 : keys.index("first_failure")] == [
        "open_references",
        "ambiguous_references",
        "unkeyed_references",
        "refused_facts",
    ]


@pytest.mark.parametrize(
    "field", ["open_references", "ambiguous_references", "unkeyed_references", "refused_facts"]
)
def test_native_space_status_without_a_resolution_count_is_refused(field: str) -> None:
    status = _native_status()
    del status[field]
    with pytest.raises(ProtocolError, match="invalid SpaceStatusResponse body") as refused:
        t.decode_payload(t.SpaceStatusResponse, to_cbor(status))
    assert isinstance(refused.value.__cause__, KeyError)
    assert refused.value.__cause__.args == (field,)


@pytest.mark.parametrize("value", [-1, 1 << 64, "3", True, 3.5, None])
def test_native_space_status_refuses_unkeyed_references_outside_u64(value: object) -> None:
    with pytest.raises(ProtocolError, match="invalid SpaceStatusResponse body"):
        t.decode_payload(t.SpaceStatusResponse, to_cbor(_native_status(unkeyed_references=value)))


def _http_status(**overrides: object) -> dict[str, Any]:
    status: dict[str, Any] = {
        **{
            key: str(value) if key.endswith("_lsn") else value
            for key, value in _native_status().items()
            if key != "schema_rederivation"
        },
        "open_references": 5,
        "ambiguous_references": 1,
        "unkeyed_references": 3,
        "refused_facts": 4,
        "schema_rederivation": {
            "schema_generation_id": bytes(range(32)).hex(),
            "state": "idle",
            "scan_complete": True,
            "examined": "0",
            "replaced": "0",
            "skipped": "0",
            "pending": "0",
            "failed": "0",
        },
    }
    status.update(overrides)
    return status


def test_http_space_status_carries_resolution_counts_that_hold_neither_verdict() -> None:
    status = http.SpaceStatus.from_dict(_http_status())
    assert (
        status.open_references,
        status.ambiguous_references,
        status.unkeyed_references,
        status.refused_facts,
    ) == (5, 1, 3, 4)
    assert (status.settled, status.quiescent, status.failed_writes) == (True, True, 0)


@pytest.mark.parametrize(
    "field", ["open_references", "ambiguous_references", "unkeyed_references", "refused_facts"]
)
def test_http_space_status_without_a_resolution_count_is_refused(field: str) -> None:
    status = _http_status()
    del status[field]
    with pytest.raises(KeyError):
        http.SpaceStatus.from_dict(status)


@pytest.mark.parametrize("field", ["refused_facts", "unkeyed_references"])
@pytest.mark.parametrize("value", [-1, 1 << 64, "5", True, 1.0])
def test_http_space_status_refuses_a_resolution_count_outside_u64(
    field: str, value: object
) -> None:
    with pytest.raises(ValueError, match="unsigned 64-bit"):
        http.SpaceStatus.from_dict(_http_status(**{field: value}))


# --- HTTP compose receipts --------------------------------------------------


def test_an_http_compose_receipt_carries_refusal_detail_and_opened_roles() -> None:
    receipt = http.ComposeReceipt.from_dict(_completed()["completed"])
    refused = receipt.outcomes.rows[1].outcome
    assert refused == {"rejected": ROLE_REFUSAL}
    assert receipt.opened.rows == [OPENED_ROLE]
    assert (receipt.opened.total, receipt.opened.returned) == (1, 1)


def test_an_http_inspect_compose_receipt_bounds_opened_as_receipt_rows() -> None:
    receipt = http.InspectComposeReceipt.from_dict(_completed(page=_page)["completed"])
    assert receipt.opened.rows == [OPENED_ROLE]
    with pytest.raises(KeyError):
        http.InspectComposeReceipt.from_dict(
            {**_completed(page=_page)["completed"], "opened": _page(dict(OPENED_ROLE))}
        )


def test_an_http_compose_refusal_with_a_detail_on_another_reason_is_refused() -> None:
    completed = _completed()["completed"]
    completed["outcomes"]["rows"][1]["outcome"]["rejected"]["reason"] = "malformed_time"
    with pytest.raises(ValueError, match="refusal detail"):
        http.ComposeReceipt.from_dict(completed)


def test_an_http_compose_receipt_without_opened_is_refused() -> None:
    completed = _completed()["completed"]
    del completed["opened"]
    with pytest.raises(KeyError):
        http.ComposeReceipt.from_dict(completed)


# --- edge kinds -------------------------------------------------------------


def test_a_thread_continuation_is_memory_edge_kind_nine_and_graph_edge_kind_thirteen() -> None:
    assert t.EdgeKind.CONTINUED_BY == 9
    assert t.GraphEdgeKindWire.CONTINUED_BY == 13
    edge = t.GraphEdge.from_map(
        {"from_id": bytes(16), "to_id": bytes([1] * 16), "kind": 13, "label": "continued_by"}
    )
    assert (edge.kind, edge.label) == (13, "continued_by")
    with pytest.raises(ValueError, match="unknown GraphEdgeKindWire discriminant: 14"):
        t.GraphEdge.from_map(
            {"from_id": bytes(16), "to_id": bytes([1] * 16), "kind": 14, "label": "next"}
        )


def test_an_http_continued_by_edge_kind_is_known() -> None:
    assert "continued_by" in get_args(http.EdgeKind)
