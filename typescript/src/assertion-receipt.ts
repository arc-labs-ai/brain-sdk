/** A field location in one compose response. */
export type FactFieldPath = `facts[${number}]${string}`;

const index = "0|[1-9][0-9]*";
const factPath = new RegExp(
  String.raw`^facts\[(${index})\](?:` +
    String.raw`\.(?:id|quote|polarity|modality|recurrence|basis|speech_act|holding)` +
    String.raw`|\.predicate(?:\.(?:base_form|definition|symmetric|text|known))?` +
    String.raw`|\.property(?:\.(?:name|values|known))?` +
    String.raw`|\.time(?:\.(?:value|precision|anchor|quote|rule|approximate))?` +
    String.raw`|\.value_time(?:\.(?:value|precision|quote|rule|approximate))?` +
    String.raw`|\.source(?:\.(?:who|relayed_by))?` +
    String.raw`|\.roles(?:\[(${index})\](?:\.(?:role|quote|value|name|kind|ref|holder|class|quantity|flag|known|identity|members))?)?` +
    String.raw`|\.circumstances(?:\[(${index})\](?:\.(?:kind|quote|value|quantity))?)?` +
    String.raw`|\.links(?:\[(${index})\](?:\.(?:relation|target))?)?)?$`,
);

export function isFactFieldPath(value: unknown): value is FactFieldPath {
  if (typeof value !== "string" || value.length > 40) return false;
  const match = factPath.exec(value);
  return (
    match !== null &&
    match[0] === value &&
    Number(match[1]) < 512 &&
    match.slice(2).every((entry) => entry === undefined || Number(entry) <= 65535)
  );
}

export const composeReasons = [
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
] as const;

export type ComposeReason = (typeof composeReasons)[number];

export interface ComposeRefusal {
  reason: ComposeReason;
  path: FactFieldPath;
}

export const admissionDiagnosticKinds = [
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
] as const;

const repairDiagnosticKinds: readonly AdmissionDiagnosticKind[] = [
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
];

export type AdmissionDiagnosticKind = (typeof admissionDiagnosticKinds)[number];

export function isDiagnosticPath(
  kind: AdmissionDiagnosticKind,
  value: unknown,
): value is FactFieldPath | null {
  if (value === null) return !repairDiagnosticKinds.includes(kind);
  return isFactFieldPath(value);
}
