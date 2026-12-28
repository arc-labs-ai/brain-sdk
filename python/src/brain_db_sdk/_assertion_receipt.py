"""Values shared by native and HTTP assertion receipt decoders."""

import re
from typing import Literal, NewType, TypedDict

FactFieldPath = NewType("FactFieldPath", str)

_INDEX = r"0|[1-9][0-9]*"
_PATH = re.compile(
    rf"facts\[({_INDEX})\](?:"
    r"\.(?:id|quote|polarity|modality|recurrence|basis|speech_act|holding)"
    r"|\.predicate(?:\.(?:base_form|definition|text|symmetric|known))?"
    r"|\.property(?:\.(?:name|values|known))?"
    r"|\.time(?:\.(?:value|precision|anchor|quote|rule|approximate))?"
    r"|\.value_time(?:\.(?:value|precision|quote|rule|approximate))?"
    r"|\.source(?:\.(?:who|relayed_by))?"
    rf"|\.roles(?:\[({_INDEX})\](?:\.(?:role|quote|value|name|kind|ref|holder|class"
    r"|quantity|flag|known|identity|members))?)?"
    rf"|\.circumstances(?:\[({_INDEX})\](?:\.(?:kind|quote|value|quantity))?)?"
    rf"|\.links(?:\[({_INDEX})\](?:\.(?:relation|target))?)?"
    r")?"
)


def decode_fact_field_path(value: object) -> FactFieldPath:
    """Read a bounded location in a compose response."""
    match = _PATH.fullmatch(value) if isinstance(value, str) and len(value) <= 40 else None
    if (
        match is None
        or int(match[1]) >= 512
        or any(index is not None and int(index) > 65535 for index in match.groups()[1:])
    ):
        raise ValueError("invalid compose fact field path")
    return FactFieldPath(match[0])


ComposeReason = Literal[
    "quote_not_found",
    "quote_ambiguous",
    "invalid_predicate",
    "invalid_source",
    "invalid_schema",
    "malformed_candidate",
    "malformed_citation",
    "malformed_time",
    "malformed_quantity",
    "limit_exceeded",
    "schema_mismatch",
    "invalid_slot",
    "invalid_reference",
    "duplicate_identity",
    "noun_phrase_decomposition",
    "unsourced_denial",
    "speech_act",
]


class ComposeRefusal(TypedDict):
    """The typed cause and field location of a rejected fact."""

    reason: ComposeReason
    path: FactFieldPath


AdmissionDiagnosticKind = Literal[
    "stringified_field_repaired",
    "quote_normalized",
    "missing_fact_link",
    "ambiguous_fact_link",
    "self_fact_link",
    "invalid_fact_link",
    "declared_role_mismatch",
    "declared_value_mismatch",
    "missing_time_anchor",
    "unresolved_time_anchor",
    "slot_quote_not_found",
    "slot_quote_ambiguous",
    "time_invalid_edtf",
    "time_precision_mismatch",
    "time_duration_mismatch",
    "time_actual_after_created_at",
    "time_unsplit_range",
    "time_year_from_reference",
    "ungrounded_value",
    "replaced_value_denied",
    "unresolved_reference",
    "time_invalid_recurrence",
    "time_recurring_point",
]

_REPAIR_DIAGNOSTIC_KINDS = frozenset(
    {
        "stringified_field_repaired",
        "quote_normalized",
        "slot_quote_not_found",
        "slot_quote_ambiguous",
        "time_invalid_edtf",
        "time_precision_mismatch",
        "time_duration_mismatch",
        "time_actual_after_created_at",
        "time_unsplit_range",
        "time_year_from_reference",
        "ungrounded_value",
        "replaced_value_denied",
        "unresolved_reference",
        "time_invalid_recurrence",
        "time_recurring_point",
    }
)


def decode_diagnostic_path(kind: AdmissionDiagnosticKind, path: object) -> FactFieldPath | None:
    """Require a path for every repair diagnostic."""
    if path is None and kind not in _REPAIR_DIAGNOSTIC_KINDS:
        return None
    return decode_fact_field_path(path)
