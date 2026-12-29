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
    String.raw`|\.roles(?:\[(${index})\](?:\.(?:role|quote|value|name|description|kind|ref|holder|class|quantity|flag|known|identity|members|same_as))?)?` +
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

/** Why admission dropped a decoded fact. `self_relation` refuses a fact whose
 * two entity-valued roles bind the same entity from the same cited words; it
 * counts with the facts refused. */
export const admissionReasons = [
  "invalid_citation",
  "invalid_reference",
  "cyclic_reference",
  "invalid_role_shape",
  "incompatible_value",
  "invalid_assertion",
  "duplicate_identity",
  "out_of_scope_reference",
  "stale_reference",
  "invalid_link",
  "invalid_time_anchor",
  "invalid_quantity_reference",
  "self_relation",
] as const;

/** A rejected fact: its reason, its location, and what it refused. `detail`
 * is present exactly when the reason is `invalid_reference`, and null
 * otherwise. */
export interface ComposeRefusal {
  reason: ComposeReason;
  path: FactFieldPath;
  detail: RefusalDetail | null;
}

export const structuralSlotNames = [
  "subject",
  "object",
  "recipient",
  "participant",
  "content",
  "origin",
  "destination",
  "qualifiers",
  "about",
  "location",
  "time",
  "reason",
  "manner",
  "condition",
  "quantity",
] as const;

export type RefusalSlot = (typeof structuralSlotNames)[number];

export const referenceLabelNames = [
  "speaker",
  "addressee",
  "reader",
  "speaker_group",
  "narrator",
  "named",
  "pro_form",
  "described",
] as const;

export type RefusalLabel = (typeof referenceLabelNames)[number];

/** Why a referring role's name and description cannot designate its referent. */
export const designationFailures = ["uncited"] as const;

export type DesignationFailure = (typeof designationFailures)[number];

/** Why a fact's link to another fact names none. */
export const linkFailures = ["no_window_fact", "no_prior_fact"] as const;

export type LinkFailure = (typeof linkFailures)[number];

/** What an `invalid_reference` refusal refused: a referring role whose name or
 * description cannot designate its referent, or a fact link naming no fact.
 * `relation` and `words` are `null` when the composer gave none. */
export type RefusalDetail =
  | {
      kind: "role";
      relation: string | null;
      slot: RefusalSlot;
      label: RefusalLabel;
      words: string | null;
      cause: DesignationFailure;
    }
  | { kind: "link"; relation: string | null; cause: LinkFailure };

/** Why placement could not place a referring role, so its fact kept it open. */
export const placementFailures = [
  "no_agent",
  "no_identity",
  "contradicted",
  "no_referent",
  "no_members",
] as const;

export type PlacementFailure = (typeof placementFailures)[number];

export const referentKeys = ["name", "description"] as const;

/** The kind of key an open referent waits under. */
export type ReferentKey = (typeof referentKeys)[number];

/** One referring role a decoded fact kept open. `key` is `null` when the role
 * is kept as its words; a key always carries its words. */
export interface OpenedRole {
  ordinal: number;
  path: FactFieldPath;
  slot: RefusalSlot;
  label: RefusalLabel;
  key: ReferentKey | null;
  words: string | null;
  cause: PlacementFailure;
}

/** The longest words a refusal or opening record keeps, in UTF-8 bytes. */
export const MAX_REFUSED_WORDS = 255;

/** Unicode White_Space, the set Brain trims refusal words by. */
function isWhiteSpace(code: number | undefined): boolean {
  return (
    code !== undefined &&
    ((code >= 0x09 && code <= 0x0d) ||
      code === 0x20 ||
      code === 0x85 ||
      code === 0xa0 ||
      code === 0x1680 ||
      (code >= 0x2000 && code <= 0x200a) ||
      code === 0x2028 ||
      code === 0x2029 ||
      code === 0x202f ||
      code === 0x205f ||
      code === 0x3000)
  );
}

/** Words exactly as a refusal or opening record keeps them: nonblank, without
 * leading or trailing white space, and at most {@link MAX_REFUSED_WORDS}
 * UTF-8 bytes. Any other text is refused, never repaired. */
