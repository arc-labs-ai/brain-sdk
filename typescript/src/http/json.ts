import { RECALL_ANCHOR_RELATION, RECALL_TIME_AXIS, RECALL_TIME_PRECISION } from "./names.js";
import type {
  CreatedAt,
  Modality,
  Polarity,
  RecallAssertionTime,
  RecallAssertionTimeAnchor,
  Recurrence,
  ReferenceResolution,
  SourceContext,
  TimeAnchor,
  TimeBound,
  TimePoint,
  TimePrecision,
} from "./types.js";

/**
 * The JSON seam between the edge's wire format and this SDK's types: key case,
 * and 64-bit integers.
 *
 * `JSON.parse` has no 64-bit integer. Every `*_unix_nanos` the edge sends is
 * around 1.79e18, well past `Number.MAX_SAFE_INTEGER` (9007199254740991), so
 * reading one as a `number` silently rewrites its last few digits:
 *
 *     edge sent   1792843455566064875
 *     JSON.parse  1792843455566065000
 *
 * A caller comparing two timestamps, sorting by one, or sending one back gets a
 * value the server never had. The rounding happens inside `JSON.parse`, before
 * a reviver or a type annotation can reach it, so the only cure is to change
 * what `JSON.parse` is handed: {@link parseJsonWithBigInts} rewrites integer
 * literals outside the safe range into tagged strings and converts those to
 * `bigint` on the way out.
 *
 * Why text, and not the ES2025 reviver `context.source`: that argument does
 * expose the original digits, but it does not exist on Node 18 or 20, and this
 * package supports `node >= 18`. An engine-dependent fix is one that reports
 * correct timestamps in CI and rounded ones on a customer's LTS runtime — the
 * same silent corruption, now only on some machines. One code path is also one
 * code path to test.
 *
 * The wire tier reaches the same representation by a shorter road: CBOR carries
 * integers natively, so `src/wire/types.ts` has had `bigint` for these values
 * all along. This makes the HTTP tier agree with it.
 */

/**
 * The boundary, stated once: an integer is converted when its magnitude is
 * strictly greater than `Number.MAX_SAFE_INTEGER`. `9007199254740991` itself
 * round-trips through a `number` exactly, so it stays one; `9007199254740992`
 * does not, so it becomes a `bigint`.
 */
const MAX_SAFE = BigInt(Number.MAX_SAFE_INTEGER);

/**
 * How a rewritten integer travels through `JSON.parse`: as a string prefixed
 * with NUL + `n`.
 *
 * NUL leads because JSON has exactly one spelling for it inside a string —
 * `\u0000` — which makes "could this payload already contain the tag?" a
 * question about the first six characters of a string literal rather than a
 * guess. See the escaping branch in {@link parseJsonWithBigInts}.
 */
const TAG = "\u0000n";

/** The same tag as it must be written in JSON source: NUL cannot appear raw. */
const TAG_SOURCE = '"\\u0000n';

/**
 * A JSON number, per the grammar rather than loosely. Anything the grammar
 * rejects (`01`, a bare `-`) is left for `JSON.parse` to reject, instead of
 * being quoted here and turned into a string the parser accepts.
 *
 * Sticky, so the scan can match in place; `lastIndex` is set per use.
 */
const NUMBER = /-?(?:0|[1-9][0-9]*)(\.[0-9]+)?([eE][+-]?[0-9]+)?/y;

/**
 * Parse JSON, keeping every integer exact.
 *
 * Integer literals outside the safe range come back as `bigint`; everything
 * else is what `JSON.parse` would have produced. A literal carrying a fraction
 * or an exponent is a float by the JSON grammar and stays a `number` whatever
 * its magnitude — `1e21` is not an integer that happens to be large, and
 * `1792843455566064875.5` has already lost its digits to the float the edge
 * wrote it from.
 */