export function isRefusedWords(value: unknown): value is string {
  return (
    typeof value === "string" &&
    value.length > 0 &&
    !isWhiteSpace(value.codePointAt(0)) &&
    !isWhiteSpace(value.charCodeAt(value.length - 1)) &&
    new TextEncoder().encode(value).length <= MAX_REFUSED_WORDS
  );
}

function isNullableWords(value: unknown): value is string | null {
  return value === null || isRefusedWords(value);
}

function hasExactly(value: object, keys: readonly string[]): boolean {
  const own = Object.keys(value);
  return own.length === keys.length && keys.every((key) => Object.hasOwn(value, key));
}

function isMember<const T extends string>(value: unknown, members: readonly T[]): value is T {
  return typeof value === "string" && (members as readonly string[]).includes(value);
}

/** Read a refusal detail from its plain-object form; `undefined` when it is
 * malformed. Every field is required, nullable ones as `null`. */
export function readRefusalDetail(value: unknown): RefusalDetail | undefined {
  if (typeof value !== "object" || value === null || Array.isArray(value)) return undefined;
  const detail = value as Record<string, unknown>;
  if (detail.kind === "role") {
    if (
      !hasExactly(detail, ["kind", "relation", "slot", "label", "words", "cause"]) ||
      !isNullableWords(detail.relation) ||
      !isMember(detail.slot, structuralSlotNames) ||
      !isMember(detail.label, referenceLabelNames) ||
      !isNullableWords(detail.words) ||
      !isMember(detail.cause, designationFailures)
    ) {
      return undefined;
    }
    return {
      kind: "role",
      relation: detail.relation,
      slot: detail.slot,
      label: detail.label,
      words: detail.words,
      cause: detail.cause,
    };
  }
  if (detail.kind === "link") {
    if (
      !hasExactly(detail, ["kind", "relation", "cause"]) ||
      !isNullableWords(detail.relation) ||
      !isMember(detail.cause, linkFailures)
    ) {
      return undefined;
    }
    return { kind: "link", relation: detail.relation, cause: detail.cause };
  }
  return undefined;
}

/** Whether a refusal's detail agrees with its reason: present exactly for
 * `invalid_reference`. */
export function isRefusalDetailFor(reason: ComposeReason, detail: RefusalDetail | null): boolean {
  return (reason === "invalid_reference") === (detail !== null);
}

/** Read an opened role from its plain-object form; `undefined` when it is
 * malformed. Every field is required, nullable ones as `null`, and a key
 * requires its words. */
export function readOpenedRole(value: unknown): OpenedRole | undefined {
  if (typeof value !== "object" || value === null || Array.isArray(value)) return undefined;
  const row = value as Record<string, unknown>;
  if (
    !hasExactly(row, ["ordinal", "path", "slot", "label", "key", "words", "cause"]) ||
    typeof row.ordinal !== "number" ||
    !Number.isInteger(row.ordinal) ||
    row.ordinal < 0 ||
    row.ordinal > 0xffff_ffff ||
    !isFactFieldPath(row.path) ||
    !isMember(row.slot, structuralSlotNames) ||
    !isMember(row.label, referenceLabelNames) ||
    !(row.key === null || isMember(row.key, referentKeys)) ||
    !isNullableWords(row.words) ||
    !isMember(row.cause, placementFailures) ||
    (row.key !== null && row.words === null)
  ) {
    return undefined;
  }
  return {
    ordinal: row.ordinal,
    path: row.path,
    slot: row.slot,
    label: row.label,
    key: row.key,
    words: row.words,
    cause: row.cause,
  };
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
  "agent_designation_ignored",
  "time_invalid_recurrence",
  "time_recurring_point",
  "same_as_malformed",
  "same_as_no_entity",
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
  "agent_designation_ignored",
  "time_invalid_recurrence",
  "time_recurring_point",
  "same_as_malformed",
  "same_as_no_entity",
];

export type AdmissionDiagnosticKind = (typeof admissionDiagnosticKinds)[number];

export function isDiagnosticPath(
  kind: AdmissionDiagnosticKind,
  value: unknown,
): value is FactFieldPath | null {
  if (value === null) return !repairDiagnosticKinds.includes(kind);
  return isFactFieldPath(value);
}