export function parseJsonWithBigInts(text: string): unknown {
  // The rewrite is a full pass over the body, and a recall trace alone can be
  // 121 KB. Neither thing it looks for can be present without these two
  // substrings, and a payload with no 16-digit run has no unsafe integer: the
  // safe range is 16 digits wide, so anything shorter fits.
  if (!/[0-9]{16}/.test(text) && !text.includes("\\u0000")) {
    return JSON.parse(text);
  }

  let out = "";
  let cut = 0;
  let rewrote = false;
  let i = 0;

  while (i < text.length) {
    const c = text[i];
    if (c === '"') {
      const end = endOfString(text, i);
      // A decoded string can begin with the tag only if its source begins with
      // the escape for NUL. Prefixing the tag to such a string keeps it
      // distinguishable from a rewritten integer: the converter below strips
      // one tag back off, and what is under it still starts with NUL, which a
      // decimal literal never does.
      //
      // Only a value, never a key: a reviver is handed values, so a prefix put
      // on a key would stay there and rename the field.
      if (text.startsWith('"\\u0000', i) && !isKeyPosition(text, end)) {
        out += text.slice(cut, i) + TAG_SOURCE + text.slice(i + 1, end);
        cut = end;
        rewrote = true;
      }
      i = end;
      continue;
    }
    if (c === "-" || (c !== undefined && c >= "0" && c <= "9")) {
      NUMBER.lastIndex = i;
      const m = NUMBER.exec(text);
      if (m === null) {
        i += 1;
        continue;
      }
      const literal = m[0];
      if (m[1] === undefined && m[2] === undefined && isUnsafeInteger(literal)) {
        out += `${text.slice(cut, i)}${TAG_SOURCE}${literal}"`;
        cut = i + literal.length;
        rewrote = true;
      }
      i += literal.length;
      continue;
    }
    i += 1;
  }

  if (!rewrote) return JSON.parse(text);
  return JSON.parse(out + text.slice(cut), (_key, value: unknown) => {
    if (typeof value !== "string" || !value.startsWith(TAG)) return value;
    const rest = value.slice(TAG.length);
    return rest.startsWith("\u0000") ? rest : BigInt(rest);
  });
}

/** Was the string that ended at `end` a key — i.e. is a `:` what follows it? */
function isKeyPosition(text: string, end: number): boolean {
  for (let i = end; i < text.length; i++) {
    const c = text[i];
    if (c === " " || c === "\t" || c === "\n" || c === "\r") continue;
    return c === ":";
  }
  return false;
}

/** Where the string literal starting at `start` ends, one past its closing quote. */
function endOfString(text: string, start: number): number {
  for (let i = start + 1; i < text.length; i++) {
    const c = text[i];
    // A backslash consumes the next character whatever it is, which is what
    // keeps an escaped quote from ending the string and letting the digits
    // after it be read as a value.
    if (c === "\\") {
      i += 1;
      continue;
    }
    if (c === '"') return i + 1;
  }
  // Unterminated: leave it for `JSON.parse` to report.
  return text.length;
}

/** Does this integer literal need more than a `number` to hold it exactly? */
function isUnsafeInteger(literal: string): boolean {
  // `BigInt()` on every integer in a 121 KB body would be the cost of this
  // fix. The safe range is 16 digits wide, so fewer digits than that cannot
  // leave it.
  const digits = literal.charCodeAt(0) === 0x2d ? literal.length - 1 : literal.length;
  if (digits < 16) return false;
  const value = BigInt(literal);
  return value > MAX_SAFE || value < -MAX_SAFE;
}

/**
 * Serialize session IDs as decimal JSON strings and other bigints, including
 * nanosecond timestamps, as JSON integers.
 */
export function stringifyJsonWithBigInts(value: unknown): string {
  return stringifyValue(value);
}

const DECIMAL_REQUEST_KEYS = new Set(["session", "session_id", "session_filter", "sessions"]);

function stringifyValue(value: unknown, decimal = false): string {
  if (typeof value === "bigint") {
    const digits = value.toString();
    return decimal ? JSON.stringify(digits) : digits;
  }
  if (Array.isArray(value)) {
    // A hole or an `undefined` element is `null` in JSON, as `JSON.stringify`
    // has it.
    return `[${value.map((v) => (v === undefined ? "null" : stringifyValue(v, decimal))).join(",")}]`;
  }
  if (value !== null && typeof value === "object") {
    const parts: string[] = [];
    for (const [k, v] of Object.entries(value as Record<string, unknown>)) {
      // An omitted optional field must be absent, not `null`: the edge defaults
      // what is missing and validates what is present.
      if (v === undefined) continue;
      parts.push(`${JSON.stringify(k)}:${stringifyValue(v, DECIMAL_REQUEST_KEYS.has(k))}`);
    }
    return `{${parts.join(",")}}`;
  }
  return JSON.stringify(value) ?? "null";
}

/**
 * The edge speaks snake_case JSON; this SDK speaks camelCase, as its wire types
 * already do. Converting at the transport seam keeps one convention in the
 * public API instead of two — Rust and Python have no such split because
 * snake_case is idiomatic there, so their HTTP types match the wire by
 * coincidence rather than by a different rule.
 *
 * Generic rather than a hand-written mapping per field of every DTO across the
 * edge's routes. Field names and object variant tags use the same case
 * conversion. String variant names are preserved.
 */
export function snakeCase(key: string): string {
  return key.replace(/([a-z0-9])([A-Z])/g, "$1_$2").toLowerCase();
}

export function toSnakeKeys(value: unknown): unknown {
  if (Array.isArray(value)) return value.map(toSnakeKeys);
  if (value === null || typeof value !== "object") return value;
  const out: Record<string, unknown> = {};
  for (const [k, v] of Object.entries(value as Record<string, unknown>)) {
    out[snakeCase(k)] = toSnakeKeys(v);
  }
  return out;
}

function encodeCreatedAt(time: CreatedAt | null | undefined) {
  if (time?.value.instant === undefined) return time;
  return { ...time, value: { instant: time.value.instant.toString() } };
}

export function encodeSourceContext(context: SourceContext | undefined) {
  if (context === undefined) return undefined;
  return {
    ...context,
    createdAt: encodeCreatedAt(context.createdAt),
    segments: context.segments?.map((segment) => ({
      ...segment,
      createdAt: encodeCreatedAt(segment.createdAt),
    })),
  };
}

function invalidField(field: string): never {
  throw new SyntaxError(`invalid HTTP response field: ${field}`);
}

export function decimalU64(
  value: unknown,
  field: string,
  invalid: (field: string) => never = invalidField,
): bigint {
  if (typeof value !== "string" || !/^(?:0|[1-9][0-9]{0,19})$/.test(value)) {
    return invalid(field);
  }
  const integer = BigInt(value);
  if (integer > 0xffff_ffff_ffff_ffffn) return invalid(field);
  return integer;
}

const I128_LIMIT = 1n << 127n;

function signedNanos(value: unknown, field: string): bigint {
  if (typeof value !== "string" || !/^-?[0-9]{1,39}$/.test(value)) {
    return invalidField(field);
  }
  const integer = BigInt(value);
  if (integer < -I128_LIMIT || integer >= I128_LIMIT) return invalidField(field);
  return integer;
}

function schemaGenerationId(value: unknown): Uint8Array {
  if (typeof value !== "string" || !/^[0-9a-f]{64}$/.test(value)) {
    return invalidField("schemaGenerationId");
  }
  const bytes = new Uint8Array(32);
  for (let index = 0; index < bytes.length; index++) {
    bytes[index] = Number.parseInt(value.slice(index * 2, index * 2 + 2), 16);
  }
  return bytes;
}

/** True for a JSON object; `null` and arrays are not objects. */
export function isJsonObject(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

// A memory id is a decimal u128 with no leading zeros.
const MAX_MEMORY_ID = "340282366920938463463374607431768211455";

/** True for a memory id: a decimal u128 with no leading zeros. */
export function isDecimalMemoryId(value: unknown): value is string {
  return (
    typeof value === "string" &&
    /^(?:0|[1-9][0-9]{0,38})$/.test(value) &&
    (value.length < MAX_MEMORY_ID.length || value <= MAX_MEMORY_ID)
  );
}

function record(value: unknown, field: string): Record<string, unknown> {
  if (!isJsonObject(value)) return invalidField(field);
  return value;
}

function clockVariant(value: unknown, field: string): Record<string, unknown> {
  const clock = record(value, field);
  if (Object.keys(clock).length !== 1 || (!("civil" in clock) && !("instant" in clock))) {
    return invalidField(field);
  }
  return clock;
}

function decodeCreatedAt(value: unknown): unknown {
  if (value === null) return null;
  const time = record(value, "createdAt");
  const { value: point, ...fields } = time;
  if (fields.precision === "unknown" || fields.precision === "unknown_within_range") {
    return invalidField("createdAt.precision");
  }
  return { ...toCamelRecord(fields), value: decodeTimePoint(point, "createdAt.value") };
}

export function decodeTimePoint(value: unknown, field: string): unknown {
  const point = clockVariant(value, field);
  if ("instant" in point) return { instant: signedNanos(point.instant, `${field}.instant`) };
  const civil = record(point.civil, field);
  const { year, month, day, hour, minute, second, nanosecond } = civil;
  if (
    typeof year !== "number" ||
    (year | 0) !== year ||
    !isU32(month) ||
    month < 1 ||
    month > 12 ||
    !isU32(day) ||
    day < 1 ||
    !isU32(hour) ||
    hour >= 24 ||
    !isU32(minute) ||
    minute >= 60 ||
    !isU32(second) ||
    second >= 60 ||
    !isU32(nanosecond) ||
    nanosecond >= 1_000_000_000
  )
    return invalidField(field);
  const leap = year % 4 === 0 && (year % 100 !== 0 || year % 400 === 0);
  const days = month === 2 ? (leap ? 29 : 28) : [4, 6, 9, 11].includes(month) ? 30 : 31;
  if (day > days) return invalidField(field);
  return { civil };
}

export function decodeTimeBound(value: unknown): unknown {
  if (value === "open" || value === "unknown" || value === "unresolved") return value;
  const bound = record(value, "time bound");
  if (Object.keys(bound).length !== 1) return invalidField("time bound");
  if ("known" in bound) return { known: decodeTimePoint(bound.known, "known bound") };
  if ("uncertain" in bound)
    return { uncertain: decodeTimePoint(bound.uncertain, "uncertain bound") };
  return invalidField("time bound");
}

export function decodeAssertionTime(
  time: unknown,
  invalid: (field: string) => never = invalidField,
): RecallAssertionTime {
  const field = "assertion time";
  if (!isJsonObject(time)) invalid(field);
  const axis = RECALL_TIME_AXIS.decode(time.axis) as RecallAssertionTime["axis"];
  if (time.state === "unknown") return { state: "unknown", axis };
  if (time.state !== "stated" || typeof time.approximate !== "boolean") invalid(field);
  return {
    state: "stated",
    axis,
    start: decodeTimeBound(time.start) as TimeBound,
    end: decodeTimeBound(time.end) as TimeBound,
    precision: RECALL_TIME_PRECISION.decode(time.precision) as TimePrecision,
    approximate: time.approximate,
    anchor: decodeAssertionTimeAnchor(time.anchor, invalid),
  };
}

function decodeAssertionTimeAnchor(
  anchor: unknown,
  invalid: (field: string) => never,
): RecallAssertionTimeAnchor {
  const field = "assertion time anchor";
  if (!isJsonObject(anchor)) invalid(field);
  switch (anchor.type) {
    case "absolute":
      return { type: "absolute" };
    case "source_created":
    case "source_recorded":
      return {
        type: anchor.type,
        at: anchor.at === null ? null : (decodeTimePoint(anchor.at, field) as TimePoint),
      };
    case "assertion":
      if (!isU32(anchor.ordinal)) invalid(field);
      return {
        type: "assertion",
        ordinal: anchor.ordinal,
        relation: RECALL_ANCHOR_RELATION.decode(anchor.relation) as TimeAnchor["relation"],
      };
    default:
      return invalid(field);
  }
}

function decodeCitedAssertionTimes(value: unknown): unknown {
  if (!Array.isArray(value)) return invalidField("assertionTimes");
  return value.map((item: unknown) => {
    const { time, ...citation } = record(item, "assertionTimes");
    return { ...toCamelRecord(citation), time: decodeAssertionTime(toCamelKeys(time)) };
  });
}

const REFERENCE_BASES: ReadonlySet<unknown> = new Set<ReferenceResolution["basis"]>([
  "declared",
  "composer",
  "identity",
  "generic",
]);

function decodeRoleReference(value: Record<string, unknown>): unknown {
  const resolution = record(value.resolution, "reference.resolution");
  if (!REFERENCE_BASES.has(resolution.basis)) return invalidField("reference.resolution.basis");
  return toCamelRecord(value);
}

function decodeAssertion(value: unknown): unknown {
  if (value === null) return null;
  const assertion = record(value, "assertion");
  if (!("id" in assertion || "time" in assertion)) return decodeAssertionId(assertion);
  const id = decodeAssertionId(assertion.id);
  if (assertion.time === null) return { id, time: null };
  const { start, end, ...time } = record(assertion.time, "assertion.time");
  return {
    id,
    time: {
      ...toCamelRecord(time),
      start: decodeTimeBound(start),
      end: decodeTimeBound(end),
    },
  };
}

function decodeAssertionId(value: unknown): unknown {
  const id = record(value, "assertionId");
  const { memory_id: memoryId, ordinal } = id;
  if (!isDecimalMemoryId(memoryId)) return invalidField("assertionId.memoryId");
  if (!isU32(ordinal)) return invalidField("assertionId.ordinal");
  const generation = decimalU64(id.generation, "assertionId.generation");
  if (generation === 0n) return invalidField("assertionId.generation");
  return { memoryId, ordinal, generation };
}

export function isU32(value: unknown): value is number {
  return typeof value === "number" && Number.isInteger(value) && value >= 0 && value <= 0xffff_ffff;
}

function checkQuantityDecimal(value: unknown, field: string): void {
  if (typeof value !== "string" || value.length > 64 || !/^[+-]?[0-9]+(?:\.[0-9]+)?$/.test(value)) {
    invalidField(field);
  }
}

function decodeQuantity(value: unknown): unknown {
  const quantity = record(value, "quantity");
  const amount = record(quantity.value, "quantity.value");
  if (Object.keys(amount).length !== 1) return invalidField("quantity.value");
  if ("value" in amount) {
    checkQuantityDecimal(amount.value, "quantity.value");
  } else {
    const range = record(amount.range, "quantity.range");
    checkQuantityDecimal(range.low, "quantity.range.low");
    checkQuantityDecimal(range.high, "quantity.range.high");
  }
  return toCamelRecord(quantity);
}

/** Fields that carry integer tokens and always decode as bigint. */
function isWideField(key: string): boolean {
  return key.endsWith("UnixNanos") || key === "session";
}

function decodeDecimalId(value: unknown, field: string): bigint {
  if (typeof value === "string" && /^(0|[1-9][0-9]{0,19})$/.test(value)) {
    const id = BigInt(value);
    if (id <= 0xffff_ffff_ffff_ffffn) return id;
  }
  throw new SyntaxError(`invalid ${field}: expected an unsigned 64-bit decimal string`);
}

/**
 * The two statement values the edge sends as a bare 64-bit integer.
 *
 * `StatementValue` is tagged by `type` and its payload key is always `value`,
 * so these cannot be recognised by name the way every other field can — the
 * tag is what says whether this `value` is an i64 or a float.
 */
const WIDE_STATEMENT_VALUE_TYPES = new Set(["integer", "unix_nanos"]);

/** Widen a `number` that a declared-`bigint` field arrived in. */
function widen(value: unknown): unknown {
  // A non-integral number in one of these fields is the edge contradicting its
  // own contract; passing it through loses nothing, where `BigInt()` would
  // throw and cost the caller the whole response.
  return typeof value === "number" && Number.isInteger(value) ? BigInt(value) : value;
}

const DECIMAL_RESPONSE_KEYS = new Set(["sessionId", "lsn"]);

/** Convert the edge's snake_case keys to the camelCase this SDK speaks. */
export function toCamelKeys(value: unknown): unknown {
  if (Array.isArray(value)) return value.map(toCamelKeys);
  if (value === null || typeof value !== "object") return value;
  return toCamelRecord(value as Record<string, unknown>);
}

function toCamelRecord(value: Record<string, unknown>): Record<string, unknown> {
  const out: Record<string, unknown> = {};
  for (const [k, v] of Object.entries(value)) {
    const key = k.replace(/_([a-z0-9])/g, (_m, c: string) => c.toUpperCase());
    if (key === "sessionId" && v === null) {
      // A sessionless memory has no session.
      out[key] = null;
    } else if (DECIMAL_RESPONSE_KEYS.has(key)) {
      out[key] = decodeDecimalId(v, snakeCase(key));
    } else if (key === "createdAt" && typeof v !== "number") {
      // A session's `created_at` is a plain timestamp; a memory's is a source clock.
      out[key] = decodeCreatedAt(v);
    } else if (key === "ingestedAt") {
      out[key] = decimalU64(v, key);
    } else if (key === "assertionId" && v === null) {
      out[key] = null;
    } else if (key === "assertionId" || (key === "admitted" && typeof v !== "boolean")) {
      // `admitted` names an assertion id on an admission row and is a flag on a
      // recall trace hop path.
      out[key] = decodeAssertionId(v);
    } else if (key === "assertionTimes") {
      out[key] = decodeCitedAssertionTimes(v);
    } else if (key === "reference" && isJsonObject(v)) {
      out[key] = decodeRoleReference(v);
    } else if (key === "assertion") {
      out[key] = decodeAssertion(v);
    } else if (key === "target" && v !== null && typeof v === "object" && "memory_id" in v) {
      out[key] = decodeAssertionId(v);
    } else if (key === "schemaGenerationId") {
      out[key] = schemaGenerationId(v);
    } else if (key === "quantity") {
      out[key] = decodeQuantity(v);
    } else if (isWideField(key)) {
      out[key] = widen(v);
    } else if (key === "sessions" && Array.isArray(v)) {
      // A `sessions` list is a list of session ids.
      out[key] = v.map(widen);
    } else {
      out[key] = toCamelKeys(v);
    }
  }
  if (
    typeof out.type === "string" &&
    WIDE_STATEMENT_VALUE_TYPES.has(out.type) &&
    typeof out.value === "number"
  ) {
    out.value = widen(out.value);
  }
  return out;
}

const POLARITIES: ReadonlySet<unknown> = new Set<Polarity>(["positive", "negative"]);
const MODALITIES: ReadonlySet<unknown> = new Set<Modality>([
  "actual",
  "possible",
  "expected",
  "intended",
  "scheduled",
  "desired",
  "required",
  "permitted",
  "counterfactual",
  "recommended",
  "asked",
]);

export function checkRelationQualifiers(row: { polarity?: Polarity; modality?: Modality }): void {
  if (!POLARITIES.has(row.polarity)) invalidField("polarity");
  if (!MODALITIES.has(row.modality)) invalidField("modality");
}

export function checkGraphEdgeQualifiers(edge: {
  kind: string;
  polarity?: Polarity;
  modality?: Modality;
}): void {
  if (edge.kind === "relation") {
    checkRelationQualifiers(edge);
  } else if (edge.polarity !== undefined || edge.modality !== undefined) {
    invalidField("graph edge qualifiers");
  }
}

export function checkRecurrence(recurrence: Recurrence): void {
  if (recurrence !== "single" && recurrence !== "recurring") invalidField("recurrence");
}

/** Decode a response body: exact integers, camelCase keys. */
export function decodeJsonBody(text: string): unknown {
  return toCamelKeys(parseJsonWithBigInts(text));
}
