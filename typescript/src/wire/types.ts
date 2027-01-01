import {
  type AdmissionDiagnosticKind,
  type ComposeReason,
  type ComposeRefusal,
  type FactFieldPath,
  type OpenedRole,
  type RefusalDetail,
  admissionDiagnosticKinds,
  admissionReasons,
  composeReasons,
  isDiagnosticPath,
  isFactFieldPath,
  isRefusalDetailFor,
  readOpenedRole,
  readRefusalDetail,
} from "../assertion-receipt.js";
export type {
  ComposeReason,
  ComposeRefusal,
  DesignationFailure,
  FactFieldPath,
  LinkFailure,
  OpenedRole,
  PlacementFailure,
  ReferentKey,
  RefusalDetail,
} from "../assertion-receipt.js";
import { LifecycleFailureCause, LifecycleStage } from "./lifecycle.js";
import type {
  RecallTraceAdmission,
  RecallTraceClause,
  RecallTraceClauseKind,
  RecallTraceCoverageDecision,
  RecallTraceHydrationOutcome,
  RecallTraceLane,
  RecallTraceLaneBudget,
  TraceDocumentKind,
  TracePostingField,
  TraceReadBackend,
  TraceSpan,
} from "./recall-trace.js";
import { type AgentKindWire, type SourceKindWire, agentKinds, sourceKinds } from "./source-kind.js";
/**
 * Typed wire payloads for the handshake, the cognitive verbs, and the typed-graph ops
 * the conformance corpus exercises.
 *
 * Each payload has an explicit encoder that emits CBOR map fields in
 * declaration order, because CBOR struct encoding is field-order sensitive and
 * the corpus pins it byte-for-byte. The encoders build the value-model tree
 * (ordered Map, Uint8Array for ids, F32/F64 for floats, BigInt for u128 and
 * wide u64 fields); the decoders read a `cborg`-decoded object back into the
 * typed shape.
 *
 * Field conventions on the wire:
 *   - 16-byte ids are CBOR byte strings -> `Uint8Array`.
 *   - enums are integer discriminants, except `StatementKind`, which is a
 *     variant-name text string.
 *   - the embedding vector rides a trailing raw f32 section, never the CBOR.
 */

import {
  f32,
  f64,
  toCbor,
  fromCbor,
  fromCborPrefix,
  f32ToLeBytes,
  leBytesToF32,
  CborError,
  CborFloat,
  IndefiniteMap,
} from "./cbor.js";
import {
  decodeReceipt,
  encodeReceipt,
  packedRequestId,
  requestId,
  type Receipt,
} from "./envelope.js";

// ---------------------------------------------------------------------------
// Wire id helpers.
// ---------------------------------------------------------------------------

/** 16-byte UUID-shaped identifier (space id, request id, statement id, ...). */
export type WireUuid = Uint8Array;

export { LifecycleFailureCause, LifecycleStage } from "./lifecycle.js";
export type { AgentKindWire, SourceKindWire } from "./source-kind.js";

function field(map: Map<string, unknown>, name: string): unknown {
  if (!map.has(name)) throw new CborError(`missing field: ${name}`);
  return map.get(name);
}

function asMap(value: unknown): Map<string, unknown> {
  // `instanceof Map` narrows only to `Map<any, any>`. The CBOR reader builds
  // map keys exclusively from major-type-3 text strings, so the key type is
  // known here even though the narrowing cannot express it.
  if (value instanceof Map) return value as Map<string, unknown>;
  if (
    value &&
    typeof value === "object" &&
    !Array.isArray(value) &&
    !(value instanceof Uint8Array)
  ) {
    return new Map(Object.entries(value));
  }
  throw new CborError("expected a CBOR map");
}

function asBytes(value: unknown): Uint8Array {
  // The CBOR reader hands back byte strings as views into the single frame
  // buffer. Copy so a decoded id owns its bytes and never aliases the transient
  // input — the same discipline the Rust SDK applies with `to_vec()`.
  if (value instanceof Uint8Array) return value.slice();
  throw new CborError("expected a CBOR byte string");
}

/** An absent or null id is `null`; a present one is a 16-byte byte string. */
function asOptUuidBytes(value: unknown): WireUuid | null {
  return value === null || value === undefined ? null : asUuidBytes(value);
}

/**
 * Read an integer field. Only CBOR major types 0 and 1 (and the tag-2 bignum)
 * are integers; a float is refused even when its value is whole.
 */
function asInteger(value: unknown): number | bigint {
  if (typeof value === "bigint") return value;
  if (typeof value === "number" && Number.isInteger(value)) return value;
  throw new CborError("expected an integer");
}

/** Read an unsigned integer field of `bits` width; a negative value or one above the width is refused. */
function asUnsigned(value: unknown, bits: number): bigint {
  const integer = BigInt(asInteger(value));
  if (integer < 0n || integer >= 1n << BigInt(bits)) {
    throw new CborError(`expected an unsigned ${bits}-bit integer`);
  }
  return integer;
}

/** Read a signed integer field of `bits` width; a value outside the width is refused. */
function asSigned(value: unknown, bits: number): bigint {
  const integer = BigInt(asInteger(value));
  const limit = 1n << BigInt(bits - 1);
  if (integer < -limit || integer >= limit) {
    throw new CborError(`expected a signed ${bits}-bit integer`);
  }
  return integer;
}

function asU8(value: unknown): number {
  return Number(asUnsigned(value, 8));
}

function asU16(value: unknown): number {
  return Number(asUnsigned(value, 16));
}

function asU32(value: unknown): number {
  return Number(asUnsigned(value, 32));
}

function asU64(value: unknown): bigint {
  return asUnsigned(value, 64);
}

/** A `u64` or `usize` count read as a `number`; a value above 2^53 - 1 is refused. */
function asU64Number(value: unknown): number {
  const integer = asU64(value);
  if (integer > BigInt(Number.MAX_SAFE_INTEGER)) throw new CborError("expected an exact integer");
  return Number(integer);
}

function asU128(value: unknown): bigint {
  return asUnsigned(value, 128);
}

function asI32(value: unknown): number {
  return Number(asSigned(value, 32));
}

function asI64(value: unknown): bigint {
  return asSigned(value, 64);
}

function asI128(value: unknown): bigint {
  return asSigned(value, 128);
}

/** Read an `f32` or `f64` field: a CBOR float only; an integer is refused, as brain-db refuses it. */
function asFloat(value: unknown): number {
  if (value instanceof CborFloat) return value.value;
  throw new CborError("expected a float");
}

function closedMap(value: unknown, keys: readonly string[]): Map<string, unknown> {
  const map = asMap(value);
  for (const key of map.keys()) {
    if (!keys.includes(key)) throw new CborError(`unknown field: ${key}`);
  }
  return map;
}

function asWireEnum(value: unknown, members: Record<string, string | number>): number {
  const n = Number(asInteger(value));
  if (!Object.values(members).includes(n)) {
    throw new CborError(`unknown enum discriminant: ${n}`);
  }
  return n;
}

function asStr(value: unknown): string {
  if (typeof value === "string") return value;
  throw new CborError("expected a text string");
}

function asTextEnum<const T extends string>(value: unknown, members: readonly T[]): T {
  const member = members.find((candidate) => candidate === value);
  if (member === undefined) throw new CborError("unknown text enum variant");
  return member;
}

function asTagged(value: unknown): [string, unknown] {
  const map = asMap(value);
  const entry = map.entries().next().value;
  if (map.size !== 1 || entry === undefined) {
    throw new CborError("expected one tagged variant");
  }
  return entry;
}

function setOptional<T>(
  map: Map<string, unknown>,
  name: string,
  value: T | null | undefined,
  encode: (value: T) => unknown,
): void {
  if (value != null) map.set(name, encode(value));
}

function optionalField<T>(
  name: string,
  value: T | null | undefined,
  encode: (value: T) => unknown,
): [string, unknown][] {
  return value == null ? [] : [[name, encode(value)]];
}

function asBool(value: unknown): boolean {
  if (typeof value === "boolean") return value;
  throw new CborError("expected a boolean");
}

function asArray(value: unknown): unknown[] {
  if (Array.isArray(value)) return value;
  throw new CborError("expected an array");
}

function tagged(kind: string, value: unknown): Map<string, unknown> {
  return new Map([[kind, value]]);
}

function encodeNullable<T>(value: T | null | undefined, encode: (value: T) => unknown): unknown {
  return value == null ? null : encode(value);
}

function boundedArray(value: unknown, limit: number): unknown[] {
  const rows = asArray(value);
  if (rows.length > limit) throw new CborError("array exceeds its wire limit");
  return rows;
}

function asOpt<T>(value: unknown, f: (v: unknown) => T): T | null {
  return value === null || value === undefined ? null : f(value);
}

// ---------------------------------------------------------------------------
// Shared enums (integer discriminants on the wire).
// ---------------------------------------------------------------------------

/** How a stored memory was formed: an episodic event, a semantic fact, or a consolidated summary. Integer discriminant on the wire. */
export enum MemoryKindWire {
  Episodic = 0,
  Semantic = 1,
  Consolidated = 2,
}

/** The typed relationship an edge asserts between two memories (causal, temporal, similarity, support, ...). Integer discriminant on the wire. */
export enum EdgeKindWire {
  Caused = 0,
  FollowedBy = 1,
  DerivedFrom = 2,
  SimilarTo = 3,
  Contradicts = 4,
  Supports = 5,
  References = 6,
  PartOf = 7,
  /** The source states a newer value of a fact the target stated. */
  Supersedes = 8,
  /** The target is the next memory of the source's thread: the same subject's
   * events, the same fact, or the same relation between the same two
   * entities. */
  ContinuedBy = 9,
}

/** FORGET disposition: a recoverable soft tombstone or an immediate hard zeroing of the slot. */
export enum ForgetMode {
  Soft = 0,
  Hard = 1,
}

/**
 * A background write-pipeline stage a freshly-encoded memory is still pending
 * (embedding, auto-edge, temporal-edge or extractor). A fresh memory lists
 * `Embedding` first: its meaning (vector), then its links and facts, follow the
 * acknowledgement.
 */
export enum StageKind {
  AutoEdge = 0,
  TemporalEdge = 1,
  Extractor = 2,
  /** The memory's embedding, written after the acknowledgement. Meaning
   * (vector) reads and similarity edges see the memory once it completes. */
  Embedding = 3,
}

/**
 * A claim's stored state — whether the value it carries is believed, and if
 * not, what took its currency away.
 *
 * `Contested` is the marker that makes a disagreement addressable: no claim in
 * the cell is current, every contesting claim carries it, and a caller closes
 * the contest by naming one of them as the survivor by its statement id.
 *
 * `Unspecified` is what a frame that states no claim state decodes to, and is
 * also where a state this build cannot name lands so the surrounding frame
 * still decodes. It is not a state a claim can be in: read it as "this peer
 * did not say", never as `Current`.
 */
export enum ClaimStateWire {
  /** Believed, and the only state a value is reported from. */
  Current = 0,
  /** Another claim in the cell displaced it. Kept, because the record axis
   * answers what was believed when. */
  Superseded = 1,
  /** The cell's value is disputed and no claim in it is current. */
  Contested = 2,
  /** A derived claim whose evidence set changed since it was derived, so it is
   * not current and is pending re-derivation. */
  Stale = 3,
  /** A claim whose evidence is all gone: not current, not deleted, revivable. */
  Unsupported = 4,
  /** Withdrawn by an explicit operation naming it. */
  Retracted = 5,
  /** Declared never to have been true, rather than to have stopped being true.
   * A world-time read excludes the interval instead of reporting it. */
  Voided = 6,
  /** The peer carried no state for this claim, or named one this build cannot. */
  Unspecified = 255,
}

/** Authentication method offered in WELCOME and selected in AUTH: a bearer token or an mTLS subject claim. */
export enum AuthMethod {
  Token = 0,
  Mtls = 1,
}

/** Retriever identity on a per-retriever contribution or outcome. */
export enum RetrieverNameWire {
  Semantic = 0,
  Lexical = 1,
  Graph = 2,
  Statement = 3,
}

/** Resolution outcome discriminant (integer on the wire, 1-based). */
export enum ResolutionOutcomeWire {
  Resolved = 1,
  Created = 2,
  Ambiguous = 3,
  NotFound = 4,
}

/**
 * Selects the semantic, lexical, or graph family in `RetrieverSelection::Explicit`.
 *
 * A **string** on the wire, not an integer. The server declares this with plain
 * `serde::Serialize` plus `#[repr(u8)]`; serde ignores `repr` and emits the
 * variant name, so `Explicit([Semantic, Graph])` encodes as
 * `{"Explicit": ["Semantic", "Graph"]}`. The `repr` attribute is a Rust memory
 * layout hint and says nothing about the encoding — reading it as one is how
 * this ended up sending integers.
 *
 * `RetrieverNameWire` also names the statement lane and uses `serde_repr`
 * to encode the lane as an integer.
 */
export type RetrieverWire = "Semantic" | "Lexical" | "Graph";

/**
 * Coarse class of a server ERROR frame; drives whether the client may retry.
 *
 * Decoding is total: `decodeError` reads the category as a plain number and
 * this annotation is erased at runtime, so a category this build does not know
 * cannot make an ERROR frame unreadable. Compare against these members, but do
 * not assume the set is closed — the server adds categories over time.
 */
export enum ErrorCategoryWire {
  Protocol = 0,
  Authentication = 1,
  Authorization = 2,
  Validation = 3,
  NotFound = 4,
  Conflict = 5,
  ResourceExhausted = 6,
  Internal = 7,
  Unavailable = 8,
  /**
   * The shard needs a human: the condition latched and only operator action
   * (in practice a process restart) clears it.
   *
   * Deliberately NOT `Unavailable`, which invites a retry loop that cannot
   * ever succeed. {@link isRetryable} is an allowlist over
   * `ResourceExhausted | Unavailable`, so this is non-retryable by
   * construction rather than by a rule someone has to remember.
   */
  OperatorIntervention = 9,
}

/**
 * Named wire error codes (the numeric `code` on an ERROR frame).
 */
export enum WireErrorCode {
  Overloaded = 0x0091,
  /**
   * A request field was rejected — the **only** code for a field-level
   * refusal. Which field, and why, is carried in {@link ErrorDetails.field}
   * rather than in the code, so branch on the pair and never on a dedicated
   * code.
   *
   * `details.field` is set when the refusal is an input over its byte cap
   * (which also fills `expected` and `actual`) or a planner parameter out of
   * range (`field` only). Every other refusal arrives here with `details`
   * null and the message as the only description — a wrong vector dimension,
   * a non-finite vector element, a vector outside the unit-norm tolerance and
   * a `model_fingerprint` mismatch among them. `invalidField` in `errors.ts`
   * lists the field names.
   *
   * A request naming a space that was never created arrives here with
   * the message prefix `"space not found"`.
   */
  InvalidArgument = 0x0040,
  InspectRowTooLarge = 0x0043,
  /** The request requires a space and did not specify one. */
  SpaceRequired = 0x004d,
  /** The requested operation is unavailable on an exact space. */
  ExactSpaceUnsupported = 0x004e,
  InvalidInspectCursor = 0x004f,
  PermissionDenied = 0x0030,
  AdminPermissionRequired = 0x0031,
  WrongShard = 0x0032,
  ActAsDenied = 0x0033,
  /**
   * The write's namespace has no usable LLM provider credential (BYOK).
   * Terminal — retrying cannot create a key; the tenant must register one.
   * Category `Conflict`, so it is not retryable.
   */
  LlmCredentialMissing = 0x0066,
  StaleInspectCursor = 0x0067,
  /** A keyless LLM credential PUT named no installed credential, or a
   * different dialect, label or Base URL. **Terminal** — resend with a key. */
  LlmCredentialBaseUrlKeyRequired = 0x0068,
  /**
   * The namespace's LLM credential could not be resolved right now: the
   * sealed credential store could not be read, or opening the sealed secret
   * failed transiently. Category `Unavailable` — retryable. Deliberately
   * distinct from {@link WireErrorCode.LlmCredentialMissing}: collapsing them
   * would make a transient store read look like an unconfigured tenant.
   */
  LlmCredentialUnavailable = 0x0095,
  /**
   * The shard's write-ahead log latched into a terminal faulted state.
   * Category `OperatorIntervention`.
   *
   * **Terminal, and not transient.** The shard keeps answering this way until
   * its process is restarted, so retrying cannot make progress — only
   * operator action clears it. Deliberately distinct from the
   * `Unavailable`-category shard errors, which do clear on their own: surface
   * this one as an outage needing attention, not as a blip.
   */
  ShardStorageFaulted = 0x00a0,
  /**
   * An internal failure the shard cannot recover from, and the answer every
   * caller of a space whose storage failed its repair check gets, the first
   * included, until an operator restarts its shard. Category
   * `OperatorIntervention`: terminal, never retried.
   */
  UnrecoverableInternal = 0x00a1,
  /**
   * The configured endpoint serves a different vector space. Operations
   * that require it are refused for the life of the process. An operator
   * must restore the matching endpoint and restart Brain. Category
   * `OperatorIntervention`: terminal, never retried.
   */
  VectorSpaceMismatch = 0x00a2,
  BadMagic = 0x0001,
  BadHeaderCrc = 0x0002,
  BadPayloadCrc = 0x0003,
  BadOpcode = 0x0004,
  BadFrame = 0x0006,
  OversizePayload = 0x0007,
  ReservedFieldNonZero = 0x0008,
  MalformedPayload = 0x000a,
  NoSuchAuthMethod = 0x0021,
  Unauthenticated = 0x0022,
  NotAuthenticated = 0x0023,
  AuthBackendUnavailable = 0x0024,
  SessionExpired = 0x0025,
  BadSessionId = 0x0044,
  PredicateNotInSchema = 0x004b,
  RelationTypeNotInSchema = 0x004c,
  MemoryNotFound = 0x0050,
  ContextNotFound = 0x0051,
  SubscriptionNotFound = 0x0052,
  SnapshotNotFound = 0x0053,
  TxnNotFound = 0x0054,
  IdempotencyConflict = 0x0060,
  TransactionConflict = 0x0061,
  TransactionTimeout = 0x0062,
  StreamIdInUse = 0x0063,
  SubscriptionLsnTooOld = 0x0064,
  CardinalityViolation = 0x0065,
  OutOfSlots = 0x0070,
  OutOfDisk = 0x0071,
  OutOfMemory = 0x0072,
  RateLimited = 0x0073,
  StreamLimitExceeded = 0x0074,
  TransactionLimitExceeded = 0x0076,
  TransactionTooLarge = 0x0077,
  Internal = 0x0080,
  StorageError = 0x0081,
  IndexError = 0x0082,
  EmbeddingError = 0x0083,
  MetadataError = 0x0084,
  Cancelled = 0x0085,
  ShardUnavailable = 0x0090,
  Restarting = 0x0092,
  Maintenance = 0x0093,
  RetrieverDegraded = 0x0094,
  EntityNotFound = 0x0130,
  EntityTypeMismatch = 0x0131,
  EntityAmbiguous = 0x0132,
  EntityMergeConflict = 0x0133,
  StatementNotFound = 0x0140,
  StatementObjectTypeMismatch = 0x0141,
  StatementContradictsExisting = 0x0142,
  QueryTimeout = 0x0160,
  QueryOverBudget = 0x0161,
  ExtractorDisabled = 0x0170,
  ExtractorBudgetExceeded = 0x0171,
  ExtractionFailed = 0x0172,
}

// ---------------------------------------------------------------------------
// Handshake.
// ---------------------------------------------------------------------------

/** Streaming capability advertised during the handshake. */
export interface HelloCapabilities {
  streaming: boolean;
}

function encodeCapabilities(c: HelloCapabilities): Map<string, unknown> {
  return new Map<string, unknown>([["streaming", c.streaming]]);
}

function decodeCapabilities(value: unknown): HelloCapabilities {
  const m = closedMap(value, ["streaming"]);
  return {
    streaming: asBool(field(m, "streaming")),
  };
}

/** HELLO (`0x0001`): the client's opening frame — id, protocol number, and streaming capability. */
export interface HelloPayload {
  clientId: string;
  protocolVersion: number;
  capabilities: HelloCapabilities;
}

/** Encode a HELLO (`0x0001`) handshake request. */
export function encodeHello(p: HelloPayload): Uint8Array {
  return toCbor(
    new Map<string, unknown>([
      ["client_id", p.clientId],
      ["protocol_version", p.protocolVersion],
      ["capabilities", encodeCapabilities(p.capabilities)],
    ]),
  );
}

/** Decode a HELLO (`0x0001`) handshake request payload. */
export function decodeHello(bytes: Uint8Array): HelloPayload {
  const m = closedMap(fromCbor(bytes), ["client_id", "protocol_version", "capabilities"]);
  return {
    clientId: asStr(field(m, "client_id")),
    protocolVersion: asU8(field(m, "protocol_version")),
    capabilities: decodeCapabilities(field(m, "capabilities")),
  };
}

/** Hard limits and timeouts the server declares in WELCOME (max payload, max concurrent streams, idle timeout, offered auth methods). */
export interface ServerFeatures {
  maxPayloadSize: number;
  maxConcurrentStreams: number;
  idleTimeoutSeconds: number;
  authMethods: AuthMethod[];
}

/** WELCOME (`0x0081`): the server's handshake reply — connection id, echoed capabilities, and server features. */
export interface WelcomePayload {
  serverId: string;
  connectionId: Uint8Array;
  capabilities: HelloCapabilities;
  serverFeatures: ServerFeatures;
}

/** Encode a WELCOME (`0x0081`) handshake response. */
export function encodeWelcome(p: WelcomePayload): Uint8Array {
  const sf = p.serverFeatures;
  return toCbor(
    new Map<string, unknown>([
      ["server_id", p.serverId],
      ["connection_id", p.connectionId],
      ["capabilities", encodeCapabilities(p.capabilities)],
      [
        "server_features",
        new Map<string, unknown>([
          ["max_payload_size", sf.maxPayloadSize],
          ["max_concurrent_streams", sf.maxConcurrentStreams],
          ["idle_timeout_seconds", sf.idleTimeoutSeconds],
          ["auth_methods", sf.authMethods.map((m) => m)],
        ]),
      ],
    ]),
  );
}

/** Decode a WELCOME (`0x0081`) handshake response payload. */
export function decodeWelcome(bytes: Uint8Array): WelcomePayload {
  const m = closedMap(fromCbor(bytes), [
    "server_id",
    "connection_id",
    "capabilities",
    "server_features",
  ]);
  const sf = closedMap(field(m, "server_features"), [
    "max_payload_size",
    "max_concurrent_streams",
    "idle_timeout_seconds",
    "auth_methods",
  ]);
  return {
    serverId: asStr(field(m, "server_id")),
    connectionId: asUuidBytes(field(m, "connection_id")),
    capabilities: decodeCapabilities(field(m, "capabilities")),
    serverFeatures: {
      maxPayloadSize: asU32(field(sf, "max_payload_size")),
      maxConcurrentStreams: asU32(field(sf, "max_concurrent_streams")),
      idleTimeoutSeconds: asU32(field(sf, "idle_timeout_seconds")),
      authMethods: asArray(field(sf, "auth_methods")).map(
        (v) => asWireEnum(v, AuthMethod) as AuthMethod,
      ),
    },
  };
}

/**
 * Credentials carried in an AUTH frame. Externally tagged: a CBOR map keyed by
 * the variant name, matching the server's serde enum.
 */
export type AuthCredentials =
  | { kind: "Token"; token: Uint8Array }
  | { kind: "Mtls"; certFingerprint: Uint8Array; assertedSubject: string };

function encodeCredentials(c: AuthCredentials): unknown {
  switch (c.kind) {
    case "Token":
      // A newtype variant `Token(Vec<u8>)` serializes as a one-entry map whose
      // value is the inner Vec<u8> — a CBOR array of ints, not a byte string.
      return new Map<string, unknown>([["Token", Array.from(c.token)]]);
    case "Mtls":
      return new Map<string, unknown>([
        [
          "Mtls",
          new Map<string, unknown>([
            ["cert_fingerprint", c.certFingerprint],
            ["asserted_subject", c.assertedSubject],
          ]),
        ],
      ]);
  }
}

function decodeCredentials(value: unknown): AuthCredentials {
  const m = asMap(value);
  if (m.has("Token")) {
    return { kind: "Token", token: Uint8Array.from(asArray(m.get("Token")).map(asU8)) };
  }
  if (m.has("Mtls")) {
    const inner = asMap(m.get("Mtls"));
    return {
      kind: "Mtls",
      certFingerprint: asBytes(field(inner, "cert_fingerprint")),
      assertedSubject: asStr(field(inner, "asserted_subject")),
    };
  }
  throw new CborError("unknown AuthCredentials variant");
}

/**
 * An AUTH frame. The credential is the connection's whole identity — the
 * server resolves `(namespace, space, permissions)` from it and assigns the
 * space id. The client never sends a space id.
 */
export interface AuthPayload {
  method: AuthMethod;
  credentials: AuthCredentials;
}

/** Encode an AUTH (`0x0002`) request carrying the connection's credential. */
export function encodeAuth(p: AuthPayload): Uint8Array {
  return toCbor(
    new Map<string, unknown>([
      ["method", p.method],
      ["credentials", encodeCredentials(p.credentials)],
    ]),
  );
}

/** Decode an AUTH (`0x0002`) request payload. */
export function decodeAuth(bytes: Uint8Array): AuthPayload {
  const m = closedMap(fromCbor(bytes), ["method", "credentials"]);
  return {
    method: asWireEnum(field(m, "method"), AuthMethod) as AuthMethod,
    credentials: decodeCredentials(field(m, "credentials")),
  };
}

/** The capability grants the server resolved from the credential (encode/recall/plan/reason/forget/admin/act-as/resolve). */
export interface SpacePermissions {
  canEncode: boolean;
  canRecall: boolean;
  canPlan: boolean;
  canReason: boolean;
  canForget: boolean;
  canAdmin: boolean;
  /** Authorizes running an op on behalf of another identity via the
   * per-request `act_as` field. Held only by a trusted service principal
   * (an edge/gateway); a normal space's key never carries it. */
  canActAs: boolean;
  /** Authorizes the operations that move a claim's currency —
   * resolve-conflict, retract, void and re-tier. Insufficient on its own:
   * each also requires the acting identity's trust tier to be at least the
   * highest tier present in the contest, which this connection-level boolean
   * cannot express. A connection holding it can still be refused a particular
   * contest. */
  canResolve: boolean;
}

/** AUTH_OK (`0x0082`): the server's post-auth grant — assigned space id, bound shard, permissions, resolved namespace, and server clock. */
export interface AuthOkPayload {
  spaceId: WireUuid;
  /** The name the key binds its space by: the string `spaceId` derives from
   * in `namespace`, and the same string a delegated request names as
   * `act_as.space`. `null` for a key minted by storage id. */
  spaceName: string | null;
  boundShardId: number;
  permissions: SpacePermissions;
  /** Owning tenant the connection resolved to (server-derived from auth).
   * Empty when the connection resolves to the reserved `brain` system
   * namespace. Read-only — the client never sends a namespace. */
  namespace: string;
  serverTimeUnixNanos: bigint;
}

/** Encode an AUTH_OK (`0x0082`) response. */
export function encodeAuthOk(p: AuthOkPayload): Uint8Array {
  const perm = p.permissions;
  return toCbor(
    new Map<string, unknown>([
      ["space_id", p.spaceId],
      ["space_name", p.spaceName],
      ["bound_shard_id", p.boundShardId],
      [
        "permissions",
        new Map<string, unknown>([
          ["can_encode", perm.canEncode],
          ["can_recall", perm.canRecall],
          ["can_plan", perm.canPlan],
          ["can_reason", perm.canReason],
          ["can_forget", perm.canForget],
          ["can_admin", perm.canAdmin],
          ["can_act_as", perm.canActAs],
          ["can_resolve", perm.canResolve],
        ]),
      ],
      ["namespace", p.namespace],
      ["server_time_unix_nanos", p.serverTimeUnixNanos],
    ]),
  );
}

/** Decode an AUTH_OK (`0x0082`) response payload. */
export function decodeAuthOk(bytes: Uint8Array): AuthOkPayload {
  const m = closedMap(fromCbor(bytes), [
    "space_id",
    "space_name",
    "bound_shard_id",
    "permissions",
    "namespace",
    "server_time_unix_nanos",
  ]);
  const perm = closedMap(field(m, "permissions"), [
    "can_encode",
    "can_recall",
    "can_plan",
    "can_reason",
    "can_forget",
    "can_admin",
    "can_act_as",
    "can_resolve",
  ]);
  return {
    spaceId: asUuidBytes(field(m, "space_id")),
    spaceName: asOpt(field(m, "space_name"), asStr),
    boundShardId: asU16(field(m, "bound_shard_id")),
    permissions: {
      canEncode: asBool(field(perm, "can_encode")),
      canRecall: asBool(field(perm, "can_recall")),
      canPlan: asBool(field(perm, "can_plan")),
      canReason: asBool(field(perm, "can_reason")),
      canForget: asBool(field(perm, "can_forget")),
      canAdmin: asBool(field(perm, "can_admin")),
      // REQUIRED, not defaulted. This fell back to `false` for a server that
      // predates the field; every server emits it now, so the fallback only
      // fires on a malformed frame — and `false` is a legitimate-looking
      // value, so the SDK would silently decide the connection may not
      // act-as rather than report an unreadable handshake.
      canActAs: asBool(field(perm, "can_act_as")),
      // REQUIRED, for the same reason as `can_act_as`: `false` is what a
      // connection that genuinely may not close a contest looks like, so a
      // silent fallback would turn an unreadable handshake into a plausible
      // refusal the caller cannot distinguish from a real one.
      canResolve: asBool(field(perm, "can_resolve")),
    },
    namespace: asStr(field(m, "namespace")),
    serverTimeUnixNanos: asU64(field(m, "server_time_unix_nanos")),
  };
}

// ===========================================================================
// Keepalive (PING / PONG / SERVER_PING / CLIENT_PONG).
//
// Map keys are the CBOR field names on the wire and must match the server's
// brain-protocol definitions byte-for-byte. Timestamps are u64 → bigint.
// ===========================================================================

/** PING (`0x0010`): a client liveness probe the server answers with PONG. */
/**
 * BYE (`0x001F`) — end the session cleanly.
 *
 * A goodbye is a CBOR map, **not** an empty payload: zero bytes does not
 * decode as a `ByeRequest`. The server tolerates zero bytes rather than
 * rejecting, and the corpus `req_bye` vector pins the correct form.
 *
 * `reason` is written unconditionally, as `null` when absent, mirroring the
 * server's attribute-free `Option<String>`. The server accepts an omitted
 * field too — serde visits `none` for a missing `Option` — but mirroring keeps
 * the manifest comparison free of exceptions.
 */
export interface ByeRequest {
  reason: string | null;
}

/** Encode a BYE (`0x001F`) request. */
export function encodeBye(p: ByeRequest): Uint8Array {
  return toCbor(new Map<string, unknown>([["reason", p.reason]]));
}

/** Decode a BYE (`0x001F`) request payload. */
export function decodeBye(bytes: Uint8Array): ByeRequest {
  const m = asMap(fromCbor(bytes));
  const reason = field(m, "reason");
  return { reason: reason === null ? null : asStr(reason) };
}

export interface PingRequest {
  clientTimestampUnixNanos: bigint;
}

/** Encode a PING (`0x0010`) request. */
export function encodePing(p: PingRequest): Uint8Array {
  return toCbor(
    new Map<string, unknown>([["client_timestamp_unix_nanos", p.clientTimestampUnixNanos]]),
  );
}

/** Decode a PING (`0x0010`) request payload. */
export function decodePing(bytes: Uint8Array): PingRequest {
  const m = asMap(fromCbor(bytes));
  return {
    clientTimestampUnixNanos: asU64(field(m, "client_timestamp_unix_nanos")),
  };
}

/** PONG (`0x0090`): the server's reply to a client PING, echoing the nonce. */
export interface PongResponse {
  clientTimestampUnixNanos: bigint;
  serverTimestampUnixNanos: bigint;
}

/** Encode a PONG (`0x0090`) response. */
export function encodePong(p: PongResponse): Uint8Array {
  return toCbor(
    new Map<string, unknown>([
      ["client_timestamp_unix_nanos", p.clientTimestampUnixNanos],
      ["server_timestamp_unix_nanos", p.serverTimestampUnixNanos],
    ]),
  );
}

/** Decode a PONG (`0x0090`) response payload. */
export function decodePong(bytes: Uint8Array): PongResponse {
  const m = asMap(fromCbor(bytes));
  return {
    clientTimestampUnixNanos: asU64(field(m, "client_timestamp_unix_nanos")),
    serverTimestampUnixNanos: asU64(field(m, "server_timestamp_unix_nanos")),
  };
}

/** SERVER_PING (`0x0091`): the server's idle-timer heartbeat the client must answer with CLIENT_PONG. */
export interface ServerPingResponse {
  serverTimestampUnixNanos: bigint;
}

/** Encode a SERVER_PING (`0x0091`) heartbeat frame. */
export function encodeServerPing(p: ServerPingResponse): Uint8Array {
  return toCbor(
    new Map<string, unknown>([["server_timestamp_unix_nanos", p.serverTimestampUnixNanos]]),
  );
}

/** Decode a SERVER_PING (`0x0091`) heartbeat payload. */
export function decodeServerPing(bytes: Uint8Array): ServerPingResponse {
  const m = asMap(fromCbor(bytes));
  return {
    serverTimestampUnixNanos: asU64(field(m, "server_timestamp_unix_nanos")),
  };
}

/** CLIENT_PONG (`0x0011`): the client's reply to SERVER_PING that keeps the connection alive. */
export interface ClientPongRequest {
  serverTimestampUnixNanos: bigint;
  clientTimestampUnixNanos: bigint;
}

/** Encode a CLIENT_PONG (`0x0011`) frame. */
export function encodeClientPong(p: ClientPongRequest): Uint8Array {
  return toCbor(
    new Map<string, unknown>([
      ["server_timestamp_unix_nanos", p.serverTimestampUnixNanos],
      ["client_timestamp_unix_nanos", p.clientTimestampUnixNanos],
    ]),
  );
}

/** Decode a CLIENT_PONG (`0x0011`) payload. */
export function decodeClientPong(bytes: Uint8Array): ClientPongRequest {
  const m = asMap(fromCbor(bytes));
  return {
    serverTimestampUnixNanos: asU64(field(m, "server_timestamp_unix_nanos")),
    clientTimestampUnixNanos: asU64(field(m, "client_timestamp_unix_nanos")),
  };
}

// ---------------------------------------------------------------------------
// Per-request effective identity (`act_as`).
// ---------------------------------------------------------------------------

/**
 * Per-request effective-identity selector carried on data-plane op requests.
 * When present, the op runs as this `(namespace, spaceId)` on behalf of the
 * authenticated connection principal; when absent the op runs as the
 * connection's own key-bound identity.
 *
 * Honored server-side only when the connection principal holds `canActAs` and
 * `namespace` lies within its granted allowlist — otherwise the op is rejected
 * with `ActAsDenied`. This is the wire form only; the trust model is enforced
 * by the server, not by this codec. On the wire the map is
 * `{ namespace: <text>, space: <text> }`, where `space` is the
 * human-readable structured space string (e.g. `"support-bot:user123"`); an
 * empty string selects the key-bound space. The server derives the 16-byte
 * storage id from `(namespace, space_id)` at ingress. The whole field is
 * CBOR-omitted when absent so requests without an effective identity stay
 * byte-identical to the pre-`act_as` goldens.
 */
export interface ActAs {
  namespace: string;
  /** Effective space, as the human-readable structured space string (CBOR
   * text string, key `space`). Empty selects the key-bound space. */
  space: string;
  /** The end user whose rows this op writes, within the effective space.
   * Opaque to Brain and interpreted only inside `(namespace, space)`, so one
   * tenant's subject string can never name another tenant's. The server
   * derives a stable 16-byte subject id from it and seals this op's rows
   * beneath that subject's own data key; erasing the subject destroys that
   * key and every row under it. A subject widens no capability — `grant`
   * still bounds what the op may do. Empty (or absent) files the op under the
   * connection's own credential identity and is CBOR-omitted. */
  subject?: string;
  /** The capability bits this op runs with — see {@link Permissions}. The
   * effective identity receives `grant & principal & Delegable` and nothing
   * more, so a selector must name every bit its op needs and a grant of `0`
   * conveys no capability at all. A bit outside {@link Permissions.Delegable},
   * or one the connection principal does not itself hold, is refused rather
   * than masked off. Omitted (or `0`) is CBOR-omitted. */
  grant?: number;
}

/**
 * The permission bitfield, mirroring the server's own table.
 *
 * The wire carries a `u32`; {@link SpacePermissions} is its decoded form for
 * the *connection*. These constants exist for the one case the booleans cannot
 * answer: computing what an `act_as` identity may do, which is a function of
 * the delegator's bits and the per-request grant rather than of either alone.
 */
const PermissionBits = {
  /** May ENCODE memories. */
  Encode: 1 << 0,
  /** May RECALL / QUERY / PLAN / REASON. */
  Recall: 1 << 1,
  /** May FORGET memories. */
  Forget: 1 << 2,
  /** May LINK / UNLINK edges. */
  Link: 1 << 3,
  /** May upload schemas. */
  SchemaUpload: 1 << 4,
  /** May call ADMIN_* ops, including key minting and revocation. */
  Admin: 1 << 5,
  /** May run ops on behalf of another identity via `act_as`. */
  ActAs: 1 << 6,
  /**
   * May register, inspect and remove the namespace's own provider credential.
   * Separate from {@link Permissions.Admin} because a tenant who runs their own
   * extraction budget needs it, and separate from the write bundle because
   * handing it out with ordinary write access would let any key that can store
   * a memory also replace the key that pays for processing it.
   */
  LlmCredential: 1 << 7,
  /**
   * May run the operations that move a claim's currency: resolve-conflict,
   * retract, void and re-tier. Never sufficient on its own — each also requires
   * the acting identity's trust tier to be at least the highest tier present in
   * the contest.
   */
  Resolve: 1 << 8,
  /** May read namespace configuration through the extractor list. */
  Introspect: 1 << 9,
  /** May replace and drop declared types in the caller's schema scope. */
  SchemaAdmin: 1 << 10,
  /** May cancel a backfill in the caller's scope by its id. */
  Maintenance: 1 << 11,
} as const;

/**
 * Every capability bit this protocol defines. A bitfield carrying anything
 * outside this mask names a capability that does not exist.
 */
const ALL = Object.values(PermissionBits).reduce((mask, bit) => mask | bit, 0);

/**
 * Bits that never survive a delegation hop: each one mints, grants or widens
 * authority, and authority a delegated principal holds outlives the request it
 * was delegated for. `Admin` mints and revokes keys, so a delegate holding it
 * can issue itself a credential its delegator never authorized; `ActAs` is the
 * right to delegate, so a delegate holding it re-delegates; `LlmCredential`
 * replaces the credential the namespace pays with.
 */
const NON_DELEGABLE = PermissionBits.Admin | PermissionBits.ActAs | PermissionBits.LlmCredential;

export const Permissions = {
  ...PermissionBits,

  /** Every capability bit this protocol defines. */
  All: ALL,

  /** Read, write and link: the bundle an ordinary space key carries. */
  StandardSpace:
    PermissionBits.Encode | PermissionBits.Recall | PermissionBits.Forget | PermissionBits.Link,

  /** Read-only observer, including namespace configuration reads. */
  ReadOnly: PermissionBits.Recall | PermissionBits.Introspect,

  /** Ordinary reads, writes, additive schema uploads and configuration reads. */
  ReadWrite:
    PermissionBits.Encode |
    PermissionBits.Recall |
    PermissionBits.Forget |
    PermissionBits.Link |
    PermissionBits.SchemaUpload |
    PermissionBits.Introspect,

  /** Full powers including admin; excludes act-as and claim resolution. */
  Full:
    PermissionBits.Encode |
    PermissionBits.Recall |
    PermissionBits.Forget |
    PermissionBits.Link |
    PermissionBits.SchemaUpload |
    PermissionBits.Admin |
    PermissionBits.LlmCredential |
    PermissionBits.Introspect |
    PermissionBits.SchemaAdmin |
    PermissionBits.Maintenance,

  /** Bits that never survive a delegation hop. */
  NonDelegable: NON_DELEGABLE,

  /**
   * Bits that may survive a delegation hop, subject to the delegator holding
   * them and the delegation naming them.
   */
  Delegable: ALL & ~NON_DELEGABLE,
} as const;

/**
 * Effective permissions of a delegated (`act_as`) identity:
 * `grant & delegator & Delegable`.
 *
 * Three bounds, all of them hard. The delegation must name a bit (`grant`); the
 * delegator must hold it; and the bit must be delegable. Nothing is ORed in, so
 * a delegated identity is never a superset of its delegator and a delegation
 * that names nothing receives nothing — a caller that wants the standard space
 * set must name it.
 */
export function delegatedPermissions(delegator: number, grant: number): number {
  return grant & delegator & Permissions.Delegable;
}

function encodeActAs(a: ActAs): Map<string, unknown> {
  const map = new Map<string, unknown>([
    ["namespace", a.namespace],
    ["space", a.space],
  ]);
  if (a.subject) map.set("subject", a.subject);
  if (a.grant) map.set("grant", a.grant);
  return map;
}

function decodeActAs(value: unknown): ActAs {
  const m = closedMap(value, ["namespace", "space", "subject", "grant"]);
  const grant = m.has("grant") ? asU32(field(m, "grant")) : 0;
  const subject = m.has("subject") ? asStr(field(m, "subject")) : "";
  return {
    namespace: asStr(field(m, "namespace")),
    space: asStr(field(m, "space")),
    ...(subject ? { subject } : {}),
    ...(grant ? { grant } : {}),
  };
}

/**
 * Build a request CBOR map from its ordered field entries, appending the
 * optional `act_as` selector last (matching the server's field order). When
 * `actAs` is null the key is omitted entirely, so the encoded bytes match the
 * pre-`act_as` goldens exactly.
 */
function requestMapWithActAs(
  entries: [string, unknown][],
  // `undefined` as well as `null`: `actAs` is optional on every request type,
  // so an omitted field arrives here as `undefined` and means the same thing.
  actAs: ActAs | null | undefined,
): Map<string, unknown> {
  const map = new Map<string, unknown>(entries);
  // `!= null` deliberately, not `!== null`: a JavaScript caller (no compiler
  // enforcing the type) that simply omits `actAs` passes `undefined`, which
  // slipped past a `!== null` check and crashed inside `encodeActAs` with a
  // TypeError about an unrelated field. Absent and explicitly-null both mean
  // "no act_as", so both must omit the key.
  if (actAs != null) map.set("act_as", encodeActAs(actAs));
  return map;
}

/** Read the optional `act_as` selector from a decoded request map. */
function decodeOptActAs(m: Map<string, unknown>): ActAs | null {
  return asOpt(m.get("act_as"), decodeActAs);
}

/** `{ actAs }` when the decoded map carries one, else `{}` — for request
 * types where `actAs` is an optional property rather than `ActAs | null`. */
function spreadOptActAs(m: Map<string, unknown>): { actAs?: ActAs } {
  const actAs = decodeOptActAs(m);
  return actAs === null ? {} : { actAs };
}

// ---------------------------------------------------------------------------
// SPACE registry (SPACE_CREATE / SPACE_LIST / SPACE_DELETE).
//
// Non-admin, scoped to the caller's `(namespace, space)`. The effective space
// is echoed on every response as `space` — the human-readable structured
// space string from the registry (a CBOR text string). It is deliberately NOT
// called `space_id`: that name means the derived 16-byte storage id
// everywhere else, and one name for both is what this rename removed. Optional fields (`metadata`, `act_as`) are CBOR-omitted
// when null, mirroring the server's `skip_serializing_if = Option::is_none`.
// ---------------------------------------------------------------------------

/** One space row in a {@link SpaceListResponse}. */
export interface SpaceView {
  /** Human-readable structured space string (e.g. `"support-bot:user123"`). */
  space: string;
  createdAtUnixNanos: bigint;
  lastActiveUnixNanos: bigint;
  memoryCount: bigint;
  sessionCount: number;
}

function encodeSpaceView(v: SpaceView): Map<string, unknown> {
  return new Map<string, unknown>([
    ["space", v.space],
    ["created_at_unix_nanos", v.createdAtUnixNanos],
    ["last_active_unix_nanos", v.lastActiveUnixNanos],
    ["memory_count", v.memoryCount],
    ["session_count", v.sessionCount],
  ]);
}

function decodeSpaceView(value: unknown): SpaceView {
  const m = asMap(value);
  return {
    space: asStr(field(m, "space")),
    createdAtUnixNanos: asU64(field(m, "created_at_unix_nanos")),
    lastActiveUnixNanos: asU64(field(m, "last_active_unix_nanos")),
    memoryCount: asU64(field(m, "memory_count")),
    sessionCount: asU32(field(m, "session_count")),
  };
}

export type ExtractionMode = "enabled" | "disabled";

/** SPACE_CREATE (`0x0070`): explicitly provision the caller's effective space;
 * idempotent (a create for an existing space returns the existing row). */
export interface SpaceCreateRequest {
  /** Opaque caller metadata blob (quota hints, labels). `null` for a bare
   * provision — CBOR-omitted when null. */
  metadata: Uint8Array | null;
  /** Effective identity this create runs as. `null` (CBOR-omitted) runs as
   * the connection's own key-bound identity. */
  actAs?: ActAs | null;
  /** Extraction mode for the space. Defaults to `enabled`. */
  extraction?: ExtractionMode;
}

/** Encode a SPACE_CREATE (`0x0070`) request. */
export function encodeSpaceCreate(p: SpaceCreateRequest): Uint8Array {
  const entries: [string, unknown][] = [];
  if (p.metadata !== null) entries.push(["metadata", Array.from(p.metadata)]);
  const m = requestMapWithActAs(entries, p.actAs);
  if (p.extraction !== undefined && p.extraction !== "enabled") {
    m.set("extraction", p.extraction);
  }
  return toCbor(m);
}

/** Decode a SPACE_CREATE (`0x0070`) request payload. */
export function decodeSpaceCreate(bytes: Uint8Array): SpaceCreateRequest {
  const m = asMap(fromCbor(bytes));
  return {
    metadata: m.has("metadata") ? Uint8Array.from(asArray(field(m, "metadata")).map(asU8)) : null,
    actAs: decodeOptActAs(m),
    ...(m.has("extraction")
      ? { extraction: asTextVariant(field(m, "extraction"), ["enabled", "disabled"]) }
      : {}),
  };
}

/** SPACE_CREATE_RESP (`0x00F0`): the resolved space plus its registry counters. */
export interface SpaceCreateResponse {
  /** Human-readable structured space string this create resolved to. */
  space: string;
  /** `false` on an idempotent replay of an existing space. */
  created: boolean;
  createdAtUnixNanos: bigint;
  lastActiveUnixNanos: bigint;
  memoryCount: bigint;
  sessionCount: number;
}

/** Encode a SPACE_CREATE_RESP (`0x00F0`) payload. */
export function encodeSpaceCreateResponse(p: SpaceCreateResponse): Uint8Array {
  return toCbor(
    new Map<string, unknown>([
      ["space", p.space],
      ["created", p.created],
      ["created_at_unix_nanos", p.createdAtUnixNanos],
      ["last_active_unix_nanos", p.lastActiveUnixNanos],
      ["memory_count", p.memoryCount],
      ["session_count", p.sessionCount],
    ]),
  );
}

/** Decode a SPACE_CREATE_RESP (`0x00F0`) payload. */
export function decodeSpaceCreateResponse(bytes: Uint8Array): SpaceCreateResponse {
  const m = asMap(fromCbor(bytes));
  return {
    space: asStr(field(m, "space")),
    created: asBool(field(m, "created")),
    createdAtUnixNanos: asU64(field(m, "created_at_unix_nanos")),
    lastActiveUnixNanos: asU64(field(m, "last_active_unix_nanos")),
    memoryCount: asU64(field(m, "memory_count")),
    sessionCount: asU32(field(m, "session_count")),
  };
}

/** One page request of a cursor-paged list: at most `limit` rows, from
 * `cursor` (empty on the first page, otherwise the prior page's
 * `nextCursor`). */
interface PageRequest {
  limit: number;
  /** Empty on the first page; otherwise the opaque `nextCursor`. */
  cursor: Uint8Array;
  /** Effective identity this list runs as. `null` (CBOR-omitted) runs as the
   * connection's own key-bound identity. */
  actAs?: ActAs | null;
}

function encodePageRequest(p: PageRequest): Uint8Array {
  return toCbor(
    requestMapWithActAs(
      [
        ["limit", p.limit],
        ["cursor", Array.from(p.cursor)],
      ],
      p.actAs,
    ),
  );
}

function decodePageRequest(bytes: Uint8Array): PageRequest {
  const m = asMap(fromCbor(bytes));
  return {
    limit: asU32(field(m, "limit")),
    cursor: decodeByteArray(field(m, "cursor")),
    actAs: decodeOptActAs(m),
  };
}

/** Largest `limit` one `SPACE_LIST_REQ` may ask for. */
export const SPACE_LIST_MAX_LIMIT = 1000;

/** Most spaces one `SPACE_LIST_REQ` may name in `spaces`. */
export const SPACE_LIST_MAX_SPACES = 200;

/** SPACE_LIST (`0x0071`): one page of the caller's namespace's spaces, in the
 * namespace's stable space order. `limit` is validated server-side to
 * 1..={@link SPACE_LIST_MAX_LIMIT}; `cursor` is empty on the first page,
 * otherwise the prior page's `nextCursor`. */
export interface SpaceListRequest {
  limit: number;
  /** Empty on the first page; otherwise the opaque `nextCursor`. */
  cursor: Uint8Array;
  /** Only these spaces, named as `act_as.space` names a space. Absent or
   * empty lists every space. Otherwise 1..={@link SPACE_LIST_MAX_SPACES}
   * distinct names; a space that is unknown or outside the caller's
   * namespace is absent from the page. Brain refuses more than
   * {@link SPACE_LIST_MAX_SPACES}, a duplicate, a blank name, a control
   * character or an over-long name with `InvalidArgument` naming `spaces`.
   * CBOR-omitted when empty. */
  spaces?: string[];
  /** Effective identity this list runs as. `null` (CBOR-omitted) runs as the
   * connection's own key-bound identity. */
  actAs?: ActAs | null;
}

/** Encode a SPACE_LIST (`0x0071`) request. */
export function encodeSpaceList(p: SpaceListRequest): Uint8Array {
  const entries: [string, unknown][] = [
    ["limit", p.limit],
    ["cursor", Array.from(p.cursor)],
  ];
  if (p.spaces?.length) entries.push(["spaces", p.spaces]);
  return toCbor(requestMapWithActAs(entries, p.actAs));
}

/** Decode a SPACE_LIST (`0x0071`) request payload. */
export function decodeSpaceList(bytes: Uint8Array): SpaceListRequest {
  const m = asMap(fromCbor(bytes));
  return {
    limit: asU32(field(m, "limit")),
    cursor: decodeByteArray(field(m, "cursor")),
    spaces: m.has("spaces") ? asArray(m.get("spaces")).map(asStr) : [],
    actAs: decodeOptActAs(m),
  };
}

/** SPACE_LIST_RESP (`0x00F1`): one page of the caller-shard's spaces. A
 * non-empty `nextCursor` means rows may follow; a page can hold fewer than
 * `limit` spaces, even none, so page until `nextCursor` is empty.
 *
 * `crossShardComplete` says whether this listing covers the whole
 * deployment. A shard only reads its own data, so it is `true` on a
 * single-shard deployment and `false` above one, where the listing really
 * is partial until cross-shard scatter-gather lands. Treat `false` as
 * partial. */
export interface SpaceListResponse {
  spaces: SpaceView[];
  /** Empty when the listing is exhausted; otherwise resume from it. */
  nextCursor: Uint8Array;
  crossShardComplete: boolean;
}

/** Encode a SPACE_LIST_RESP (`0x00F1`) payload. */
export function encodeSpaceListResponse(p: SpaceListResponse): Uint8Array {
  return toCbor(
    new Map<string, unknown>([
      ["spaces", p.spaces.map(encodeSpaceView)],
      ["next_cursor", Array.from(p.nextCursor)],
      ["cross_shard_complete", p.crossShardComplete],
    ]),
  );
}

/** Decode a SPACE_LIST_RESP (`0x00F1`) payload. */
export function decodeSpaceListResponse(bytes: Uint8Array): SpaceListResponse {
  const m = asMap(fromCbor(bytes));
  return {
    spaces: asArray(field(m, "spaces")).map(decodeSpaceView),
    nextCursor: decodeByteArray(field(m, "next_cursor")),
    crossShardComplete: asBool(field(m, "cross_shard_complete")),
  };
}

/** SPACE_DELETE (`0x0072`): GDPR erasure of the caller's effective space —
 * removes every row under `(namespace, space)`. Hard/immediate. */
export interface SpaceDeleteRequest {
  /** Effective identity this delete runs as. `null` (CBOR-omitted) runs as
   * the connection's own key-bound identity. */
  actAs?: ActAs | null;
}

/** Encode a SPACE_DELETE (`0x0072`) request. */
export function encodeSpaceDelete(p: SpaceDeleteRequest): Uint8Array {
  return toCbor(requestMapWithActAs([], p.actAs));
}

/** Decode a SPACE_DELETE (`0x0072`) request payload. */
export function decodeSpaceDelete(bytes: Uint8Array): SpaceDeleteRequest {
  const m = asMap(fromCbor(bytes));
  return {
    actAs: decodeOptActAs(m),
  };
}

/** SPACE_DELETE_RESP (`0x00F2`): the targeted space and cascade result. */
export interface SpaceDeleteResponse {
  /** Human-readable structured space string this delete targeted. */
  space: string;
  /** `false` when the space had no registry row. */
  existed: boolean;
  memoriesForgotten: bigint;
}

/** Encode a SPACE_DELETE_RESP (`0x00F2`) payload. */
export function encodeSpaceDeleteResponse(p: SpaceDeleteResponse): Uint8Array {
  return toCbor(
    new Map<string, unknown>([
      ["space", p.space],
      ["existed", p.existed],
      ["memories_forgotten", p.memoriesForgotten],
    ]),
  );
}

/** Decode a SPACE_DELETE_RESP (`0x00F2`) payload. */
export function decodeSpaceDeleteResponse(bytes: Uint8Array): SpaceDeleteResponse {
  const m = asMap(fromCbor(bytes));
  return {
    space: asStr(field(m, "space")),
    existed: asBool(field(m, "existed")),
    memoriesForgotten: asU64(field(m, "memories_forgotten")),
  };
}

// ---------------------------------------------------------------------------
// SPACE_STATE. Each statistic is exact or unknown with a reason; an unknown
// statistic is never reported as zero.
// ---------------------------------------------------------------------------

/** SPACE_STATUS reads the settlement frontier of the effective space. */
export interface SpaceStatusRequest {
  actAs?: ActAs | null;
}

export function encodeSpaceStatus(p: SpaceStatusRequest): Uint8Array {
  return toCbor(requestMapWithActAs([], p.actAs));
}

export function decodeSpaceStatus(bytes: Uint8Array): SpaceStatusRequest {
  return { actAs: decodeOptActAs(asMap(fromCbor(bytes))) };
}

export interface SpaceStatusResponse {
  acceptedWriteLsn: bigint;
  settledThroughLsn: bigint;
  settled: boolean;
  /**
   * Every write is settled and no derivation stage has work queued or in
   * flight, consolidation and schema re-derivation included. Only work
   * started by a later write or schema change makes it false again.
   */
  quiescent: boolean;
  /** Writes whose memory still waits for its embedding. */
  embeddingPending: bigint;
  extractionPending: bigint;
  entityResolutionPending: bigint;
  statementIndexingPending: bigint;
  lexicalPublicationPending: bigint;
  statementVectorsQueued: bigint;
  statementVectorsInFlight: bigint;
  /** Memories queued for their similarity and temporal links. */
  linksPending: bigint;
  autoEdgesPending: bigint;
  temporalEdgesPending: bigint;
  /** Memories queued for consolidation, including those a running pass holds until it commits. */
  consolidationPending: bigint;
  failedWrites: bigint;
  /** Open entities waiting under the identity keys their referring roles
   * carried; each resolves whenever identity arrives for one of its keys.
   * Neither verdict waits for them. */
  openReferences: bigint;
  /** Open references with a review proposal pending against the confirmed
   * entities holding their key. Neither verdict waits for them. */
  ambiguousReferences: bigint;
  /** Referring roles the space's current publications keep as their words
   * because they carry no key any identity could resolve. They never become
   * entities and close only when the memory publishes again without them or
   * is forgotten. Neither verdict waits for them. */
  unkeyedReferences: bigint;
  /** Facts refused when they were composed, such as a malformed extraction.
   * They are not failed writes. */
  refusedFacts: bigint;
  firstFailure: SpaceStatusFailure | null;
  latestFailure: SpaceStatusFailure | null;
  schemaRederivation: SchemaRederivationStatus;
  /** Memories queued for embedding and extraction, as the space last measured them. */
  processingLag: bigint;
  /** The lag the space may reach before new writes wait for it to drain. */
  processingLagBudget: bigint;
}

const schemaRederivationStates = ["idle", "running", "complete", "failed"] as const;
export type SchemaRederivationState = (typeof schemaRederivationStates)[number];

/** Progress for the current target schema generation. */
export interface SchemaRederivationStatus {
  schemaGenerationId: SchemaGenerationId;
  state: SchemaRederivationState;
  scanComplete: boolean;
  examined: bigint;
  replaced: bigint;
  skipped: bigint;
  pending: bigint;
  failed: bigint;
}

function encodeSchemaRederivation(value: SchemaRederivationStatus): Map<string, unknown> {
  return new Map<string, unknown>([
    ["schema_generation_id", checkedSchemaGenerationId(value.schemaGenerationId)],
    ["state", value.state],
    ["scan_complete", value.scanComplete],
    ["examined", asU64(value.examined)],
    ["replaced", asU64(value.replaced)],
    ["skipped", asU64(value.skipped)],
    ["pending", asU64(value.pending)],
    ["failed", asU64(value.failed)],
  ]);
}

function decodeSchemaRederivation(value: unknown): SchemaRederivationStatus {
  const m = asMap(value);
  return {
    schemaGenerationId: asSchemaGenerationId(field(m, "schema_generation_id")),
    state: asTextEnum(field(m, "state"), schemaRederivationStates),
    scanComplete: asBool(field(m, "scan_complete")),
    examined: asU64(field(m, "examined")),
    replaced: asU64(field(m, "replaced")),
    skipped: asU64(field(m, "skipped")),
    pending: asU64(field(m, "pending")),
    failed: asU64(field(m, "failed")),
  };
}

export interface SpaceStatusFailure {
  writeLsn: bigint;
  member: number;
  stage: LifecycleStage;
  cause: LifecycleFailureCause;
  /** When the failure was recorded, if known. */
  atUnixNanos?: bigint;
  /** The memory the failed member wrote, if known. */
  memoryId?: bigint;
}

function encodeStatusFailure(failure: SpaceStatusFailure): Map<string, unknown> {
  return new Map<string, unknown>([
    ["write_lsn", failure.writeLsn],
    ["member", failure.member],
    ["stage", failure.stage],
    ["cause", failure.cause],
    ...optionalField("at_unix_nanos", failure.atUnixNanos, (at) => at),
    ...optionalField("memory_id", failure.memoryId, (id) => id),
  ]);
}

function decodeStatusFailure(value: unknown): SpaceStatusFailure {
  const m = asMap(value);
  return {
    writeLsn: asU64(field(m, "write_lsn")),
    member: asU32(field(m, "member")),
    stage: decodeLifecycleStage(field(m, "stage")),
    cause: decodeLifecycleCause(field(m, "cause")),
    ...(m.get("at_unix_nanos") != null ? { atUnixNanos: asU64(field(m, "at_unix_nanos")) } : {}),
    ...(m.get("memory_id") != null ? { memoryId: asU128(field(m, "memory_id")) } : {}),
  };
}

export function encodeSpaceStatusResponse(p: SpaceStatusResponse): Uint8Array {
  return toCbor(
    new Map<string, unknown>([
      ["accepted_write_lsn", p.acceptedWriteLsn],
      ["settled_through_lsn", p.settledThroughLsn],
      ["settled", p.settled],
      ["quiescent", p.quiescent],
      ["embedding_pending", p.embeddingPending],
      ["extraction_pending", p.extractionPending],
      ["entity_resolution_pending", p.entityResolutionPending],
      ["statement_indexing_pending", p.statementIndexingPending],
      ["lexical_publication_pending", p.lexicalPublicationPending],
      ["statement_vectors_queued", p.statementVectorsQueued],
      ["statement_vectors_in_flight", p.statementVectorsInFlight],
      ["links_pending", p.linksPending],
      ["auto_edges_pending", p.autoEdgesPending],
      ["temporal_edges_pending", p.temporalEdgesPending],
      ["consolidation_pending", p.consolidationPending],
      ["failed_writes", p.failedWrites],
      ["open_references", p.openReferences],
      ["ambiguous_references", p.ambiguousReferences],
      ["unkeyed_references", p.unkeyedReferences],
      ["refused_facts", p.refusedFacts],
      ["first_failure", p.firstFailure === null ? null : encodeStatusFailure(p.firstFailure)],
      ["latest_failure", p.latestFailure === null ? null : encodeStatusFailure(p.latestFailure)],
      ["schema_rederivation", encodeSchemaRederivation(p.schemaRederivation)],
      ["processing_lag", p.processingLag],
      ["processing_lag_budget", p.processingLagBudget],
    ]),
  );
}

export function decodeSpaceStatusResponse(bytes: Uint8Array): SpaceStatusResponse {
  const m = asMap(fromCbor(bytes));
  return {
    acceptedWriteLsn: asU64(field(m, "accepted_write_lsn")),
    settledThroughLsn: asU64(field(m, "settled_through_lsn")),
    settled: asBool(field(m, "settled")),
    quiescent: asBool(field(m, "quiescent")),
    embeddingPending: asU64(field(m, "embedding_pending")),
    extractionPending: asU64(field(m, "extraction_pending")),
    entityResolutionPending: asU64(field(m, "entity_resolution_pending")),
    statementIndexingPending: asU64(field(m, "statement_indexing_pending")),
    lexicalPublicationPending: asU64(field(m, "lexical_publication_pending")),
    statementVectorsQueued: asU64(field(m, "statement_vectors_queued")),
    statementVectorsInFlight: asU64(field(m, "statement_vectors_in_flight")),
    linksPending: asU64(field(m, "links_pending")),
    autoEdgesPending: asU64(field(m, "auto_edges_pending")),
    temporalEdgesPending: asU64(field(m, "temporal_edges_pending")),
    consolidationPending: asU64(field(m, "consolidation_pending")),
    failedWrites: asU64(field(m, "failed_writes")),
    openReferences: asU64(field(m, "open_references")),
    ambiguousReferences: asU64(field(m, "ambiguous_references")),
    unkeyedReferences: asU64(field(m, "unkeyed_references")),
    refusedFacts: asU64(field(m, "refused_facts")),
    firstFailure: asOpt(field(m, "first_failure"), decodeStatusFailure),
    latestFailure: asOpt(field(m, "latest_failure"), decodeStatusFailure),
    schemaRederivation: decodeSchemaRederivation(field(m, "schema_rederivation")),
    processingLag: asU64(field(m, "processing_lag")),
    processingLagBudget: asU64(field(m, "processing_lag_budget")),
  };
}

/** SPACE_STATE (`0x007D`): exact statistics of the caller's effective space. */
export interface SpaceStateRequest {
  /** Effective identity this read runs as. `null` (CBOR-omitted) runs as the
   * connection's own key-bound identity. */
  actAs?: ActAs | null;
}

/** Encode a SPACE_STATE (`0x007D`) request. */
export function encodeSpaceState(p: SpaceStateRequest): Uint8Array {
  return toCbor(requestMapWithActAs([], p.actAs));
}

/** Decode a SPACE_STATE (`0x007D`) request payload. */
export function decodeSpaceState(bytes: Uint8Array): SpaceStateRequest {
  return { actAs: decodeOptActAs(asMap(fromCbor(bytes))) };
}

/** Why a space statistic is unknown. */
export type UnknownReason = "rebuilding" | "unavailable";

/** A statistic that is exact, or unknown for a reason. */
export type Known<T> = { state: "exact"; value: T } | { state: "unknown"; reason: UnknownReason };

function encodeKnown<T>(known: Known<T>, value: (v: T) => Map<string, unknown>): unknown {
  return known.state === "exact"
    ? new Map<string, unknown>([
        ["state", "exact"],
        ["value", value(known.value)],
      ])
    : new Map<string, unknown>([
        ["state", "unknown"],
        ["reason", known.reason],
      ]);
}

function decodeKnown<T>(raw: unknown, value: (m: Map<string, unknown>) => T): Known<T> {
  const m = asMap(raw);
  const state = asStr(field(m, "state"));
  if (state === "exact") return { state, value: value(asMap(field(m, "value"))) };
  if (state === "unknown") {
    const reason = asStr(field(m, "reason"));
    if (reason !== "rebuilding" && reason !== "unavailable") {
      throw new CborError(`unknown statistic reason: ${reason}`);
    }
    return { state, reason };
  }
  throw new CborError(`unknown statistic state: ${state}`);
}

export type Count = { state: "exact"; value: bigint } | { state: "unindexed" };

function encodeCount(p: Count): Map<string, unknown> {
  const m = new Map<string, unknown>([["state", p.state]]);
  if (p.state === "exact") m.set("value", p.value);
  return m;
}

function decodeCount(value: unknown): Count {
  const m = asMap(value);
  const state = asTextVariant(field(m, "state"), ["exact", "unindexed"]);
  return state === "exact" ? { state, value: asU64(field(m, "value")) } : { state };
}

export interface SpaceCounts {
  memories: Count;
  entities: Count;
  relations: Count;
  sessions: Count;
  statements: Count;
  forgotten: Count;
}

function encodeSpaceCounts(p: SpaceCounts): Map<string, unknown> {
  return new Map<string, unknown>([
    ["memories", encodeCount(p.memories)],
    ["entities", encodeCount(p.entities)],
    ["relations", encodeCount(p.relations)],
    ["sessions", encodeCount(p.sessions)],
    ["statements", encodeCount(p.statements)],
    ["forgotten", encodeCount(p.forgotten)],
  ]);
}

function decodeSpaceCounts(value: unknown): SpaceCounts {
  const m = asMap(value);
  return {
    memories: decodeCount(field(m, "memories")),
    entities: decodeCount(field(m, "entities")),
    relations: decodeCount(field(m, "relations")),
    sessions: decodeCount(field(m, "sessions")),
    statements: decodeCount(field(m, "statements")),
    forgotten: decodeCount(field(m, "forgotten")),
  };
}

export interface MemoryKindCounts {
  episodic: Count;
  semantic: Count;
  consolidated: Count;
}

function encodeMemoryKindCounts(p: MemoryKindCounts): Map<string, unknown> {
  return new Map<string, unknown>([
    ["episodic", encodeCount(p.episodic)],
    ["semantic", encodeCount(p.semantic)],
    ["consolidated", encodeCount(p.consolidated)],
  ]);
}

function decodeMemoryKindCounts(value: unknown): MemoryKindCounts {
  const m = asMap(value);
  return {
    episodic: decodeCount(field(m, "episodic")),
    semantic: decodeCount(field(m, "semantic")),
    consolidated: decodeCount(field(m, "consolidated")),
  };
}

export interface StoreClassBytes {
  records: bigint;
  vectors: bigint;
  lexical: bigint;
  graph: bigint;
}

function encodeStoreClassBytes(p: StoreClassBytes): Map<string, unknown> {
  return new Map<string, unknown>([
    ["records", p.records],
    ["vectors", p.vectors],
    ["lexical", p.lexical],
    ["graph", p.graph],
  ]);
}

function decodeStoreClassBytes(value: unknown): StoreClassBytes {
  const m = asMap(value);
  return {
    records: asU64(field(m, "records")),
    vectors: asU64(field(m, "vectors")),
    lexical: asU64(field(m, "lexical")),
    graph: asU64(field(m, "graph")),
  };
}

export interface SpaceStateResponse {
  counts: Known<SpaceCounts>;
  byKind: Known<MemoryKindCounts>;
  storedBytes: Known<StoreClassBytes>;
  statsEpoch: bigint;
  extraction: ExtractionMode;
}

export function encodeSpaceStateResponse(p: SpaceStateResponse): Uint8Array {
  const m = new Map<string, unknown>();
  m.set("counts", encodeKnown(p.counts, encodeSpaceCounts));
  m.set("by_kind", encodeKnown(p.byKind, encodeMemoryKindCounts));
  m.set("stored_bytes", encodeKnown(p.storedBytes, encodeStoreClassBytes));
  m.set("stats_epoch", p.statsEpoch);
  m.set("extraction", p.extraction);
  return toCbor(m);
}

export function decodeSpaceStateResponse(bytes: Uint8Array): SpaceStateResponse {
  const m = asMap(fromCbor(bytes));
  return {
    counts: decodeKnown(field(m, "counts"), decodeSpaceCounts),
    byKind: decodeKnown(field(m, "by_kind"), decodeMemoryKindCounts),
    storedBytes: decodeKnown(field(m, "stored_bytes"), decodeStoreClassBytes),
    statsEpoch: asU64(field(m, "stats_epoch")),
    extraction: asTextVariant(field(m, "extraction"), ["enabled", "disabled"]),
  };
}

// ---------------------------------------------------------------------------
// RECEIPT_LOOKUP. Recovers the receipt of an operation the caller may not
// have seen answered.
// ---------------------------------------------------------------------------

/** Exactly one selector: the 16-byte idempotency key the operation was sent
 * with, or the server request id its response carried. */
export type ReceiptLookupBy = { idempotencyKey: Uint8Array } | { serverRequestId: bigint };

/** RECEIPT_LOOKUP (`0x007E`). */
export interface ReceiptLookupRequest {
  by: ReceiptLookupBy;
  /** Effective identity this lookup runs as. `null` (CBOR-omitted) runs as
   * the connection's own key-bound identity. */
  actAs?: ActAs | null;
}

/** RECEIPT_LOOKUP_RESP (`0x00FE`): `found` carries the operation's receipt,
 * `in_flight` means it has not finished, `not_found` means no operation is
 * known by that selector. */
export type ReceiptLookupResponse =
  | { state: "found"; receipt: Receipt }
  | { state: "in_flight" }
  | { state: "not_found" };

/** Encode a RECEIPT_LOOKUP (`0x007E`) request. */
export function encodeReceiptLookup(p: ReceiptLookupRequest): Uint8Array {
  const by =
    "idempotencyKey" in p.by
      ? new Map<string, unknown>([["idempotency_key", p.by.idempotencyKey]])
      : new Map<string, unknown>([["server_request_id", packedRequestId(p.by.serverRequestId)]]);
  return toCbor(requestMapWithActAs([["by", by]], p.actAs));
}

/** Decode a RECEIPT_LOOKUP (`0x007E`) request payload. */
export function decodeReceiptLookup(bytes: Uint8Array): ReceiptLookupRequest {
  const m = asMap(fromCbor(bytes));
  const by = asMap(field(m, "by"));
  if (by.size !== 1) throw new CborError("receipt lookup requires exactly one selector");
  const selector: ReceiptLookupBy = by.has("idempotency_key")
    ? { idempotencyKey: asUuidBytes(field(by, "idempotency_key")) }
    : { serverRequestId: requestId(field(by, "server_request_id")) };
  if ("idempotencyKey" in selector && selector.idempotencyKey.length !== 16) {
    throw new CborError("an idempotency key is 16 bytes");
  }
  return { by: selector, actAs: decodeOptActAs(m) };
}

/** Encode a RECEIPT_LOOKUP_RESP (`0x00FE`) payload. */
export function encodeReceiptLookupResponse(p: ReceiptLookupResponse): Uint8Array {
  const m = new Map<string, unknown>([["state", p.state]]);
  if (p.state === "found") m.set("receipt", encodeReceipt(p.receipt));
  return toCbor(m);
}

/** Decode a RECEIPT_LOOKUP_RESP (`0x00FE`) payload. */
export function decodeReceiptLookupResponse(bytes: Uint8Array): ReceiptLookupResponse {
  // A receipt keys its stage timings by integer, which only a Map can hold.
  const m = asMap(fromCbor(bytes, true));
  const state = asStr(field(m, "state"));
  if (state === "found") return { state, receipt: decodeReceipt(field(m, "receipt")) };
  if (state === "in_flight" || state === "not_found") return { state };
  throw new CborError(`unknown receipt lookup state: ${state}`);
}

// ---------------------------------------------------------------------------
// SESSION registry (SESSION_CREATE / SESSION_LIST / SESSION_DELETE).
//
// A session is a conversation/run grouping within a space — soft grouping,
// never an isolation boundary. `sessionId` is the client's opaque `u64`
// (carried as a bigint, matching the ENCODE session field). Every SESSION_*
// response echoes the resolved 16-byte `space_id` (CBOR byte string). Optional
// `title` / `act_as` are CBOR-omitted when null.
// ---------------------------------------------------------------------------

/** One session row in a {@link SessionListResponse}. */
export interface SessionView {
  sessionId: bigint;
  createdAtUnixNanos: bigint;
  lastActiveUnixNanos: bigint;
  /** Optional human label; `null` when unset (CBOR-omitted). */
  title: string | null;
  memoryCount: number;
}

function encodeSessionView(v: SessionView): Map<string, unknown> {
  const m = new Map<string, unknown>([
    ["session_id", v.sessionId],
    ["created_at_unix_nanos", v.createdAtUnixNanos],
    ["last_active_unix_nanos", v.lastActiveUnixNanos],
  ]);
  if (v.title !== null) m.set("title", v.title);
  m.set("memory_count", v.memoryCount);
  return m;
}

function decodeSessionView(value: unknown): SessionView {
  const m = asMap(value);
  return {
    sessionId: asU64(field(m, "session_id")),
    createdAtUnixNanos: asU64(field(m, "created_at_unix_nanos")),
    lastActiveUnixNanos: asU64(field(m, "last_active_unix_nanos")),
    title: asOpt(m.get("title"), asStr),
    memoryCount: asU32(field(m, "memory_count")),
  };
}

/** SESSION_CREATE (`0x0073`): provision a session under the caller's effective
 * space explicitly; idempotent. */
export interface SessionCreateRequest {
  sessionId: bigint;
  /** Optional human label; `null` (CBOR-omitted) leaves it unset. */
  title: string | null;
  /** Effective identity this create runs as. `null` (CBOR-omitted) runs as
   * the connection's own key-bound identity. */
  actAs?: ActAs | null;
}

/** Encode a SESSION_CREATE (`0x0073`) request. */
export function encodeSessionCreate(p: SessionCreateRequest): Uint8Array {
  const entries: [string, unknown][] = [["session_id", p.sessionId]];
  if (p.title !== null) entries.push(["title", p.title]);
  return toCbor(requestMapWithActAs(entries, p.actAs));
}

/** Decode a SESSION_CREATE (`0x0073`) request payload. */
export function decodeSessionCreate(bytes: Uint8Array): SessionCreateRequest {
  const m = asMap(fromCbor(bytes));
  return {
    sessionId: asU64(field(m, "session_id")),
    title: m.has("title") ? asStr(field(m, "title")) : null,
    actAs: decodeOptActAs(m),
  };
}

/** SESSION_CREATE_RESP (`0x00F3`): the resolved space + session plus counters. */
export interface SessionCreateResponse {
  /** 16-byte resolved space id echo (CBOR byte string). */
  spaceId: WireUuid;
  sessionId: bigint;
  /** `false` on an idempotent replay of an existing session. */
  created: boolean;
  createdAtUnixNanos: bigint;
  lastActiveUnixNanos: bigint;
  memoryCount: number;
}

/** Encode a SESSION_CREATE_RESP (`0x00F3`) payload. */
export function encodeSessionCreateResponse(p: SessionCreateResponse): Uint8Array {
  return toCbor(
    new Map<string, unknown>([
      ["space_id", p.spaceId],
      ["session_id", p.sessionId],
      ["created", p.created],
      ["created_at_unix_nanos", p.createdAtUnixNanos],
      ["last_active_unix_nanos", p.lastActiveUnixNanos],
      ["memory_count", p.memoryCount],
    ]),
  );
}

/** Decode a SESSION_CREATE_RESP (`0x00F3`) payload. */
export function decodeSessionCreateResponse(bytes: Uint8Array): SessionCreateResponse {
  const m = asMap(fromCbor(bytes));
  return {
    spaceId: asUuidBytes(field(m, "space_id")),
    sessionId: asU64(field(m, "session_id")),
    created: asBool(field(m, "created")),
    createdAtUnixNanos: asU64(field(m, "created_at_unix_nanos")),
    lastActiveUnixNanos: asU64(field(m, "last_active_unix_nanos")),
    memoryCount: asU32(field(m, "memory_count")),
  };
}

/** Largest `limit` one `SESSION_LIST_REQ` may ask for. */
export const SESSION_LIST_MAX_LIMIT = 1000;

/** SESSION_LIST (`0x0074`): one page of one `(namespace, space)`'s sessions,
 * most recently active first. `limit` is validated server-side to
 * 1..={@link SESSION_LIST_MAX_LIMIT}; `cursor` is empty on the first page,
 * otherwise the prior page's `nextCursor`. */
export interface SessionListRequest {
  limit: number;
  /** Empty on the first page; otherwise the opaque `nextCursor`. */
  cursor: Uint8Array;
  /** Effective identity this list runs as. `null` (CBOR-omitted) runs as the
   * connection's own key-bound identity. */
  actAs?: ActAs | null;
}

/** Encode a SESSION_LIST (`0x0074`) request. */
export function encodeSessionList(p: SessionListRequest): Uint8Array {
  return encodePageRequest(p);
}

/** Decode a SESSION_LIST (`0x0074`) request payload. */
export function decodeSessionList(bytes: Uint8Array): SessionListRequest {
  return decodePageRequest(bytes);
}

/** SESSION_LIST_RESP (`0x00F4`): one page of one space's sessions, most
 * recently active first. A non-empty `nextCursor` means rows may follow; a
 * page can hold fewer than `limit` sessions, even none, so page until
 * `nextCursor` is empty. */
export interface SessionListResponse {
  /** 16-byte resolved space id echo (CBOR byte string). */
  spaceId: WireUuid;
  sessions: SessionView[];
  /** Empty when the listing is exhausted; otherwise resume from it. */
  nextCursor: Uint8Array;
}

/** Encode a SESSION_LIST_RESP (`0x00F4`) payload. */
export function encodeSessionListResponse(p: SessionListResponse): Uint8Array {
  return toCbor(
    new Map<string, unknown>([
      ["space_id", p.spaceId],
      ["sessions", p.sessions.map(encodeSessionView)],
      ["next_cursor", Array.from(p.nextCursor)],
    ]),
  );
}

/** Decode a SESSION_LIST_RESP (`0x00F4`) payload. */
export function decodeSessionListResponse(bytes: Uint8Array): SessionListResponse {
  const m = asMap(fromCbor(bytes));
  return {
    spaceId: asUuidBytes(field(m, "space_id")),
    sessions: asArray(field(m, "sessions")).map(decodeSessionView),
    nextCursor: decodeByteArray(field(m, "next_cursor")),
  };
}

export interface SessionGetRequest {
  sessionId: bigint;
  actAs?: ActAs | null;
}

export function encodeSessionGet(p: SessionGetRequest): Uint8Array {
  const m = new Map<string, unknown>();
  m.set("session_id", p.sessionId);
  if (p.actAs != null) m.set("act_as", encodeActAs(p.actAs));
  return toCbor(m);
}

export function decodeSessionGet(bytes: Uint8Array): SessionGetRequest {
  const m = closedMap(fromCbor(bytes), ["session_id", "act_as"]);
  return {
    sessionId: asU64(field(m, "session_id")),
    ...(m.get("act_as") != null ? { actAs: decodeActAs(field(m, "act_as")) } : {}),
  };
}

export function encodeSessionGetResponse(p: SessionView): Uint8Array {
  return toCbor(encodeSessionView(p));
}

export function decodeSessionGetResponse(bytes: Uint8Array): SessionView {
  return decodeSessionView(fromCbor(bytes));
}

/** SESSION_DELETE (`0x0075`): remove a session's memories + graph rows. Defaults
 * to soft (7-day grace); `hard = true` zeroes immediately. The default session
 * (`sessionId = 0`) is non-deletable. */
export interface SessionDeleteRequest {
  sessionId: bigint;
  /** `true` ⇒ hard tombstone (immediate); `false` (default) ⇒ soft. Always
   * present on the wire. */
  hard: boolean;
  /** Effective identity this delete runs as. `null` (CBOR-omitted) runs as
   * the connection's own key-bound identity. */
  actAs?: ActAs | null;
}

/** Encode a SESSION_DELETE (`0x0075`) request. */
export function encodeSessionDelete(p: SessionDeleteRequest): Uint8Array {
  return toCbor(
    requestMapWithActAs(
      [
        ["session_id", p.sessionId],
        ["hard", p.hard],
      ],
      p.actAs,
    ),
  );
}

/** Decode a SESSION_DELETE (`0x0075`) request payload. */
export function decodeSessionDelete(bytes: Uint8Array): SessionDeleteRequest {
  const m = asMap(fromCbor(bytes));
  return {
    sessionId: asU64(field(m, "session_id")),
    hard: m.has("hard") ? asBool(field(m, "hard")) : false,
    actAs: decodeOptActAs(m),
  };
}

/** SESSION_DELETE_RESP (`0x00F5`): the targeted space + session and cascade result. */
export interface SessionDeleteResponse {
  /** 16-byte resolved space id echo (CBOR byte string). */
  spaceId: WireUuid;
  sessionId: bigint;
  /** `false` when the session had no registry row. */
  existed: boolean;
  memoriesForgotten: bigint;
}

/** Encode a SESSION_DELETE_RESP (`0x00F5`) payload. */
export function encodeSessionDeleteResponse(p: SessionDeleteResponse): Uint8Array {
  return toCbor(
    new Map<string, unknown>([
      ["space_id", p.spaceId],
      ["session_id", p.sessionId],
      ["existed", p.existed],
      ["memories_forgotten", p.memoriesForgotten],
    ]),
  );
}

/** Decode a SESSION_DELETE_RESP (`0x00F5`) payload. */
export function decodeSessionDeleteResponse(bytes: Uint8Array): SessionDeleteResponse {
  const m = asMap(fromCbor(bytes));
  return {
    spaceId: asUuidBytes(field(m, "space_id")),
    sessionId: asU64(field(m, "session_id")),
    existed: asBool(field(m, "existed")),
    memoriesForgotten: asU64(field(m, "memories_forgotten")),
  };
}

// ---------------------------------------------------------------------------
// ENCODE / ENCODE_VECTOR_DIRECT.
// ---------------------------------------------------------------------------

/** One outgoing edge a write asks the server to create from the new memory to an existing one. */
export interface EdgeRequest {
  target: bigint;
  kind: EdgeKindWire;
  weight: number;
}

function encodeEdge(e: EdgeRequest): Map<string, unknown> {
  return new Map<string, unknown>([
    ["target", e.target],
    ["kind", e.kind],
    ["weight", f32(e.weight)],
  ]);
}

function decodeEdge(value: unknown): EdgeRequest {
  const m = asMap(value);
  return {
    target: asU128(field(m, "target")),
    kind: asU8(field(m, "kind")),
    weight: asFloat(field(m, "weight")),
  };
}

/**
 * Write-completion mode — how long a write op blocks before it returns.
 * `Ack` returns after the durable sync ack (the fast default); `Derived`
 * blocks until async derivation completes and the ENCODE response carries a
 * populated `trace: EncodeTrace`. Integer discriminant on the wire, OMITTED
 * from the CBOR map when `Ack` (the server defaults to `Ack`). Writes use
 * `wait`; reads keep `trace`.
 */
export enum WaitMode {
  Ack = 0,
  Derived = 1,
}

const creationPrecisions = [
  "Year",
  "Season",
  "Month",
  "Week",
  "Day",
  "PartOfDay",
  "Hour",
  "Minute",
  "Second",
  "Nanos",
] as const;
const timePrecisions = [...creationPrecisions, "Unknown", "UnknownWithinRange"] as const;
export type TimePrecision = (typeof timePrecisions)[number];

/** A Gregorian wall clock without a UTC offset. */
export interface CivilDateTime {
  year: number;
  month: number;
  day: number;
  hour: number;
  minute: number;
  second: number;
  nanosecond: number;
}

export interface CreatedAt {
  value: TimePoint;
  precision: (typeof creationPrecisions)[number];
  zone?: TimeZone | null;
}

export type TimeZone =
  | { kind: "iana"; name: string }
  | { kind: "offset"; seconds: number }
  | { kind: "floating" };

export interface Source {
  id?: string | null;
  title?: string | null;
  partOf?: string | null;
}

export interface AudienceMember {
  agent: string;
  primary: boolean;
}

export interface Attachment {
  text: string;
  mediaType: string;
}

export interface SegmentSource {
  span: Span;
  createdAt?: CreatedAt | null;
  creator?: string | null;
}

/** The most participants one source context declares. */
export const MAX_PARTICIPANTS = 64;

/** Source metadata carried separately from the memory text. */
export interface SourceContext {
  createdAt?: CreatedAt | null;
  creator?: string | null;
  submitter?: string | null;
  audience?: AudienceMember[];
  source?: Source | null;
  attachments?: Attachment[];
  lang?: string | null;
  region?: string | null;
  segments?: SegmentSource[];
  /** What kind of content the memory is. Omitted from the map when undeclared. */
  sourceKind?: SourceKindWire | null;
  /** What kind of agent `creator` is. Omitted from the map when undeclared. */
  creatorKind?: AgentKindWire | null;
  /** Everyone taking part in the content, at most {@link MAX_PARTICIPANTS}.
   * With no primary `audience` member, the single participant other than the
   * speaker is the addressee. Omitted from the map when empty. */
  participants?: string[];
  /** A group the content addresses as its reader, such as "employees". */
  audienceGroup?: string | null;
  /** The principal an agent creator acts for. */
  onBehalfOf?: string | null;
  /** The organization the creator speaks for. */
  organization?: string | null;
}

function encodeCivilDateTime(dt: CivilDateTime): Map<string, unknown> {
  return new Map<string, unknown>([
    ["year", dt.year],
    ["month", dt.month],
    ["day", dt.day],
    ["hour", dt.hour],
    ["minute", dt.minute],
    ["second", dt.second],
    ["nanosecond", dt.nanosecond],
  ]);
}

function decodeCivilDateTime(value: unknown): CivilDateTime {
  const m = closedMap(value, ["year", "month", "day", "hour", "minute", "second", "nanosecond"]);
  return {
    year: asI32(field(m, "year")),
    month: asU8(field(m, "month")),
    day: asU8(field(m, "day")),
    hour: asU8(field(m, "hour")),
    minute: asU8(field(m, "minute")),
    second: asU8(field(m, "second")),
    nanosecond: asU32(field(m, "nanosecond")),
  };
}

function encodeTimePoint(value: TimePoint): Map<string, unknown> {
  return value.kind === "civil"
    ? tagged("Civil", encodeCivilDateTime(value.dt))
    : tagged("Instant", asI128(value.nanos));
}

function decodeTimePoint(value: unknown): TimePoint {
  const [kind, raw] = asTagged(value);
  switch (kind) {
    case "Civil":
      return { kind: "civil", dt: decodeCivilDateTime(raw) };
    case "Instant":
      return { kind: "instant", nanos: asI128(raw) };
    default:
      throw new CborError("unknown time point variant");
  }
}

function encodeTimeZone(value: TimeZone): string | Map<string, unknown> {
  switch (value.kind) {
    case "floating":
      return value.kind;
    case "iana":
      return tagged(value.kind, value.name);
    case "offset":
      return tagged(value.kind, value.seconds);
  }
}

function decodeTimeZone(value: unknown): TimeZone {
  if (value === "floating") return { kind: value };
  const [kind, raw] = asTagged(value);
  switch (kind) {
    case "iana":
      return { kind, name: asStr(raw) };
    case "offset": {
      const seconds = asI32(raw);
      if (seconds <= -86400 || seconds >= 86400) throw new CborError("invalid zone offset");
      return { kind, seconds };
    }
    default:
      throw new CborError("unknown time zone variant");
  }
}

function encodeCreatedAt(value: CreatedAt): Map<string, unknown> {
  return new Map<string, unknown>([
    ["value", encodeTimePoint(value.value)],
    ["precision", asTextEnum(value.precision, creationPrecisions)],
    ["zone", encodeNullable(value.zone, encodeTimeZone)],
  ]);
}

function decodeCreatedAt(value: unknown): CreatedAt {
  const m = closedMap(value, ["value", "precision", "zone"]);
  return {
    value: decodeTimePoint(field(m, "value")),
    precision: asTextEnum(field(m, "precision"), creationPrecisions),
    zone: asOpt(m.get("zone"), decodeTimeZone),
  };
}

function encodeSourceContext(value: SourceContext): Map<string, unknown> {
  const map = new Map<string, unknown>([
    ["created_at", encodeNullable(value.createdAt, encodeCreatedAt)],
    ["creator", value.creator ?? null],
    ["submitter", value.submitter ?? null],
    [
      "audience",
      (value.audience ?? []).map(
        (member) =>
          new Map<string, unknown>([
            ["agent", member.agent],
            ["primary", member.primary],
          ]),
      ),
    ],
    [
      "source",
      encodeNullable(
        value.source,
        (source) =>
          new Map([
            ["id", source.id ?? null],
            ["title", source.title ?? null],
            ["part_of", source.partOf ?? null],
          ]),
      ),
    ],
    ["attachments", (value.attachments ?? []).map(encodeAttachment)],
    ["lang", value.lang ?? null],
    ["region", value.region ?? null],
    [
      "segments",
      (value.segments ?? []).map(
        (segment) =>
          new Map<string, unknown>([
            ["span", encodeSpan(segment.span)],
            ["created_at", encodeNullable(segment.createdAt, encodeCreatedAt)],
            ["creator", segment.creator ?? null],
          ]),
      ),
    ],
  ]);
  if (value.sourceKind != null) map.set("source_kind", value.sourceKind);
  if (value.creatorKind != null) map.set("creator_kind", value.creatorKind);
  if (value.participants != null && value.participants.length > 0) {
    map.set("participants", [...value.participants]);
  }
  if (value.audienceGroup != null) map.set("audience_group", value.audienceGroup);
  if (value.onBehalfOf != null) map.set("on_behalf_of", value.onBehalfOf);
  if (value.organization != null) map.set("organization", value.organization);
  return map;
}

function encodeAttachment(attachment: Attachment): Map<string, unknown> {
  return new Map([
    ["text", attachment.text],
    ["media_type", attachment.mediaType],
  ]);
}

/** The `attachments` entry of a recalled memory or turn; absent when it has none. */
function attachmentField(attachments: Attachment[]): [string, unknown][] {
  return attachments.length === 0 ? [] : [["attachments", attachments.map(encodeAttachment)]];
}

function decodeAttachments(value: unknown): Attachment[] {
  return boundedArray(value, 16).map((entry) => {
    const attachment = closedMap(entry, ["text", "media_type"]);
    return {
      text: asStr(field(attachment, "text")),
      mediaType: asStr(field(attachment, "media_type")),
    };
  });
}

function decodeSourceContext(value: unknown): SourceContext {
  const m = closedMap(value, [
    "created_at",
    "creator",
    "submitter",
    "audience",
    "source",
    "attachments",
    "lang",
    "region",
    "segments",
    "source_kind",
    "creator_kind",
    "participants",
    "audience_group",
    "on_behalf_of",
    "organization",
  ]);
  return {
    createdAt: asOpt(m.get("created_at"), decodeCreatedAt),
    creator: asOpt(m.get("creator"), asStr),
    submitter: asOpt(m.get("submitter"), asStr),
    audience: boundedArray(field(m, "audience"), 4096).map((entry) => {
      const member = closedMap(entry, ["agent", "primary"]);
      return { agent: asStr(field(member, "agent")), primary: asBool(field(member, "primary")) };
    }),
    source: asOpt(m.get("source"), (entry) => {
      const source = closedMap(entry, ["id", "title", "part_of"]);
      return {
        id: asOpt(source.get("id"), asStr),
        title: asOpt(source.get("title"), asStr),
        partOf: asOpt(source.get("part_of"), asStr),
      };
    }),
    attachments: decodeAttachments(field(m, "attachments")),
    lang: asOpt(m.get("lang"), asStr),
    region: asOpt(m.get("region"), asStr),
    segments: boundedArray(field(m, "segments"), 4096).map((entry) => {
      const segment = closedMap(entry, ["span", "created_at", "creator"]);
      return {
        span: decodeSpan(field(segment, "span")),
        createdAt: asOpt(segment.get("created_at"), decodeCreatedAt),
        creator: asOpt(segment.get("creator"), asStr),
      };
    }),
    sourceKind: asOpt(m.get("source_kind"), (kind) => asTextEnum(kind, sourceKinds)),
    creatorKind: asOpt(m.get("creator_kind"), (kind) => asTextEnum(kind, agentKinds)),
    participants: m.has("participants")
      ? boundedArray(field(m, "participants"), MAX_PARTICIPANTS).map(asStr)
      : [],
    audienceGroup: asOpt(m.get("audience_group"), asStr),
    onBehalfOf: asOpt(m.get("on_behalf_of"), asStr),
    organization: asOpt(m.get("organization"), asStr),
  };
}

/** ENCODE (`0x0020`): store an utterance with optional source context. */
export interface EncodeRequest {
  text: string;
  sessionId: bigint;
  txnId: WireUuid | null;
  sourceContext?: SourceContext | null;
  /** Effective identity this encode runs as, on behalf of the connection
   * principal. `null` (the common case, CBOR-omitted) runs as the
   * connection's own key-bound identity. */
  actAs?: ActAs | null;
  /** Write-completion mode (default {@link WaitMode.Ack}). `Derived` blocks
   * until async derivation completes and the ENCODE response carries a
   * populated `trace: EncodeTrace`. Omitted from the CBOR map when `Ack` /
   * undefined (the server defaults to `Ack`). */
  wait?: WaitMode;
  /** Opt out of content dedup and force a distinct memory. Default `false`:
   * Brain dedupes by space, session, text and normalized creator
   * and returns the existing memory (`wasDeduplicated = true`) without writing.
   * Set `true` when the same text is a genuinely distinct observation that must
   * coexist (e.g. the same fact re-stated at a different source creation time). */
  allowDuplicates?: boolean;
}

/** Encode an ENCODE (`0x0020`) request. `wait` follows `act_as`, and is
 * omitted from the map when `Ack` / undefined. */
export function encodeEncode(p: EncodeRequest): Uint8Array {
  const fields: [string, unknown][] = [
    ["text", p.text],
    ["session_id", p.sessionId],
    ["txn_id", p.txnId],
  ];
  if (p.sourceContext != null)
    fields.push(["source_context", encodeSourceContext(p.sourceContext)]);
  const map = requestMapWithActAs(fields, p.actAs);
  if (p.wait != null && p.wait !== WaitMode.Ack) map.set("wait", p.wait);
  if (p.allowDuplicates) map.set("allow_duplicates", true);
  return toCbor(map);
}

/** Decode an ENCODE (`0x0020`) request payload. */
export function decodeEncode(bytes: Uint8Array): EncodeRequest {
  const m = closedMap(fromCbor(bytes), [
    "text",
    "session_id",
    "txn_id",
    "source_context",
    "act_as",
    "wait",
    "allow_duplicates",
  ]);
  return {
    text: asStr(field(m, "text")),
    sessionId: asU64(field(m, "session_id")),
    txnId: asOptUuidBytes(field(m, "txn_id")),
    sourceContext: asOpt(m.get("source_context"), decodeSourceContext),
    actAs: decodeOptActAs(m),
    wait: m.has("wait") ? asU8(field(m, "wait")) : WaitMode.Ack,
    allowDuplicates: m.has("allow_duplicates") ? asBool(field(m, "allow_duplicates")) : false,
  };
}

/** ENCODE_VECTOR_DIRECT (`0x002A`): store a pre-computed embedding; the vector rides the trailing raw f32 section, not the CBOR map. */
export interface EncodeVectorDirectRequest {
  text: string;
  sourceContext?: SourceContext | null;
  /** Carried in the trailing raw f32 section, not the CBOR map. */
  vector: number[];
  modelFingerprint: Uint8Array;
  sessionId: bigint;
  kind: MemoryKindWire;
  salienceHint: number;
  edges: EdgeRequest[];
  txnId: WireUuid | null;
  deduplicate: boolean;
  /** Effective identity this direct-vector encode runs as. `null` (CBOR-omitted)
   * runs as the connection's own key-bound identity. */
  actAs?: ActAs | null;
}

/** Encode an ENCODE_VECTOR_DIRECT (`0x002A`) request, appending the raw f32 vector after the CBOR map. */
export function encodeEncodeVectorDirect(p: EncodeVectorDirectRequest): Uint8Array {
  const fields: [string, unknown][] = [["text", p.text]];
  if (p.sourceContext != null)
    fields.push(["source_context", encodeSourceContext(p.sourceContext)]);
  fields.push(
    ["model_fingerprint", p.modelFingerprint],
    ["session_id", p.sessionId],
    ["kind", p.kind],
    ["salience_hint", f32(p.salienceHint)],
    ["edges", p.edges.map(encodeEdge)],
    ["txn_id", p.txnId],
    ["deduplicate", p.deduplicate],
  );
  const cbor = toCbor(requestMapWithActAs(fields, p.actAs));
  const vec = f32ToLeBytes(p.vector);
  const out = new Uint8Array(cbor.length + vec.length);
  out.set(cbor, 0);
  out.set(vec, cbor.length);
  return out;
}

/** Decode an ENCODE_VECTOR_DIRECT (`0x002A`) request, splitting the CBOR map from the trailing raw f32 vector. */
export function decodeEncodeVectorDirect(bytes: Uint8Array): EncodeVectorDirectRequest {
  const { value, consumed } = fromCborPrefix(bytes);
  const m = closedMap(value, [
    "text",
    "source_context",
    "model_fingerprint",
    "session_id",
    "kind",
    "salience_hint",
    "edges",
    "txn_id",
    "deduplicate",
    "act_as",
  ]);
  const vector = Array.from(leBytesToF32(bytes.subarray(consumed)));
  return {
    text: asStr(field(m, "text")),
    sourceContext: asOpt(m.get("source_context"), decodeSourceContext),
    vector,
    modelFingerprint: asUuidBytes(field(m, "model_fingerprint")),
    sessionId: asU64(field(m, "session_id")),
    kind: asU8(field(m, "kind")),
    salienceHint: asFloat(field(m, "salience_hint")),
    edges: asArray(field(m, "edges")).map(decodeEdge),
    txnId: asOptUuidBytes(field(m, "txn_id")),
    deduplicate: asBool(field(m, "deduplicate")),
    actAs: decodeOptActAs(m),
  };
}

/** ENCODE_RESP (`0x00A0`): the assigned memory id plus write outcome — salience, dedup verdict, auto-edges, LSN, and pending stages. */
export interface EncodeResponse {
  memoryId: bigint;
  wasDeduplicated: boolean;
  salience: number;
  autoEdgesAdded: number;
  lsn: bigint;
  /** 16-byte resolved space id echo (CBOR byte string). */
  spaceId: WireUuid;
  sessionId: bigint;
  kind: MemoryKindWire;
  ingestedAt: bigint;
  edgesOutCount: number;
  embeddingModelFp: Uint8Array;
  pendingStages: StageKind[];
  hasActiveSchema: boolean;
  /** Full synchronous write-analysis trace, present only when the request set
   * `trace = true`; absent (CBOR-omitted) otherwise. */
  trace?: EncodeTrace;
  /** Memories of the space still queued for embedding and extraction when this
   * write was acknowledged. Lag is not an error: a write is refused for lag only
   * once the space stays above its budget past the write's deadline. */
  processingLag: bigint;
}

/** Encode an ENCODE_RESP (`0x00A0`) payload (also the ENCODE_VECTOR_DIRECT reply). */
export function encodeEncodeResponse(p: EncodeResponse): Uint8Array {
  const map = new Map<string, unknown>([
    ["memory_id", p.memoryId],
    ["was_deduplicated", p.wasDeduplicated],
    ["salience", f32(p.salience)],
    ["auto_edges_added", p.autoEdgesAdded],
    ["lsn", p.lsn],
    ["space_id", p.spaceId],
    ["session_id", p.sessionId],
    ["kind", p.kind],
    ["ingested_at", p.ingestedAt],
    ["edges_out_count", p.edgesOutCount],
    ["embedding_model_fp", p.embeddingModelFp],
    ["pending_stages", p.pendingStages.map((s) => s)],
    ["has_active_schema", p.hasActiveSchema],
  ]);
  if (p.trace != null) map.set("trace", encodeEncodeTrace(p.trace));
  map.set("processing_lag", p.processingLag);
  return toCbor(map);
}

/** Decode an ENCODE_RESP (`0x00A0`) payload. */
export function decodeEncodeResponse(bytes: Uint8Array): EncodeResponse {
  const m = asMap(fromCbor(bytes));
  const out: EncodeResponse = {
    memoryId: asU128(field(m, "memory_id")),
    wasDeduplicated: asBool(field(m, "was_deduplicated")),
    salience: asFloat(field(m, "salience")),
    autoEdgesAdded: asU32(field(m, "auto_edges_added")),
    lsn: asU64(field(m, "lsn")),
    spaceId: asUuidBytes(field(m, "space_id")),
    sessionId: asU64(field(m, "session_id")),
    kind: asU8(field(m, "kind")),
    ingestedAt: asU64(field(m, "ingested_at")),
    edgesOutCount: asU32(field(m, "edges_out_count")),
    embeddingModelFp: asUuidBytes(field(m, "embedding_model_fp")),
    pendingStages: asArray(field(m, "pending_stages")).map((v) => asU8(v)),
    hasActiveSchema: asBool(field(m, "has_active_schema")),
    processingLag: m.has("processing_lag") ? asU64(field(m, "processing_lag")) : 0n,
  };
  if (m.has("trace")) out.trace = decodeEncodeTrace(field(m, "trace"));
  return out;
}

// ---------------------------------------------------------------------------
// ENCODE trace.
// ---------------------------------------------------------------------------

/** Terminal status of an `EncodeTrace` phase or index. Integer discriminant. */
export enum EncodeTraceStageStatus {
  Ok = 0,
  Skipped = 1,
  Failed = 2,
  Timeout = 3,
}

/** One phase in an `EncodeTrace` timeline. */
export interface EncodeTraceStage {
  name: string;
  status: EncodeTraceStageStatus;
  latencyUs: bigint;
  detail: string;
  /** The concrete data this stage produced (embedding vector, redb record,
   * analyzed keyword terms, or the extracted graph). Present
   * only when the caller set `trace = true` and the stage produced inspectable
   * output; absent (CBOR-omitted) otherwise. */
  artifact?: EncodeStageArtifact;
}

/** One entity artifact produced by a traced ENCODE. */
export interface EncodeTraceEntity {
  id: Uint8Array;
  /** The entity's readable name, or `null` when no readable spelling is left:
   * a name lives on the mentions that supplied it, sealed under the
   * contributing subject's data key, and every such subject has been erased.
   * The entity still exists and is still addressable by `id`; only the name is
   * unrecoverable. Not an empty name — substituting one erases the
   * distinction. Always present on the wire, as an explicit CBOR null. */
  name: string | null;
  typeQname: string;
}

/** One statement artifact produced by a traced ENCODE. */
export interface EncodeTraceStatement {
  id: Uint8Array;
  /** The subject's readable name, or `null` when every subject who named that
   * entity has been erased and no readable spelling is left. The statement
   * still holds; only the name is unrecoverable. Always present on the wire,
   * as an explicit CBOR null. */
  subjectName: string | null;
  predicate: string;
  /** The object's readable name, or `null` when no readable spelling is left
   * for an entity object. A literal object always carries its text. Always
   * present on the wire, as an explicit CBOR null. */
  objectName: string | null;
  confidence: number;
  /** When the statement's EVENT happened, in unix nanos — the reified Time
   * slot of an Event-kind statement. `null` when the statement has no event
   * time (and then absent from the wire map). */
  eventAtUnixNanos: bigint | null;
}

/** One relation artifact produced by a traced ENCODE. */
export interface EncodeTraceRelation {
  /** The source endpoint's readable name, or `null` when every subject who
   * named that entity has been erased. The edge still holds. Always present on
   * the wire, as an explicit CBOR null. */
  sourceName: string | null;
  predicate: string;
  /** The target endpoint's readable name, or `null` when every subject who
   * named that entity has been erased. The edge still holds. Always present on
   * the wire, as an explicit CBOR null. */
  targetName: string | null;
  polarity: Polarity;
  modality: Modality;
}

/** One index the write landed in, plus its status. */
export interface EncodeTraceIndex {
  name: string;
  status: EncodeTraceStageStatus;
}

/** The dedup verdict carried on an `EncodeTrace`. */
export interface EncodeTraceDedup {
  wasDeduplicated: boolean;
  /** The memory a dedup collapsed into, or `null` when the write was new. */
  matchedMemoryId: bigint | null;
}

/** What a traced ENCODE produced, resolved after the async stages drained. */
export interface EncodeTraceArtifacts {
  entities: EncodeTraceEntity[];
  statements: EncodeTraceStatement[];
  relations: EncodeTraceRelation[];
  indexes: EncodeTraceIndex[];
  dedup: EncodeTraceDedup;
}

/** Full synchronous write-analysis trace for one ENCODE. */
export interface EncodeTrace {
  stages: EncodeTraceStage[];
  artifacts: EncodeTraceArtifacts;
  totalLatencyUs: bigint;
}

function encodeEncodeTrace(t: EncodeTrace): Map<string, unknown> {
  return new Map<string, unknown>([
    [
      "stages",
      t.stages.map((s) => {
        const stage = new Map<string, unknown>([
          ["name", s.name],
          ["status", s.status],
          ["latency_us", s.latencyUs],
          ["detail", s.detail],
        ]);
        if (s.artifact != null) stage.set("artifact", encodeStageArtifact(s.artifact));
        return stage;
      }),
    ],
    ["artifacts", encodeEncodeTraceArtifacts(t.artifacts)],
    ["total_latency_us", t.totalLatencyUs],
  ]);
}

function encodeEncodeTraceArtifacts(a: EncodeTraceArtifacts): Map<string, unknown> {
  return new Map<string, unknown>([
    [
      "entities",
      a.entities.map(
        (e) =>
          new Map<string, unknown>([
            ["id", e.id],
            ["name", e.name],
            ["type_qname", e.typeQname],
          ]),
      ),
    ],
    [
      "statements",
      a.statements.map((s) => {
        const sm = new Map<string, unknown>([
          ["id", s.id],
          ["subject_name", s.subjectName],
          ["predicate", s.predicate],
          ["object_name", s.objectName],
          ["confidence", f32(s.confidence)],
        ]);
        if (s.eventAtUnixNanos != null) sm.set("event_at_unix_nanos", s.eventAtUnixNanos);
        return sm;
      }),
    ],
    [
      "relations",
      a.relations.map(
        (r) =>
          new Map<string, unknown>([
            ["source_name", r.sourceName],
            ["predicate", r.predicate],
            ["target_name", r.targetName],
            ["polarity", r.polarity],
            ["modality", r.modality],
          ]),
      ),
    ],
    [
      "indexes",
      a.indexes.map(
        (i) =>
          new Map<string, unknown>([
            ["name", i.name],
            ["status", i.status],
          ]),
      ),
    ],
    [
      "dedup",
      new Map<string, unknown>([
        ["was_deduplicated", a.dedup.wasDeduplicated],
        ["matched_memory_id", a.dedup.matchedMemoryId],
      ]),
    ],
  ]);
}

function decodeEncodeTrace(value: unknown): EncodeTrace {
  const m = asMap(value);
  return {
    stages: asArray(field(m, "stages")).map((v) => {
      const s = asMap(v);
      const stage: EncodeTraceStage = {
        name: asStr(field(s, "name")),
        status: asWireEnum(field(s, "status"), EncodeTraceStageStatus) as EncodeTraceStageStatus,
        latencyUs: asU64(field(s, "latency_us")),
        detail: asStr(field(s, "detail")),
      };
      if (s.has("artifact")) stage.artifact = decodeStageArtifact(field(s, "artifact"));
      return stage;
    }),
    artifacts: decodeEncodeTraceArtifacts(field(m, "artifacts")),
    totalLatencyUs: asU64(field(m, "total_latency_us")),
  };
}

function decodeEncodeTraceArtifacts(value: unknown): EncodeTraceArtifacts {
  const m = asMap(value);
  return {
    entities: asArray(field(m, "entities")).map((v) => {
      const e = asMap(v);
      return {
        id: asUuidBytes(field(e, "id")),
        name: asOpt(field(e, "name"), asStr),
        typeQname: asStr(field(e, "type_qname")),
      };
    }),
    statements: asArray(field(m, "statements")).map((v) => {
      const s = asMap(v);
      return {
        id: asUuidBytes(field(s, "id")),
        subjectName: asOpt(field(s, "subject_name"), asStr),
        predicate: asStr(field(s, "predicate")),
        objectName: asOpt(field(s, "object_name"), asStr),
        confidence: asFloat(field(s, "confidence")),
        eventAtUnixNanos: s.has("event_at_unix_nanos")
          ? asU64(field(s, "event_at_unix_nanos"))
          : null,
      };
    }),
    relations: asArray(field(m, "relations")).map((v) => {
      const r = asMap(v);
      return {
        sourceName: asOpt(field(r, "source_name"), asStr),
        predicate: asStr(field(r, "predicate")),
        targetName: asOpt(field(r, "target_name"), asStr),
        ...decodeRelationQualifiers(r),
      };
    }),
    indexes: asArray(field(m, "indexes")).map((v) => {
      const i = asMap(v);
      return {
        name: asStr(field(i, "name")),
        status: asU8(field(i, "status")),
      };
    }),
    dedup: (() => {
      const d = asMap(field(m, "dedup"));
      return {
        wasDeduplicated: asBool(field(d, "was_deduplicated")),
        matchedMemoryId: asOpt(field(d, "matched_memory_id"), asU128),
      };
    })(),
  };
}

// ---------------------------------------------------------------------------
// ENCODE stage artifacts (shared: live ENCODE trace + stored MEMORY_INSPECT).
//
// Every field of `EncodeStageArtifact` is optional and OMITTED from the CBOR
// map when empty/absent — mirroring the server's `skip_serializing_if`. Field
// order is fixed: vector, record, keyword_fields, graph.
// ---------------------------------------------------------------------------

/** The redb metadata row a `persist` stage committed — the durable record fields. */
export interface EncodeStageRecord {
  memoryId: bigint;
  /** Memory-kind discriminant (as stored). */
  kind: number;
  /** Salience the write assigned. */
  salience: number;
  ingestedAt: bigint;
  createdAt: CreatedAt | null;
  /** Stored embedding dimension. */
  vectorDim: number;
  /** Byte length of the stored memory text. */
  textLen: number;
  /** WAL log-sequence number the write landed at. */
  lsn: bigint;
}

function encodeStageRecord(r: EncodeStageRecord): Map<string, unknown> {
  return new Map<string, unknown>([
    ["memory_id", r.memoryId],
    ["kind", r.kind],
    ["salience", f32(r.salience)],
    ["ingested_at", r.ingestedAt],
    ...optionalField("created_at", r.createdAt, encodeCreatedAt),
    ["vector_dim", r.vectorDim],
    ["text_len", r.textLen],
    ["lsn", r.lsn],
  ]);
}

function decodeStageRecord(value: unknown): EncodeStageRecord {
  const m = asMap(value);
  return {
    memoryId: asU128(field(m, "memory_id")),
    kind: asU8(field(m, "kind")),
    salience: asFloat(field(m, "salience")),
    ingestedAt: asU64(field(m, "ingested_at")),
    createdAt: asOpt(m.get("created_at"), decodeCreatedAt),
    vectorDim: asU32(field(m, "vector_dim")),
    textLen: asU32(field(m, "text_len")),
    lsn: asU64(field(m, "lsn")),
  };
}

/** One text-index field and the analyzed terms the write produced for it. */
export interface EncodeStageKeywordField {
  /** Index field name — e.g. `memory_text`, `statement_text`. */
  field: string;
  /** The analyzed tokens (post-tokenizer) the field will match on. */
  terms: string[];
}

function encodeStageKeywordField(k: EncodeStageKeywordField): Map<string, unknown> {
  return new Map<string, unknown>([
    ["field", k.field],
    ["terms", k.terms],
  ]);
}

function decodeStageKeywordField(value: unknown): EncodeStageKeywordField {
  const m = asMap(value);
  return {
    field: asStr(field(m, "field")),
    terms: asArray(field(m, "terms")).map(asStr),
  };
}

/** A node in the knowledge graph an ENCODE produced — an entity, the memory
 * itself, or a literal object value. */
export interface EncodeGraphNode {
  /** Stable node id: entity id, memory id, or a synthetic literal-value id. */
  id: Uint8Array;
  /** Display name / value, or `null` when every subject who named this node
   * has been erased and no readable spelling is left. The node is still
   * addressable by `id` and still carries its edges. Always present on the
   * wire, as an explicit CBOR null. */
  name: string | null;
  /** `"entity"`, `"memory"`, or `"literal"`. */
  kind: string;
  /** For entity nodes, the `"namespace:typename"` (empty otherwise). */
  typeQname: string;
}

function encodeStageGraphNode(n: EncodeGraphNode): Map<string, unknown> {
  return new Map<string, unknown>([
    ["id", n.id],
    ["name", n.name],
    ["kind", n.kind],
    ["type_qname", n.typeQname],
  ]);
}

function decodeStageGraphNode(value: unknown): EncodeGraphNode {
  const m = asMap(value);
  return {
    id: asUuidBytes(field(m, "id")),
    name: asOpt(field(m, "name"), asStr),
    kind: asStr(field(m, "kind")),
    typeQname: asStr(field(m, "type_qname")),
  };
}

/** A directed edge in the knowledge graph an ENCODE produced. */
export interface EncodeGraphEdge {
  /** Source node id (subject). */
  source: Uint8Array;
  /** Target node id (object / relation target). */
  target: Uint8Array;
  /** Predicate qname. */
  predicate: string;
  /** `"statement"` or `"relation"`. */
  kind: string;
  /** Extraction confidence, when applicable. */
  confidence: number;
  /** When the EVENT this edge records happened, in unix nanos, denormalised
   * from the backing statement. `null` for an undated statement and for
   * every non-statement edge kind (and then absent from the wire map). */
  eventAtUnixNanos: bigint | null;
  polarity?: Polarity | null;
  modality?: Modality | null;
}

function encodeStageGraphEdge(e: EncodeGraphEdge): Map<string, unknown> {
  const m = new Map<string, unknown>([
    ["source", e.source],
    ["target", e.target],
    ["predicate", e.predicate],
    ["kind", e.kind],
    ["confidence", f32(e.confidence)],
  ]);
  if (e.eventAtUnixNanos != null) m.set("event_at_unix_nanos", e.eventAtUnixNanos);
  encodeGraphQualifiers(m, e.kind === "relation", e);
  return m;
}

function decodeStageGraphEdge(value: unknown): EncodeGraphEdge {
  const m = asMap(value);
  const kind = asStr(field(m, "kind"));
  return {
    source: asUuidBytes(field(m, "source")),
    target: asUuidBytes(field(m, "target")),
    predicate: asStr(field(m, "predicate")),
    kind,
    confidence: asFloat(field(m, "confidence")),
    eventAtUnixNanos: m.has("event_at_unix_nanos") ? asU64(field(m, "event_at_unix_nanos")) : null,
    ...decodeGraphQualifiers(m, kind === "relation"),
  };
}

/** The knowledge graph an ENCODE produced — nodes and the directed edges
 * (statements, relations) between them. */
export interface EncodeStageGraph {
  nodes: EncodeGraphNode[];
  edges: EncodeGraphEdge[];
}

function encodeStageGraph(g: EncodeStageGraph): Map<string, unknown> {
  return new Map<string, unknown>([
    ["nodes", g.nodes.map(encodeStageGraphNode)],
    ["edges", g.edges.map(encodeStageGraphEdge)],
  ]);
}

function decodeStageGraph(value: unknown): EncodeStageGraph {
  const m = asMap(value);
  return {
    nodes: asArray(field(m, "nodes")).map(decodeStageGraphNode),
    edges: asArray(field(m, "edges")).map(decodeStageGraphEdge),
  };
}

/**
 * The concrete output one ENCODE stage produced behind the scenes. A per-stage
 * output bag: every field is optional and each stage populates only the subset
 * it generated (`embed` → `vector`, `persist` → `record`, a text-index stage →
 * `keywordFields`, the extractor → `graph`). Empty/absent fields are omitted
 * from the wire map. Reused as the
 * MEMORY_INSPECT bundle shape so the live trace and the stored view are one type.
 */
export interface EncodeStageArtifact {
  /** The embedding vector the `embed` stage produced (full width). Rides the
   * CBOR map as a shortest-float array; empty when the stage produced none. */
  vector: number[];
  /** The metadata row the `persist` stage committed to redb; `null` when absent. */
  record: EncodeStageRecord | null;
  /** The analyzed keyword terms a text-index stage derived, per index field. */
  keywordFields: EncodeStageKeywordField[];
  /** The knowledge-graph fragment this stage produced; `null` when absent. */
  graph: EncodeStageGraph | null;
  receipt?: DerivationReceiptView | null;
}

function encodeStageArtifact(a: EncodeStageArtifact): Map<string, unknown> {
  const map = new Map<string, unknown>();
  if (a.vector.length > 0) map.set("vector", a.vector.map(f32));
  if (a.record !== null) map.set("record", encodeStageRecord(a.record));
  if (a.keywordFields.length > 0) {
    map.set("keyword_fields", a.keywordFields.map(encodeStageKeywordField));
  }
  if (a.graph !== null) map.set("graph", encodeStageGraph(a.graph));
  setOptional(map, "receipt", a.receipt, encodeDerivationReceipt);
  return map;
}

function decodeStageArtifact(value: unknown): EncodeStageArtifact {
  const m = asMap(value);
  return {
    vector: m.has("vector") ? asArray(field(m, "vector")).map(asFloat) : [],
    record: m.has("record") ? decodeStageRecord(field(m, "record")) : null,
    keywordFields: m.has("keyword_fields")
      ? asArray(field(m, "keyword_fields")).map(decodeStageKeywordField)
      : [],
    graph: m.has("graph") ? decodeStageGraph(field(m, "graph")) : null,
    receipt: asOpt(m.get("receipt"), decodeDerivationReceipt),
  };
}

// ---------------------------------------------------------------------------
// MEMORY_INSPECT.
// ---------------------------------------------------------------------------

/** The exact 32-byte identity of the schema generation that defines a row. */
export type SchemaGenerationId = Uint8Array;

function checkedSchemaGenerationId(value: Uint8Array): SchemaGenerationId {
  if (value.length !== 32) throw new CborError("schema_generation_id must be 32 bytes");
  return value;
}

function asSchemaGenerationId(value: unknown): SchemaGenerationId {
  return checkedSchemaGenerationId(asBytes(value));
}

/** The identity of an assertion within a published derivation generation. */
export interface AssertionId {
  memoryId: bigint;
  generation: bigint;
  ordinal: number;
}

/** A half-open UTF-8 byte range in the source utterance. */
export interface Span {
  start: number;
  end: number;
}

export type TimePoint = { kind: "civil"; dt: CivilDateTime } | { kind: "instant"; nanos: bigint };

const anchorRelations = ["before", "after", "during", "starts", "ends", "until"] as const;
export type AnchorRelation = (typeof anchorRelations)[number];

export type AssertionTimeOffset = { kind: "exact" | "at_most"; value: string };

export interface AssertionTimeAnchorView {
  target: AssertionId;
  relation: AnchorRelation;
  offset: AssertionTimeOffset | null;
}

export interface AssertionTime {
  text: string | null;
  span: Span | null;
  value: string | null;
  precision: TimePrecision;
  zone: TimeZone;
  approximate: boolean;
  anchor: AssertionTimeAnchorView | null;
  explanation?: AssertionTimeExplanation;
  /** How the time repeats, as a canonical RFC 5545 recurrence rule
   * (`FREQ=MONTHLY;BYDAY=1MO`). A repeating time names no single calendar
   * date: its value is absent, a time of day, a month or year, or the period
   * the rule holds over. Absent for a time that does not repeat. */
  rule?: string;
}

export interface AssertionTimeExplanation {
  precision: string;
  anchor: string | null;
  /** The clock relative expressions resolved against: the source said-at, or
   * Brain's ingestion time when the source states none. `null` when the cited
   * segments state different said-at times. */
  reference: ReferenceBasis | null;
}

const referenceBases = ["said_at", "ingested_at"] as const;
export type ReferenceBasis = (typeof referenceBases)[number];

const propertyValues = ["one", "many"] as const;
/** `one`: a later value replaces an earlier one. `many`: values accumulate. */
export type PropertyValues = (typeof propertyValues)[number];

/** The stated property: its normalized name and how its values combine. */
export interface AssertionProperty {
  name: string;
  values: PropertyValues;
}

const unboundedTimeKinds = ["open", "unknown", "unresolved"] as const;
export type AssertionTimeBound =
  | { kind: (typeof unboundedTimeKinds)[number] }
  | { kind: "known" | "uncertain"; point: TimePoint };

export interface PromotedTime {
  start: AssertionTimeBound;
  end: AssertionTimeBound;
  precision: TimePrecision;
  approximate: boolean;
  span: Span | null;
  anchor: AssertionTimeAnchorView | null;
  text?: string | null;
}

/** Identity and time of the assertion that promoted a recall hit or exchange member. */
export interface PromotedAssertion {
  assertionId: AssertionId;
  time: PromotedTime | null;
}

function encodeSpan(span: Span): Map<string, unknown> {
  return new Map([
    ["start", span.start],
    ["end", span.end],
  ]);
}

function decodeSpan(value: unknown): Span {
  const m = closedMap(value, ["start", "end"]);
  const start = asU32(field(m, "start"));
  const end = asU32(field(m, "end"));
  if (start >= end) throw new CborError("expected a nonempty span");
  return { start, end };
}

function encodeAssertionId(id: AssertionId): Map<string, unknown> {
  return new Map<string, unknown>([
    ["memory_id", id.memoryId],
    ["generation", id.generation],
    ["ordinal", id.ordinal],
  ]);
}

function decodeAssertionId(value: unknown): AssertionId {
  const m = closedMap(value, ["memory_id", "generation", "ordinal"]);
  const memoryId = asU128(field(m, "memory_id"));
  const generation = asU64(field(m, "generation"));
  if (generation === 0n || memoryId === 0n || (memoryId & 0xffffn) !== 0n) {
    throw new CborError("invalid scoped assertion ID");
  }
  return { memoryId, generation, ordinal: asU32(field(m, "ordinal")) };
}

function encodeAssertionTimeAnchorView(value: AssertionTimeAnchorView): Map<string, unknown> {
  return new Map<string, unknown>([
    ["target", encodeAssertionId(value.target)],
    ["relation", value.relation],
    ["offset", encodeNullable(value.offset, (offset) => tagged(offset.kind, offset.value))],
  ]);
}

function decodeAssertionTimeAnchorView(value: unknown): AssertionTimeAnchorView {
  const m = closedMap(value, ["target", "relation", "offset"]);
  return {
    target: decodeAssertionId(field(m, "target")),
    relation: asTextEnum(field(m, "relation"), anchorRelations),
    offset: asOpt(m.get("offset"), (entry) => {
      const [kind, raw] = asTagged(entry);
      return { kind: asTextEnum(kind, ["exact", "at_most"]), value: asStr(raw) };
    }),
  };
}

function encodeAssertionTime(value: AssertionTime): Map<string, unknown> {
  return new Map<string, unknown>([
    ["text", value.text],
    ["span", encodeNullable(value.span, encodeSpan)],
    ["value", value.value],
    ["precision", value.precision],
    ["zone", encodeTimeZone(value.zone)],
    ["approximate", value.approximate],
    ["anchor", encodeNullable(value.anchor, encodeAssertionTimeAnchorView)],
    ...optionalField(
      "explanation",
      value.explanation,
      (entry) =>
        new Map<string, unknown>([
          ["precision", entry.precision],
          ["anchor", entry.anchor],
          ["reference", entry.reference],
        ]),
    ),
    ...optionalField("rule", value.rule, (rule) => rule),
  ]);
}

function decodeAssertionTime(value: unknown): AssertionTime {
  const m = closedMap(value, [
    "text",
    "span",
    "value",
    "precision",
    "zone",
    "approximate",
    "anchor",
    "explanation",
    "rule",
  ]);
  const explanation = asOpt(m.get("explanation"), (explained) => {
    const entry = closedMap(explained, ["precision", "anchor", "reference"]);
    return {
      precision: asStr(field(entry, "precision")),
      anchor: asOpt(entry.get("anchor"), asStr),
      reference: asOpt(entry.get("reference"), (raw) => asTextEnum(raw, referenceBases)),
    };
  });
  const rule = asOpt(m.get("rule"), asStr);
  return {
    text: asOpt(m.get("text"), asStr),
    span: asOpt(m.get("span"), decodeSpan),
    value: asOpt(m.get("value"), asStr),
    precision: asTextEnum(field(m, "precision"), timePrecisions),
    zone: decodeTimeZone(field(m, "zone")),
    approximate: asBool(field(m, "approximate")),
    anchor: asOpt(m.get("anchor"), decodeAssertionTimeAnchorView),
    ...(explanation === null ? {} : { explanation }),
    ...(rule === null ? {} : { rule }),
  };
}

function encodeAssertionTimeBound(value: AssertionTimeBound): string | Map<string, unknown> {
  return "point" in value ? tagged(value.kind, encodeTimePoint(value.point)) : value.kind;
}

function decodeAssertionTimeBound(value: unknown): AssertionTimeBound {
  if (typeof value === "string") return { kind: asTextEnum(value, unboundedTimeKinds) };
  const [kind, point] = asTagged(value);
  return { kind: asTextEnum(kind, ["known", "uncertain"]), point: decodeTimePoint(point) };
}

function encodePromotedTime(value: PromotedTime): Map<string, unknown> {
  return new Map<string, unknown>([
    ["start", encodeAssertionTimeBound(value.start)],
    ["end", encodeAssertionTimeBound(value.end)],
    ["precision", value.precision],
    ["approximate", value.approximate],
    ["span", encodeNullable(value.span, encodeSpan)],
    ["anchor", encodeNullable(value.anchor, encodeAssertionTimeAnchorView)],
    ...optionalField("text", value.text, (text) => text),
  ]);
}

function decodePromotedTime(value: unknown): PromotedTime {
  const m = closedMap(value, [
    "start",
    "end",
    "precision",
    "approximate",
    "span",
    "anchor",
    "text",
  ]);
  return {
    start: decodeAssertionTimeBound(field(m, "start")),
    end: decodeAssertionTimeBound(field(m, "end")),
    precision: asTextEnum(field(m, "precision"), timePrecisions),
    approximate: asBool(field(m, "approximate")),
    span: asOpt(m.get("span"), decodeSpan),
    anchor: asOpt(m.get("anchor"), decodeAssertionTimeAnchorView),
    text: asOpt(m.get("text"), asStr),
  };
}

function encodePromotedAssertion(value: PromotedAssertion): Map<string, unknown> {
  return new Map<string, unknown>([
    ["assertion_id", encodeAssertionId(value.assertionId)],
    ["time", encodeNullable(value.time, encodePromotedTime)],
  ]);
}

function decodePromotedAssertion(value: unknown): PromotedAssertion {
  const m = closedMap(value, ["assertion_id", "time"]);
  return {
    assertionId: decodeAssertionId(field(m, "assertion_id")),
    time: asOpt(m.get("time"), decodePromotedTime),
  };
}

const polarities = ["affirmed", "denied"] as const;
const modalities = [
  "actual",
  "habitual",
  "planned",
  "scheduled",
  "hypothetical",
  "asked",
  "permitted",
  "desired",
  "possible",
  "expected",
  "required",
  "counterfactual",
  "recommended",
] as const;
export type Polarity = (typeof polarities)[number];
export type Modality = (typeof modalities)[number];

function decodeRelationQualifiers(m: Map<string, unknown>): {
  polarity: Polarity;
  modality: Modality;
} {
  return {
    polarity: asTextEnum(field(m, "polarity"), polarities),
    modality: asTextEnum(field(m, "modality"), modalities),
  };
}

function encodeGraphQualifiers(
  m: Map<string, unknown>,
  relation: boolean,
  edge: { polarity?: Polarity | null; modality?: Modality | null },
): void {
  if (relation) {
    m.set("polarity", asTextEnum(edge.polarity, polarities));
    m.set("modality", asTextEnum(edge.modality, modalities));
  } else if (edge.polarity != null || edge.modality != null) {
    throw new CborError("only relation edges carry polarity and modality");
  }
}

function decodeGraphQualifiers(m: Map<string, unknown>, relation: boolean) {
  if (relation) return decodeRelationQualifiers(m);
  if (m.has("polarity") || m.has("modality")) {
    throw new CborError("only relation edges carry polarity and modality");
  }
  return {};
}

const assertionKinds = ["event", "state"] as const;
const assertionPolarities = ["positive", "negative"] as const;
const assertionModalities = [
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
] as const;
const recurrences = ["single", "recurring"] as const;
const structuralSlots = [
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

export type AssertionKind = (typeof assertionKinds)[number];
export type AssertionPolarity = (typeof assertionPolarities)[number];
export type AssertionModality = (typeof assertionModalities)[number];
export type Recurrence = (typeof recurrences)[number];
export type StructuralSlot = (typeof structuralSlots)[number];

export interface AssertionPredicate {
  baseForm: string;
  definition: string;
  text: string | null;
  span: Span | null;
  lang: string;
  resolution: { kind: "declared"; id: number } | { kind: "open" };
  /** Whether the relation holds the same with its participants swapped. */
  symmetric: boolean;
}

const implicitCitations = ["creator", "primary_audience", "inferred"] as const;
export type AssertionCitation =
  | { kind: "span"; span: Span }
  | { kind: (typeof implicitCitations)[number] };

export type AssertionQuestion = { kind: "whether" } | { kind: "which"; slot: StructuralSlot };

export type AssertionValue =
  | { kind: "entity"; id: Uint8Array; text: string | null }
  | { kind: "literal"; text: string }
  | { kind: "quantity"; quantity: AssertionQuantity }
  | { kind: "time"; time: AssertionTime }
  | { kind: "assertion"; assertionId: AssertionId };

export interface QuantityUnit {
  text: string;
  code: string | null;
}

export interface QuantityRef {
  assertion: AssertionId;
  ordinal: number;
}

export interface QuantitySpans {
  value: Span | null;
  unit: Span | null;
  of: Span | null;
}

type QuantityValue =
  | { kind: "value"; value: string }
  | { kind: "range"; low: string; high: string };
type QuantityOf = { kind: "entity"; id: Uint8Array } | { kind: "role"; role: string };

const quantityBounds = ["exact", "approximate", "at_least", "at_most"] as const;
export type QuantityBound = (typeof quantityBounds)[number];

export interface AssertionQuantity {
  value: QuantityValue;
  unit: QuantityUnit;
  property: string;
  of: QuantityOf | null;
  /** How the stated amount bounds the value: exactly, roughly, or as a floor
   * or ceiling ("at least 3", "up to 5"). */
  bound: QuantityBound;
  subsetOf: QuantityRef | null;
  inferred: boolean;
  derived: boolean;
  spans: QuantitySpans;
}

const referenceLabels = [
  "speaker",
  "addressee",
  "reader",
  "speaker_group",
  "narrator",
  "named",
  "pro_form",
  "described",
] as const;
const declaredAgents = [
  "creator",
  "segment_creator",
  "audience",
  "audience_group",
  "organization",
  "source",
] as const;
const identityRules = ["short_form"] as const;

/** How the composer labelled a filler's words. */
export type ReferenceLabelView = (typeof referenceLabels)[number];
/** The agent a source context declares deictic words denote. */
export type DeclaredAgentView = (typeof declaredAgents)[number];
/** The identity rule that bound a filler's words to an entity. */
export type IdentityRuleView = (typeof identityRules)[number];

/** How a filler's referent was decided: declared by the source context,
 * named by the composer, bound by an identity rule, or `generic` (no
 * individual is meant; the filler is the cited words, a kind or generic
 * mention). */
export type ReferenceResolutionView =
  | { basis: "declared"; agent: DeclaredAgentView }
  | { basis: "composer" }
  | { basis: "identity"; rule: IdentityRuleView }
  | { basis: "generic" };

/** A filler's reference record: the cited words, their label, and how their
 * referent was decided. */
export interface RoleReferenceView {
  /** The cited words; null for an implied subject that cites none. */
  span: Span | null;
  label: ReferenceLabelView;
  resolution: ReferenceResolutionView;
}

export interface AssertionFiller {
  slot: StructuralSlot;
  value: AssertionValue;
  citation: AssertionCitation;
  schemaRole: string | null;
  /** The composer's label for the filler's words and how their referent was
   * decided; null when the composer labels no words for it. */
  reference: RoleReferenceView | null;
  label?: string | null;
  question?: AssertionQuestion | null;
  purpose?: boolean | null;
}

const sourceAgents = ["creator", "audience", "source", "segment_creator"] as const;
const attributionBases = [
  "stated",
  "observed",
  "reported",
  "recorded",
  "inferred",
  "shared",
] as const;
type AttributionBasis = (typeof attributionBases)[number];

export interface AssertionAttribution {
  agent:
    | { kind: "entity"; id: Uint8Array }
    | { kind: "literal"; text: string }
    | { kind: (typeof sourceAgents)[number] };
  basis: AttributionBasis;
  span: Span | null;
}

const assertionLinkKinds = [
  "corrects",
  "exception_to",
  "instead_of",
  "part_of",
  "supports",
] as const;
type AssertionLinkKind = (typeof assertionLinkKinds)[number];

export interface AssertionLink {
  kind: AssertionLinkKind;
  target: AssertionId;
}

export type AssertionFallback =
  | { kind: "declared" | "open" }
  | { kind: "unstructured"; createdAt: CreatedAt | null };

export interface AssertionInspectRow {
  assertionId: AssertionId;
  schemaGenerationId: SchemaGenerationId;
  text: string;
  span: Span;
  kind: AssertionKind;
  predicate: AssertionPredicate | null;
  roles: AssertionFiller[];
  circumstances: AssertionFiller[];
  polarity: AssertionPolarity;
  modality: AssertionModality;
  recurrence: Recurrence;
  /** The property of the subject whose value the object states; absent when
   * the assertion states none. */
  property?: AssertionProperty;
  attribution: AssertionAttribution[];
  links: AssertionLink[];
  nested: boolean;
  fallback: AssertionFallback;
}

export interface AssertionInspectView {
  assertions: InspectPage<AssertionInspectRow>;
  receipt?: InspectReceiptView | null;
}

function encodeAssertionPredicate(value: AssertionPredicate): Map<string, unknown> {
  return new Map<string, unknown>([
    ["base_form", value.baseForm],
    ["definition", value.definition],
    ["text", value.text],
    ["span", encodeNullable(value.span, encodeSpan)],
    ["lang", value.lang],
    [
      "resolution",
      value.resolution.kind === "open" ? "open" : tagged("declared", value.resolution.id),
    ],
    ["symmetric", value.symmetric],
  ]);
}

function decodeAssertionPredicate(value: unknown): AssertionPredicate {
  const m = closedMap(value, [
    "base_form",
    "definition",
    "text",
    "span",
    "lang",
    "resolution",
    "symmetric",
  ]);
  const raw = field(m, "resolution");
  let resolution: AssertionPredicate["resolution"] = { kind: "open" };
  if (raw !== "open") {
    const [kind, id] = asTagged(raw);
    if (kind !== "declared") throw new CborError("unknown predicate resolution variant");
    resolution = { kind, id: asU32(id) };
  }
  return {
    baseForm: asStr(field(m, "base_form")),
    definition: asStr(field(m, "definition")),
    text: asOpt(m.get("text"), asStr),
    span: asOpt(m.get("span"), decodeSpan),
    lang: asStr(field(m, "lang")),
    resolution,
    symmetric: asBool(field(m, "symmetric")),
  };
}

function encodeAssertionValue(value: AssertionValue): Map<string, unknown> {
  switch (value.kind) {
    case "entity":
      return tagged(
        value.kind,
        new Map<string, unknown>([
          ["id", value.id],
          ["text", value.text],
        ]),
      );
    case "literal":
      return tagged(value.kind, value.text);
    case "quantity":
      return tagged(value.kind, encodeAssertionQuantity(value.quantity));
    case "time":
      return tagged(value.kind, encodeAssertionTime(value.time));
    case "assertion":
      return tagged(value.kind, encodeAssertionId(value.assertionId));
  }
}

function decodeAssertionValue(value: unknown): AssertionValue {
  const [kind, raw] = asTagged(value);
  switch (kind) {
    case "entity": {
      const m = closedMap(raw, ["id", "text"]);
      return { kind, id: asUuidBytes(field(m, "id")), text: asOpt(m.get("text"), asStr) };
    }
    case "literal":
      return { kind, text: asStr(raw) };
    case "quantity":
      return { kind, quantity: decodeAssertionQuantity(raw) };
    case "time":
      return { kind, time: decodeAssertionTime(raw) };
    case "assertion":
      return { kind, assertionId: decodeAssertionId(raw) };
    default:
      throw new CborError("unknown assertion value variant");
  }
}

function encodeAssertionQuantity(value: AssertionQuantity): Map<string, unknown> {
  const amount = value.value;
  return new Map<string, unknown>([
    [
      "value",
      amount.kind === "value"
        ? tagged(amount.kind, amount.value)
        : tagged(
            amount.kind,
            new Map([
              ["low", amount.low],
              ["high", amount.high],
            ]),
          ),
    ],
    [
      "unit",
      new Map([
        ["text", value.unit.text],
        ["code", value.unit.code],
      ]),
    ],
    ["property", value.property],
    [
      "of",
      encodeNullable(value.of, (of) => tagged(of.kind, of.kind === "entity" ? of.id : of.role)),
    ],
    ["bound", value.bound],
    [
      "subset_of",
      encodeNullable(
        value.subsetOf,
        (ref) =>
          new Map<string, unknown>([
            ["assertion", encodeAssertionId(ref.assertion)],
            ["ordinal", ref.ordinal],
          ]),
      ),
    ],
    ["inferred", value.inferred],
    ["derived", value.derived],
    [
      "spans",
      new Map([
        ["value", encodeNullable(value.spans.value, encodeSpan)],
        ["unit", encodeNullable(value.spans.unit, encodeSpan)],
        ["of", encodeNullable(value.spans.of, encodeSpan)],
      ]),
    ],
  ]);
}

function decodeQuantityAmount(value: unknown): AssertionQuantity["value"] {
  const [kind, raw] = asTagged(value);
  switch (kind) {
    case "value":
      return { kind, value: asStr(raw) };
    case "range": {
      const range = closedMap(raw, ["low", "high"]);
      return { kind, low: asStr(field(range, "low")), high: asStr(field(range, "high")) };
    }
    default:
      throw new CborError("unknown quantity amount variant");
  }
}

function decodeAssertionQuantity(value: unknown): AssertionQuantity {
  const m = closedMap(value, [
    "value",
    "unit",
    "property",
    "of",
    "bound",
    "subset_of",
    "inferred",
    "derived",
    "spans",
  ]);
  const unit = closedMap(field(m, "unit"), ["text", "code"]);
  const spans = closedMap(field(m, "spans"), ["value", "unit", "of"]);
  return {
    value: decodeQuantityAmount(field(m, "value")),
    unit: { text: asStr(field(unit, "text")), code: asOpt(unit.get("code"), asStr) },
    property: asStr(field(m, "property")),
    of: asOpt(m.get("of"), (entry) => {
      const [kind, raw] = asTagged(entry);
      if (kind === "entity") return { kind, id: asUuidBytes(raw) };
      if (kind === "role") return { kind, role: asStr(raw) };
      throw new CborError("unknown quantity target variant");
    }),
    bound: asTextEnum(field(m, "bound"), quantityBounds),
    subsetOf: asOpt(m.get("subset_of"), (entry) => {
      const ref = closedMap(entry, ["assertion", "ordinal"]);
      return {
        assertion: decodeAssertionId(field(ref, "assertion")),
        ordinal: asU16(field(ref, "ordinal")),
      };
    }),
    inferred: asBool(field(m, "inferred")),
    derived: asBool(field(m, "derived")),
    spans: {
      value: asOpt(spans.get("value"), decodeSpan),
      unit: asOpt(spans.get("unit"), decodeSpan),
      of: asOpt(spans.get("of"), decodeSpan),
    },
  };
}

function encodeAssertionFiller(value: AssertionFiller): Map<string, unknown> {
  return new Map<string, unknown>([
    ["slot", value.slot],
    ["value", encodeAssertionValue(value.value)],
    [
      "citation",
      value.citation.kind === "span"
        ? tagged("span", encodeSpan(value.citation.span))
        : value.citation.kind,
    ],
    ["schema_role", value.schemaRole],
    ["reference", encodeNullable(value.reference, encodeRoleReference)],
    ...optionalField("label", value.label, (label) => label),
    ...optionalField("question", value.question, (question) =>
      question.kind === "whether" ? "whether" : tagged("which", question.slot),
    ),
    ...optionalField("purpose", value.purpose, (purpose) => purpose),
  ]);
}

function encodeReferenceResolution(value: ReferenceResolutionView): Map<string, unknown> {
  switch (value.basis) {
    case "declared":
      return new Map<string, unknown>([
        ["basis", value.basis],
        ["agent", value.agent],
      ]);
    case "identity":
      return new Map<string, unknown>([
        ["basis", value.basis],
        ["rule", value.rule],
      ]);
    default:
      return new Map<string, unknown>([["basis", value.basis]]);
  }
}

function decodeReferenceResolution(value: unknown): ReferenceResolutionView {
  const basis = asStr(field(asMap(value), "basis"));
  switch (basis) {
    case "declared": {
      const m = closedMap(value, ["basis", "agent"]);
      return { basis, agent: asTextEnum(field(m, "agent"), declaredAgents) };
    }
    case "identity": {
      const m = closedMap(value, ["basis", "rule"]);
      return { basis, rule: asTextEnum(field(m, "rule"), identityRules) };
    }
    case "composer":
    case "generic":
      closedMap(value, ["basis"]);
      return { basis };
    default:
      throw new CborError("unknown reference resolution basis");
  }
}

function encodeRoleReference(value: RoleReferenceView): Map<string, unknown> {
  return new Map<string, unknown>([
    ["span", encodeNullable(value.span, encodeSpan)],
    ["label", value.label],
    ["resolution", encodeReferenceResolution(value.resolution)],
  ]);
}

function decodeRoleReference(value: unknown): RoleReferenceView {
  const m = closedMap(value, ["span", "label", "resolution"]);
  return {
    span: asOpt(field(m, "span"), decodeSpan),
    label: asTextEnum(field(m, "label"), referenceLabels),
    resolution: decodeReferenceResolution(field(m, "resolution")),
  };
}

function decodeAssertionCitation(value: unknown): AssertionCitation {
  if (typeof value === "string") return { kind: asTextEnum(value, implicitCitations) };
  const [kind, raw] = asTagged(value);
  if (kind !== "span") throw new CborError("unknown assertion citation variant");
  return { kind, span: decodeSpan(raw) };
}

function decodeAssertionQuestion(value: unknown): AssertionQuestion {
  if (value === "whether") return { kind: value };
  const [kind, raw] = asTagged(value);
  if (kind !== "which") throw new CborError("unknown assertion question variant");
  return { kind, slot: asTextEnum(raw, structuralSlots) };
}

function decodeAssertionFiller(value: unknown): AssertionFiller {
  const m = closedMap(value, [
    "slot",
    "value",
    "citation",
    "schema_role",
    "reference",
    "label",
    "question",
    "purpose",
  ]);
  return {
    slot: asTextEnum(field(m, "slot"), structuralSlots),
    value: decodeAssertionValue(field(m, "value")),
    citation: decodeAssertionCitation(field(m, "citation")),
    schemaRole: asOpt(m.get("schema_role"), asStr),
    reference: asOpt(m.get("reference"), decodeRoleReference),
    label: asOpt(m.get("label"), asStr),
    question: asOpt(m.get("question"), decodeAssertionQuestion),
    purpose: asOpt(m.get("purpose"), asBool),
  };
}

function encodeAssertionAttribution(value: AssertionAttribution): Map<string, unknown> {
  const agent = value.agent;
  return new Map<string, unknown>([
    [
      "agent",
      agent.kind === "entity"
        ? tagged(agent.kind, agent.id)
        : agent.kind === "literal"
          ? tagged(agent.kind, agent.text)
          : agent.kind,
    ],
    ["basis", value.basis],
    ["span", encodeNullable(value.span, encodeSpan)],
  ]);
}

function decodeAttributionAgent(value: unknown): AssertionAttribution["agent"] {
  if (typeof value === "string") return { kind: asTextEnum(value, sourceAgents) };
  const [kind, raw] = asTagged(value);
  if (kind === "entity") return { kind, id: asUuidBytes(raw) };
  if (kind === "literal") return { kind, text: asStr(raw) };
  throw new CborError("unknown attribution agent variant");
}

function decodeAssertionAttribution(value: unknown): AssertionAttribution {
  const m = closedMap(value, ["agent", "basis", "span"]);
  return {
    agent: decodeAttributionAgent(field(m, "agent")),
    basis: asTextEnum(field(m, "basis"), attributionBases),
    span: asOpt(m.get("span"), decodeSpan),
  };
}

function encodeAssertionLink(link: AssertionLink): Map<string, unknown> {
  return new Map<string, unknown>([
    ["kind", link.kind],
    ["target", encodeAssertionId(link.target)],
  ]);
}

function decodeAssertionLink(value: unknown): AssertionLink {
  const m = closedMap(value, ["kind", "target"]);
  return {
    kind: asTextEnum(field(m, "kind"), assertionLinkKinds),
    target: decodeAssertionId(field(m, "target")),
  };
}

function encodeAssertionFallback(value: AssertionFallback): string | Map<string, unknown> {
  return value.kind === "unstructured"
    ? tagged(value.kind, tagged("created_at", encodeNullable(value.createdAt, encodeCreatedAt)))
    : value.kind;
}

function decodeAssertionFallback(value: unknown): AssertionFallback {
  if (typeof value === "string") return { kind: asTextEnum(value, ["declared", "open"]) };
  const [kind, raw] = asTagged(value);
  if (kind !== "unstructured") throw new CborError("unknown assertion fallback variant");
  return {
    kind,
    createdAt: asOpt(closedMap(raw, ["created_at"]).get("created_at"), decodeCreatedAt),
  };
}

function encodeAssertionInspectRow(value: AssertionInspectRow): Map<string, unknown> {
  return new Map<string, unknown>([
    ["assertion_id", encodeAssertionId(value.assertionId)],
    ["schema_generation_id", checkedSchemaGenerationId(value.schemaGenerationId)],
    ["text", value.text],
    ["span", encodeSpan(value.span)],
    ["kind", value.kind],
    ["predicate", encodeNullable(value.predicate, encodeAssertionPredicate)],
    ["roles", value.roles.map(encodeAssertionFiller)],
    ["circumstances", value.circumstances.map(encodeAssertionFiller)],
    ["polarity", value.polarity],
    ["modality", value.modality],
    ["recurrence", value.recurrence],
    ...optionalField(
      "property",
      value.property,
      (property) =>
        new Map<string, unknown>([
          ["name", property.name],
          ["values", property.values],
        ]),
    ),
    ["attribution", value.attribution.map(encodeAssertionAttribution)],
    ["links", value.links.map(encodeAssertionLink)],
    ["nested", value.nested],
    ["fallback", encodeAssertionFallback(value.fallback)],
  ]);
}

function decodeAssertionInspectRow(value: unknown): AssertionInspectRow {
  const m = closedMap(value, [
    "assertion_id",
    "schema_generation_id",
    "text",
    "span",
    "kind",
    "predicate",
    "roles",
    "circumstances",
    "polarity",
    "modality",
    "recurrence",
    "property",
    "attribution",
    "links",
    "nested",
    "fallback",
  ]);
  const property = asOpt(m.get("property"), (raw) => {
    const entry = closedMap(raw, ["name", "values"]);
    return {
      name: asStr(field(entry, "name")),
      values: asTextEnum(field(entry, "values"), propertyValues),
    };
  });
  return {
    assertionId: decodeAssertionId(field(m, "assertion_id")),
    schemaGenerationId: asSchemaGenerationId(field(m, "schema_generation_id")),
    text: asStr(field(m, "text")),
    span: decodeSpan(field(m, "span")),
    kind: asTextEnum(field(m, "kind"), assertionKinds),
    predicate: asOpt(m.get("predicate"), decodeAssertionPredicate),
    roles: boundedArray(field(m, "roles"), 4096).map(decodeAssertionFiller),
    circumstances: boundedArray(field(m, "circumstances"), 4096).map(decodeAssertionFiller),
    polarity: asTextEnum(field(m, "polarity"), assertionPolarities),
    modality: asTextEnum(field(m, "modality"), assertionModalities),
    recurrence: asTextEnum(field(m, "recurrence"), recurrences),
    ...(property === null ? {} : { property }),
    attribution: boundedArray(field(m, "attribution"), 16).map(decodeAssertionAttribution),
    links: boundedArray(field(m, "links"), 32).map(decodeAssertionLink),
    nested: asBool(field(m, "nested")),
    fallback: decodeAssertionFallback(field(m, "fallback")),
  };
}

export interface ReceiptRows<T> {
  rows: T[];
  total: number;
  returned: number;
}

/** The finding label is an ordinal within the receipt's schema generation. */
export interface DetectedSpanView {
  id: number;
  label: number;
  span: Span;
  score: number;
}

const detectFailures = [
  "deferred",
  "deadline",
  "provider",
  "invalid_output",
  "limit_exceeded",
] as const;
/** `provider` is a permanent provider refusal, terminal on the first
 * failure; `unavailable` is a transient provider failure that retries;
 * `declined` is a served call whose reply holds no composition, and the memory
 * settles with no facts from that window. */
const composeFailures = [
  "deferred",
  "deadline",
  "provider",
  "unavailable",
  "invalid_output",
  "limit_exceeded",
  "declined",
] as const;
const admitFailures = ["deferred", "deadline", "stale_attempt", "owner_refused"] as const;
const downgradeReasons = [
  "missing_entity_evidence",
  "incompatible_entity_evidence",
  "unresolved_entity",
] as const;

export type AdmissionReason =
  | (typeof admissionReasons)[number]
  | { composeRejected: ComposeReason };
export type DowngradeReason = (typeof downgradeReasons)[number];

export interface ComposeReceiptRowView {
  ordinal: number;
  outcome: { kind: "decoded" } | ({ kind: "rejected" } & ComposeRefusal);
}

export interface AdmitReceiptRowView {
  ordinal: number;
  disposition:
    | { kind: "admitted"; assertionId: AssertionId }
    | { kind: "dropped"; reason: AdmissionReason };
}

export interface SlotDowngradeView {
  ordinal: number;
  slot: StructuralSlot;
  filler: number;
  reason: DowngradeReason;
}

export interface AdmissionDiagnosticView {
  ordinal: number;
  kind: AdmissionDiagnosticKind;
  path: FactFieldPath | null;
}

type StageReceipt<T, F> =
  | { kind: "not_run" }
  | { kind: "failed"; reason: F }
  | ({ kind: "completed" } & T);

export type DetectReceiptView<Findings = ReceiptRows<DetectedSpanView>> = StageReceipt<
  { findings: Findings },
  (typeof detectFailures)[number]
>;
export type ComposeReceiptView<
  Spans = ReceiptRows<number>,
  Outcomes = ReceiptRows<ComposeReceiptRowView>,
> = StageReceipt<
  {
    used: Spans;
    unused: Spans;
    outcomes: Outcomes;
    /** The referring roles decoded facts kept open: at most 64 rows and their
     * total, in the same shape on an inspect receipt. */
    opened: ReceiptRows<OpenedRole>;
  },
  (typeof composeFailures)[number]
>;
export type AdmitReceiptView<
  Outcomes = ReceiptRows<AdmitReceiptRowView>,
  Downgrades = ReceiptRows<SlotDowngradeView>,
  Diagnostics = ReceiptRows<AdmissionDiagnosticView>,
> = StageReceipt<
  {
    outcomes: Outcomes;
    downgrades: Downgrades;
    diagnostics: Diagnostics;
  },
  (typeof admitFailures)[number]
>;

/** Stage outcomes for the published assertion set, including a successful empty set. */
export interface DerivationReceiptView<
  Detect = DetectReceiptView,
  Compose = ComposeReceiptView,
  Admit = AdmitReceiptView,
> {
  schemaGenerationId: SchemaGenerationId;
  detect: Detect;
  compose: Compose;
  admit: Admit;
}

function encodeReceiptRows<T>(
  value: ReceiptRows<T>,
  encode: (row: T) => unknown,
): Map<string, unknown> {
  return new Map<string, unknown>([
    ["rows", value.rows.map(encode)],
    ["total", value.total],
    ["returned", value.returned],
  ]);
}

function decodeReceiptRows<T>(value: unknown, decode: (row: unknown) => T): ReceiptRows<T> {
  const map = closedMap(value, ["rows", "total", "returned"]);
  const rows = boundedArray(field(map, "rows"), 64);
  const total = asU32(field(map, "total"));
  const returned = asU32(field(map, "returned"));
  if (returned !== rows.length || returned > total) {
    throw new CborError("receipt row counts disagree");
  }
  return { rows: rows.map(decode), total, returned };
}

function encodeStageReceipt<T, F>(
  value: StageReceipt<T, F>,
  completed: (value: T) => Map<string, unknown>,
): string | Map<string, unknown> {
  switch (value.kind) {
    case "not_run":
      return "not_run";
    case "failed":
      return new Map([["failed", value.reason]]);
    case "completed":
      return new Map([["completed", completed(value)]]);
  }
}

function decodeStageReceipt<T, F extends string>(
  value: unknown,
  failures: readonly F[],
  completed: (value: Map<string, unknown>) => T,
): StageReceipt<T, F> {
  if (value === "not_run") return { kind: "not_run" };
  const [kind, raw] = asTagged(value);
  if (kind === "failed") return { kind, reason: asTextEnum(raw, failures) };
  if (kind === "completed") return { ...completed(asMap(raw)), kind };
  throw new CborError("unknown derivation stage receipt variant");
}

function encodeDetectedSpan(value: DetectedSpanView): Map<string, unknown> {
  return new Map<string, unknown>([
    ["id", value.id],
    ["label", value.label],
    ["span", encodeSpan(value.span)],
    ["score", f32(value.score)],
  ]);
}

function decodeDetectedSpan(value: unknown): DetectedSpanView {
  const m = asMap(value);
  return {
    id: asU32(field(m, "id")),
    label: asU16(field(m, "label")),
    span: decodeSpan(field(m, "span")),
    score: asFloat(field(m, "score")),
  };
}

function encodeComposeReceiptRow(value: ComposeReceiptRowView): Map<string, unknown> {
  const { outcome } = value;
  const encoded =
    outcome.kind === "decoded"
      ? "decoded"
      : tagged(
          "rejected",
          new Map<string, unknown>([
            ["reason", outcome.reason],
            ["path", outcome.path],
            ["detail", outcome.detail === null ? null : encodeRefusalDetail(outcome.detail)],
          ]),
        );
  return new Map<string, unknown>([
    ["ordinal", value.ordinal],
    ["outcome", encoded],
  ]);
}

function decodeComposeReceiptRow(value: unknown): ComposeReceiptRowView {
  const m = closedMap(value, ["ordinal", "outcome"]);
  const ordinal = asU32(field(m, "ordinal"));
  const outcome = field(m, "outcome");
  if (outcome === "decoded") return { ordinal, outcome: { kind: "decoded" } };
  const [kind, raw] = asTagged(outcome);
  if (kind !== "rejected") throw new CborError("unknown compose outcome variant");
  const refusal = closedMap(raw, ["reason", "path", "detail"]);
  const reason = asTextEnum(field(refusal, "reason"), composeReasons);
  const path = field(refusal, "path");
  if (!isFactFieldPath(path)) throw new CborError("invalid compose fact field path");
  const detail = decodeRefusalDetail(field(refusal, "detail"));
  if (!isRefusalDetailFor(reason, detail)) {
    throw new CborError("a refusal detail belongs exactly to invalid_reference");
  }
  return { ordinal, outcome: { kind, reason, path, detail } };
}

function encodeRefusalDetail(detail: RefusalDetail): Map<string, unknown> {
  return detail.kind === "role"
    ? new Map<string, unknown>([
        ["kind", detail.kind],
        ["relation", detail.relation],
        ["slot", detail.slot],
        ["label", detail.label],
        ["words", detail.words],
        ["cause", detail.cause],
      ])
    : new Map<string, unknown>([
        ["kind", detail.kind],
        ["relation", detail.relation],
        ["cause", detail.cause],
      ]);
}

function plainObject(value: unknown): unknown {
  return value instanceof Map ? Object.fromEntries(value) : value;
}

function decodeRefusalDetail(value: unknown): RefusalDetail | null {
  if (value === null) return null;
  const detail = readRefusalDetail(plainObject(asMap(value)));
  if (detail === undefined) throw new CborError("invalid compose refusal detail");
  return detail;
}

function encodeOpenedRole(row: OpenedRole): Map<string, unknown> {
  return new Map<string, unknown>([
    ["ordinal", row.ordinal],
    ["path", row.path],
    ["slot", row.slot],
    ["label", row.label],
    ["key", row.key],
    ["words", row.words],
    ["cause", row.cause],
  ]);
}

function decodeOpenedRole(value: unknown): OpenedRole {
  const m = closedMap(value, ["ordinal", "path", "slot", "label", "key", "words", "cause"]);
  const row = readOpenedRole({ ...Object.fromEntries(m), ordinal: asU32(field(m, "ordinal")) });
  if (row === undefined) throw new CborError("invalid opened role");
  return row;
}

function encodeAdmitReceiptRow(value: AdmitReceiptRowView): Map<string, unknown> {
  const disposition = value.disposition;
  const raw =
    disposition.kind === "admitted"
      ? encodeAssertionId(disposition.assertionId)
      : typeof disposition.reason === "string"
        ? disposition.reason
        : new Map([["compose_rejected", disposition.reason.composeRejected]]);
  return new Map<string, unknown>([
    ["ordinal", value.ordinal],
    ["disposition", new Map([[disposition.kind, raw]])],
  ]);
}

function decodeAdmissionReason(value: unknown): AdmissionReason {
  if (typeof value === "string") return asTextEnum(value, admissionReasons);
  const [kind, raw] = asTagged(value);
  if (kind !== "compose_rejected") throw new CborError("unknown admission reason variant");
  return { composeRejected: asTextEnum(raw, composeReasons) };
}

function decodeAdmitReceiptRow(value: unknown): AdmitReceiptRowView {
  const m = closedMap(value, ["ordinal", "disposition"]);
  const ordinal = asU32(field(m, "ordinal"));
  const [kind, raw] = asTagged(field(m, "disposition"));
  if (kind === "admitted")
    return { ordinal, disposition: { kind, assertionId: decodeAssertionId(raw) } };
  if (kind === "dropped")
    return { ordinal, disposition: { kind, reason: decodeAdmissionReason(raw) } };
  throw new CborError("unknown admission disposition variant");
}

function encodeSlotDowngrade(value: SlotDowngradeView): Map<string, unknown> {
  return new Map<string, unknown>([
    ["ordinal", value.ordinal],
    ["slot", value.slot],
    ["filler", value.filler],
    ["reason", value.reason],
  ]);
}

function decodeSlotDowngrade(value: unknown): SlotDowngradeView {
  const m = closedMap(value, ["ordinal", "slot", "filler", "reason"]);
  return {
    ordinal: asU32(field(m, "ordinal")),
    slot: asTextEnum(field(m, "slot"), structuralSlots),
    filler: asU16(field(m, "filler")),
    reason: asTextEnum(field(m, "reason"), downgradeReasons),
  };
}

function encodeAdmissionDiagnostic(value: AdmissionDiagnosticView): Map<string, unknown> {
  return new Map<string, unknown>([
    ["ordinal", value.ordinal],
    ["kind", value.kind],
    ["path", value.path],
  ]);
}

function decodeAdmissionDiagnostic(value: unknown): AdmissionDiagnosticView {
  const m = closedMap(value, ["ordinal", "kind", "path"]);
  const kind = asTextEnum(field(m, "kind"), admissionDiagnosticKinds);
  const path = field(m, "path");
  if (!isDiagnosticPath(kind, path)) throw new CborError("invalid admission diagnostic path");
  return { ordinal: asU32(field(m, "ordinal")), kind, path };
}

function encodeDerivationReceipt(value: DerivationReceiptView): Map<string, unknown> {
  return new Map<string, unknown>([
    ["schema_generation_id", checkedSchemaGenerationId(value.schemaGenerationId)],
    [
      "detect",
      encodeStageReceipt(
        value.detect,
        (completed) =>
          new Map([["findings", encodeReceiptRows(completed.findings, encodeDetectedSpan)]]),
      ),
    ],
    [
      "compose",
      encodeStageReceipt(
        value.compose,
        (completed) =>
          new Map([
            ["used", encodeReceiptRows(completed.used, (id) => id)],
            ["unused", encodeReceiptRows(completed.unused, (id) => id)],
            ["outcomes", encodeReceiptRows(completed.outcomes, encodeComposeReceiptRow)],
            ["opened", encodeReceiptRows(completed.opened, encodeOpenedRole)],
          ]),
      ),
    ],
    [
      "admit",
      encodeStageReceipt(
        value.admit,
        (completed) =>
          new Map([
            ["outcomes", encodeReceiptRows(completed.outcomes, encodeAdmitReceiptRow)],
            ["downgrades", encodeReceiptRows(completed.downgrades, encodeSlotDowngrade)],
            ["diagnostics", encodeReceiptRows(completed.diagnostics, encodeAdmissionDiagnostic)],
          ]),
      ),
    ],
  ]);
}

function decodeDerivationReceipt(value: unknown): DerivationReceiptView {
  const m = asMap(value);
  return {
    schemaGenerationId: asSchemaGenerationId(field(m, "schema_generation_id")),
    detect: decodeStageReceipt(field(m, "detect"), detectFailures, (completed) => ({
      findings: decodeReceiptRows(field(completed, "findings"), decodeDetectedSpan),
    })),
    compose: decodeStageReceipt(field(m, "compose"), composeFailures, (completed) => ({
      used: decodeReceiptRows(field(completed, "used"), (id) => asU32(id)),
      unused: decodeReceiptRows(field(completed, "unused"), (id) => asU32(id)),
      outcomes: decodeReceiptRows(field(completed, "outcomes"), decodeComposeReceiptRow),
      opened: decodeReceiptRows(field(completed, "opened"), decodeOpenedRole),
    })),
    admit: decodeStageReceipt(field(m, "admit"), admitFailures, (completed) => ({
      outcomes: decodeReceiptRows(field(completed, "outcomes"), decodeAdmitReceiptRow),
      downgrades: decodeReceiptRows(field(completed, "downgrades"), decodeSlotDowngrade),
      diagnostics: decodeReceiptRows(field(completed, "diagnostics"), decodeAdmissionDiagnostic),
    })),
  };
}

export interface InspectPage<T> {
  rows: T[];
  total: number;
  /** Opaque continuation from Brain. */
  next?: Uint8Array;
}

export type InspectReceiptView = DerivationReceiptView<
  DetectReceiptView<InspectPage<DetectedSpanView>>,
  ComposeReceiptView<InspectPage<number>, InspectPage<ComposeReceiptRowView>>,
  AdmitReceiptView<
    InspectPage<AdmitReceiptRowView>,
    InspectPage<SlotDowngradeView>,
    InspectPage<AdmissionDiagnosticView>
  >
>;

function inspectCursor(value: unknown): Uint8Array {
  const bytes = asBytes(value);
  if (bytes.length !== 52) throw new CborError("inspect cursor must be a 52-byte string");
  return bytes;
}

function encodeInspectPage<T>(
  page: InspectPage<T>,
  encode: (row: T) => unknown,
): Map<string, unknown> {
  return new Map<string, unknown>([
    ["rows", page.rows.map(encode)],
    ["total", page.total],
    ...optionalField("next", page.next, inspectCursor),
  ]);
}

function decodeInspectPage<T>(value: unknown, decode: (row: unknown) => T): InspectPage<T> {
  const map = closedMap(value, ["rows", "total", "next"]);
  const rows = boundedArray(field(map, "rows"), 64);
  const total = asU32(field(map, "total"));
  const next = map.has("next") ? inspectCursor(map.get("next")) : undefined;
  if (
    rows.length > total ||
    (!rows.length && total !== 0) ||
    (next !== undefined && rows.length === total)
  ) {
    throw new CborError("invalid inspect page counts");
  }
  return { rows: rows.map(decode), total, ...(next === undefined ? {} : { next }) };
}

function encodeInspectReceipt(value: InspectReceiptView): Map<string, unknown> {
  return new Map<string, unknown>([
    ["schema_generation_id", checkedSchemaGenerationId(value.schemaGenerationId)],
    [
      "detect",
      encodeStageReceipt(
        value.detect,
        (completed) =>
          new Map([["findings", encodeInspectPage(completed.findings, encodeDetectedSpan)]]),
      ),
    ],
    [
      "compose",
      encodeStageReceipt(
        value.compose,
        (completed) =>
          new Map([
            ["used", encodeInspectPage(completed.used, (id) => id)],
            ["unused", encodeInspectPage(completed.unused, (id) => id)],
            ["outcomes", encodeInspectPage(completed.outcomes, encodeComposeReceiptRow)],
            ["opened", encodeReceiptRows(completed.opened, encodeOpenedRole)],
          ]),
      ),
    ],
    [
      "admit",
      encodeStageReceipt(
        value.admit,
        (completed) =>
          new Map([
            ["outcomes", encodeInspectPage(completed.outcomes, encodeAdmitReceiptRow)],
            ["downgrades", encodeInspectPage(completed.downgrades, encodeSlotDowngrade)],
            ["diagnostics", encodeInspectPage(completed.diagnostics, encodeAdmissionDiagnostic)],
          ]),
      ),
    ],
  ]);
}

function decodeInspectReceipt(value: unknown): InspectReceiptView {
  const m = asMap(value);
  return {
    schemaGenerationId: asSchemaGenerationId(field(m, "schema_generation_id")),
    detect: decodeStageReceipt(field(m, "detect"), detectFailures, (completed) => ({
      findings: decodeInspectPage(field(completed, "findings"), decodeDetectedSpan),
    })),
    compose: decodeStageReceipt(field(m, "compose"), composeFailures, (completed) => ({
      used: decodeInspectPage(field(completed, "used"), (id) => asU32(id)),
      unused: decodeInspectPage(field(completed, "unused"), (id) => asU32(id)),
      outcomes: decodeInspectPage(field(completed, "outcomes"), decodeComposeReceiptRow),
      opened: decodeReceiptRows(field(completed, "opened"), decodeOpenedRole),
    })),
    admit: decodeStageReceipt(field(m, "admit"), admitFailures, (completed) => ({
      outcomes: decodeInspectPage(field(completed, "outcomes"), decodeAdmitReceiptRow),
      downgrades: decodeInspectPage(field(completed, "downgrades"), decodeSlotDowngrade),
      diagnostics: decodeInspectPage(field(completed, "diagnostics"), decodeAdmissionDiagnostic),
    })),
  };
}

function encodeAssertionInspect(value: AssertionInspectView): Map<string, unknown> {
  return new Map<string, unknown>([
    ["assertions", encodeInspectPage(value.assertions, encodeAssertionInspectRow)],
    ["receipt", value.receipt == null ? null : encodeInspectReceipt(value.receipt)],
  ]);
}

function decodeAssertionInspect(value: unknown): AssertionInspectView {
  const map = closedMap(value, ["assertions", "receipt"]);
  return {
    assertions: decodeInspectPage(field(map, "assertions"), decodeAssertionInspectRow),
    receipt: asOpt(map.get("receipt"), decodeInspectReceipt),
  };
}

const inspectCollections = [
  "assertions",
  "detect_findings",
  "compose_used",
  "compose_unused",
  "compose_outcomes",
  "admit_outcomes",
  "admit_downgrades",
  "admit_diagnostics",
] as const;

export type InspectCollection = (typeof inspectCollections)[number];
export type InspectCursors = Partial<Record<InspectCollection, Uint8Array>>;

export interface InspectRows {
  assertions: AssertionInspectRow;
  detect_findings: DetectedSpanView;
  compose_used: number;
  compose_unused: number;
  compose_outcomes: ComposeReceiptRowView;
  admit_outcomes: AdmitReceiptRowView;
  admit_downgrades: SlotDowngradeView;
  admit_diagnostics: AdmissionDiagnosticView;
}

export function inspectCollectionPage<K extends InspectCollection>(
  view: AssertionInspectView | null | undefined,
  collection: K,
): InspectPage<InspectRows[K]> | undefined {
  const { detect, compose, admit } = view?.receipt ?? {};
  const pages: { [P in InspectCollection]: InspectPage<InspectRows[P]> | undefined } = {
    assertions: view?.assertions,
    detect_findings: detect?.kind === "completed" ? detect.findings : undefined,
    compose_used: compose?.kind === "completed" ? compose.used : undefined,
    compose_unused: compose?.kind === "completed" ? compose.unused : undefined,
    compose_outcomes: compose?.kind === "completed" ? compose.outcomes : undefined,
    admit_outcomes: admit?.kind === "completed" ? admit.outcomes : undefined,
    admit_downgrades: admit?.kind === "completed" ? admit.downgrades : undefined,
    admit_diagnostics: admit?.kind === "completed" ? admit.diagnostics : undefined,
  };
  return pages[collection];
}

export type MatchedQuestionSource = "hyde" | "turn";

function decodeMatchedQuestionSource(value: unknown): MatchedQuestionSource {
  return asTextVariant(value, ["hyde", "turn"]);
}

export type InspectRelationState = "active" | "superseded" | "tombstoned";

function decodeInspectRelationState(value: unknown): InspectRelationState {
  return asTextVariant(value, ["active", "superseded", "tombstoned"]);
}

export type InspectIndexName = "text" | "meaning" | "question" | "graph" | "relationship_search";

function decodeInspectIndexName(value: unknown): InspectIndexName {
  return asTextVariant(value, ["text", "meaning", "question", "graph", "relationship_search"]);
}

export type MemoryInspectInclude = "vector";

function decodeMemoryInspectInclude(value: unknown): MemoryInspectInclude {
  return asTextVariant(value, ["vector"]);
}

export type MemoryInspectSectionName =
  | "statements"
  | "entities"
  | "relations"
  | "links"
  | "questions"
  | "keywords"
  | "indexing"
  | "exchange";

function decodeMemoryInspectSectionName(value: unknown): MemoryInspectSectionName {
  return asTextVariant(value, [
    "statements",
    "entities",
    "relations",
    "links",
    "questions",
    "keywords",
    "indexing",
    "exchange",
  ]);
}

/** Rows returned, available total, and whether the section was truncated. */
export interface MemoryInspectSection<T> {
  rows: T[];
  total: bigint | null;
  truncated: boolean;
}

function encodeInspectSection<T>(
  p: MemoryInspectSection<T>,
  encode: (row: T) => unknown,
): Map<string, unknown> {
  return new Map<string, unknown>([
    ["rows", p.rows.map(encode)],
    ["total", p.total],
    ["truncated", p.truncated],
  ]);
}

function decodeInspectSection<T>(
  value: unknown,
  decode: (row: unknown) => T,
): MemoryInspectSection<T> {
  const m = closedMap(value, ["rows", "total", "truncated"]);
  return {
    rows: asArray(field(m, "rows")).map(decode),
    total: asOpt(field(m, "total"), asU64),
    truncated: asBool(field(m, "truncated")),
  };
}

/** The stored answered question that matched a recalled memory. */
export interface MatchedQuestion {
  /** Position among the memory's stored questions, as MEMORY_INSPECT lists them. */
  ordinal: number;
  source: MatchedQuestionSource;
  text: string;
  /** The bytes of the memory's text that answer the question. */
  answerRange: InspectTextRange;
}

function encodeMatchedQuestion(p: MatchedQuestion): Map<string, unknown> {
  return new Map<string, unknown>([
    ["ordinal", p.ordinal],
    ["source", p.source],
    ["text", p.text],
    ["answer_range", encodeInspectTextRange(p.answerRange)],
  ]);
}

function decodeMatchedQuestion(value: unknown): MatchedQuestion {
  const m = closedMap(value, ["ordinal", "source", "text", "answer_range"]);
  return {
    ordinal: asU32(field(m, "ordinal")),
    source: decodeMatchedQuestionSource(field(m, "source")),
    text: asStr(field(m, "text")),
    answerRange: decodeInspectTextRange(field(m, "answer_range")),
  };
}

export interface InspectTextRange {
  start: number;
  end: number;
}

function encodeInspectTextRange(p: InspectTextRange): Map<string, unknown> {
  return new Map<string, unknown>([
    ["start", p.start],
    ["end", p.end],
  ]);
}

function decodeInspectTextRange(value: unknown): InspectTextRange {
  const m = closedMap(value, ["start", "end"]);
  return {
    start: asU32(field(m, "start")),
    end: asU32(field(m, "end")),
  };
}

export interface InspectStatement {
  id: WireUuid;
  subject: WireUuid;
  predicate: string;
  object: StatementObjectWire;
  /** `negative` for a value the memory denies or replaces: the subject does
   * not hold it. */
  polarity: AssertionPolarity;
  kind: StatementKindWire;
  confidence: number;
  state: ClaimStateWire;
  validFrom: bigint | null;
  validTo: bigint | null;
  assertionTimes?: CitedAssertionTime[];
  supersededBy: WireUuid | null;
  templatedQuestions: string[];
}

function encodeInspectStatement(p: InspectStatement): Map<string, unknown> {
  const m = new Map<string, unknown>();
  m.set("id", p.id);
  m.set("subject", p.subject);
  m.set("predicate", p.predicate);
  m.set("object", encodeStatementObject(p.object));
  m.set("polarity", p.polarity);
  m.set("kind", encodeStatementKind(p.kind));
  m.set("confidence", f32(p.confidence));
  m.set("state", p.state);
  m.set("valid_from", p.validFrom);
  m.set("valid_to", p.validTo);
  if (p.assertionTimes?.length) {
    m.set("assertion_times", p.assertionTimes.map(encodeCitedAssertionTime));
  }
  m.set("superseded_by", p.supersededBy);
  m.set("templated_questions", p.templatedQuestions);
  return m;
}

function decodeInspectStatement(value: unknown): InspectStatement {
  const m = closedMap(value, [
    "id",
    "subject",
    "predicate",
    "object",
    "polarity",
    "kind",
    "confidence",
    "state",
    "valid_from",
    "valid_to",
    "assertion_times",
    "superseded_by",
    "templated_questions",
  ]);
  return {
    id: asUuidBytes(field(m, "id")),
    subject: asUuidBytes(field(m, "subject")),
    predicate: asStr(field(m, "predicate")),
    object: decodeStatementObject(field(m, "object")),
    polarity: asTextEnum(field(m, "polarity"), assertionPolarities),
    kind: decodeStatementKind(field(m, "kind")),
    confidence: asFloat(field(m, "confidence")),
    state: asWireEnum(field(m, "state"), ClaimStateWire) as ClaimStateWire,
    validFrom: asOpt(m.get("valid_from"), asU64),
    assertionTimes: decodeCitedAssertionTimes(m),
    validTo: asOpt(field(m, "valid_to"), asU64),
    supersededBy: asOpt(field(m, "superseded_by"), asUuidBytes),
    templatedQuestions: asArray(field(m, "templated_questions")).map(asStr),
  };
}

export interface InspectEntity {
  id: WireUuid;
  name: string | null;
  typeQname: string;
  /** The entity's open kind (`person`, `organization`, `place`, `thing` or a
   * user detection label); `null` when no labelled evidence named it. */
  kind: string | null;
  aliases: string[];
}

function encodeInspectEntity(p: InspectEntity): Map<string, unknown> {
  return new Map<string, unknown>([
    ["id", p.id],
    ["name", p.name],
    ["type_qname", p.typeQname],
    ["kind", p.kind],
    ["aliases", p.aliases],
  ]);
}

function decodeInspectEntity(value: unknown): InspectEntity {
  const m = closedMap(value, ["id", "name", "type_qname", "kind", "aliases"]);
  return {
    id: asUuidBytes(field(m, "id")),
    name: asOpt(field(m, "name"), asStr),
    typeQname: asStr(field(m, "type_qname")),
    kind: asOpt(field(m, "kind"), asStr),
    aliases: asArray(field(m, "aliases")).map(asStr),
  };
}

export interface InspectRelation {
  id: WireUuid;
  subject: WireUuid;
  predicate: string;
  object: WireUuid;
  validFrom: bigint | null;
  validTo: bigint | null;
  assertionTimes?: CitedAssertionTime[];
  state: InspectRelationState;
  /** Whether the source affirms the relation or denies it. */
  polarity: AssertionPolarity;
}

function encodeInspectRelation(p: InspectRelation): Map<string, unknown> {
  return new Map<string, unknown>([
    ["id", p.id],
    ["subject", p.subject],
    ["predicate", p.predicate],
    ["object", p.object],
    ["valid_from", p.validFrom],
    ["valid_to", p.validTo],
    ...encodeCitedAssertionTimes(p.assertionTimes),
    ["state", p.state],
    ["polarity", p.polarity],
  ]);
}

function decodeInspectRelation(value: unknown): InspectRelation {
  const m = closedMap(value, [
    "id",
    "subject",
    "predicate",
    "object",
    "valid_from",
    "valid_to",
    "assertion_times",
    "state",
    "polarity",
  ]);
  return {
    id: asUuidBytes(field(m, "id")),
    subject: asUuidBytes(field(m, "subject")),
    predicate: asStr(field(m, "predicate")),
    object: asUuidBytes(field(m, "object")),
    validFrom: asOpt(m.get("valid_from"), asU64),
    assertionTimes: decodeCitedAssertionTimes(m),
    validTo: asOpt(field(m, "valid_to"), asU64),
    state: decodeInspectRelationState(field(m, "state")),
    polarity: asTextEnum(field(m, "polarity"), assertionPolarities),
  };
}

export interface InspectQuestion {
  ordinal: number;
  text: string;
  source: MatchedQuestionSource;
  answerRange?: InspectTextRange;
}

function encodeInspectQuestion(p: InspectQuestion): Map<string, unknown> {
  const m = new Map<string, unknown>();
  m.set("ordinal", p.ordinal);
  m.set("text", p.text);
  m.set("source", p.source);
  if (p.answerRange != null) m.set("answer_range", encodeInspectTextRange(p.answerRange));
  return m;
}

function decodeInspectQuestion(value: unknown): InspectQuestion {
  const m = closedMap(value, ["ordinal", "text", "source", "answer_range"]);
  return {
    ordinal: asU32(field(m, "ordinal")),
    text: asStr(field(m, "text")),
    source: decodeMatchedQuestionSource(field(m, "source")),
    ...(m.get("answer_range") != null
      ? { answerRange: decodeInspectTextRange(field(m, "answer_range")) }
      : {}),
  };
}

export interface InspectKeyword {
  field: string;
  term: string;
  ranges: InspectTextRange[];
}

function encodeInspectKeyword(p: InspectKeyword): Map<string, unknown> {
  return new Map<string, unknown>([
    ["field", p.field],
    ["term", p.term],
    ["ranges", p.ranges.map(encodeInspectTextRange)],
  ]);
}

function decodeInspectKeyword(value: unknown): InspectKeyword {
  const m = closedMap(value, ["field", "term", "ranges"]);
  return {
    field: asStr(field(m, "field")),
    term: asStr(field(m, "term")),
    ranges: asArray(field(m, "ranges")).map(decodeInspectTextRange),
  };
}

export interface InspectIndex {
  index: InspectIndexName;
  state: MemoryPipeline;
  at: bigint | null;
  /** What the index holds for this memory; absent until it is settled. */
  holds?: InspectIndexHolds;
}

/** What one index holds for a memory, keyed by the index it describes. */
export type InspectIndexHolds =
  | { text: { terms: bigint; fields: number } }
  | { meaning: { dims: number } }
  | { question: { questions: bigint } }
  | { graph: { entities: bigint; relations: bigint } }
  | { relationship_search: { links: bigint } };

function encodeInspectIndexHolds(p: InspectIndexHolds): Map<string, unknown> {
  const [[kind, body]] = Object.entries(p) as [[string, Record<string, unknown>]];
  return new Map<string, unknown>([[kind, new Map(Object.entries(body))]]);
}

function decodeInspectIndexHolds(value: unknown): InspectIndexHolds {
  const m = asMap(value);
  const entries = [...m.entries()];
  const only = entries.length === 1 ? entries[0] : undefined;
  if (only === undefined) throw new CborError("expected one index holds variant");
  const [kind, body] = only;
  switch (kind) {
    case "text": {
      const b = closedMap(body, ["terms", "fields"]);
      return { text: { terms: asU64(field(b, "terms")), fields: asU32(field(b, "fields")) } };
    }
    case "meaning":
      return { meaning: { dims: asU32(field(closedMap(body, ["dims"]), "dims")) } };
    case "question":
      return {
        question: { questions: asU64(field(closedMap(body, ["questions"]), "questions")) },
      };
    case "graph": {
      const b = closedMap(body, ["entities", "relations"]);
      return {
        graph: { entities: asU64(field(b, "entities")), relations: asU64(field(b, "relations")) },
      };
    }
    case "relationship_search":
      return {
        relationship_search: { links: asU64(field(closedMap(body, ["links"]), "links")) },
      };
    default:
      throw new CborError(`unknown index holds variant: ${String(kind)}`);
  }
}

function encodeInspectIndex(p: InspectIndex): Map<string, unknown> {
  const m = new Map<string, unknown>([
    ["index", p.index],
    ["state", encodeMemoryPipeline(p.state)],
    ["at", p.at],
  ]);
  if (p.holds !== undefined) m.set("holds", encodeInspectIndexHolds(p.holds));
  return m;
}

function decodeInspectIndex(value: unknown): InspectIndex {
  const m = closedMap(value, ["index", "state", "at", "holds"]);
  const holds = asOpt(m.get("holds"), decodeInspectIndexHolds);
  return {
    index: decodeInspectIndexName(field(m, "index")),
    state: decodeMemoryPipeline(field(m, "state")),
    at: asOpt(field(m, "at"), asU64),
    ...(holds === null ? {} : { holds }),
  };
}

function encodeExchangeMember(p: ExchangeMember): Map<string, unknown> {
  return new Map<string, unknown>([
    ["memory_id", p.memoryId],
    ["text", p.text],
    ...optionalField("created_at", p.createdAt, encodeCreatedAt),
    ...optionalField("promoted_assertion", p.promotedAssertion, encodePromotedAssertion),
    ["ingested_at", p.ingestedAt],
    ["speaker", p.speaker],
    ...attachmentField(p.attachments),
    ["matched", p.matched],
  ]);
}

function decodeExchangeMember(value: unknown): ExchangeMember {
  const m = closedMap(value, [
    "memory_id",
    "text",
    "created_at",
    "promoted_assertion",
    "ingested_at",
    "speaker",
    "attachments",
    "matched",
  ]);
  return {
    memoryId: asU128(field(m, "memory_id")),
    text: asStr(field(m, "text")),
    createdAt: asOpt(m.get("created_at"), decodeCreatedAt),
    promotedAssertion: asOpt(m.get("promoted_assertion"), decodePromotedAssertion),
    ingestedAt: asU64(field(m, "ingested_at")),
    speaker: asOpt(field(m, "speaker"), asStr),
    attachments: decodeAttachments(m.get("attachments") ?? []),
    matched: asBool(field(m, "matched")),
  };
}

/** Read available anatomy. Include vector to request the stored embedding;
 * set `trace` for the source context, paged assertion rows and stage receipts. */
export interface MemoryInspectRequest {
  memoryId: bigint;
  sectionLimit?: number;
  asOf?: bigint;
  include?: MemoryInspectInclude[];
  actAs?: ActAs | null;
  trace?: boolean;
  limit?: number;
  cursors?: InspectCursors;
}

/** Encode a MEMORY_INSPECT (`0x0028`) request. */
export function encodeMemoryInspect(p: MemoryInspectRequest): Uint8Array {
  const m = new Map<string, unknown>();
  m.set("memory_id", p.memoryId);
  if (p.sectionLimit != null) m.set("section_limit", p.sectionLimit);
  if (p.asOf != null) m.set("as_of", p.asOf);
  if (p.include != null && p.include.length > 0) m.set("include", p.include);
  if (p.actAs != null) m.set("act_as", encodeActAs(p.actAs));
  if (p.trace) m.set("trace", true);
  if (p.limit !== undefined) m.set("limit", asU32(p.limit));
  if (p.cursors !== undefined) {
    const cursors = new Map<string, Uint8Array>();
    for (const key of inspectCollections) {
      const cursor = p.cursors[key];
      if (cursor !== undefined) cursors.set(key, inspectCursor(cursor));
    }
    m.set("cursors", cursors);
  }
  return toCbor(m);
}

/** Decode a MEMORY_INSPECT (`0x0028`) request payload. */
export function decodeMemoryInspect(bytes: Uint8Array): MemoryInspectRequest {
  const m = closedMap(fromCbor(bytes), [
    "memory_id",
    "section_limit",
    "as_of",
    "include",
    "act_as",
    "trace",
    "limit",
    "cursors",
  ]);
  const result: MemoryInspectRequest = {
    memoryId: asU128(field(m, "memory_id")),
    ...(m.get("section_limit") != null ? { sectionLimit: asU32(field(m, "section_limit")) } : {}),
    ...(m.get("as_of") != null ? { asOf: asU64(field(m, "as_of")) } : {}),
    ...(m.get("include") != null
      ? { include: asArray(field(m, "include")).map(decodeMemoryInspectInclude) }
      : {}),
    ...(m.get("act_as") != null ? { actAs: decodeActAs(field(m, "act_as")) } : {}),
    ...(m.has("trace") ? { trace: asBool(field(m, "trace")) } : {}),
  };
  if (m.get("limit") != null) result.limit = asU32(field(m, "limit"));
  if (m.get("cursors") != null) {
    const cursors = closedMap(m.get("cursors"), inspectCollections);
    result.cursors = {};
    for (const key of inspectCollections) {
      if (cursors.has(key)) result.cursors[key] = inspectCursor(cursors.get(key));
    }
  }
  return result;
}

/** Direction relative to the inspected memory. */
export enum EdgeDirectionWire {
  Outgoing = 0,
  Incoming = 1,
}

function decodeEdgeDirection(value: unknown): EdgeDirectionWire {
  return asWireEnum(value, EdgeDirectionWire) as EdgeDirectionWire;
}

function decodeEdgeKind(value: unknown): EdgeKindWire {
  return asWireEnum(value, EdgeKindWire) as EdgeKindWire;
}
export interface MemoryEdge {
  kind: EdgeKindWire;
  direction: EdgeDirectionWire;
  peer: bigint;
  weight: number;
  createdAtUnixNanos: bigint;
  annotation: string | null;
}

function encodeMemoryEdge(p: MemoryEdge): Map<string, unknown> {
  return new Map<string, unknown>([
    ["kind", p.kind],
    ["direction", p.direction],
    ["peer", p.peer],
    ["weight", f32(p.weight)],
    ["created_at_unix_nanos", p.createdAtUnixNanos],
    ["annotation", p.annotation],
  ]);
}

function decodeMemoryEdge(value: unknown): MemoryEdge {
  const m = asMap(value);
  return {
    kind: decodeEdgeKind(field(m, "kind")),
    direction: decodeEdgeDirection(field(m, "direction")),
    peer: asU128(field(m, "peer")),
    weight: asFloat(field(m, "weight")),
    createdAtUnixNanos: asU64(field(m, "created_at_unix_nanos")),
    annotation: m.get("annotation") == null ? null : asStr(m.get("annotation")),
  };
}

export interface MemoryInspectResponse {
  memoryId: bigint;
  text: string;
  artifact: EncodeStageArtifact;
  links: MemoryInspectSection<MemoryEdge>;
  statements?: MemoryInspectSection<InspectStatement>;
  entities?: MemoryInspectSection<InspectEntity>;
  relations?: MemoryInspectSection<InspectRelation>;
  questions?: MemoryInspectSection<InspectQuestion>;
  keywords?: MemoryInspectSection<InspectKeyword>;
  indexing?: MemoryInspectSection<InspectIndex>;
  exchange?: MemoryInspectSection<ExchangeMember>;
  pending: MemoryInspectSectionName[];
  /** Source metadata, on traced reads. */
  sourceContext?: SourceContext | null;
  /** Assertion and receipt pages of the published derivation, on traced reads. */
  assertionInspect?: AssertionInspectView | null;
  /** Additional trace sections from the authorized inspection. */
  diagnostics?: MemoryInspectDiagnostics | null;
}

export function encodeMemoryInspectResponse(p: MemoryInspectResponse): Uint8Array {
  const m = new Map<string, unknown>();
  m.set("memory_id", p.memoryId);
  m.set("text", p.text);
  m.set("artifact", encodeStageArtifact(p.artifact));
  m.set("links", encodeInspectSection(p.links, encodeMemoryEdge));
  if (p.statements != null)
    m.set("statements", encodeInspectSection(p.statements, encodeInspectStatement));
  if (p.entities != null) m.set("entities", encodeInspectSection(p.entities, encodeInspectEntity));
  if (p.relations != null)
    m.set("relations", encodeInspectSection(p.relations, encodeInspectRelation));
  if (p.questions != null)
    m.set("questions", encodeInspectSection(p.questions, encodeInspectQuestion));
  if (p.keywords != null) m.set("keywords", encodeInspectSection(p.keywords, encodeInspectKeyword));
  if (p.indexing != null) m.set("indexing", encodeInspectSection(p.indexing, encodeInspectIndex));
  if (p.exchange != null) m.set("exchange", encodeInspectSection(p.exchange, encodeExchangeMember));
  m.set("pending", p.pending);
  if (p.sourceContext != null) m.set("source_context", encodeSourceContext(p.sourceContext));
  if (p.assertionInspect != null)
    m.set("assertion_inspect", encodeAssertionInspect(p.assertionInspect));
  if (p.diagnostics != null) m.set("diagnostics", encodeMemoryInspectDiagnostics(p.diagnostics));
  return toCbor(m);
}

export function decodeMemoryInspectResponse(bytes: Uint8Array): MemoryInspectResponse {
  const m = closedMap(fromCbor(bytes), [
    "memory_id",
    "text",
    "artifact",
    "links",
    "statements",
    "entities",
    "relations",
    "questions",
    "keywords",
    "indexing",
    "exchange",
    "pending",
    "source_context",
    "assertion_inspect",
    "diagnostics",
  ]);
  return {
    memoryId: asU128(field(m, "memory_id")),
    text: asStr(field(m, "text")),
    artifact: decodeStageArtifact(field(m, "artifact")),
    links: decodeInspectSection(field(m, "links"), decodeMemoryEdge),
    ...(m.get("statements") != null
      ? { statements: decodeInspectSection(field(m, "statements"), decodeInspectStatement) }
      : {}),
    ...(m.get("entities") != null
      ? { entities: decodeInspectSection(field(m, "entities"), decodeInspectEntity) }
      : {}),
    ...(m.get("relations") != null
      ? { relations: decodeInspectSection(field(m, "relations"), decodeInspectRelation) }
      : {}),
    ...(m.get("questions") != null
      ? { questions: decodeInspectSection(field(m, "questions"), decodeInspectQuestion) }
      : {}),
    ...(m.get("keywords") != null
      ? { keywords: decodeInspectSection(field(m, "keywords"), decodeInspectKeyword) }
      : {}),
    ...(m.get("indexing") != null
      ? { indexing: decodeInspectSection(field(m, "indexing"), decodeInspectIndex) }
      : {}),
    ...(m.get("exchange") != null
      ? { exchange: decodeInspectSection(field(m, "exchange"), decodeExchangeMember) }
      : {}),
    pending: asArray(field(m, "pending")).map(decodeMemoryInspectSectionName),
    sourceContext: asOpt(m.get("source_context"), decodeSourceContext),
    assertionInspect: asOpt(m.get("assertion_inspect"), decodeAssertionInspect),
    diagnostics: asOpt(m.get("diagnostics"), decodeMemoryInspectDiagnostics),
  };
}

// ---------------------------------------------------------------------------
// RECALL.
// ---------------------------------------------------------------------------

/**
 * The shape a caller may ask a RECALL answer to take.
 *
 * Narrower than {@link AnswerShapeWire} by design: `Empty` and `Contested` are
 * truth states the engine reports, never shapes a caller can request — asking
 * for one would be asking the engine to go and find a disagreement rather than
 * to answer a question.
 */
export enum WantWire {
  /** One claim, with its evidence. Requires a declared
   * {@link RecallRequest.resolvedCell}. */
  Singular = 0,
  /** Every current claim in the cell, complete and paged by a cursor. Requires
   * a declared cell. A cell that turns out to hold one claim is honoured as a
   * one-element set, which is not an error. */
  Set = 1,
  /** A number over the filter set, with the filter stated. Resolves over the
   * filter set rather than over a cell, so it needs no declaration; it is
   * refused on a cue that cannot be filtered, with the paged `Set` form named
   * instead. */
  Scalar = 2,
  /** Bounded memories: the honest shape for a cue that is not claim-shaped, and
   * the only shape with a bound. What an omitted `want` resolves to. */
  Passages = 3,
  /** A checked relationship value or existence result. */
  Checked = 4,
  /** The distinct values of a checked relationship projection. */
  CheckedList = 5,
  /** The count of distinct values of a checked relationship projection. */
  CheckedCount = 6,
}

/**
 * The shape a RECALL answer came back in.
 *
 * An answer's shape comes from the caller's declaration plus the engine's truth
 * state, and from nothing else. `maxResults` bounds candidate generation and
 * never appears in a response, and the engine does not infer which cell a cue
 * is about. Rank decides which candidates are *considered*; the cell index
 * decides which value is *returned*. A thinned candidate set therefore changes
 * an answer's evidence, never its shape.
 */
export enum AnswerShapeWire {
  /** One claim with its evidence: the cell holds exactly one claim that is
   * current and in force. {@link RecallResponseFrame.claims} carries it. */
  Singular = 0,
  /** Every current claim in the cell — complete, not sampled, and paged by
   * {@link RecallResponseFrame.claimsNextCursor} rather than cut by a candidate
   * bound. */
  Set = 1,
  /** The cell's value is disputed and no claim in it is current. Every
   * contesting claim is in `claims`, each carrying
   * {@link ClaimStateWire.Contested}, and a caller closes the contest by naming
   * one of them as the survivor. Never a choice the engine makes: picking one
   * would be rank deciding truth. */
  Contested = 2,
  /** A number over the filter set, with its filter stated. */
  Scalar = 3,
  /** Nothing, explicitly — read from the cell index, so never a retrieval
   * shortfall. {@link RecallResponseFrame.emptyReason} says which of the three
   * reasons applies. A retrieval shortfall cannot produce this shape: a
   * declared cell with no candidates answers whatever the index says with
   * `evidenceComplete` false, and never "there is no such fact". */
  Empty = 4,
  /** Bounded memories: the cue is not claim-shaped, or the caller asked for the
   * corpus. The only shape with a bound, and what an omitted `want` resolves
   * to. An empty `Passages` is a question the engine could not locate, which is
   * a different answer from `Empty`. */
  Passages = 5,
  /** A shape this build cannot name. The surrounding frame still decodes, so a
   * peer one version ahead can report a shape this build does not know. */
}

/**
 * Why an {@link AnswerShapeWire.Empty} answer is empty. Three reasons, because
 * the engine knows three different things and a caller branches differently on
 * each.
 */
export enum EmptyReasonWire {
  /** No such cell: the index holds nothing at this `(subject, predicate)`.
   * Names no state, because no claim was ever there to have one. */
  NoCell = 0,
  /** The cell exists and no claim in it is current.
   * {@link RecallResponseFrame.emptiedByState} names the state that emptied
   * it. */
  NoCurrentClaim = 1,
  /** The cell holds a current claim that is not in force at the read's world
   * time — a lapsed lease or a future plan. Time eligibility is never a stored
   * state, so this reason names time rather than a state and `emptiedByState`
   * is absent. */
  NotInForce = 2,
  /** A reason this build cannot name; the surrounding frame still decodes. */
}

/**
 * How an answer's shape came to be the shape it is.
 *
 * A requested shape is honoured, refused, or displaced by the truth state with
 * that state named — never approximated, and never silently. A refusal is an
 * error response and so never appears here.
 */
/** Whether a `Passages` recall found anything that answers its cue. Each
 * memory's `confidence` is judged against the space's own statistics with one
 * half as its decision point; this is the answer-level verdict. */
/** A part of the read pipeline a recall answered without. */
export enum RecallDegradedWire {
  /** The cue has no eligible cached query vector. Recall uses local term,
   * entity and structured matches without the semantic lane. */
  SemanticUnavailable = 0,
  /** The graph walk of a chain of relations stopped at the deadline before
   * its last relation: the frame's paths include partial ones marked
   * `deadline`. A recall that also lost semantic information reports that
   * marker instead. */
  GraphWalk = 1,
  /** The semantic lane stopped at the end of its share of the deadline after
   * scoring part of the space: a memory it did not reach can be missing from
   * the answer. Every returned memory's rank and score are exact. Reported over
   * `SemanticApproximate` and `GraphWalk`. */
  SemanticPartial = 2,
  /** The semantic lane's candidates came from the space's approximate index: a
   * memory the index did not offer can be missing from the answer. Every
   * returned memory was re-read and re-scored exactly. Reported over
   * `GraphWalk`. */
  SemanticApproximate = 3,
  /** Binding the cue's subject slots against the space's inventory stopped at
   * its share of the deadline or its work allowance before every slot was
   * bound: a memory reached only through an unbound slot can be missing from
   * the answer. Every returned memory's rank and score are exact. Reported over
   * `SemanticApproximate` and `GraphWalk`. */
  SlotsPartial = 4,
}

export enum RecallRelevanceWire {
  /** Not judged: a cell, event or scalar answer, or a space whose answered
   * questions measured no cosine populations while no hit held term or
   * structured evidence. The memories are returned as ranked. */
  Unjudged = 0,
  /** At least one returned memory's `confidence` reaches one half. */
  Matched = 1,
  /** Nothing in the space answers the cue; `memories` is empty. */
  NoMatch = 2,
}

/** The outcome of a recall's premise check. */
export enum PremiseStateWire {
  /** A matching fact has a named entity as its subject, bound by a declared
   * or model-derived resolution. */
  Supported = 1,
  /** A stored claim excludes the premise; `contradiction` says how. The
   * absence of the named subject's claims never contradicts it. */
  Contradicted = 2,
  /** The memories read are settled and no fact matched the cue. A commitment
   * (an intent, an arrangement, a duty or a permission) never supports a
   * premise: a premise held only as an intent has no evidence. */
  NoEvidence = 3,
  /** The answering memories hold facts that affirm the premise and facts that
   * deny it, and nothing orders them in time. Every hit holding one of them
   * carries `RecallHitFlags.Contested`. An intent and an actual fact never
   * contest. */
  Contested = 4,
  /** Nothing bound supports or contradicts the premise, and the memories read
   * cannot show that nothing matches; `unknown` says why. Not a "no": it is
   * neither `NoEvidence` nor `Contradicted`. */
  Unknown = 5,
}

/** What contradicts a premise. */
export enum PremiseContradictionWire {
  /** Another subject, and no named one, holds the thing the cue asks about
   * under a relation the schema declares to hold for one subject per object,
   * a relation type of cardinality one-to-one or one-to-many ("Is Dr. Lee
   * Bob's primary physician?" when Dr. Kim is, one per patient); `found`
   * names it. */
  OtherSubject = 1,
  /** The named subject holds the asked relation with another value, and the
   * relation holds one value at a time ("Is Maria's dose 20 mg?" when it is
   * 10 mg). */
  Value = 2,
  /** The named subjects' own claims deny the premise in more memories than
   * affirm it. */
  Denied = 3,
}

/** Why a premise could not be judged. */
export enum PremiseUnknownWire {
  /** A memory read states a matching fact whose subject no reference
   * resolved ("she adopted the dog", nothing naming her). */
  Unresolved = 1,
  /** A memory read ranking above every settled one has not finished
   * extraction. */
  ExtractionPending = 2,
  /** A memory read ranking above every settled one failed extraction. */
  ExtractionFailed = 3,
  /** A memory read ranking above every settled one could not be read. */
  ReadFault = 4,
  /** No named subject holds a matching fact and other subjects do, under no
   * relation that excludes the named one ("Did Bob adopt the dog?" when Alice
   * did); `found` names them. */
  OtherHolder = 5,
}

/** Whether a memory's claims could be read as complete. */
export enum PremiseExtractionWire {
  /** Extraction ended: every claim of the memory is stored. */
  Settled = 1,
  /** Extraction has not ended, or no pipeline is recorded. */
  Pending = 2,
  /** Extraction failed: claims may be missing. */
  Failed = 3,
  /** The memory's claims or assertions could not be read. */
  ReadFault = 4,
}

/** How a claim's subject was decided, as the memory's assertion records it:
 * declared by the source context, named or resolved by the composer
 * (model-derived; `label` null when the role carries no reference label), or
 * unrecorded (the claim was written directly or projected from another
 * memory). */
export type PremiseBasisWire =
  | { basis: "declared"; agent: DeclaredAgentView }
  | { basis: "composer"; label: ReferenceLabelView | null }
  | { basis: "unrecorded" };

/** One claim a premise judgement rests on. */
export interface PremiseClaimWire {
  statement: WireUuid;
  /** The memory evidencing the claim. */
  memory: bigint;
  /** The entity the claim binds as its subject. */
  subject: WireUuid;
  basis: PremiseBasisWire;
}

/** One memory a premise judgement read. */
export interface PremiseMemoryWire {
  memory: bigint;
  extraction: PremiseExtractionWire;
  /** The memory's facts bearing on the premise whose subject no reference
   * resolved; never evidence. */
  unresolved: number;
}

/** The read-time bits of a recalled memory's `flags` a recall decides; the
 * stored bits (`ACTIVE = 0x1`, `HARD_FORGOTTEN = 0x2`, `PINNED = 0x4`) come
 * from the memory row. */
export const RecallHitFlags = {
  /** Every claim the memory evidences was withdrawn by an operation. */
  Stale: 1 << 3,
  /** The memory evidences a claim in a contested state, or a fact in an
   * unordered conflict over the cue's premise (`PremiseStateWire.Contested`). */
  Contested: 1 << 4,
} as const;

/** Whether a passage recall's evidence holds the cue's premise, judged by
 * entity ids: the entities the cue names against the subjects of the facts
 * that matched it, with the claims and memories the judgement rests on. */
export interface PremiseWire {
  state: PremiseStateWire;
  /** The entities the cue names, as the recall resolved them. */
  asked: WireUuid[];
  /** For `Supported`, the named entities that hold a matching fact; for
   * `Contradicted` by another subject, the other subjects that hold the fact
   * the cue asks about; for `Contested`, the entities whose facts disagree;
   * empty otherwise. */
  found: WireUuid[];
  /** What contradicts the premise; present exactly when `state` is
   * `Contradicted`. */
  contradiction?: PremiseContradictionWire;
  /** Why the premise could not be judged; present exactly when `state` is
   * `Unknown`. */
  unknown?: PremiseUnknownWire;
  /** The claims the judgement rests on, each with how its subject was
   * decided. Empty for `NoEvidence` and `Unknown`. */
  claims: PremiseClaimWire[];
  /** Each memory the judgement read, strongest first. */
  memories: PremiseMemoryWire[];
}

function encodePremiseBasis(basis: PremiseBasisWire): Map<string, unknown> {
  switch (basis.basis) {
    case "declared":
      return new Map<string, unknown>([
        ["basis", basis.basis],
        ["agent", basis.agent],
      ]);
    case "composer":
      return new Map<string, unknown>([
        ["basis", basis.basis],
        ["label", basis.label],
      ]);
    case "unrecorded":
      return new Map<string, unknown>([["basis", basis.basis]]);
  }
}

function decodePremiseBasis(value: unknown): PremiseBasisWire {
  const basis = asStr(field(asMap(value), "basis"));
  switch (basis) {
    case "declared": {
      const m = closedMap(value, ["basis", "agent"]);
      return { basis, agent: asTextEnum(field(m, "agent"), declaredAgents) };
    }
    case "composer": {
      const m = closedMap(value, ["basis", "label"]);
      return {
        basis,
        label: asOpt(field(m, "label"), (label) => asTextEnum(label, referenceLabels)),
      };
    }
    case "unrecorded":
      closedMap(value, ["basis"]);
      return { basis };
    default:
      throw new CborError("unknown premise basis");
  }
}

function encodePremise(premise: PremiseWire): Map<string, unknown> {
  const map = new Map<string, unknown>([
    ["state", premise.state],
    ["asked", premise.asked.map(asUuidBytes)],
    ["found", premise.found.map(asUuidBytes)],
  ]);
  setOptional(map, "contradiction", premise.contradiction, (kind) => kind);
  setOptional(map, "unknown", premise.unknown, (reason) => reason);
  map.set(
    "claims",
    premise.claims.map(
      (claim) =>
        new Map<string, unknown>([
          ["statement", asUuidBytes(claim.statement)],
          ["memory", claim.memory],
          ["subject", asUuidBytes(claim.subject)],
          ["basis", encodePremiseBasis(claim.basis)],
        ]),
    ),
  );
  map.set(
    "memories",
    premise.memories.map(
      (memory) =>
        new Map<string, unknown>([
          ["memory", memory.memory],
          ["extraction", memory.extraction],
          ["unresolved", memory.unresolved],
        ]),
    ),
  );
  return map;
}

function decodePremiseClaim(value: unknown): PremiseClaimWire {
  const m = closedMap(value, ["statement", "memory", "subject", "basis"]);
  return {
    statement: asUuidBytes(field(m, "statement")),
    memory: asU128(field(m, "memory")),
    subject: asUuidBytes(field(m, "subject")),
    basis: decodePremiseBasis(field(m, "basis")),
  };
}

function decodePremiseMemory(value: unknown): PremiseMemoryWire {
  const m = closedMap(value, ["memory", "extraction", "unresolved"]);
  return {
    memory: asU128(field(m, "memory")),
    extraction: asWireEnum(field(m, "extraction"), PremiseExtractionWire) as PremiseExtractionWire,
    unresolved: asU32(field(m, "unresolved")),
  };
}

function decodePremise(value: unknown): PremiseWire {
  const m = closedMap(value, [
    "state",
    "asked",
    "found",
    "contradiction",
    "unknown",
    "claims",
    "memories",
  ]);
  const state = asWireEnum(field(m, "state"), PremiseStateWire) as PremiseStateWire;
  const contradiction = asOpt(
    m.get("contradiction"),
    (kind) => asWireEnum(kind, PremiseContradictionWire) as PremiseContradictionWire,
  );
  const unknown = asOpt(
    m.get("unknown"),
    (reason) => asWireEnum(reason, PremiseUnknownWire) as PremiseUnknownWire,
  );
  if ((contradiction != null) !== (state === PremiseStateWire.Contradicted)) {
    throw new CborError("a premise carries a contradiction exactly when it is contradicted");
  }
  if ((unknown != null) !== (state === PremiseStateWire.Unknown)) {
    throw new CborError("a premise carries an unknown reason exactly when it is unknown");
  }
  return {
    state,
    asked: asArray(field(m, "asked")).map(asUuidBytes),
    found: asArray(field(m, "found")).map(asUuidBytes),
    ...(contradiction != null ? { contradiction } : {}),
    ...(unknown != null ? { unknown } : {}),
    claims: asArray(field(m, "claims")).map(decodePremiseClaim),
    memories: asArray(field(m, "memories")).map(decodePremiseMemory),
  };
}

export enum ShapeDispositionWire {
  /** The caller declared no `want`, so the shape is `Passages` by the omission
   * rule and not by anything the engine worked out about the cue. A declared
   * cell does not change this: choosing a shape from the cell when the caller
   * declared none would be the engine deriving a shape. */
  NotDeclared = 0,
  /** The caller's `want` was delivered as asked. */
  Honoured = 1,
  /** The caller's `want` was displaced by the truth state, and `shape` names
   * the state that displaced it — asked `Singular`, state `Contested`,
   * answered `Contested`. */
  Displaced = 2,
  /** A disposition this build cannot name; the surrounding frame still
   * decodes. */
}

/**
 * The `(subject, predicate)` cell a caller declares a question to be about.
 *
 * Both halves or neither: the cell index is keyed on the pair and addressable
 * by the pair alone, so half a declaration addresses nothing. The caller
 * decides *which* cell and the engine decides its *value* — a candidate ranked
 * first does not win on that account.
 *
 * A kind is deliberately absent. A kind is a row filter and never a key column,
 * and one cell may hold rows of several kinds; putting one in the address would
 * make a declared cell unaddressable.
 */
export interface ResolvedCell {
  /** The subject's resolved entity id. 16 zero bytes declares no subject, which
   * leaves the cell unaddressed. */
  subject: WireUuid;
  /** The canonical `"namespace:name"` predicate qname. Empty declares no
   * predicate, which leaves the cell unaddressed. */
  predicate: string;
}

/**
 * Whether this declaration addresses a cell at all. A pair missing either half
 * addresses nothing, and a claim shape asked for against it is refused.
 */
export function cellAddressesACell(cell: ResolvedCell): boolean {
  return cell.predicate.length > 0 && cell.subject.some((b) => b !== 0);
}

function encodeResolvedCell(c: ResolvedCell): Map<string, unknown> {
  return new Map<string, unknown>([
    ["subject", c.subject],
    ["predicate", c.predicate],
  ]);
}

function decodeResolvedCell(value: unknown): ResolvedCell {
  const m = asMap(value);
  return {
    subject: asUuidBytes(field(m, "subject")),
    predicate: asStr(field(m, "predicate")),
  };
}

/**
 * One claim in a shaped answer — the value the cell index returned, not a
 * memory that mentions it.
 *
 * Subject and predicate are not repeated here: every claim in one answer comes
 * from the one cell the frame echoes in {@link RecallResponseFrame.cell}.
 */
export interface ClaimView {
  /** The claim's statement id — the handle `STATEMENT_SUPERSEDE`,
   * `STATEMENT_RETRACT`, `STATEMENT_VOID` and `STATEMENT_RESOLVE_CONFLICT`
   * name, so a contested answer is addressable by the operation that closes
   * it. */
  statementId: WireUuid;
  /** Rendered object: the entity's canonical name for an entity object, the
   * formatted scalar for a literal. */
  objectLabel: string;
  /** The object's entity id when the object **is** an entity; `null` for a
   * literal. `objectLabel` alone cannot answer "is this an entity?", and
   * guessing from the label invents links for a literal whose text happens to
   * equal an entity's name. */
  objectEntityId: WireUuid | null;
  /** The typed literal the claim states — a `Time` (`"T09:30"`), text, an
   * amount — so a caller compares values by type, never by the label; absent
   * for an entity object. */
  objectValue?: StatementValueWire | null;
  /** The claim's stored state. `Contested` on every claim of a contested cell;
   * `Current` on a `Singular` or `Set` member. */
  state: ClaimStateWire;
  /** Whether the source affirms the value or denies it. A `negative` claim
   * says what the subject does not hold: it is never a value of its cell, so
   * render it as "not X" or hide it, never as the value held. */
  polarity: AssertionPolarity;
  /** The claim's trust tier: `0` Reported, `1` Observed, `2` Asserted, `3`
   * Curated. Every operation that moves a claim's currency requires the highest
   * tier present in the cell, so a caller reads these to know whether it may
   * close a contest at all. */
  tier: number;
  /** Reported, and it decides nothing. Confidence is not a rung of the
   * resolution ladder: letting it arbitrate would mean the party that writes
   * most often wins. */
  confidence: number;
  /** Start of the claim's world-time validity window; `0` when unbounded. */
  validFromUnixNanos: bigint;
  /** End of the claim's world-time validity window, exclusive. `0` when the
   * claim has no end. A claim whose end is in the past is still `Current` and
   * merely not in force, which answers `Empty` with reason `NotInForce` rather
   * than naming a state. */
  validToUnixNanos: bigint;
  /** The memories this claim cites. A caller checks these against
   * {@link RecallResponseFrame.memories} to see which of them the answer could
   * not show; `evidenceComplete` is the engine's own verdict on the same
   * question. */
  evidence: bigint[];
}

function encodeClaimView(c: ClaimView): Map<string, unknown> {
  return new Map<string, unknown>([
    ["statement_id", c.statementId],
    ["object_label", c.objectLabel],
    ["object_entity_id", c.objectEntityId],
    ...optionalField("object_value", c.objectValue, encodeStatementValue),
    ["state", c.state],
    ["polarity", c.polarity],
    ["tier", c.tier],
    ["confidence", f32(c.confidence)],
    ["valid_from_unix_nanos", c.validFromUnixNanos],
    ["valid_to_unix_nanos", c.validToUnixNanos],
    ["evidence", c.evidence.map((id) => id)],
  ]);
}

function decodeClaimView(value: unknown): ClaimView {
  const m = asMap(value);
  return {
    statementId: asUuidBytes(field(m, "statement_id")),
    objectLabel: asStr(field(m, "object_label")),
    objectEntityId: asOptUuidBytes(field(m, "object_entity_id")),
    ...(m.has("object_value")
      ? { objectValue: asOpt(m.get("object_value"), decodeStatementValue) }
      : {}),
    state: m.has("state")
      ? (asWireEnum(field(m, "state"), ClaimStateWire) as ClaimStateWire)
      : ClaimStateWire.Unspecified,
    polarity: asTextEnum(field(m, "polarity"), assertionPolarities),
    tier: asU8(field(m, "tier")),
    confidence: asFloat(field(m, "confidence")),
    validFromUnixNanos: asU64(field(m, "valid_from_unix_nanos")),
    validToUnixNanos: asU64(field(m, "valid_to_unix_nanos")),
    evidence: asArray(field(m, "evidence")).map(asU128),
  };
}

/** Native scope tags. RECALL accepts Space (brain-db/crates/brain-ops/src/handlers/recall.rs:133). */
export type RecallScopeWire = "Space" | "Namespace";

/** RECALL (`0x0021`): retrieve memories by cue, with subject, filters (kind/session/confidence/salience/time), and graph/text toggles. */
export interface RecallRequest {
  cueText: string;
  subjectName: string;
  maxResults: number;
  confidenceThreshold: number;
  sessionFilter: bigint[] | null;
  ageBoundUnixNanos: bigint | null;
  asOfRecordTimeUnixNanos: bigint | null;
  kinds?: MemoryKindWire[];
  speaker?: string;
  entity?: WireUuid;
  state?: MemoryListState;
  salienceFloor: number;
  includeEdges: boolean;
  includeGraph: boolean;
  includeText: boolean;
  txnId: WireUuid | null;
  /** Opt-in per-stage read-pipeline trace. When `true`, the final RECALL_RESP
   * frame carries a populated `trace: RecallTrace`; when `false` (the default)
   * the response field is absent and the read pays nothing. Always present on
   * the wire (the server tolerates its absence, defaulting to `false`). */
  trace: boolean;
  /** Effective identity this recall runs as. `null` (CBOR-omitted) runs as
   * the connection's own key-bound identity. */
  actAs?: ActAs | null;
  /** Effective-space scope. Defaults to Space. */
  scope: RecallScopeWire;
  /**
   * The shape the caller asks the answer to take.
   *
   * Honoured, refused, or displaced by the truth state with that state named —
   * never approximated, and never silently. `null` (the common case,
   * CBOR-omitted) declares no shape and resolves to `Passages`, which the
   * response reports as not-declared rather than as an inference: the engine
   * never derives a shape from the cue.
   *
   * `Singular` or `Set` asked for with no {@link resolvedCell} is refused
   * `InvalidArgument`, with `Passages` named as the alternative — answering
   * `Passages` instead would be an approximation of the shape the caller asked
   * for.
   */
  want?: WantWire | null;
  /**
   * The `(subject, predicate)` cell the question is about, declared by the
   * caller.
   *
   * This is the truth-side address: resolution reads the cell index by lookup,
   * so the pair names the claim whose value is the answer. `null`
   * (CBOR-omitted) declares no cell, and then no claim shape is reachable — the
   * answer is `Passages`, the honest shape for a question the engine could not
   * locate.
   *
   * Distinct from {@link subjectName}, which seeds a rank lane and never
   * addresses a cell.
   */
  resolvedCell?: ResolvedCell | null;
  /** Keyset cursor into a `Set` answer's claims: empty on the first page, then
   * the `claimsNextCursor` the previous response carried. A `Set` is complete
   * and paged, never cut by a candidate bound, and {@link maxResults} bounds
   * the page. */
  claimsCursor: Uint8Array;
  eventOperator?: EventOperator | null;
  /** When the asked-about memories were said; see {@link RecallTimeWindowWire}.
   * `null` (CBOR-omitted) still reads numeric dates the cue writes with a
   * year. */
  timeWindow?: RecallTimeWindowWire | null;
}

/**
 * When the memories a RECALL asks about were said, in one of two forms.
 *
 * - **Range**: `fromUnixNanos` (inclusive) and/or `untilUnixNanos`
 *   (exclusive), with no `referenceUnixNanos`. The window is exactly this
 *   range; numeric dates in the cue are not read.
 * - **Reference**: only `referenceUnixNanos`, the instant the question is asked
 *   at. The window is formed from the numeric dates the cue writes, and a date
 *   written without a year is placed at its latest occurrence on or before the
 *   reference.
 *
 * The window raises the memories said inside it in the ranking and never
 * removes a memory. Brain refuses `InvalidArgument` a window naming neither
 * form, both forms, or a `fromUnixNanos` not before `untilUnixNanos`. Each
 * bound is a signed Unix-nanosecond instant; an unset bound is omitted.
 */
export interface RecallTimeWindowWire {
  fromUnixNanos?: bigint | null;
  untilUnixNanos?: bigint | null;
  referenceUnixNanos?: bigint | null;
}

/** Memories said in `[from, until)`; either end may be open (`null`). */
export function recallTimeWindowRange(
  fromUnixNanos: bigint | null,
  untilUnixNanos: bigint | null,
): RecallTimeWindowWire {
  return { fromUnixNanos, untilUnixNanos, referenceUnixNanos: null };
}

/** The window the cue's own dates name, read as asked at `referenceUnixNanos`. */
export function recallTimeWindowReference(referenceUnixNanos: bigint): RecallTimeWindowWire {
  return { fromUnixNanos: null, untilUnixNanos: null, referenceUnixNanos };
}

const I64_MIN = -(1n << 63n);
const I64_MAX = (1n << 63n) - 1n;

function checkedI64(value: bigint): bigint {
  if (value < I64_MIN || value > I64_MAX) throw new CborError("time_window bound is not an i64");
  return value;
}

function encodeRecallTimeWindow(window: RecallTimeWindowWire): Map<string, unknown> {
  const map = new Map<string, unknown>();
  setOptional(map, "from_unix_nanos", window.fromUnixNanos, checkedI64);
  setOptional(map, "until_unix_nanos", window.untilUnixNanos, checkedI64);
  setOptional(map, "reference_unix_nanos", window.referenceUnixNanos, checkedI64);
  return map;
}

function decodeRecallTimeWindow(value: unknown): RecallTimeWindowWire {
  const m = closedMap(value, ["from_unix_nanos", "until_unix_nanos", "reference_unix_nanos"]);
  return {
    fromUnixNanos: asOpt(m.get("from_unix_nanos"), asI64),
    untilUnixNanos: asOpt(m.get("until_unix_nanos"), asI64),
    referenceUnixNanos: asOpt(m.get("reference_unix_nanos"), asI64),
  };
}

/** Encode a RECALL (`0x0021`) request. `trace` precedes `act_as`; the shape
 *  declaration (`scope`, `want`, `resolved_cell`, `claims_cursor`) follows it. */
export function encodeRecall(p: RecallRequest): Uint8Array {
  const map = requestMapWithActAs(
    [
      ["cue_text", p.cueText],
      ["subject_name", p.subjectName],
      ["max_results", p.maxResults],
      ["confidence_threshold", f32(p.confidenceThreshold)],
      ["session_filter", p.sessionFilter === null ? null : p.sessionFilter],
      ["age_bound_unix_nanos", p.ageBoundUnixNanos],
      ["as_of_record_time_unix_nanos", p.asOfRecordTimeUnixNanos],
      ["kinds", p.kinds ?? []],
      ...(p.speaker == null ? [] : [["speaker", p.speaker] as [string, unknown]]),
      ...(p.entity == null ? [] : [["entity", p.entity] as [string, unknown]]),
      ["state", p.state ?? "current"],
      ["salience_floor", f32(p.salienceFloor)],
      ["include_edges", p.includeEdges],
      ["include_graph", p.includeGraph],
      ["include_text", p.includeText],
      ["txn_id", p.txnId],
      ["trace", p.trace ?? false],
    ],
    p.actAs,
  );
  // `scope` follows `act_as`, always present (never skipped).
  map.set("scope", p.scope ?? "Space");
  // `want` and `resolved_cell` are omitted when undeclared — the server reads
  // absence as "no shape asked for", which is not the same as asking for
  // `Passages`.
  if (p.want != null) map.set("want", p.want);
  if (p.resolvedCell != null) map.set("resolved_cell", encodeResolvedCell(p.resolvedCell));
  // `claims_cursor` is `Vec<u8>` without serde_bytes server-side → a CBOR array
  // of ints, not a byte string, and always present.
  map.set("claims_cursor", Array.from(p.claimsCursor ?? new Uint8Array()));
  setOptional(map, "event_operator", p.eventOperator, encodeEventOperator);
  setOptional(map, "time_window", p.timeWindow, encodeRecallTimeWindow);
  return toCbor(map);
}

/** Decode a RECALL (`0x0021`) request payload. */
export function decodeRecall(bytes: Uint8Array): RecallRequest {
  const m = closedMap(fromCbor(bytes), [
    "cue_text",
    "subject_name",
    "max_results",
    "confidence_threshold",
    "session_filter",
    "age_bound_unix_nanos",
    "as_of_record_time_unix_nanos",
    "kinds",
    "speaker",
    "entity",
    "state",
    "salience_floor",
    "include_edges",
    "include_graph",
    "include_text",
    "txn_id",
    "trace",
    "act_as",
    "scope",
    "want",
    "resolved_cell",
    "claims_cursor",
    "event_operator",
    "time_window",
  ]);
  return {
    cueText: asStr(field(m, "cue_text")),
    subjectName: asStr(field(m, "subject_name")),
    maxResults: asU32(field(m, "max_results")),
    confidenceThreshold: asFloat(field(m, "confidence_threshold")),
    sessionFilter: asOpt(field(m, "session_filter"), (v) => asArray(v).map(asU64)),
    ageBoundUnixNanos: asOpt(field(m, "age_bound_unix_nanos"), asU64),
    asOfRecordTimeUnixNanos: asOpt(field(m, "as_of_record_time_unix_nanos"), asU64),
    kinds: m.has("kinds") ? asArray(field(m, "kinds")).map(decodeKind) : [],
    ...(m.get("speaker") != null ? { speaker: asStr(field(m, "speaker")) } : {}),
    ...(m.get("entity") != null ? { entity: asUuidBytes(field(m, "entity")) } : {}),
    state: m.has("state") ? decodeMemoryListState(field(m, "state")) : "current",
    salienceFloor: asFloat(field(m, "salience_floor")),
    includeEdges: asBool(field(m, "include_edges")),
    includeGraph: m.has("include_graph") ? asBool(field(m, "include_graph")) : true,
    includeText: asBool(field(m, "include_text")),
    txnId: asOptUuidBytes(field(m, "txn_id")),
    trace: m.has("trace") ? asBool(field(m, "trace")) : false,
    actAs: decodeOptActAs(m),
    scope: m.has("scope") ? asTextVariant(field(m, "scope"), ["Space", "Namespace"]) : "Space",
    want: m.has("want")
      ? (asOpt(field(m, "want"), (v) => asWireEnum(v, WantWire)) as WantWire | null)
      : null,
    resolvedCell: m.has("resolved_cell")
      ? asOpt(field(m, "resolved_cell"), decodeResolvedCell)
      : null,
    claimsCursor: m.has("claims_cursor")
      ? decodeByteArray(field(m, "claims_cursor"))
      : new Uint8Array(),
    eventOperator: asOpt(m.get("event_operator"), decodeEventOperator),
    timeWindow: asOpt(m.get("time_window"), decodeRecallTimeWindow),
  };
}

/** A memory's outgoing edge as returned in a recall hit: target, kind, and weight. */
export interface EdgeView {
  target: bigint;
  kind: EdgeKindWire;
  weight: number;
}

/** A graph-enrichment entity node attached to a recall hit: id, display name, and type qname. */
export interface EnrichedEntity {
  id: Uint8Array;
  /** The entity's display name, or `null` when every subject who named it has
   * been erased and no readable spelling is left. A hit with an unnamed entity
   * is still a hit: `id` and `typeQname` still identify it. Always present on
   * the wire, as an explicit CBOR null. */
  name: string | null;
  typeQname: string;
}

/** A graph-enrichment statement attached to a recall hit: subject/predicate/object labels and confidence. */
export interface EnrichedStatement {
  id: Uint8Array;
  /** The subject's display name, or `null` when every subject who named that
   * entity has been erased and no readable spelling is left. Always present on
   * the wire, as an explicit CBOR null. */
  subjectName: string | null;
  predicate: string;
  /** The object rendered for display: a literal's text, or an entity object's
   * name. `null` only for an entity object whose every naming subject has been
   * erased — a literal always has its text. Always present on the wire, as an
   * explicit CBOR null. */
  objectLabel: string | null;
  /** The object's entity id when the object IS an entity; `null` for a
   * literal value. `objectLabel` alone cannot answer "is this an entity?" —
   * it stringifies both cases — so a consumer had to guess by matching the
   * label against known entity names, and that guess is wrong exactly when a
   * literal's text equals an entity's name. Absent from the wire map means
   * "no entity object". */
  objectEntityId: Uint8Array | null;
  confidence: number;
  /** Whether the source affirms the statement or denies it. A `negative`
   * statement says what its subject does not hold. */
  polarity: AssertionPolarity;
  /** When the statement's EVENT happened, in unix nanos — the reified Time
   * slot of an Event-kind statement. `null` when the statement has no event
   * time (and then absent from the wire map). */
  eventAtUnixNanos: bigint | null;
}

/** A graph-enrichment relation attached to a recall hit: from-name, predicate, to-name. */
export interface EnrichedRelation {
  /** The source endpoint's display name, or `null` when every subject who
   * named that entity has been erased. The edge is still real. Always present
   * on the wire, as an explicit CBOR null. */
  fromName: string | null;
  predicate: string;
  /** The target endpoint's display name, or `null` when every subject who
   * named that entity has been erased. The edge is still real. Always present
   * on the wire, as an explicit CBOR null. */
  toName: string | null;
  polarity: Polarity;
  modality: Modality;
}

/** The typed-graph neighborhood optionally attached to a recall hit (entities, statements, relations). */
export interface GraphEnrichment {
  entities: EnrichedEntity[];
  statements: EnrichedStatement[];
  relations: EnrichedRelation[];
}

function encodeEdgeView(e: EdgeView): Map<string, unknown> {
  return new Map<string, unknown>([
    ["target", e.target],
    ["kind", e.kind],
    ["weight", f32(e.weight)],
  ]);
}

function encodeGraph(g: GraphEnrichment): Map<string, unknown> {
  return new Map<string, unknown>([
    [
      "entities",
      g.entities.map(
        (e) =>
          new Map<string, unknown>([
            ["id", e.id],
            ["name", e.name],
            ["type_qname", e.typeQname],
          ]),
      ),
    ],
    [
      "statements",
      g.statements.map((s) => {
        const sm = new Map<string, unknown>([
          ["id", s.id],
          ["subject_name", s.subjectName],
          ["predicate", s.predicate],
          ["object_label", s.objectLabel],
          ["confidence", f32(s.confidence)],
          ["polarity", s.polarity],
        ]);
        if (s.eventAtUnixNanos != null) sm.set("event_at_unix_nanos", s.eventAtUnixNanos);
        // Omitted when null, matching the server's `skip_serializing_if`: a
        // literal object carries no entity id at all rather than a null one.
        if (s.objectEntityId != null) sm.set("object_entity_id", s.objectEntityId);
        return sm;
      }),
    ],
    [
      "relations",
      g.relations.map(
        (r) =>
          new Map<string, unknown>([
            ["from_name", r.fromName],
            ["predicate", r.predicate],
            ["to_name", r.toName],
            ["polarity", r.polarity],
            ["modality", r.modality],
          ]),
      ),
    ],
  ]);
}

// ---------------------------------------------------------------------------
// Recall evidence: the claims a hit evidences and the sets a frame
// aggregates per holder. A hit's claims, a claim's listed sources, a value's
// classes and a frame's paths are capped, and decoding refuses a frame over a
// cap. A set's members and occurrences have no count cap: the server lists them
// while they fit the response's encoded byte budget, marks the rest truncated,
// and decoding checks that each total covers what is listed. An occurrence
// quote is at most 160 UTF-8 bytes. The frame size bounds what is buffered.
// ---------------------------------------------------------------------------

/** Most claims one recalled memory carries. */
export const MAX_HIT_CLAIMS = 6;
/** Most citing memories a claim lists; {@link ClaimSources.count} keeps the rest. */
export const MAX_LISTED_CLAIM_SOURCES = 3;
/** Most entity classes an entity value carries. */
export const MAX_VALUE_CLASSES = 2;
/** Longest occurrence quote, in UTF-8 bytes. */
export const MAX_OCCURRENCE_QUOTE_BYTES = 160;
/** Most graph paths one recall frame carries. */
export const MAX_PATHS = 6;
/** Most relations one graph path crosses. */
export const MAX_PATH_EDGES = 8;
/** Most evidence memories one path edge lists. */
export const MAX_EDGE_MEMORIES = 2;

const propertyCardinalities = ["one", "many"] as const;
const claimCurrencies = ["current", "ended", "superseded", "contested"] as const;
const setReadingKinds = ["relation", "relation_of", "class", "holds"] as const;
const memberRoles = ["object", "subject"] as const;
const setTruncations = ["budget", "deadline"] as const;
const recallTraceEvidenceParts = ["claims", "sets"] as const;

/** How many current values a property holds. */
export type PropertyCardinality = (typeof propertyCardinalities)[number];
/** Whether a claim reports an event or a state. */
export type ClaimKind = AssertionKind;
/** Whether a claim is in force when the recall runs: `ended` when its
 * validity window closed, `superseded` when a later claim in its cell
 * displaced it, `contested` when its cell is disputed and no claim in it is
 * current. */
export type ClaimCurrency = (typeof claimCurrencies)[number];
/** How the span bound: `relation` with the holder as subject, `relation_of`
 * with the holder as object, `class` for values of one entity class, or
 * `holds` for everything the holder holds. */
export type SetReadingKindWire = (typeof setReadingKinds)[number];
/** Which end of the claim the member occupies: `object` when the holder
 * has the member, or `subject` when the holder is the object. */
export type MemberRoleWire = (typeof memberRoles)[number];
/** Why members or occurrences were shortened. With `budget`, the set total
 * is exact. With `deadline`, it is a lower bound. A deadline takes precedence. */
export type SetTruncationWire = (typeof setTruncations)[number];

/** A part of a recall frame's evidence: the structured claims on the hits, or
 * the frame's sets. */
export type RecallTraceEvidencePart = (typeof recallTraceEvidenceParts)[number];

/** An entity a claim or set names. */
export interface EntityRef {
  /** 16-byte entity id (CBOR byte string). */
  id: WireUuid;
  /** The entity's canonical name; `null` when it is unnamed. */
  name: string | null;
  /** The entity's open, coarse kind (`person`, `place`, `thing`, or a user
   * label); `null` when no labelled evidence created it. */
  kind: string | null;
}

/** What kind of relation a claim states: the holder has, owns or keeps the
 * value (`holding`); a property of the holder with one value at a time or many
 * (`property`); a coined predicate sense (`sense`); or a predicate the space's
 * schema declares (`declared`). */
export type RelationClass =
  | { kind: "holding" }
  | { kind: "property"; cardinality: PropertyCardinality }
  | { kind: "sense" }
  | { kind: "declared" };

/** The relation a claim states. */
export interface ClaimRelation {
  /** The relation's display label. */
  label: string;
  class: RelationClass;
}

/** The value a claim states: a resolved entity and its classes (`dog`,
 * `tournament`); text as written; an exact decimal amount, or the range
 * `value..=high`, in `unit`; or a stated time in its ISO 8601 / EDTF form. */
export type ClaimValue =
  | { kind: "entity"; entity: EntityRef; classes: string[] }
  | { kind: "literal"; text: string }
  | { kind: "quantity"; value: string; high: string | null; unit: string | null }
  | { kind: "time"; stated: string };

/** One memory that cites a claim. */
export interface ClaimSource {
  memoryId: bigint;
  sessionOrdinal: bigint | null;
}

/** How many memories cite a claim, with the first of them listed: exactly
 * `min(count, MAX_LISTED_CLAIM_SOURCES)` sources. */
export interface ClaimSources {
  count: number;
  first: ClaimSource[];
}

/** The clock a projected assertion interval applies to. */
const assertionTimeAxes = ["occurred", "valid", "recorded"] as const;
export type AssertionTimeAxis = (typeof assertionTimeAxes)[number];

/** The inclusive lower and exclusive upper bounds of a projected interval. */
export interface AssertionTimeBounds {
  start: AssertionTimeBound;
  end: AssertionTimeBound;
}

/** What positions a projected interval on its clock: nothing (`absolute`),
 * the source's creation or record time when known, or another assertion of
 * the same memory by ordinal. */
export type AssertionTimeAnchor =
  | { kind: "absolute" }
  | { kind: "source_created" | "source_recorded"; point: TimePoint | null }
  | { kind: "assertion"; ordinal: number; relation: AnchorRelation };

/** An assertion's time on one clock: unknown, or a stated interval. */
export type ProjectedAssertionTime =
  | { kind: "unknown"; axis: AssertionTimeAxis }
  | {
      kind: "stated";
      axis: AssertionTimeAxis;
      bounds: AssertionTimeBounds;
      precision: TimePrecision;
      approximate: boolean;
      anchor: AssertionTimeAnchor;
    };

/** The interval one supporting assertion states, and where its source cites it. */
export interface CitedAssertionTime {
  assertionId: AssertionId;
  /** The half-open byte range of the assertion in its source text. */
  citation: Span;
  time: ProjectedAssertionTime;
  recordedAtUnixNanos: bigint;
}

function encodeAssertionTimeAnchor(anchor: AssertionTimeAnchor): unknown {
  switch (anchor.kind) {
    case "absolute":
      return "absolute";
    case "source_created":
    case "source_recorded":
      return tagged(anchor.kind, encodeNullable(anchor.point, encodeTimePoint));
    case "assertion":
      return tagged(
        "assertion",
        new Map<string, unknown>([
          ["ordinal", anchor.ordinal],
          ["relation", anchor.relation],
        ]),
      );
  }
}

function decodeAssertionTimeAnchor(value: unknown): AssertionTimeAnchor {
  if (value === "absolute") return { kind: "absolute" };
  const [kind, raw] = asTagged(value);
  switch (kind) {
    case "source_created":
    case "source_recorded":
      return { kind, point: asOpt(raw, decodeTimePoint) };
    case "assertion": {
      const m = closedMap(raw, ["ordinal", "relation"]);
      return {
        kind: "assertion",
        ordinal: asU32(field(m, "ordinal")),
        relation: asTextEnum(field(m, "relation"), anchorRelations),
      };
    }
    default:
      throw new CborError(`unknown time anchor: ${kind}`);
  }
}

function encodeProjectedAssertionTime(time: ProjectedAssertionTime): Map<string, unknown> {
  if (time.kind === "unknown") return tagged("unknown", new Map([["axis", time.axis]]));
  return tagged(
    "stated",
    new Map<string, unknown>([
      ["axis", time.axis],
      [
        "bounds",
        new Map<string, unknown>([
          ["start", encodeAssertionTimeBound(time.bounds.start)],
          ["end", encodeAssertionTimeBound(time.bounds.end)],
        ]),
      ],
      ["precision", time.precision],
      ["approximate", time.approximate],
      ["anchor", encodeAssertionTimeAnchor(time.anchor)],
    ]),
  );
}

function decodeProjectedAssertionTime(value: unknown): ProjectedAssertionTime {
  const [kind, raw] = asTagged(value);
  switch (kind) {
    case "unknown": {
      const m = closedMap(raw, ["axis"]);
      return { kind, axis: asTextEnum(field(m, "axis"), assertionTimeAxes) };
    }
    case "stated": {
      const m = closedMap(raw, ["axis", "bounds", "precision", "approximate", "anchor"]);
      const bounds = closedMap(field(m, "bounds"), ["start", "end"]);
      return {
        kind,
        axis: asTextEnum(field(m, "axis"), assertionTimeAxes),
        bounds: {
          start: decodeAssertionTimeBound(field(bounds, "start")),
          end: decodeAssertionTimeBound(field(bounds, "end")),
        },
        precision: asTextEnum(field(m, "precision"), timePrecisions),
        approximate: asBool(field(m, "approximate")),
        anchor: decodeAssertionTimeAnchor(field(m, "anchor")),
      };
    }
    default:
      throw new CborError(`unknown assertion time: ${kind}`);
  }
}

function encodeCitedAssertionTime(cited: CitedAssertionTime): Map<string, unknown> {
  return new Map<string, unknown>([
    ["assertion_id", encodeAssertionId(cited.assertionId)],
    ["citation", encodeSpan(cited.citation)],
    ["time", encodeProjectedAssertionTime(cited.time)],
    ["recorded_at_unix_nanos", cited.recordedAtUnixNanos],
  ]);
}

function decodeCitedAssertionTime(value: unknown): CitedAssertionTime {
  const m = closedMap(value, ["assertion_id", "citation", "time", "recorded_at_unix_nanos"]);
  return {
    assertionId: decodeAssertionId(field(m, "assertion_id")),
    citation: decodeSpan(field(m, "citation")),
    time: decodeProjectedAssertionTime(field(m, "time")),
    recordedAtUnixNanos: asU64(field(m, "recorded_at_unix_nanos")),
  };
}
function decodeCitedAssertionTimes(m: Map<string, unknown>): CitedAssertionTime[] {
  return m.has("assertion_times")
    ? asArray(m.get("assertion_times")).map(decodeCitedAssertionTime)
    : [];
}

function encodeCitedAssertionTimes(times: CitedAssertionTime[] | undefined): [string, unknown][] {
  return times?.length ? [["assertion_times", times.map(encodeCitedAssertionTime)]] : [];
}

/** One claim a recalled memory evidences, attributed to its holder. */
export interface HitClaim {
  /** The entity the claim is about or that holds the value; `null` when the
   * subject is not a resolved entity. */
  holder: EntityRef | null;
  /** The subject as the citing memory spells it. */
  subjectText: string;
  relation: ClaimRelation;
  value: ClaimValue;
  /** Whether the source affirms the claim or denies it. */
  polarity: AssertionPolarity;
  /** Whether the claim is actual or qualified (intended, possible, ...). */
  modality: AssertionModality;
  kind: ClaimKind;
  /** Absolute event time when the claim states one. */
  eventAtUnixNanos: bigint | null;
  /** Time and precision of the source assertions that support this claim, at
   * most {@link MAX_LISTED_CLAIM_SOURCES}; absent from the wire map when
   * absent here. */
  assertionTimes?: CitedAssertionTime[];
  currency: ClaimCurrency;
  sources: ClaimSources;
}

/** One way a span's words bound, with the relation, class or holdings label read. */
export interface SetReadingWire {
  label: string;
  kind: SetReadingKindWire;
}

/** The holder's occurrence counts under a span. */
export interface SetOccurrencesWire {
  /** Distinct occurrences, counted once regardless of how often they were told. */
  occurrences: number;
  /** Repeating happenings whose number of occurrences is open-ended. */
  openEnded: number;
  /** Tellings in another conversation window without an overlapping stated day. */
  possiblyRestated: number;
}

/** One bound cue span and its readings. */
export interface SetSpanWire {
  readings: SetReadingWire[];
  /** True only after a complete check finds no admitted member satisfying this span together with the kept spans. */
  relaxed: boolean;
  /** Counts for events the holder took part in. Absent for holdings and facts. */
  occurrences?: SetOccurrencesWire;
}

/** A citing memory on one day, or one undated citing memory. */
export interface SetOccurrenceWire {
  memoryId: bigint;
  sessionOrdinal: bigint | null;
  /** The event time, or when the citing memory happened, with zone-less times
   * read as UTC. Null when neither time is known. */
  atUnixNanos: bigint | null;
}

/** Where the member can be read: the zero-based rank of a hit that tells it,
 * or an excerpt from a memory cited by a listed occurrence. */
export type MemberEvidenceWire =
  | { kind: "hit"; rank: number }
  | { kind: "quote"; memoryId: bigint; text: string };

/** One member of a holder's set and the evidence for it. */
export interface SetMemberWire {
  claim: HitClaim;
  role: MemberRoleWire;
  /** The earliest occurrences that fit the byte budget. */
  occurrences: SetOccurrenceWire[];
  /** All occurrences the reader could see, including any beyond the listed prefix. */
  occurrenceTotal: number;
  evidence: MemberEvidenceWire;
}

/** The members a holder has under the bound spans. Members satisfy every
 * span that is not relaxed. `total` counts every member found. */
export interface SetView {
  holder: EntityRef;
  spans: SetSpanWire[];
  members: SetMemberWire[];
  total: number;
  truncation: SetTruncationWire | null;
}

const evidenceText = new TextEncoder();

function cappedArray(value: unknown, limit: number): unknown[] {
  const items = asArray(value);
  if (items.length > limit) {
    throw new CborError(
      `invalid length ${items.length}, expected a list of at most ${limit} items`,
    );
  }
  return items;
}

function encodeEntityRef(e: EntityRef): Map<string, unknown> {
  return new Map<string, unknown>([
    ["id", e.id],
    ["name", e.name],
    ["kind", e.kind],
  ]);
}

function decodeEntityRef(value: unknown): EntityRef {
  const m = closedMap(value, ["id", "name", "kind"]);
  return {
    id: asUuidBytes(field(m, "id")),
    name: asOpt(field(m, "name"), asStr),
    kind: asOpt(field(m, "kind"), asStr),
  };
}

function encodeRelationClass(c: RelationClass): unknown {
  return c.kind === "property" ? tagged("property", c.cardinality) : c.kind;
}

function decodeRelationClass(value: unknown): RelationClass {
  if (typeof value === "string") {
    const kind = asTextEnum(value, ["holding", "sense", "declared"] as const);
    return { kind };
  }
  const [tag, payload] = asTagged(value);
  if (tag !== "property") throw new CborError(`unknown relation class: ${tag}`);
  return { kind: "property", cardinality: asTextEnum(payload, propertyCardinalities) };
}

function encodeClaimValue(v: ClaimValue): Map<string, unknown> {
  switch (v.kind) {
    case "entity":
      return tagged(
        "entity",
        new Map<string, unknown>([
          ["entity", encodeEntityRef(v.entity)],
          ["classes", v.classes],
        ]),
      );
    case "literal":
      return tagged("literal", new Map<string, unknown>([["text", v.text]]));
    case "quantity":
      return tagged(
        "quantity",
        new Map<string, unknown>([
          ["value", v.value],
          ["high", v.high],
          ["unit", v.unit],
        ]),
      );
    case "time":
      return tagged("time", new Map<string, unknown>([["stated", v.stated]]));
  }
}

function decodeClaimValue(value: unknown): ClaimValue {
  const [tag, payload] = asTagged(value);
  switch (tag) {
    case "entity": {
      const m = closedMap(payload, ["entity", "classes"]);
      return {
        kind: "entity",
        entity: decodeEntityRef(field(m, "entity")),
        classes: cappedArray(field(m, "classes"), MAX_VALUE_CLASSES).map(asStr),
      };
    }
    case "literal": {
      const m = closedMap(payload, ["text"]);
      return { kind: "literal", text: asStr(field(m, "text")) };
    }
    case "quantity": {
      const m = closedMap(payload, ["value", "high", "unit"]);
      return {
        kind: "quantity",
        value: asStr(field(m, "value")),
        high: asOpt(field(m, "high"), asStr),
        unit: asOpt(field(m, "unit"), asStr),
      };
    }
    case "time": {
      const m = closedMap(payload, ["stated"]);
      return { kind: "time", stated: asStr(field(m, "stated")) };
    }
    default:
      throw new CborError(`unknown claim value variant: ${tag}`);
  }
}

function encodeClaimSource(s: ClaimSource): Map<string, unknown> {
  return new Map<string, unknown>([
    ["memory_id", s.memoryId],
    ["session_ordinal", s.sessionOrdinal],
  ]);
}

function decodeClaimSource(value: unknown): ClaimSource {
  const m = closedMap(value, ["memory_id", "session_ordinal"]);
  return {
    memoryId: asU128(field(m, "memory_id")),
    sessionOrdinal: asOpt(field(m, "session_ordinal"), asU64),
  };
}

function decodeClaimSources(value: unknown): ClaimSources {
  const m = closedMap(value, ["count", "first"]);
  const count = asU32(field(m, "count"));
  const first = cappedArray(field(m, "first"), MAX_LISTED_CLAIM_SOURCES).map(decodeClaimSource);
  if (first.length !== Math.min(count, MAX_LISTED_CLAIM_SOURCES)) {
    throw new CborError(`${first.length} listed sources do not match a count of ${count}`);
  }
  return { count, first };
}

function encodeHitClaim(c: HitClaim): Map<string, unknown> {
  return new Map<string, unknown>([
    ["holder", c.holder === null ? null : encodeEntityRef(c.holder)],
    ["subject_text", c.subjectText],
    [
      "relation",
      new Map<string, unknown>([
        ["label", c.relation.label],
        ["class", encodeRelationClass(c.relation.class)],
      ]),
    ],
    ["value", encodeClaimValue(c.value)],
    ["polarity", c.polarity],
    ["modality", c.modality],
    ["kind", c.kind],
    ["event_at_unix_nanos", c.eventAtUnixNanos],
    ...optionalField("assertion_times", c.assertionTimes, (times) =>
      times.map(encodeCitedAssertionTime),
    ),
    ["currency", c.currency],
    [
      "sources",
      new Map<string, unknown>([
        ["count", c.sources.count],
        ["first", c.sources.first.map(encodeClaimSource)],
      ]),
    ],
  ]);
}

function decodeHitClaim(value: unknown): HitClaim {
  const m = closedMap(value, [
    "holder",
    "subject_text",
    "relation",
    "value",
    "polarity",
    "modality",
    "kind",
    "event_at_unix_nanos",
    "assertion_times",
    "currency",
    "sources",
  ]);
  const relation = closedMap(field(m, "relation"), ["label", "class"]);
  const assertionTimes = asOpt(m.get("assertion_times"), (rows) =>
    cappedArray(rows, MAX_LISTED_CLAIM_SOURCES).map(decodeCitedAssertionTime),
  );
  return {
    holder: asOpt(field(m, "holder"), decodeEntityRef),
    subjectText: asStr(field(m, "subject_text")),
    relation: {
      label: asStr(field(relation, "label")),
      class: decodeRelationClass(field(relation, "class")),
    },
    value: decodeClaimValue(field(m, "value")),
    polarity: asTextEnum(field(m, "polarity"), assertionPolarities),
    modality: asTextEnum(field(m, "modality"), assertionModalities),
    kind: asTextEnum(field(m, "kind"), assertionKinds),
    eventAtUnixNanos: asOpt(field(m, "event_at_unix_nanos"), asU64),
    ...(assertionTimes === null ? {} : { assertionTimes }),
    currency: asTextEnum(field(m, "currency"), claimCurrencies),
    sources: decodeClaimSources(field(m, "sources")),
  };
}

function encodeSetSpan(span: SetSpanWire): Map<string, unknown> {
  const map = new Map<string, unknown>([
    [
      "readings",
      span.readings.map(
        ({ label, kind }) =>
          new Map([
            ["label", label],
            ["kind", kind],
          ]),
      ),
    ],
    ["relaxed", span.relaxed],
  ]);
  const counts = span.occurrences;
  if (counts !== undefined) {
    map.set(
      "occurrences",
      new Map([
        ["occurrences", counts.occurrences],
        ["open_ended", counts.openEnded],
        ["possibly_restated", counts.possiblyRestated],
      ]),
    );
  }
  return map;
}

function decodeSetSpan(value: unknown): SetSpanWire {
  const span = closedMap(value, ["readings", "relaxed", "occurrences"]);
  const readings = asArray(field(span, "readings")).map((raw) => {
    const reading = closedMap(raw, ["label", "kind"]);
    return {
      label: asStr(field(reading, "label")),
      kind: asTextEnum(field(reading, "kind"), setReadingKinds),
    };
  });
  const decoded: SetSpanWire = { readings, relaxed: asBool(field(span, "relaxed")) };
  const counts = asOpt(span.get("occurrences"), (raw) =>
    closedMap(raw, ["occurrences", "open_ended", "possibly_restated"]),
  );
  if (counts !== null) {
    decoded.occurrences = {
      occurrences: asU32(field(counts, "occurrences")),
      openEnded: asU32(field(counts, "open_ended")),
      possiblyRestated: asU32(field(counts, "possibly_restated")),
    };
  }
  return decoded;
}

function encodeSetMember(member: SetMemberWire): Map<string, unknown> {
  const evidence = member.evidence;
  return new Map<string, unknown>([
    ["claim", encodeHitClaim(member.claim)],
    ["role", member.role],
    [
      "occurrences",
      member.occurrences.map(
        (occurrence) =>
          new Map<string, unknown>([
            ["memory_id", occurrence.memoryId],
            ["session_ordinal", occurrence.sessionOrdinal],
            ["at_unix_nanos", occurrence.atUnixNanos],
          ]),
      ),
    ],
    ["occurrence_total", member.occurrenceTotal],
    [
      "evidence",
      evidence.kind === "hit"
        ? tagged("hit", new Map([["rank", evidence.rank]]))
        : tagged(
            "quote",
            new Map<string, unknown>([
              ["memory_id", evidence.memoryId],
              ["text", evidence.text],
            ]),
          ),
    ],
  ]);
}

function encodeSetView(set: SetView): Map<string, unknown> {
  return new Map<string, unknown>([
    ["holder", encodeEntityRef(set.holder)],
    ["spans", set.spans.map(encodeSetSpan)],
    ["members", set.members.map(encodeSetMember)],
    ["total", set.total],
    ["truncation", set.truncation],
  ]);
}

function decodeSetOccurrence(value: unknown): SetOccurrenceWire {
  const m = closedMap(value, ["memory_id", "session_ordinal", "at_unix_nanos"]);
  return {
    memoryId: asU128(field(m, "memory_id")),
    sessionOrdinal: asOpt(m.get("session_ordinal"), asU64),
    atUnixNanos: asOpt(m.get("at_unix_nanos"), asU64),
  };
}

function decodeMemberEvidence(value: unknown): MemberEvidenceWire {
  const [kind, payload] = asTagged(value);
  switch (kind) {
    case "hit": {
      const hit = closedMap(payload, ["rank"]);
      return { kind, rank: asU32(field(hit, "rank")) };
    }
    case "quote": {
      const quote = closedMap(payload, ["memory_id", "text"]);
      const text = asStr(field(quote, "text"));
      const bytes = evidenceText.encode(text).length;
      if (bytes > MAX_OCCURRENCE_QUOTE_BYTES) {
        throw new CborError(`a ${bytes}-byte quote exceeds ${MAX_OCCURRENCE_QUOTE_BYTES} bytes`);
      }
      return { kind, memoryId: asU128(field(quote, "memory_id")), text };
    }
    default:
      throw new CborError(`unknown member evidence: ${kind}`);
  }
}

function decodeSetMember(value: unknown): SetMemberWire {
  const member = closedMap(value, ["claim", "role", "occurrences", "occurrence_total", "evidence"]);
  const occurrences = asArray(field(member, "occurrences")).map(decodeSetOccurrence);
  const occurrenceTotal = asU32(field(member, "occurrence_total"));
  if (occurrenceTotal < occurrences.length) {
    throw new CborError(
      `an occurrence total of ${occurrenceTotal} is less than ${occurrences.length} listed`,
    );
  }
  const evidence = decodeMemberEvidence(field(member, "evidence"));
  if (
    evidence.kind === "quote" &&
    !occurrences.some(({ memoryId }) => memoryId === evidence.memoryId)
  ) {
    throw new CborError("the quote source is absent from the member's occurrences");
  }
  return {
    claim: decodeHitClaim(field(member, "claim")),
    role: asTextEnum(field(member, "role"), memberRoles),
    occurrences,
    occurrenceTotal,
    evidence,
  };
}

function decodeSetView(value: unknown): SetView {
  const m = closedMap(value, ["holder", "spans", "members", "total", "truncation"]);
  const members = asArray(field(m, "members")).map(decodeSetMember);
  const total = asU32(field(m, "total"));
  const truncation = asOpt(m.get("truncation"), (raw) => asTextEnum(raw, setTruncations));
  if (truncation === null ? total !== members.length : total < members.length) {
    throw new CborError(
      `a set total of ${total} disagrees with ${members.length} members (truncation: ${truncation})`,
    );
  }
  return {
    holder: decodeEntityRef(field(m, "holder")),
    spans: asArray(field(m, "spans")).map(decodeSetSpan),
    members,
    total,
    truncation,
  };
}

const pathDirections = ["forward", "backward"] as const;
const pathStops = ["deadline", "rows", "no_edge", "kind_mismatch"] as const;

/** Which end of an edge's claim the path entered from: `forward` when `from`
 * is the claim's subject and `to` its object, `backward` when `from` is the
 * claim's object and `to` its subject. */
export type PathDirectionWire = (typeof pathDirections)[number];
/** Why a walk stopped before a path took every relation of the chain:
 * `deadline` when the request's deadline came before the next read, `rows`
 * when the recall's graph row allowance was spent, `no_edge` when no live
 * claim continues the path, `kind_mismatch` when the path's last entity is not
 * of the class the cue asks for. */
export type PathStopWire = (typeof pathStops)[number];

/** Whether a path took every relation of the chain: `complete`, or `partial`
 * after `reached` of the chain's `of` relations, then `stop`. */
export type PathCompletionWire =
  | { kind: "complete" }
  | { kind: "partial"; reached: number; of: number; stop: PathStopWire };

/** The subject a path starts from. */
export interface PathAnchorWire {
  entity: EntityRef;
  /** The position of the cue's subject operand the anchor binds. */
  operand: number;
  /** The cue's subject named several entities and this is one of them; an
   * answer reached from it is not certain. */
  ambiguous: boolean;
}

/** A memory that evidences a path edge, with a bounded excerpt.
 * `quote` is null when the memory's text could not be read. */
export interface PathMemoryWire {
  memoryId: bigint;
  quote: string | null;
}

/** A relation an assertion projects: its identity, the roles of the edge's
 * two ends, and the assertion's time. */
export interface AssertionPathEdgeWire {
  /** 16-byte relation id (CBOR byte string). */
  relationId: WireUuid;
  fromRole: RelationRole;
  toRole: RelationRole;
  time: ProjectedAssertionTime;
}

/** The stored row a path edge crossed, with its temporal evidence: a stored
 * claim by its 16-byte statement id, or a relation an assertion projects. */
export type PathEdgeEvidenceWire =
  | { kind: "claim"; statementId: WireUuid }
  | ({ kind: "assertion_relation" } & AssertionPathEdgeWire);

/** One relation or terminal claim a path crossed. */
export interface PathEdgeWire {
  evidence: PathEdgeEvidenceWire;
  relation: ClaimRelation;
  direction: PathDirectionWire;
  from: EntityRef;
  to: ClaimValue;
  /** For a discovery path, the first admitted memories citing the claim in
   * source order, at most {@link MAX_EDGE_MEMORIES}; empty for a claim stated
   * directly. A checked path carries one admitted source from the response
   * per edge. */
  memories: PathMemoryWire[];
}

/**
 * One discovery or checked path: its anchor, its ordered edges, and its answer.
 *
 * A complete path answers with the far end of its last edge. A partial path
 * answers nothing (`answer` null) and lists exactly the `reached` edges it
 * crossed; only a path stopped by `kind_mismatch` reaches every relation and
 * still answers nothing. Decoding refuses a path whose completion disagrees
 * with its edges, answer or score.
 */
export interface PathView {
  anchor: PathAnchorWire;
  edges: PathEdgeWire[];
  answer: ClaimValue | null;
  completion: PathCompletionWire;
  /** For discovery, the product of edge weights measures evidence support.
   * A checked path has score zero because its proof is unranked. */
  score: number;
  /** Edges read from a relation range with more rows than the walk's share. */
  truncatedSteps: number;
}

function encodeClaimRelation(r: ClaimRelation): Map<string, unknown> {
  return new Map<string, unknown>([
    ["label", r.label],
    ["class", encodeRelationClass(r.class)],
  ]);
}

function decodeClaimRelation(value: unknown): ClaimRelation {
  const m = closedMap(value, ["label", "class"]);
  return { label: asStr(field(m, "label")), class: decodeRelationClass(field(m, "class")) };
}

function encodePathView(p: PathView): Map<string, unknown> {
  const map = new Map<string, unknown>([
    [
      "anchor",
      new Map<string, unknown>([
        ["entity", encodeEntityRef(p.anchor.entity)],
        ["operand", p.anchor.operand],
        ["ambiguous", p.anchor.ambiguous],
      ]),
    ],
    [
      "edges",
      p.edges.map(
        (e) =>
          new Map<string, unknown>([
            ["evidence", encodePathEdgeEvidence(e.evidence)],
            ["relation", encodeClaimRelation(e.relation)],
            ["direction", e.direction],
            ["from", encodeEntityRef(e.from)],
            ["to", encodeClaimValue(e.to)],
            [
              "memories",
              e.memories.map(
                (memory) =>
                  new Map<string, unknown>([
                    ["memory_id", memory.memoryId],
                    ["quote", memory.quote],
                  ]),
              ),
            ],
          ]),
      ),
    ],
  ]);
  if (p.answer !== null) map.set("answer", encodeClaimValue(p.answer));
  map.set(
    "completion",
    p.completion.kind === "complete"
      ? "complete"
      : tagged(
          "partial",
          new Map<string, unknown>([
            ["reached", p.completion.reached],
            ["of", p.completion.of],
            ["stop", p.completion.stop],
          ]),
        ),
  );
  map.set("score", f32(p.score));
  map.set("truncated_steps", p.truncatedSteps);
  return map;
}

function decodePathCompletion(value: unknown): PathCompletionWire {
  if (typeof value === "string") {
    asTextEnum(value, ["complete"] as const);
    return { kind: "complete" };
  }
  const [tag, payload] = asTagged(value);
  if (tag !== "partial") throw new CborError(`unknown path completion: ${tag}`);
  const m = closedMap(payload, ["reached", "of", "stop"]);
  return {
    kind: "partial",
    reached: asU8(field(m, "reached")),
    of: asU8(field(m, "of")),
    stop: asTextEnum(field(m, "stop"), pathStops),
  };
}

function encodeRelationRole(role: RelationRole): Map<string, unknown> {
  return new Map<string, unknown>([
    ["slot", role.slot],
    ...optionalField("name", role.name, String),
  ]);
}

function encodePathEdgeEvidence(evidence: PathEdgeEvidenceWire): Map<string, unknown> {
  if (evidence.kind === "claim") {
    return tagged("claim", new Map([["statement_id", evidence.statementId]]));
  }
  return tagged(
    "assertion_relation",
    new Map<string, unknown>([
      ["relation_id", evidence.relationId],
      ["from_role", encodeRelationRole(evidence.fromRole)],
      ["to_role", encodeRelationRole(evidence.toRole)],
      ["time", encodeProjectedAssertionTime(evidence.time)],
    ]),
  );
}

function decodePathEdgeEvidence(value: unknown): PathEdgeEvidenceWire {
  const [kind, raw] = asTagged(value);
  switch (kind) {
    case "claim": {
      const m = closedMap(raw, ["statement_id"]);
      return { kind, statementId: asUuidBytes(field(m, "statement_id")) };
    }
    case "assertion_relation": {
      const m = closedMap(raw, ["relation_id", "from_role", "to_role", "time"]);
      return {
        kind,
        relationId: asUuidBytes(field(m, "relation_id")),
        fromRole: decodeRelationRole(field(m, "from_role")),
        toRole: decodeRelationRole(field(m, "to_role")),
        time: decodeProjectedAssertionTime(field(m, "time")),
      };
    }
    default:
      throw new CborError(`unknown path edge evidence: ${kind}`);
  }
}

function decodePathEdge(value: unknown): PathEdgeWire {
  const m = closedMap(value, ["evidence", "relation", "direction", "from", "to", "memories"]);
  return {
    evidence: decodePathEdgeEvidence(field(m, "evidence")),
    relation: decodeClaimRelation(field(m, "relation")),
    direction: asTextEnum(field(m, "direction"), pathDirections),
    from: decodeEntityRef(field(m, "from")),
    to: decodeClaimValue(field(m, "to")),
    memories: cappedArray(field(m, "memories"), MAX_EDGE_MEMORIES).map((raw) => {
      const memory = closedMap(raw, ["memory_id", "quote"]);
      const quote = asOpt(field(memory, "quote"), asStr);
      if (quote !== null && evidenceText.encode(quote).length > MAX_OCCURRENCE_QUOTE_BYTES) {
        throw new CborError(
          `a ${evidenceText.encode(quote).length}-byte quote exceeds ${MAX_OCCURRENCE_QUOTE_BYTES} bytes`,
        );
      }
      return { memoryId: asU128(field(memory, "memory_id")), quote };
    }),
  };
}

const pathShapeError = "a path's completion disagrees with its edges, answer, score or order";

function decodePathView(value: unknown): PathView {
  const m = closedMap(value, [
    "anchor",
    "edges",
    "answer",
    "completion",
    "score",
    "truncated_steps",
  ]);
  const anchor = closedMap(field(m, "anchor"), ["entity", "operand", "ambiguous"]);
  const edges = cappedArray(field(m, "edges"), MAX_PATH_EDGES).map(decodePathEdge);
  const answer = m.has("answer") ? asOpt(field(m, "answer"), decodeClaimValue) : null;
  const completion = decodePathCompletion(field(m, "completion"));
  const score = asFloat(field(m, "score"));
  const truncatedSteps = m.has("truncated_steps") ? asU8(field(m, "truncated_steps")) : 0;
  const last = edges[edges.length - 1];
  const consistent =
    completion.kind === "complete"
      ? last !== undefined &&
        answer !== null &&
        JSON.stringify(claimValueKey(answer)) === JSON.stringify(claimValueKey(last.to))
      : answer === null &&
        completion.reached === edges.length &&
        (completion.reached < completion.of ||
          (completion.reached === completion.of && completion.stop === "kind_mismatch"));
  if (!consistent || !Number.isFinite(score) || truncatedSteps > edges.length) {
    throw new CborError(pathShapeError);
  }
  return {
    anchor: {
      entity: decodeEntityRef(field(anchor, "entity")),
      operand: asU8(field(anchor, "operand")),
      ambiguous: asBool(field(anchor, "ambiguous")),
    },
    edges,
    answer,
    completion,
    score,
    truncatedSteps,
  };
}

/** A comparable form of a claim value: equal keys mean equal values. */
function claimValueKey(v: ClaimValue): unknown {
  switch (v.kind) {
    case "entity":
      return [v.kind, Array.from(v.entity.id), v.entity.name, v.entity.kind, v.classes];
    case "literal":
      return [v.kind, v.text];
    case "quantity":
      return [v.kind, v.value, v.high, v.unit];
    case "time":
      return [v.kind, v.stated];
  }
}

function decodePaths(value: unknown): PathView[] {
  const paths = cappedArray(value, MAX_PATHS).map(decodePathView);
  for (let at = 1; at < paths.length; at += 1) {
    const left = paths[at - 1]!;
    const right = paths[at]!;
    const leftComplete = left.completion.kind === "complete";
    const rightComplete = right.completion.kind === "complete";
    const ordered = leftComplete === rightComplete ? left.score >= right.score : leftComplete;
    if (!ordered) throw new CborError(pathShapeError);
  }
  return paths;
}

/** One source turn in session apply order. */
export interface ExchangeMember {
  memoryId: bigint;
  text: string;
  createdAt: CreatedAt | null;
  promotedAssertion?: PromotedAssertion | null;
  ingestedAt: bigint;
  speaker: string | null;
  /** What the turn's attachments are described as, in the order they were
   * supplied. Decoded as empty when the turn has none. */
  attachments: Attachment[];
  matched: boolean;
}

/** One recalled memory: text, scores, provenance, edges, contributing retrievers, and the claims it evidences. */
export interface MemoryResult {
  speaker: string | null;
  memoryId: bigint;
  text: string;
  /** What the memory's attachments are described as, in the order they were
   * supplied; recall searches them with the text. Decoded as empty when the
   * memory has none. */
  attachments: Attachment[];
  /** The claims this memory evidences that helped retrieve it, each
   * attributed to its holder; at most {@link MAX_HIT_CLAIMS}. */
  claims: HitClaim[];
  matchedQuestion: MatchedQuestion | null;
  exchange: ExchangeMember[];
  similarityScore: number;
  confidence: number;
  salienceNow: number;
  kind: MemoryKindWire;
  /** 16-byte resolved space id echo (CBOR byte string). */
  spaceId: WireUuid;
  sessionId: bigint;
  sessionOrdinal: bigint | null;
  lifecycle: MemoryLifecycle;
  counts: Known<MemoryRowCounts>;
  pipeline: MemoryPipeline;
  ingestedAt: bigint;
  edges: EdgeView[] | null;
  contributingRetrievers: RetrieverNameWire[];
  fusedScore: number;
  rerankScore: number | null;
  salienceInitial: number;
  lsn: bigint;
  flags: number;
  consolidatedAtUnixNanos: bigint | null;
  createdAt: CreatedAt | null;
  promotedAssertion?: PromotedAssertion | null;
  edgesOutCount: number;
  edgesInCount: number;
  graph: GraphEnrichment | null;
}

function encodeMemoryResult(r: MemoryResult): Map<string, unknown> {
  return new Map<string, unknown>([
    ["speaker", r.speaker],
    ["memory_id", r.memoryId],
    ["text", r.text],
    ...attachmentField(r.attachments),
    ["claims", r.claims.map(encodeHitClaim)],
    [
      "matched_question",
      r.matchedQuestion == null ? null : encodeMatchedQuestion(r.matchedQuestion),
    ],
    ["exchange", r.exchange.map(encodeExchangeMember)],
    ["similarity_score", f32(r.similarityScore)],
    ["confidence", f32(r.confidence)],
    ["salience_now", f32(r.salienceNow)],
    ["kind", r.kind],
    ["space_id", r.spaceId],
    ["session_id", r.sessionId],
    ["session_ordinal", r.sessionOrdinal],
    ["lifecycle", encodeMemoryLifecycle(r.lifecycle)],
    ["counts", encodeKnown(r.counts, encodeMemoryRowCounts)],
    ["pipeline", encodeMemoryPipeline(r.pipeline)],
    ["ingested_at", r.ingestedAt],
    ["edges", r.edges === null ? null : r.edges.map(encodeEdgeView)],
    ["contributing_retrievers", r.contributingRetrievers.map((x) => x)],
    ["fused_score", f32(r.fusedScore)],
    ["rerank_score", r.rerankScore === null ? null : f32(r.rerankScore)],
    ["salience_initial", f32(r.salienceInitial)],
    ["lsn", r.lsn],
    ["flags", r.flags],
    ["consolidated_at_unix_nanos", r.consolidatedAtUnixNanos],
    ...optionalField("created_at", r.createdAt, encodeCreatedAt),
    ...optionalField("promoted_assertion", r.promotedAssertion, encodePromotedAssertion),
    ["edges_out_count", r.edgesOutCount],
    ["edges_in_count", r.edgesInCount],
    ["graph", r.graph === null ? null : encodeGraph(r.graph)],
  ]);
}

function decodeEdgeView(value: unknown): EdgeView {
  const m = asMap(value);
  return {
    target: asU128(field(m, "target")),
    kind: asU8(field(m, "kind")),
    weight: asFloat(field(m, "weight")),
  };
}

function decodeGraph(value: unknown): GraphEnrichment {
  const m = asMap(value);
  return {
    entities: asArray(field(m, "entities")).map((v) => {
      const e = asMap(v);
      return {
        id: asUuidBytes(field(e, "id")),
        name: asOpt(field(e, "name"), asStr),
        typeQname: asStr(field(e, "type_qname")),
      };
    }),
    statements: asArray(field(m, "statements")).map((v) => {
      const s = asMap(v);
      return {
        id: asUuidBytes(field(s, "id")),
        subjectName: asOpt(field(s, "subject_name"), asStr),
        predicate: asStr(field(s, "predicate")),
        objectLabel: asOpt(field(s, "object_label"), asStr),
        confidence: asFloat(field(s, "confidence")),
        polarity: asTextEnum(field(s, "polarity"), assertionPolarities),
        eventAtUnixNanos: s.has("event_at_unix_nanos")
          ? asU64(field(s, "event_at_unix_nanos"))
          : null,
        // Absent means "the object is a literal, not an entity" — which is
        // the safe reading, and the question `objectLabel` cannot answer.
        objectEntityId: s.has("object_entity_id")
          ? asUuidBytes(field(s, "object_entity_id"))
          : null,
      };
    }),
    relations: asArray(field(m, "relations")).map((v) => {
      const r = asMap(v);
      return {
        fromName: asOpt(field(r, "from_name"), asStr),
        predicate: asStr(field(r, "predicate")),
        toName: asOpt(field(r, "to_name"), asStr),
        ...decodeRelationQualifiers(r),
      };
    }),
  };
}

function decodeMemoryResult(value: unknown): MemoryResult {
  const m = closedMap(value, [
    "speaker",
    "memory_id",
    "text",
    "attachments",
    "claims",
    "matched_question",
    "exchange",
    "similarity_score",
    "confidence",
    "salience_now",
    "kind",
    "space_id",
    "session_id",
    "session_ordinal",
    "lifecycle",
    "counts",
    "pipeline",
    "ingested_at",
    "edges",
    "contributing_retrievers",
    "fused_score",
    "rerank_score",
    "salience_initial",
    "lsn",
    "flags",
    "consolidated_at_unix_nanos",
    "created_at",
    "promoted_assertion",
    "edges_out_count",
    "edges_in_count",
    "graph",
  ]);
  return {
    speaker: asOpt(field(m, "speaker"), asStr),
    memoryId: asU128(field(m, "memory_id")),
    text: asStr(field(m, "text")),
    attachments: decodeAttachments(m.get("attachments") ?? []),
    claims: cappedArray(field(m, "claims"), MAX_HIT_CLAIMS).map(decodeHitClaim),
    matchedQuestion: asOpt(field(m, "matched_question"), decodeMatchedQuestion),
    exchange: asArray(field(m, "exchange")).map(decodeExchangeMember),
    similarityScore: asFloat(field(m, "similarity_score")),
    confidence: asFloat(field(m, "confidence")),
    salienceNow: asFloat(field(m, "salience_now")),
    kind: asWireEnum(field(m, "kind"), MemoryKindWire) as MemoryKindWire,
    spaceId: asUuidBytes(field(m, "space_id")),
    sessionId: asU64(field(m, "session_id")),
    sessionOrdinal: asOpt(field(m, "session_ordinal"), asU64),
    lifecycle: decodeMemoryLifecycle(field(m, "lifecycle")),
    counts: decodeKnown(field(m, "counts"), decodeMemoryRowCounts),
    pipeline: decodeMemoryPipeline(field(m, "pipeline")),
    ingestedAt: asU64(field(m, "ingested_at")),
    edges: asOpt(field(m, "edges"), (v) => asArray(v).map(decodeEdgeView)),
    contributingRetrievers: asArray(field(m, "contributing_retrievers")).map(
      (x) => asWireEnum(x, RetrieverNameWire) as RetrieverNameWire,
    ),
    fusedScore: asFloat(field(m, "fused_score")),
    rerankScore: asOpt(field(m, "rerank_score"), asFloat),
    salienceInitial: asFloat(field(m, "salience_initial")),
    lsn: asU64(field(m, "lsn")),
    flags: asU32(field(m, "flags")),
    consolidatedAtUnixNanos: asOpt(field(m, "consolidated_at_unix_nanos"), asU64),
    createdAt: asOpt(m.get("created_at"), decodeCreatedAt),
    promotedAssertion: asOpt(m.get("promoted_assertion"), decodePromotedAssertion),
    edgesOutCount: asU32(field(m, "edges_out_count")),
    edgesInCount: asU32(field(m, "edges_in_count")),
    graph: asOpt(field(m, "graph"), decodeGraph),
  };
}

/**
 * The drained result of a RECALL. Brain recall is not always top-k: it answers
 * "remember this" the way a real memory does.
 *
 * Two channels, and the difference between them is the answer model. `claims`
 * is the **answer** — the value the cell index returned — and `memories` is the
 * **evidence** for it. A `Passages` answer has no claim and its memories are
 * the answer; a `Singular` answer is one claim plus however many memories
 * evidence it.
 */
export interface RecallAnswer {
  /** The shape the answer came back in. */
  shape: AnswerShapeWire;
  /** The claims the resolution returned: one for `Singular`, a page of the
   * complete current set for `Set`, every contesting claim for `Contested`, and
   * none for any other shape. */
  claims: ClaimView[];
  /** The recalled memories, in the order the server streamed them. */
  memories: MemoryResult[];
  /** What each holder the cue binds has under the spans the cue bound, read
   * past the hit limit; from the final frame. */
  sets: SetView[];
  /** Discovery paths or one complete checked path, from the final frame.
   * Discovery lists complete paths first. */
  paths: PathView[];
  eventResult: EventResult | null;
  /** An opt-in checked relationship answer, from the final frame. */
  checkedAnswer: CheckedAnswer | null;
  /** The space's settled watermark when the read started: every write at or
   * below this LSN is fully visible to this read (meaning, links, facts). A
   * memory matched by text can be newer. */
  settledThroughLsn: bigint;
  /** The space's newest accepted write when the read started. */
  acceptedWriteLsn: bigint;
  /** Whether the entities the cue names hold the facts that answer it. `null`
   * when the recall did not check: a cell, event or scalar answer, or a cue
   * that names no known entity. */
  premise: PremiseWire | null;
  /** The part of the read pipeline this answer was read without, from the
   * final frame. `null` when the recall ran whole. `SemanticUnavailable` means
   * the cue had no eligible cached query vector and recall used local term,
   * entity and structured matches. `SemanticPartial` and `SemanticApproximate`
   * mean a memory the semantic lane did not reach can be missing. */
  degraded: RecallDegradedWire | null;
}

/**
 * Drains the streamed `RECALL_RESP` frames of one recall into its answer.
 *
 * The shape, claims and watermarks are decided before retrieval runs, so the
 * last frame's are every frame's. The degradation is the last frame's.
 * `memories` is concatenated across the frames in order. No frames at all is a `Passages` answer with
 * nothing in it, since `Passages` is what an undeclared want resolves to.
 */
export function recallAnswerFromFrames(frames: readonly RecallResponseFrame[]): RecallAnswer {
  const last = frames[frames.length - 1];
  return {
    shape: last ? last.shape : AnswerShapeWire.Passages,
    claims: last ? last.claims : [],
    memories: frames.flatMap((f) => f.memories),
    sets: last ? last.sets : [],
    paths: last ? last.paths : [],
    eventResult: last?.eventResult ?? null,
    checkedAnswer: last?.checkedAnswer ?? null,
    settledThroughLsn: last ? last.settledThroughLsn : 0n,
    acceptedWriteLsn: last ? last.acceptedWriteLsn : 0n,
    premise: [...frames].reverse().find((f) => f.premise != null)?.premise ?? null,
    degraded: last?.degraded ?? null,
  };
}

/**
 * RECALL_RESP (`0x00A1`), one streamed frame.
 *
 * The frame carries two channels, and the difference between them is the whole
 * of the answer model: {@link claims} is the **answer** — the value the cell
 * index returned — and {@link memories} is the **evidence** for it. A
 * `Passages` answer has no claim and the memories are the answer; a `Singular`
 * answer is one claim plus the memories that evidence it, which may be several.
 *
 * `shape`, `shapeDisposition`, `emptyReason`, `emptiedByState` and `cell` are
 * decided by a cell-index lookup before retrieval runs, so every frame of one
 * RECALL carries them identically.
 */
export interface RecallResponseFrame {
  /** The shape of this answer. `Passages` when absent from the wire. */
  shape: AnswerShapeWire;
  /** Whether the shape was asked for, and whether the truth state displaced
   * what was asked for. */
  shapeDisposition: ShapeDispositionWire;
  /** Which of `Empty`'s three reasons applies. Non-null iff `shape` is
   * {@link AnswerShapeWire.Empty}. */
  emptyReason: EmptyReasonWire | null;
  /**
   * The state that emptied the cell. Non-null iff `emptyReason` is
   * {@link EmptyReasonWire.NoCurrentClaim}: the other two name no state,
   * because no claim was ever there and because time eligibility is not a
   * state.
   *
   * Never `Contested`. A contested cell presents to the cell index as exactly
   * "the cell exists and nothing is current", which is `Empty`'s own condition;
   * the contest index is what separates them, and when the two disagree the
   * contest index wins — so a contested cell answers `Contested` and never
   * `Empty`.
   */
  emptiedByState: ClaimStateWire | null;
  /** The cell this answer was resolved over, echoed as the engine resolved it.
   * `null` when the caller declared no cell, which is also the only case in
   * which no claim shape was reachable. */
  cell: ResolvedCell | null;
  /**
   * The claims the resolution returned: exactly one for `Singular`, one page of
   * the complete current set for `Set`, every contesting claim for `Contested`,
   * and empty for every other shape.
   *
   * Read from the cell index, so this list is **not** subject to the per-memory
   * graph-enrichment caps and **not** filtered to current rows: a `Contested`
   * cell has no current row and every claim in it must still be reported.
   */
  claims: ClaimView[];
  /** Keyset cursor for the next page of a `Set`'s claims. Empty when this page
   * is the last — and a `Set` is complete, so an empty cursor means the caller
   * has the whole cell. */
  claimsNextCursor: Uint8Array;
  /**
   * Whether every memory the answer's claims cite is present in
   * {@link memories}.
   *
   * False when a filter, `exclude`, the token budget, the diversity penalty or a
   * declining lane removed a row the cell cites — *"this is true and I could not show you
   * why"*. The shape never moves because of it. For `Passages` the candidate
   * set is itself the evidence, so any drop makes it false; for `Scalar` the
   * count runs over the complete filter set, so it is true; for `Empty` there
   * is no claim and so nothing that could be missing. A frame that does not
   * carry it asserts nothing, which reads as false.
   */
  evidenceComplete: boolean;
  /** Whether a `Passages` answer found anything that answers the cue;
   * `Unjudged` for every other shape and when absent from the wire. */
  relevance: RecallRelevanceWire;
  /** Whether the entities the cue names hold the facts that answer it. Absent
   * (CBOR-omitted) when the recall did not check: a cell, event or scalar
   * answer, or a cue that names no known entity. */
  premise?: PremiseWire | null;
  /** The memories that evidence the answer. For `Passages` these are the
   * answer; for every claim shape they are its provenance. */
  memories: MemoryResult[];
  /** What each holder the cue binds has under the spans the cue bound, past
   * the hit limit. The server lists sets whole when they fit its byte budget
   * and marks a shortened set with `truncation`. Omitted from the wire when empty.
   * See brain-protocol/src/ops/memory/hit_evidence.rs:795–808. */
  sets: SetView[];
  /** Discovery paths or one complete checked path, at most {@link MAX_PATHS}.
   * Discovery lists complete paths before partial ones, each group by
   * descending score. Omitted from the wire when empty. */
  paths: PathView[];
  isFinal: boolean;
  cumulativeCount: number;
  estimatedRemaining: number | null;
  /** Per-stage read-pipeline trace, present only on the final frame and only
   * when the request set `trace = true`; absent (CBOR-omitted) otherwise. */
  trace?: RecallTrace;
  eventResult?: EventResult | null;
  /** An opt-in checked relationship answer, present only on the final frame. */
  checkedAnswer?: CheckedAnswer | null;
  /** The space's settled watermark when the read started: every write at or
   * below this LSN is fully visible to this read (meaning, links, facts). A
   * memory matched by text can be newer. */
  settledThroughLsn: bigint;
  /** The space's newest accepted write when the read started. */
  acceptedWriteLsn: bigint;
  /** The part of the read pipeline this answer was read without. Absent
   * (CBOR-omitted) when the recall ran whole. */
  degraded?: RecallDegradedWire;
}

/** Encode one RECALL_RESP (`0x00A1`) streamed frame. */
export function encodeRecallResponse(p: RecallResponseFrame): Uint8Array {
  const map = new Map<string, unknown>([
    ["shape", p.shape],
    ["shape_disposition", p.shapeDisposition],
  ]);
  // Omitted rather than null when they say nothing: only an `Empty` answer
  // names a reason, and only `NoCurrentClaim` names the state behind it.
  if (p.emptyReason != null) map.set("empty_reason", p.emptyReason);
  if (p.emptiedByState != null) map.set("emptied_by_state", p.emptiedByState);
  if (p.cell != null) map.set("cell", encodeResolvedCell(p.cell));
  map.set("claims", p.claims.map(encodeClaimView));
  // `claims_next_cursor` is `Vec<u8>` without serde_bytes → CBOR array of ints.
  map.set("claims_next_cursor", Array.from(p.claimsNextCursor));
  map.set("evidence_complete", p.evidenceComplete);
  map.set("relevance", p.relevance);
  if (p.premise != null) map.set("premise", encodePremise(p.premise));
  map.set("memories", p.memories.map(encodeMemoryResult));
  if (p.sets.length > 0) map.set("sets", p.sets.map(encodeSetView));
  if (p.paths.length > 0) map.set("paths", p.paths.map(encodePathView));
  map.set("is_final", p.isFinal);
  map.set("cumulative_count", p.cumulativeCount);
  map.set("estimated_remaining", p.estimatedRemaining);
  if (p.trace != null) map.set("trace", encodeRecallTrace(p.trace));
  setOptional(map, "event_result", p.eventResult, encodeEventResult);
  if (p.checkedAnswer != null) {
    requireCheckedFinal(p);
    map.set("checked_answer", encodeCheckedAnswer(p.checkedAnswer));
  }
  map.set("settled_through_lsn", p.settledThroughLsn);
  map.set("accepted_write_lsn", p.acceptedWriteLsn);
  if (p.degraded != null) map.set("degraded", p.degraded);
  return toCbor(map);
}

/** Decode one RECALL_RESP (`0x00A1`) streamed frame. */
export function decodeRecallResponse(bytes: Uint8Array): RecallResponseFrame {
  const m = closedMap(fromCbor(bytes), [
    "shape",
    "shape_disposition",
    "empty_reason",
    "emptied_by_state",
    "cell",
    "claims",
    "claims_next_cursor",
    "evidence_complete",
    "relevance",
    "premise",
    "memories",
    "sets",
    "paths",
    "is_final",
    "cumulative_count",
    "estimated_remaining",
    "trace",
    "event_result",
    "checked_answer",
    "settled_through_lsn",
    "accepted_write_lsn",
    "degraded",
  ]);
  const out: RecallResponseFrame = {
    shape: asWireEnum(field(m, "shape"), AnswerShapeWire) as AnswerShapeWire,
    shapeDisposition: asWireEnum(
      field(m, "shape_disposition"),
      ShapeDispositionWire,
    ) as ShapeDispositionWire,
    emptyReason: m.has("empty_reason")
      ? (asOpt(field(m, "empty_reason"), (v) =>
          asWireEnum(v, EmptyReasonWire),
        ) as EmptyReasonWire | null)
      : null,
    emptiedByState: m.has("emptied_by_state")
      ? (asOpt(field(m, "emptied_by_state"), (v) =>
          asWireEnum(v, ClaimStateWire),
        ) as ClaimStateWire | null)
      : null,
    cell: m.has("cell") ? asOpt(field(m, "cell"), decodeResolvedCell) : null,
    claims: asArray(field(m, "claims")).map(decodeClaimView),
    claimsNextCursor: Uint8Array.from(asArray(field(m, "claims_next_cursor")).map(asU8)),
    evidenceComplete: asBool(field(m, "evidence_complete")),
    relevance: m.has("relevance")
      ? (asWireEnum(field(m, "relevance"), RecallRelevanceWire) as RecallRelevanceWire)
      : RecallRelevanceWire.Unjudged,
    premise: asOpt(m.get("premise"), decodePremise),
    memories: asArray(field(m, "memories")).map(decodeMemoryResult),
    sets: m.has("sets") ? asArray(field(m, "sets")).map(decodeSetView) : [],
    paths: m.has("paths") ? decodePaths(field(m, "paths")) : [],
    isFinal: asBool(field(m, "is_final")),
    cumulativeCount: asU32(field(m, "cumulative_count")),
    estimatedRemaining: asOpt(field(m, "estimated_remaining"), asU32),
    settledThroughLsn: m.has("settled_through_lsn") ? asU64(field(m, "settled_through_lsn")) : 0n,
    acceptedWriteLsn: m.has("accepted_write_lsn") ? asU64(field(m, "accepted_write_lsn")) : 0n,
  };
  if (m.has("trace")) out.trace = decodeRecallTrace(field(m, "trace"));
  if (m.has("event_result")) out.eventResult = asOpt(m.get("event_result"), decodeEventResult);
  if (m.has("checked_answer")) {
    out.checkedAnswer = asOpt(m.get("checked_answer"), decodeCheckedAnswer);
    if (out.checkedAnswer != null) requireCheckedFinal(out);
  }
  if (m.has("degraded")) {
    out.degraded = asWireEnum(field(m, "degraded"), RecallDegradedWire) as RecallDegradedWire;
  }
  return out;
}

/**
 * Whether this answer is the explicit "nothing" a cell-index read produces, as
 * opposed to a `Passages` answer that happens to carry no memories. The two are
 * different answers: only the first says the engine looked at a cell and found
 * no current claim, a distinction a top-K response structurally cannot carry.
 */
export function isExplicitlyEmpty(answer: { shape: AnswerShapeWire }): boolean {
  return answer.shape === AnswerShapeWire.Empty;
}

/**
 * The claims disputing a contested cell, each addressable by
 * `STATEMENT_RESOLVE_CONFLICT`. Empty for every other shape, including a `Set`
 * that happens to carry several claims.
 */
export function contestingClaims(answer: {
  shape: AnswerShapeWire;
  claims: ClaimView[];
}): ClaimView[] {
  return answer.shape === AnswerShapeWire.Contested ? answer.claims : [];
}

// ---------------------------------------------------------------------------
// RECALL trace.
// ---------------------------------------------------------------------------

/** Resident coverage proved for a space read. Integer discriminant. */
export enum RecallTraceCoverage {
  Empty = 0,
  Covered = 1,
  Behind = 2,
  Diverged = 3,
  /** No resident coverage measurement was available for this read. */
  Unavailable = 255,
}

/** The search used to read a space. Integer discriminant. */
export enum RecallTraceReadStrategy {
  Rescore = 0,
  CodesThenRescore = 1,
  ResidentHnsw = 2,
  SharedHnsw = 3,
  /** Repeated reads of this space used different strategies. */
  Mixed = 4,
  DiskIvf = 5,
}

/** The access path a space read's plan chose. Integer discriminant. */
export enum RecallTraceVectorPath {
  /** Every row is scored exactly: the estimate fits the read's share, or no
   * cost is measured yet. */
  Exact = 0,
  /** The approximate index is probed and every candidate re-scored exactly. */
  Ann = 1,
  /** The estimate does not fit the read's share and no index is ready: rows
   * are scored exactly until the share ends. */
  ExactBounded = 2,
  /** The disk IVF index is probed at its calibrated depth, with exact reranking. */
  Ivf = 3,
}

/** Which rows feed a planned space read and how its filter is applied.
 * Integer discriminant. */
export enum RecallTraceVectorRegime {
  /** The read admits every row of the path. */
  Unfiltered = 0,
  /** An exact scan whose filter drops excluded rows. */
  ScanFiltered = 1,
  /** Only the counted matches are read and scored exactly. */
  OverMatches = 2,
  /** The index probes only lists holding admitted rows and scores admitted keys. */
  MatchAware = 3,
  /** The index probe is deepened by the filter's inverse selectivity and its
   * re-read is post-filtered. */
  Deepened = 4,
}

/** The plan a space read was given before it ran. */
export interface RecallTraceVectorPlan {
  path: RecallTraceVectorPath;
  /** Which rows feed the path and how the read's filter is applied. */
  regime: RecallTraceVectorRegime;
  /** Probe beam of an `Ann` path. Other paths carry null. */
  ef: number | null;
  /** Committed memory rows the plan counted: the counted matches for an
   * `OverMatches` or `MatchAware` regime, else the space's rows. A
   * transaction's own pending writes are scored beside them and not counted.
   * Null with no row count. */
  rows: bigint | null;
  /** Planned cost: the whole exact scan for `Exact` and `ExactBounded`, one
   * probe plus its re-scores for `Ann`; null while unmeasured. */
  estimateMicros: bigint | null;
  /** Part of the remaining time the read may spend; null when it runs to the
   * request deadline. */
  shareMicros: bigint | null;
  /** The plan asked for the approximate index to be built for later reads. */
  indexWanted: boolean;
}

/** Published counts in the space's active vector segment. */
export interface RecallTraceSpaceTip {
  frames: bigint;
  rows: bigint;
}

/** The mix of decoded chunk cache lookups for one IVF probe. */
export enum RecallTraceIvfCacheTemperature {
  Unobserved = 0,
  Cold = 1,
  Mixed = 2,
  Warm = 3,
}

/** Work performed by the disk IVF probe before returning candidates. */
export interface RecallTraceDiskIvf {
  /** Number of lists selected by the plan. */
  plannedLists: bigint;
  /** Lists processed, including lists served from cache. */
  listsRead: bigint;
  /** Sealed chunks opened successfully. */
  chunksOpened: bigint;
  /** Chunks skipped because their key domain was erased. */
  chunksErased: bigint;
  /** Codes scored from published chunks and resident tails. */
  codesScored: bigint;
  /** Full vector rows opened and scored exactly. */
  rowsOpened: bigint;
  /** Full rows read for reranking, before admission and pruning. */
  rowsReranked: bigint;
  /** Chunk and vector extent bytes returned by I/O. */
  bytesRead: bigint;
  /** Decoded chunk cache hits at probe preparation. */
  cacheHits: bigint;
  /** Observed mix of chunk cache hits and misses. */
  cacheTemperature: RecallTraceIvfCacheTemperature;
  /** Time waiting for the probe I/O rounds. */
  ioWaitUs: bigint;
  /** Worker handoff and wake time for the list and rerank steps. */
  hopUs: bigint;
  /** Whether the planned rounds finished and covered the backlog. */
  complete: boolean;
}

/** What one space's semantic read did during RECALL. */
export interface RecallTraceSpaceRead {
  /** The 16-byte space identifier, encoded as a CBOR byte string. */
  space: Uint8Array;
  /** Published counts when the space read began; null if unavailable. */
  tip: RecallTraceSpaceTip | null;
  coverage: RecallTraceCoverage;
  strategy: RecallTraceReadStrategy;
  /** Frame-scan counters are absent for graph walks without a scan report. */
  framesOpened: bigint | null;
  /** Rows the read took from the space: every row an exact scan visited, or
   * every candidate an index probe re-read. Null without a scan report. */
  rowsVisited: bigint | null;
  rowsScored: bigint | null;
  rowsDroppedDead: bigint | null;
  /** Hits across this space's reads, including repeated retrieval passes. */
  hits: bigint;
  /** Shared graph walks charge every participating space; do not sum them. */
  latencyMicros: bigint;
  /** The access path the plan chose for this read before it ran, beside what
   * `strategy`, `coverage` and the counters report it carried out. Null when
   * the read was not planned from the space's statistics. */
  planned: RecallTraceVectorPlan | null;
  /** Measured work of an executed disk IVF probe. */
  diskIvf?: RecallTraceDiskIvf;
}

/** Terminal status of a retriever lane in a RECALL trace. Integer discriminant. */
export enum RecallTraceRetrieverStatus {
  Success = 0,
  Skipped = 1,
  Timeout = 2,
  Failure = 3,
}

/** What one retriever lane did during a traced RECALL. */
export interface RecallTraceRetriever {
  name: RetrieverNameWire;
  /** The lane this entry reports. Several statement lanes share the
   * `Statement` name; the lane tells them apart (`hype` for answered
   * questions). */
  lane: RecallTraceLane;
  status: RecallTraceRetrieverStatus;
  /** Skip reason for `Skipped`, error message for `Failure`; empty otherwise. */
  statusDetail: string;
  latencyMs: number;
  candidateCount: number;
  /** Only populated in full-detail mode (`trace: true`): the raw candidates
   * this lane contributed before fusion, in the lane's own rank order. */
  candidates: RecallTraceCandidate[];
}

/** One retriever-lane candidate surfaced in full-detail trace mode. The graph
 * lane surfaces typed items (entities / relations), so `itemId` is interpreted
 * against `kind`. */
export interface RecallTraceCandidate {
  /** Raw id of the surfaced item — a memory, statement, entity, or relation id
   * depending on `kind`. */
  itemId: bigint;
  /** How to interpret `itemId`. */
  kind: RecallCandidateKind;
  /** A human-readable label — memory text, entity name, or a rendered
   * statement/relation. Full-detail mode only; truncated server-side. */
  text: string;
  /** This lane's raw score for this item. */
  score: number;
}

/** Which id-space a [[RecallTraceDroppedId]]'s `id` belongs to. Mirrors the
 * pipeline-internal `RankedItemId`: supersession, as-of, and the final limit
 * truncation can drop `Statement`/`Relation`/`Entity` items, not just
 * `Memory` ones, so those three drop lists are kind-tagged. */
export enum RankedItemKindWire {
  Memory = 0,
  Statement = 1,
  Entity = 2,
  Relation = 3,
}

/** Kind of item surfaced as a raw RECALL candidate. Integer discriminant. */
export enum RecallCandidateKind {
  Memory = 0,
  Statement = 1,
  Entity = 2,
  Relation = 3,
}

/** One id a filter-chain step dropped, tagged with which id-space it came
 * from. Used where a step can drop non-`Memory` items (supersession, as-of,
 * and the final limit truncation). */
export interface RecallTraceDroppedId {
  kind: RankedItemKindWire;
  id: bigint;
}

/** Filter-chain survivor counts after each step of a traced RECALL. `before`
 * counts every fused candidate; each one is either returned or named in
 * exactly one `droppedBy*` list (each list holds at most 64 ids; the counts
 * are exact). */
export interface RecallTraceFilterChain {
  before: number;
  /** Candidates whose salience at the read time reaches the recall's
   * `salienceFloor`. */
  afterSalience: number;
  afterType: number;
  afterTemporal: number;
  afterConfidence: number;
  afterTombstone: number;
  afterSupersession: number;
  afterAsOf: number;
  /** Candidates left once every `Consolidated` memory whose sources all rank
   * ahead of it is withheld. */
  afterSummary: number;
  afterLimit: number;
  /** Only populated in full-detail mode: the memories under the recall's
   * salience floor (empty = nothing dropped here). */
  droppedBySalience: RecallTraceDroppedId[];
  /** Only populated in full-detail mode: which memory ids were removed by
   * this specific filter step (empty = nothing dropped here). This step only
   * ever drops `Memory` items in practice, so it stays a plain id list. */
  droppedByType: bigint[];
  droppedByTemporal: bigint[];
  droppedByConfidence: bigint[];
  droppedByTombstone: bigint[];
  /** Only populated in full-detail mode: which ids were removed by
   * supersession, kind-tagged since this step drops `Statement` and
   * `Relation` items, not just `Memory` ones (empty = nothing dropped here). */
  droppedBySupersession: RecallTraceDroppedId[];
  /** Only populated in full-detail mode: which ids the bi-temporal as-of
   * filter removed, kind-tagged since this step drops `Statement` items
   * (empty = nothing dropped here). */
  droppedByAsOf: RecallTraceDroppedId[];
  /** Only populated in full-detail mode: the `Consolidated` memories withheld
   * because every source they derive from ranks ahead of them. */
  droppedBySummary: RecallTraceDroppedId[];
  /** Only populated in full-detail mode: which ids the final `limit`
   * truncation removed, kind-tagged since the truncated tail can contain any
   * item kind (empty = nothing dropped here). */
  droppedByLimit: RecallTraceDroppedId[];
}

/** Reordering outcome for one RECALL trace, covering the whole post-fusion
 * region: recency boost, then cross-encoder rerank, then diversity/MMR.
 * Carried on every traced recall, so its presence is not evidence that the
 * cross-encoder ran. `applied`, `candidates` and `latencyMs` describe the
 * cross-encoder stage alone. */
export interface RecallTraceRerank {
  /** The cross-encoder's own verdict, and nothing wider. `false` does not
   * distinguish a cross-encoder that is not loaded from one that scored the
   * candidates and reordered nothing; `GET /v1/capabilities` reports
   * `rerank: bool` for that. */
  applied: boolean;
  candidates: number;
  latencyMs: number;
  /** Full-detail mode only: the item order entering the post-fusion region.
   * Empty unless the request asked for full trace detail. */
  beforeOrder: bigint[];
  /** Full-detail mode only: the item order leaving the post-fusion region.
   * Its difference from `beforeOrder` is the combined effect of recency
   * boost, cross-encoder rerank and diversity/MMR, not the cross-encoder's
   * alone. Empty unless the request asked for full trace detail. */
  afterOrder: bigint[];
}

/** Full-detail mode only: per-fused-item score breakdown by contributing
 * lane, surfaced on a `RecallTrace` when the request opted into tracing. */
export interface RecallTraceFusion {
  items: RecallTraceFusionItem[];
}

/** One fused item's RRF score plus the per-lane component scores that
 * contributed to it. */
export interface RecallTraceFusionItem {
  memoryId: bigint;
  rrfScore: number;
  laneScores: [RetrieverNameWire, number][];
}

/** The cache-only query vector lookup in a traced RECALL. */
export interface RecallTraceEmbed {
  /** Zero for RECALL. */
  cueLatencyMs: number;
  /** Wall-time of the local query vector cache lookup, in milliseconds. */
  queryLatencyMs: number;
  /** False for RECALL. */
  queryReusedCue: boolean;
  /** False for RECALL and omitted from its trace. */
  queryHedgeFired: boolean;
  /** False for RECALL and omitted from its trace. */
  queryHedgeWon: boolean;
  /** Whether no eligible cached query vector was available for a cue.
   * Absent from the wire when false. */
  semanticUnavailable: boolean;
}

/** What happened between the post-fusion order and the rows handed to
 * resolution: the graph-only admissions, the statement projection, and the
 * candidates the projector removed. */
export interface RecallTraceAssembly {
  /** Candidates the cue-relevance guard moved behind every surviving row. */
  graphOnly: bigint[];
  /** Rows reached through a statement hit rather than a memory lane. The
   * memory takes the statement's fused rank, so it can be returned ahead of
   * memories the lanes ranked higher, or returned without appearing in
   * `RecallTraceRerank.afterOrder` at all. */
  statementSourced: RecallTraceStatementSource[];
  /** Candidates the projector removed, and what removed each one. Removals
   * the filter chain made are reported in `RecallTraceResolution.gaps`
   * instead. */
  projectorDropped: RecallTraceProjectorDrop[];
  /** The order resolution received. */
  orderIntoResolution: bigint[];
}

/** One row a statement hit surfaced, and the statement that surfaced it. */
export interface RecallTraceStatementSource {
  memoryId: bigint;
  statementId: WireUuid;
  /** Zero-based position in the fused order the projector walked. */
  fusedRank: number;
  fusedScore: number;
}

/** Why the projector removed a candidate. Integer discriminant on the wire. */
export enum RecallTraceProjectorDropCause {
  /** An entity or relation hit, which carries no memory to answer with. */
  NotMemoryBacked = 0,
  /** A statement hit whose evidence chain names no memory. */
  StatementHasNoEvidenceMemory = 1,
  /** The memory was already reached at a higher rank. */
  DuplicateMemory = 2,
  MemoryRowMissing = 3,
  MemoryTombstoned = 4,
  /** The row's owner scope is outside the caller's namespace or space. */
  OutOfCallerScope = 5,
}

/** One candidate the projector removed. */
export interface RecallTraceProjectorDrop {
  item: RecallTraceDroppedId;
  cause: RecallTraceProjectorDropCause;
}

/** The shape the resolution delivered, and the truth state that displaced the
 * requested one. Integer discriminant on the wire. */
export enum RecallTraceResolutionOutcome {
  /** No `want` was declared, which is not the same as nothing matching. */
  NotDeclared = 0,
  Honoured = 1,
  DisplacedContested = 2,
  DisplacedEmptyNoCell = 3,
  DisplacedEmptyNoCurrentClaim = 4,
  DisplacedEmptyNotInForce = 5,
  DisplacedOneCurrentClaim = 6,
  DisplacedMultiValued = 7,
}

/** Which stage removed a row the answer cites. Integer discriminant on the
 * wire. */
export enum RecallTraceDropReason {
  Filter = 0,
  Exclude = 1,
  Budget = 2,
  Diversity = 3,
  /** A lane declined, timed out or failed, so the row never entered the
   * candidate set. */
  LaneDeclined = 4,
  /** A set the answer lists is not whole: its listing is short of the
   * members and occurrences it counts (the read's budget or deadline, or the
   * response payload, stopped it), or a member's identity is not yet known.
   * The gap's item is the set's holder entity. */
  SetIncomplete = 5,
}

/** One row the answer cites that the caller did not receive, or one set it
 * lists that is not whole ([[RecallTraceDropReason.SetIncomplete]]). A gap
 * always makes the frame's `evidenceComplete` false; `evidenceComplete` can
 * also be false with no gap, when the required read did not finish or the
 * checked answer was stopped (visible in `checkedAnswer`). */
export interface RecallTraceGap {
  item: RecallTraceDroppedId;
  /** `null` when no stage recorded the removal: the lanes never surfaced the
   * row, which the per-stage counts say and the ledger cannot attribute. */
  reason: RecallTraceDropReason | null;
}

/** Which stage removed each row the answer cites but the caller did not
 * receive. */
export interface RecallTraceResolution {
  outcome: RecallTraceResolutionOutcome;
  gaps: RecallTraceGap[];
}

export interface RecallTraceScorerPromotion {
  scorer: string;
  memoryIds: bigint[];
}

export interface RecallTraceScore {
  memoryId: bigint;
  beforeWeight: number;
  afterWeight: number | null;
  rankBeforeDiversity: number | null;
  rankAfterDiversity: number | null;
}

export interface RecallTraceDiagnostics {
  lexicalTerms: string[];
  scorerPromotions: RecallTraceScorerPromotion[];
  scores: RecallTraceScore[];
  graphSeedIds: bigint[];
  graphPeerIds: bigint[];
  graphTruncations: number;
  multihop?: MultihopRecallTrace | null;
  /** How a passage recall judged whether it found anything. */
  relevance?: RecallTraceRelevance | null;
  /** Parts of the frame's evidence a read fault left out; empty when the
   * frame carries every claim and set the recall read. Omitted from the
   * wire when empty. */
  omittedEvidence: RecallTraceEvidencePart[];
}

/** The populations a passage recall measured from the space's answered
 * questions, and the evidence each judged hit held. Cosines are at the
 * statement-vector width. */
export interface RecallTraceRelevance {
  verdict: RecallRelevanceWire;
  /** Question-to-memory cosines: to the memory the question was generated
   * from, and to other memories. */
  memoryScale: RecallTraceCosineScale | null;
  /** Question-to-question cosines: two questions of one memory, and
   * questions of different memories. */
  questionScale: RecallTraceCosineScale | null;
  /** Question-to-statement cosines: a question to the statements of the
   * memory it was generated from, and a question to other memories'
   * statements or a memory's contrast question to its statements. */
  statementScale: RecallTraceCosineScale | null;
  /** Every judged candidate in rank order, including those a `NoMatch`
   * answer did not return. */
  hits: RecallTraceHitEvidence[];
}

/** Two measured cosine populations and the least measured cosine whose
 * confidence reaches one half. */
export interface RecallTraceCosineScale {
  answering: number;
  other: number;
  floor: number | null;
}

/** The evidence one judged hit held; each confidence is in `[0, 1]` with one
 * half its decision point. */
export interface RecallTraceHitEvidence {
  memoryId: bigint;
  cosine: number | null;
  memory: number | null;
  questionCosine: number | null;
  question: number | null;
  /** The cue's cosine to the memory's closest stored statement. */
  statementCosine: number | null;
  statement: number | null;
  terms: number | null;
  structured: boolean;
  confidence: number;
}

function optF32(value: number | null): unknown {
  return value === null ? null : f32(value);
}

function encodeRecallTraceCosineScale(scale: RecallTraceCosineScale): Map<string, unknown> {
  return new Map<string, unknown>([
    ["answering", scale.answering],
    ["other", scale.other],
    ["floor", optF32(scale.floor)],
  ]);
}

function decodeRecallTraceCosineScale(raw: unknown): RecallTraceCosineScale {
  const m = asMap(raw);
  return {
    answering: asU32(field(m, "answering")),
    other: asU32(field(m, "other")),
    floor: asOpt(field(m, "floor"), asFloat),
  };
}

function encodeRecallTraceRelevance(r: RecallTraceRelevance): Map<string, unknown> {
  return new Map<string, unknown>([
    ["verdict", r.verdict],
    ["memory_scale", r.memoryScale === null ? null : encodeRecallTraceCosineScale(r.memoryScale)],
    [
      "question_scale",
      r.questionScale === null ? null : encodeRecallTraceCosineScale(r.questionScale),
    ],
    [
      "statement_scale",
      r.statementScale === null ? null : encodeRecallTraceCosineScale(r.statementScale),
    ],
    [
      "hits",
      r.hits.map(
        (hit) =>
          new Map<string, unknown>([
            ["memory_id", hit.memoryId],
            ["cosine", optF32(hit.cosine)],
            ["memory", optF32(hit.memory)],
            ["question_cosine", optF32(hit.questionCosine)],
            ["question", optF32(hit.question)],
            ["statement_cosine", optF32(hit.statementCosine)],
            ["statement", optF32(hit.statement)],
            ["terms", optF32(hit.terms)],
            ["structured", hit.structured],
            ["confidence", f32(hit.confidence)],
          ]),
      ),
    ],
  ]);
}

function decodeRecallTraceRelevance(raw: unknown): RecallTraceRelevance {
  const m = asMap(raw);
  return {
    verdict: asWireEnum(field(m, "verdict"), RecallRelevanceWire) as RecallRelevanceWire,
    memoryScale: asOpt(field(m, "memory_scale"), decodeRecallTraceCosineScale),
    questionScale: asOpt(field(m, "question_scale"), decodeRecallTraceCosineScale),
    statementScale: asOpt(field(m, "statement_scale"), decodeRecallTraceCosineScale),
    hits: asArray(field(m, "hits")).map((value) => {
      const hit = asMap(value);
      return {
        memoryId: asU128(field(hit, "memory_id")),
        cosine: asOpt(field(hit, "cosine"), asFloat),
        memory: asOpt(field(hit, "memory"), asFloat),
        questionCosine: asOpt(field(hit, "question_cosine"), asFloat),
        question: asOpt(field(hit, "question"), asFloat),
        statementCosine: asOpt(field(hit, "statement_cosine"), asFloat),
        statement: asOpt(field(hit, "statement"), asFloat),
        terms: asOpt(field(hit, "terms"), asFloat),
        structured: asBool(field(hit, "structured")),
        confidence: asFloat(field(hit, "confidence")),
      };
    }),
  };
}

export type RecallTraceOccurrenceCap =
  | "record_seeds"
  | "peers"
  | "visited"
  | "candidates"
  | "hydration"
  | "deadline";

const occurrenceCaps: readonly RecallTraceOccurrenceCap[] = [
  "record_seeds",
  "peers",
  "visited",
  "candidates",
  "hydration",
  "deadline",
];

function occurrenceCap(value: unknown): RecallTraceOccurrenceCap {
  const cap = asStr(value);
  const result = occurrenceCaps.find((candidate) => candidate === cap);
  if (result === undefined) throw new CborError(`unknown occurrence cap: ${cap}`);
  return result;
}

/** How one memory was reached: `seed -[r1]-> entity -[r2]-> target`. */
export interface RecallTraceHopPath {
  seed: bigint;
  /** The seed's statement binding the entity; `null` when the seed binds it by
   * mention only. A 16-byte id. */
  r1: Uint8Array | null;
  /** The bridge entity: a 16-byte id. */
  entity: Uint8Array;
  /** The target's statement binding the entity; `null` when the target is
   * reached through a mention or a witnessed spelling. */
  r2: Uint8Array | null;
  target: bigint;
  /** The seed's fused score times the cue's similarity to the target's evidence. */
  pathScore: number;
  /** Edges from the seed: always 2. */
  depth: number;
  /** Whether the target entered the ranking through this path; `false` when a
   * direct lane had already found it. */
  admitted: boolean;
}

/** The second hop: seed memory, bridge entity, target memory. */
export interface RecallTraceHop {
  /** Index reads spent; never more than the hop's fixed bound. */
  reads: number;
  /** Bridges skipped because more memories mention them than one bridge may reach. */
  hubsSkipped: number;
  /** Steps refused because the target's text does not witness a spelling
   * consistent with the seed's. */
  stepsRejectedByWitness: number;
  /** One path per reached memory, strongest first. */
  paths: RecallTraceHopPath[];
}

/** Work performed by the occurrence walk and the second hop. */
export interface RecallTraceOccurrence {
  seeds: number;
  /** Reached memories no direct lane found, admitted below every lane candidate. */
  admissions: number;
  /** Distinct memories the walk and the hop reached, lane-found ones included. */
  reached: number;
  visited: number;
  cap: RecallTraceOccurrenceCap | null;
  hop: RecallTraceHop;
}

function encodeRecallTraceHop(h: RecallTraceHop): Map<string, unknown> {
  return new Map<string, unknown>([
    ["reads", h.reads],
    ["hubs_skipped", h.hubsSkipped],
    ["steps_rejected_by_witness", h.stepsRejectedByWitness],
    [
      "paths",
      h.paths.map(
        (path) =>
          new Map<string, unknown>([
            ["seed", path.seed],
            ["r1", path.r1 === null ? null : asUuidBytes(path.r1)],
            ["entity", asUuidBytes(path.entity)],
            ["r2", path.r2 === null ? null : asUuidBytes(path.r2)],
            ["target", path.target],
            ["path_score", f64(path.pathScore)],
            ["depth", path.depth],
            ["admitted", path.admitted],
          ]),
      ),
    ],
  ]);
}

function decodeRecallTraceHop(value: unknown): RecallTraceHop {
  const m = closedMap(value, ["reads", "hubs_skipped", "steps_rejected_by_witness", "paths"]);
  return {
    reads: asU64Number(field(m, "reads")),
    hubsSkipped: asU64Number(field(m, "hubs_skipped")),
    stepsRejectedByWitness: asU64Number(field(m, "steps_rejected_by_witness")),
    paths: asArray(field(m, "paths")).map((item) => {
      const path = closedMap(item, [
        "seed",
        "r1",
        "entity",
        "r2",
        "target",
        "path_score",
        "depth",
        "admitted",
      ]);
      return {
        seed: asU128(field(path, "seed")),
        r1: asOpt(field(path, "r1"), asUuidBytes),
        entity: asUuidBytes(field(path, "entity")),
        r2: asOpt(field(path, "r2"), asUuidBytes),
        target: asU128(field(path, "target")),
        pathScore: asFloat(field(path, "path_score")),
        depth: asU8(field(path, "depth")),
        admitted: asBool(field(path, "admitted")),
      };
    }),
  };
}

/** Per-stage observability for one traced RECALL. */
export interface RecallTrace {
  occurrence: RecallTraceOccurrence;
  retrievers: RecallTraceRetriever[];
  /** Semantic read work, one entry per space in first-read order. */
  spaceReads: RecallTraceSpaceRead[];
  filterChain: RecallTraceFilterChain;
  /** Post-fusion reordering outcome, carried on every traced recall. A
   * present block does not mean the cross-encoder ran; see
   * `RecallTraceRerank.applied`. */
  rerank: RecallTraceRerank | null;
  totalLatencyMs: number;
  /** Planning wall-time before any lane ran, in microseconds. Absent when
   * the recall executed a plan made elsewhere. */
  planMicros?: bigint;
  /** Microseconds spent reading the space's statistics. */
  planStatsMicros?: bigint;
  /** Microseconds of the bind stage, the recall's first execution stage:
   * binding the cue's subject slots against the space's inventory. Not part of
   * `planMicros`. Absent when the recall planned no binding. */
  bindMicros?: bigint;
  /** Full-detail mode only: per-fused-item score breakdown by contributing
   * lane. `null` when trace detail wasn't requested or fusion produced
   * nothing. */
  fusion: RecallTraceFusion | null;
  /** What happened between the post-fusion order and the rows handed to
   * resolution. Empty lists mean the stage moved and removed nothing. */
  assembly: RecallTraceAssembly;
  /** Which stage removed each row the answer cites but the caller did not
   * receive. This is what accounts for `evidenceComplete = false`. */
  resolution: RecallTraceResolution;
  /** Query vector cache lookup for this recall. */
  embed: RecallTraceEmbed;
  diagnostics: RecallTraceDiagnostics;
  /** Discovery graph walk trace when one ran. Checked paths omit this trace. */
  walk?: RecallTraceWalk;
}

/** What a recall's graph walk did, on a traced recall that planned a chain. */
export interface RecallTraceWalk {
  /** One entry per depth the walk reached, in order. */
  depths: RecallTraceWalkDepth[];
  refused: RecallTraceWalkRefusals;
  /** Edges skipped because their far entity was already on the path. */
  cyclesSkipped: number;
  /** Steps refused because the bridge entity's spellings in the two edges'
   * evidence do not nest. */
  witnessRejects: number;
  /** Why the walk stopped before every state took every relation; null when
   * it ran out of states to expand. */
  stop: RecallTraceWalkStop | null;
  /** Range reads, each one relation sense at one end of one entity. */
  reads: number;
  elapsedUs: bigint;
  /** The slowest single range read, the walk's deadline reserve. */
  slowestReadUs: bigint;
  /** One entry per path on the frame, in frame order. */
  paths: RecallTraceWalkPath[];
}

/** One depth of a walk. */
export interface RecallTraceWalkDepth {
  /** Index rows this depth was allowed. */
  rowsAllowed: number;
  rowsRead: number;
  statesExpanded: number;
  /** States left unexpanded when the depth's allowance ran out. */
  pruned: number;
  /** Range reads that left rows past their share unread. */
  truncated: number;
}

/** Claims a walk read and did not step, by reason. */
export interface RecallTraceWalkRefusals {
  superseded: number;
  denied: number;
  modality: number;
  unbound: number;
  notAdmitted: number;
  /** Terminal claims whose event falls outside the cue's event window. */
  outOfWindow: number;
}

/** Where and why a walk stopped. */
export interface RecallTraceWalkStop {
  reason: PathStopWire;
  /** The one-based depth whose read the walk did not make. */
  depth: number;
}

/** Whether one path on the frame reserved a place on the page. */
export interface RecallTraceWalkPath {
  complete: boolean;
  /** Page places the path's evidence memories took that no lane had filled. */
  reserved: number;
}

function encodeRecallTraceWalk(w: RecallTraceWalk): Map<string, unknown> {
  return new Map<string, unknown>([
    [
      "depths",
      w.depths.map(
        (d) =>
          new Map<string, unknown>([
            ["rows_allowed", d.rowsAllowed],
            ["rows_read", d.rowsRead],
            ["states_expanded", d.statesExpanded],
            ["pruned", d.pruned],
            ["truncated", d.truncated],
          ]),
      ),
    ],
    [
      "refused",
      new Map<string, unknown>([
        ["superseded", w.refused.superseded],
        ["denied", w.refused.denied],
        ["modality", w.refused.modality],
        ["unbound", w.refused.unbound],
        ["not_admitted", w.refused.notAdmitted],
        ["out_of_window", w.refused.outOfWindow],
      ]),
    ],
    ["cycles_skipped", w.cyclesSkipped],
    ["witness_rejects", w.witnessRejects],
    [
      "stop",
      w.stop === null
        ? null
        : new Map<string, unknown>([
            ["reason", w.stop.reason],
            ["depth", w.stop.depth],
          ]),
    ],
    ["reads", w.reads],
    ["elapsed_us", w.elapsedUs],
    ["slowest_read_us", w.slowestReadUs],
    [
      "paths",
      w.paths.map(
        (p) =>
          new Map<string, unknown>([
            ["complete", p.complete],
            ["reserved", p.reserved],
          ]),
      ),
    ],
  ]);
}

function decodeRecallTraceWalk(value: unknown): RecallTraceWalk {
  const m = closedMap(value, [
    "depths",
    "refused",
    "cycles_skipped",
    "witness_rejects",
    "stop",
    "reads",
    "elapsed_us",
    "slowest_read_us",
    "paths",
  ]);
  const refused = closedMap(field(m, "refused"), [
    "superseded",
    "denied",
    "modality",
    "unbound",
    "not_admitted",
    "out_of_window",
  ]);
  return {
    depths: asArray(field(m, "depths")).map((raw) => {
      const d = closedMap(raw, [
        "rows_allowed",
        "rows_read",
        "states_expanded",
        "pruned",
        "truncated",
      ]);
      return {
        rowsAllowed: asU32(field(d, "rows_allowed")),
        rowsRead: asU32(field(d, "rows_read")),
        statesExpanded: asU32(field(d, "states_expanded")),
        pruned: asU32(field(d, "pruned")),
        truncated: asU32(field(d, "truncated")),
      };
    }),
    refused: {
      superseded: asU32(field(refused, "superseded")),
      denied: asU32(field(refused, "denied")),
      modality: asU32(field(refused, "modality")),
      unbound: asU32(field(refused, "unbound")),
      notAdmitted: asU32(field(refused, "not_admitted")),
      outOfWindow: asU32(field(refused, "out_of_window")),
    },
    cyclesSkipped: asU32(field(m, "cycles_skipped")),
    witnessRejects: asU32(field(m, "witness_rejects")),
    stop: asOpt(field(m, "stop"), (raw) => {
      const stop = closedMap(raw, ["reason", "depth"]);
      return {
        reason: asTextEnum(field(stop, "reason"), pathStops),
        depth: asU8(field(stop, "depth")),
      };
    }),
    reads: asU32(field(m, "reads")),
    elapsedUs: asU64(field(m, "elapsed_us")),
    slowestReadUs: asU64(field(m, "slowest_read_us")),
    paths: asArray(field(m, "paths")).map((raw) => {
      const p = closedMap(raw, ["complete", "reserved"]);
      return { complete: asBool(field(p, "complete")), reserved: asU8(field(p, "reserved")) };
    }),
  };
}

function encodeRecallTraceCandidate(c: RecallTraceCandidate): Map<string, unknown> {
  return new Map<string, unknown>([
    ["item_id", c.itemId],
    ["kind", c.kind],
    ["text", c.text],
    ["score", f32(c.score)],
  ]);
}

function decodeRecallTraceCandidate(value: unknown): RecallTraceCandidate {
  const c = asMap(value);
  return {
    itemId: asU128(field(c, "item_id")),
    kind: asWireEnum(field(c, "kind"), RecallCandidateKind) as RecallCandidateKind,
    text: asStr(field(c, "text")),
    score: asFloat(field(c, "score")),
  };
}

function encodeRecallTraceDroppedId(d: RecallTraceDroppedId): Map<string, unknown> {
  return new Map<string, unknown>([
    ["kind", d.kind],
    ["id", d.id],
  ]);
}

function decodeRecallTraceDroppedId(value: unknown): RecallTraceDroppedId {
  const d = asMap(value);
  return {
    kind: asWireEnum(field(d, "kind"), RankedItemKindWire) as RankedItemKindWire,
    id: asU128(field(d, "id")),
  };
}

function encodeRecallTraceStatementSource(s: RecallTraceStatementSource): Map<string, unknown> {
  return new Map<string, unknown>([
    ["memory_id", s.memoryId],
    ["statement_id", s.statementId],
    ["fused_rank", s.fusedRank],
    ["fused_score", f32(s.fusedScore)],
  ]);
}

function decodeRecallTraceStatementSource(value: unknown): RecallTraceStatementSource {
  const s = asMap(value);
  return {
    memoryId: asU128(field(s, "memory_id")),
    statementId: asUuidBytes(field(s, "statement_id")),
    fusedRank: asU32(field(s, "fused_rank")),
    fusedScore: asFloat(field(s, "fused_score")),
  };
}

function encodeRecallTraceProjectorDrop(d: RecallTraceProjectorDrop): Map<string, unknown> {
  return new Map<string, unknown>([
    ["item", encodeRecallTraceDroppedId(d.item)],
    ["cause", d.cause],
  ]);
}

function decodeRecallTraceProjectorDrop(value: unknown): RecallTraceProjectorDrop {
  const d = asMap(value);
  return {
    item: decodeRecallTraceDroppedId(field(d, "item")),
    cause: asWireEnum(
      field(d, "cause"),
      RecallTraceProjectorDropCause,
    ) as RecallTraceProjectorDropCause,
  };
}

function encodeRecallTraceGap(g: RecallTraceGap): Map<string, unknown> {
  return new Map<string, unknown>([
    ["item", encodeRecallTraceDroppedId(g.item)],
    // An explicit null, never omitted: "no stage recorded the removal" is an
    // answer, not an absent field.
    ["reason", g.reason],
  ]);
}

function decodeRecallTraceGap(value: unknown): RecallTraceGap {
  const g = asMap(value);
  return {
    item: decodeRecallTraceDroppedId(field(g, "item")),
    reason: asOpt(
      field(g, "reason"),
      (v) => asWireEnum(v, RecallTraceDropReason) as RecallTraceDropReason,
    ),
  };
}

function encodeRecallTraceAssembly(a: RecallTraceAssembly): Map<string, unknown> {
  return new Map<string, unknown>([
    ["graph_only", a.graphOnly],
    ["statement_sourced", a.statementSourced.map(encodeRecallTraceStatementSource)],
    ["projector_dropped", a.projectorDropped.map(encodeRecallTraceProjectorDrop)],
    ["order_into_resolution", a.orderIntoResolution],
  ]);
}

function decodeRecallTraceAssembly(value: unknown): RecallTraceAssembly {
  const a = asMap(value);
  return {
    graphOnly: asArray(field(a, "graph_only")).map(asU128),
    statementSourced: asArray(field(a, "statement_sourced")).map(decodeRecallTraceStatementSource),
    projectorDropped: asArray(field(a, "projector_dropped")).map(decodeRecallTraceProjectorDrop),
    orderIntoResolution: asArray(field(a, "order_into_resolution")).map(asU128),
  };
}

function encodeRecallTraceResolution(r: RecallTraceResolution): Map<string, unknown> {
  return new Map<string, unknown>([
    ["outcome", r.outcome],
    ["gaps", r.gaps.map(encodeRecallTraceGap)],
  ]);
}

function decodeRecallTraceResolution(value: unknown): RecallTraceResolution {
  const r = asMap(value);
  return {
    outcome: asWireEnum(
      field(r, "outcome"),
      RecallTraceResolutionOutcome,
    ) as RecallTraceResolutionOutcome,
    gaps: asArray(field(r, "gaps")).map(decodeRecallTraceGap),
  };
}

function encodeRecallTraceEmbed(e: RecallTraceEmbed): Map<string, unknown> {
  const m = new Map<string, unknown>([
    ["cue_latency_ms", f64(e.cueLatencyMs)],
    ["query_latency_ms", f64(e.queryLatencyMs)],
    ["query_reused_cue", e.queryReusedCue],
  ]);
  if (e.queryHedgeFired) m.set("query_hedge_fired", true);
  if (e.queryHedgeWon) m.set("query_hedge_won", true);
  if (e.semanticUnavailable) m.set("semantic_unavailable", true);
  return m;
}

function decodeRecallTraceEmbed(value: unknown): RecallTraceEmbed {
  const e = asMap(value);
  return {
    cueLatencyMs: asFloat(field(e, "cue_latency_ms")),
    queryLatencyMs: asFloat(field(e, "query_latency_ms")),
    queryReusedCue: asBool(field(e, "query_reused_cue")),
    queryHedgeFired: e.has("query_hedge_fired") ? asBool(e.get("query_hedge_fired")) : false,
    queryHedgeWon: e.has("query_hedge_won") ? asBool(e.get("query_hedge_won")) : false,
    semanticUnavailable: e.has("semantic_unavailable")
      ? asBool(e.get("semantic_unavailable"))
      : false,
  };
}

function encodeRecallTraceSpaceTip(t: RecallTraceSpaceTip): Map<string, unknown> {
  return new Map<string, unknown>([
    ["frames", t.frames],
    ["rows", t.rows],
  ]);
}

function decodeRecallTraceSpaceTip(value: unknown): RecallTraceSpaceTip {
  const t = asMap(value);
  return { frames: asU64(field(t, "frames")), rows: asU64(field(t, "rows")) };
}

function encodeRecallTraceVectorPlan(p: RecallTraceVectorPlan): Map<string, unknown> {
  return new Map<string, unknown>([
    ["path", p.path],
    ["regime", p.regime],
    ["ef", p.ef],
    ["rows", p.rows],
    ["estimate_micros", p.estimateMicros],
    ["share_micros", p.shareMicros],
    ["index_wanted", p.indexWanted],
  ]);
}

function decodeRecallTraceVectorPlan(value: unknown): RecallTraceVectorPlan {
  const p = asMap(value);
  return {
    path: asWireEnum(field(p, "path"), RecallTraceVectorPath) as RecallTraceVectorPath,
    regime: asWireEnum(field(p, "regime"), RecallTraceVectorRegime) as RecallTraceVectorRegime,
    ef: asOpt(p.get("ef"), asU32),
    rows: asOpt(p.get("rows"), asU64),
    estimateMicros: asOpt(p.get("estimate_micros"), asU64),
    shareMicros: asOpt(p.get("share_micros"), asU64),
    indexWanted: asBool(field(p, "index_wanted")),
  };
}

function encodeRecallTraceDiskIvf(work: RecallTraceDiskIvf): Map<string, unknown> {
  return new Map<string, unknown>([
    ["planned_lists", asU64(work.plannedLists)],
    ["lists_read", asU64(work.listsRead)],
    ["chunks_opened", asU64(work.chunksOpened)],
    ["chunks_erased", asU64(work.chunksErased)],
    ["codes_scored", asU64(work.codesScored)],
    ["rows_opened", asU64(work.rowsOpened)],
    ["rows_reranked", asU64(work.rowsReranked)],
    ["bytes_read", asU64(work.bytesRead)],
    ["cache_hits", asU64(work.cacheHits)],
    ["cache_temperature", asWireEnum(work.cacheTemperature, RecallTraceIvfCacheTemperature)],
    ["io_wait_us", asU64(work.ioWaitUs)],
    ["hop_us", asU64(work.hopUs)],
    ["complete", asBool(work.complete)],
  ]);
}

function decodeRecallTraceDiskIvf(value: unknown): RecallTraceDiskIvf {
  const work = asMap(value);
  return {
    plannedLists: asU64(field(work, "planned_lists")),
    listsRead: asU64(field(work, "lists_read")),
    chunksOpened: asU64(field(work, "chunks_opened")),
    chunksErased: asU64(field(work, "chunks_erased")),
    codesScored: asU64(field(work, "codes_scored")),
    rowsOpened: asU64(field(work, "rows_opened")),
    rowsReranked: asU64(field(work, "rows_reranked")),
    bytesRead: asU64(field(work, "bytes_read")),
    cacheHits: asU64(field(work, "cache_hits")),
    cacheTemperature: asWireEnum(
      field(work, "cache_temperature"),
      RecallTraceIvfCacheTemperature,
    ) as RecallTraceIvfCacheTemperature,
    ioWaitUs: asU64(field(work, "io_wait_us")),
    hopUs: asU64(field(work, "hop_us")),
    complete: asBool(field(work, "complete")),
  };
}

function validateDiskIvfWork(strategy: RecallTraceReadStrategy, hasWork: boolean): void {
  if ((strategy === RecallTraceReadStrategy.DiskIvf) !== hasWork) {
    throw new CborError("disk_ivf work must accompany exactly the disk IVF read strategy");
  }
}

function encodeRecallTraceSpaceRead(r: RecallTraceSpaceRead): Map<string, unknown> {
  const strategy = asWireEnum(r.strategy, RecallTraceReadStrategy) as RecallTraceReadStrategy;
  validateDiskIvfWork(strategy, r.diskIvf != null);
  const value = new Map<string, unknown>([
    ["space", asUuidBytes(r.space)],
    ["tip", r.tip === null ? null : encodeRecallTraceSpaceTip(r.tip)],
    ["coverage", r.coverage],
    ["strategy", strategy],
    ["frames_opened", r.framesOpened],
    ["rows_visited", r.rowsVisited],
    ["rows_scored", r.rowsScored],
    ["rows_dropped_dead", r.rowsDroppedDead],
    ["hits", r.hits],
    ["latency_micros", r.latencyMicros],
    ["planned", encodeNullable(r.planned, encodeRecallTraceVectorPlan)],
  ]);
  setOptional(value, "disk_ivf", r.diskIvf, encodeRecallTraceDiskIvf);
  return value;
}

function decodeRecallTraceSpaceRead(value: unknown): RecallTraceSpaceRead {
  const r = asMap(value);
  const tip = r.get("tip");
  const strategy = asWireEnum(
    field(r, "strategy"),
    RecallTraceReadStrategy,
  ) as RecallTraceReadStrategy;
  const work = r.get("disk_ivf");
  validateDiskIvfWork(strategy, work != null);
  return {
    space: asUuidBytes(field(r, "space")),
    tip: tip == null ? null : decodeRecallTraceSpaceTip(tip),
    coverage: asWireEnum(field(r, "coverage"), RecallTraceCoverage) as RecallTraceCoverage,
    strategy,
    framesOpened: asOpt(r.get("frames_opened"), asU64),
    rowsVisited: asOpt(r.get("rows_visited"), asU64),
    rowsScored: asOpt(r.get("rows_scored"), asU64),
    rowsDroppedDead: asOpt(r.get("rows_dropped_dead"), asU64),
    hits: asU64(field(r, "hits")),
    latencyMicros: asU64(field(r, "latency_micros")),
    planned: asOpt(r.get("planned"), decodeRecallTraceVectorPlan),
    ...(work == null ? {} : { diskIvf: decodeRecallTraceDiskIvf(work) }),
  };
}

function encodeRecallTraceDiagnostics(diagnostics: RecallTraceDiagnostics): Map<string, unknown> {
  return new Map<string, unknown>([
    ["lexical_terms", diagnostics.lexicalTerms],
    [
      "scorer_promotions",
      diagnostics.scorerPromotions.map(
        (item) =>
          new Map<string, unknown>([
            ["scorer", item.scorer],
            ["memory_ids", item.memoryIds],
          ]),
      ),
    ],
    [
      "scores",
      diagnostics.scores.map(
        (item) =>
          new Map<string, unknown>([
            ["memory_id", item.memoryId],
            ["before_weight", f64(item.beforeWeight)],
            ["after_weight", item.afterWeight === null ? null : f64(item.afterWeight)],
            ["rank_before_diversity", item.rankBeforeDiversity],
            ["rank_after_diversity", item.rankAfterDiversity],
          ]),
      ),
    ],
    ["graph_seed_ids", diagnostics.graphSeedIds],
    ["graph_peer_ids", diagnostics.graphPeerIds],
    ["graph_truncations", diagnostics.graphTruncations],
    ...optionalField("multihop", diagnostics.multihop, encodeMultihopRecallTrace),
    ...optionalField("relevance", diagnostics.relevance, encodeRecallTraceRelevance),
    ...(diagnostics.omittedEvidence.length > 0
      ? ([["omitted_evidence", diagnostics.omittedEvidence]] as [string, unknown][])
      : []),
  ]);
}

function decodeRecallTraceDiagnostics(raw: unknown): RecallTraceDiagnostics {
  const diagnostics = asMap(raw);
  return {
    lexicalTerms: asArray(field(diagnostics, "lexical_terms")).map(asStr),
    scorerPromotions: asArray(field(diagnostics, "scorer_promotions")).map((value) => {
      const item = asMap(value);
      return {
        scorer: asStr(field(item, "scorer")),
        memoryIds: asArray(field(item, "memory_ids")).map(asU128),
      };
    }),
    scores: asArray(field(diagnostics, "scores")).map((value) => {
      const item = asMap(value);
      return {
        memoryId: asU128(field(item, "memory_id")),
        beforeWeight: asFloat(field(item, "before_weight")),
        afterWeight: asOpt(field(item, "after_weight"), asFloat),
        rankBeforeDiversity: asOpt(field(item, "rank_before_diversity"), asU32),
        rankAfterDiversity: asOpt(field(item, "rank_after_diversity"), asU32),
      };
    }),
    graphSeedIds: asArray(field(diagnostics, "graph_seed_ids")).map(asU128),
    graphPeerIds: asArray(field(diagnostics, "graph_peer_ids")).map(asU128),
    graphTruncations: asU64Number(field(diagnostics, "graph_truncations")),
    ...(diagnostics.has("multihop")
      ? { multihop: asOpt(diagnostics.get("multihop"), decodeMultihopRecallTrace) }
      : {}),
    ...(diagnostics.has("relevance")
      ? { relevance: asOpt(diagnostics.get("relevance"), decodeRecallTraceRelevance) }
      : {}),
    omittedEvidence: diagnostics.has("omitted_evidence")
      ? asArray(field(diagnostics, "omitted_evidence")).map((part) =>
          asTextEnum(part, recallTraceEvidenceParts),
        )
      : [],
  };
}

function encodeRecallTrace(t: RecallTrace): Map<string, unknown> {
  return new Map<string, unknown>([
    [
      "occurrence",
      new Map<string, unknown>([
        ["seeds", t.occurrence.seeds],
        ["admissions", t.occurrence.admissions],
        ["reached", t.occurrence.reached],
        ["visited", t.occurrence.visited],
        ["cap", t.occurrence.cap],
        ["hop", encodeRecallTraceHop(t.occurrence.hop)],
      ]),
    ],
    [
      "retrievers",
      t.retrievers.map(
        (r) =>
          new Map<string, unknown>([
            ["name", r.name],
            ["lane", r.lane],
            ["status", r.status],
            ["status_detail", r.statusDetail],
            ["latency_ms", f64(r.latencyMs)],
            ["candidate_count", r.candidateCount],
            ["candidates", r.candidates.map(encodeRecallTraceCandidate)],
          ]),
      ),
    ],
    ["space_reads", t.spaceReads.map(encodeRecallTraceSpaceRead)],
    [
      "filter_chain",
      new Map<string, unknown>([
        ["before", t.filterChain.before],
        ["after_salience", t.filterChain.afterSalience],
        ["after_type", t.filterChain.afterType],
        ["after_temporal", t.filterChain.afterTemporal],
        ["after_confidence", t.filterChain.afterConfidence],
        ["after_tombstone", t.filterChain.afterTombstone],
        ["after_supersession", t.filterChain.afterSupersession],
        ["after_as_of", t.filterChain.afterAsOf],
        ["after_summary", t.filterChain.afterSummary],
        ["after_limit", t.filterChain.afterLimit],
        ["dropped_by_salience", t.filterChain.droppedBySalience.map(encodeRecallTraceDroppedId)],
        ["dropped_by_type", t.filterChain.droppedByType],
        ["dropped_by_temporal", t.filterChain.droppedByTemporal],
        ["dropped_by_confidence", t.filterChain.droppedByConfidence],
        ["dropped_by_tombstone", t.filterChain.droppedByTombstone],
        [
          "dropped_by_supersession",
          t.filterChain.droppedBySupersession.map(encodeRecallTraceDroppedId),
        ],
        ["dropped_by_as_of", t.filterChain.droppedByAsOf.map(encodeRecallTraceDroppedId)],
        ["dropped_by_summary", t.filterChain.droppedBySummary.map(encodeRecallTraceDroppedId)],
        ["dropped_by_limit", t.filterChain.droppedByLimit.map(encodeRecallTraceDroppedId)],
      ]),
    ],
    [
      "rerank",
      t.rerank === null
        ? null
        : new Map<string, unknown>([
            ["applied", t.rerank.applied],
            ["candidates", t.rerank.candidates],
            ["latency_ms", f64(t.rerank.latencyMs)],
            ["before_order", t.rerank.beforeOrder],
            ["after_order", t.rerank.afterOrder],
          ]),
    ],
    ["total_latency_ms", f64(t.totalLatencyMs)],
    ...optionalField("plan_micros", t.planMicros, asU64),
    ...optionalField("plan_stats_micros", t.planStatsMicros, asU64),
    ...optionalField("bind_micros", t.bindMicros, asU64),
    [
      "fusion",
      t.fusion === null
        ? null
        : new Map<string, unknown>([
            [
              "items",
              t.fusion.items.map(
                (i) =>
                  new Map<string, unknown>([
                    ["memory_id", i.memoryId],
                    ["rrf_score", f32(i.rrfScore)],
                    ["lane_scores", i.laneScores.map(([name, score]) => [name, f32(score)])],
                  ]),
              ),
            ],
          ]),
    ],
    ["assembly", encodeRecallTraceAssembly(t.assembly)],
    ["resolution", encodeRecallTraceResolution(t.resolution)],
    ["embed", encodeRecallTraceEmbed(t.embed)],
    ["diagnostics", encodeRecallTraceDiagnostics(t.diagnostics)],
    ...optionalField("walk", t.walk, encodeRecallTraceWalk),
  ]);
}

function decodeRecallTrace(value: unknown): RecallTrace {
  const m = asMap(value);
  const fc = asMap(field(m, "filter_chain"));
  const occurrence = closedMap(field(m, "occurrence"), [
    "seeds",
    "admissions",
    "reached",
    "visited",
    "cap",
    "hop",
  ]);
  return {
    occurrence: {
      seeds: asU64Number(field(occurrence, "seeds")),
      admissions: asU64Number(field(occurrence, "admissions")),
      reached: asU64Number(field(occurrence, "reached")),
      visited: asU64Number(field(occurrence, "visited")),
      cap: asOpt(field(occurrence, "cap"), occurrenceCap),
      hop: decodeRecallTraceHop(field(occurrence, "hop")),
    },
    diagnostics: decodeRecallTraceDiagnostics(field(m, "diagnostics")),
    retrievers: asArray(field(m, "retrievers")).map((v) => {
      const r = asMap(v);
      return {
        name: asWireEnum(field(r, "name"), RetrieverNameWire) as RetrieverNameWire,
        lane: asTextEnum(field(r, "lane"), recallTraceLaneValues),
        status: asWireEnum(
          field(r, "status"),
          RecallTraceRetrieverStatus,
        ) as RecallTraceRetrieverStatus,
        statusDetail: asStr(field(r, "status_detail")),
        latencyMs: asFloat(field(r, "latency_ms")),
        candidateCount: asU32(field(r, "candidate_count")),
        candidates: asArray(field(r, "candidates")).map(decodeRecallTraceCandidate),
      };
    }),
    spaceReads: asArray(field(m, "space_reads")).map(decodeRecallTraceSpaceRead),
    filterChain: {
      before: asU32(field(fc, "before")),
      afterSalience: asU32(field(fc, "after_salience")),
      afterType: asU32(field(fc, "after_type")),
      afterTemporal: asU32(field(fc, "after_temporal")),
      afterConfidence: asU32(field(fc, "after_confidence")),
      afterTombstone: asU32(field(fc, "after_tombstone")),
      afterSupersession: asU32(field(fc, "after_supersession")),
      afterAsOf: asU32(field(fc, "after_as_of")),
      afterSummary: asU32(field(fc, "after_summary")),
      afterLimit: asU32(field(fc, "after_limit")),
      droppedBySalience: asArray(field(fc, "dropped_by_salience")).map(decodeRecallTraceDroppedId),
      droppedByType: asArray(field(fc, "dropped_by_type")).map(asU128),
      droppedByTemporal: asArray(field(fc, "dropped_by_temporal")).map(asU128),
      droppedByConfidence: asArray(field(fc, "dropped_by_confidence")).map(asU128),
      droppedByTombstone: asArray(field(fc, "dropped_by_tombstone")).map(asU128),
      droppedBySupersession: asArray(field(fc, "dropped_by_supersession")).map(
        decodeRecallTraceDroppedId,
      ),
      droppedByAsOf: asArray(field(fc, "dropped_by_as_of")).map(decodeRecallTraceDroppedId),
      droppedBySummary: asArray(field(fc, "dropped_by_summary")).map(decodeRecallTraceDroppedId),
      droppedByLimit: asArray(field(fc, "dropped_by_limit")).map(decodeRecallTraceDroppedId),
    },
    rerank: asOpt(field(m, "rerank"), (v) => {
      const rr = asMap(v);
      return {
        applied: asBool(field(rr, "applied")),
        candidates: asU32(field(rr, "candidates")),
        latencyMs: asFloat(field(rr, "latency_ms")),
        beforeOrder: asArray(field(rr, "before_order")).map(asU128),
        afterOrder: asArray(field(rr, "after_order")).map(asU128),
      };
    }),
    totalLatencyMs: asFloat(field(m, "total_latency_ms")),
    ...(m.get("plan_micros") != null ? { planMicros: asU64(field(m, "plan_micros")) } : {}),
    ...(m.get("plan_stats_micros") != null
      ? { planStatsMicros: asU64(field(m, "plan_stats_micros")) }
      : {}),
    ...(m.get("bind_micros") != null ? { bindMicros: asU64(field(m, "bind_micros")) } : {}),
    fusion: asOpt(field(m, "fusion"), (v) => {
      const fu = asMap(v);
      return {
        items: asArray(field(fu, "items")).map((iv) => {
          const i = asMap(iv);
          return {
            memoryId: asU128(field(i, "memory_id")),
            rrfScore: asFloat(field(i, "rrf_score")),
            laneScores: asArray(field(i, "lane_scores")).map((lsv) => {
              const ls = asArray(lsv);
              return [
                asWireEnum(ls[0], RetrieverNameWire) as RetrieverNameWire,
                asFloat(ls[1]),
              ] as [RetrieverNameWire, number];
            }),
          };
        }),
      };
    }),
    assembly: decodeRecallTraceAssembly(field(m, "assembly")),
    resolution: decodeRecallTraceResolution(field(m, "resolution")),
    embed: decodeRecallTraceEmbed(field(m, "embed")),
    ...(m.has("walk") ? { walk: decodeRecallTraceWalk(field(m, "walk")) } : {}),
  };
}

// ---------------------------------------------------------------------------
// FORGET.
// ---------------------------------------------------------------------------

/** FORGET (`0x0024`): tombstone or hard-zero a memory by id. */
export interface ForgetRequest {
  memoryId: bigint;
  mode: ForgetMode;
  txnId: WireUuid | null;
  /** Effective identity this forget runs as. `null` (CBOR-omitted) runs as
   * the connection's own key-bound identity. */
  actAs?: ActAs | null;
}

/** Encode a FORGET (`0x0024`) request. */
export function encodeForget(p: ForgetRequest): Uint8Array {
  return toCbor(
    requestMapWithActAs(
      [
        ["memory_id", p.memoryId],
        ["mode", p.mode],
        ["txn_id", p.txnId],
      ],
      p.actAs,
    ),
  );
}

/** Decode a FORGET (`0x0024`) request payload. */
export function decodeForget(bytes: Uint8Array): ForgetRequest {
  const m = asMap(fromCbor(bytes));
  return {
    memoryId: asU128(field(m, "memory_id")),
    mode: asU8(field(m, "mode")),
    txnId: asOptUuidBytes(field(m, "txn_id")),
    actAs: decodeOptActAs(m),
  };
}

/** FORGET_RESP (`0x00A4`): the disposition applied and when it took effect. */
export interface ForgetResponse {
  memoryId: bigint;
  wasAlreadyForgotten: boolean;
  edgesRemoved: number;
  /** Unix nanosecond restore deadline for a soft forget. */
  restoreUntil: bigint | null;
}

/** Encode a FORGET_RESP (`0x00A4`) payload. */
export function encodeForgetResponse(p: ForgetResponse): Uint8Array {
  return toCbor(
    new Map<string, unknown>([
      ["memory_id", p.memoryId],
      ["was_already_forgotten", p.wasAlreadyForgotten],
      ["edges_removed", p.edgesRemoved],
      ["restore_until", p.restoreUntil],
    ]),
  );
}

/** Decode a FORGET_RESP (`0x00A4`) payload. */
export function decodeForgetResponse(bytes: Uint8Array): ForgetResponse {
  const m = asMap(fromCbor(bytes));
  return {
    memoryId: asU128(field(m, "memory_id")),
    wasAlreadyForgotten: asBool(field(m, "was_already_forgotten")),
    edgesRemoved: asU32(field(m, "edges_removed")),
    restoreUntil: asOpt(field(m, "restore_until"), asU64),
  };
}

// ---------------------------------------------------------------------------
// ERROR.
// ---------------------------------------------------------------------------

export type MemoryLifecycleReason =
  | "already_superseded"
  | "forgotten"
  | "hard_forgotten"
  | "restore_window_closed";

/** Structured details on an ERROR frame. Input details are nullable.
 * Lifecycle conflicts can carry a reason. The retry hint is on the frame. */
export interface ErrorDetails {
  field: string | null;
  expected: string | null;
  actual: string | null;
  lifecycleReason?: MemoryLifecycleReason;
}

/** ERROR (`0x00FF`): the server's structured failure frame — category, code, message, and optional retry-after. */
export interface ErrorResponse {
  code: number;
  category: ErrorCategoryWire;
  message: string;
  details: ErrorDetails | null;
  retryAfterMs: number | null;
}

/** Encode an ERROR (`0x00FF`) frame. */
export function encodeError(p: ErrorResponse): Uint8Array {
  const reason = p.details?.lifecycleReason;
  return toCbor(
    new Map<string, unknown>([
      ["code", p.code],
      ["category", p.category],
      ["message", p.message],
      [
        "details",
        p.details === null
          ? null
          : new Map<string, unknown>([
              ["field", p.details.field],
              ["expected", p.details.expected],
              ["actual", p.details.actual],
              ...(reason === undefined ? [] : [["lifecycle_reason", reason] as const]),
            ]),
      ],
      ["retry_after_ms", p.retryAfterMs],
    ]),
  );
}

/** Decode an ERROR (`0x00FF`) frame payload. */
const ERROR_CODES = new Set([
  0x0001, 0x0002, 0x0003, 0x0004, 0x0006, 0x0007, 0x0008, 0x000a, 0x0021, 0x0022, 0x0023, 0x0024,
  0x0025, 0x0030, 0x0031, 0x0032, 0x0033, 0x0040, 0x0043, 0x0044, 0x004b, 0x004c, 0x004d, 0x004e,
  0x004f, 0x0050, 0x0051, 0x0052, 0x0053, 0x0054, 0x0060, 0x0061, 0x0062, 0x0063, 0x0064, 0x0065,
  0x0066, 0x0067, 0x0068, 0x0070, 0x0071, 0x0072, 0x0073, 0x0074, 0x0076, 0x0077, 0x0080, 0x0081,
  0x0082, 0x0083, 0x0084, 0x0085, 0x0090, 0x0091, 0x0092, 0x0093, 0x0094, 0x0095, 0x00a0, 0x00a1,
  0x00a2, 0x0130, 0x0131, 0x0132, 0x0133, 0x0140, 0x0141, 0x0142, 0x0160, 0x0161, 0x0170, 0x0171,
  0x0172,
]);

export function decodeError(bytes: Uint8Array): ErrorResponse {
  const m = closedMap(fromCbor(bytes), [
    "code",
    "category",
    "message",
    "details",
    "retry_after_ms",
  ]);
  const code = asU16(field(m, "code"));
  if (!ERROR_CODES.has(code)) throw new CborError(`unknown error code: ${code}`);
  return {
    code,
    category: asWireEnum(field(m, "category"), ErrorCategoryWire) as ErrorCategoryWire,
    message: asStr(field(m, "message")),
    details: asOpt(field(m, "details"), (v) => {
      const d = asMap(v);
      const details: ErrorDetails = {
        field: asOpt(field(d, "field"), asStr),
        expected: asOpt(field(d, "expected"), asStr),
        actual: asOpt(field(d, "actual"), asStr),
      };
      if (d.has("lifecycle_reason")) {
        details.lifecycleReason = asTextVariant<MemoryLifecycleReason>(
          field(d, "lifecycle_reason"),
          ["already_superseded", "forgotten", "hard_forgotten", "restore_window_closed"],
        );
      }
      return details;
    }),
    retryAfterMs: asOpt(field(m, "retry_after_ms"), asU32),
  };
}

// ---------------------------------------------------------------------------
// Typed-graph payloads.
// ---------------------------------------------------------------------------

/**
 * Statement kind. The fieldless variants encode as a variant-name text string
 * ("Fact"/"Preference"/"Event"/"Attribute"/"Relation"/"Directive"); the
 * open-ended `Custom` variant carries a single storage byte and encodes as a
 * one-entry CBOR map `{"Custom": <byte>}` (ciborium newtype-variant). The
 * storage-byte map is 0=Fact, 1=Preference, 2=Event, 3=Attribute, 4=Relation,
 * 5=Directive, and >=6 ⇒ Custom(byte).
 */
export type StatementKindWire =
  | "Fact"
  | "Preference"
  | "Event"
  | "Attribute"
  | "Relation"
  | "Directive"
  | { Custom: number };

function encodeStatementKind(k: StatementKindWire): unknown {
  // A fieldless variant is the bare variant-name string; `Custom` is the
  // ciborium newtype-variant one-entry map.
  if (typeof k === "string") return k;
  return new Map<string, unknown>([["Custom", k.Custom]]);
}

function decodeStatementKind(value: unknown): StatementKindWire {
  if (typeof value === "string") {
    switch (value) {
      case "Fact":
      case "Preference":
      case "Event":
      case "Attribute":
      case "Relation":
      case "Directive":
        return value;
      default:
        throw new CborError(`unknown StatementKind variant: ${value}`);
    }
  }
  const m = asMap(value);
  if (m.has("Custom")) return { Custom: asU8(m.get("Custom")) };
  throw new CborError("unknown StatementKind variant");
}

/** Scalar object value. Externally tagged (one-entry map keyed by variant). */
export type StatementValueWire =
  | { kind: "Text"; value: string }
  | { kind: "Integer"; value: bigint }
  | { kind: "Float"; value: number }
  | { kind: "Bool"; value: boolean }
  | { kind: "UnixNanos"; value: bigint }
  | { kind: "Blob"; value: Uint8Array }
  /** A stated time in its single ISO 8601 / EDTF form ("T09:30", "2026-12-21", "T10:05/T10:19"). */
  | { kind: "Time"; value: string };

function encodeStatementValue(v: StatementValueWire): Map<string, unknown> {
  switch (v.kind) {
    case "Text":
      return new Map<string, unknown>([["Text", v.value]]);
    case "Integer":
      return new Map<string, unknown>([["Integer", v.value]]);
    case "Float":
      return new Map<string, unknown>([["Float", f64(v.value)]]);
    case "Bool":
      return new Map<string, unknown>([["Bool", v.value]]);
    case "UnixNanos":
      return new Map<string, unknown>([["UnixNanos", v.value]]);
    case "Blob":
      // A Vec<u8> is a CBOR array of ints, matching serde's default.
      return new Map<string, unknown>([["Blob", Array.from(v.value)]]);
    case "Time":
      return new Map<string, unknown>([["Time", v.value]]);
  }
}

function decodeStatementValue(value: unknown): StatementValueWire {
  const m = asMap(value);
  if (m.has("Text")) return { kind: "Text", value: asStr(m.get("Text")) };
  if (m.has("Integer")) return { kind: "Integer", value: asI64(m.get("Integer")) };
  if (m.has("Float")) return { kind: "Float", value: asFloat(m.get("Float")) };
  if (m.has("Bool")) return { kind: "Bool", value: asBool(m.get("Bool")) };
  if (m.has("UnixNanos")) return { kind: "UnixNanos", value: asU64(m.get("UnixNanos")) };
  if (m.has("Blob")) {
    return { kind: "Blob", value: Uint8Array.from(asArray(m.get("Blob")).map(asU8)) };
  }
  if (m.has("Time")) return { kind: "Time", value: asStr(m.get("Time")) };
  throw new CborError("unknown StatementValue variant");
}

/** Statement object. Externally tagged; each id variant is a byte string. */
export type StatementObjectWire =
  | { kind: "EntityRef"; id: WireUuid }
  | { kind: "Value"; value: StatementValueWire }
  | { kind: "MemoryRef"; id: Uint8Array }
  | { kind: "StatementRef"; id: WireUuid };

function encodeStatementObject(o: StatementObjectWire): Map<string, unknown> {
  switch (o.kind) {
    case "EntityRef":
      return new Map<string, unknown>([["EntityRef", o.id]]);
    case "Value":
      return new Map<string, unknown>([["Value", encodeStatementValue(o.value)]]);
    case "MemoryRef":
      return new Map<string, unknown>([["MemoryRef", o.id]]);
    case "StatementRef":
      return new Map<string, unknown>([["StatementRef", o.id]]);
  }
}

function decodeStatementObject(value: unknown): StatementObjectWire {
  const m = asMap(value);
  if (m.has("EntityRef")) return { kind: "EntityRef", id: asUuidBytes(m.get("EntityRef")) };
  if (m.has("Value")) return { kind: "Value", value: decodeStatementValue(m.get("Value")) };
  if (m.has("MemoryRef")) return { kind: "MemoryRef", id: asUuidBytes(m.get("MemoryRef")) };
  if (m.has("StatementRef"))
    return { kind: "StatementRef", id: asUuidBytes(m.get("StatementRef")) };
  throw new CborError("unknown StatementObject variant");
}

/**
 * Evidence a statement or relation rests on: `{"Inline": [id, ...]}`, the
 * 16-byte ids of its source memories, each a CBOR byte string. Inline is the
 * only form the engine reads.
 */
export type EvidenceRefWire = { kind: "Inline"; ids: WireUuid[] };

function encodeEvidence(e: EvidenceRefWire): Map<string, unknown> {
  return new Map<string, unknown>([["Inline", e.ids.map(asUuidBytes)]]);
}

function decodeEvidence(value: unknown): EvidenceRefWire {
  const m = closedMap(value, ["Inline"]);
  return { kind: "Inline", ids: asArray(field(m, "Inline")).map(asUuidBytes) };
}

/** ENTITY_CREATE (`0x0130`): declare a typed entity with a canonical name, aliases, and an attributes blob. */
export interface EntityCreateRequest {
  entityTypeId: number;
  canonicalName: string;
  aliases: string[];
  attributesBlob: Uint8Array;
  sessionId: bigint;
  /** Effective identity this entity create runs as. `null` (CBOR-omitted)
   * runs as the connection's own key-bound identity. */
  actAs?: ActAs | null;
}

/** Encode an ENTITY_CREATE (`0x0130`) request. */
export function encodeEntityCreate(p: EntityCreateRequest): Uint8Array {
  return toCbor(
    requestMapWithActAs(
      [
        ["entity_type_id", p.entityTypeId],
        ["canonical_name", p.canonicalName],
        ["aliases", p.aliases],
        ["attributes_blob", Array.from(p.attributesBlob)],
        ["session_id", p.sessionId],
      ],
      p.actAs,
    ),
  );
}

/** Decode an ENTITY_CREATE (`0x0130`) request payload. */
export function decodeEntityCreate(bytes: Uint8Array): EntityCreateRequest {
  const m = asMap(fromCbor(bytes));
  return {
    entityTypeId: asU32(field(m, "entity_type_id")),
    canonicalName: asStr(field(m, "canonical_name")),
    aliases: asArray(field(m, "aliases")).map(asStr),
    attributesBlob: Uint8Array.from(asArray(field(m, "attributes_blob")).map(asU8)),
    sessionId: asU64(field(m, "session_id")),
    actAs: decodeOptActAs(m),
  };
}

/** ENTITY_CREATE_RESP (`0x01B0`): the id of the entity — minted for a new
 * name, or the existing id when the space already holds a same-name entity. */
export interface EntityCreateResponse {
  entityId: WireUuid;
}

/** Encode an ENTITY_CREATE_RESP (`0x01B0`) payload. */
export function encodeEntityCreateResponse(p: EntityCreateResponse): Uint8Array {
  return toCbor(new Map<string, unknown>([["entity_id", p.entityId]]));
}

/** Decode an ENTITY_CREATE_RESP (`0x01B0`) payload. */
export function decodeEntityCreateResponse(bytes: Uint8Array): EntityCreateResponse {
  const m = asMap(fromCbor(bytes));
  return { entityId: asUuidBytes(field(m, "entity_id")) };
}

/** STATEMENT_CREATE (`0x0140`): assert a typed claim (subject/predicate/object) with evidence, confidence, and a bi-temporal validity window. */
export interface StatementCreateRequest {
  kind: StatementKindWire;
  subject: WireUuid;
  predicate: string;
  object: StatementObjectWire;
  confidence: number;
  evidence: EvidenceRefWire;
  extractorId: number;
  validFromUnixNanos: bigint;
  validToUnixNanos: bigint;
  eventAtUnixNanos: bigint;
  schemaVersion: number;
  sessionId: bigint;
  /** Effective identity this statement create runs as. `null` (CBOR-omitted)
   * runs as the connection's own key-bound identity. */
  actAs?: ActAs | null;
}

/** The CBOR map for a STATEMENT_CREATE payload — shared so STATEMENT_SUPERSEDE
 * can nest one without a lossy re-encode round-trip (which would demote the
 * f32 confidence to f64). */
function statementCreateMap(p: StatementCreateRequest): Map<string, unknown> {
  return requestMapWithActAs(
    [
      ["kind", encodeStatementKind(p.kind)],
      ["subject", p.subject],
      ["predicate", p.predicate],
      ["object", encodeStatementObject(p.object)],
      ["confidence", f32(p.confidence)],
      ["evidence", encodeEvidence(p.evidence)],
      ["extractor_id", p.extractorId],
      ["valid_from_unix_nanos", p.validFromUnixNanos],
      ["valid_to_unix_nanos", p.validToUnixNanos],
      ["event_at_unix_nanos", p.eventAtUnixNanos],
      ["schema_version", p.schemaVersion],
      ["session_id", p.sessionId],
    ],
    p.actAs,
  );
}

/** Read a STATEMENT_CREATE map back into the typed request — shared by the
 * top-level decoder and the STATEMENT_SUPERSEDE nested-field decoder. */
function statementCreateFromMap(m: Map<string, unknown>): StatementCreateRequest {
  return {
    kind: decodeStatementKind(field(m, "kind")),
    subject: asUuidBytes(field(m, "subject")),
    predicate: asStr(field(m, "predicate")),
    object: decodeStatementObject(field(m, "object")),
    confidence: asFloat(field(m, "confidence")),
    evidence: decodeEvidence(field(m, "evidence")),
    extractorId: asU32(field(m, "extractor_id")),
    validFromUnixNanos: asU64(field(m, "valid_from_unix_nanos")),
    validToUnixNanos: asU64(field(m, "valid_to_unix_nanos")),
    eventAtUnixNanos: asU64(field(m, "event_at_unix_nanos")),
    schemaVersion: asU32(field(m, "schema_version")),
    sessionId: asU64(field(m, "session_id")),
    actAs: decodeOptActAs(m),
  };
}

/** Encode a STATEMENT_CREATE (`0x0140`) request. */
export function encodeStatementCreate(p: StatementCreateRequest): Uint8Array {
  return toCbor(statementCreateMap(p));
}

/** Decode a STATEMENT_CREATE (`0x0140`) request payload. */
export function decodeStatementCreate(bytes: Uint8Array): StatementCreateRequest {
  return statementCreateFromMap(asMap(fromCbor(bytes)));
}

/** STATEMENT_CREATE_RESP (`0x01C0`): the new statement id, any auto-superseded prior claim, and the chain root. */
export interface StatementCreateResponse {
  statementId: WireUuid;
  autoSuperseded: WireUuid;
  chainRoot: WireUuid;
}

/** Encode a STATEMENT_CREATE_RESP (`0x01C0`) payload. */
export function encodeStatementCreateResponse(p: StatementCreateResponse): Uint8Array {
  return toCbor(
    new Map<string, unknown>([
      ["statement_id", p.statementId],
      ["auto_superseded", p.autoSuperseded],
      ["chain_root", p.chainRoot],
    ]),
  );
}

/** Decode a STATEMENT_CREATE_RESP (`0x01C0`) payload. */
export function decodeStatementCreateResponse(bytes: Uint8Array): StatementCreateResponse {
  const m = asMap(fromCbor(bytes));
  return {
    statementId: asUuidBytes(field(m, "statement_id")),
    autoSuperseded: asUuidBytes(field(m, "auto_superseded")),
    chainRoot: asUuidBytes(field(m, "chain_root")),
  };
}

/** RELATION_CREATE (`0x0150`): a new typed edge between two entities with provenance and a bi-temporal validity window. */
export interface RelationCreateRequest {
  relationType: string;
  /** Intended sense of an open relation surface. */
  definition?: string | null;
  fromEntity: WireUuid;
  toEntity: WireUuid;
  /** Must be empty on a space: a relation with properties is refused there
   * as not supported on an exact space. */
  propertiesBlob: Uint8Array;
  /** The memories that evidence the relation: 1 to 8 active memory ids in the
   * caller's space, each the 16-byte big-endian form of an ENCODE `memoryId`
   * (`memoryIdBytes` converts one). */
  evidence: EvidenceRefWire;
  extractorId: number;
  confidence: number;
  validFromUnixNanos: bigint;
  validToUnixNanos: bigint;
  sessionId: bigint;
  /** Effective identity this relation create runs as. `null` (CBOR-omitted)
   * runs as the connection's own key-bound identity. */
  actAs?: ActAs | null;
}

/** The CBOR map for a RELATION_CREATE payload — shared so RELATION_SUPERSEDE
 * can nest one without a lossy re-encode round-trip (which would demote the
 * f32 confidence to f64). */
function relationCreateMap(p: RelationCreateRequest): Map<string, unknown> {
  return requestMapWithActAs(
    [
      ["relation_type", p.relationType],
      ...optionalField("definition", p.definition, asStr),
      ["from_entity", p.fromEntity],
      ["to_entity", p.toEntity],
      ["properties_blob", Array.from(p.propertiesBlob)],
      ["evidence", encodeEvidence(p.evidence)],
      ["extractor_id", p.extractorId],
      ["confidence", f32(p.confidence)],
      ["valid_from_unix_nanos", p.validFromUnixNanos],
      ["valid_to_unix_nanos", p.validToUnixNanos],
      ["session_id", p.sessionId],
    ],
    p.actAs,
  );
}

/** Read a RELATION_CREATE map back into the typed request — shared by the
 * top-level decoder and the RELATION_SUPERSEDE nested-field decoder. */
function relationCreateFromMap(m: Map<string, unknown>): RelationCreateRequest {
  return {
    relationType: asStr(field(m, "relation_type")),
    ...(m.get("definition") == null ? {} : { definition: asStr(m.get("definition")) }),
    fromEntity: asUuidBytes(field(m, "from_entity")),
    toEntity: asUuidBytes(field(m, "to_entity")),
    propertiesBlob: Uint8Array.from(asArray(field(m, "properties_blob")).map(asU8)),
    evidence: decodeEvidence(field(m, "evidence")),
    extractorId: asU32(field(m, "extractor_id")),
    confidence: asFloat(field(m, "confidence")),
    validFromUnixNanos: asU64(field(m, "valid_from_unix_nanos")),
    validToUnixNanos: asU64(field(m, "valid_to_unix_nanos")),
    sessionId: asU64(field(m, "session_id")),
    actAs: decodeOptActAs(m),
  };
}

/** Encode a RELATION_CREATE (`0x0150`) request: a new typed edge between two
 * entities with provenance and a bi-temporal validity window. */
export function encodeRelationCreate(p: RelationCreateRequest): Uint8Array {
  return toCbor(relationCreateMap(p));
}

/** Decode a RELATION_CREATE (`0x0150`) request payload. */
export function decodeRelationCreate(bytes: Uint8Array): RelationCreateRequest {
  return relationCreateFromMap(asMap(fromCbor(bytes)));
}

/** RELATION_CREATE_RESP (`0x01D0`): the id minted for the new relation. */
export interface RelationCreateResponse {
  relationId: WireUuid;
}

/** Encode a RELATION_CREATE_RESP (`0x01D0`) payload. */
export function encodeRelationCreateResponse(p: RelationCreateResponse): Uint8Array {
  return toCbor(new Map<string, unknown>([["relation_id", p.relationId]]));
}

/** Decode a RELATION_CREATE_RESP (`0x01D0`) payload. */
export function decodeRelationCreateResponse(bytes: Uint8Array): RelationCreateResponse {
  const m = asMap(fromCbor(bytes));
  return { relationId: asUuidBytes(field(m, "relation_id")) };
}

/** SCHEMA_UPLOAD (`0x0120`): submit a schema document; `dryRun` validates without applying. */
/** The scope a SCHEMA_UPLOAD declares AT, as its on-wire integer discriminant.
 *
 * Declarations resolve narrowest-first — `(namespace, space)` →
 * `(namespace, base)` → `(system, base)` — so a space overlay adds definitions
 * one space can see without touching what the rest of the namespace sees.
 *
 * Deliberately a two-state selector and NOT a space identifier: the scope is
 * the caller's own effective space, so there is nothing here to point at
 * someone else's space with. Deliberately separate from `actAs` too — nearly
 * every request names a space, so reading the scope off `actAs.space` would
 * silently turn every ordinary namespace-wide declaration into a per-space
 * overlay. */
export enum SchemaScope {
  Namespace = 0,
  Space = 1,
}

/** SCHEMA_UPLOAD (`0x0120`): merge a schema document into the active namespace. */
export interface SchemaUploadRequest {
  schemaDocument: string;
  dryRun: boolean;
  /** Run as a tenant on a shared-pool connection (see {@link ActAs}).
   * Absent / `null` is CBOR-omitted. */
  actAs?: ActAs | null;
  /** Where this document declares: the namespace base, or an overlay at the
   * caller's effective space. See {@link SchemaScope}.
   *
   * ALWAYS ON THE WIRE — never skipped. The server declares it the same way,
   * so a client that omits it sends a map the server cannot decode. */
  scope: SchemaScope;
}

/** Encode a SCHEMA_UPLOAD (`0x0120`) request. `scope` is last, after `act_as`. */
export function encodeSchemaUpload(p: SchemaUploadRequest): Uint8Array {
  const map = requestMapWithActAs(
    [
      ["schema_document", p.schemaDocument],
      ["dry_run", p.dryRun],
    ],
    p.actAs ?? null,
  );
  // `scope` follows `act_as`, always present (never skipped).
  map.set("scope", p.scope ?? SchemaScope.Namespace);
  return toCbor(map);
}

/** Decode a SCHEMA_UPLOAD (`0x0120`) request payload. */
export function decodeSchemaUpload(bytes: Uint8Array): SchemaUploadRequest {
  const m = closedMap(fromCbor(bytes), ["schema_document", "dry_run", "act_as", "scope"]);
  return {
    schemaDocument: asStr(field(m, "schema_document")),
    dryRun: asBool(field(m, "dry_run")),
    ...spreadOptActAs(m),
    scope: asU8(field(m, "scope")),
  };
}

/** Target kinds for {@link SchemaDropRequest}'s `targetKind`. */
export const SchemaDropTarget = {
  Predicate: 0,
  RelationType: 1,
} as const;

/**
 * SCHEMA_DROP (`0x0125`) — surgical narrow of a single declared type.
 *
 * The per-type counterpart to the namespace-wide {@link SchemaReplaceRequest}:
 * removes one declared predicate or relation_type from the active schema set,
 * then bumps the namespace to a new version whose document no longer declares
 * it. Existing rows on the dropped type survive as orphans: still readable as
 * plain memories, no longer enriched from the typed-graph tables.
 *
 * `force` is required only when the target still has live (non-tombstoned)
 * rows: `false` with live rows present is rejected with `Conflict` and mutates
 * nothing. A type with no live rows drops without `force`.
 */
export interface SchemaDropRequest {
  namespace: string;
  targetKind: number;
  targetName: string;
  force: boolean;
  /** Run as a tenant on a shared-pool connection (see {@link ActAs}).
   * Absent / `null` is CBOR-omitted. */
  actAs?: ActAs | null;
  /** Which scope this operation narrows: the namespace base, or an overlay at
   * the caller's effective space. See {@link SchemaScope}.
   *
   * A narrowing reaches exactly the declarations the named scope made.
   * Dropping at the base leaves every space's own overlay standing; dropping
   * in a space leaves the tenant's base standing, because a space may not
   * narrow vocabulary its siblings resolve.
   *
   * ALWAYS ON THE WIRE — never skipped. The server declares it the same way,
   * so a client that omits it sends a map the server cannot decode. */
  scope: SchemaScope;
}

/** Encode a SCHEMA_DROP (`0x0125`) request payload. `scope` is last, after
 * `act_as`. */
export function encodeSchemaDrop(p: SchemaDropRequest): Uint8Array {
  const map = requestMapWithActAs(
    [
      ["namespace", p.namespace],
      ["target_kind", p.targetKind],
      ["target_name", p.targetName],
      ["force", p.force],
    ],
    p.actAs ?? null,
  );
  // `scope` follows `act_as`, always present (never skipped).
  map.set("scope", p.scope ?? SchemaScope.Namespace);
  return toCbor(map);
}

/** Decode a SCHEMA_DROP (`0x0125`) request payload. */
export function decodeSchemaDrop(bytes: Uint8Array): SchemaDropRequest {
  const m = asMap(fromCbor(bytes));
  return {
    namespace: asStr(field(m, "namespace")),
    targetKind: asU8(field(m, "target_kind")),
    targetName: asStr(field(m, "target_name")),
    force: asBool(field(m, "force")),
    ...spreadOptActAs(m),
    scope: asU8(field(m, "scope")),
  };
}

/**
 * SCHEMA_DROP_RESP (`0x01A5`).
 *
 * `schemaVersion` is the new active version after the narrow, or `0` when
 * nothing was dropped or the drop was rejected. `dropped` is `true` only when a
 * declared row was actually removed. `liveRows` is the count of live rows found
 * referencing the target — non-zero with `dropped === false` means the drop was
 * refused for lack of `force`.
 */
export interface SchemaDropResponse {
  namespace: string;
  schemaVersion: number;
  targetKind: number;
  targetName: string;
  dropped: boolean;
  liveRows: number;
  validationErrors: SchemaValidationErrorWire[];
}

/** Encode a SCHEMA_DROP_RESP (`0x01A5`) payload. */
export function encodeSchemaDropResponse(p: SchemaDropResponse): Uint8Array {
  return toCbor(
    new Map<string, unknown>([
      ["namespace", p.namespace],
      ["schema_version", p.schemaVersion],
      ["target_kind", p.targetKind],
      ["target_name", p.targetName],
      ["dropped", p.dropped],
      ["live_rows", p.liveRows],
      [
        "validation_errors",
        p.validationErrors.map(
          (e) =>
            new Map<string, unknown>([
              ["code", e.code],
              ["message", e.message],
              ["line", e.line],
              ["column", e.column],
              ["length", e.length],
              ["severity", e.severity],
            ]),
        ),
      ],
    ]),
  );
}

/** Decode a SCHEMA_DROP_RESP (`0x01A5`) payload. */
export function decodeSchemaDropResponse(bytes: Uint8Array): SchemaDropResponse {
  const m = asMap(fromCbor(bytes));
  return {
    namespace: asStr(field(m, "namespace")),
    schemaVersion: asU32(field(m, "schema_version")),
    targetKind: asU8(field(m, "target_kind")),
    targetName: asStr(field(m, "target_name")),
    dropped: asBool(field(m, "dropped")),
    liveRows: asU32(field(m, "live_rows")),
    validationErrors: asArray(field(m, "validation_errors")).map((v) => {
      const e = asMap(v);
      return {
        code: asStr(field(e, "code")),
        message: asStr(field(e, "message")),
        line: asU32(field(e, "line")),
        column: asU32(field(e, "column")),
        length: asU32(field(e, "length")),
        severity: asU8(field(e, "severity")),
      };
    }),
  };
}

/**
 * SCHEMA_REPLACE (`0x0127`) — destructive namespace swap.
 *
 * Unlike {@link SchemaUploadRequest}, which merges, this DROPS every declared
 * row in the namespace before the new document lands. Entities whose type
 * disappears survive as orphans: still readable as plain memories, no longer
 * enriched from the typed-graph tables.
 *
 * `forceDropExisting` MUST be `true` — the server rejects `false` with
 * `InvalidRequest`. It is deliberately not optional, so the irreversible
 * intent is written at the call site.
 */
export interface SchemaReplaceRequest {
  schemaDocument: string;
  forceDropExisting: boolean;
  /** Run as a tenant on a shared-pool connection (see {@link ActAs}).
   * Absent / `null` is CBOR-omitted. */
  actAs?: ActAs | null;
  /** Which scope this operation narrows: the namespace base, or an overlay at
   * the caller's effective space. See {@link SchemaScope}.
   *
   * A narrowing reaches exactly the declarations the named scope made.
   * Dropping at the base leaves every space's own overlay standing; dropping
   * in a space leaves the tenant's base standing, because a space may not
   * narrow vocabulary its siblings resolve.
   *
   * ALWAYS ON THE WIRE — never skipped. The server declares it the same way,
   * so a client that omits it sends a map the server cannot decode. */
  scope: SchemaScope;
}

/** Encode a SCHEMA_REPLACE (`0x0127`) request payload. `scope` is last, after
 * `act_as`. */
export function encodeSchemaReplace(p: SchemaReplaceRequest): Uint8Array {
  const map = requestMapWithActAs(
    [
      ["schema_document", p.schemaDocument],
      ["force_drop_existing", p.forceDropExisting],
    ],
    p.actAs ?? null,
  );
  // `scope` follows `act_as`, always present (never skipped).
  map.set("scope", p.scope ?? SchemaScope.Namespace);
  return toCbor(map);
}

/** Decode a SCHEMA_REPLACE (`0x0127`) request payload. */
export function decodeSchemaReplace(bytes: Uint8Array): SchemaReplaceRequest {
  const m = asMap(fromCbor(bytes));
  return {
    schemaDocument: asStr(field(m, "schema_document")),
    forceDropExisting: asBool(field(m, "force_drop_existing")),
    ...spreadOptActAs(m),
    scope: asU8(field(m, "scope")),
  };
}

/**
 * SCHEMA_REPLACE_RESP (`0x01A7`).
 *
 * `droppedCount` is how many declared rows were removed before the new schema
 * took effect — the number a caller needs to understand what the swap
 * destroyed. `schemaVersion` is always greater than the pre-replace version.
 */
export interface SchemaReplaceResponse {
  namespace: string;
  schemaVersion: number;
  droppedCount: number;
  validationErrors: SchemaValidationErrorWire[];
}

/** Encode a SCHEMA_REPLACE_RESP (`0x01A7`) payload. */
export function encodeSchemaReplaceResponse(p: SchemaReplaceResponse): Uint8Array {
  return toCbor(
    new Map<string, unknown>([
      ["namespace", p.namespace],
      ["schema_version", p.schemaVersion],
      ["dropped_count", p.droppedCount],
      [
        "validation_errors",
        p.validationErrors.map(
          (e) =>
            new Map<string, unknown>([
              ["code", e.code],
              ["message", e.message],
              ["line", e.line],
              ["column", e.column],
              ["length", e.length],
              ["severity", e.severity],
            ]),
        ),
      ],
    ]),
  );
}

/** Decode a SCHEMA_REPLACE_RESP (`0x01A7`) payload. */
export function decodeSchemaReplaceResponse(bytes: Uint8Array): SchemaReplaceResponse {
  const m = asMap(fromCbor(bytes));
  return {
    namespace: asStr(field(m, "namespace")),
    schemaVersion: asU32(field(m, "schema_version")),
    droppedCount: asU32(field(m, "dropped_count")),
    validationErrors: asArray(field(m, "validation_errors")).map((v) => {
      const e = asMap(v);
      return {
        code: asStr(field(e, "code")),
        message: asStr(field(e, "message")),
        line: asU32(field(e, "line")),
        column: asU32(field(e, "column")),
        length: asU32(field(e, "length")),
        severity: asU8(field(e, "severity")),
      };
    }),
  };
}

/**
 * Why a stream was cancelled.
 *
 * This is the CBOR shape of Brain's `CancellationReason` Rust enum: serde
 * encodes unit variants as bare strings and the payload variant as a
 * single-key map, so the union mirrors the bytes rather than wrapping them.
 */
export type CancellationReason = "ClientUnneeded" | "Timeout" | { Other: string };

/**
 * CANCEL_STREAM (`0x0050`) — stop an in-flight stream.
 *
 * `targetStreamId` names the stream to stop; the request itself travels on a
 * DIFFERENT stream id so it does not queue behind the frames it is cancelling.
 */
export interface CancelStreamRequest {
  targetStreamId: number;
  reason: CancellationReason;
}

/** Encode a CANCEL_STREAM (`0x0050`) request payload. */
export function encodeCancelStream(p: CancelStreamRequest): Uint8Array {
  return toCbor(
    new Map<string, unknown>([
      ["target_stream_id", p.targetStreamId],
      [
        "reason",
        typeof p.reason === "string"
          ? p.reason
          : new Map<string, unknown>([["Other", p.reason.Other]]),
      ],
    ]),
  );
}

/** Decode a CANCEL_STREAM (`0x0050`) request payload. */
export function decodeCancelStream(bytes: Uint8Array): CancelStreamRequest {
  const m = asMap(fromCbor(bytes));
  const raw = field(m, "reason");
  const reason: CancellationReason =
    typeof raw === "string"
      ? (raw as CancellationReason)
      : { Other: asStr(field(asMap(raw), "Other")) };
  return { targetStreamId: asU32(field(m, "target_stream_id")), reason };
}

/** CANCEL_STREAM_ACK (`0x00D0`). */
export interface CancelStreamAck {
  targetStreamId: number;
  cancelledAtUnixNanos: bigint;
}

/** Encode a CANCEL_STREAM_ACK (`0x00D0`) payload. */
export function encodeCancelStreamAck(p: CancelStreamAck): Uint8Array {
  return toCbor(
    new Map<string, unknown>([
      ["target_stream_id", p.targetStreamId],
      ["cancelled_at_unix_nanos", p.cancelledAtUnixNanos],
    ]),
  );
}

/** Decode a CANCEL_STREAM_ACK (`0x00D0`) payload. */
export function decodeCancelStreamAck(bytes: Uint8Array): CancelStreamAck {
  const m = asMap(fromCbor(bytes));
  return {
    targetStreamId: asU32(field(m, "target_stream_id")),
    cancelledAtUnixNanos: asU64(field(m, "cancelled_at_unix_nanos")),
  };
}

/** One schema validation diagnostic (location + message) returned by an upload or validate call. */
export interface SchemaValidationErrorWire {
  code: string;
  message: string;
  line: number;
  column: number;
  length: number;
  severity: number;
}

/** SCHEMA_UPLOAD_RESP (`0x01A0`): the resulting namespace/version, any validation errors, . */
export interface SchemaUploadResponse {
  namespace: string;
  schemaVersion: number;
  validationErrors: SchemaValidationErrorWire[];
}

/** Encode a SCHEMA_UPLOAD_RESP (`0x01A0`) payload. */
export function encodeSchemaUploadResponse(p: SchemaUploadResponse): Uint8Array {
  return toCbor(
    new Map<string, unknown>([
      ["namespace", p.namespace],
      ["schema_version", p.schemaVersion],
      [
        "validation_errors",
        p.validationErrors.map(
          (e) =>
            new Map<string, unknown>([
              ["code", e.code],
              ["message", e.message],
              ["line", e.line],
              ["column", e.column],
              ["length", e.length],
              ["severity", e.severity],
            ]),
        ),
      ],
    ]),
  );
}

/** Decode a SCHEMA_UPLOAD_RESP (`0x01A0`) payload. */
export function decodeSchemaUploadResponse(bytes: Uint8Array): SchemaUploadResponse {
  const m = closedMap(fromCbor(bytes), ["namespace", "schema_version", "validation_errors"]);
  return {
    namespace: asStr(field(m, "namespace")),
    schemaVersion: asU32(field(m, "schema_version")),
    validationErrors: asArray(field(m, "validation_errors")).map((v) => {
      const e = asMap(v);
      return {
        code: asStr(field(e, "code")),
        message: asStr(field(e, "message")),
        line: asU32(field(e, "line")),
        column: asU32(field(e, "column")),
        length: asU32(field(e, "length")),
        severity: asU8(field(e, "severity")),
      };
    }),
  };
}

/** A half-open millisecond time window used to filter a query by valid/event time. */
export interface TimeRangeWire {
  fromUnixMs: bigint | null;
  toUnixMs: bigint | null;
}

/** Auto-routing vs explicit retriever list. Externally tagged. */
export type RetrieverSelectionWire =
  | { kind: "Auto" }
  | { kind: "Explicit"; retrievers: RetrieverWire[] };

function encodeRetrieverSelection(s: RetrieverSelectionWire): unknown {
  if (s.kind === "Auto") return "Auto";
  return new Map<string, unknown>([["Explicit", s.retrievers.map((r) => r as string)]]);
}

function decodeRetrieverSelection(value: unknown): RetrieverSelectionWire {
  if (value === "Auto") return { kind: "Auto" };
  const m = asMap(value);
  if (m.has("Explicit")) {
    return {
      kind: "Explicit",
      retrievers: asArray(m.get("Explicit")).map((r) => asStr(r) as RetrieverWire),
    };
  }
  throw new CborError("unknown RetrieverSelection variant");
}

/** RRF fusion tuning for a QUERY: the k constant and per-retriever weights. */
export interface FusionConfigWire {
  k: number;
  semanticWeight: number;
  lexicalWeight: number;
  graphWeight: number;
}

/** A typed-graph retrieval shape — anchor, kind/predicate/time filters,
 * retriever selection, and fusion config. RECALL is the sole read verb; this
 * struct now only carries the query the QUERY_EXPLAIN / QUERY_TRACE debug
 * surface plans and traces. */
export interface QueryRequest {
  text: string;
  entityAnchor: WireUuid | null;
  kindFilter: number[];
  predicateFilter: string[];
  /** Sessions to scope the query to. `null` or empty = no restriction (every
   * session in the caller's space). Mirrors `RecallRequest.sessionFilter`. */
  sessionFilter: bigint[] | null;
  timeFilter: TimeRangeWire | null;
  asOfRecordTimeUnixNanos: bigint | null;
  confidenceMin: number | null;
  includeTombstoned: boolean;
  includeSuperseded: boolean;
  limit: number;
  retrievers: RetrieverSelectionWire;
  fusionConfig: FusionConfigWire | null;
}

/** The CBOR map for a QUERY payload — shared so QUERY_EXPLAIN / QUERY_TRACE can
 * nest a whole query without a lossy re-encode round-trip. */
function queryMap(p: QueryRequest): Map<string, unknown> {
  return new Map<string, unknown>([
    ["text", p.text],
    ["entity_anchor", p.entityAnchor],
    ["kind_filter", p.kindFilter],
    ["predicate_filter", p.predicateFilter],
    ["session_filter", p.sessionFilter === null ? null : p.sessionFilter],
    [
      "time_filter",
      p.timeFilter === null
        ? null
        : new Map<string, unknown>([
            ["from_unix_ms", p.timeFilter.fromUnixMs],
            ["to_unix_ms", p.timeFilter.toUnixMs],
          ]),
    ],
    ["as_of_record_time_unix_nanos", p.asOfRecordTimeUnixNanos],
    ["confidence_min", p.confidenceMin === null ? null : f32(p.confidenceMin)],
    ["include_tombstoned", p.includeTombstoned],
    ["include_superseded", p.includeSuperseded],
    ["limit", p.limit],
    ["retrievers", encodeRetrieverSelection(p.retrievers)],
    [
      "fusion_config",
      p.fusionConfig === null
        ? null
        : new Map<string, unknown>([
            ["k", p.fusionConfig.k],
            ["semantic_weight", f32(p.fusionConfig.semanticWeight)],
            ["lexical_weight", f32(p.fusionConfig.lexicalWeight)],
            ["graph_weight", f32(p.fusionConfig.graphWeight)],
          ]),
    ],
  ]);
}

/** Read a QUERY map back into the typed request — shared by the QUERY_EXPLAIN /
 * QUERY_TRACE nested-field decoders. */
function queryFromMap(m: Map<string, unknown>): QueryRequest {
  return {
    text: asStr(field(m, "text")),
    entityAnchor: asOptUuidBytes(field(m, "entity_anchor")),
    kindFilter: asArray(field(m, "kind_filter")).map(asU8),
    predicateFilter: asArray(field(m, "predicate_filter")).map(asStr),
    sessionFilter: asOpt(field(m, "session_filter"), (v) => asArray(v).map(asU64)),
    timeFilter: asOpt(field(m, "time_filter"), (v) => {
      const ti = asMap(v);
      return {
        fromUnixMs: asOpt(field(ti, "from_unix_ms"), asU64),
        toUnixMs: asOpt(field(ti, "to_unix_ms"), asU64),
      };
    }),
    asOfRecordTimeUnixNanos: asOpt(field(m, "as_of_record_time_unix_nanos"), asU64),
    confidenceMin: asOpt(field(m, "confidence_min"), asFloat),
    includeTombstoned: asBool(field(m, "include_tombstoned")),
    includeSuperseded: asBool(field(m, "include_superseded")),
    limit: asU32(field(m, "limit")),
    retrievers: decodeRetrieverSelection(field(m, "retrievers")),
    fusionConfig: asOpt(field(m, "fusion_config"), (v) => {
      const fc = asMap(v);
      return {
        k: asU32(field(fc, "k")),
        semanticWeight: asFloat(field(fc, "semantic_weight")),
        lexicalWeight: asFloat(field(fc, "lexical_weight")),
        graphWeight: asFloat(field(fc, "graph_weight")),
      };
    }),
  };
}

/** MATERIALIZE_PROCEDURAL (`0x0164`): assemble a procedural-memory system block from the space's top procedural statements. */
export interface MaterializeProceduralRequest {
  /** 16-byte resolved space id (CBOR byte string). */
  spaceId: WireUuid;
  sessionFilter: bigint[] | null;
  topK: number;
  minConfidence: number;
  categories: string[];
  /** Effective identity this materialization runs as. `null` (CBOR-omitted)
   * runs as the connection's own key-bound identity. */
  actAs?: ActAs | null;
}

/** Encode a MATERIALIZE_PROCEDURAL (`0x0164`) request. */
export function encodeMaterializeProcedural(p: MaterializeProceduralRequest): Uint8Array {
  return toCbor(
    requestMapWithActAs(
      [
        ["space_id", p.spaceId],
        ["session_filter", p.sessionFilter === null ? null : p.sessionFilter],
        ["top_k", p.topK],
        ["min_confidence", f32(p.minConfidence)],
        ["categories", p.categories],
      ],
      p.actAs,
    ),
  );
}

/** Decode a MATERIALIZE_PROCEDURAL (`0x0164`) request payload. */
export function decodeMaterializeProcedural(bytes: Uint8Array): MaterializeProceduralRequest {
  const m = asMap(fromCbor(bytes));
  return {
    spaceId: asUuidBytes(field(m, "space_id")),
    sessionFilter: asOpt(field(m, "session_filter"), (v) => asArray(v).map(asU64)),
    topK: asU32(field(m, "top_k")),
    minConfidence: asFloat(field(m, "min_confidence")),
    categories: asArray(field(m, "categories")).map(asStr),
    actAs: decodeOptActAs(m),
  };
}

/** MATERIALIZE_PROCEDURAL_RESP (`0x01E4`): the rendered system block, the statements it drew on, and whether the budget trimmed it. */
export interface MaterializeProceduralResponse {
  systemBlock: string;
  statementIds: WireUuid[];
  totalCandidates: number;
  trimmedByBudget: boolean;
}

/** Encode a MATERIALIZE_PROCEDURAL_RESP (`0x01E4`) payload. */
export function encodeMaterializeProceduralResponse(p: MaterializeProceduralResponse): Uint8Array {
  return toCbor(
    new Map<string, unknown>([
      ["system_block", p.systemBlock],
      ["statement_ids", p.statementIds],
      ["total_candidates", p.totalCandidates],
      ["trimmed_by_budget", p.trimmedByBudget],
    ]),
  );
}

/** Decode a MATERIALIZE_PROCEDURAL_RESP (`0x01E4`) payload. */
export function decodeMaterializeProceduralResponse(
  bytes: Uint8Array,
): MaterializeProceduralResponse {
  const m = asMap(fromCbor(bytes));
  return {
    systemBlock: asStr(field(m, "system_block")),
    statementIds: asArray(field(m, "statement_ids")).map(asUuidBytes),
    totalCandidates: asU32(field(m, "total_candidates")),
    trimmedByBudget: asBool(field(m, "trimmed_by_budget")),
  };
}

// ---------------------------------------------------------------------------
// LINK / UNLINK.
//
// Memory ids ride the wire as u128 → `bigint`, like every other MemoryId field.
// ---------------------------------------------------------------------------

/** LINK (`0x0025`): create or reweight a typed edge between two memories. */
export interface LinkRequest {
  source: bigint;
  target: bigint;
  kind: EdgeKindWire;
  /** `[0, 1]` for most kinds; `[-1, 1]` for Contradicts. */
  weight: number;
  txnId: WireUuid | null;
  /** Effective identity this link runs as. `null` (CBOR-omitted) runs as the
   * connection's own key-bound identity. */
  actAs?: ActAs | null;
}

/** Encode a LINK (`0x0025`) request. */
export function encodeLink(p: LinkRequest): Uint8Array {
  return toCbor(
    requestMapWithActAs(
      [
        ["source", p.source],
        ["target", p.target],
        ["kind", p.kind],
        ["weight", f32(p.weight)],
        ["txn_id", p.txnId],
      ],
      p.actAs,
    ),
  );
}

/** Decode a LINK (`0x0025`) request payload. */
export function decodeLink(bytes: Uint8Array): LinkRequest {
  const m = asMap(fromCbor(bytes));
  return {
    source: asU128(field(m, "source")),
    target: asU128(field(m, "target")),
    kind: asU8(field(m, "kind")),
    weight: asFloat(field(m, "weight")),
    txnId: asOptUuidBytes(field(m, "txn_id")),
    actAs: decodeOptActAs(m),
  };
}

/** LINK_RESP (`0x00A5`): the edge as stored and whether it already existed (weight overwritten). */
export interface LinkResponse {
  source: bigint;
  target: bigint;
  kind: EdgeKindWire;
  weight: number;
  createdAtUnixNanos: bigint;
  /** `true` if the edge already existed (LINK overwrote its weight). */
  alreadyExisted: boolean;
}

/** Encode a LINK_RESP (`0x00A5`) payload. */
export function encodeLinkResponse(p: LinkResponse): Uint8Array {
  return toCbor(
    new Map<string, unknown>([
      ["source", p.source],
      ["target", p.target],
      ["kind", p.kind],
      ["weight", f32(p.weight)],
      ["created_at_unix_nanos", p.createdAtUnixNanos],
      ["already_existed", p.alreadyExisted],
    ]),
  );
}

/** Decode a LINK_RESP (`0x00A5`) payload. */
export function decodeLinkResponse(bytes: Uint8Array): LinkResponse {
  const m = asMap(fromCbor(bytes));
  return {
    source: asU128(field(m, "source")),
    target: asU128(field(m, "target")),
    kind: asU8(field(m, "kind")),
    weight: asFloat(field(m, "weight")),
    createdAtUnixNanos: asU64(field(m, "created_at_unix_nanos")),
    alreadyExisted: asBool(field(m, "already_existed")),
  };
}

/** UNLINK (`0x0026`): remove the edge identified by (source, kind, target). */
export interface UnlinkRequest {
  source: bigint;
  target: bigint;
  kind: EdgeKindWire;
  txnId: WireUuid | null;
  /** Effective identity this unlink runs as. `null` (CBOR-omitted) runs as the
   * connection's own key-bound identity. */
  actAs?: ActAs | null;
}

/** Encode an UNLINK (`0x0026`) request. */
export function encodeUnlink(p: UnlinkRequest): Uint8Array {
  return toCbor(
    requestMapWithActAs(
      [
        ["source", p.source],
        ["target", p.target],
        ["kind", p.kind],
        ["txn_id", p.txnId],
      ],
      p.actAs,
    ),
  );
}

/** Decode an UNLINK (`0x0026`) request payload. */
export function decodeUnlink(bytes: Uint8Array): UnlinkRequest {
  const m = asMap(fromCbor(bytes));
  return {
    source: asU128(field(m, "source")),
    target: asU128(field(m, "target")),
    kind: asU8(field(m, "kind")),
    txnId: asOptUuidBytes(field(m, "txn_id")),
    actAs: decodeOptActAs(m),
  };
}

/** UNLINK_RESP (`0x00A6`): the edge key and whether a matching edge was removed. */
export interface UnlinkResponse {
  source: bigint;
  target: bigint;
  kind: EdgeKindWire;
  /** `true` if the edge existed and was removed; `false` if it didn't exist. */
  removed: boolean;
}

/** Encode an UNLINK_RESP (`0x00A6`) payload. */
export function encodeUnlinkResponse(p: UnlinkResponse): Uint8Array {
  return toCbor(
    new Map<string, unknown>([
      ["source", p.source],
      ["target", p.target],
      ["kind", p.kind],
      ["removed", p.removed],
    ]),
  );
}

/** Decode an UNLINK_RESP (`0x00A6`) payload. */
export function decodeUnlinkResponse(bytes: Uint8Array): UnlinkResponse {
  const m = asMap(fromCbor(bytes));
  return {
    source: asU128(field(m, "source")),
    target: asU128(field(m, "target")),
    kind: asU8(field(m, "kind")),
    removed: asBool(field(m, "removed")),
  };
}

// ---------------------------------------------------------------------------
// MEMORY_LIST.
// ---------------------------------------------------------------------------

function asTextVariant<T extends string>(value: unknown, variants: readonly T[]): T {
  for (const variant of variants) if (variant === value) return variant;
  throw new CborError("unknown text enum variant");
}

function decodeByteArray(value: unknown): Uint8Array {
  return Uint8Array.from(asArray(value), asU8);
}

function decodeKind(value: unknown): MemoryKindWire {
  return asWireEnum(value, MemoryKindWire) as MemoryKindWire;
}

export enum MemoryListSort {
  Created = 0,
}
export enum MemoryListDir {
  Asc = 0,
  Desc = 1,
}

function decodeMemoryListSort(value: unknown): MemoryListSort {
  return asWireEnum(value, MemoryListSort) as MemoryListSort;
}

function decodeMemoryListDir(value: unknown): MemoryListDir {
  return asWireEnum(value, MemoryListDir) as MemoryListDir;
}
export type MemoryListState = "current" | "superseded" | "forgotten";

function decodeMemoryListState(value: unknown): MemoryListState {
  return asTextVariant(value, ["current", "superseded", "forgotten"]);
}

export type MemoryListPipeline = "settled" | "processing" | "failed";

function decodeMemoryListPipeline(value: unknown): MemoryListPipeline {
  return asTextVariant(value, ["settled", "processing", "failed"]);
}

export type MemoryPipelineStage =
  | "embedding"
  | "extraction"
  | "entity_resolution"
  | "statement_indexing"
  | "lexical_publication"
  | "statement_vectors"
  | "auto_edges"
  | "temporal_edges";

function decodeMemoryPipelineStage(value: unknown): MemoryPipelineStage {
  return asTextVariant(value, [
    "embedding",
    "extraction",
    "entity_resolution",
    "statement_indexing",
    "lexical_publication",
    "statement_vectors",
    "auto_edges",
    "temporal_edges",
  ]);
}

export type MemoryPipelineCause =
  | "permanent_provider_failure"
  | "retry_exhausted"
  | "publication_failed"
  | "invalid_data";

function decodeMemoryPipelineCause(value: unknown): MemoryPipelineCause {
  return asTextVariant(value, [
    "permanent_provider_failure",
    "retry_exhausted",
    "publication_failed",
    "invalid_data",
  ]);
}

export type MemoryLifecycle =
  | { state: "current" }
  | { state: "superseded"; supersededBy: bigint }
  | { state: "forgotten"; forgottenAt: bigint; restoreUntil?: bigint };

function encodeMemoryLifecycle(p: MemoryLifecycle): Map<string, unknown> {
  const m = new Map<string, unknown>([["state", p.state]]);
  if (p.state === "superseded") m.set("superseded_by", p.supersededBy);
  if (p.state === "forgotten") {
    m.set("forgotten_at", p.forgottenAt);
    if (p.restoreUntil !== undefined) m.set("restore_until", p.restoreUntil);
  }
  return m;
}

function decodeMemoryLifecycle(value: unknown): MemoryLifecycle {
  const m = asMap(value);
  const state = decodeMemoryListState(field(m, "state"));
  const supersededBy = asOpt(m.get("superseded_by"), asU128);
  const forgottenAt = asOpt(m.get("forgotten_at"), asU64);
  const restoreUntil = asOpt(m.get("restore_until"), asU64);
  if (state === "current" && supersededBy === null && forgottenAt === null && restoreUntil === null)
    return { state };
  if (
    state === "superseded" &&
    supersededBy !== null &&
    forgottenAt === null &&
    restoreUntil === null
  )
    return { state, supersededBy };
  if (state === "forgotten" && supersededBy === null && forgottenAt !== null) {
    return { state, forgottenAt, ...(restoreUntil === null ? {} : { restoreUntil }) };
  }
  throw new CborError("memory lifecycle fields do not match state");
}

export type MemoryPipeline =
  | { state: "settled" }
  | { state: "processing"; stage?: MemoryPipelineStage }
  | { state: "failed"; stage: MemoryPipelineStage; cause: MemoryPipelineCause }
  | { state: "unknown"; reason: UnknownReason };

function encodeMemoryPipeline(p: MemoryPipeline): Map<string, unknown> {
  const m = new Map<string, unknown>([["state", p.state]]);
  if ("stage" in p && p.stage !== undefined) m.set("stage", p.stage);
  if (p.state === "failed") m.set("cause", p.cause);
  if (p.state === "unknown") m.set("reason", p.reason);
  return m;
}

function decodeMemoryPipeline(value: unknown): MemoryPipeline {
  const m = asMap(value);
  const state = asTextVariant(field(m, "state"), ["settled", "processing", "failed", "unknown"]);
  switch (state) {
    case "settled":
      return { state };
    case "processing": {
      const stage = asOpt(m.get("stage"), decodeMemoryPipelineStage);
      return stage === null ? { state } : { state, stage };
    }
    case "failed":
      return {
        state,
        stage: decodeMemoryPipelineStage(field(m, "stage")),
        cause: decodeMemoryPipelineCause(field(m, "cause")),
      };
    case "unknown":
      return { state, reason: asTextVariant(field(m, "reason"), ["rebuilding", "unavailable"]) };
  }
}

export type MemoryListTotal =
  | { exactness: "exact" | "estimate"; value: bigint }
  | { exactness: "unknown" };

function encodeMemoryListTotal(p: MemoryListTotal): Map<string, unknown> {
  const m = new Map<string, unknown>([["exactness", p.exactness]]);
  if (p.exactness !== "unknown") m.set("value", p.value);
  return m;
}

function decodeMemoryListTotal(value: unknown): MemoryListTotal {
  const m = asMap(value);
  const exactness = asTextVariant(field(m, "exactness"), ["exact", "estimate", "unknown"]);
  return exactness === "unknown" ? { exactness } : { exactness, value: asU64(field(m, "value")) };
}

export type MemoryPipelineStageRecord = {
  stage: MemoryPipelineStage;
  attempt: bigint;
  at: bigint | null;
  /** When the stage became runnable in this attempt; absent when unrecorded. */
  queuedAt?: bigint;
} & (
  | { state: "queued" | "started" | "retrying" | "completed" | "skipped" }
  | { state: "failed"; cause: MemoryPipelineCause }
);

function encodeMemoryPipelineStageRecord(p: MemoryPipelineStageRecord): IndefiniteMap {
  const m = new IndefiniteMap([
    ["stage", p.stage],
    ["state", p.state],
  ]);
  if (p.state === "failed") m.set("cause", p.cause);
  m.set("attempt", p.attempt);
  m.set("at", p.at);
  if (p.queuedAt !== undefined) m.set("queued_at", p.queuedAt);
  return m;
}

function decodeMemoryPipelineStageRecord(value: unknown): MemoryPipelineStageRecord {
  const m = asMap(value);
  const state = asTextVariant(field(m, "state"), [
    "queued",
    "started",
    "retrying",
    "completed",
    "failed",
    "skipped",
  ]);
  const queuedAt = asOpt(m.get("queued_at"), asU64);
  const common = {
    stage: decodeMemoryPipelineStage(field(m, "stage")),
    attempt: asU64(field(m, "attempt")),
    at: asOpt(field(m, "at"), asU64),
    ...(queuedAt === null ? {} : { queuedAt }),
  };
  return state === "failed"
    ? { ...common, state, cause: decodeMemoryPipelineCause(field(m, "cause")) }
    : { ...common, state };
}
/** Apply filters in the effective space. To continue, reuse the filters and supply the prior nextCursor. */
export interface MemoryListRequest {
  sort: MemoryListSort;
  dir: MemoryListDir;
  limit: number;
  cursor: Uint8Array;
  kinds: MemoryKindWire[];
  q?: string;
  state?: MemoryListState;
  pipeline?: MemoryListPipeline;
  speaker?: string;
  entity?: WireUuid;
  session?: bigint;
  ids?: bigint[];
  ingestedFrom?: bigint;
  ingestedTo?: bigint;
  actAs?: ActAs | null;
}

export function encodeMemoryList(p: MemoryListRequest): Uint8Array {
  const m = new Map<string, unknown>();
  m.set("sort", p.sort);
  m.set("dir", p.dir);
  m.set("limit", p.limit);
  m.set("cursor", Array.from(p.cursor));
  m.set("kinds", p.kinds);
  if (p.q != null) m.set("q", p.q);
  m.set("state", p.state ?? "current");
  if (p.pipeline != null) m.set("pipeline", p.pipeline);
  if (p.speaker != null) m.set("speaker", p.speaker);
  if (p.entity != null) m.set("entity", asUuidBytes(p.entity));
  if (p.session != null) m.set("session", p.session);
  if (p.ids != null && p.ids.length > 0) m.set("ids", p.ids);
  if (p.ingestedFrom != null) m.set("ingested_from", p.ingestedFrom);
  if (p.ingestedTo != null) m.set("ingested_to", p.ingestedTo);
  if (p.actAs != null) m.set("act_as", encodeActAs(p.actAs));
  return toCbor(m);
}

export function decodeMemoryList(bytes: Uint8Array): MemoryListRequest {
  const m = closedMap(fromCbor(bytes), [
    "sort",
    "dir",
    "limit",
    "cursor",
    "kinds",
    "q",
    "state",
    "pipeline",
    "speaker",
    "entity",
    "session",
    "ids",
    "ingested_from",
    "ingested_to",
    "act_as",
  ]);
  return {
    sort: decodeMemoryListSort(field(m, "sort")),
    dir: decodeMemoryListDir(field(m, "dir")),
    limit: asU32(field(m, "limit")),
    cursor: decodeByteArray(field(m, "cursor")),
    kinds: asArray(field(m, "kinds")).map(decodeKind),
    ...(m.get("q") != null ? { q: asStr(field(m, "q")) } : {}),
    state: m.has("state") ? decodeMemoryListState(field(m, "state")) : "current",
    ...(m.get("pipeline") != null
      ? { pipeline: decodeMemoryListPipeline(field(m, "pipeline")) }
      : {}),
    ...(m.get("speaker") != null ? { speaker: asStr(field(m, "speaker")) } : {}),
    ...(m.get("entity") != null ? { entity: asUuidBytes(field(m, "entity")) } : {}),
    ...(m.get("session") != null ? { session: asU64(field(m, "session")) } : {}),
    ...(m.get("ids") != null ? { ids: asArray(field(m, "ids")).map(asU128) } : {}),
    ...(m.get("ingested_from") != null ? { ingestedFrom: asU64(field(m, "ingested_from")) } : {}),
    ...(m.get("ingested_to") != null ? { ingestedTo: asU64(field(m, "ingested_to")) } : {}),
    ...(m.get("act_as") != null ? { actAs: decodeActAs(field(m, "act_as")) } : {}),
  };
}

export interface MemoryRowCounts {
  statements: bigint;
  entities: bigint;
  people: bigint;
  relations: bigint;
  linksIn: bigint;
  linksOut: bigint;
}

function encodeMemoryRowCounts(p: MemoryRowCounts): Map<string, unknown> {
  return new Map<string, unknown>([
    ["statements", p.statements],
    ["entities", p.entities],
    ["people", p.people],
    ["relations", p.relations],
    ["links_in", p.linksIn],
    ["links_out", p.linksOut],
  ]);
}

function decodeMemoryRowCounts(value: unknown): MemoryRowCounts {
  const m = asMap(value);
  return {
    statements: asU64(field(m, "statements")),
    entities: asU64(field(m, "entities")),
    people: asU64(field(m, "people")),
    relations: asU64(field(m, "relations")),
    linksIn: asU64(field(m, "links_in")),
    linksOut: asU64(field(m, "links_out")),
  };
}

export interface MemoryListItem {
  memoryId: bigint;
  spaceId: WireUuid;
  sessionId: bigint;
  sessionOrdinal: bigint | null;
  speaker: string | null;
  text: string;
  kind: number;
  lifecycle: MemoryLifecycle;
  ingestedAt: bigint;
  createdAt: CreatedAt | null;
  salienceNow: number;
  salienceInitial: number;
  counts: Known<MemoryRowCounts>;
  pipeline: MemoryPipeline;
  source?: MemorySource;
}

function encodeMemoryListItem(p: MemoryListItem): Map<string, unknown> {
  const m = new Map<string, unknown>([
    ["memory_id", p.memoryId],
    ["space_id", p.spaceId],
    ["session_id", p.sessionId],
    ["session_ordinal", p.sessionOrdinal],
    ["speaker", p.speaker],
    ["text", p.text],
    ["kind", p.kind],
    ["lifecycle", encodeMemoryLifecycle(p.lifecycle)],
    ["ingested_at", p.ingestedAt],
    ...optionalField("created_at", p.createdAt, encodeCreatedAt),
    ["salience_now", f32(p.salienceNow)],
    ["salience_initial", f32(p.salienceInitial)],
    ["counts", encodeKnown(p.counts, encodeMemoryRowCounts)],
    ["pipeline", encodeMemoryPipeline(p.pipeline)],
  ]);
  if (p.source !== undefined) m.set("source", encodeMemorySource(p.source));
  return m;
}

function decodeMemoryListItem(value: unknown): MemoryListItem {
  const m = asMap(value);
  return {
    memoryId: asU128(field(m, "memory_id")),
    spaceId: asUuidBytes(field(m, "space_id")),
    sessionId: asU64(field(m, "session_id")),
    sessionOrdinal: asOpt(field(m, "session_ordinal"), asU64),
    speaker: asOpt(field(m, "speaker"), asStr),
    text: asStr(field(m, "text")),
    kind: asU8(field(m, "kind")),
    lifecycle: decodeMemoryLifecycle(field(m, "lifecycle")),
    ingestedAt: asU64(field(m, "ingested_at")),
    createdAt: asOpt(m.get("created_at"), decodeCreatedAt),
    salienceNow: asFloat(field(m, "salience_now")),
    salienceInitial: asFloat(field(m, "salience_initial")),
    counts: decodeKnown(field(m, "counts"), decodeMemoryRowCounts),
    pipeline: decodeMemoryPipeline(field(m, "pipeline")),
    ...(m.get("source") == null ? {} : { source: decodeMemorySource(field(m, "source")) }),
  };
}

/** A nonempty nextCursor signals more work, including when the current page is empty. */
export interface MemoryListResponse {
  items: MemoryListItem[];
  nextCursor: Uint8Array;
  total: MemoryListTotal;
  scannedThrough?: bigint;
}

export function encodeMemoryListResponse(p: MemoryListResponse): Uint8Array {
  const m = new Map<string, unknown>();
  m.set("items", p.items.map(encodeMemoryListItem));
  m.set("next_cursor", Array.from(p.nextCursor));
  m.set("total", encodeMemoryListTotal(p.total));
  if (p.scannedThrough != null) m.set("scanned_through", p.scannedThrough);
  return toCbor(m);
}

export function decodeMemoryListResponse(bytes: Uint8Array): MemoryListResponse {
  const m = asMap(fromCbor(bytes));
  return {
    items: asArray(field(m, "items")).map(decodeMemoryListItem),
    nextCursor: decodeByteArray(field(m, "next_cursor")),
    total: decodeMemoryListTotal(field(m, "total")),
    ...(m.get("scanned_through") != null
      ? { scannedThrough: asU64(field(m, "scanned_through")) }
      : {}),
  };
}

export interface MemoryGetRequest {
  memoryId: bigint;
  actAs?: ActAs | null;
}

export function encodeMemoryGet(p: MemoryGetRequest): Uint8Array {
  const m = new Map<string, unknown>();
  m.set("memory_id", p.memoryId);
  if (p.actAs != null) m.set("act_as", encodeActAs(p.actAs));
  return toCbor(m);
}

export function decodeMemoryGet(bytes: Uint8Array): MemoryGetRequest {
  const m = closedMap(fromCbor(bytes), ["memory_id", "act_as"]);
  return {
    memoryId: asU128(field(m, "memory_id")),
    ...(m.get("act_as") != null ? { actAs: decodeActAs(field(m, "act_as")) } : {}),
  };
}

export interface MemoryPipelineDetail {
  /** The attempt ended with all required work complete. */
  settled: boolean;
  /** The attempt ended with nothing outstanding and a failed stage; only an
   * operator repair continues the write. */
  halted: boolean;
  stages: MemoryPipelineStageRecord[];
}

function encodeMemoryPipelineDetail(p: MemoryPipelineDetail): Map<string, unknown> {
  return new Map<string, unknown>([
    ["settled", p.settled],
    ["halted", p.halted],
    ["stages", p.stages.map(encodeMemoryPipelineStageRecord)],
  ]);
}

function decodeMemoryPipelineDetail(value: unknown): MemoryPipelineDetail {
  const m = asMap(value);
  return {
    settled: asBool(field(m, "settled")),
    halted: asBool(field(m, "halted")),
    stages: asArray(field(m, "stages")).map(decodeMemoryPipelineStageRecord),
  };
}

/** Optional attribution on a stored memory. */
export interface MemorySource {
  clientRequestId?: string;
  keyId?: WireUuid;
}

const clientRequestIdEncoder = new TextEncoder();

function decodeMemorySource(value: unknown): MemorySource {
  const m = closedMap(value, ["client_request_id", "key_id"]);
  const clientRequestId = asOpt(m.get("client_request_id"), asStr);
  const keyId = asOpt(m.get("key_id"), asUuidBytes);
  if (clientRequestId !== null) {
    const length = clientRequestIdEncoder.encode(clientRequestId).byteLength;
    if (length < 1 || length > 128) throw new CborError("invalid client request id length");
  }
  return {
    ...(clientRequestId === null ? {} : { clientRequestId }),
    ...(keyId === null ? {} : { keyId }),
  };
}

function encodeMemorySource(p: MemorySource): Map<string, unknown> {
  const m = new Map<string, unknown>();
  if (p.clientRequestId !== undefined) m.set("client_request_id", p.clientRequestId);
  if (p.keyId !== undefined) m.set("key_id", p.keyId);
  return m;
}

export interface MemoryGetResponse {
  memory: MemoryListItem;
  textLen: number;
  lsn: bigint;
  /** Brain ingestion time of the stored memory. */
  storedAt: bigint;
  supersedes?: bigint;
  supersededBy?: bigint;
  pipeline: Known<MemoryPipelineDetail>;
}

export function encodeMemoryGetResponse(p: MemoryGetResponse): Uint8Array {
  const m = new Map<string, unknown>();
  m.set("memory", encodeMemoryListItem(p.memory));
  m.set("text_len", p.textLen);
  m.set("lsn", p.lsn);
  m.set("stored_at", p.storedAt);
  if (p.supersedes != null) m.set("supersedes", p.supersedes);
  if (p.supersededBy != null) m.set("superseded_by", p.supersededBy);
  m.set("pipeline", encodeKnown(p.pipeline, encodeMemoryPipelineDetail));
  return toCbor(m);
}

export function decodeMemoryGetResponse(bytes: Uint8Array): MemoryGetResponse {
  const m = asMap(fromCbor(bytes));
  return {
    memory: decodeMemoryListItem(field(m, "memory")),
    textLen: asU32(field(m, "text_len")),
    lsn: asU64(field(m, "lsn")),
    storedAt: asU64(field(m, "stored_at")),
    ...(m.get("supersedes") != null ? { supersedes: asU128(field(m, "supersedes")) } : {}),
    ...(m.get("superseded_by") != null ? { supersededBy: asU128(field(m, "superseded_by")) } : {}),
    pipeline: decodeKnown(field(m, "pipeline"), decodeMemoryPipelineDetail),
  };
}

interface MemoryLifecycleTarget {
  memoryId: bigint;
  actAs?: ActAs;
}

function decodeLifecycleMemoryId(value: unknown): bigint {
  const id = asU128(value);
  if ((id & 0xffffn) !== 0n || ((id >> 16n) & 0xffff_ffffn) === 0n) {
    throw new CborError("invalid memory_id");
  }
  return id;
}

function decodeLifecycleTarget(m: Map<string, unknown>): MemoryLifecycleTarget {
  const actAs = asOpt(m.get("act_as"), decodeActAs);
  return {
    memoryId: decodeLifecycleMemoryId(field(m, "memory_id")),
    ...(actAs === null ? {} : { actAs }),
  };
}

function encodeLifecycleTarget(
  p: MemoryLifecycleTarget,
  fields: [string, unknown][] = [],
): Uint8Array {
  const m = new Map<string, unknown>([
    ["memory_id", decodeLifecycleMemoryId(p.memoryId)],
    ...fields,
  ]);
  if (p.actAs !== undefined) m.set("act_as", encodeActAs(p.actAs));
  return toCbor(m);
}

function lifecyclePageLimit(value: unknown): number {
  const limit = asU32(value);
  if (limit < 1 || limit > 100) throw new CborError("limit must be between 1 and 100");
  return limit;
}

function readLifecycleCursor(m: Map<string, unknown>, key: string): Uint8Array {
  return m.has(key) ? decodeByteArray(field(m, key)) : new Uint8Array();
}

function writeLifecycleCursor(m: Map<string, unknown>, key: string, cursor?: Uint8Array): void {
  if (cursor?.length) m.set(key, Array.from(cursor));
}

export interface MemoryHistoryRequest {
  memoryId: bigint;
  limit?: number;
  cursor?: Uint8Array;
  actAs?: ActAs;
}

export type MemoryHistoryKind =
  | "stored"
  | "fact_added"
  | "fact_superseded"
  | "fact_retracted"
  | "relation_added"
  | "relation_superseded"
  | "linked"
  | "unlinked"
  | "superseded"
  | "forgotten"
  | "restored"
  | "reextracted";

const historyChanges: readonly MemoryHistoryKind[] = [
  "stored",
  "fact_added",
  "fact_superseded",
  "fact_retracted",
  "relation_added",
  "relation_superseded",
  "linked",
  "unlinked",
  "superseded",
  "forgotten",
  "restored",
  "reextracted",
];

export interface MemoryHistoryEntry {
  at: bigint;
  change: MemoryHistoryKind;
  objectId?: WireUuid;
  byMemory?: bigint;
  /** The subject a `subject` change acted as. */
  actor?: WireUuid;
  /** Who made the change; absent when none was recorded. */
  actorKind?: MemoryHistoryActorKind;
}

/** Who made a memory history change. */
export type MemoryHistoryActorKind = "extraction" | "subject";

export interface MemoryHistoryResponse {
  items: MemoryHistoryEntry[];
  nextCursor: Uint8Array;
  truncatedBefore?: bigint;
}

export function encodeMemoryHistory(p: MemoryHistoryRequest): Uint8Array {
  const fields = new Map<string, unknown>([["limit", lifecyclePageLimit(p.limit ?? 50)]]);
  writeLifecycleCursor(fields, "cursor", p.cursor);
  return encodeLifecycleTarget(p, [...fields]);
}

export function decodeMemoryHistory(bytes: Uint8Array): MemoryHistoryRequest {
  const m = closedMap(fromCbor(bytes), ["memory_id", "limit", "cursor", "act_as"]);
  return {
    ...decodeLifecycleTarget(m),
    limit: m.has("limit") ? lifecyclePageLimit(field(m, "limit")) : 50,
    cursor: readLifecycleCursor(m, "cursor"),
  };
}

function encodeMemoryHistoryEntry(p: MemoryHistoryEntry): Map<string, unknown> {
  const m = new Map<string, unknown>([
    ["at", p.at],
    ["change", p.change],
  ]);
  if (p.objectId !== undefined) m.set("object_id", p.objectId);
  if (p.byMemory !== undefined) m.set("by_memory", p.byMemory);
  if (p.actor !== undefined) m.set("actor", p.actor);
  if (p.actorKind !== undefined) m.set("actor_kind", p.actorKind);
  return m;
}

function decodeMemoryHistoryEntry(value: unknown): MemoryHistoryEntry {
  const m = asMap(value);
  const objectId = asOpt(m.get("object_id"), asUuidBytes);
  const byMemory = asOpt(m.get("by_memory"), asU128);
  const actor = asOpt(m.get("actor"), asUuidBytes);
  const actorKind = asOpt(m.get("actor_kind"), (v) =>
    asTextVariant<MemoryHistoryActorKind>(v, ["extraction", "subject"]),
  );
  return {
    at: asU64(field(m, "at")),
    change: asTextVariant(field(m, "change"), historyChanges),
    ...(objectId === null ? {} : { objectId }),
    ...(byMemory === null ? {} : { byMemory }),
    ...(actor === null ? {} : { actor }),
    ...(actorKind === null ? {} : { actorKind }),
  };
}

export function encodeMemoryHistoryResponse(p: MemoryHistoryResponse): Uint8Array {
  const m = new Map<string, unknown>([["items", p.items.map(encodeMemoryHistoryEntry)]]);
  writeLifecycleCursor(m, "next_cursor", p.nextCursor);
  if (p.truncatedBefore !== undefined) m.set("truncated_before", p.truncatedBefore);
  return toCbor(m);
}

export function decodeMemoryHistoryResponse(bytes: Uint8Array): MemoryHistoryResponse {
  const m = asMap(fromCbor(bytes));
  const truncatedBefore = asOpt(m.get("truncated_before"), asU64);
  return {
    items: asArray(field(m, "items")).map(decodeMemoryHistoryEntry),
    nextCursor: readLifecycleCursor(m, "next_cursor"),
    ...(truncatedBefore === null ? {} : { truncatedBefore }),
  };
}

export type MemoryRelatedGroupKind =
  | "shared_entity"
  | "shared_relation"
  | "contradicts"
  | "supersedes"
  | "superseded_by"
  | "same_exchange";

const relatedGroups: readonly MemoryRelatedGroupKind[] = [
  "shared_entity",
  "shared_relation",
  "contradicts",
  "supersedes",
  "superseded_by",
  "same_exchange",
];

export interface MemoryRelatedRequest {
  memoryId: bigint;
  limit: number;
  group?: MemoryRelatedGroupKind;
  cursor?: Uint8Array;
  actAs?: ActAs;
}

/** One related memory, listed once per group. */
export interface MemoryRelatedItem {
  memory: MemoryListItem;
  /** Every entity or relation-pair id the memory shares with the anchor
   * memory in a shared group; empty in the other groups. */
  via: WireUuid[];
}

export interface MemoryRelatedGroup {
  group: MemoryRelatedGroupKind;
  /** Distinct related memories when `countExact`; otherwise the group's
   * evidence pair count, an upper bound on them. */
  count: bigint;
  countExact: boolean;
  items: MemoryRelatedItem[];
  nextCursor: Uint8Array;
}

export interface MemoryRelatedResponse {
  groups: MemoryRelatedGroup[];
}

function checkRelatedCursor(group?: MemoryRelatedGroupKind, cursor?: Uint8Array): void {
  if (group === undefined && cursor?.length) throw new CborError("cursor requires a related group");
}

export function encodeMemoryRelated(p: MemoryRelatedRequest): Uint8Array {
  checkRelatedCursor(p.group, p.cursor);
  const fields = new Map<string, unknown>([["limit", lifecyclePageLimit(p.limit)]]);
  if (p.group !== undefined) fields.set("group", p.group);
  writeLifecycleCursor(fields, "cursor", p.cursor);
  return encodeLifecycleTarget(p, [...fields]);
}

export function decodeMemoryRelated(bytes: Uint8Array): MemoryRelatedRequest {
  const m = closedMap(fromCbor(bytes), ["memory_id", "limit", "group", "cursor", "act_as"]);
  const cursor = readLifecycleCursor(m, "cursor");
  const group = asOpt(m.get("group"), (v) => asTextVariant(v, relatedGroups)) ?? undefined;
  checkRelatedCursor(group, cursor);
  return {
    ...decodeLifecycleTarget(m),
    limit: m.has("limit") ? lifecyclePageLimit(field(m, "limit")) : 5,
    ...(group === undefined ? {} : { group }),
    cursor,
  };
}

function encodeMemoryRelatedItem(p: MemoryRelatedItem): Map<string, unknown> {
  const m = new Map<string, unknown>([["memory", encodeMemoryListItem(p.memory)]]);
  if (p.via.length > 0) m.set("via", p.via);
  return m;
}

function decodeMemoryRelatedItem(value: unknown): MemoryRelatedItem {
  const m = asMap(value);
  return {
    memory: decodeMemoryListItem(field(m, "memory")),
    via: m.has("via") ? asArray(m.get("via")).map(asUuidBytes) : [],
  };
}

function encodeMemoryRelatedGroup(p: MemoryRelatedGroup): Map<string, unknown> {
  const m = new Map<string, unknown>([
    ["group", p.group],
    ["count", p.count],
    ["count_exact", p.countExact],
    ["items", p.items.map(encodeMemoryRelatedItem)],
  ]);
  writeLifecycleCursor(m, "next_cursor", p.nextCursor);
  return m;
}

function decodeMemoryRelatedGroup(value: unknown): MemoryRelatedGroup {
  const m = asMap(value);
  return {
    group: asTextVariant(field(m, "group"), relatedGroups),
    count: asU64(field(m, "count")),
    countExact: asBool(field(m, "count_exact")),
    items: asArray(field(m, "items")).map(decodeMemoryRelatedItem),
    nextCursor: readLifecycleCursor(m, "next_cursor"),
  };
}

export function encodeMemoryRelatedResponse(p: MemoryRelatedResponse): Uint8Array {
  return toCbor(new Map([["groups", p.groups.map(encodeMemoryRelatedGroup)]]));
}

export function decodeMemoryRelatedResponse(bytes: Uint8Array): MemoryRelatedResponse {
  const m = asMap(fromCbor(bytes));
  return { groups: asArray(field(m, "groups")).map(decodeMemoryRelatedGroup) };
}

export interface MemorySupersedeRequest {
  memoryId: bigint;
  text: string;
  sessionId: bigint;
  /** Source metadata for the replacement, supplied separately from its text. */
  sourceContext?: SourceContext;
  actAs?: ActAs;
}

export interface MemorySupersedeResponse {
  memoryId: bigint;
  supersededId: bigint;
  lsn: bigint;
  pendingStages: StageKind[];
}

export function encodeMemorySupersede(p: MemorySupersedeRequest): Uint8Array {
  const fields: [string, unknown][] = [
    ["text", p.text],
    ["session_id", p.sessionId],
    ...optionalField("source_context", p.sourceContext, encodeSourceContext),
  ];
  return encodeLifecycleTarget(p, fields);
}

export function decodeMemorySupersede(bytes: Uint8Array): MemorySupersedeRequest {
  const m = closedMap(fromCbor(bytes), [
    "memory_id",
    "text",
    "session_id",
    "source_context",
    "act_as",
  ]);
  const sourceContext = asOpt(m.get("source_context"), decodeSourceContext);
  return {
    ...decodeLifecycleTarget(m),
    text: asStr(field(m, "text")),
    sessionId: asU64(field(m, "session_id")),
    ...(sourceContext === null ? {} : { sourceContext }),
  };
}

export function encodeMemorySupersedeResponse(p: MemorySupersedeResponse): Uint8Array {
  return toCbor(
    new Map<string, unknown>([
      ["memory_id", p.memoryId],
      ["superseded_id", p.supersededId],
      ["lsn", p.lsn],
      ["pending_stages", p.pendingStages],
    ]),
  );
}

export function decodeMemorySupersedeResponse(bytes: Uint8Array): MemorySupersedeResponse {
  const m = asMap(fromCbor(bytes));
  return {
    memoryId: asU128(field(m, "memory_id")),
    supersededId: asU128(field(m, "superseded_id")),
    lsn: asU64(field(m, "lsn")),
    pendingStages: asArray(field(m, "pending_stages")).map(
      (v) => asWireEnum(v, StageKind) as StageKind,
    ),
  };
}

export interface RestoreRequest {
  memoryId: bigint;
  actAs?: ActAs;
}

export interface ReextractRequest {
  memoryId: bigint;
  actAs?: ActAs;
}

export type RestoreOutcome = "restored" | "already_active";
export type ReextractOutcome = "queued" | "already_extracted";

const restoreOutcomes: readonly RestoreOutcome[] = ["restored", "already_active"];
const reextractOutcomes: readonly ReextractOutcome[] = ["queued", "already_extracted"];

export interface RestoreResponse {
  memoryId: bigint;
  outcome: RestoreOutcome;
}

export interface ReextractResponse {
  memoryId: bigint;
  outcome: ReextractOutcome;
  writeLsn: bigint;
}

export function encodeRestore(p: RestoreRequest): Uint8Array {
  return encodeLifecycleTarget(p);
}

export function decodeRestore(bytes: Uint8Array): RestoreRequest {
  return decodeLifecycleTarget(closedMap(fromCbor(bytes), ["memory_id", "act_as"]));
}

export function encodeRestoreResponse(p: RestoreResponse): Uint8Array {
  return toCbor(
    new Map<string, unknown>([
      ["memory_id", p.memoryId],
      ["outcome", p.outcome],
    ]),
  );
}

export function decodeRestoreResponse(bytes: Uint8Array): RestoreResponse {
  const m = asMap(fromCbor(bytes));
  return {
    memoryId: asU128(field(m, "memory_id")),
    outcome: asTextVariant(field(m, "outcome"), restoreOutcomes),
  };
}

export function encodeReextract(p: ReextractRequest): Uint8Array {
  return encodeLifecycleTarget(p);
}

export function decodeReextract(bytes: Uint8Array): ReextractRequest {
  return decodeLifecycleTarget(closedMap(fromCbor(bytes), ["memory_id", "act_as"]));
}

export function encodeReextractResponse(p: ReextractResponse): Uint8Array {
  return toCbor(
    new Map<string, unknown>([
      ["memory_id", p.memoryId],
      ["outcome", p.outcome],
      ["write_lsn", p.writeLsn],
    ]),
  );
}

export function decodeReextractResponse(bytes: Uint8Array): ReextractResponse {
  const m = asMap(fromCbor(bytes));
  return {
    memoryId: asU128(field(m, "memory_id")),
    outcome: asTextVariant(field(m, "outcome"), reextractOutcomes),
    writeLsn: asU64(field(m, "write_lsn")),
  };
}

/** Find similar memories in the effective space using the source memory embedding. */
export interface MemorySimilarRequest {
  memoryId: bigint;
  limit?: number;
  minScore?: number;
  sameSpeaker?: boolean;
  actAs?: ActAs | null;
}

export function encodeMemorySimilar(p: MemorySimilarRequest): Uint8Array {
  const m = new Map<string, unknown>();
  m.set("memory_id", p.memoryId);
  if (p.limit != null) m.set("limit", p.limit);
  if (p.minScore != null) m.set("min_score", f32(p.minScore));
  m.set("same_speaker", p.sameSpeaker ?? false);
  if (p.actAs != null) m.set("act_as", encodeActAs(p.actAs));
  return toCbor(m);
}

export function decodeMemorySimilar(bytes: Uint8Array): MemorySimilarRequest {
  const m = closedMap(fromCbor(bytes), [
    "memory_id",
    "limit",
    "min_score",
    "same_speaker",
    "act_as",
  ]);
  return {
    memoryId: asU128(field(m, "memory_id")),
    ...(m.get("limit") != null ? { limit: asU32(field(m, "limit")) } : {}),
    ...(m.get("min_score") != null ? { minScore: asFloat(field(m, "min_score")) } : {}),
    sameSpeaker: m.has("same_speaker") ? asBool(field(m, "same_speaker")) : false,
    ...(m.get("act_as") != null ? { actAs: decodeActAs(field(m, "act_as")) } : {}),
  };
}

export interface MemorySimilarItem {
  memory: MemoryListItem;
  score: number;
}

function encodeMemorySimilarItem(p: MemorySimilarItem): Map<string, unknown> {
  return new Map<string, unknown>([
    ["memory", encodeMemoryListItem(p.memory)],
    ["score", f32(p.score)],
  ]);
}

function decodeMemorySimilarItem(value: unknown): MemorySimilarItem {
  const m = asMap(value);
  return {
    memory: decodeMemoryListItem(field(m, "memory")),
    score: asFloat(field(m, "score")),
  };
}

export interface MemorySimilarResponse {
  items: MemorySimilarItem[];
  incomplete: boolean;
}

export function encodeMemorySimilarResponse(p: MemorySimilarResponse): Uint8Array {
  return toCbor(
    new Map<string, unknown>([
      ["items", p.items.map(encodeMemorySimilarItem)],
      ["incomplete", p.incomplete],
    ]),
  );
}

export function decodeMemorySimilarResponse(bytes: Uint8Array): MemorySimilarResponse {
  const m = asMap(fromCbor(bytes));
  return {
    items: asArray(field(m, "items")).map(decodeMemorySimilarItem),
    incomplete: asBool(field(m, "incomplete")),
  };
}

// ---------------------------------------------------------------------------
// MEMORY_FEEDBACK — the caller's verdicts on recalled memories.
// ---------------------------------------------------------------------------

/** Most items one `MEMORY_FEEDBACK_REQ` may carry. */
export const MEMORY_FEEDBACK_MAX_ITEMS = 64;

/** Most current claims one `MEMORY_FEEDBACK_RESP` names in `wrongClaims`. */
export const MEMORY_FEEDBACK_MAX_WRONG_CLAIMS = 32;

/** What the caller did with one recalled memory. `Wrong` is a ranking signal,
 * not a correction: a claim changes only by an explicit statement supersede or
 * retract. */
export enum FeedbackVerdict {
  /** The memory contributed to the caller's answer. */
  Used = 0,
  /** The memory was recalled and not used. */
  NotUsed = 1,
  /** The memory states something the caller found to be false. */
  Wrong = 2,
}

/** Which bound a feedback frame broke; the whole frame is refused. */
export type MemoryFeedbackBound =
  | "NoItems"
  | "TooManyItems"
  | "DuplicateMemory"
  | "TooManyOutcomes"
  | "TooManyWrongClaims";

/** A feedback frame outside the bounds `MEMORY_FEEDBACK` accepts, refused at
 * encode and at decode. */
export class MemoryFeedbackBoundError extends CborError {
  readonly bound: MemoryFeedbackBound;

  constructor(bound: MemoryFeedbackBound, message: string) {
    super(message);
    this.name = "MemoryFeedbackBoundError";
    this.bound = bound;
  }
}

/** One memory's verdict inside a {@link MemoryFeedbackRequest}. */
export interface MemoryFeedbackItem {
  memoryId: bigint;
  verdict: FeedbackVerdict;
  /** The claim the verdict is about, when the caller can name one. */
  statementId?: WireUuid;
}

/** MEMORY_FEEDBACK (`0x0029`): the caller's verdicts on memories a recall
 * returned. Holds 1..={@link MEMORY_FEEDBACK_MAX_ITEMS} items, each naming a
 * distinct memory; encode and decode refuse anything else. A repeat with the
 * same idempotency key counts once. */
export interface MemoryFeedbackRequest {
  recallRequestId?: WireUuid;
  items: MemoryFeedbackItem[];
  actAs?: ActAs | null;
}

/** MEMORY_FEEDBACK response (`0x00a9`). `recorded` counts the items applied;
 * `unknown` names the memories absent from the caller's space, which are not
 * recorded; `wrongClaims` names the current claims the `Wrong` memories
 * evidence. */
export interface MemoryFeedbackResponse {
  recorded: number;
  unknown: bigint[];
  wrongClaims: WireUuid[];
  recordedAtUnixNanos: bigint;
}

function checkMemoryFeedbackItems(items: readonly MemoryFeedbackItem[]): void {
  if (items.length === 0) {
    throw new MemoryFeedbackBoundError("NoItems", "items must name at least one memory");
  }
  if (items.length > MEMORY_FEEDBACK_MAX_ITEMS) {
    throw new MemoryFeedbackBoundError(
      "TooManyItems",
      `items carries ${items.length} entries; at most ${MEMORY_FEEDBACK_MAX_ITEMS} are accepted`,
    );
  }
  const seen = new Set<bigint>();
  for (const item of items) {
    if (seen.has(item.memoryId)) {
      throw new MemoryFeedbackBoundError(
        "DuplicateMemory",
        `memory 0x${item.memoryId.toString(16)} appears in items more than once`,
      );
    }
    seen.add(item.memoryId);
  }
}

function checkMemoryFeedbackResponse(p: MemoryFeedbackResponse): void {
  const count = p.recorded + p.unknown.length;
  if (count > MEMORY_FEEDBACK_MAX_ITEMS) {
    throw new MemoryFeedbackBoundError(
      "TooManyOutcomes",
      `recorded plus unknown is ${count}; at most ${MEMORY_FEEDBACK_MAX_ITEMS} items are answered`,
    );
  }
  if (p.wrongClaims.length > MEMORY_FEEDBACK_MAX_WRONG_CLAIMS) {
    throw new MemoryFeedbackBoundError(
      "TooManyWrongClaims",
      `wrong_claims carries ${p.wrongClaims.length} claims; at most ${MEMORY_FEEDBACK_MAX_WRONG_CLAIMS} are named`,
    );
  }
}

function encodeMemoryFeedbackItem(p: MemoryFeedbackItem): Map<string, unknown> {
  const m = new Map<string, unknown>([
    ["memory_id", p.memoryId],
    ["verdict", p.verdict],
  ]);
  if (p.statementId != null) m.set("statement_id", asUuidBytes(p.statementId));
  return m;
}

function decodeMemoryFeedbackItem(value: unknown): MemoryFeedbackItem {
  const m = asMap(value);
  const statementId = m.get("statement_id");
  return {
    memoryId: asU128(field(m, "memory_id")),
    verdict: asWireEnum(field(m, "verdict"), FeedbackVerdict) as FeedbackVerdict,
    ...(statementId != null ? { statementId: asUuidBytes(statementId) } : {}),
  };
}

export function encodeMemoryFeedback(p: MemoryFeedbackRequest): Uint8Array {
  checkMemoryFeedbackItems(p.items);
  const m = new Map<string, unknown>();
  if (p.recallRequestId != null) m.set("recall_request_id", asUuidBytes(p.recallRequestId));
  m.set("items", p.items.map(encodeMemoryFeedbackItem));
  if (p.actAs != null) m.set("act_as", encodeActAs(p.actAs));
  return toCbor(m);
}

export function decodeMemoryFeedback(bytes: Uint8Array): MemoryFeedbackRequest {
  const m = closedMap(fromCbor(bytes), ["recall_request_id", "items", "act_as"]);
  const items = asArray(field(m, "items"));
  if (items.length > MEMORY_FEEDBACK_MAX_ITEMS) {
    throw new MemoryFeedbackBoundError(
      "TooManyItems",
      `items carries ${items.length} entries; at most ${MEMORY_FEEDBACK_MAX_ITEMS} are accepted`,
    );
  }
  const request: MemoryFeedbackRequest = {
    ...(m.get("recall_request_id") != null
      ? { recallRequestId: asUuidBytes(m.get("recall_request_id")) }
      : {}),
    items: items.map(decodeMemoryFeedbackItem),
    ...(m.get("act_as") != null ? { actAs: decodeActAs(field(m, "act_as")) } : {}),
  };
  checkMemoryFeedbackItems(request.items);
  return request;
}

export function encodeMemoryFeedbackResponse(p: MemoryFeedbackResponse): Uint8Array {
  checkMemoryFeedbackResponse(p);
  return toCbor(
    new Map<string, unknown>([
      ["recorded", p.recorded],
      ["unknown", p.unknown],
      ["wrong_claims", p.wrongClaims.map(asUuidBytes)],
      ["recorded_at_unix_nanos", p.recordedAtUnixNanos],
    ]),
  );
}

export function decodeMemoryFeedbackResponse(bytes: Uint8Array): MemoryFeedbackResponse {
  const m = asMap(fromCbor(bytes));
  const response: MemoryFeedbackResponse = {
    recorded: asU32(field(m, "recorded")),
    unknown: boundedArray(field(m, "unknown"), MEMORY_FEEDBACK_MAX_ITEMS).map(asU128),
    wrongClaims: boundedArray(field(m, "wrong_claims"), MEMORY_FEEDBACK_MAX_WRONG_CLAIMS).map(
      asUuidBytes,
    ),
    recordedAtUnixNanos: asU64(field(m, "recorded_at_unix_nanos")),
  };
  checkMemoryFeedbackResponse(response);
  return response;
}

// ---------------------------------------------------------------------------
// MEMORY_SPEAKERS — the speakers a space's current memories name.
// ---------------------------------------------------------------------------

/** Largest `limit` one `MEMORY_SPEAKERS_REQ` may ask for. */
export const MEMORY_SPEAKERS_MAX_LIMIT = 100;

/** Most speaker registry rows one page visits; a page can end short of `limit`. */
export const MEMORY_SPEAKERS_MAX_SCAN = 1024;

/** MEMORY_SPEAKERS (`0x002e`): one page of the distinct speakers of current
 * memories in the effective space. `limit` is validated server-side to
 * 1..={@link MEMORY_SPEAKERS_MAX_LIMIT}; `cursor` is empty on the first page,
 * otherwise the prior `nextCursor`. */
export interface MemorySpeakersRequest {
  limit: number;
  cursor: Uint8Array;
  actAs?: ActAs | null;
}

/** MEMORY_SPEAKERS response (`0x00ae`). Each name is exactly what MEMORY_LIST's
 * `speaker` filter accepts; `nextCursor` is empty when the listing is
 * exhausted. */
export interface MemorySpeakersResponse {
  speakers: string[];
  nextCursor: Uint8Array;
}

export function encodeMemorySpeakers(p: MemorySpeakersRequest): Uint8Array {
  const m = new Map<string, unknown>([
    ["limit", p.limit],
    ["cursor", Array.from(p.cursor)],
  ]);
  if (p.actAs != null) m.set("act_as", encodeActAs(p.actAs));
  return toCbor(m);
}

export function decodeMemorySpeakers(bytes: Uint8Array): MemorySpeakersRequest {
  const m = closedMap(fromCbor(bytes), ["limit", "cursor", "act_as"]);
  return {
    limit: asU32(field(m, "limit")),
    cursor: decodeByteArray(field(m, "cursor")),
    ...(m.get("act_as") != null ? { actAs: decodeActAs(field(m, "act_as")) } : {}),
  };
}

export function encodeMemorySpeakersResponse(p: MemorySpeakersResponse): Uint8Array {
  return toCbor(
    new Map<string, unknown>([
      ["speakers", p.speakers],
      ["next_cursor", Array.from(p.nextCursor)],
    ]),
  );
}

export function decodeMemorySpeakersResponse(bytes: Uint8Array): MemorySpeakersResponse {
  const m = asMap(fromCbor(bytes));
  return {
    speakers: asArray(field(m, "speakers")).map(asStr),
    nextCursor: decodeByteArray(field(m, "next_cursor")),
  };
}

// ---------------------------------------------------------------------------
// GRAPH_FETCH — full-space typed-graph export.
// ---------------------------------------------------------------------------

/** One graph node. `id` is the 16-byte entity / statement / memory id; `kind`
 * says which id-space it is (0 = Entity, 1 = Statement, 2 = Memory). */
export enum GraphNodeKindWire {
  Entity = 0,
  Statement = 1,
  Memory = 2,
}

export interface GraphNode {
  id: Uint8Array;
  kind: number;
  label: string;
  /** Declared entity type qname (e.g. `acme:Person`); `null` for an entity
   * of open type and for every other node. */
  typeQname: string | null;
  /** Open entity kind (`person`, `organization`, …); `null` for an entity
   * created without labelled evidence and for every other node. */
  entityKind: string | null;
  /** A statement node's claim state; `null` for every other node. */
  state: ClaimStateWire | null;
}

function encodeGraphNode(n: GraphNode): Map<string, unknown> {
  return new Map<string, unknown>([
    ["id", n.id],
    ["kind", n.kind],
    ["label", n.label],
    ["type_qname", n.typeQname],
    ["entity_kind", n.entityKind],
    ["state", n.state],
  ]);
}

function decodeGraphNode(value: unknown): GraphNode {
  const m = asMap(value);
  return {
    id: asUuidBytes(field(m, "id")),
    kind: asWireEnum(field(m, "kind"), GraphNodeKindWire),
    label: asStr(field(m, "label")),
    typeQname: asOpt(field(m, "type_qname"), asStr),
    entityKind: asOpt(field(m, "entity_kind"), asStr),
    state: asOpt(field(m, "state"), (v) => asWireEnum(v, ClaimStateWire) as ClaimStateWire),
  };
}

/** The statement a `Fact` or `HasStatement` edge projects. */
export interface GraphStatementRef {
  statementId: WireUuid;
  /** The predicate's registry qname. */
  predicate: string;
  state: ClaimStateWire;
  /** Whether the source affirms the claim or denies it; a denied claim is
   * never a value of its subject. */
  polarity: AssertionPolarity;
}

function encodeGraphStatementRef(r: GraphStatementRef): Map<string, unknown> {
  return new Map<string, unknown>([
    ["statement_id", r.statementId],
    ["predicate", r.predicate],
    ["state", r.state],
    ["polarity", r.polarity],
  ]);
}

function decodeGraphStatementRef(value: unknown): GraphStatementRef {
  const m = closedMap(value, ["statement_id", "predicate", "state", "polarity"]);
  return {
    statementId: asRelationUuid(field(m, "statement_id")),
    predicate: asStr(field(m, "predicate")),
    state: asWireEnum(field(m, "state"), ClaimStateWire) as ClaimStateWire,
    polarity: asTextEnum(field(m, "polarity"), assertionPolarities),
  };
}

/** One graph edge. `kind`: 0 = Relation, 1 = Fact, 2 = HasStatement,
 * 3 = Mentions, 4..=13 = the memory↔memory kinds (`4 + EdgeKindWire`). */
export enum GraphEdgeKindWire {
  Relation = 0,
  Fact = 1,
  HasStatement = 2,
  Mentions = 3,
  Caused = 4,
  FollowedBy = 5,
  DerivedFrom = 6,
  SimilarTo = 7,
  Contradicts = 8,
  Supports = 9,
  References = 10,
  PartOf = 11,
  Supersedes = 12,
  /** Label `"continued_by"`. */
  ContinuedBy = 13,
}

export interface GraphEdge {
  fromId: Uint8Array;
  toId: Uint8Array;
  kind: number;
  /** Readable predicate, open label or relation type; empty for `Mentions`. */
  label: string;
  /** The statement a `Fact` or `HasStatement` edge projects; only they carry one. */
  statement?: GraphStatementRef | null;
  relation?: RelationIdentity | null;
  polarity?: AssertionPolarity | null;
  modality?: AssertionModality | null;
  recurrence?: Recurrence | null;
}

function encodeGraphEdge(e: GraphEdge): Map<string, unknown> {
  const m = new Map<string, unknown>([
    ["from_id", e.fromId],
    ["to_id", e.toId],
    ["kind", e.kind],
    ["label", e.label],
  ]);
  const isStatement =
    e.kind === GraphEdgeKindWire.Fact || e.kind === GraphEdgeKindWire.HasStatement;
  if (isStatement !== (e.statement != null)) {
    throw new CborError(
      "fact and has_statement graph edges carry their statement, and only they do",
    );
  }
  if (e.statement != null) m.set("statement", encodeGraphStatementRef(e.statement));
  if (e.kind === GraphEdgeKindWire.Relation) {
    if (e.relation == null) throw new CborError("relation graph edges require an identity");
    m.set("relation", encodeRelationIdentity(e.relation));
    m.set("polarity", asTextEnum(e.polarity, assertionPolarities));
    m.set("modality", asTextEnum(e.modality, assertionModalities));
    m.set("recurrence", asTextEnum(e.recurrence, recurrences));
  } else if (
    e.relation != null ||
    e.polarity != null ||
    e.modality != null ||
    e.recurrence != null
  ) {
    throw new CborError("only relation graph edges carry identity and qualifiers");
  }
  return m;
}

function decodeGraphEdge(value: unknown): GraphEdge {
  const m = closedMap(value, [
    "from_id",
    "to_id",
    "kind",
    "label",
    "statement",
    "relation",
    "polarity",
    "modality",
    "recurrence",
  ]);
  const kind = asWireEnum(field(m, "kind"), GraphEdgeKindWire);
  const isStatement = kind === GraphEdgeKindWire.Fact || kind === GraphEdgeKindWire.HasStatement;
  if (isStatement !== m.has("statement")) {
    throw new CborError(
      "fact and has_statement graph edges carry their statement, and only they do",
    );
  }
  const edge: GraphEdge = {
    fromId: asRelationUuid(field(m, "from_id")),
    toId: asRelationUuid(field(m, "to_id")),
    kind,
    label: asStr(field(m, "label")),
    ...(isStatement ? { statement: decodeGraphStatementRef(m.get("statement")) } : {}),
  };
  if (kind === GraphEdgeKindWire.Relation) {
    return {
      ...edge,
      relation: decodeRelationIdentity(field(m, "relation")),
      ...decodeAssertionRelationQualification(m),
    };
  }
  if (["relation", "polarity", "modality", "recurrence"].some((key) => m.has(key))) {
    throw new CborError("only relation graph edges carry identity and qualifiers");
  }
  return edge;
}

/**
 * GRAPH_FETCH (`0x0163`): a paginated export of the caller's whole
 * `(namespace, space)` typed graph as a node/edge set. Default layer is the
 * concept map (entity nodes + Relation/Fact edges); `includeStatements` adds
 * value-object statement nodes, `includeMemories` adds source-memory nodes,
 * `includeMemoryEdges` adds the stored memory↔memory links between them.
 * The cursor is opaque, signed over the layer toggles.
 */
export interface GraphFetchRequest {
  /** Page size, validated server-side to `1..=500`. */
  limit: number;
  /** Empty on first page; opaque continuation token otherwise. */
  cursor: Uint8Array;
  /** Emit value-object statement nodes + their `HasStatement` edges. */
  includeStatements: boolean;
  /** Emit source memory nodes + their `Mentions` edges. */
  includeMemories: boolean;
  /** Emit the stored memory↔memory edges (`SimilarTo`, `FollowedBy`, …)
   * incident to the page's memory nodes. Requires `includeMemories` — setting
   * it alone is rejected, because the edges would have no rendered endpoints. */
  includeMemoryEdges: boolean;
  /** Include tombstoned statements/relations. Default false. */
  includeTombstoned: boolean;
  /** Keep only relations and statements whose validity window passes this
   * filter. Entity and memory nodes are not filtered. */
  validity: ValidityFilterWire;
  /** Effective identity this export runs as. `null` (CBOR-omitted) runs as the
   * connection's own key-bound identity. */
  actAs?: ActAs | null;
}

/** Encode a GRAPH_FETCH (`0x0163`) request. `act_as` trails when present. */
export function encodeGraphFetch(p: GraphFetchRequest): Uint8Array {
  return toCbor(
    requestMapWithActAs(
      [
        ["limit", p.limit],
        // `cursor` is `Vec<u8>` without serde_bytes server-side → a CBOR array
        // of ints, not a byte string (matches the *_list cursors).
        ["cursor", Array.from(p.cursor)],
        ["include_statements", p.includeStatements],
        ["include_memories", p.includeMemories],
        ["include_memory_edges", p.includeMemoryEdges],
        ["include_tombstoned", p.includeTombstoned],
        ["validity", encodeValidityFilter(p.validity)],
      ],
      p.actAs,
    ),
  );
}

/** Decode a GRAPH_FETCH (`0x0163`) request payload. */
export function decodeGraphFetch(bytes: Uint8Array): GraphFetchRequest {
  const m = asMap(fromCbor(bytes));
  return {
    limit: asU32(field(m, "limit")),
    cursor: Uint8Array.from(asArray(field(m, "cursor")).map(asU8)),
    includeStatements: asBool(field(m, "include_statements")),
    includeMemories: asBool(field(m, "include_memories")),
    includeMemoryEdges: asBool(field(m, "include_memory_edges")),
    includeTombstoned: asBool(field(m, "include_tombstoned")),
    validity: decodeValidityFilter(field(m, "validity")),
    actAs: decodeOptActAs(m),
  };
}

/** One streamed GRAPH_FETCH_RESP (`0x01E3`) frame: at most `limit` nodes plus
 * edges, no row on two pages; an edge may name a node of another page. The last frame
 * carries `isFinal = true`; a non-empty `nextCursor` means more pages remain. */
export interface GraphFetchResponseFrame {
  nodes: GraphNode[];
  edges: GraphEdge[];
  nextCursor: Uint8Array;
  isFinal: boolean;
}

/** Encode one GRAPH_FETCH_RESP (`0x01E3`) streamed frame. */
export function encodeGraphFetchResponse(p: GraphFetchResponseFrame): Uint8Array {
  return toCbor(
    new Map<string, unknown>([
      ["nodes", p.nodes.map(encodeGraphNode)],
      ["edges", p.edges.map(encodeGraphEdge)],
      // `next_cursor` is `Vec<u8>` without serde_bytes → CBOR array of ints.
      ["next_cursor", Array.from(p.nextCursor)],
      ["is_final", p.isFinal],
    ]),
  );
}

/** Decode one GRAPH_FETCH_RESP (`0x01E3`) streamed frame. */
export function decodeGraphFetchResponse(bytes: Uint8Array): GraphFetchResponseFrame {
  const m = asMap(fromCbor(bytes));
  return {
    nodes: asArray(field(m, "nodes")).map(decodeGraphNode),
    edges: asArray(field(m, "edges")).map(decodeGraphEdge),
    nextCursor: Uint8Array.from(asArray(field(m, "next_cursor")).map(asU8)),
    isFinal: asBool(field(m, "is_final")),
  };
}

// ---------------------------------------------------------------------------
// PLAN.
// ---------------------------------------------------------------------------

/** Search strategy hint for PLAN (auto, A*, MCTS, or attractor rollout). */
export enum PlanStrategy {
  Auto = 0,
  AStar = 1,
  Mcts = 2,
  AttractorRollout = 3,
}

/** Plan endpoint. Externally tagged (one-entry map keyed by variant). */
export type PlanState =
  | { kind: "ByMemoryId"; memoryId: bigint }
  | { kind: "ByText"; text: string }
  | { kind: "ByVector"; offset: number; dim: number };

function encodePlanState(s: PlanState): unknown {
  switch (s.kind) {
    case "ByMemoryId":
      return new Map<string, unknown>([["ByMemoryId", s.memoryId]]);
    case "ByText":
      return new Map<string, unknown>([["ByText", s.text]]);
    case "ByVector":
      return new Map<string, unknown>([
        [
          "ByVector",
          new Map<string, unknown>([
            ["offset", s.offset],
            ["dim", s.dim],
          ]),
        ],
      ]);
  }
}

function decodePlanState(value: unknown): PlanState {
  const m = asMap(value);
  if (m.has("ByMemoryId")) return { kind: "ByMemoryId", memoryId: asU128(m.get("ByMemoryId")) };
  if (m.has("ByText")) return { kind: "ByText", text: asStr(m.get("ByText")) };
  if (m.has("ByVector")) {
    const inner = asMap(m.get("ByVector"));
    return {
      kind: "ByVector",
      offset: asU32(field(inner, "offset")),
      dim: asU16(field(inner, "dim")),
    };
  }
  throw new CborError("unknown PlanState variant");
}

/** Resource ceiling for a PLAN search: max steps, wall time, and branches explored. */
export interface PlanBudget {
  maxSteps: number;
  maxWallTimeMs: number;
  maxBranchesExplored: number;
}

function encodePlanBudget(b: PlanBudget): Map<string, unknown> {
  return new Map<string, unknown>([
    ["max_steps", b.maxSteps],
    ["max_wall_time_ms", b.maxWallTimeMs],
    ["max_branches_explored", b.maxBranchesExplored],
  ]);
}

function decodePlanBudget(value: unknown): PlanBudget {
  const m = asMap(value);
  return {
    maxSteps: asU32(field(m, "max_steps")),
    maxWallTimeMs: asU32(field(m, "max_wall_time_ms")),
    maxBranchesExplored: asU32(field(m, "max_branches_explored")),
  };
}

/** PLAN (`0x0022`): search for a path from a start endpoint to a goal endpoint under a budget. */
export interface PlanRequest {
  start: PlanState;
  goal: PlanState;
  budget: PlanBudget;
  strategyHint: PlanStrategy | null;
  sessionFilter: bigint[] | null;
  txnId: WireUuid | null;
  /** Opt-in per-stage observability. When `true`, the final PLAN_RESP frame
   * carries a populated `trace: PlanTrace` describing every node the
   * bidirectional BFS visited (in both directions) and every meeting point
   * found, including the ones dropped by the `max_paths` cap. When `false`
   * (the default) the pipeline discards that data as before, so the flag is
   * zero-cost on the hot path. Mirrors `RecallRequest.trace`. */
  trace: boolean;
  /** Effective identity this plan runs as. `null` (CBOR-omitted) runs as the
   * connection's own key-bound identity. */
  actAs?: ActAs | null;
}

/** Encode a PLAN (`0x0022`) request. */
export function encodePlan(p: PlanRequest): Uint8Array {
  return toCbor(
    requestMapWithActAs(
      [
        ["start", encodePlanState(p.start)],
        ["goal", encodePlanState(p.goal)],
        ["budget", encodePlanBudget(p.budget)],
        ["strategy_hint", p.strategyHint === null ? null : p.strategyHint],
        ["session_filter", p.sessionFilter === null ? null : p.sessionFilter],
        ["txn_id", p.txnId],
        ["trace", p.trace ?? false],
      ],
      p.actAs,
    ),
  );
}

/** Decode a PLAN (`0x0022`) request payload. */
export function decodePlan(bytes: Uint8Array): PlanRequest {
  const m = asMap(fromCbor(bytes));
  return {
    start: decodePlanState(field(m, "start")),
    goal: decodePlanState(field(m, "goal")),
    budget: decodePlanBudget(field(m, "budget")),
    strategyHint: asOpt(field(m, "strategy_hint"), (v) => asU8(v)),
    sessionFilter: asOpt(field(m, "session_filter"), (v) => asArray(v).map(asU64)),
    txnId: asOptUuidBytes(field(m, "txn_id")),
    trace: m.has("trace") ? asBool(field(m, "trace")) : false,
    actAs: decodeOptActAs(m),
  };
}

/** Terminal disposition of a PLAN search (found, no path, budget exhausted, ...). */
export enum PlanStatus {
  GoalReached = 0,
  BudgetExhausted = 1,
  NoPathFound = 2,
  Cancelled = 3,
}

/** Transition kind between plan steps. Externally tagged; `Other` carries text. */
export type TransitionKind =
  | { kind: "Initial" }
  | { kind: "Causal" }
  | { kind: "Temporal" }
  | { kind: "Similarity" }
  | { kind: "Other"; value: string };

function encodeTransitionKind(t: TransitionKind): unknown {
  if (t.kind === "Other") return new Map<string, unknown>([["Other", t.value]]);
  return t.kind;
}

function decodeTransitionKind(value: unknown): TransitionKind {
  if (value === "Initial") return { kind: "Initial" };
  if (value === "Causal") return { kind: "Causal" };
  if (value === "Temporal") return { kind: "Temporal" };
  if (value === "Similarity") return { kind: "Similarity" };
  const m = asMap(value);
  if (m.has("Other")) return { kind: "Other", value: asStr(m.get("Other")) };
  throw new CborError("unknown TransitionKind variant");
}

/** One step along a planned path: the memory reached and the edge taken to get there. */
export interface PlanStep {
  stepIndex: number;
  memoryId: bigint;
  text: string;
  transitionKind: TransitionKind;
  confidence: number;
  estimatedDistanceToGoal: number;
}

function encodePlanStep(s: PlanStep): Map<string, unknown> {
  return new Map<string, unknown>([
    ["step_index", s.stepIndex],
    ["memory_id", s.memoryId],
    ["text", s.text],
    ["transition_kind", encodeTransitionKind(s.transitionKind)],
    ["confidence", f32(s.confidence)],
    ["estimated_distance_to_goal", f32(s.estimatedDistanceToGoal)],
  ]);
}

function decodePlanStep(value: unknown): PlanStep {
  const m = asMap(value);
  return {
    stepIndex: asU32(field(m, "step_index")),
    memoryId: asU128(field(m, "memory_id")),
    text: asStr(field(m, "text")),
    transitionKind: decodeTransitionKind(field(m, "transition_kind")),
    confidence: asFloat(field(m, "confidence")),
    estimatedDistanceToGoal: asFloat(field(m, "estimated_distance_to_goal")),
  };
}

/** PLAN_RESP (`0x00A2`), one streamed frame: a batch of path steps plus the terminal plan status on the final frame. */
export interface PlanResponseFrame {
  steps: PlanStep[];
  isFinal: boolean;
  planStatus: PlanStatus | null;
  /** Per-stage bidirectional-search trace, present only on the final frame
   * and only when the request set `trace = true`; absent (CBOR-omitted)
   * otherwise. Mirrors `RecallResponseFrame.trace`. */
  trace?: PlanTrace;
}

/** Encode one PLAN_RESP (`0x00A2`) streamed frame. */
export function encodePlanResponse(p: PlanResponseFrame): Uint8Array {
  const map = new Map<string, unknown>([
    ["steps", p.steps.map(encodePlanStep)],
    ["is_final", p.isFinal],
    ["plan_status", p.planStatus === null ? null : p.planStatus],
  ]);
  if (p.trace != null) map.set("trace", encodePlanTrace(p.trace));
  return toCbor(map);
}

/** Decode one PLAN_RESP (`0x00A2`) streamed frame. */
export function decodePlanResponse(bytes: Uint8Array): PlanResponseFrame {
  const m = asMap(fromCbor(bytes));
  const out: PlanResponseFrame = {
    steps: asArray(field(m, "steps")).map(decodePlanStep),
    isFinal: asBool(field(m, "is_final")),
    planStatus: asOpt(field(m, "plan_status"), (v) => asWireEnum(v, PlanStatus) as PlanStatus),
  };
  if (m.has("trace")) out.trace = decodePlanTrace(field(m, "trace"));
  return out;
}

// ---------------------------------------------------------------------------
// PLAN trace.
// ---------------------------------------------------------------------------

/** Which direction of the bidirectional BFS a `PlanTraceNode` was visited from. */
export enum PlanTraceDirection {
  /** Visited by the forward search, rooted at `start`. */
  Forward = 0,
  /** Visited by the backward search, rooted at `goal`. */
  Backward = 1,
}

/** One node the bidirectional BFS visited, from either direction. */
export interface PlanTraceNode {
  memoryId: bigint;
  text: string;
  direction: PlanTraceDirection;
  depth: number;
  /** The parent node's memory id this node was reached through. `null` for
   * the root (`start` in the forward direction, `goal` in the backward
   * direction). */
  parentEdge: bigint | null;
  /** The goal-proximity alignment score computed for this node, when one
   * was computed. */
  alignmentScore: number | null;
}

/** One meeting point the bidirectional BFS found where the forward and
 * backward frontiers connected. */
export interface PlanTraceMeetingPoint {
  memoryId: bigint;
  text: string;
  /** `true` when this meeting point survived the `max_paths` cap and
   * contributed a path to the response; `false` when it was found but
   * dropped by the cap. */
  includedInResult: boolean;
}

/** Per-stage observability for one traced PLAN. */
export interface PlanTrace {
  /** Every node the bidirectional BFS visited, in both directions. */
  explored: PlanTraceNode[];
  /** Every meeting point the BFS found, flagging which ones survived the
   * `max_paths` cap and made it into the returned path(s). */
  meetingPoints: PlanTraceMeetingPoint[];
}

function encodePlanTraceNode(n: PlanTraceNode): Map<string, unknown> {
  return new Map<string, unknown>([
    ["memory_id", n.memoryId],
    ["text", n.text],
    ["direction", n.direction],
    ["depth", n.depth],
    ["parent_edge", n.parentEdge],
    ["alignment_score", n.alignmentScore === null ? null : f32(n.alignmentScore)],
  ]);
}

function decodePlanTraceNode(value: unknown): PlanTraceNode {
  const m = asMap(value);
  return {
    memoryId: asU128(field(m, "memory_id")),
    text: asStr(field(m, "text")),
    direction: asWireEnum(field(m, "direction"), PlanTraceDirection) as PlanTraceDirection,
    depth: asU32(field(m, "depth")),
    parentEdge: asOpt(field(m, "parent_edge"), asU128),
    alignmentScore: asOpt(field(m, "alignment_score"), asFloat),
  };
}

function encodePlanTraceMeetingPoint(p: PlanTraceMeetingPoint): Map<string, unknown> {
  return new Map<string, unknown>([
    ["memory_id", p.memoryId],
    ["text", p.text],
    ["included_in_result", p.includedInResult],
  ]);
}

function decodePlanTraceMeetingPoint(value: unknown): PlanTraceMeetingPoint {
  const m = asMap(value);
  return {
    memoryId: asU128(field(m, "memory_id")),
    text: asStr(field(m, "text")),
    includedInResult: asBool(field(m, "included_in_result")),
  };
}

function encodePlanTrace(t: PlanTrace): Map<string, unknown> {
  return new Map<string, unknown>([
    ["explored", t.explored.map(encodePlanTraceNode)],
    ["meeting_points", t.meetingPoints.map(encodePlanTraceMeetingPoint)],
  ]);
}

function decodePlanTrace(value: unknown): PlanTrace {
  const m = asMap(value);
  return {
    explored: asArray(field(m, "explored")).map(decodePlanTraceNode),
    meetingPoints: asArray(field(m, "meeting_points")).map(decodePlanTraceMeetingPoint),
  };
}

// ---------------------------------------------------------------------------
// REASON.
// ---------------------------------------------------------------------------

/** What to reason about. Externally tagged. */
export type ObservationInput =
  | { kind: "ByMemoryId"; memoryId: bigint }
  | { kind: "ByText"; text: string };

function encodeObservationInput(o: ObservationInput): unknown {
  if (o.kind === "ByMemoryId") return new Map<string, unknown>([["ByMemoryId", o.memoryId]]);
  return new Map<string, unknown>([["ByText", o.text]]);
}

function decodeObservationInput(value: unknown): ObservationInput {
  const m = asMap(value);
  if (m.has("ByMemoryId")) return { kind: "ByMemoryId", memoryId: asU128(m.get("ByMemoryId")) };
  if (m.has("ByText")) return { kind: "ByText", text: asStr(m.get("ByText")) };
  throw new CborError("unknown ObservationInput variant");
}

/** REASON (`0x0023`): derive inferences about an observation under a depth/branch budget. */
export interface ReasonRequest {
  observation: ObservationInput;
  depth: number;
  confidenceThreshold: number;
  sessionFilter: bigint[] | null;
  maxInferences: number;
  budgetWallTimeMs: number;
  txnId: WireUuid | null;
  /** Opt-in per-stage observability. When `true`, the final REASON_RESP frame
   * carries a populated `trace: ReasonTrace` describing the full
   * base-candidate set, every edge the outward walk considered (and why each
   * was pruned), the un-collapsed per-item score components, and whether
   * topic-alignment centroid computation ran. When `false` (the default) the
   * pipeline discards that data as before, so the flag is zero-cost on the
   * hot path. Mirrors `RecallRequest.trace`. */
  trace: boolean;
  /** Effective identity this reason runs as. `null` (CBOR-omitted) runs as the
   * connection's own key-bound identity. */
  actAs?: ActAs | null;
}

/** Encode a REASON (`0x0023`) request. */
export function encodeReason(p: ReasonRequest): Uint8Array {
  return toCbor(
    requestMapWithActAs(
      [
        ["observation", encodeObservationInput(p.observation)],
        ["depth", p.depth],
        ["confidence_threshold", f32(p.confidenceThreshold)],
        ["session_filter", p.sessionFilter === null ? null : p.sessionFilter],
        ["max_inferences", p.maxInferences],
        ["budget_wall_time_ms", p.budgetWallTimeMs],
        ["txn_id", p.txnId],
        ["trace", p.trace ?? false],
      ],
      p.actAs,
    ),
  );
}

/** Decode a REASON (`0x0023`) request payload. */
export function decodeReason(bytes: Uint8Array): ReasonRequest {
  const m = asMap(fromCbor(bytes));
  return {
    observation: decodeObservationInput(field(m, "observation")),
    depth: asU32(field(m, "depth")),
    confidenceThreshold: asFloat(field(m, "confidence_threshold")),
    sessionFilter: asOpt(field(m, "session_filter"), (v) => asArray(v).map(asU64)),
    maxInferences: asU32(field(m, "max_inferences")),
    budgetWallTimeMs: asU32(field(m, "budget_wall_time_ms")),
    txnId: asOptUuidBytes(field(m, "txn_id")),
    trace: m.has("trace") ? asBool(field(m, "trace")) : false,
    actAs: decodeOptActAs(m),
  };
}

/** Terminal disposition of a REASON run (complete, budget exhausted, depth limit, cancelled). */
export enum ReasonStatus {
  Complete = 0,
  BudgetExhausted = 1,
  DepthLimitReached = 2,
  Cancelled = 3,
}

/** Inference kind. Externally tagged; `Other` carries text. */
export type InferenceKind =
  | { kind: "CausalExplanation" }
  | { kind: "EvidenceAccumulation" }
  | { kind: "AnalogicalInference" }
  | { kind: "Other"; value: string };

function encodeInferenceKind(i: InferenceKind): unknown {
  if (i.kind === "Other") return new Map<string, unknown>([["Other", i.value]]);
  return i.kind;
}

function decodeInferenceKind(value: unknown): InferenceKind {
  if (value === "CausalExplanation") return { kind: "CausalExplanation" };
  if (value === "EvidenceAccumulation") return { kind: "EvidenceAccumulation" };
  if (value === "AnalogicalInference") return { kind: "AnalogicalInference" };
  const m = asMap(value);
  if (m.has("Other")) return { kind: "Other", value: asStr(m.get("Other")) };
  throw new CborError("unknown InferenceKind variant");
}

/** One inference: the claim, its supporting/contradicting memories, confidence, and the inference kind. */
export interface InferenceStep {
  stepIndex: number;
  claim: string;
  supportingMemories: bigint[];
  contradictingMemories: bigint[];
  confidence: number;
  inferenceKind: InferenceKind;
}

function encodeInferenceStep(s: InferenceStep): Map<string, unknown> {
  return new Map<string, unknown>([
    ["step_index", s.stepIndex],
    ["claim", s.claim],
    ["supporting_memories", s.supportingMemories],
    ["contradicting_memories", s.contradictingMemories],
    ["confidence", f32(s.confidence)],
    ["inference_kind", encodeInferenceKind(s.inferenceKind)],
  ]);
}

function decodeInferenceStep(value: unknown): InferenceStep {
  const m = asMap(value);
  return {
    stepIndex: asU32(field(m, "step_index")),
    claim: asStr(field(m, "claim")),
    supportingMemories: asArray(field(m, "supporting_memories")).map(asU128),
    contradictingMemories: asArray(field(m, "contradicting_memories")).map(asU128),
    confidence: asFloat(field(m, "confidence")),
    inferenceKind: decodeInferenceKind(field(m, "inference_kind")),
  };
}

/** REASON_RESP (`0x00A3`), one streamed frame: a batch of inference steps plus the terminal reason status on the final frame. */
export interface ReasonResponseFrame {
  inferences: InferenceStep[];
  isFinal: boolean;
  reasonStatus: ReasonStatus | null;
  /** Per-stage read-pipeline trace, present only on the final frame and only
   * when the request set `trace = true`; absent (CBOR-omitted) otherwise.
   * Mirrors `RecallResponseFrame.trace`. */
  trace?: ReasonTrace;
}

/** Encode one REASON_RESP (`0x00A3`) streamed frame. */
export function encodeReasonResponse(p: ReasonResponseFrame): Uint8Array {
  const map = new Map<string, unknown>([
    ["inferences", p.inferences.map(encodeInferenceStep)],
    ["is_final", p.isFinal],
    ["reason_status", p.reasonStatus === null ? null : p.reasonStatus],
  ]);
  if (p.trace != null) map.set("trace", encodeReasonTrace(p.trace));
  return toCbor(map);
}

/** Decode one REASON_RESP (`0x00A3`) streamed frame. */
export function decodeReasonResponse(bytes: Uint8Array): ReasonResponseFrame {
  const m = asMap(fromCbor(bytes));
  const out: ReasonResponseFrame = {
    inferences: asArray(field(m, "inferences")).map(decodeInferenceStep),
    isFinal: asBool(field(m, "is_final")),
    reasonStatus: asOpt(
      field(m, "reason_status"),
      (v) => asWireEnum(v, ReasonStatus) as ReasonStatus,
    ),
  };
  if (m.has("trace")) out.trace = decodeReasonTrace(field(m, "trace"));
  return out;
}

// ---------------------------------------------------------------------------
// REASON trace.
// ---------------------------------------------------------------------------

/** One base-candidate hit surfaced in a REASON trace. */
export interface ReasonTraceCandidate {
  memoryId: bigint;
  text: string;
  score: number;
}

/** The base observation's resolved candidate set, before any evidence walk,
 * together with the hits the stance pass found could not count towards either
 * side of the aggregate.
 *
 * `undetermined` and `unrelated` are what distinguish the two ways a REASON
 * reaches confidence `0.0` with no evidence listed: the topic is covered but
 * no agreement could be read, or the space holds nothing on the topic at
 * all. */
export interface ReasonTraceBase {
  candidates: ReasonTraceCandidate[];
  /** Base hits on the observation's topic whose agreement with it could not
   * be established, because one of the two texts asserts no state the other
   * can agree or disagree with. A caller may conclude that the topic is
   * covered here and nothing more — never agreement, and never that the topic
   * is unknown.
   *
   * Ids only: every one appears in `candidates`, which carries its text and
   * score. Empty for a `ByMemoryId` observation, whose resolved seed IS the
   * observation and so is never classified against it. */
  undetermined: bigint[];
  /** Base hits that are not about the observation's topic. They bear on
   * nothing the observation claims, so a base set that is entirely unrelated
   * means the space holds no evidence on the topic either way.
   *
   * Shares `undetermined`'s id and `ByMemoryId` rules. */
  unrelated: bigint[];
}

/** One edge the outward walk visited, considered or dropped. */
export interface ReasonTraceEdgeCandidate {
  memoryId: bigint;
  text: string;
  edgeKind: EdgeKindWire;
  depth: number;
  fromMemoryId: bigint;
  rawScore: number;
}

/** A memory id plus its stored text, with no other payload — the shared
 * shape for the walk's plain id-dropped buckets (tombstone / visited /
 * trim-cap) so an opaque id is never surfaced without the content that
 * explains the drop. */
export interface ReasonTraceIdWithText {
  memoryId: bigint;
  text: string;
}

/** A memory id paired with the score it was dropped at. */
export interface ReasonTraceScoredId {
  memoryId: bigint;
  text: string;
  score: number;
}

/** Everything the outward evidence walk considered and every reason an edge
 * or item was pruned before becoming a surviving `InferenceStep`. */
export interface ReasonTraceWalk {
  /** Every edge the walk visited at each node, before any pruning — the
   * direct analogue of `RecallTraceRetriever.candidates`. */
  considered: ReasonTraceEdgeCandidate[];
  /** Edges pruned by the edge-kind filter. */
  droppedByEdgeKind: ReasonTraceEdgeCandidate[];
  /** Edges pruned because the target memory was tombstoned. */
  droppedByTombstone: ReasonTraceIdWithText[];
  /** Edges pruned because the target memory was already visited. */
  droppedByVisited: ReasonTraceIdWithText[];
  /** Evidence items pruned by `confidence_threshold` in `filter_and_trim`. */
  droppedByConfidence: ReasonTraceScoredId[];
  /** Supporting-evidence items dropped by the per-inference trim cap. */
  droppedByMaxSupporting: ReasonTraceIdWithText[];
  /** Contradicting-evidence items dropped by the per-inference trim cap. */
  droppedByMaxContradicting: ReasonTraceIdWithText[];
}

/** The un-collapsed multiplicative score components combined into one
 * `InferenceStep.confidence` value. */
export interface ReasonTraceScoreBreakdown {
  memoryId: bigint;
  text: string;
  baseSimilarity: number;
  decay: number;
  weightProduct: number;
  alignment: number;
  /** Structural-fit nudge from VSA analogical inference (bind/bundle/
   * `analogy_query` over the item's statement-graph triple against the
   * observation's own triple). Neutral `1.0` when no triple is resolvable
   * for the item — a re-rank nudge only, never a gate. */
  analogicalFit: number;
  finalScore: number;
}

/** Whether topic-alignment centroid computation ran for this REASON. */
export interface ReasonTraceCentroid {
  computed: boolean;
  /** Populated when `computed = false`; `null` otherwise. */
  skippedReason: string | null;
}

/** Per-stage observability for one traced REASON. */
export interface ReasonTrace {
  /** The full HNSW hit set resolved for the base observation, not just the
   * subset that seeded the walk. */
  base: ReasonTraceBase;
  /** Everything the outward evidence walk touched: considered edges and
   * every prune reason, one bucket per prune point. */
  walk: ReasonTraceWalk;
  /** Un-collapsed score components for every surviving evidence item. */
  scoring: ReasonTraceScoreBreakdown[];
  /** Whether topic-alignment centroid computation ran, and why not when it
   * didn't. */
  centroid: ReasonTraceCentroid;
}

function encodeReasonTraceCandidate(c: ReasonTraceCandidate): Map<string, unknown> {
  return new Map<string, unknown>([
    ["memory_id", c.memoryId],
    ["text", c.text],
    ["score", f32(c.score)],
  ]);
}

function decodeReasonTraceCandidate(value: unknown): ReasonTraceCandidate {
  const c = asMap(value);
  return {
    memoryId: asU128(field(c, "memory_id")),
    text: asStr(field(c, "text")),
    score: asFloat(field(c, "score")),
  };
}

function encodeReasonTraceEdgeCandidate(e: ReasonTraceEdgeCandidate): Map<string, unknown> {
  return new Map<string, unknown>([
    ["memory_id", e.memoryId],
    ["text", e.text],
    ["edge_kind", e.edgeKind],
    ["depth", e.depth],
    ["from_memory_id", e.fromMemoryId],
    ["raw_score", f32(e.rawScore)],
  ]);
}

function decodeReasonTraceEdgeCandidate(value: unknown): ReasonTraceEdgeCandidate {
  const e = asMap(value);
  return {
    memoryId: asU128(field(e, "memory_id")),
    text: asStr(field(e, "text")),
    edgeKind: asU8(field(e, "edge_kind")),
    depth: asU32(field(e, "depth")),
    fromMemoryId: asU128(field(e, "from_memory_id")),
    rawScore: asFloat(field(e, "raw_score")),
  };
}

function encodeReasonTraceIdWithText(i: ReasonTraceIdWithText): Map<string, unknown> {
  return new Map<string, unknown>([
    ["memory_id", i.memoryId],
    ["text", i.text],
  ]);
}

function decodeReasonTraceIdWithText(value: unknown): ReasonTraceIdWithText {
  const i = asMap(value);
  return {
    memoryId: asU128(field(i, "memory_id")),
    text: asStr(field(i, "text")),
  };
}

function encodeReasonTraceScoredId(s: ReasonTraceScoredId): Map<string, unknown> {
  return new Map<string, unknown>([
    ["memory_id", s.memoryId],
    ["text", s.text],
    ["score", f32(s.score)],
  ]);
}

function decodeReasonTraceScoredId(value: unknown): ReasonTraceScoredId {
  const s = asMap(value);
  return {
    memoryId: asU128(field(s, "memory_id")),
    text: asStr(field(s, "text")),
    score: asFloat(field(s, "score")),
  };
}

function encodeReasonTraceScoreBreakdown(s: ReasonTraceScoreBreakdown): Map<string, unknown> {
  return new Map<string, unknown>([
    ["memory_id", s.memoryId],
    ["text", s.text],
    ["base_similarity", f32(s.baseSimilarity)],
    ["decay", f32(s.decay)],
    ["weight_product", f32(s.weightProduct)],
    ["alignment", f32(s.alignment)],
    ["analogical_fit", f32(s.analogicalFit)],
    ["final_score", f32(s.finalScore)],
  ]);
}

function decodeReasonTraceScoreBreakdown(value: unknown): ReasonTraceScoreBreakdown {
  const s = asMap(value);
  return {
    memoryId: asU128(field(s, "memory_id")),
    text: asStr(field(s, "text")),
    baseSimilarity: asFloat(field(s, "base_similarity")),
    decay: asFloat(field(s, "decay")),
    weightProduct: asFloat(field(s, "weight_product")),
    alignment: asFloat(field(s, "alignment")),
    analogicalFit: asFloat(field(s, "analogical_fit")),
    finalScore: asFloat(field(s, "final_score")),
  };
}

function encodeReasonTrace(t: ReasonTrace): Map<string, unknown> {
  return new Map<string, unknown>([
    [
      "base",
      new Map<string, unknown>([
        ["candidates", t.base.candidates.map(encodeReasonTraceCandidate)],
        ["undetermined", t.base.undetermined],
        ["unrelated", t.base.unrelated],
      ]),
    ],
    [
      "walk",
      new Map<string, unknown>([
        ["considered", t.walk.considered.map(encodeReasonTraceEdgeCandidate)],
        ["dropped_by_edge_kind", t.walk.droppedByEdgeKind.map(encodeReasonTraceEdgeCandidate)],
        ["dropped_by_tombstone", t.walk.droppedByTombstone.map(encodeReasonTraceIdWithText)],
        ["dropped_by_visited", t.walk.droppedByVisited.map(encodeReasonTraceIdWithText)],
        ["dropped_by_confidence", t.walk.droppedByConfidence.map(encodeReasonTraceScoredId)],
        [
          "dropped_by_max_supporting",
          t.walk.droppedByMaxSupporting.map(encodeReasonTraceIdWithText),
        ],
        [
          "dropped_by_max_contradicting",
          t.walk.droppedByMaxContradicting.map(encodeReasonTraceIdWithText),
        ],
      ]),
    ],
    ["scoring", t.scoring.map(encodeReasonTraceScoreBreakdown)],
    [
      "centroid",
      new Map<string, unknown>([
        ["computed", t.centroid.computed],
        ["skipped_reason", t.centroid.skippedReason],
      ]),
    ],
  ]);
}

function decodeReasonTrace(value: unknown): ReasonTrace {
  const m = asMap(value);
  const base = asMap(field(m, "base"));
  const walk = asMap(field(m, "walk"));
  const centroid = asMap(field(m, "centroid"));
  return {
    base: {
      candidates: asArray(field(base, "candidates")).map(decodeReasonTraceCandidate),
      undetermined: asArray(field(base, "undetermined")).map(asU128),
      unrelated: asArray(field(base, "unrelated")).map(asU128),
    },
    walk: {
      considered: asArray(field(walk, "considered")).map(decodeReasonTraceEdgeCandidate),
      droppedByEdgeKind: asArray(field(walk, "dropped_by_edge_kind")).map(
        decodeReasonTraceEdgeCandidate,
      ),
      droppedByTombstone: asArray(field(walk, "dropped_by_tombstone")).map(
        decodeReasonTraceIdWithText,
      ),
      droppedByVisited: asArray(field(walk, "dropped_by_visited")).map(decodeReasonTraceIdWithText),
      droppedByConfidence: asArray(field(walk, "dropped_by_confidence")).map(
        decodeReasonTraceScoredId,
      ),
      droppedByMaxSupporting: asArray(field(walk, "dropped_by_max_supporting")).map(
        decodeReasonTraceIdWithText,
      ),
      droppedByMaxContradicting: asArray(field(walk, "dropped_by_max_contradicting")).map(
        decodeReasonTraceIdWithText,
      ),
    },
    scoring: asArray(field(m, "scoring")).map(decodeReasonTraceScoreBreakdown),
    centroid: {
      computed: asBool(field(centroid, "computed")),
      skippedReason: asOpt(field(centroid, "skipped_reason"), asStr),
    },
  };
}

// ---------------------------------------------------------------------------
// TXN_BEGIN / TXN_COMMIT / TXN_ABORT.
// ---------------------------------------------------------------------------

/** TXN_BEGIN (`0x0040`): open a transaction under a client-minted id that later writes enroll in. */
export interface TxnBeginRequest {
  txnId: WireUuid;
  timeoutSeconds: number;
  /** Effective identity every write buffered in this transaction commits as,
   * on behalf of the connection principal. Delegation is fixed at begin.
   * Commit and abort may restate the same identity. */
  actAs?: ActAs | null;
}

/** Encode a TXN_BEGIN (`0x0040`) request. `act_as` follows `timeout_seconds`
 * and is omitted from the map when `null`. */
export function encodeTxnBegin(p: TxnBeginRequest): Uint8Array {
  return toCbor(
    requestMapWithActAs(
      [
        ["txn_id", p.txnId],
        ["timeout_seconds", p.timeoutSeconds],
      ],
      p.actAs,
    ),
  );
}

/** Decode a TXN_BEGIN (`0x0040`) request payload. */
export function decodeTxnBegin(bytes: Uint8Array): TxnBeginRequest {
  const m = closedMap(fromCbor(bytes), ["txn_id", "timeout_seconds", "act_as"]);
  return {
    txnId: asUuidBytes(field(m, "txn_id")),
    timeoutSeconds: asU32(field(m, "timeout_seconds")),
    actAs: decodeOptActAs(m),
  };
}

/** TXN_BEGIN_RESP (`0x00C0`): confirmation the transaction is open. */
export interface TxnBeginResponse {
  txnId: WireUuid;
  timeoutSeconds: number;
  startedAtUnixNanos: bigint;
}

/** Encode a TXN_BEGIN_RESP (`0x00C0`) payload. */
export function encodeTxnBeginResponse(p: TxnBeginResponse): Uint8Array {
  return toCbor(
    new Map<string, unknown>([
      ["txn_id", p.txnId],
      ["timeout_seconds", p.timeoutSeconds],
      ["started_at_unix_nanos", p.startedAtUnixNanos],
    ]),
  );
}

/** Decode a TXN_BEGIN_RESP (`0x00C0`) payload. */
export function decodeTxnBeginResponse(bytes: Uint8Array): TxnBeginResponse {
  const m = asMap(fromCbor(bytes));
  return {
    txnId: asUuidBytes(field(m, "txn_id")),
    timeoutSeconds: asU32(field(m, "timeout_seconds")),
    startedAtUnixNanos: asU64(field(m, "started_at_unix_nanos")),
  };
}

/** TXN_COMMIT (`0x0041`): apply a transaction's buffered writes. */
export interface TxnCommitRequest {
  txnId: WireUuid;
  /** Optional selector for the identity fixed at begin. */
  actAs?: ActAs | null;
}

/** Encode a TXN_COMMIT (`0x0041`) request. */
export function encodeTxnCommit(p: TxnCommitRequest): Uint8Array {
  return toCbor(requestMapWithActAs([["txn_id", p.txnId]], p.actAs));
}

/** Decode a TXN_COMMIT (`0x0041`) request payload. */
export function decodeTxnCommit(bytes: Uint8Array): TxnCommitRequest {
  const m = closedMap(fromCbor(bytes), ["txn_id", "act_as"]);
  return { txnId: asUuidBytes(field(m, "txn_id")), ...spreadOptActAs(m) };
}

/** TXN_COMMIT_RESP (`0x00C1`): how many operations the commit applied. */
export interface TxnCommitResponse {
  txnId: WireUuid;
  committedAtUnixNanos: bigint;
  operationsApplied: number;
}

/** Encode a TXN_COMMIT_RESP (`0x00C1`) payload. */
export function encodeTxnCommitResponse(p: TxnCommitResponse): Uint8Array {
  return toCbor(
    new Map<string, unknown>([
      ["txn_id", p.txnId],
      ["committed_at_unix_nanos", p.committedAtUnixNanos],
      ["operations_applied", p.operationsApplied],
    ]),
  );
}

/** Decode a TXN_COMMIT_RESP (`0x00C1`) payload. */
export function decodeTxnCommitResponse(bytes: Uint8Array): TxnCommitResponse {
  const m = asMap(fromCbor(bytes));
  return {
    txnId: asUuidBytes(field(m, "txn_id")),
    committedAtUnixNanos: asU64(field(m, "committed_at_unix_nanos")),
    operationsApplied: asU32(field(m, "operations_applied")),
  };
}

/** TXN_ABORT (`0x0042`): discard a transaction's buffered writes. */
export interface TxnAbortRequest {
  txnId: WireUuid;
  /** Optional selector for the identity fixed at begin. */
  actAs?: ActAs | null;
}

/** Encode a TXN_ABORT (`0x0042`) request. */
export function encodeTxnAbort(p: TxnAbortRequest): Uint8Array {
  return toCbor(requestMapWithActAs([["txn_id", p.txnId]], p.actAs));
}

/** Decode a TXN_ABORT (`0x0042`) request payload. */
export function decodeTxnAbort(bytes: Uint8Array): TxnAbortRequest {
  const m = closedMap(fromCbor(bytes), ["txn_id", "act_as"]);
  return { txnId: asUuidBytes(field(m, "txn_id")), ...spreadOptActAs(m) };
}

/** TXN_ABORT_RESP (`0x00C2`): confirmation the transaction was discarded. */
export interface TxnAbortResponse {
  txnId: WireUuid;
  operationsDiscarded: number;
}

/** Encode a TXN_ABORT_RESP (`0x00C2`) payload. */
export function encodeTxnAbortResponse(p: TxnAbortResponse): Uint8Array {
  return toCbor(
    new Map<string, unknown>([
      ["txn_id", p.txnId],
      ["operations_discarded", p.operationsDiscarded],
    ]),
  );
}

/** Decode a TXN_ABORT_RESP (`0x00C2`) payload. */
export function decodeTxnAbortResponse(bytes: Uint8Array): TxnAbortResponse {
  const m = asMap(fromCbor(bytes));
  return {
    txnId: asUuidBytes(field(m, "txn_id")),
    operationsDiscarded: asU32(field(m, "operations_discarded")),
  };
}

// ---------------------------------------------------------------------------
// GET_CAPABILITIES.
// ---------------------------------------------------------------------------

/** Empty request body — capabilities are server-side state.
 *
 * `Record<string, never>` rather than `{}`: an empty interface accepts every
 * non-nullish value, so `encodeGetCapabilities(0)` would typecheck. */
export type GetCapabilitiesRequest = {
  /** Run as a tenant on a shared-pool connection: the server then filters
   * `schemaNamespaces` to the effective namespace. Absent → the empty map. */
  actAs?: ActAs | null;
};

/** Encode a GET_CAPABILITIES (`0x0032`) request (empty map unless `actAs`). */
export function encodeGetCapabilities(p: GetCapabilitiesRequest): Uint8Array {
  return toCbor(requestMapWithActAs([], p.actAs ?? null));
}

/** Decode a GET_CAPABILITIES (`0x0032`) request payload. */
export function decodeGetCapabilities(bytes: Uint8Array): GetCapabilitiesRequest {
  return spreadOptActAs(asMap(fromCbor(bytes)));
}

/** The connected shard's live capability flags: reranker loaded, extractor tiers enabled, and embedding dimensionality. */
export interface Capabilities {
  rerank: boolean;
  llmExtractor: boolean;
  classifierExtractor: boolean;
  patternExtractor: boolean;
  schemaNamespaces: string[];
  vectorDim: number;
}

/** GET_CAPABILITIES_RESP (`0x00B2`): the shard's live capabilities plus the active user schema namespaces. */
export interface GetCapabilitiesResponse {
  capabilities: Capabilities;
}

/** Encode a GET_CAPABILITIES_RESP (`0x00B2`) payload. */
export function encodeGetCapabilitiesResponse(p: GetCapabilitiesResponse): Uint8Array {
  const c = p.capabilities;
  return toCbor(
    new Map<string, unknown>([
      [
        "capabilities",
        new Map<string, unknown>([
          ["rerank", c.rerank],
          ["llm_extractor", c.llmExtractor],
          ["classifier_extractor", c.classifierExtractor],
          ["pattern_extractor", c.patternExtractor],
          ["schema_namespaces", c.schemaNamespaces],
          ["vector_dim", c.vectorDim],
        ]),
      ],
    ]),
  );
}

/** Decode a GET_CAPABILITIES_RESP (`0x00B2`) payload. */
export function decodeGetCapabilitiesResponse(bytes: Uint8Array): GetCapabilitiesResponse {
  const m = asMap(fromCbor(bytes));
  const c = asMap(field(m, "capabilities"));
  return {
    capabilities: {
      rerank: asBool(field(c, "rerank")),
      llmExtractor: asBool(field(c, "llm_extractor")),
      classifierExtractor: asBool(field(c, "classifier_extractor")),
      patternExtractor: asBool(field(c, "pattern_extractor")),
      schemaNamespaces: asArray(field(c, "schema_namespaces")).map(asStr),
      vectorDim: asU16(field(c, "vector_dim")),
    },
  };
}

// ---------------------------------------------------------------------------
// EXTRACTOR_LIST.
// ---------------------------------------------------------------------------

/** Largest `limit` one `EXTRACTOR_LIST_REQ` may ask for. */
export const EXTRACTOR_LIST_MAX_LIMIT = 1000;

/** EXTRACTOR_LIST (`0x0124`): one page of the extractors the effective scope
 * resolves, ordered by qualified name. `limit` is validated server-side to
 * 1..={@link EXTRACTOR_LIST_MAX_LIMIT}; `cursor` is empty on the first page,
 * otherwise the prior page's `nextCursor`. */
export interface ExtractorListRequest {
  limit: number;
  /** Empty on the first page; otherwise the opaque `nextCursor`. */
  cursor: Uint8Array;
  /** Effective identity this list runs as. `null` (CBOR-omitted) runs as the
   * connection's own key-bound identity. */
  actAs?: ActAs | null;
}

/** Encode an EXTRACTOR_LIST (`0x0124`) request. */
export function encodeExtractorList(p: ExtractorListRequest): Uint8Array {
  return encodePageRequest(p);
}

/** Decode an EXTRACTOR_LIST (`0x0124`) request payload. */
export function decodeExtractorList(bytes: Uint8Array): ExtractorListRequest {
  return decodePageRequest(bytes);
}

/** One row in an {@link ExtractorListResponseFrame}: the extractor's id,
 * owning namespace, name, tier kind (`0`=pattern, `1`=classifier, `2`=llm),
 * schema version, and creation timestamp. */
export interface ExtractorListItem {
  extractorId: number;
  namespace: string;
  name: string;
  kind: number;
  schemaVersion: number;
  createdAtUnixNanos: bigint;
}

/** EXTRACTOR_LIST_RESP (`0x01A4`): one page of extractors. A non-empty
 * `nextCursor` means rows may follow; a page can hold fewer than `limit`
 * rows, even none, so page until `nextCursor` is empty. */
export interface ExtractorListResponseFrame {
  items: ExtractorListItem[];
  /** Empty when the listing is exhausted; otherwise resume from it. */
  nextCursor: Uint8Array;
}

/** Encode an EXTRACTOR_LIST_RESP (`0x01A4`) payload. */
export function encodeExtractorListResponse(p: ExtractorListResponseFrame): Uint8Array {
  return toCbor(
    new Map<string, unknown>([
      [
        "items",
        p.items.map(
          (it) =>
            new Map<string, unknown>([
              ["extractor_id", it.extractorId],
              ["namespace", it.namespace],
              ["name", it.name],
              ["kind", it.kind],
              ["schema_version", it.schemaVersion],
              ["created_at_unix_nanos", it.createdAtUnixNanos],
            ]),
        ),
      ],
      ["next_cursor", Array.from(p.nextCursor)],
    ]),
  );
}

/** Decode an EXTRACTOR_LIST_RESP (`0x01A4`) payload. */
export function decodeExtractorListResponse(bytes: Uint8Array): ExtractorListResponseFrame {
  const m = asMap(fromCbor(bytes));
  return {
    items: asArray(field(m, "items")).map((v) => {
      const im = asMap(v);
      return {
        extractorId: asU32(field(im, "extractor_id")),
        namespace: asStr(field(im, "namespace")),
        name: asStr(field(im, "name")),
        kind: asU8(field(im, "kind")),
        schemaVersion: asU32(field(im, "schema_version")),
        createdAtUnixNanos: asU64(field(im, "created_at_unix_nanos")),
      };
    }),
    nextCursor: decodeByteArray(field(m, "next_cursor")),
  };
}

// ---------------------------------------------------------------------------
// ENTITY_GET / ENTITY_LIST.
// ---------------------------------------------------------------------------

/** A full entity row as returned by reads: id, type, canonical/normalized names, aliases, attributes, mention count, and lifecycle stamps. */
export interface EntityView {
  entityId: WireUuid;
  entityTypeId: number;
  /** The entity's open, coarse kind: the detection label key of the evidence
   * that created it (`person`, `organization`, `place`, `thing` or a user
   * label). `null` when no labelled evidence created it. */
  kind: string | null;
  /** The entity's canonical name, or `null` when no readable spelling is left:
   * the name lives on the mentions that supplied it, and every contributing
   * subject has been erased. The row still exists, still has its type, its
   * aliases and its edges; only the name is unrecoverable. Always present on
   * the wire, as an explicit CBOR null. */
  canonicalName: string | null;
  /** The folded form of `canonicalName` used for name lookup. `null` for the
   * same reason `canonicalName` is: there is no readable name to fold. */
  normalizedName: string | null;
  aliases: string[];
  attributesBlob: Uint8Array;
  mentionCount: number;
  /** When the entity was first mentioned. An entity row carries no time of its
   * own; this is read from a readable mention, so it is `null` for the same
   * reason the name is — every contributing subject was erased. Never render
   * `null` as the epoch: the entity was not created in 1970. */
  createdAtUnixNanos: bigint | null;
  /** When the entity was last mentioned, read from a readable mention and
   * `null` when none is readable. */
  updatedAtUnixNanos: bigint | null;
  /** All-zero (16 bytes) means "not merged". */
  mergedInto: WireUuid;
  embeddingVersion: number;
  flags: number;
}

function encodeEntityView(e: EntityView): Map<string, unknown> {
  return new Map<string, unknown>([
    ["entity_id", e.entityId],
    ["entity_type_id", e.entityTypeId],
    ["kind", e.kind],
    ["canonical_name", e.canonicalName],
    ["normalized_name", e.normalizedName],
    ["aliases", e.aliases],
    ["attributes_blob", Array.from(e.attributesBlob)],
    ["mention_count", e.mentionCount],
    ["created_at_unix_nanos", e.createdAtUnixNanos],
    ["updated_at_unix_nanos", e.updatedAtUnixNanos],
    ["merged_into", e.mergedInto],
    ["embedding_version", e.embeddingVersion],
    ["flags", e.flags],
  ]);
}

function decodeEntityView(value: unknown): EntityView {
  const m = asMap(value);
  return {
    entityId: asUuidBytes(field(m, "entity_id")),
    entityTypeId: asU32(field(m, "entity_type_id")),
    kind: asOpt(field(m, "kind"), asStr),
    canonicalName: asOpt(field(m, "canonical_name"), asStr),
    normalizedName: asOpt(field(m, "normalized_name"), asStr),
    aliases: asArray(field(m, "aliases")).map(asStr),
    attributesBlob: Uint8Array.from(asArray(field(m, "attributes_blob")).map(asU8)),
    mentionCount: asU32(field(m, "mention_count")),
    createdAtUnixNanos: asOpt(field(m, "created_at_unix_nanos"), asU64),
    updatedAtUnixNanos: asOpt(field(m, "updated_at_unix_nanos"), asU64),
    mergedInto: asUuidBytes(field(m, "merged_into")),
    embeddingVersion: asU32(field(m, "embedding_version")),
    flags: asU32(field(m, "flags")),
  };
}

/** ENTITY_GET (`0x0131`): fetch one entity by id. */
export interface EntityGetRequest {
  entityId: WireUuid;
  /** Effective identity this get runs as, on behalf of the connection
   * principal. `null` (the common case, CBOR-omitted) runs as the connection's
   * own key-bound identity. */
  actAs?: ActAs | null;
}

/** Encode an ENTITY_GET (`0x0131`) request. */
export function encodeEntityGet(p: EntityGetRequest): Uint8Array {
  return toCbor(requestMapWithActAs([["entity_id", p.entityId]], p.actAs));
}

/** Decode an ENTITY_GET (`0x0131`) request payload. */
export function decodeEntityGet(bytes: Uint8Array): EntityGetRequest {
  const m = asMap(fromCbor(bytes));
  return { entityId: asUuidBytes(field(m, "entity_id")), actAs: decodeOptActAs(m) };
}

/** ENTITY_GET_RESP (`0x01B1`): the requested entity view plus the
 *  merge-redirect chain that was walked to reach it. */
export interface EntityGetResponse {
  entity: EntityView;
  /** Merge audit trail: the redirect ids the GET walked through to reach
   *  `entity` (the survivor), in order, EXCLUDING the survivor. Empty on a
   *  direct hit. For `A -> B -> C`, `ENTITY_GET(A)` returns `entity = C` and
   *  `resolvedFrom = [A, B]`. Each id is a 16-byte CBOR byte string. */
  resolvedFrom: WireUuid[];
  /** Live entities of the caller's `(namespace, space)` that a merge proposal
   *  pairs with `entity`, on either side: at most 8, distinct, never `entity`
   *  itself. A non-empty list invites `ENTITY_MERGE`; a merge or tombstone of
   *  either side removes the pair. Empty when no proposal names the entity.
   *  Each id is a 16-byte CBOR byte string. */
  duplicateCandidates: WireUuid[];
}

/** Encode an ENTITY_GET_RESP (`0x01B1`) payload. */
export function encodeEntityGetResponse(p: EntityGetResponse): Uint8Array {
  return toCbor(
    new Map<string, unknown>([
      ["entity", encodeEntityView(p.entity)],
      ["resolved_from", p.resolvedFrom.map(asUuidBytes)],
      ["duplicate_candidates", p.duplicateCandidates.map(asUuidBytes)],
    ]),
  );
}

/** Decode an ENTITY_GET_RESP (`0x01B1`) payload. */
export function decodeEntityGetResponse(bytes: Uint8Array): EntityGetResponse {
  const m = asMap(fromCbor(bytes));
  return {
    entity: decodeEntityView(field(m, "entity")),
    resolvedFrom: asArray(field(m, "resolved_from")).map(asUuidBytes),
    duplicateCandidates: asArray(field(m, "duplicate_candidates")).map(asUuidBytes),
  };
}

/** ENTITY_LIST (`0x0137`): page through entities with optional name-prefix and
 * mention-count filters and a cursor. An empty `namePrefix` and
 * `mentionCountMin = 0` mean no filter. `entityTypeId = 0` enumerates every
 * type of the space. `limit = 0` is rejected rather than treated as
 * unlimited. */
export interface EntityListRequest {
  /**
   * The entity type id to enumerate; `0` enumerates every type of the space.
   * Pages are keyset-ordered and the cursor is bound to the space.
   */
  entityTypeId: number;
  /** Empty = no name filter. */
  namePrefix: string;
  /** Open kind to keep (`person`, `organization`, …, or a user detection
   * label, with or without its schema namespace); empty = every kind. */
  kind: string;
  /** Minimum mention count; `0` = no lower bound. */
  mentionCountMin: number;
  includeTombstoned: boolean;
  includeMerged: boolean;
  /** Page size, validated server-side to `1..=1000`; `0` is rejected. */
  limit: number;
  /** Empty on first page; opaque continuation token otherwise. */
  cursor: Uint8Array;
  /** Effective identity this list runs as, on behalf of the connection
   * principal. `null` (the common case, CBOR-omitted) runs as the connection's
   * own key-bound identity. */
  actAs?: ActAs | null;
}

/** Encode an ENTITY_LIST (`0x0137`) request. */
export function encodeEntityList(p: EntityListRequest): Uint8Array {
  return toCbor(
    requestMapWithActAs(
      [
        ["entity_type_id", p.entityTypeId],
        ["name_prefix", p.namePrefix],
        ["kind", p.kind],
        ["mention_count_min", p.mentionCountMin],
        ["include_tombstoned", p.includeTombstoned],
        ["include_merged", p.includeMerged],
        ["limit", p.limit],
        ["cursor", Array.from(p.cursor)],
      ],
      p.actAs,
    ),
  );
}

/** Decode an ENTITY_LIST (`0x0137`) request payload. */
export function decodeEntityList(bytes: Uint8Array): EntityListRequest {
  const m = asMap(fromCbor(bytes));
  return {
    entityTypeId: asU32(field(m, "entity_type_id")),
    namePrefix: asStr(field(m, "name_prefix")),
    kind: asStr(field(m, "kind")),
    mentionCountMin: asU32(field(m, "mention_count_min")),
    includeTombstoned: asBool(field(m, "include_tombstoned")),
    includeMerged: asBool(field(m, "include_merged")),
    limit: asU32(field(m, "limit")),
    cursor: Uint8Array.from(asArray(field(m, "cursor")).map(asU8)),
    actAs: decodeOptActAs(m),
  };
}

/** One entry in an ENTITY_LIST page: the entity id and its canonical name. */
export interface EntityListItem {
  entity: EntityView;
}

/** ENTITY_LIST_RESP (`0x01B7`), one streamed frame: a page of entities plus the next cursor and running count. */
export interface EntityListResponseFrame {
  items: EntityListItem[];
  nextCursor: Uint8Array;
  cumulativeCount: number;
  isFinal: boolean;
}

/** Encode one ENTITY_LIST_RESP (`0x01B7`) streamed frame. */
export function encodeEntityListResponse(p: EntityListResponseFrame): Uint8Array {
  return toCbor(
    new Map<string, unknown>([
      [
        "items",
        p.items.map((it) => new Map<string, unknown>([["entity", encodeEntityView(it.entity)]])),
      ],
      ["next_cursor", Array.from(p.nextCursor)],
      ["cumulative_count", p.cumulativeCount],
      ["is_final", p.isFinal],
    ]),
  );
}

/** Decode one ENTITY_LIST_RESP (`0x01B7`) streamed frame. */
export function decodeEntityListResponse(bytes: Uint8Array): EntityListResponseFrame {
  const m = asMap(fromCbor(bytes));
  return {
    items: asArray(field(m, "items")).map((v) => ({
      entity: decodeEntityView(field(asMap(v), "entity")),
    })),
    nextCursor: Uint8Array.from(asArray(field(m, "next_cursor")).map(asU8)),
    cumulativeCount: asU32(field(m, "cumulative_count")),
    isFinal: asBool(field(m, "is_final")),
  };
}

// ---------------------------------------------------------------------------
// ENTITY_RESOLVE.
// ---------------------------------------------------------------------------

/** ENTITY_RESOLVE (`0x0136`): map a candidate name to an entity, optionally minting one on a miss. */
export interface EntityResolveRequest {
  candidateName: string;
  resolutionContext: string;
  /** `0` = no hint; otherwise an entity type id. */
  entityTypeHint: number;
  allowCreate: boolean;
  /** Effective identity this resolve runs as, on behalf of the connection
   * principal. `null` (the common case, CBOR-omitted) runs as the
   * connection's own key-bound identity. Resolution is scoped to the
   * effective `(namespace, space)`. */
  actAs?: ActAs | null;
}

/** Encode an ENTITY_RESOLVE (`0x0136`) request. */
export function encodeEntityResolve(p: EntityResolveRequest): Uint8Array {
  return toCbor(
    requestMapWithActAs(
      [
        ["candidate_name", p.candidateName],
        ["resolution_context", p.resolutionContext],
        ["entity_type_hint", p.entityTypeHint],
        ["allow_create", p.allowCreate],
      ],
      p.actAs,
    ),
  );
}

/** Decode an ENTITY_RESOLVE (`0x0136`) request payload. */
export function decodeEntityResolve(bytes: Uint8Array): EntityResolveRequest {
  const m = asMap(fromCbor(bytes));
  return {
    candidateName: asStr(field(m, "candidate_name")),
    resolutionContext: asStr(field(m, "resolution_context")),
    entityTypeHint: asU32(field(m, "entity_type_hint")),
    allowCreate: asBool(field(m, "allow_create")),
    actAs: decodeOptActAs(m),
  };
}

/** ENTITY_RESOLVE_RESP (`0x01B6`): the resolved (or created) entity id and the resolution outcome. */
export interface EntityResolveResponse {
  outcome: ResolutionOutcomeWire;
  /** Which tier resolved (1..=5; 0 if unresolved). */
  tier: number;
  confidence: number;
  /** All-zero (16 bytes) for Ambiguous / NotFound. */
  resolvedEntity: WireUuid;
  /** Populated when `outcome === Ambiguous`; ranked by score. */
  candidateIds: WireUuid[];
  /** All-zero (16 bytes) unless an ambiguity audit was written. */
  auditId: WireUuid;
}

/** Encode an ENTITY_RESOLVE_RESP (`0x01B6`) payload. */
export function encodeEntityResolveResponse(p: EntityResolveResponse): Uint8Array {
  return toCbor(
    new Map<string, unknown>([
      ["outcome", p.outcome],
      ["tier", p.tier],
      ["confidence", f32(p.confidence)],
      ["resolved_entity", p.resolvedEntity],
      ["candidate_ids", p.candidateIds],
      ["audit_id", p.auditId],
    ]),
  );
}

/** Decode an ENTITY_RESOLVE_RESP (`0x01B6`) payload. */
export function decodeEntityResolveResponse(bytes: Uint8Array): EntityResolveResponse {
  const m = asMap(fromCbor(bytes));
  return {
    outcome: asWireEnum(field(m, "outcome"), ResolutionOutcomeWire) as ResolutionOutcomeWire,
    tier: asU8(field(m, "tier")),
    confidence: asFloat(field(m, "confidence")),
    resolvedEntity: asUuidBytes(field(m, "resolved_entity")),
    candidateIds: asArray(field(m, "candidate_ids")).map(asUuidBytes),
    auditId: asUuidBytes(field(m, "audit_id")),
  };
}

// ---------------------------------------------------------------------------
// STATEMENT_GET / STATEMENT_LIST.
// ---------------------------------------------------------------------------

/** A full statement row as returned by reads: kind, subject/predicate/object, evidence, confidence, bi-temporal window, and chain/tombstone state. */
export interface StatementView {
  statementId: WireUuid;
  kind: StatementKindWire;
  subject: WireUuid;
  subjectPendingAuditId: WireUuid;
  predicate: string;
  object: StatementObjectWire;
  /** The entity subject's name and kind, read in the snapshot that read the
   * claim. For a literal subject (`flags & 4`) the name carries the subject's
   * literal words and the kind is absent; empty for a pending or memory
   * subject. */
  subjectCaption: EntityCaptionWire;
  /** The entity object's name and kind, read in the snapshot that read the
   * claim; empty for an object that is not an entity. */
  objectCaption: EntityCaptionWire;
  /** Whether the claim affirms its object (`positive`) or denies it
   * (`negative`): a denied value is one the subject does not hold. */
  polarity: AssertionPolarity;
  confidence: number;
  evidence: EvidenceRefWire;
  extractorId: number;
  extractedAtUnixNanos: bigint;
  schemaVersion: number;
  validFromUnixNanos: bigint | null;
  validToUnixNanos: bigint | null;
  eventAtUnixNanos: bigint | null;
  assertionTimes?: CitedAssertionTime[];
  /** When an event happened as its source states it (`"T10:05"`,
   * `"T10:05/T10:19"`, `"2026-12-21"`), whether or not it names an instant;
   * absent for a claim that is no event or states no time. */
  eventTime?: string | null;
  version: number;
  supersededBy: WireUuid;
  supersedes: WireUuid;
  chainRoot: WireUuid;
  tombstoned: boolean;
  tombstonedAtUnixNanos: bigint;
  tombstoneReason: number;
  /** The subject's kind: `1` pending, `2` memory, `4` literal (its words ride
   * {@link subjectCaption}'s name), none set for an entity. */
  flags: number;
  isStateful: boolean;
  /**
   * The claim's stored state.
   *
   * `Contested` is the marker that makes a disagreement addressable: no claim
   * in the cell is current, every contesting claim carries it, and
   * `STATEMENT_RESOLVE_CONFLICT` names the survivor by the `statementId` of one
   * of them. A caller must not read `Unspecified` — what a peer that carries no
   * state decodes to — as `Current`.
   *
   * Distinct from {@link flags}, which discriminates the subject's kind and
   * carries no currency.
   */
  state: ClaimStateWire;
}

function encodeStatementView(s: StatementView): Map<string, unknown> {
  return new Map<string, unknown>([
    ["statement_id", s.statementId],
    ["kind", encodeStatementKind(s.kind)],
    ["subject", s.subject],
    ["subject_pending_audit_id", s.subjectPendingAuditId],
    ["predicate", s.predicate],
    ["object", encodeStatementObject(s.object)],
    ["subject_caption", encodeEntityCaption(s.subjectCaption)],
    ["object_caption", encodeEntityCaption(s.objectCaption)],
    ["polarity", s.polarity],
    ["confidence", f32(s.confidence)],
    ["evidence", encodeEvidence(s.evidence)],
    ["extractor_id", s.extractorId],
    ["extracted_at_unix_nanos", s.extractedAtUnixNanos],
    ["schema_version", s.schemaVersion],
    ["valid_from_unix_nanos", s.validFromUnixNanos],
    ["valid_to_unix_nanos", s.validToUnixNanos],
    ["event_at_unix_nanos", s.eventAtUnixNanos],
    ...encodeCitedAssertionTimes(s.assertionTimes),
    ...optionalField("event_time", s.eventTime, (time) => time),
    ["version", s.version],
    ["superseded_by", s.supersededBy],
    ["supersedes", s.supersedes],
    ["chain_root", s.chainRoot],
    ["tombstoned", s.tombstoned],
    ["tombstoned_at_unix_nanos", s.tombstonedAtUnixNanos],
    ["tombstone_reason", s.tombstoneReason],
    ["flags", s.flags],
    ["is_stateful", s.isStateful],
    ["state", s.state],
  ]);
}

function decodeStatementView(value: unknown): StatementView {
  const m = asMap(value);
  return {
    statementId: asUuidBytes(field(m, "statement_id")),
    kind: decodeStatementKind(field(m, "kind")),
    subject: asUuidBytes(field(m, "subject")),
    subjectPendingAuditId: asUuidBytes(field(m, "subject_pending_audit_id")),
    predicate: asStr(field(m, "predicate")),
    object: decodeStatementObject(field(m, "object")),
    subjectCaption: decodeEntityCaption(field(m, "subject_caption")),
    objectCaption: decodeEntityCaption(field(m, "object_caption")),
    polarity: asTextEnum(field(m, "polarity"), assertionPolarities),
    confidence: asFloat(field(m, "confidence")),
    evidence: decodeEvidence(field(m, "evidence")),
    extractorId: asU32(field(m, "extractor_id")),
    extractedAtUnixNanos: asU64(field(m, "extracted_at_unix_nanos")),
    schemaVersion: asU32(field(m, "schema_version")),
    validFromUnixNanos: asOpt(m.get("valid_from_unix_nanos"), asU64),
    validToUnixNanos: asOpt(m.get("valid_to_unix_nanos"), asU64),
    eventAtUnixNanos: asOpt(m.get("event_at_unix_nanos"), asU64),
    assertionTimes: decodeCitedAssertionTimes(m),
    ...(m.has("event_time") ? { eventTime: asOpt(m.get("event_time"), asStr) } : {}),
    version: asU32(field(m, "version")),
    supersededBy: asUuidBytes(field(m, "superseded_by")),
    supersedes: asUuidBytes(field(m, "supersedes")),
    chainRoot: asUuidBytes(field(m, "chain_root")),
    tombstoned: asBool(field(m, "tombstoned")),
    tombstonedAtUnixNanos: asU64(field(m, "tombstoned_at_unix_nanos")),
    tombstoneReason: asU8(field(m, "tombstone_reason")),
    flags: asU32(field(m, "flags")),
    isStateful: asBool(field(m, "is_stateful")),
    state: m.has("state")
      ? (asWireEnum(field(m, "state"), ClaimStateWire) as ClaimStateWire)
      : ClaimStateWire.Unspecified,
  };
}

/** STATEMENT_GET (`0x0141`): fetch one statement by id, optionally following supersession to the chain head. */
export interface StatementGetRequest {
  statementId: WireUuid;
  followSupersession: boolean;
  /** Effective identity this get runs as, on behalf of the connection
   * principal. `null` (the common case, CBOR-omitted) runs as the connection's
   * own key-bound identity. */
  actAs?: ActAs | null;
}

/** Encode a STATEMENT_GET (`0x0141`) request. */
export function encodeStatementGet(p: StatementGetRequest): Uint8Array {
  return toCbor(
    requestMapWithActAs(
      [
        ["statement_id", p.statementId],
        ["follow_supersession", p.followSupersession],
      ],
      p.actAs,
    ),
  );
}

/** Decode a STATEMENT_GET (`0x0141`) request payload. */
export function decodeStatementGet(bytes: Uint8Array): StatementGetRequest {
  const m = asMap(fromCbor(bytes));
  return {
    statementId: asUuidBytes(field(m, "statement_id")),
    followSupersession: asBool(field(m, "follow_supersession")),
    actAs: decodeOptActAs(m),
  };
}

/** STATEMENT_GET_RESP (`0x01C1`): the statement view and whether it was reached via supersession. */
export interface StatementGetResponse {
  statement: StatementView;
  returnedViaSupersession: boolean;
}

/** Encode a STATEMENT_GET_RESP (`0x01C1`) payload. */
export function encodeStatementGetResponse(p: StatementGetResponse): Uint8Array {
  return toCbor(
    new Map<string, unknown>([
      ["statement", encodeStatementView(p.statement)],
      ["returned_via_supersession", p.returnedViaSupersession],
    ]),
  );
}

/** Decode a STATEMENT_GET_RESP (`0x01C1`) payload. */
export function decodeStatementGetResponse(bytes: Uint8Array): StatementGetResponse {
  const m = asMap(fromCbor(bytes));
  return {
    statement: decodeStatementView(field(m, "statement")),
    returnedViaSupersession: asBool(field(m, "returned_via_supersession")),
  };
}

/** STATEMENT_LIST (`0x0146`): page through statements by subject/predicate
 * filters with a cursor. `kind = 0`, `minConfidence = 0`, and zero time
 * bounds mean no filter or bound where applicable. `limit = 0` is rejected
 * rather than treated as unlimited. */
export interface StatementListRequest {
  subject: WireUuid;
  predicate: string;
  /** `0` = no kind filter; `1`=Fact / `2`=Preference / `3`=Event. */
  kind: number;
  /** Minimum confidence; `0` = no lower bound. */
  minConfidence: number;
  /** `0` = no lower bound. */
  timeRangeStartUnixNanos: bigint;
  /** `0` = no upper bound. */
  timeRangeEndUnixNanos: bigint;
  onlyCurrent: boolean;
  includeTombstoned: boolean;
  /** `0` is rejected rather than treated as unlimited. */
  limit: number;
  cursor: Uint8Array;
  /** Effective identity this list runs as, on behalf of the connection
   * principal. `null` (the common case, CBOR-omitted) runs as the connection's
   * own key-bound identity. */
  actAs?: ActAs | null;
}

/** Encode a STATEMENT_LIST (`0x0146`) request. */
export function encodeStatementList(p: StatementListRequest): Uint8Array {
  return toCbor(
    requestMapWithActAs(
      [
        ["subject", p.subject],
        ["predicate", p.predicate],
        ["kind", p.kind],
        ["min_confidence", f32(p.minConfidence)],
        ["time_range_start_unix_nanos", p.timeRangeStartUnixNanos],
        ["time_range_end_unix_nanos", p.timeRangeEndUnixNanos],
        ["only_current", p.onlyCurrent],
        ["include_tombstoned", p.includeTombstoned],
        ["limit", p.limit],
        ["cursor", Array.from(p.cursor)],
      ],
      p.actAs,
    ),
  );
}

/** Decode a STATEMENT_LIST (`0x0146`) request payload. */
export function decodeStatementList(bytes: Uint8Array): StatementListRequest {
  const m = asMap(fromCbor(bytes));
  return {
    subject: asUuidBytes(field(m, "subject")),
    predicate: asStr(field(m, "predicate")),
    kind: asU8(field(m, "kind")),
    minConfidence: asFloat(field(m, "min_confidence")),
    timeRangeStartUnixNanos: asU64(field(m, "time_range_start_unix_nanos")),
    timeRangeEndUnixNanos: asU64(field(m, "time_range_end_unix_nanos")),
    onlyCurrent: asBool(field(m, "only_current")),
    includeTombstoned: asBool(field(m, "include_tombstoned")),
    limit: asU32(field(m, "limit")),
    cursor: Uint8Array.from(asArray(field(m, "cursor")).map(asU8)),
    actAs: decodeOptActAs(m),
  };
}

/** STATEMENT_LIST_RESP (`0x01C6`), one streamed frame: a page of statements plus the next cursor and running count. */
export interface StatementListResponseFrame {
  items: StatementView[];
  nextCursor: Uint8Array;
  cumulativeCount: number;
  isFinal: boolean;
}

/** Encode one STATEMENT_LIST_RESP (`0x01C6`) streamed frame. */
export function encodeStatementListResponse(p: StatementListResponseFrame): Uint8Array {
  return toCbor(
    new Map<string, unknown>([
      ["items", p.items.map(encodeStatementView)],
      ["next_cursor", Array.from(p.nextCursor)],
      ["cumulative_count", p.cumulativeCount],
      ["is_final", p.isFinal],
    ]),
  );
}

/** Decode one STATEMENT_LIST_RESP (`0x01C6`) streamed frame. */
export function decodeStatementListResponse(bytes: Uint8Array): StatementListResponseFrame {
  const m = asMap(fromCbor(bytes));
  return {
    items: asArray(field(m, "items")).map(decodeStatementView),
    nextCursor: Uint8Array.from(asArray(field(m, "next_cursor")).map(asU8)),
    cumulativeCount: asU32(field(m, "cumulative_count")),
    isFinal: asBool(field(m, "is_final")),
  };
}

// ---------------------------------------------------------------------------
// RELATION_LIST_FROM / RELATION_LIST_TO.
// ---------------------------------------------------------------------------

export interface OpenRelationLabel {
  text: string;
  definition: string;
  /** The part the target entity plays in the assertion that projects the
   * edge; absent on an authored edge, whose target is the surface's object. */
  role?: RelationRole;
  /** The source endpoint’s role when the edge projects an assertion. */
  sourceRole?: RelationRole;
  /** The canonical predicate id the edge states; two projected edges between
   * the same endpoints stating the same predicate in the same role are one
   * relation. Absent on an authored edge. */
  predicate?: number;
}

/** The participant slot an edge's target fills and, when one names it, the
 * role's name. A `qualifier` role always carries its name. */
export interface RelationRole {
  slot: GenericRelationSlot;
  name?: string;
}

const genericRelationSlots = [
  "object",
  "recipient",
  "participant",
  "destination",
  "location",
  "origin",
  "qualifier",
  "subject",
  "content",
  "about",
  "time",
  "reason",
  "manner",
  "condition",
  "quantity",
] as const;
export type GenericRelationSlot = (typeof genericRelationSlots)[number];

/** Upper bound on the sources one relation read lists; `evidence.count` still
 * counts every memory behind the relation. */
export const MAX_RELATION_EVIDENCE_SOURCES = 32;

/** One memory, and the assertion of it when one projected the relation. */
export interface RelationSource {
  /** The packed `u128` memory id, as every other memory id. */
  memoryId: bigint;
  assertionId?: AssertionId | null;
}

/** The memories and assertions behind a relation. */
export interface RelationEvidence {
  /** Every distinct memory evidencing the relation. */
  count: number;
  /** The first {@link MAX_RELATION_EVIDENCE_SOURCES} sources in evidence
   * order: each assertion that projected the relation, or the memory alone
   * when no assertion did. */
  sources: RelationSource[];
  assertionTimes?: CitedAssertionTime[];
}

/** What every relation read names a relation by: list rows, RELATION_GET,
 * traversal steps and graph exports carry the same identity, direction rule
 * and evidence. */
export interface RelationIdentity {
  relationId: WireUuid;
  /** Canonical relation type, qualified by its schema namespace. */
  relationType: string;
  /** The predicate surface, sense, target role and canonical predicate of a
   * `brain:related_to` edge. */
  openLabel?: OpenRelationLabel | null;
  /** Whether the relation reads the same from either endpoint. A symmetric
   * relation is listed from both endpoints and traversed in either direction;
   * a directed one only from `from` to `to`. */
  symmetric: boolean;
  evidence: RelationEvidence;
}

function asRelationUuid(value: unknown): WireUuid {
  const bytes = asBytes(value);
  if (bytes.length !== 16) throw new CborError("expected a 16-byte identifier");
  return bytes;
}

function encodeOpenRelationLabel(label: OpenRelationLabel): Map<string, unknown> {
  return new Map<string, unknown>([
    ["text", label.text],
    ["definition", label.definition],
    ...optionalField("role", label.role, encodeRelationRole),
    ...optionalField("source_role", label.sourceRole, encodeRelationRole),
    ...optionalField("predicate", label.predicate, Number),
  ]);
}

function encodeRelationIdentity(id: RelationIdentity): Map<string, unknown> {
  return new Map<string, unknown>([
    ["relation_id", id.relationId],
    ["relation_type", id.relationType],
    ...optionalField("open_label", id.openLabel, encodeOpenRelationLabel),
    ["symmetric", id.symmetric],
    [
      "evidence",
      new Map<string, unknown>([
        ["count", id.evidence.count],
        [
          "sources",
          id.evidence.sources.map(
            (source) =>
              new Map<string, unknown>([
                ["memory_id", source.memoryId],
                ...optionalField("assertion_id", source.assertionId, encodeAssertionId),
              ]),
          ),
        ],
        ...encodeCitedAssertionTimes(id.evidence.assertionTimes),
      ]),
    ],
  ]);
}

function decodeRelationRole(value: unknown): RelationRole {
  const m = closedMap(value, ["slot", "name"]);
  const slot = asTextEnum(field(m, "slot"), genericRelationSlots);
  const name = m.has("name") ? asStr(m.get("name")) : null;
  if (slot === "qualifier" && name === null) throw new CborError("a qualifier role must be named");
  return name === null ? { slot } : { slot, name };
}

function decodeOpenRelationLabel(value: unknown): OpenRelationLabel {
  const m = closedMap(value, ["text", "definition", "role", "source_role", "predicate"]);
  const sourceRole = asOpt(m.get("source_role"), decodeRelationRole);
  return {
    text: asStr(field(m, "text")),
    definition: asStr(field(m, "definition")),
    ...(m.has("role") ? { role: decodeRelationRole(m.get("role")) } : {}),
    ...(sourceRole === null ? {} : { sourceRole }),
    ...(m.has("predicate") ? { predicate: asU32(m.get("predicate")) } : {}),
  };
}

function decodeRelationSource(value: unknown): RelationSource {
  const m = closedMap(value, ["memory_id", "assertion_id"]);
  return {
    memoryId: asU128(field(m, "memory_id")),
    ...(m.has("assertion_id") ? { assertionId: decodeAssertionId(m.get("assertion_id")) } : {}),
  };
}

function decodeRelationEvidence(value: unknown): RelationEvidence {
  const m = closedMap(value, ["count", "sources", "assertion_times"]);
  return {
    count: asU32(field(m, "count")),
    sources: asArray(field(m, "sources")).map(decodeRelationSource),
    assertionTimes: decodeCitedAssertionTimes(m),
  };
}

function decodeRelationIdentity(value: unknown): RelationIdentity {
  const m = closedMap(value, [
    "relation_id",
    "relation_type",
    "open_label",
    "symmetric",
    "evidence",
  ]);
  const openLabel = m.has("open_label") ? decodeOpenRelationLabel(m.get("open_label")) : null;
  return {
    relationId: asRelationUuid(field(m, "relation_id")),
    relationType: asStr(field(m, "relation_type")),
    ...(openLabel === null ? {} : { openLabel }),
    symmetric: asBool(field(m, "symmetric")),
    evidence: decodeRelationEvidence(field(m, "evidence")),
  };
}

function decodeAssertionRelationQualification(m: Map<string, unknown>) {
  return {
    polarity: asTextEnum(field(m, "polarity"), assertionPolarities),
    modality: asTextEnum(field(m, "modality"), assertionModalities),
    recurrence: asTextEnum(field(m, "recurrence"), recurrences),
  };
}

/** An entity edge: its identity, qualification, endpoints in the direction
 * the fact reads, validity and history. Optional supersession and validity
 * fields use zero sentinels. */
export interface RelationView {
  identity: RelationIdentity;
  chainRoot: WireUuid;
  polarity: AssertionPolarity;
  modality: AssertionModality;
  recurrence: Recurrence;
  fromEntity: WireUuid;
  toEntity: WireUuid;
  /** `fromEntity`'s name and kind, read in the snapshot that read the edge. */
  fromCaption: EntityCaptionWire;
  /** `toEntity`'s name and kind, read in the snapshot that read the edge. */
  toCaption: EntityCaptionWire;
  propertiesBlob: Uint8Array;
  extractorId: number;
  extractedAtUnixNanos: bigint;
  confidence: number;
  validFromUnixNanos: bigint;
  validToUnixNanos: bigint;
  version: number;
  supersededBy: WireUuid;
  supersedes: WireUuid;
  tombstoned: boolean;
  tombstonedAtUnixNanos: bigint;
}

function encodeRelationView(r: RelationView): Map<string, unknown> {
  return new Map<string, unknown>([
    ["identity", encodeRelationIdentity(r.identity)],
    ["chain_root", r.chainRoot],
    ["polarity", r.polarity],
    ["modality", r.modality],
    ["recurrence", r.recurrence],
    ["from_entity", r.fromEntity],
    ["to_entity", r.toEntity],
    ["from_caption", encodeEntityCaption(r.fromCaption)],
    ["to_caption", encodeEntityCaption(r.toCaption)],
    ["properties_blob", Array.from(r.propertiesBlob)],
    ["extractor_id", r.extractorId],
    ["extracted_at_unix_nanos", r.extractedAtUnixNanos],
    ["confidence", f32(r.confidence)],
    ["valid_from_unix_nanos", r.validFromUnixNanos],
    ["valid_to_unix_nanos", r.validToUnixNanos],
    ["version", r.version],
    ["superseded_by", r.supersededBy],
    ["supersedes", r.supersedes],
    ["tombstoned", r.tombstoned],
    ["tombstoned_at_unix_nanos", r.tombstonedAtUnixNanos],
  ]);
}

function decodeRelationView(value: unknown): RelationView {
  const m = closedMap(value, [
    "identity",
    "chain_root",
    "polarity",
    "modality",
    "recurrence",
    "from_entity",
    "to_entity",
    "from_caption",
    "to_caption",
    "properties_blob",
    "extractor_id",
    "extracted_at_unix_nanos",
    "confidence",
    "valid_from_unix_nanos",
    "valid_to_unix_nanos",
    "version",
    "superseded_by",
    "supersedes",
    "tombstoned",
    "tombstoned_at_unix_nanos",
  ]);
  return {
    identity: decodeRelationIdentity(field(m, "identity")),
    chainRoot: asRelationUuid(field(m, "chain_root")),
    ...decodeAssertionRelationQualification(m),
    fromEntity: asRelationUuid(field(m, "from_entity")),
    toEntity: asRelationUuid(field(m, "to_entity")),
    fromCaption: decodeEntityCaption(field(m, "from_caption")),
    toCaption: decodeEntityCaption(field(m, "to_caption")),
    propertiesBlob: Uint8Array.from(asArray(field(m, "properties_blob")).map(asU8)),
    extractorId: asU32(field(m, "extractor_id")),
    extractedAtUnixNanos: asU64(field(m, "extracted_at_unix_nanos")),
    confidence: asFloat(field(m, "confidence")),
    validFromUnixNanos: asU64(field(m, "valid_from_unix_nanos")),
    validToUnixNanos: asU64(field(m, "valid_to_unix_nanos")),
    version: asU32(field(m, "version")),
    supersededBy: asRelationUuid(field(m, "superseded_by")),
    supersedes: asRelationUuid(field(m, "supersedes")),
    tombstoned: asBool(field(m, "tombstoned")),
    tombstonedAtUnixNanos: asU64(field(m, "tombstoned_at_unix_nanos")),
  };
}

/** An entity endpoint's readable name and open kind, as the read that
 * returned the row naming the entity saw them.
 *
 * `name` is the entity's canonical name; `null` when no readable mention
 * names it or the entity row is gone. `kind` is its open kind (`person`,
 * `organization`, `place`, `thing` or a user detection label); `null` when
 * no labelled evidence created it. Both `null` for an endpoint that is not
 * an entity or is unknown. */
export interface EntityCaptionWire {
  name: string | null;
  kind: string | null;
}

function encodeEntityCaption(c: EntityCaptionWire): Map<string, unknown> {
  return new Map<string, unknown>([
    ["name", c.name],
    ["kind", c.kind],
  ]);
}

function decodeEntityCaption(value: unknown): EntityCaptionWire {
  const m = closedMap(value, ["name", "kind"]);
  return {
    name: asOpt(field(m, "name"), asStr),
    kind: asOpt(field(m, "kind"), asStr),
  };
}

/** The validity windows a relation or graph read admits: `"any"` admits every
 * window; `asOf` the windows that hold at `atUnixNanos`; `window` those
 * overlapping `[fromUnixNanos, toUnixNanos)` — at least one bound, and
 * `from < to` when both are present. A fact with no recorded validity holds
 * at every time and passes every filter. */
export type ValidityFilterWire =
  | "any"
  | { asOf: { atUnixNanos: bigint } }
  | { window: { fromUnixNanos?: bigint; toUnixNanos?: bigint } };

function encodeValidityFilter(v: ValidityFilterWire): unknown {
  if (v === "any") return "any";
  if ("asOf" in v) {
    return tagged("as_of", new Map<string, unknown>([["at_unix_nanos", v.asOf.atUnixNanos]]));
  }
  return tagged(
    "window",
    new Map<string, unknown>([
      ...optionalField("from_unix_nanos", v.window.fromUnixNanos, (n) => n),
      ...optionalField("to_unix_nanos", v.window.toUnixNanos, (n) => n),
    ]),
  );
}

function decodeValidityFilter(value: unknown): ValidityFilterWire {
  if (value === "any") return "any";
  const [tag, body] = asTagged(value);
  if (tag === "as_of") {
    const m = closedMap(body, ["at_unix_nanos"]);
    return { asOf: { atUnixNanos: asU64(field(m, "at_unix_nanos")) } };
  }
  if (tag === "window") {
    const m = closedMap(body, ["from_unix_nanos", "to_unix_nanos"]);
    return {
      window: {
        ...(m.has("from_unix_nanos") ? { fromUnixNanos: asU64(m.get("from_unix_nanos")) } : {}),
        ...(m.has("to_unix_nanos") ? { toUnixNanos: asU64(m.get("to_unix_nanos")) } : {}),
      },
    };
  }
  throw new CborError(`unknown validity filter: ${tag}`);
}

/** RELATION_LIST_FROM (`0x0154`): page through relations originating at an entity, with type/label/validity filters and a cursor. */
export interface RelationListFromRequest {
  fromEntity: WireUuid;
  relationTypeFilter: string;
  /** `""` = any open label; otherwise only edges whose open label has the
   * same canonical form. */
  labelFilter: string;
  /** Keep the edges whose validity window passes this filter. */
  validity: ValidityFilterWire;
  includeSuperseded: boolean;
  includeTombstoned: boolean;
  limit: number;
  cursor: Uint8Array;
  /** Effective identity this list runs as. `null` (CBOR-omitted) runs as the
   * connection's own key-bound identity. */
  actAs?: ActAs | null;
}

/** Encode a RELATION_LIST_FROM (`0x0154`) request. */
export function encodeRelationListFrom(p: RelationListFromRequest): Uint8Array {
  return toCbor(
    requestMapWithActAs(
      [
        ["from_entity", p.fromEntity],
        ["relation_type_filter", p.relationTypeFilter],
        ["label_filter", p.labelFilter],
        ["validity", encodeValidityFilter(p.validity)],
        ["include_superseded", p.includeSuperseded],
        ["include_tombstoned", p.includeTombstoned],
        ["limit", p.limit],
        ["cursor", Array.from(p.cursor)],
      ],
      p.actAs,
    ),
  );
}

/** Decode a RELATION_LIST_FROM (`0x0154`) request payload. */
export function decodeRelationListFrom(bytes: Uint8Array): RelationListFromRequest {
  const m = asMap(fromCbor(bytes));
  return {
    fromEntity: asUuidBytes(field(m, "from_entity")),
    relationTypeFilter: asStr(field(m, "relation_type_filter")),
    labelFilter: asStr(field(m, "label_filter")),
    validity: decodeValidityFilter(field(m, "validity")),
    includeSuperseded: asBool(field(m, "include_superseded")),
    includeTombstoned: asBool(field(m, "include_tombstoned")),
    limit: asU32(field(m, "limit")),
    cursor: Uint8Array.from(asArray(field(m, "cursor")).map(asU8)),
    actAs: decodeOptActAs(m),
  };
}

/** RELATION_LIST_FROM_RESP (`0x01D4`), one streamed frame: a page of outgoing relations plus the next cursor and running count. */
export interface RelationListFromResponseFrame {
  items: RelationView[];
  nextCursor: Uint8Array;
  cumulativeCount: number;
  isFinal: boolean;
}

/** Encode one RELATION_LIST_FROM_RESP (`0x01D4`) streamed frame. */
export function encodeRelationListFromResponse(p: RelationListFromResponseFrame): Uint8Array {
  return toCbor(
    new Map<string, unknown>([
      ["items", p.items.map(encodeRelationView)],
      ["next_cursor", Array.from(p.nextCursor)],
      ["cumulative_count", p.cumulativeCount],
      ["is_final", p.isFinal],
    ]),
  );
}

/** Decode one RELATION_LIST_FROM_RESP (`0x01D4`) streamed frame. */
export function decodeRelationListFromResponse(bytes: Uint8Array): RelationListFromResponseFrame {
  const m = asMap(fromCbor(bytes));
  return {
    items: asArray(field(m, "items")).map(decodeRelationView),
    nextCursor: Uint8Array.from(asArray(field(m, "next_cursor")).map(asU8)),
    cumulativeCount: asU32(field(m, "cumulative_count")),
    isFinal: asBool(field(m, "is_final")),
  };
}

/** RELATION_LIST_TO (`0x0155`): page through relations pointing at an entity, with type/label/validity filters and a cursor. */
export interface RelationListToRequest {
  toEntity: WireUuid;
  relationTypeFilter: string;
  /** `""` = any open label; otherwise only edges whose open label has the
   * same canonical form. */
  labelFilter: string;
  /** Keep the edges whose validity window passes this filter. */
  validity: ValidityFilterWire;
  includeSuperseded: boolean;
  includeTombstoned: boolean;
  limit: number;
  cursor: Uint8Array;
  /** Effective identity this list runs as. `null` (CBOR-omitted) runs as the
   * connection's own key-bound identity. */
  actAs?: ActAs | null;
}

/** Encode a RELATION_LIST_TO (`0x0155`) request. */
export function encodeRelationListTo(p: RelationListToRequest): Uint8Array {
  return toCbor(
    requestMapWithActAs(
      [
        ["to_entity", p.toEntity],
        ["relation_type_filter", p.relationTypeFilter],
        ["label_filter", p.labelFilter],
        ["validity", encodeValidityFilter(p.validity)],
        ["include_superseded", p.includeSuperseded],
        ["include_tombstoned", p.includeTombstoned],
        ["limit", p.limit],
        ["cursor", Array.from(p.cursor)],
      ],
      p.actAs,
    ),
  );
}

/** Decode a RELATION_LIST_TO (`0x0155`) request payload. */
export function decodeRelationListTo(bytes: Uint8Array): RelationListToRequest {
  const m = asMap(fromCbor(bytes));
  return {
    toEntity: asUuidBytes(field(m, "to_entity")),
    relationTypeFilter: asStr(field(m, "relation_type_filter")),
    labelFilter: asStr(field(m, "label_filter")),
    validity: decodeValidityFilter(field(m, "validity")),
    includeSuperseded: asBool(field(m, "include_superseded")),
    includeTombstoned: asBool(field(m, "include_tombstoned")),
    limit: asU32(field(m, "limit")),
    cursor: Uint8Array.from(asArray(field(m, "cursor")).map(asU8)),
    actAs: decodeOptActAs(m),
  };
}

/** RELATION_LIST_TO_RESP (`0x01D5`), one streamed frame: a page of incoming relations plus the next cursor and running count. */
export interface RelationListToResponseFrame {
  items: RelationView[];
  nextCursor: Uint8Array;
  cumulativeCount: number;
  isFinal: boolean;
}

/** Encode one RELATION_LIST_TO_RESP (`0x01D5`) streamed frame. */
export function encodeRelationListToResponse(p: RelationListToResponseFrame): Uint8Array {
  return toCbor(
    new Map<string, unknown>([
      ["items", p.items.map(encodeRelationView)],
      ["next_cursor", Array.from(p.nextCursor)],
      ["cumulative_count", p.cumulativeCount],
      ["is_final", p.isFinal],
    ]),
  );
}

/** Decode one RELATION_LIST_TO_RESP (`0x01D5`) streamed frame. */
export function decodeRelationListToResponse(bytes: Uint8Array): RelationListToResponseFrame {
  const m = asMap(fromCbor(bytes));
  return {
    items: asArray(field(m, "items")).map(decodeRelationView),
    nextCursor: Uint8Array.from(asArray(field(m, "next_cursor")).map(asU8)),
    cumulativeCount: asU32(field(m, "cumulative_count")),
    isFinal: asBool(field(m, "is_final")),
  };
}

// ---------------------------------------------------------------------------
// Relation lifecycle + traversal — fetch one (get), revise (supersede), retire
// (tombstone), or walk the graph from an entity (traverse).
// ---------------------------------------------------------------------------

/** RELATION_GET (`0x0151`) request. `followSupersession` returns the current
 * head of a superseded relation's chain rather than the retired id asked for. */
export interface RelationGetRequest {
  relationId: WireUuid;
  followSupersession: boolean;
  /** Effective identity this get runs as. `null` (CBOR-omitted) runs as the
   * connection's own key-bound identity. */
  actAs?: ActAs | null;
}

/** Encode a RELATION_GET (`0x0151`) request. */
export function encodeRelationGet(p: RelationGetRequest): Uint8Array {
  return toCbor(
    requestMapWithActAs(
      [
        ["relation_id", p.relationId],
        ["follow_supersession", p.followSupersession],
      ],
      p.actAs,
    ),
  );
}

/** Decode a RELATION_GET (`0x0151`) request payload. */
export function decodeRelationGet(bytes: Uint8Array): RelationGetRequest {
  const m = asMap(fromCbor(bytes));
  return {
    relationId: asUuidBytes(field(m, "relation_id")),
    followSupersession: asBool(field(m, "follow_supersession")),
    actAs: decodeOptActAs(m),
  };
}

/** RELATION_GET_RESP (`0x01D1`). `returnedViaSupersession` flags that the view
 * is the chain head, not the exact id requested. */
export interface RelationGetResponse {
  relation: RelationView;
  returnedViaSupersession: boolean;
}

/** Encode a RELATION_GET_RESP (`0x01D1`) payload. */
export function encodeRelationGetResponse(p: RelationGetResponse): Uint8Array {
  return toCbor(
    new Map<string, unknown>([
      ["relation", encodeRelationView(p.relation)],
      ["returned_via_supersession", p.returnedViaSupersession],
    ]),
  );
}

/** Decode a RELATION_GET_RESP (`0x01D1`) payload. */
export function decodeRelationGetResponse(bytes: Uint8Array): RelationGetResponse {
  const m = asMap(fromCbor(bytes));
  return {
    relation: decodeRelationView(field(m, "relation")),
    returnedViaSupersession: asBool(field(m, "returned_via_supersession")),
  };
}

/** RELATION_SUPERSEDE (`0x0152`) request. Revise a relation, keeping the old
 * and the `newRelation` on one chain so history is preserved. */
export interface RelationSupersedeRequest {
  oldRelationId: WireUuid;
  newRelation: RelationCreateRequest;
  /** Effective identity this relation supersede runs as. `null` (CBOR-omitted)
   * runs as the connection's own key-bound identity. */
  actAs?: ActAs | null;
}

/** Encode a RELATION_SUPERSEDE (`0x0152`) request. */
export function encodeRelationSupersede(p: RelationSupersedeRequest): Uint8Array {
  return toCbor(
    requestMapWithActAs(
      [
        ["old_relation_id", p.oldRelationId],
        // Nest the relation map directly — no re-encode round-trip.
        ["new_relation", relationCreateMap(p.newRelation)],
      ],
      p.actAs,
    ),
  );
}

/** Decode a RELATION_SUPERSEDE (`0x0152`) request payload. */
export function decodeRelationSupersede(bytes: Uint8Array): RelationSupersedeRequest {
  const m = asMap(fromCbor(bytes));
  return {
    oldRelationId: asUuidBytes(field(m, "old_relation_id")),
    newRelation: relationCreateFromMap(asMap(field(m, "new_relation"))),
    actAs: decodeOptActAs(m),
  };
}

/** RELATION_SUPERSEDE_RESP (`0x01D2`). The new relation's id and monotonic
 * chain version. */
export interface RelationSupersedeResponse {
  newRelationId: WireUuid;
  version: number;
}

/** Encode a RELATION_SUPERSEDE_RESP (`0x01D2`) payload. */
export function encodeRelationSupersedeResponse(p: RelationSupersedeResponse): Uint8Array {
  return toCbor(
    new Map<string, unknown>([
      ["new_relation_id", p.newRelationId],
      ["version", p.version],
    ]),
  );
}

/** Decode a RELATION_SUPERSEDE_RESP (`0x01D2`) payload. */
export function decodeRelationSupersedeResponse(bytes: Uint8Array): RelationSupersedeResponse {
  const m = asMap(fromCbor(bytes));
  return {
    newRelationId: asUuidBytes(field(m, "new_relation_id")),
    version: asU32(field(m, "version")),
  };
}

/** RELATION_TOMBSTONE (`0x0153`) request. Soft-retire a relation with an audit
 * `reason`; the row survives but drops out of traversal.
 *
 * `reason` is the same closed audit set `STATEMENT_TOMBSTONE` takes —
 * `1=SourceMemoryForgotten / 2=UserRequest / 3=SchemaInvalidation /
 * 4=ExtractorRetraction` — and `reasonMessage` is the free-text note. */
export interface RelationTombstoneRequest {
  relationId: WireUuid;
  reason: number;
  reasonMessage: string;
  /** Effective identity this relation tombstone runs as. `null` (CBOR-omitted)
   * runs as the connection's own key-bound identity. */
  actAs?: ActAs | null;
}

/** Encode a RELATION_TOMBSTONE (`0x0153`) request. */
export function encodeRelationTombstone(p: RelationTombstoneRequest): Uint8Array {
  return toCbor(
    requestMapWithActAs(
      [
        ["relation_id", p.relationId],
        ["reason", p.reason],
        ["reason_message", p.reasonMessage],
      ],
      p.actAs,
    ),
  );
}

/** Decode a RELATION_TOMBSTONE (`0x0153`) request payload. */
export function decodeRelationTombstone(bytes: Uint8Array): RelationTombstoneRequest {
  const m = asMap(fromCbor(bytes));
  return {
    relationId: asUuidBytes(field(m, "relation_id")),
    reason: asU8(field(m, "reason")),
    reasonMessage: asStr(field(m, "reason_message")),
    actAs: decodeOptActAs(m),
  };
}

/** RELATION_TOMBSTONE_RESP (`0x01D3`). The record time the retirement landed. */
export interface RelationTombstoneResponse {
  tombstonedAtUnixNanos: bigint;
}

/** Encode a RELATION_TOMBSTONE_RESP (`0x01D3`) payload. */
export function encodeRelationTombstoneResponse(p: RelationTombstoneResponse): Uint8Array {
  return toCbor(new Map<string, unknown>([["tombstoned_at_unix_nanos", p.tombstonedAtUnixNanos]]));
}

/** Decode a RELATION_TOMBSTONE_RESP (`0x01D3`) payload. */
export function decodeRelationTombstoneResponse(bytes: Uint8Array): RelationTombstoneResponse {
  const m = asMap(fromCbor(bytes));
  return { tombstonedAtUnixNanos: asU64(field(m, "tombstoned_at_unix_nanos")) };
}

const stepDirections = ["forward", "reverse"] as const;
/** How a traversal step walked its edge: `forward` from the edge's stored
 * source to its target, `reverse` from its stored target back to its source. */
export type StepDirectionWire = (typeof stepDirections)[number];

/** One hop in a traversal path, in walk order: `from` is the entity the walk
 * left, `to` the entity it reached, `direction` how it walked the edge, and
 * `depth` the hop count from the start entity. */
export interface TraversalStepWire {
  identity: RelationIdentity;
  from: WireUuid;
  to: WireUuid;
  direction: StepDirectionWire;
  polarity: AssertionPolarity;
  modality: AssertionModality;
  recurrence: Recurrence;
  depth: number;
}

/** Encode one {@link TraversalStepWire} into its CBOR map. */
function encodeTraversalStep(s: TraversalStepWire): Map<string, unknown> {
  return new Map<string, unknown>([
    ["identity", encodeRelationIdentity(s.identity)],
    ["from", s.from],
    ["to", s.to],
    ["direction", s.direction],
    ["polarity", s.polarity],
    ["modality", s.modality],
    ["recurrence", s.recurrence],
    ["depth", s.depth],
  ]);
}

/** Decode one {@link TraversalStepWire} from a CBOR map. */
function decodeTraversalStep(value: unknown): TraversalStepWire {
  const m = closedMap(value, [
    "identity",
    "from",
    "to",
    "direction",
    "polarity",
    "modality",
    "recurrence",
    "depth",
  ]);
  return {
    identity: decodeRelationIdentity(field(m, "identity")),
    from: asRelationUuid(field(m, "from")),
    to: asRelationUuid(field(m, "to")),
    direction: asTextEnum(field(m, "direction"), stepDirections),
    ...decodeAssertionRelationQualification(m),
    depth: asU32(field(m, "depth")),
  };
}

/** One path the traversal found, as an ordered list of steps. */
export interface TraversalPathWire {
  steps: TraversalStepWire[];
}

/** Encode one {@link TraversalPathWire} into its CBOR map. */
function encodeTraversalPath(p: TraversalPathWire): Map<string, unknown> {
  return new Map<string, unknown>([["steps", p.steps.map(encodeTraversalStep)]]);
}

/** Decode one {@link TraversalPathWire} from a CBOR map. */
function decodeTraversalPath(value: unknown): TraversalPathWire {
  const m = asMap(value);
  return { steps: asArray(field(m, "steps")).map(decodeTraversalStep) };
}

/** RELATION_TRAVERSE (`0x0156`) request. Multi-hop walk of the relation graph
 * from `startEntity`; `direction` is outgoing/incoming/both, `maxDepth` in
 * `1..=5`, `maxNodes` in `1..=1000` caps the entities reached besides the
 * start; `relationTypes` and `labels` are each empty for any, and `validity`
 * admits only edges whose validity window passes it. */
export interface RelationTraverseRequest {
  startEntity: WireUuid;
  relationTypes: string[];
  labels: string[];
  direction: number;
  maxDepth: number;
  maxNodes: number;
  validity: ValidityFilterWire;
  includeSuperseded: boolean;
  /** Follow every relation whatever its polarity and modality. Without it the
   * walk follows affirmed actual or habitual relations, and affirmed planned
   * or scheduled ones whose stated start has come by the `asOf` instant, else
   * by the time of the read. */
  includeQualified: boolean;
  /** Effective identity this traversal runs as, on behalf of the connection
   * principal. `null` (the common case, CBOR-omitted) runs as the connection's
   * own key-bound identity. The walk is scoped to the effective
   * `(namespace, space)`. */
  actAs?: ActAs | null;
}

/** Encode a RELATION_TRAVERSE (`0x0156`) request. */
export function encodeRelationTraverse(p: RelationTraverseRequest): Uint8Array {
  return toCbor(
    requestMapWithActAs(
      [
        ["start_entity", p.startEntity],
        ["relation_types", p.relationTypes],
        ["labels", p.labels],
        ["direction", p.direction],
        ["max_depth", p.maxDepth],
        ["max_nodes", p.maxNodes],
        ["validity", encodeValidityFilter(p.validity)],
        ["include_superseded", p.includeSuperseded],
        ["include_qualified", p.includeQualified],
      ],
      p.actAs,
    ),
  );
}

/** Decode a RELATION_TRAVERSE (`0x0156`) request payload. */
export function decodeRelationTraverse(bytes: Uint8Array): RelationTraverseRequest {
  const m = asMap(fromCbor(bytes));
  return {
    startEntity: asUuidBytes(field(m, "start_entity")),
    relationTypes: asArray(field(m, "relation_types")).map(asStr),
    labels: asArray(field(m, "labels")).map(asStr),
    direction: asU8(field(m, "direction")),
    maxDepth: asU32(field(m, "max_depth")),
    maxNodes: asU32(field(m, "max_nodes")),
    validity: decodeValidityFilter(field(m, "validity")),
    includeSuperseded: asBool(field(m, "include_superseded")),
    includeQualified: asBool(field(m, "include_qualified")),
    actAs: decodeOptActAs(m),
  };
}

/** One entity a traversal reached, or its start. */
export interface TraversalNodeWire {
  entityId: WireUuid;
  /** The entity's readable name; `null` when no readable mention names it. */
  name: string | null;
  /** The entity's open kind; `null` when no labelled evidence created it. */
  kind: string | null;
}

function encodeTraversalNode(n: TraversalNodeWire): Map<string, unknown> {
  return new Map<string, unknown>([
    ["entity_id", n.entityId],
    ["name", n.name],
    ["kind", n.kind],
  ]);
}

function decodeTraversalNode(value: unknown): TraversalNodeWire {
  const m = closedMap(value, ["entity_id", "name", "kind"]);
  return {
    entityId: asRelationUuid(field(m, "entity_id")),
    name: asOpt(field(m, "name"), asStr),
    kind: asOpt(field(m, "kind"), asStr),
  };
}

/** RELATION_TRAVERSE_RESP (`0x01D6`). The walk is breadth-first and reaches
 * each entity once; `nodes` holds the start and every entity a returned path
 * touches. `truncated` is true when `maxNodes` or an expansion's row cap cut
 * the walk; `totalPaths` equals `paths.length` and is a lower bound when
 * truncated. */
export interface RelationTraverseResponseFrame {
  paths: TraversalPathWire[];
  nodes: TraversalNodeWire[];
  totalPaths: number;
  truncated: boolean;
  isFinal: boolean;
}

/** Encode one RELATION_TRAVERSE_RESP (`0x01D6`) streamed frame. */
export function encodeRelationTraverseResponse(p: RelationTraverseResponseFrame): Uint8Array {
  return toCbor(
    new Map<string, unknown>([
      ["paths", p.paths.map(encodeTraversalPath)],
      ["nodes", p.nodes.map(encodeTraversalNode)],
      ["total_paths", p.totalPaths],
      ["truncated", p.truncated],
      ["is_final", p.isFinal],
    ]),
  );
}

/** Decode one RELATION_TRAVERSE_RESP (`0x01D6`) streamed frame. */
export function decodeRelationTraverseResponse(bytes: Uint8Array): RelationTraverseResponseFrame {
  const m = asMap(fromCbor(bytes));
  return {
    paths: asArray(field(m, "paths")).map(decodeTraversalPath),
    nodes: asArray(field(m, "nodes")).map(decodeTraversalNode),
    totalPaths: asU32(field(m, "total_paths")),
    truncated: asBool(field(m, "truncated")),
    isFinal: asBool(field(m, "is_final")),
  };
}

// ---------------------------------------------------------------------------
// Query introspection — the plan (explain) and execution trace debug surface.
// ---------------------------------------------------------------------------

/** QUERY_EXPLAIN (`0x0161`) request. Ask for the plan of a `query` without
 * running it. */
export interface QueryExplainRequest {
  query: QueryRequest;
  /** Effective identity this explain runs as. `null` (CBOR-omitted)
   * runs as the connection's own key-bound identity. */
  actAs?: ActAs | null;
}

/** Encode a QUERY_EXPLAIN (`0x0161`) request. */
export function encodeQueryExplain(p: QueryExplainRequest): Uint8Array {
  return toCbor(requestMapWithActAs([["query", queryMap(p.query)]], p.actAs));
}

/** Decode a QUERY_EXPLAIN (`0x0161`) request payload. */
export function decodeQueryExplain(bytes: Uint8Array): QueryExplainRequest {
  const m = asMap(fromCbor(bytes));
  return { query: queryFromMap(asMap(field(m, "query"))) };
}

/** QUERY_EXPLAIN_RESP (`0x01E1`). The human-readable plan plus an estimated
 * cost in milliseconds. */
export interface QueryExplainResponse {
  planText: string;
  estimatedCostMs: number;
}

/** Encode a QUERY_EXPLAIN_RESP (`0x01E1`) payload. */
export function encodeQueryExplainResponse(p: QueryExplainResponse): Uint8Array {
  return toCbor(
    new Map<string, unknown>([
      ["plan_text", p.planText],
      ["estimated_cost_ms", f32(p.estimatedCostMs)],
    ]),
  );
}

/** Decode a QUERY_EXPLAIN_RESP (`0x01E1`) payload. */
export function decodeQueryExplainResponse(bytes: Uint8Array): QueryExplainResponse {
  const m = asMap(fromCbor(bytes));
  return {
    planText: asStr(field(m, "plan_text")),
    estimatedCostMs: asFloat(field(m, "estimated_cost_ms")),
  };
}

/** QUERY_TRACE (`0x0162`) request. Run a `query` and return its per-stage
 * execution trace. */
export interface QueryTraceRequest {
  query: QueryRequest;
  /** Effective identity this trace runs as. `null` (CBOR-omitted)
   * runs as the connection's own key-bound identity. */
  actAs?: ActAs | null;
}

/** Encode a QUERY_TRACE (`0x0162`) request. */
export function encodeQueryTrace(p: QueryTraceRequest): Uint8Array {
  return toCbor(requestMapWithActAs([["query", queryMap(p.query)]], p.actAs));
}

/** Decode a QUERY_TRACE (`0x0162`) request payload. */
export function decodeQueryTrace(bytes: Uint8Array): QueryTraceRequest {
  const m = asMap(fromCbor(bytes));
  return { query: queryFromMap(asMap(field(m, "query"))) };
}

/** QUERY_TRACE_RESP (`0x01E2`). The human-readable trace plus total latency in
 * milliseconds. */
export interface QueryTraceResponse {
  traceText: string;
  totalLatencyMs: number;
}

/** Encode a QUERY_TRACE_RESP (`0x01E2`) payload. */
export function encodeQueryTraceResponse(p: QueryTraceResponse): Uint8Array {
  return toCbor(
    new Map<string, unknown>([
      ["trace_text", p.traceText],
      ["total_latency_ms", f64(p.totalLatencyMs)],
    ]),
  );
}

/** Decode a QUERY_TRACE_RESP (`0x01E2`) payload. */
export function decodeQueryTraceResponse(bytes: Uint8Array): QueryTraceResponse {
  const m = asMap(fromCbor(bytes));
  return {
    traceText: asStr(field(m, "trace_text")),
    totalLatencyMs: asFloat(field(m, "total_latency_ms")),
  };
}

// ---------------------------------------------------------------------------
// SCHEMA_GET / SCHEMA_LIST / SCHEMA_VALIDATE.
// ---------------------------------------------------------------------------

/** SCHEMA_GET (`0x0121`): fetch one schema version in a namespace (`version` 0 = active). */
export interface SchemaGetRequest {
  namespace: string;
  /** `0` = active version. */
  version: number;
  /** Run as a tenant on a shared-pool connection (see {@link ActAs}).
   * Absent / `null` is CBOR-omitted. */
  actAs?: ActAs | null;
}

/** Encode a SCHEMA_GET (`0x0121`) request. */
export function encodeSchemaGet(p: SchemaGetRequest): Uint8Array {
  return toCbor(
    requestMapWithActAs(
      [
        ["namespace", p.namespace],
        ["version", p.version],
      ],
      p.actAs ?? null,
    ),
  );
}

/** Decode a SCHEMA_GET (`0x0121`) request payload. */
export function decodeSchemaGet(bytes: Uint8Array): SchemaGetRequest {
  const m = asMap(fromCbor(bytes));
  return {
    namespace: asStr(field(m, "namespace")),
    version: asU32(field(m, "version")),
    ...spreadOptActAs(m),
  };
}

/**
 * SCHEMA_GET_RESP (`0x01A1`): the schema document and its version metadata.
 *
 * `schemaDocument` is the only carrier of the schema: the merged schema
 * rendered back to DSL from the stored AST so the output is re-uploadable,
 * falling back to the stored upload text when the AST cannot be rendered.
 */
export interface SchemaGetResponse {
  namespace: string;
  schemaVersion: number;
  schemaDocument: string;
  uploadedAtUnixNanos: bigint;
}

/** Encode a SCHEMA_GET_RESP (`0x01A1`) payload. */
export function encodeSchemaGetResponse(p: SchemaGetResponse): Uint8Array {
  return toCbor(
    new Map<string, unknown>([
      ["namespace", p.namespace],
      ["schema_version", p.schemaVersion],
      ["schema_document", p.schemaDocument],
      ["uploaded_at_unix_nanos", p.uploadedAtUnixNanos],
    ]),
  );
}

/** Decode a SCHEMA_GET_RESP (`0x01A1`) payload. */
export function decodeSchemaGetResponse(bytes: Uint8Array): SchemaGetResponse {
  const m = closedMap(fromCbor(bytes), [
    "namespace",
    "schema_version",
    "schema_document",
    "uploaded_at_unix_nanos",
  ]);
  return {
    namespace: asStr(field(m, "namespace")),
    schemaVersion: asU32(field(m, "schema_version")),
    schemaDocument: asStr(field(m, "schema_document")),
    uploadedAtUnixNanos: asU64(field(m, "uploaded_at_unix_nanos")),
  };
}

/** SCHEMA_LIST (`0x0122`): enumerate the schema versions declared in a namespace. */
export interface SchemaListRequest {
  namespace: string;
  /** `0` = unlimited (server-capped). */
  limit: number;
  cursor: Uint8Array;
  /** Run as a tenant on a shared-pool connection (see {@link ActAs}).
   * Absent / `null` is CBOR-omitted. */
  actAs?: ActAs | null;
}

/** Encode a SCHEMA_LIST (`0x0122`) request. */
export function encodeSchemaList(p: SchemaListRequest): Uint8Array {
  return toCbor(
    requestMapWithActAs(
      [
        ["namespace", p.namespace],
        ["limit", p.limit],
        ["cursor", Array.from(p.cursor)],
      ],
      p.actAs ?? null,
    ),
  );
}

/** Decode a SCHEMA_LIST (`0x0122`) request payload. */
export function decodeSchemaList(bytes: Uint8Array): SchemaListRequest {
  const m = asMap(fromCbor(bytes));
  return {
    namespace: asStr(field(m, "namespace")),
    limit: asU32(field(m, "limit")),
    cursor: Uint8Array.from(asArray(field(m, "cursor")).map(asU8)),
    ...spreadOptActAs(m),
  };
}

/** One entry in a SCHEMA_LIST page: a namespace version with its metadata (version, active flag, timestamps). */
export interface SchemaListItemWire {
  schemaVersion: number;
  uploadedAtUnixNanos: bigint;
  hasSourceText: boolean;
}

function encodeSchemaListItem(s: SchemaListItemWire): Map<string, unknown> {
  return new Map<string, unknown>([
    ["schema_version", s.schemaVersion],
    ["uploaded_at_unix_nanos", s.uploadedAtUnixNanos],
    ["has_source_text", s.hasSourceText],
  ]);
}

function decodeSchemaListItem(value: unknown): SchemaListItemWire {
  const m = asMap(value);
  return {
    schemaVersion: asU32(field(m, "schema_version")),
    uploadedAtUnixNanos: asU64(field(m, "uploaded_at_unix_nanos")),
    hasSourceText: asBool(field(m, "has_source_text")),
  };
}

/** SCHEMA_LIST_RESP (`0x01A2`), one streamed frame: a page of schema-version entries. */
export interface SchemaListResponseFrame {
  namespace: string;
  items: SchemaListItemWire[];
  total: number;
  nextCursor: Uint8Array;
  isFinal: boolean;
}

/** Encode one SCHEMA_LIST_RESP (`0x01A2`) streamed frame. */
export function encodeSchemaListResponse(p: SchemaListResponseFrame): Uint8Array {
  return toCbor(
    new Map<string, unknown>([
      ["namespace", p.namespace],
      ["items", p.items.map(encodeSchemaListItem)],
      ["total", p.total],
      ["next_cursor", Array.from(p.nextCursor)],
      ["is_final", p.isFinal],
    ]),
  );
}

/** Decode one SCHEMA_LIST_RESP (`0x01A2`) streamed frame. */
export function decodeSchemaListResponse(bytes: Uint8Array): SchemaListResponseFrame {
  const m = asMap(fromCbor(bytes));
  return {
    namespace: asStr(field(m, "namespace")),
    items: asArray(field(m, "items")).map(decodeSchemaListItem),
    total: asU32(field(m, "total")),
    nextCursor: Uint8Array.from(asArray(field(m, "next_cursor")).map(asU8)),
    isFinal: asBool(field(m, "is_final")),
  };
}

/** SCHEMA_VALIDATE (`0x0123`): check a schema document for errors without persisting it. */
export interface SchemaValidateRequest {
  schemaDocument: string;
  /** Run as a tenant on a shared-pool connection (see {@link ActAs}).
   * Absent / `null` is CBOR-omitted. */
  actAs?: ActAs | null;
  /** Explicit validation scope. Brain resolves omissions. */
  scope?: SchemaScope;
}

/** Encode a SCHEMA_VALIDATE (`0x0123`) request. `scope` is last, after `act_as`. */
export function encodeSchemaValidate(p: SchemaValidateRequest): Uint8Array {
  const map = requestMapWithActAs([["schema_document", p.schemaDocument]], p.actAs ?? null);
  if (p.scope !== undefined) map.set("scope", p.scope);
  return toCbor(map);
}

/** Decode a SCHEMA_VALIDATE (`0x0123`) request payload. */
export function decodeSchemaValidate(bytes: Uint8Array): SchemaValidateRequest {
  const m = asMap(fromCbor(bytes));
  const scope = m.get("scope");
  return {
    schemaDocument: asStr(field(m, "schema_document")),
    ...spreadOptActAs(m),
    ...(scope == null ? {} : { scope: asU8(scope) }),
  };
}

/** SCHEMA_VALIDATE_RESP (`0x01A3`): whether the document is valid and any diagnostics. */
export interface SchemaValidateResponse {
  namespace: string;
  /** `current_active + 1` if validation passed; `0` otherwise. */
  wouldBeVersion: number;
  validationErrors: SchemaValidationErrorWire[];
}

/** Encode a SCHEMA_VALIDATE_RESP (`0x01A3`) payload. */
export function encodeSchemaValidateResponse(p: SchemaValidateResponse): Uint8Array {
  return toCbor(
    new Map<string, unknown>([
      ["namespace", p.namespace],
      ["would_be_version", p.wouldBeVersion],
      [
        "validation_errors",
        p.validationErrors.map(
          (e) =>
            new Map<string, unknown>([
              ["code", e.code],
              ["message", e.message],
              ["line", e.line],
              ["column", e.column],
              ["length", e.length],
              ["severity", e.severity],
            ]),
        ),
      ],
    ]),
  );
}

/** Decode a SCHEMA_VALIDATE_RESP (`0x01A3`) payload. */
export function decodeSchemaValidateResponse(bytes: Uint8Array): SchemaValidateResponse {
  const m = asMap(fromCbor(bytes));
  return {
    namespace: asStr(field(m, "namespace")),
    wouldBeVersion: asU32(field(m, "would_be_version")),
    validationErrors: asArray(field(m, "validation_errors")).map((v) => {
      const e = asMap(v);
      return {
        code: asStr(field(e, "code")),
        message: asStr(field(e, "message")),
        line: asU32(field(e, "line")),
        column: asU32(field(e, "column")),
        length: asU32(field(e, "length")),
        severity: asU8(field(e, "severity")),
      };
    }),
  };
}

// ---------------------------------------------------------------------------
// SUBSCRIBE / UNSUBSCRIBE + the subscription event union.
// ---------------------------------------------------------------------------

/** Discriminant for a SUBSCRIBE_EVENT: which change the server is pushing (encode, forget, entity/statement/relation changes, edge, schema, journal). */
export enum EventType {
  Encoded = 0,
  Forgotten = 1,
  Reclaimed = 2,
  KindChanged = 3,
  EntityCreated = 16,
  EntityUpdated = 17,
  EntityRenamed = 18,
  EntityMerged = 19,
  EntityUnmerged = 20,
  EntityTombstoned = 21,
  StatementCreated = 22,
  StatementSuperseded = 23,
  StatementTombstoned = 24,
  RelationCreated = 25,
  RelationSuperseded = 26,
  SchemaUpdated = 29,
  RelationTombstoned = 30,
  EdgeAdded = 31,
  EdgeRemoved = 32,
  EdgeSuperseded = 33,
  Lifecycle = 34,
  Lagged = 35,
  Superseded = 36,
  Restored = 37,
}

/** A subscribe filter clause matching events for memories similar to a reference above a threshold. */
export interface SimilarityFilter {
  referenceMemoryId: bigint;
  threshold: number;
}

/** The predicate a SUBSCRIBE applies to the change feed: session, kind, similarity and memory-id scoping, plus the required space. */
export interface SubscriptionFilter {
  sessionFilter: bigint[] | null;
  kinds: MemoryKindWire[] | null;
  similarTo: SimilarityFilter | null;
  /** The space whose events the subscriber wants, named by its resolved id. The server accepts only the caller's effective space (the `actAs` target when the subscription carries one) and refuses `null`, an empty list, or any other id: a shard is multi-tenant, so an unfiltered feed would carry other tenants' events. Resolve the id with `deriveSpaceId`. */
  spaces: WireUuid[] | null;
  /** Filters business and memory-scoped journal events. Lag covers the authorized space. */
  memoryIds: bigint[] | null;
}

function encodeSubscriptionFilter(f: SubscriptionFilter): Map<string, unknown> {
  return new Map<string, unknown>([
    ["session_filter", f.sessionFilter === null ? null : f.sessionFilter],
    ["kinds", f.kinds === null ? null : f.kinds.map((k) => k)],
    [
      "similar_to",
      f.similarTo === null
        ? null
        : new Map<string, unknown>([
            ["reference_memory_id", f.similarTo.referenceMemoryId],
            ["threshold", f32(f.similarTo.threshold)],
          ]),
    ],
    ["spaces", f.spaces === null ? null : f.spaces],
    ["memory_ids", f.memoryIds === null ? null : f.memoryIds],
  ]);
}

function decodeSubscriptionFilter(value: unknown): SubscriptionFilter {
  const m = asMap(value);
  return {
    sessionFilter: asOpt(field(m, "session_filter"), (v) => asArray(v).map(asU64)),
    kinds: asOpt(field(m, "kinds"), (v) => asArray(v).map((k) => asU8(k))),
    similarTo: asOpt(field(m, "similar_to"), (v) => {
      const sf = asMap(v);
      return {
        referenceMemoryId: asU128(field(sf, "reference_memory_id")),
        threshold: asFloat(field(sf, "threshold")),
      };
    }),
    spaces: asOpt(field(m, "spaces"), (v) => asArray(v).map(asUuidBytes)),
    memoryIds: asOpt(field(m, "memory_ids"), (v) => asArray(v).map(asU128)),
  };
}

export interface SubscriptionCursor {
  generation: WireUuid;
  position: bigint;
}

function asUuidBytes(value: unknown): WireUuid {
  const bytes = asBytes(value);
  if (bytes.length !== 16) throw new CborError("expected a 16-byte identifier");
  return bytes;
}

function encodeSubscriptionCursor(cursor: SubscriptionCursor): Map<string, unknown> {
  return new Map<string, unknown>([
    ["generation", asUuidBytes(cursor.generation)],
    ["position", asU64(cursor.position)],
  ]);
}

function decodeSubscriptionCursor(value: unknown): SubscriptionCursor {
  const m = closedMap(value, ["generation", "position"]);
  return {
    generation: asUuidBytes(field(m, "generation")),
    position: asU64(field(m, "position")),
  };
}

/** SUBSCRIBE (`0x0030`): open a change-feed subscription with a filter, optional history replay, and an in-flight cap. */
export interface SubscribeRequest {
  filter: SubscriptionFilter;
  includeHistory: boolean;
  fromCursor: SubscriptionCursor | null;
  maxInflight: number;
  /** Effective identity this subscription runs as. `null` (CBOR-omitted) runs as
   * the connection's own key-bound identity. */
  actAs?: ActAs | null;
}

/** Encode a SUBSCRIBE (`0x0030`) request. */
export function encodeSubscribe(p: SubscribeRequest): Uint8Array {
  return toCbor(
    requestMapWithActAs(
      [
        ["filter", encodeSubscriptionFilter(p.filter)],
        ["include_history", p.includeHistory],
        ["from_cursor", p.fromCursor === null ? null : encodeSubscriptionCursor(p.fromCursor)],
        ["max_inflight", p.maxInflight],
      ],
      p.actAs,
    ),
  );
}

/** Decode a SUBSCRIBE (`0x0030`) request payload. */
export function decodeSubscribe(bytes: Uint8Array): SubscribeRequest {
  const m = asMap(fromCbor(bytes));
  return {
    filter: decodeSubscriptionFilter(field(m, "filter")),
    includeHistory: asBool(field(m, "include_history")),
    fromCursor: asOpt(field(m, "from_cursor"), decodeSubscriptionCursor),
    maxInflight: asU32(field(m, "max_inflight")),
    actAs: decodeOptActAs(m),
  };
}

/** The edge-change detail carried on an EdgeAdded / EdgeRemoved / EdgeSuperseded subscription event. */
export interface EdgeEventPayload {
  /** `0` = Memory, `1` = Entity. */
  fromKind: number;
  fromId: WireUuid;
  toKind: number;
  toId: WireUuid;
  /** `0` = Builtin, `1` = Mentions, `2` = Typed relation. */
  edgeKindTag: number;
  edgeKindByte: number;
  relationTypeId: number | null;
  weight: number;
  relationId: WireUuid | null;
  supersededRelationId: WireUuid | null;
  /** `0` = EXPLICIT, `1` = AUTO_DERIVED. */
  origin: number;
}

function encodeEdgeEventPayload(e: EdgeEventPayload): Map<string, unknown> {
  return new Map<string, unknown>([
    ["from_kind", e.fromKind],
    ["from_id", e.fromId],
    ["to_kind", e.toKind],
    ["to_id", e.toId],
    ["edge_kind_tag", e.edgeKindTag],
    ["edge_kind_byte", e.edgeKindByte],
    ["relation_type_id", e.relationTypeId],
    ["weight", f32(e.weight)],
    ["relation_id", e.relationId],
    ["superseded_relation_id", e.supersededRelationId],
    ["origin", e.origin],
  ]);
}

function decodeEdgeEventPayload(value: unknown): EdgeEventPayload {
  const m = asMap(value);
  return {
    fromKind: asU8(field(m, "from_kind")),
    fromId: asUuidBytes(field(m, "from_id")),
    toKind: asU8(field(m, "to_kind")),
    toId: asUuidBytes(field(m, "to_id")),
    edgeKindTag: asU8(field(m, "edge_kind_tag")),
    edgeKindByte: asU8(field(m, "edge_kind_byte")),
    relationTypeId: asOpt(field(m, "relation_type_id"), asU32),
    weight: asFloat(field(m, "weight")),
    relationId: asOptUuidBytes(field(m, "relation_id")),
    supersededRelationId: asOptUuidBytes(field(m, "superseded_relation_id")),
    origin: asU8(field(m, "origin")),
  };
}

// Typed-graph subscription event bodies.

/** SUBSCRIBE_EVENT detail: an entity was created. */
export interface EntityCreatedEvent {
  entityId: WireUuid;
  entityTypeId: number;
  canonicalName: string;
}

/** SUBSCRIBE_EVENT detail: an entity's name/aliases/attributes were replaced. */
export interface EntityUpdatedEvent {
  entityId: WireUuid;
  entityTypeId: number;
  /** The entity's canonical name, or `null` when every subject who named it
   * has been erased. A subscriber keying a display cache on this must key on
   * `entityId` and treat `null` as "the name is gone", not as a rename to the
   * empty string. Always present on the wire, as an explicit CBOR null. */
  canonicalName: string | null;
  embeddingVersionChanged: boolean;
}

/** SUBSCRIBE_EVENT detail: an entity was renamed. */
export interface EntityRenamedEvent {
  entityId: WireUuid;
  /** The name the entity carried before the rename, or `null` when that
   * spelling is no longer readable because every subject who supplied it has
   * been erased. */
  oldCanonicalName: string | null;
  /** The name the entity carries after the rename, or `null` when no readable
   * spelling is left. A subscriber must not fall back to the old name on
   * `null`: the entity is unnamed, not unchanged. */
  newCanonicalName: string | null;
  oldMovedToAlias: boolean;
}

/** SUBSCRIBE_EVENT detail: one entity was merged into another. */
export interface EntityMergedEvent {
  survivor: WireUuid;
  merged: WireUuid;
  auditId: WireUuid;
  confidence: number;
  statementsRerouted: number;
  relationsRerouted: number;
}

/** SUBSCRIBE_EVENT detail: a prior merge was undone. */
export interface EntityUnmergedEvent {
  restoredEntityId: WireUuid;
  fromSurvivor: WireUuid;
  auditId: WireUuid;
}

/** SUBSCRIBE_EVENT detail: an entity was soft-retired. */
export interface EntityTombstonedEvent {
  entityId: WireUuid;
  reason: string;
}

/** SUBSCRIBE_EVENT detail: a statement was created. */
export interface StatementCreatedEvent {
  statementId: WireUuid;
  /** `1`=Fact, `2`=Preference, `3`=Event. */
  kind: number;
  subject: WireUuid;
  predicate: string;
  confidence: number;
  /** Whether the source affirms the statement or denies it. */
  polarity: AssertionPolarity;
}

/** SUBSCRIBE_EVENT detail: a statement was superseded by a revision. */
export interface StatementSupersededEvent {
  oldStatementId: WireUuid;
  newStatementId: WireUuid;
  chainRoot: WireUuid;
}

/** SUBSCRIBE_EVENT detail: a statement was soft-retired. */
export interface StatementTombstonedEvent {
  statementId: WireUuid;
  reason: string;
}

/** SUBSCRIBE_EVENT detail: a relation was created. */
export interface RelationCreatedEvent {
  relationId: WireUuid;
  relationType: string;
  from: WireUuid;
  to: WireUuid;
}

/** SUBSCRIBE_EVENT detail: a relation was superseded by a revision. */
export interface RelationSupersededEvent {
  oldRelationId: WireUuid;
  newRelationId: WireUuid;
}

/** SUBSCRIBE_EVENT detail: a relation was soft-retired. */
export interface RelationTombstonedEvent {
  relationId: WireUuid;
  reason: string;
}

/** SUBSCRIBE_EVENT detail: a namespace's schema was updated. */
export interface SchemaUpdatedEvent {
  namespace: string;
  fromVersion: number;
  toVersion: number;
}

/** Typed-graph event body. Externally tagged (one-entry map keyed by variant). */
export type GraphEventPayload =
  | { kind: "EntityCreated"; value: EntityCreatedEvent }
  | { kind: "EntityUpdated"; value: EntityUpdatedEvent }
  | { kind: "EntityRenamed"; value: EntityRenamedEvent }
  | { kind: "EntityMerged"; value: EntityMergedEvent }
  | { kind: "EntityUnmerged"; value: EntityUnmergedEvent }
  | { kind: "EntityTombstoned"; value: EntityTombstonedEvent }
  | { kind: "StatementCreated"; value: StatementCreatedEvent }
  | { kind: "StatementSuperseded"; value: StatementSupersededEvent }
  | { kind: "StatementTombstoned"; value: StatementTombstonedEvent }
  | { kind: "RelationCreated"; value: RelationCreatedEvent }
  | { kind: "RelationSuperseded"; value: RelationSupersededEvent }
  | { kind: "RelationTombstoned"; value: RelationTombstonedEvent }
  | { kind: "SchemaUpdated"; value: SchemaUpdatedEvent };

function encodeGraphEventPayload(g: GraphEventPayload): unknown {
  let inner: Map<string, unknown>;
  switch (g.kind) {
    case "EntityCreated":
      inner = new Map<string, unknown>([
        ["entity_id", g.value.entityId],
        ["entity_type_id", g.value.entityTypeId],
        ["canonical_name", g.value.canonicalName],
      ]);
      break;
    case "EntityUpdated":
      inner = new Map<string, unknown>([
        ["entity_id", g.value.entityId],
        ["entity_type_id", g.value.entityTypeId],
        ["canonical_name", g.value.canonicalName],
        ["embedding_version_changed", g.value.embeddingVersionChanged],
      ]);
      break;
    case "EntityRenamed":
      inner = new Map<string, unknown>([
        ["entity_id", g.value.entityId],
        ["old_canonical_name", g.value.oldCanonicalName],
        ["new_canonical_name", g.value.newCanonicalName],
        ["old_moved_to_alias", g.value.oldMovedToAlias],
      ]);
      break;
    case "EntityMerged":
      inner = new Map<string, unknown>([
        ["survivor", g.value.survivor],
        ["merged", g.value.merged],
        ["audit_id", g.value.auditId],
        ["confidence", f32(g.value.confidence)],
        ["statements_rerouted", g.value.statementsRerouted],
        ["relations_rerouted", g.value.relationsRerouted],
      ]);
      break;
    case "EntityUnmerged":
      inner = new Map<string, unknown>([
        ["restored_entity_id", g.value.restoredEntityId],
        ["from_survivor", g.value.fromSurvivor],
        ["audit_id", g.value.auditId],
      ]);
      break;
    case "EntityTombstoned":
      inner = new Map<string, unknown>([
        ["entity_id", g.value.entityId],
        ["reason", g.value.reason],
      ]);
      break;
    case "StatementCreated":
      inner = new Map<string, unknown>([
        ["statement_id", g.value.statementId],
        ["kind", g.value.kind],
        ["subject", g.value.subject],
        ["predicate", g.value.predicate],
        ["confidence", f32(g.value.confidence)],
        ["polarity", g.value.polarity],
      ]);
      break;
    case "StatementSuperseded":
      inner = new Map<string, unknown>([
        ["old_statement_id", g.value.oldStatementId],
        ["new_statement_id", g.value.newStatementId],
        ["chain_root", g.value.chainRoot],
      ]);
      break;
    case "StatementTombstoned":
      inner = new Map<string, unknown>([
        ["statement_id", g.value.statementId],
        ["reason", g.value.reason],
      ]);
      break;
    case "RelationCreated":
      inner = new Map<string, unknown>([
        ["relation_id", g.value.relationId],
        ["relation_type", g.value.relationType],
        ["from", g.value.from],
        ["to", g.value.to],
      ]);
      break;
    case "RelationSuperseded":
      inner = new Map<string, unknown>([
        ["old_relation_id", g.value.oldRelationId],
        ["new_relation_id", g.value.newRelationId],
      ]);
      break;
    case "RelationTombstoned":
      inner = new Map<string, unknown>([
        ["relation_id", g.value.relationId],
        ["reason", g.value.reason],
      ]);
      break;
    case "SchemaUpdated":
      inner = new Map<string, unknown>([
        ["namespace", g.value.namespace],
        ["from_version", g.value.fromVersion],
        ["to_version", g.value.toVersion],
      ]);
      break;
  }
  return new Map<string, unknown>([[g.kind, inner]]);
}

function decodeGraphEventPayload(value: unknown): GraphEventPayload {
  const m = asMap(value);
  if (m.has("EntityCreated")) {
    const e = asMap(m.get("EntityCreated"));
    return {
      kind: "EntityCreated",
      value: {
        entityId: asUuidBytes(field(e, "entity_id")),
        entityTypeId: asU32(field(e, "entity_type_id")),
        canonicalName: asStr(field(e, "canonical_name")),
      },
    };
  }
  if (m.has("EntityUpdated")) {
    const e = asMap(m.get("EntityUpdated"));
    return {
      kind: "EntityUpdated",
      value: {
        entityId: asUuidBytes(field(e, "entity_id")),
        entityTypeId: asU32(field(e, "entity_type_id")),
        canonicalName: asOpt(field(e, "canonical_name"), asStr),
        embeddingVersionChanged: asBool(field(e, "embedding_version_changed")),
      },
    };
  }
  if (m.has("EntityRenamed")) {
    const e = asMap(m.get("EntityRenamed"));
    return {
      kind: "EntityRenamed",
      value: {
        entityId: asUuidBytes(field(e, "entity_id")),
        oldCanonicalName: asOpt(field(e, "old_canonical_name"), asStr),
        newCanonicalName: asOpt(field(e, "new_canonical_name"), asStr),
        oldMovedToAlias: asBool(field(e, "old_moved_to_alias")),
      },
    };
  }
  if (m.has("EntityMerged")) {
    const e = asMap(m.get("EntityMerged"));
    return {
      kind: "EntityMerged",
      value: {
        survivor: asUuidBytes(field(e, "survivor")),
        merged: asUuidBytes(field(e, "merged")),
        auditId: asUuidBytes(field(e, "audit_id")),
        confidence: asFloat(field(e, "confidence")),
        statementsRerouted: asU32(field(e, "statements_rerouted")),
        relationsRerouted: asU32(field(e, "relations_rerouted")),
      },
    };
  }
  if (m.has("EntityUnmerged")) {
    const e = asMap(m.get("EntityUnmerged"));
    return {
      kind: "EntityUnmerged",
      value: {
        restoredEntityId: asUuidBytes(field(e, "restored_entity_id")),
        fromSurvivor: asUuidBytes(field(e, "from_survivor")),
        auditId: asUuidBytes(field(e, "audit_id")),
      },
    };
  }
  if (m.has("EntityTombstoned")) {
    const e = asMap(m.get("EntityTombstoned"));
    return {
      kind: "EntityTombstoned",
      value: { entityId: asUuidBytes(field(e, "entity_id")), reason: asStr(field(e, "reason")) },
    };
  }
  if (m.has("StatementCreated")) {
    const e = asMap(m.get("StatementCreated"));
    return {
      kind: "StatementCreated",
      value: {
        statementId: asUuidBytes(field(e, "statement_id")),
        kind: asU8(field(e, "kind")),
        subject: asUuidBytes(field(e, "subject")),
        predicate: asStr(field(e, "predicate")),
        confidence: asFloat(field(e, "confidence")),
        polarity: asTextEnum(field(e, "polarity"), assertionPolarities),
      },
    };
  }
  if (m.has("StatementSuperseded")) {
    const e = asMap(m.get("StatementSuperseded"));
    return {
      kind: "StatementSuperseded",
      value: {
        oldStatementId: asUuidBytes(field(e, "old_statement_id")),
        newStatementId: asUuidBytes(field(e, "new_statement_id")),
        chainRoot: asUuidBytes(field(e, "chain_root")),
      },
    };
  }
  if (m.has("StatementTombstoned")) {
    const e = asMap(m.get("StatementTombstoned"));
    return {
      kind: "StatementTombstoned",
      value: {
        statementId: asUuidBytes(field(e, "statement_id")),
        reason: asStr(field(e, "reason")),
      },
    };
  }
  if (m.has("RelationCreated")) {
    const e = asMap(m.get("RelationCreated"));
    return {
      kind: "RelationCreated",
      value: {
        relationId: asUuidBytes(field(e, "relation_id")),
        relationType: asStr(field(e, "relation_type")),
        from: asUuidBytes(field(e, "from")),
        to: asUuidBytes(field(e, "to")),
      },
    };
  }
  if (m.has("RelationSuperseded")) {
    const e = asMap(m.get("RelationSuperseded"));
    return {
      kind: "RelationSuperseded",
      value: {
        oldRelationId: asUuidBytes(field(e, "old_relation_id")),
        newRelationId: asUuidBytes(field(e, "new_relation_id")),
      },
    };
  }
  if (m.has("RelationTombstoned")) {
    const e = asMap(m.get("RelationTombstoned"));
    return {
      kind: "RelationTombstoned",
      value: {
        relationId: asUuidBytes(field(e, "relation_id")),
        reason: asStr(field(e, "reason")),
      },
    };
  }
  if (m.has("SchemaUpdated")) {
    const e = asMap(m.get("SchemaUpdated"));
    return {
      kind: "SchemaUpdated",
      value: {
        namespace: asStr(field(e, "namespace")),
        fromVersion: asU32(field(e, "from_version")),
        toVersion: asU32(field(e, "to_version")),
      },
    };
  }
  throw new CborError("unknown GraphEventPayload variant");
}

function decodeLifecycleStage(value: unknown): LifecycleStage {
  return asWireEnum(value, LifecycleStage) as LifecycleStage;
}

function decodeLifecycleCause(value: unknown): LifecycleFailureCause {
  return asWireEnum(value, LifecycleFailureCause) as LifecycleFailureCause;
}

export interface LifecycleObligation {
  stage: LifecycleStage;
  item: WireUuid;
  token: bigint;
}

export type LifecycleState =
  | { state: "accepted" | "repair_started" | "settled" }
  | { state: "queued" | "started" | "retrying" | "skipped"; obligation: LifecycleObligation }
  | {
      state: "completed";
      obligation: LifecycleObligation;
      count: bigint;
      /** What an extraction verdict derived. Present only on an extraction
       * completion; `count` stays the obligation's own count. */
      extracted?: ExtractionYield;
    }
  | { state: "replaced"; obligation: LifecycleObligation; replacement: LifecycleObligation }
  /** A stage failed; the write will not settle in this attempt. Independent
   * stages may still drain. */
  | { state: "failed"; stage: LifecycleStage; cause: LifecycleFailureCause }
  /** The attempt ended with nothing outstanding and a stage failure recorded,
   * the failure named here. Sent once per such attempt; only an operator
   * repair (`repair_started`) continues the write. */
  | { state: "halted"; stage: LifecycleStage; cause: LifecycleFailureCause };

/** What one extraction verdict derived from its memory. */
export interface ExtractionYield {
  entities: number;
  statements: number;
  relations: number;
  /** Extracted statements and relations the space's schema or merges left out. */
  dropped: number;
  /** Model tokens the verdict's compose attempt spent. Absent when no model
   * call was made or the provider reported no usage. */
  usage?: DerivationUsage;
}

/** Model tokens one derivation attempt spent, as its provider reported them. */
export interface DerivationUsage {
  /** Every input token, cached ones included. */
  promptTokens: bigint;
  /** The input tokens served from the provider's prompt cache. */
  cachedTokens: bigint;
  completionTokens: bigint;
  reasoningTokens: bigint;
}

function encodeExtractionYield(value: ExtractionYield): Map<string, unknown> {
  return new Map<string, unknown>([
    ["entities", value.entities],
    ["statements", value.statements],
    ["relations", value.relations],
    ["dropped", value.dropped],
    ...optionalField(
      "usage",
      value.usage,
      (usage) =>
        new Map<string, unknown>([
          ["prompt_tokens", usage.promptTokens],
          ["cached_tokens", usage.cachedTokens],
          ["completion_tokens", usage.completionTokens],
          ["reasoning_tokens", usage.reasoningTokens],
        ]),
    ),
  ]);
}

function decodeDerivationUsage(value: unknown): DerivationUsage {
  const m = asMap(value);
  return {
    promptTokens: asU64(field(m, "prompt_tokens")),
    cachedTokens: asU64(field(m, "cached_tokens")),
    completionTokens: asU64(field(m, "completion_tokens")),
    reasoningTokens: asU64(field(m, "reasoning_tokens")),
  };
}

function decodeExtractionYield(value: unknown): ExtractionYield {
  const m = asMap(value);
  const usage = m.get("usage");
  return {
    entities: asU32(field(m, "entities")),
    statements: asU32(field(m, "statements")),
    relations: asU32(field(m, "relations")),
    dropped: asU32(field(m, "dropped")),
    ...(usage == null ? {} : { usage: decodeDerivationUsage(usage) }),
  };
}

export interface LifecycleEvent {
  cursor: SubscriptionCursor;
  memoryId?: bigint;
  writeLsn: bigint;
  member: number;
  attempt: bigint;
  state: LifecycleState;
}

export interface LaggedEvent {
  cursor: SubscriptionCursor;
  firstMissed: bigint;
  lastMissed: bigint;
}

/**
 * Live business events lost because the subscriber fell behind its shard's
 * live feed. The live feed has no replay: refetch the affected state. `cursor`
 * is the journal position already reached; no journal entry was lost.
 */
export interface LiveLaggedEvent {
  cursor: SubscriptionCursor;
  missed: bigint;
}

export interface SupersededEvent {
  cursor: SubscriptionCursor;
  memoryId: bigint;
  supersededBy: bigint;
}

export interface RestoredEvent {
  cursor: SubscriptionCursor;
  memoryId: bigint;
}

export interface ForgottenEvent {
  cursor: SubscriptionCursor;
  memoryId: bigint;
  mode: ForgetMode;
}

export type SubscriptionJournalEvent =
  | { type: "lifecycle"; data: LifecycleEvent }
  | { type: "lagged"; data: LaggedEvent }
  | { type: "live_lagged"; data: LiveLaggedEvent }
  | { type: "superseded"; data: SupersededEvent }
  | { type: "restored"; data: RestoredEvent }
  | { type: "forgotten"; data: ForgottenEvent };

function encodeLifecycleObligation(value: LifecycleObligation): Map<string, unknown> {
  return new Map<string, unknown>([
    ["stage", value.stage],
    ["item", value.item],
    ["token", value.token],
  ]);
}

function decodeLifecycleObligation(value: unknown): LifecycleObligation {
  const m = asMap(value);
  return {
    stage: decodeLifecycleStage(field(m, "stage")),
    item: asUuidBytes(field(m, "item")),
    token: asU64(field(m, "token")),
  };
}

function encodeLifecycleState(value: LifecycleState): Map<string, unknown> {
  const m = new Map<string, unknown>([["state", value.state]]);
  if ("obligation" in value) m.set("obligation", encodeLifecycleObligation(value.obligation));
  switch (value.state) {
    case "completed":
      m.set("count", value.count);
      if (value.extracted !== undefined) m.set("extracted", encodeExtractionYield(value.extracted));
      break;
    case "replaced":
      m.set("replacement", encodeLifecycleObligation(value.replacement));
      break;
    case "failed":
    case "halted":
      m.set("stage", value.stage);
      m.set("cause", value.cause);
      break;
  }
  return m;
}

function decodeLifecycleState(value: unknown): LifecycleState {
  const m = asMap(value);
  const state = asStr(field(m, "state"));
  switch (state) {
    case "accepted":
    case "repair_started":
    case "settled":
      return { state };
    case "queued":
    case "started":
    case "retrying":
    case "skipped":
      return { state, obligation: decodeLifecycleObligation(field(m, "obligation")) };
    case "completed": {
      const extracted = m.get("extracted");
      return {
        state,
        obligation: decodeLifecycleObligation(field(m, "obligation")),
        count: asU64(field(m, "count")),
        ...(extracted == null ? {} : { extracted: decodeExtractionYield(extracted) }),
      };
    }
    case "replaced":
      return {
        state,
        obligation: decodeLifecycleObligation(field(m, "obligation")),
        replacement: decodeLifecycleObligation(field(m, "replacement")),
      };
    case "failed":
    case "halted":
      return {
        state,
        stage: decodeLifecycleStage(field(m, "stage")),
        cause: decodeLifecycleCause(field(m, "cause")),
      };
    default:
      throw new CborError("unknown lifecycle state");
  }
}

function encodeJournalEvent(event: SubscriptionJournalEvent): Map<string, unknown> {
  const data = new Map<string, unknown>([["cursor", encodeSubscriptionCursor(event.data.cursor)]]);
  switch (event.type) {
    case "lifecycle":
      if (event.data.memoryId !== undefined) data.set("memory_id", event.data.memoryId);
      data.set("write_lsn", event.data.writeLsn);
      data.set("member", event.data.member);
      data.set("attempt", event.data.attempt);
      data.set("state", encodeLifecycleState(event.data.state));
      break;
    case "lagged":
      data.set("first_missed", event.data.firstMissed);
      data.set("last_missed", event.data.lastMissed);
      break;
    case "live_lagged":
      data.set("missed", event.data.missed);
      break;
    case "superseded":
      data.set("memory_id", event.data.memoryId);
      data.set("superseded_by", event.data.supersededBy);
      break;
    case "restored":
      data.set("memory_id", event.data.memoryId);
      break;
    case "forgotten":
      data.set("memory_id", event.data.memoryId);
      data.set("mode", event.data.mode);
      break;
  }
  return new Map<string, unknown>([
    ["type", event.type],
    ["data", data],
  ]);
}

function decodeJournalEvent(value: unknown): SubscriptionJournalEvent {
  const m = asMap(value);
  const type = asStr(field(m, "type"));
  const data = asMap(field(m, "data"));
  const cursor = decodeSubscriptionCursor(field(data, "cursor"));
  switch (type) {
    case "lifecycle":
      return {
        type,
        data: {
          cursor,
          ...decodeJournalMemoryId(data),
          writeLsn: asU64(field(data, "write_lsn")),
          member: asU32(field(data, "member")),
          attempt: asU64(field(data, "attempt")),
          state: decodeLifecycleState(field(data, "state")),
        },
      };
    case "lagged":
      return {
        type,
        data: {
          cursor,
          firstMissed: asU64(field(data, "first_missed")),
          lastMissed: asU64(field(data, "last_missed")),
        },
      };
    case "live_lagged":
      return { type, data: { cursor, missed: asU64(field(data, "missed")) } };
    case "superseded":
      return {
        type,
        data: {
          cursor,
          memoryId: asU128(field(data, "memory_id")),
          supersededBy: asU128(field(data, "superseded_by")),
        },
      };
    case "restored":
      return { type, data: { cursor, memoryId: asU128(field(data, "memory_id")) } };
    case "forgotten":
      return {
        type,
        data: {
          cursor,
          memoryId: asU128(field(data, "memory_id")),
          mode: asWireEnum(field(data, "mode"), ForgetMode) as ForgetMode,
        },
      };
    default:
      throw new CborError("unknown subscription journal event");
  }
}

function decodeJournalMemoryId(m: Map<string, unknown>): { memoryId?: bigint } {
  const memoryId = asOpt(m.get("memory_id"), asU128);
  return memoryId === null ? {} : { memoryId };
}

const journalEventTypes: Record<SubscriptionJournalEvent["type"], EventType> = {
  lifecycle: EventType.Lifecycle,
  lagged: EventType.Lagged,
  live_lagged: EventType.Lagged,
  superseded: EventType.Superseded,
  restored: EventType.Restored,
  forgotten: EventType.Forgotten,
};

/** SUBSCRIBE_EVENT (`0x00B0`): the decoded change pushed on a subscription, tagged by event type with its variant payload. */
export interface SubscriptionEvent {
  eventType: EventType;
  memoryId?: bigint;
  sessionId: bigint;
  text: string;
  kind: MemoryKindWire;
  salience: number;
  timestampUnixNanos: bigint;
  lsn: bigint;
  graphPayload: GraphEventPayload | null;
  edgePayload: EdgeEventPayload | null;
  journal?: SubscriptionJournalEvent;
}

/** Encode a SUBSCRIBE_EVENT (`0x00B0`) frame. */
export function encodeSubscriptionEvent(p: SubscriptionEvent): Uint8Array {
  const fields = new Map<string, unknown>([
    ["event_type", p.eventType],
    ...(p.memoryId === undefined ? [] : [["memory_id", p.memoryId] as const]),
    ["session_id", p.sessionId],
    ["text", p.text],
    ["kind", p.kind],
    ["salience", f32(p.salience)],
    ["timestamp_unix_nanos", p.timestampUnixNanos],
    ["lsn", p.lsn],
    ["graph_payload", p.graphPayload === null ? null : encodeGraphEventPayload(p.graphPayload)],
    ["edge_payload", p.edgePayload === null ? null : encodeEdgeEventPayload(p.edgePayload)],
  ]);
  if (p.journal !== undefined) fields.set("journal", encodeJournalEvent(p.journal));
  return toCbor(fields);
}

/** Decode a SUBSCRIBE_EVENT (`0x00B0`) frame payload. */
export function decodeSubscriptionEvent(bytes: Uint8Array): SubscriptionEvent {
  const m = asMap(fromCbor(bytes));
  const eventType = asWireEnum(field(m, "event_type"), EventType) as EventType;
  const journal = asOpt(m.get("journal"), decodeJournalEvent);
  if (
    journal === null
      ? Object.values(journalEventTypes).includes(eventType)
      : journalEventTypes[journal.type] !== eventType
  ) {
    throw new CborError("subscription event type does not match its journal payload");
  }
  return {
    eventType,
    ...(journal === null ? {} : { journal }),
    ...decodeJournalMemoryId(m),
    sessionId: asU64(field(m, "session_id")),
    text: asStr(field(m, "text")),
    kind: asU8(field(m, "kind")),
    salience: asFloat(field(m, "salience")),
    timestampUnixNanos: asU64(field(m, "timestamp_unix_nanos")),
    lsn: asU64(field(m, "lsn")),
    graphPayload: asOpt(field(m, "graph_payload"), decodeGraphEventPayload),
    edgePayload: asOpt(field(m, "edge_payload"), decodeEdgeEventPayload),
  };
}

/** UNSUBSCRIBE (`0x0031`): tear down a subscription by its stream id. */
export interface UnsubscribeRequest {
  targetStreamId: number;
}

/** Encode an UNSUBSCRIBE (`0x0031`) request. */
export function encodeUnsubscribe(p: UnsubscribeRequest): Uint8Array {
  return toCbor(new Map<string, unknown>([["target_stream_id", p.targetStreamId]]));
}

/** Decode an UNSUBSCRIBE (`0x0031`) request payload. */
export function decodeUnsubscribe(bytes: Uint8Array): UnsubscribeRequest {
  const m = asMap(fromCbor(bytes));
  return { targetStreamId: asU32(field(m, "target_stream_id")) };
}

/** UNSUBSCRIBE_RESP (`0x00B1`): the torn-down stream id and the final journal cursor delivered. */
export interface UnsubscribeResponse {
  targetStreamId: number;
  finalCursor: SubscriptionCursor | null;
}

/** Encode an UNSUBSCRIBE_RESP (`0x00B1`) payload. */
export function encodeUnsubscribeResponse(p: UnsubscribeResponse): Uint8Array {
  return toCbor(
    new Map<string, unknown>([
      ["target_stream_id", p.targetStreamId],
      ["final_cursor", p.finalCursor === null ? null : encodeSubscriptionCursor(p.finalCursor)],
    ]),
  );
}

/** Decode an UNSUBSCRIBE_RESP (`0x00B1`) payload. */
export function decodeUnsubscribeResponse(bytes: Uint8Array): UnsubscribeResponse {
  const m = asMap(fromCbor(bytes));
  return {
    targetStreamId: asU32(field(m, "target_stream_id")),
    finalCursor: asOpt(field(m, "final_cursor"), decodeSubscriptionCursor),
  };
}

// ---------------------------------------------------------------------------
// Entity mutation — an entity accretes detail (update/rename), consolidates
// duplicates (merge/unmerge), and retires (tombstone) over its lifetime.
// ---------------------------------------------------------------------------

/** ENTITY_UPDATE (`0x0132`). Replace name, aliases, and attributes. */
export interface EntityUpdateRequest {
  entityId: WireUuid;
  canonicalName: string;
  aliases: string[];
  attributesBlob: Uint8Array;
  /** Effective identity this entity update runs as. `null` (CBOR-omitted)
   * runs as the connection's own key-bound identity. */
  actAs?: ActAs | null;
}

/** Encode an ENTITY_UPDATE (`0x0132`) request. */
export function encodeEntityUpdate(p: EntityUpdateRequest): Uint8Array {
  return toCbor(
    requestMapWithActAs(
      [
        ["entity_id", p.entityId],
        ["canonical_name", p.canonicalName],
        ["aliases", p.aliases],
        ["attributes_blob", Array.from(p.attributesBlob)],
      ],
      p.actAs,
    ),
  );
}

/** Decode an ENTITY_UPDATE (`0x0132`) request payload. */
export function decodeEntityUpdate(bytes: Uint8Array): EntityUpdateRequest {
  const m = asMap(fromCbor(bytes));
  return {
    entityId: asUuidBytes(field(m, "entity_id")),
    canonicalName: asStr(field(m, "canonical_name")),
    aliases: asArray(field(m, "aliases")).map(asStr),
    attributesBlob: Uint8Array.from(asArray(field(m, "attributes_blob")).map(asU8)),
    actAs: decodeOptActAs(m),
  };
}

/** ENTITY_UPDATE_RESP (`0x01B2`) / ENTITY_RENAME_RESP (`0x01B3`). */
export interface EntityViewResponse {
  entity: EntityView;
}

/** Encode an ENTITY_UPDATE_RESP / ENTITY_RENAME_RESP entity-view payload. */
export function encodeEntityViewResponse(p: EntityViewResponse): Uint8Array {
  return toCbor(new Map<string, unknown>([["entity", encodeEntityView(p.entity)]]));
}

/** Decode an ENTITY_UPDATE_RESP / ENTITY_RENAME_RESP entity-view payload. */
export function decodeEntityViewResponse(bytes: Uint8Array): EntityViewResponse {
  const m = asMap(fromCbor(bytes));
  return { entity: decodeEntityView(field(m, "entity")) };
}

// ENTITY_UPDATE_RESP and ENTITY_RENAME_RESP are field-identical, so both ride
// the one `EntityViewResponse` codec above. These per-opcode aliases delegate
// rather than restate the shape — one field list, so the two cannot drift.

/** Encode an ENTITY_UPDATE_RESP (`0x01B2`) payload. */
export const encodeEntityUpdateResponse = encodeEntityViewResponse;
/** Decode an ENTITY_UPDATE_RESP (`0x01B2`) payload. */
export const decodeEntityUpdateResponse = decodeEntityViewResponse;
/** Encode an ENTITY_RENAME_RESP (`0x01B3`) payload. */
export const encodeEntityRenameResponse = encodeEntityViewResponse;
/** Decode an ENTITY_RENAME_RESP (`0x01B3`) payload. */
export const decodeEntityRenameResponse = decodeEntityViewResponse;

/** ENTITY_RENAME (`0x0133`). The replaced canonical spelling becomes an alias. */
export interface EntityRenameRequest {
  entityId: WireUuid;
  newCanonicalName: string;
  /** Effective identity this entity rename runs as. `null` (CBOR-omitted)
   * runs as the connection's own key-bound identity. */
  actAs?: ActAs | null;
}

/** Encode an ENTITY_RENAME (`0x0133`) request. */
export function encodeEntityRename(p: EntityRenameRequest): Uint8Array {
  return toCbor(
    requestMapWithActAs(
      [
        ["entity_id", p.entityId],
        ["new_canonical_name", p.newCanonicalName],
      ],
      p.actAs,
    ),
  );
}

/** Decode an ENTITY_RENAME (`0x0133`) request payload. */
export function decodeEntityRename(bytes: Uint8Array): EntityRenameRequest {
  const m = closedMap(fromCbor(bytes), ["entity_id", "new_canonical_name", "act_as"]);
  return {
    entityId: asUuidBytes(field(m, "entity_id")),
    newCanonicalName: asStr(field(m, "new_canonical_name")),
    actAs: decodeOptActAs(m),
  };
}

/** ENTITY_MERGE (`0x0134`). Fold `merged` into `survivor`; reversible. */
export interface EntityMergeRequest {
  survivor: WireUuid;
  merged: WireUuid;
  confidence: number;
  reason: string;
  /** Effective identity this entity merge runs as. `null` (CBOR-omitted)
   * runs as the connection's own key-bound identity. */
  actAs?: ActAs | null;
}

/** Encode an ENTITY_MERGE (`0x0134`) request. */
export function encodeEntityMerge(p: EntityMergeRequest): Uint8Array {
  return toCbor(
    requestMapWithActAs(
      [
        ["survivor", p.survivor],
        ["merged", p.merged],
        ["confidence", f32(p.confidence)],
        ["reason", p.reason],
      ],
      p.actAs,
    ),
  );
}

/** Decode an ENTITY_MERGE (`0x0134`) request payload. */
export function decodeEntityMerge(bytes: Uint8Array): EntityMergeRequest {
  const m = asMap(fromCbor(bytes));
  return {
    survivor: asUuidBytes(field(m, "survivor")),
    merged: asUuidBytes(field(m, "merged")),
    confidence: asFloat(field(m, "confidence")),
    reason: asStr(field(m, "reason")),
    actAs: decodeOptActAs(m),
  };
}

/** ENTITY_MERGE_RESP (`0x01B4`). Merge-audit id + reversible window. */
export interface EntityMergeResponse {
  auditId: WireUuid;
  gracePeriodSeconds: bigint;
}

/** Encode an ENTITY_MERGE_RESP (`0x01B4`) payload. */
export function encodeEntityMergeResponse(p: EntityMergeResponse): Uint8Array {
  return toCbor(
    new Map<string, unknown>([
      ["audit_id", p.auditId],
      ["grace_period_seconds", p.gracePeriodSeconds],
    ]),
  );
}

/** Decode an ENTITY_MERGE_RESP (`0x01B4`) payload. */
export function decodeEntityMergeResponse(bytes: Uint8Array): EntityMergeResponse {
  const m = asMap(fromCbor(bytes));
  return {
    auditId: asUuidBytes(field(m, "audit_id")),
    gracePeriodSeconds: asU64(field(m, "grace_period_seconds")),
  };
}

/** ENTITY_UNMERGE (`0x0135`). Undo a merge within its grace window. */
export interface EntityUnmergeRequest {
  mergedEntity: WireUuid;
  /** Effective identity this entity unmerge runs as. `null` (CBOR-omitted)
   * runs as the connection's own key-bound identity. */
  actAs?: ActAs | null;
}

/** Encode an ENTITY_UNMERGE (`0x0135`) request. */
export function encodeEntityUnmerge(p: EntityUnmergeRequest): Uint8Array {
  return toCbor(requestMapWithActAs([["merged_entity", p.mergedEntity]], p.actAs));
}

/** Decode an ENTITY_UNMERGE (`0x0135`) request payload. */
export function decodeEntityUnmerge(bytes: Uint8Array): EntityUnmergeRequest {
  const m = asMap(fromCbor(bytes));
  return {
    mergedEntity: asUuidBytes(field(m, "merged_entity")),
    actAs: decodeOptActAs(m),
  };
}

/** ENTITY_UNMERGE_RESP (`0x01B5`). The restored entity's id. */
export interface EntityUnmergeResponse {
  restoredEntityId: WireUuid;
}

/** Encode an ENTITY_UNMERGE_RESP (`0x01B5`) payload. */
export function encodeEntityUnmergeResponse(p: EntityUnmergeResponse): Uint8Array {
  return toCbor(new Map<string, unknown>([["restored_entity_id", p.restoredEntityId]]));
}

/** Decode an ENTITY_UNMERGE_RESP (`0x01B5`) payload. */
export function decodeEntityUnmergeResponse(bytes: Uint8Array): EntityUnmergeResponse {
  const m = asMap(fromCbor(bytes));
  return { restoredEntityId: asUuidBytes(field(m, "restored_entity_id")) };
}

/** ENTITY_TOMBSTONE (`0x0138`). Soft-retire with an audit reason. */
export interface EntityTombstoneRequest {
  entityId: WireUuid;
  reason: string;
  /** Effective identity this entity tombstone runs as. `null` (CBOR-omitted)
   * runs as the connection's own key-bound identity. */
  actAs?: ActAs | null;
}

/** Encode an ENTITY_TOMBSTONE (`0x0138`) request. */
export function encodeEntityTombstone(p: EntityTombstoneRequest): Uint8Array {
  return toCbor(
    requestMapWithActAs(
      [
        ["entity_id", p.entityId],
        ["reason", p.reason],
      ],
      p.actAs,
    ),
  );
}

/** Decode an ENTITY_TOMBSTONE (`0x0138`) request payload. */
export function decodeEntityTombstone(bytes: Uint8Array): EntityTombstoneRequest {
  const m = asMap(fromCbor(bytes));
  return {
    entityId: asUuidBytes(field(m, "entity_id")),
    reason: asStr(field(m, "reason")),
    actAs: decodeOptActAs(m),
  };
}

/** ENTITY_TOMBSTONE_RESP (`0x01B8`). When the retirement took effect. */
export interface EntityTombstoneResponse {
  tombstonedAtUnixNanos: bigint;
}

/** Encode an ENTITY_TOMBSTONE_RESP (`0x01B8`) payload. */
export function encodeEntityTombstoneResponse(p: EntityTombstoneResponse): Uint8Array {
  return toCbor(new Map<string, unknown>([["tombstoned_at_unix_nanos", p.tombstonedAtUnixNanos]]));
}

/** Decode an ENTITY_TOMBSTONE_RESP (`0x01B8`) payload. */
export function decodeEntityTombstoneResponse(bytes: Uint8Array): EntityTombstoneResponse {
  const m = asMap(fromCbor(bytes));
  return { tombstonedAtUnixNanos: asU64(field(m, "tombstoned_at_unix_nanos")) };
}

// ---------------------------------------------------------------------------
// Statement lifecycle — a claim is revised (supersede), walked back (retract),
// retired (tombstone), or inspected across versions (history).
// ---------------------------------------------------------------------------

/** STATEMENT_SUPERSEDE (`0x0142`). Revise a claim, keeping the chain. */
export interface StatementSupersedeRequest {
  oldStatementId: WireUuid;
  newStatement: StatementCreateRequest;
  /** Effective identity this statement supersede runs as. `null` (CBOR-omitted)
   * runs as the connection's own key-bound identity. */
  actAs?: ActAs | null;
}

/** Encode a STATEMENT_SUPERSEDE (`0x0142`) request, nesting the replacement statement's map. */
export function encodeStatementSupersede(p: StatementSupersedeRequest): Uint8Array {
  return toCbor(
    requestMapWithActAs(
      [
        ["old_statement_id", p.oldStatementId],
        // Nest the statement map directly — no re-encode round-trip.
        ["new_statement", statementCreateMap(p.newStatement)],
      ],
      p.actAs,
    ),
  );
}

/** Decode a STATEMENT_SUPERSEDE (`0x0142`) request payload. */
export function decodeStatementSupersede(bytes: Uint8Array): StatementSupersedeRequest {
  const m = asMap(fromCbor(bytes));
  return {
    oldStatementId: asUuidBytes(field(m, "old_statement_id")),
    newStatement: statementCreateFromMap(asMap(field(m, "new_statement"))),
    actAs: decodeOptActAs(m),
  };
}

/** STATEMENT_SUPERSEDE_RESP (`0x01C2`). New id + chain root + version. */
export interface StatementSupersedeResponse {
  newStatementId: WireUuid;
  chainRoot: WireUuid;
  version: number;
}

/** Encode a STATEMENT_SUPERSEDE_RESP (`0x01C2`) payload. */
export function encodeStatementSupersedeResponse(p: StatementSupersedeResponse): Uint8Array {
  return toCbor(
    new Map<string, unknown>([
      ["new_statement_id", p.newStatementId],
      ["chain_root", p.chainRoot],
      ["version", p.version],
    ]),
  );
}

/** Decode a STATEMENT_SUPERSEDE_RESP (`0x01C2`) payload. */
export function decodeStatementSupersedeResponse(bytes: Uint8Array): StatementSupersedeResponse {
  const m = asMap(fromCbor(bytes));
  return {
    newStatementId: asUuidBytes(field(m, "new_statement_id")),
    chainRoot: asUuidBytes(field(m, "chain_root")),
    version: asU32(field(m, "version")),
  };
}

/** STATEMENT_TOMBSTONE (`0x0143`) / STATEMENT_RETRACT (`0x0144`). `reason` is 1..=4. */
export interface StatementReasonRequest {
  statementId: WireUuid;
  reason: number;
  reasonMessage: string;
  /** Effective identity this tombstone/retraction runs as. `null`
   * (CBOR-omitted) runs as the connection's own key-bound identity. */
  actAs?: ActAs | null;
}

/** Encode a STATEMENT_TOMBSTONE (`0x0143`) / STATEMENT_RETRACT (`0x0144`) request (shared reason shape). */
export function encodeStatementReason(p: StatementReasonRequest): Uint8Array {
  return toCbor(
    requestMapWithActAs(
      [
        ["statement_id", p.statementId],
        ["reason", p.reason],
        ["reason_message", p.reasonMessage],
      ],
      p.actAs,
    ),
  );
}

/** Decode a STATEMENT_TOMBSTONE (`0x0143`) / STATEMENT_RETRACT (`0x0144`) request payload (shared reason shape). */
export function decodeStatementReason(bytes: Uint8Array): StatementReasonRequest {
  const m = asMap(fromCbor(bytes));
  return {
    statementId: asUuidBytes(field(m, "statement_id")),
    reason: asU8(field(m, "reason")),
    reasonMessage: asStr(field(m, "reason_message")),
    actAs: decodeOptActAs(m),
  };
}

// STATEMENT_TOMBSTONE and STATEMENT_RETRACT carry the identical reason shape,
// so both ride the one `StatementReasonRequest` codec above.

/** Encode a STATEMENT_TOMBSTONE (`0x0143`) request. */
export const encodeStatementTombstone = encodeStatementReason;
/** Decode a STATEMENT_TOMBSTONE (`0x0143`) request payload. */
export const decodeStatementTombstone = decodeStatementReason;
/** Encode a STATEMENT_RETRACT (`0x0144`) request. */
export const encodeStatementRetract = encodeStatementReason;
/** Decode a STATEMENT_RETRACT (`0x0144`) request payload. */
export const decodeStatementRetract = decodeStatementReason;

/** STATEMENT_TOMBSTONE_RESP (`0x01C3`). */
export interface StatementTombstoneResponse {
  tombstonedAtUnixNanos: bigint;
}

/** Encode a STATEMENT_TOMBSTONE_RESP (`0x01C3`) payload. */
export function encodeStatementTombstoneResponse(p: StatementTombstoneResponse): Uint8Array {
  return toCbor(new Map<string, unknown>([["tombstoned_at_unix_nanos", p.tombstonedAtUnixNanos]]));
}

/** Decode a STATEMENT_TOMBSTONE_RESP (`0x01C3`) payload. */
export function decodeStatementTombstoneResponse(bytes: Uint8Array): StatementTombstoneResponse {
  const m = asMap(fromCbor(bytes));
  return { tombstonedAtUnixNanos: asU64(field(m, "tombstoned_at_unix_nanos")) };
}

/** STATEMENT_RETRACT_RESP (`0x01C4`). Retracted-at + scheduled zero-at. */
export interface StatementRetractResponse {
  retractedAtUnixNanos: bigint;
  willZeroAtUnixNanos: bigint;
}

/** Encode a STATEMENT_RETRACT_RESP (`0x01C4`) payload. */
export function encodeStatementRetractResponse(p: StatementRetractResponse): Uint8Array {
  return toCbor(
    new Map<string, unknown>([
      ["retracted_at_unix_nanos", p.retractedAtUnixNanos],
      ["will_zero_at_unix_nanos", p.willZeroAtUnixNanos],
    ]),
  );
}

/** Decode a STATEMENT_RETRACT_RESP (`0x01C4`) payload. */
export function decodeStatementRetractResponse(bytes: Uint8Array): StatementRetractResponse {
  const m = asMap(fromCbor(bytes));
  return {
    retractedAtUnixNanos: asU64(field(m, "retracted_at_unix_nanos")),
    willZeroAtUnixNanos: asU64(field(m, "will_zero_at_unix_nanos")),
  };
}

// ---------------------------------------------------------------------------
// Moving a claim's currency — the three operations an ordinary write cannot
// perform.
//
// Each needs the RESOLVE capability AND an acting trust tier at least the
// highest tier present in the affected cell, so defeating a curated claim
// takes a curated identity whichever side of the contest that claim sits on.
// The cell is read from the named claim's own row, never from the request. A
// claim outside the caller's effective `(namespace, space)` reads as absent,
// so a caller never learns that another tenant holds the id.
// ---------------------------------------------------------------------------

/**
 * STATEMENT_RESOLVE_CONFLICT (`0x0147`). Name the surviving claim in a
 * contested cell.
 *
 * Every other contesting claim is superseded by the survivor, the survivor
 * returns to current, and the conflict row records that it was closed and
 * when. Leaving a contested cell is an operation and never an inference: the
 * server will not pick a winner on its own.
 *
 * The survivor's id identifies the contest — the cell is that claim's own
 * `(subject, predicate)` — so one cell cannot be closed by naming a claim from
 * another. Refused when the named claim is not one of the contesting claims,
 * when the caller lacks RESOLVE or ranks below the contest's highest tier, and
 * when the id is unknown to the caller's scope.
 */
export interface StatementResolveConflictRequest {
  survivorStatementId: WireUuid;
  /** Audit note recorded with the resolution. At most 4 KiB. */
  reasonMessage: string;
  /** Effective identity this resolution runs as. `null` (CBOR-omitted) runs as
   * the connection's own key-bound identity. */
  actAs?: ActAs | null;
}

/** Encode a STATEMENT_RESOLVE_CONFLICT (`0x0147`) request. */
export function encodeStatementResolveConflict(p: StatementResolveConflictRequest): Uint8Array {
  return toCbor(
    requestMapWithActAs(
      [
        ["survivor_statement_id", p.survivorStatementId],
        ["reason_message", p.reasonMessage],
      ],
      p.actAs,
    ),
  );
}

/** Decode a STATEMENT_RESOLVE_CONFLICT (`0x0147`) request payload. */
export function decodeStatementResolveConflict(bytes: Uint8Array): StatementResolveConflictRequest {
  const m = asMap(fromCbor(bytes));
  return {
    survivorStatementId: asUuidBytes(field(m, "survivor_statement_id")),
    reasonMessage: asStr(field(m, "reason_message")),
    actAs: decodeOptActAs(m),
  };
}

/**
 * STATEMENT_RESOLVE_CONFLICT_RESP (`0x01C7`). When the contest closed, and how
 * many contesting claims the survivor displaced.
 */
export interface StatementResolveConflictResponse {
  resolvedAtUnixNanos: bigint;
  supersededCount: number;
}

/** Encode a STATEMENT_RESOLVE_CONFLICT_RESP (`0x01C7`) payload. */
export function encodeStatementResolveConflictResponse(
  p: StatementResolveConflictResponse,
): Uint8Array {
  return toCbor(
    new Map<string, unknown>([
      ["resolved_at_unix_nanos", p.resolvedAtUnixNanos],
      ["superseded_count", p.supersededCount],
    ]),
  );
}

/** Decode a STATEMENT_RESOLVE_CONFLICT_RESP (`0x01C7`) payload. */
export function decodeStatementResolveConflictResponse(
  bytes: Uint8Array,
): StatementResolveConflictResponse {
  const m = asMap(fromCbor(bytes));
  return {
    resolvedAtUnixNanos: asU64(field(m, "resolved_at_unix_nanos")),
    supersededCount: asU32(field(m, "superseded_count")),
  };
}

/**
 * STATEMENT_VOID (`0x0148`). Record that a claim's interval was never valid.
 *
 * "Was never true" is a different end from "stopped being true": the interval
 * is excluded from world-time reads rather than superseded, and the row
 * carries its own reason saying the interval was never valid.
 *
 * A void also gives back every `validTo` the voided claim caused. A winning
 * claim ends the rows it beat at its own `validFrom`; without that revert
 * those rows stay truncated by an interval that never existed, and both ends
 * of the cell read as not current — which is why the claims the target
 * displaced count towards the contest's highest tier.
 *
 * Refused when the claim is already voided — the reverts have run once and a
 * second void is a conflict the caller must see, not a silent no-op — and when
 * the id is unknown to the caller's scope.
 */
export interface StatementVoidRequest {
  statementId: WireUuid;
  /** Why the interval was never valid. Audit-only; at most 4 KiB. */
  reasonMessage: string;
  /** Effective identity this void runs as. `null` (CBOR-omitted) runs as the
   * connection's own key-bound identity. */
  actAs?: ActAs | null;
}

/** Encode a STATEMENT_VOID (`0x0148`) request. */
export function encodeStatementVoid(p: StatementVoidRequest): Uint8Array {
  return toCbor(
    requestMapWithActAs(
      [
        ["statement_id", p.statementId],
        ["reason_message", p.reasonMessage],
      ],
      p.actAs,
    ),
  );
}

/** Decode a STATEMENT_VOID (`0x0148`) request payload. */
export function decodeStatementVoid(bytes: Uint8Array): StatementVoidRequest {
  const m = asMap(fromCbor(bytes));
  return {
    statementId: asUuidBytes(field(m, "statement_id")),
    reasonMessage: asStr(field(m, "reason_message")),
    actAs: decodeOptActAs(m),
  };
}

/**
 * STATEMENT_VOID_RESP (`0x01C8`). When the void landed, and how many rows got
 * back a `validTo` the voided claim had set. Zero is the normal case for a
 * claim that beat nobody.
 */
export interface StatementVoidResponse {
  voidedAtUnixNanos: bigint;
  revertedValidToCount: number;
}

/** Encode a STATEMENT_VOID_RESP (`0x01C8`) payload. */
export function encodeStatementVoidResponse(p: StatementVoidResponse): Uint8Array {
  return toCbor(
    new Map<string, unknown>([
      ["voided_at_unix_nanos", p.voidedAtUnixNanos],
      ["reverted_valid_to_count", p.revertedValidToCount],
    ]),
  );
}

/** Decode a STATEMENT_VOID_RESP (`0x01C8`) payload. */
export function decodeStatementVoidResponse(bytes: Uint8Array): StatementVoidResponse {
  const m = asMap(fromCbor(bytes));
  return {
    voidedAtUnixNanos: asU64(field(m, "voided_at_unix_nanos")),
    revertedValidToCount: asU32(field(m, "reverted_valid_to_count")),
  };
}

/**
 * STATEMENT_RETIER (`0x0149`). Change a claim's provenance tier.
 *
 * A tier is immutable once written, so moving one is an explicit audited
 * operation rather than a later write — otherwise re-stating a claim becomes
 * the upgrade path that the tier gate exists to close.
 *
 * Two bounds, not one. The caller passes the currency-moving gate, and the
 * target tier may not exceed the acting identity's own: a writer may lower a
 * tier and never raise one above its own ceiling. Refused when `newTier` names
 * no tier, when the claim already carries that tier, and when the id is
 * unknown to the caller's scope.
 */
export interface StatementRetierRequest {
  statementId: WireUuid;
  /** Target trust tier: `0` Reported, `1` Observed, `2` Asserted, `3` Curated. */
  newTier: number;
  /** Audit note recorded with the change. At most 4 KiB. */
  reasonMessage: string;
  /** Effective identity this re-tier runs as. `null` (CBOR-omitted) runs as the
   * connection's own key-bound identity. */
  actAs?: ActAs | null;
}

/** Encode a STATEMENT_RETIER (`0x0149`) request. */
export function encodeStatementRetier(p: StatementRetierRequest): Uint8Array {
  return toCbor(
    requestMapWithActAs(
      [
        ["statement_id", p.statementId],
        ["new_tier", p.newTier],
        ["reason_message", p.reasonMessage],
      ],
      p.actAs,
    ),
  );
}

/** Decode a STATEMENT_RETIER (`0x0149`) request payload. */
export function decodeStatementRetier(bytes: Uint8Array): StatementRetierRequest {
  const m = asMap(fromCbor(bytes));
  return {
    statementId: asUuidBytes(field(m, "statement_id")),
    newTier: asU8(field(m, "new_tier")),
    reasonMessage: asStr(field(m, "reason_message")),
    actAs: decodeOptActAs(m),
  };
}

/**
 * STATEMENT_RETIER_RESP (`0x01C9`). When the change landed, and the tier the
 * row carried before it, on the same `0..=3` scale as the request.
 */
export interface StatementRetierResponse {
  retieredAtUnixNanos: bigint;
  previousTier: number;
}

/** Encode a STATEMENT_RETIER_RESP (`0x01C9`) payload. */
export function encodeStatementRetierResponse(p: StatementRetierResponse): Uint8Array {
  return toCbor(
    new Map<string, unknown>([
      ["retiered_at_unix_nanos", p.retieredAtUnixNanos],
      ["previous_tier", p.previousTier],
    ]),
  );
}

/** Decode a STATEMENT_RETIER_RESP (`0x01C9`) payload. */
export function decodeStatementRetierResponse(bytes: Uint8Array): StatementRetierResponse {
  const m = asMap(fromCbor(bytes));
  return {
    retieredAtUnixNanos: asU64(field(m, "retiered_at_unix_nanos")),
    previousTier: asU8(field(m, "previous_tier")),
  };
}

/**
 * STATEMENT_HISTORY (`0x0145`). A read — no `requestId`. Keyset-paginated on the
 * chain version: `limit` caps the page (`1..=1000`); `cursor` is the opaque
 * keyset token — empty on the first page, then the `nextCursor` echoed from the
 * previous response.
 */
export interface StatementHistoryRequest {
  anchorId: WireUuid;
  includeTombstoned: boolean;
  limit: number;
  /** Opaque keyset cursor. Empty on the first page. Encodes as a CBOR array of
   * unsigned ints (a plain byte vector), NOT a byte string — contrast
   * `anchorId`. */
  cursor: Uint8Array;
  /** Effective identity this history read runs as. `null` (CBOR-omitted)
   * runs as the connection's own key-bound identity. */
  actAs?: ActAs | null;
}

/** Encode a STATEMENT_HISTORY (`0x0145`) request. */
export function encodeStatementHistory(p: StatementHistoryRequest): Uint8Array {
  return toCbor(
    requestMapWithActAs(
      [
        ["anchor_id", p.anchorId],
        ["include_tombstoned", p.includeTombstoned],
        ["limit", p.limit],
        // A plain byte vector: CBOR array of unsigned ints (empty -> 0x80), not a
        // byte string. `Array.from` yields the number[] the codec emits as MAJOR_ARRAY.
        ["cursor", Array.from(p.cursor)],
      ],
      p.actAs,
    ),
  );
}

/** Decode a STATEMENT_HISTORY (`0x0145`) request payload. */
export function decodeStatementHistory(bytes: Uint8Array): StatementHistoryRequest {
  const m = asMap(fromCbor(bytes));
  return {
    anchorId: asUuidBytes(field(m, "anchor_id")),
    includeTombstoned: asBool(field(m, "include_tombstoned")),
    limit: asU32(field(m, "limit")),
    cursor: Uint8Array.from(asArray(field(m, "cursor")).map(asU8)),
    actAs: decodeOptActAs(m),
  };
}

/** STATEMENT_HISTORY_RESP (`0x01C5`), one streamed frame. */
export interface StatementHistoryResponseFrame {
  items: StatementView[];
  chainRoot: WireUuid;
  totalVersions: number;
  /** Opaque keyset token to resume from; empty when the chain is exhausted.
   * Same plain-array encoding as the request `cursor`. */
  nextCursor: Uint8Array;
  isFinal: boolean;
}

/** Encode one STATEMENT_HISTORY_RESP (`0x01C5`) streamed frame. */
export function encodeStatementHistoryResponseFrame(p: StatementHistoryResponseFrame): Uint8Array {
  return toCbor(
    new Map<string, unknown>([
      ["items", p.items.map(encodeStatementView)],
      ["chain_root", p.chainRoot],
      ["total_versions", p.totalVersions],
      // Plain byte vector: CBOR array of unsigned ints (empty -> 0x80).
      ["next_cursor", Array.from(p.nextCursor)],
      ["is_final", p.isFinal],
    ]),
  );
}

/** Decode one STATEMENT_HISTORY_RESP (`0x01C5`) streamed frame. */
export function decodeStatementHistoryResponseFrame(
  bytes: Uint8Array,
): StatementHistoryResponseFrame {
  const m = asMap(fromCbor(bytes));
  return {
    items: asArray(field(m, "items")).map(decodeStatementView),
    chainRoot: asUuidBytes(field(m, "chain_root")),
    totalVersions: asU32(field(m, "total_versions")),
    nextCursor: Uint8Array.from(asArray(field(m, "next_cursor")).map(asU8)),
    isFinal: asBool(field(m, "is_final")),
  };
}

// Every other streamed frame in this file exposes its codec as `...Response`
// (see `encodeStatementListResponse` / `encodeRecallResponse`). These aliases
// give STATEMENT_HISTORY_RESP the same spelling; the `...Frame` names stay
// because `client.ts` imports them.

/** Encode one STATEMENT_HISTORY_RESP (`0x01C5`) streamed frame. */
export const encodeStatementHistoryResponse = encodeStatementHistoryResponseFrame;
/** Decode one STATEMENT_HISTORY_RESP (`0x01C5`) streamed frame. */
export const decodeStatementHistoryResponse = decodeStatementHistoryResponseFrame;

// ---------------------------------------------------------------------------
// Tenant LLM provider credentials (0x0076-0x0079)
// ---------------------------------------------------------------------------

/** How a registered credential fared against its provider.
 *
 * Every value is a *successful* verification: a key the provider rejects is an
 * answer, not an error. A namespace with no credential is refused with
 * `LlmCredentialMissing` instead.
 *
 * A string-literal union rather than a string `enum`, matching how this file
 * already spells a unit-only tagged enum (`StatementKindWire`,
 * `RetrieverWire`): it is a bare CBOR string on the wire, and the declaration
 * says so. */
export type VerifyOutcome =
  | "ok"
  | "unauthorized"
  | "not_found"
  | "unreachable"
  | "refused_by_policy"
  | "tls_error"
  | "timeout"
  | "rate_limited";

/** How an embedding credential fared during registration. */
export type EmbedCredentialProbeOutcome =
  | "ok"
  | "no_credential"
  | "unauthorized"
  | "model_unavailable"
  | "unreachable";

const verifyOutcomes: readonly VerifyOutcome[] = [
  "ok",
  "unauthorized",
  "not_found",
  "unreachable",
  "refused_by_policy",
  "tls_error",
  "timeout",
  "rate_limited",
];

/** What a read reports about an installed credential. The fingerprint is the
 * last four characters of the provider key, verbatim: it is a small amount of
 * key material and must be treated as sensitive, not as an opaque identifier. */
export interface LlmCredentialView {
  /** The wire dialect: `"openai"` or `"anthropic"`. */
  kind: string;
  /** The tenant's own label for this credential, shown back to them. */
  provider: string;
  /** The endpoint requests are sent to. */
  baseUrl: string;
  model: string;
  /** Last-four display suffix of the key (e.g. `…4f2a`); sensitive key material. */
  fingerprint: string;
  createdAtUnixNanos: bigint;
  /** Always `false`: a credential belongs to a namespace and there is no
   * narrower scope for a read to resolve from. */
  inherited: boolean;
}

/** LLM_CREDENTIAL_PUT (`0x0076`): register or replace this namespace's key,
 * or update the model of the installed credential.
 *
 * Omit `apiKey` to change only the model: `kind`, `provider` and `baseUrl`
 * must then match the installed credential after URL normalisation, and the
 * stored key, fingerprint and creation time are kept. A keyless request with
 * no installed credential, or naming a different dialect, label or URL, is
 * refused with `LlmCredentialBaseUrlKeyRequired` (`0x0068`).
 *
 * The only wire shape in the protocol that carries a plaintext provider key.
 * The server refuses it unless the connection is TLS, mTLS or loopback, seals
 * it on arrival bound to the namespace and provider, and never returns it. */
export interface LlmCredentialPutRequest {
  /** The wire dialect this endpoint speaks: `"openai"` or `"anthropic"`. It
   * decides how the request is framed and how the key is presented, and
   * nothing else. */
  kind: string;
  /** The tenant's own label for this credential, free text, shown back to
   * them. */
  provider: string;
  /** Everything a request path is appended to, e.g.
   * `https://acme-eu.openai.azure.example/openai/v1`. A model-only update
   * must name the installed endpoint. */
  baseUrl: string;
  model: string;
  /** The provider key, sealed on arrival and never returned. Omit to change
   * only the model; it is then absent from the wire. */
  apiKey?: string | null;
  actAs?: ActAs | null;
}

/** Encode an LLM_CREDENTIAL_PUT (`0x0076`) request. */
export function encodeLlmCredentialPut(p: LlmCredentialPutRequest): Uint8Array {
  const map = requestMapWithActAs(
    [
      ["kind", p.kind],
      ["provider", p.provider],
      ["base_url", p.baseUrl],
      ["model", p.model],
      ...optionalField("api_key", p.apiKey, (key) => key),
    ],
    p.actAs ?? null,
  );
  return toCbor(map);
}

/** Decode an LLM_CREDENTIAL_PUT (`0x0076`) request payload. */
export function decodeLlmCredentialPut(bytes: Uint8Array): LlmCredentialPutRequest {
  const m = asMap(fromCbor(bytes));
  return {
    kind: asStr(field(m, "kind")),
    provider: asStr(field(m, "provider")),
    baseUrl: asStr(field(m, "base_url")),
    model: asStr(field(m, "model")),
    apiKey: m.has("api_key") ? asStr(field(m, "api_key")) : null,
    actAs: decodeOptActAs(m),
  };
}

/** LLM_CREDENTIAL_PUT_RESP (`0x00F6`). */
export interface LlmCredentialPutResponse {
  /** The wire dialect used by the credential. */
  kind: string;
  /** The tenant's own label for this credential. */
  provider: string;
  /** The endpoint requests are sent to. */
  baseUrl: string;
  model: string;
  /** Last-four display suffix of the key; sensitive key material, not an opaque identifier. */
  fingerprint: string;
  createdAtUnixNanos: bigint;
  /** `true` when this displaced a key already registered for this namespace,
   * so a caller can tell a first registration from a rotation. */
  replaced: boolean;
}

/** Encode an LLM_CREDENTIAL_PUT_RESP (`0x00F6`) payload. */
export function encodeLlmCredentialPutResponse(p: LlmCredentialPutResponse): Uint8Array {
  const map = new Map<string, unknown>();
  map.set("kind", p.kind);
  map.set("provider", p.provider);
  map.set("base_url", p.baseUrl);
  map.set("model", p.model);
  map.set("fingerprint", p.fingerprint);
  map.set("created_at_unix_nanos", p.createdAtUnixNanos);
  map.set("replaced", p.replaced);
  return toCbor(map);
}

/** Decode an LLM_CREDENTIAL_PUT_RESP (`0x00F6`) payload. */
export function decodeLlmCredentialPutResponse(bytes: Uint8Array): LlmCredentialPutResponse {
  const m = asMap(fromCbor(bytes));
  return {
    kind: asStr(field(m, "kind")),
    provider: asStr(field(m, "provider")),
    baseUrl: asStr(field(m, "base_url")),
    model: asStr(field(m, "model")),
    fingerprint: asStr(field(m, "fingerprint")),
    createdAtUnixNanos: asU64(field(m, "created_at_unix_nanos")),
    replaced: asBool(field(m, "replaced")),
  };
}

/** LLM_CREDENTIAL_GET (`0x0077`): what this namespace has installed. */
export interface LlmCredentialGetRequest {
  actAs?: ActAs | null;
}

/** Encode an LLM_CREDENTIAL_GET (`0x0077`) request. */
export function encodeLlmCredentialGet(p: LlmCredentialGetRequest): Uint8Array {
  const map = requestMapWithActAs([], p.actAs ?? null);
  return toCbor(map);
}

/** Decode an LLM_CREDENTIAL_GET (`0x0077`) request payload. */
export function decodeLlmCredentialGet(bytes: Uint8Array): LlmCredentialGetRequest {
  const m = asMap(fromCbor(bytes));
  return {
    actAs: decodeOptActAs(m),
  };
}

/** LLM_CREDENTIAL_GET_RESP (`0x00F7`). `credential` is `null` until the
 * namespace registers one — the state every namespace starts in. */
export interface LlmCredentialGetResponse {
  credential: LlmCredentialView | null;
}

/** Encode an LLM_CREDENTIAL_GET_RESP (`0x00F7`) payload. */
export function encodeLlmCredentialGetResponse(p: LlmCredentialGetResponse): Uint8Array {
  const map = new Map<string, unknown>();
  if (p.credential === null || p.credential === undefined) {
    map.set("credential", null);
  } else {
    const c = new Map<string, unknown>();
    c.set("kind", p.credential.kind);
    c.set("provider", p.credential.provider);
    c.set("base_url", p.credential.baseUrl);
    c.set("model", p.credential.model);
    c.set("fingerprint", p.credential.fingerprint);
    c.set("created_at_unix_nanos", p.credential.createdAtUnixNanos);
    c.set("inherited", p.credential.inherited);
    map.set("credential", c);
  }
  return toCbor(map);
}

/** Decode an LLM_CREDENTIAL_GET_RESP (`0x00F7`) payload. */
export function decodeLlmCredentialGetResponse(bytes: Uint8Array): LlmCredentialGetResponse {
  const m = asMap(fromCbor(bytes));
  const raw = field(m, "credential");
  if (raw === null || raw === undefined) {
    return { credential: null };
  }
  const c = asMap(raw);
  return {
    credential: {
      kind: asStr(field(c, "kind")),
      provider: asStr(field(c, "provider")),
      baseUrl: asStr(field(c, "base_url")),
      model: asStr(field(c, "model")),
      fingerprint: asStr(field(c, "fingerprint")),
      createdAtUnixNanos: asU64(field(c, "created_at_unix_nanos")),
      inherited: asBool(field(c, "inherited")),
    },
  };
}

/** LLM_CREDENTIAL_DELETE (`0x0078`): revoke the authenticated namespace's key. */
export interface LlmCredentialDeleteRequest {
  actAs?: ActAs | null;
}

/** Encode an LLM_CREDENTIAL_DELETE (`0x0078`) request. */
export function encodeLlmCredentialDelete(p: LlmCredentialDeleteRequest): Uint8Array {
  return toCbor(requestMapWithActAs([], p.actAs));
}

/** Decode an LLM_CREDENTIAL_DELETE (`0x0078`) request payload. */
export function decodeLlmCredentialDelete(bytes: Uint8Array): LlmCredentialDeleteRequest {
  const m = asMap(fromCbor(bytes));
  return {
    actAs: decodeOptActAs(m),
  };
}

/** LLM_CREDENTIAL_DELETE_RESP (`0x00F8`). */
export interface LlmCredentialDeleteResponse {
  /** `false` when the namespace had no key installed. Reported rather than
   * always succeeding, because a caller revoking during an incident needs to
   * tell "revoked" from "there was nothing there". */
  existed: boolean;
}

/** Encode an LLM_CREDENTIAL_DELETE_RESP (`0x00F8`) payload. */
export function encodeLlmCredentialDeleteResponse(p: LlmCredentialDeleteResponse): Uint8Array {
  const map = new Map<string, unknown>();
  map.set("existed", p.existed);
  return toCbor(map);
}

/** Decode an LLM_CREDENTIAL_DELETE_RESP (`0x00F8`) payload. */
export function decodeLlmCredentialDeleteResponse(bytes: Uint8Array): LlmCredentialDeleteResponse {
  const m = asMap(fromCbor(bytes));
  return { existed: asBool(field(m, "existed")) };
}

/** LLM_CREDENTIAL_VERIFY (`0x0079`): exercise the registered key against its
 * provider with the cheapest call that proves it works. */
export interface LlmCredentialVerifyRequest {
  actAs?: ActAs | null;
}

/** Encode an LLM_CREDENTIAL_VERIFY (`0x0079`) request. */
export function encodeLlmCredentialVerify(p: LlmCredentialVerifyRequest): Uint8Array {
  return toCbor(requestMapWithActAs([], p.actAs));
}

/** Decode an LLM_CREDENTIAL_VERIFY (`0x0079`) request payload. */
export function decodeLlmCredentialVerify(bytes: Uint8Array): LlmCredentialVerifyRequest {
  const m = asMap(fromCbor(bytes));
  return {
    actAs: decodeOptActAs(m),
  };
}

/** LLM_CREDENTIAL_VERIFY_RESP (`0x00F9`). */
export interface LlmCredentialVerifyResponse {
  outcome: VerifyOutcome;
  /** The installed provider and model used for this check. */
  provider: string;
  model: string;
  /** Brain's description of a failure, from a fixed set. Never the
   * provider's words and never key material. */
  detail?: string | null;
}

/** Encode an LLM_CREDENTIAL_VERIFY_RESP (`0x00F9`) payload. `detail` is
 * omitted when absent, matching the server's
 * `skip_serializing_if = "Option::is_none"`. */
export function encodeLlmCredentialVerifyResponse(p: LlmCredentialVerifyResponse): Uint8Array {
  const map = new Map<string, unknown>();
  map.set("outcome", p.outcome);
  map.set("provider", p.provider);
  map.set("model", p.model);
  if (p.detail !== null && p.detail !== undefined) map.set("detail", p.detail);
  return toCbor(map);
}

/** Decode an LLM_CREDENTIAL_VERIFY_RESP (`0x00F9`) payload. */
export function decodeLlmCredentialVerifyResponse(bytes: Uint8Array): LlmCredentialVerifyResponse {
  const m = asMap(fromCbor(bytes));
  return {
    outcome: asTextEnum(field(m, "outcome"), verifyOutcomes),
    provider: asStr(field(m, "provider")),
    model: asStr(field(m, "model")),
    detail: m.has("detail") ? asStr(field(m, "detail")) : null,
  };
}

// ---------------------------------------------------------------------------
// Tenant embedding credentials (0x007A-0x007C)
//
// Every write Brain accepts and every semantic read it serves costs one
// embedding call, and under bring-your-own-key that call bills to the key
// registered here.
//
// A tenant brings a key, never a model. These shapes carry no model and no
// dimension field: `provider` names an entry in the operator's embedding
// registry, and the model, its width and its vector space come from that
// entry. One shard's index holds every co-tenant's vectors, and vectors from
// two models are not comparable, so registration is refused unless the named
// provider measures into the vector space this shard is bound to — and
// refused, rather than assumed, when that space could not be measured at all.
//
// The asymmetry is the contract: plaintext goes in exactly once, on the PUT.
// Nothing that comes back out can reconstruct it — a read answers with the
// provider, the model, the vector space and a display fingerprint.
// ---------------------------------------------------------------------------

/** What a read reports about an installed embedding credential. Carries no key
 * material. */
export interface EmbedCredentialView {
  /** The embedding registry entry this key authenticates against. */
  provider: string;
  /** The model that entry fixes. Reported so a tenant can see what their key
   * pays for; never chosen by the tenant. */
  model: string;
  /** The vector space the provider produces, which is the one this shard's
   * index is bound to. Reported because it is the thing a tenant's key may not
   * change. */
  vectorSpace: string;
  /** Display-safe tail of the key (e.g. `…4f2a`). */
  fingerprint: string;
  createdAtUnixNanos: bigint;
  /** `true` when the answer came from the namespace base rather than the
   * caller's own space, so a caller can tell an owned credential from an
   * inherited one before deciding whether removing it affects other spaces. */
  inherited: boolean;
}

function encodeEmbedCredentialView(v: EmbedCredentialView): Map<string, unknown> {
  return new Map<string, unknown>([
    ["provider", v.provider],
    ["model", v.model],
    ["vector_space", v.vectorSpace],
    ["fingerprint", v.fingerprint],
    ["created_at_unix_nanos", v.createdAtUnixNanos],
    ["inherited", v.inherited],
  ]);
}

function decodeEmbedCredentialView(value: unknown): EmbedCredentialView {
  const c = asMap(value);
  return {
    provider: asStr(field(c, "provider")),
    model: asStr(field(c, "model")),
    vectorSpace: asStr(field(c, "vector_space")),
    fingerprint: asStr(field(c, "fingerprint")),
    createdAtUnixNanos: asU64(field(c, "created_at_unix_nanos")),
    inherited: asBool(field(c, "inherited")),
  };
}

/**
 * EMBED_CREDENTIAL_PUT (`0x007A`): register or replace the namespace's
 * embedding key. The key is sealed on arrival, bound to the namespace, the
 * provider and the embedding purpose; the plaintext is not retained.
 *
 * Refused over a connection the server does not judge confidential — TLS,
 * mTLS or a loopback peer — because the key would otherwise cross the network
 * in cleartext. Also refused for a provider the deployment has not configured,
 * a key under eight characters, a key carrying leading or trailing
 * whitespace, a key the provider itself rejects, and a provider whose measured
 * vector space is not this shard's.
 */
export interface EmbedCredentialPutRequest {
  /** The name of an entry in the operator's embedding registry. That entry
   * fixes the endpoint, the model, the width and the vector space; this
   * request chooses none of them. */
  provider: string;
  /** The provider key. Sealed on arrival and never returned. */
  apiKey: string;
  /** Effective identity this registration runs as. `null` (CBOR-omitted) runs
   * as the connection's own key-bound identity. */
  actAs?: ActAs | null;
}

/** Encode an EMBED_CREDENTIAL_PUT (`0x007A`) request. */
export function encodeEmbedCredentialPut(p: EmbedCredentialPutRequest): Uint8Array {
  return toCbor(
    requestMapWithActAs(
      [
        ["provider", p.provider],
        ["api_key", p.apiKey],
      ],
      p.actAs,
    ),
  );
}

/** Decode an EMBED_CREDENTIAL_PUT (`0x007A`) request payload. */
export function decodeEmbedCredentialPut(bytes: Uint8Array): EmbedCredentialPutRequest {
  const m = asMap(fromCbor(bytes));
  return {
    provider: asStr(field(m, "provider")),
    apiKey: asStr(field(m, "api_key")),
    actAs: decodeOptActAs(m),
  };
}

/** EMBED_CREDENTIAL_PUT_RESP (`0x00FA`). */
export interface EmbedCredentialPutResponse {
  provider: string;
  /** The model the registry entry fixes, so a tenant sees what their key will
   * be billed for. */
  model: string;
  /** The vector space the key was accepted against. */
  vectorSpace: string;
  fingerprint: string;
  createdAtUnixNanos: bigint;
  /** `true` when this displaced an embedding key already registered for this
   * namespace, so a caller can tell a first registration from a rotation. */
  replaced: boolean;
  /** How the key fared against the provider at registration. Always `"ok"`:
   * registration measures the provider's vector space with the key, and a
   * provider that could not be reached measures nothing, so the request is
   * refused before a response exists. A tenant holding this response holds a
   * key the provider has proven. */
  probe: EmbedCredentialProbeOutcome;
}

/** Encode an EMBED_CREDENTIAL_PUT_RESP (`0x00FA`) payload. */
export function encodeEmbedCredentialPutResponse(p: EmbedCredentialPutResponse): Uint8Array {
  return toCbor(
    new Map<string, unknown>([
      ["provider", p.provider],
      ["model", p.model],
      ["vector_space", p.vectorSpace],
      ["fingerprint", p.fingerprint],
      ["created_at_unix_nanos", p.createdAtUnixNanos],
      ["replaced", p.replaced],
      ["probe", p.probe],
    ]),
  );
}

/** Decode an EMBED_CREDENTIAL_PUT_RESP (`0x00FA`) payload. */
export function decodeEmbedCredentialPutResponse(bytes: Uint8Array): EmbedCredentialPutResponse {
  const m = asMap(fromCbor(bytes));
  return {
    provider: asStr(field(m, "provider")),
    model: asStr(field(m, "model")),
    vectorSpace: asStr(field(m, "vector_space")),
    fingerprint: asStr(field(m, "fingerprint")),
    createdAtUnixNanos: asU64(field(m, "created_at_unix_nanos")),
    replaced: asBool(field(m, "replaced")),
    probe: asStr(field(m, "probe")) as EmbedCredentialProbeOutcome,
  };
}

/** EMBED_CREDENTIAL_GET (`0x007B`): the embedding credential this namespace
 * resolves, own or inherited. */
export interface EmbedCredentialGetRequest {
  /** Effective identity this read runs as. `null` (CBOR-omitted) runs as the
   * connection's own key-bound identity. */
  actAs?: ActAs | null;
}

/** Encode an EMBED_CREDENTIAL_GET (`0x007B`) request. */
export function encodeEmbedCredentialGet(p: EmbedCredentialGetRequest): Uint8Array {
  return toCbor(requestMapWithActAs([], p.actAs));
}

/** Decode an EMBED_CREDENTIAL_GET (`0x007B`) request payload. */
export function decodeEmbedCredentialGet(bytes: Uint8Array): EmbedCredentialGetRequest {
  const m = asMap(fromCbor(bytes));
  return { actAs: decodeOptActAs(m) };
}

/** EMBED_CREDENTIAL_GET_RESP (`0x00FB`). `credential` is `null` until the
 * namespace registers one — the state every namespace starts in. Whether
 * writes still land in that state is the operator's no-credential policy, not
 * a property of this response. */
export interface EmbedCredentialGetResponse {
  credential: EmbedCredentialView | null;
}

/** Encode an EMBED_CREDENTIAL_GET_RESP (`0x00FB`) payload. */
export function encodeEmbedCredentialGetResponse(p: EmbedCredentialGetResponse): Uint8Array {
  const map = new Map<string, unknown>();
  // The server's `Option` carries no `skip_serializing_if`, so the absent case
  // is an explicit CBOR null and not a missing key.
  map.set(
    "credential",
    p.credential === null || p.credential === undefined
      ? null
      : encodeEmbedCredentialView(p.credential),
  );
  return toCbor(map);
}

/** Decode an EMBED_CREDENTIAL_GET_RESP (`0x00FB`) payload. */
export function decodeEmbedCredentialGetResponse(bytes: Uint8Array): EmbedCredentialGetResponse {
  const m = asMap(fromCbor(bytes));
  const raw = field(m, "credential");
  if (raw === null || raw === undefined) return { credential: null };
  return { credential: decodeEmbedCredentialView(raw) };
}

/** EMBED_CREDENTIAL_DELETE (`0x007C`): revoke the namespace's embedding key.
 * The key is removed at the namespace base, so a space that was inheriting it
 * loses it too. */
export interface EmbedCredentialDeleteRequest {
  /** Effective identity this revocation runs as. `null` (CBOR-omitted) runs as
   * the connection's own key-bound identity. */
  actAs?: ActAs | null;
}

/** Encode an EMBED_CREDENTIAL_DELETE (`0x007C`) request. */
export function encodeEmbedCredentialDelete(p: EmbedCredentialDeleteRequest): Uint8Array {
  return toCbor(requestMapWithActAs([], p.actAs));
}

/** Decode an EMBED_CREDENTIAL_DELETE (`0x007C`) request payload. */
export function decodeEmbedCredentialDelete(bytes: Uint8Array): EmbedCredentialDeleteRequest {
  const m = asMap(fromCbor(bytes));
  return {
    actAs: decodeOptActAs(m),
  };
}

/** EMBED_CREDENTIAL_DELETE_RESP (`0x00FC`). */
export interface EmbedCredentialDeleteResponse {
  /** `false` when the namespace had no embedding key installed. Reported
   * rather than always succeeding, because a caller revoking during an
   * incident needs to tell "revoked" from "there was nothing there". */
  existed: boolean;
}

/** Encode an EMBED_CREDENTIAL_DELETE_RESP (`0x00FC`) payload. */
export function encodeEmbedCredentialDeleteResponse(p: EmbedCredentialDeleteResponse): Uint8Array {
  return toCbor(new Map<string, unknown>([["existed", p.existed]]));
}

/** Decode an EMBED_CREDENTIAL_DELETE_RESP (`0x00FC`) payload. */
export function decodeEmbedCredentialDeleteResponse(
  bytes: Uint8Array,
): EmbedCredentialDeleteResponse {
  const m = asMap(fromCbor(bytes));
  return { existed: asBool(field(m, "existed")) };
}

// ---------------------------------------------------------------------------
// ENTITY_TYPE_LIST.
// ---------------------------------------------------------------------------

/** Largest `limit` one `ENTITY_TYPE_LIST_REQ` may ask for. */
export const ENTITY_TYPE_LIST_MAX_LIMIT = 1000;

/** ENTITY_TYPE_LIST (`0x0139`): one page of the entity types the caller's
 * scope resolves, each with the numeric id every other entity op takes,
 * ordered by type name. `limit` is validated server-side to
 * 1..={@link ENTITY_TYPE_LIST_MAX_LIMIT}; `cursor` is empty on the first
 * page, otherwise the prior page's `nextCursor`. */
export interface EntityTypeListRequest {
  limit: number;
  /** Empty on the first page; otherwise the opaque `nextCursor`. */
  cursor: Uint8Array;
  /** Effective identity this list runs as. `null` (CBOR-omitted) runs as the
   * connection's own key-bound identity. */
  actAs?: ActAs | null;
}

/** Encode an ENTITY_TYPE_LIST (`0x0139`) request. */
export function encodeEntityTypeList(p: EntityTypeListRequest): Uint8Array {
  return encodePageRequest(p);
}

/** Decode an ENTITY_TYPE_LIST (`0x0139`) request payload. */
export function decodeEntityTypeList(bytes: Uint8Array): EntityTypeListRequest {
  return decodePageRequest(bytes);
}

/** One row in an {@link EntityTypeListResponseFrame}: the `entityTypeId`
 * every other entity op takes, the `<namespace>:<Name>` qname, whether a
 * schema document declared it (`false` when the extractor coined it from a
 * write), and when it was created. */
export interface EntityTypeListItem {
  entityTypeId: number;
  typeQname: string;
  declared: boolean;
  createdAtUnixNanos: bigint;
}

/** ENTITY_TYPE_LIST_RESP (`0x01B9`): one page of entity types as the
 * caller's scope resolves them. A non-empty `nextCursor` means rows may
 * follow; a page can hold fewer than `limit` rows, even none, so page until
 * `nextCursor` is empty. */
export interface EntityTypeListResponseFrame {
  items: EntityTypeListItem[];
  /** Empty when the listing is exhausted; otherwise resume from it. */
  nextCursor: Uint8Array;
}

/** Encode an ENTITY_TYPE_LIST_RESP (`0x01B9`) payload. */
export function encodeEntityTypeListResponse(p: EntityTypeListResponseFrame): Uint8Array {
  return toCbor(
    new Map<string, unknown>([
      [
        "items",
        p.items.map(
          (it) =>
            new Map<string, unknown>([
              ["entity_type_id", it.entityTypeId],
              ["type_qname", it.typeQname],
              ["declared", it.declared],
              ["created_at_unix_nanos", it.createdAtUnixNanos],
            ]),
        ),
      ],
      ["next_cursor", Array.from(p.nextCursor)],
    ]),
  );
}

/** Decode an ENTITY_TYPE_LIST_RESP (`0x01B9`) payload. */
export function decodeEntityTypeListResponse(bytes: Uint8Array): EntityTypeListResponseFrame {
  const m = asMap(fromCbor(bytes));
  return {
    items: asArray(field(m, "items")).map((v) => {
      const im = asMap(v);
      return {
        entityTypeId: asU32(field(im, "entity_type_id")),
        typeQname: asStr(field(im, "type_qname")),
        declared: asBool(field(im, "declared")),
        createdAtUnixNanos: asU64(field(im, "created_at_unix_nanos")),
      };
    }),
    nextCursor: decodeByteArray(field(m, "next_cursor")),
  };
}

// Operator review queues. All calls require `can_admin`.

export interface AdminListMergeProposalsRequest {
  limit: number;
}

export function encodeAdminListMergeProposals(p: AdminListMergeProposalsRequest): Uint8Array {
  return toCbor(new Map<string, unknown>([["limit", p.limit]]));
}

export function decodeAdminListMergeProposals(bytes: Uint8Array): AdminListMergeProposalsRequest {
  const m = asMap(fromCbor(bytes));
  return {
    limit: asU32(field(m, "limit")),
  };
}

/** A pending candidate pair; source and candidate do not determine the merge survivor. */
export interface MergeProposalView {
  proposalId: WireUuid;
  sourceEntity: WireUuid;
  candidateEntity: WireUuid;
  confidence: number;
  tierThatProposed: number;
  /** The proposal status byte; the listing returns Pending rows only. */
  status: number;
  proposedAtUnixNanos: bigint;
  /** Zero with `lastRecheckUnixNanos` until the first resolver recheck. */
  lastRecheckConfidence: number;
  lastRecheckUnixNanos: bigint;
  /** Zero while pending. */
  resolvedAtUnixNanos: bigint;
}
function mergeProposalViewToMap(p: MergeProposalView): Map<string, unknown> {
  return new Map<string, unknown>([
    ["proposal_id", p.proposalId],
    ["source_entity", p.sourceEntity],
    ["candidate_entity", p.candidateEntity],
    ["confidence", f32(p.confidence)],
    ["tier_that_proposed", p.tierThatProposed],
    ["status", p.status],
    ["proposed_at_unix_nanos", p.proposedAtUnixNanos],
    ["last_recheck_confidence", f32(p.lastRecheckConfidence)],
    ["last_recheck_unix_nanos", p.lastRecheckUnixNanos],
    ["resolved_at_unix_nanos", p.resolvedAtUnixNanos],
  ]);
}
function mergeProposalViewFromValue(value: unknown): MergeProposalView {
  const m = asMap(value);
  return {
    proposalId: asUuidBytes(field(m, "proposal_id")),
    sourceEntity: asUuidBytes(field(m, "source_entity")),
    candidateEntity: asUuidBytes(field(m, "candidate_entity")),
    confidence: asFloat(field(m, "confidence")),
    tierThatProposed: asU8(field(m, "tier_that_proposed")),
    status: asU8(field(m, "status")),
    proposedAtUnixNanos: asU64(field(m, "proposed_at_unix_nanos")),
    lastRecheckConfidence: asFloat(field(m, "last_recheck_confidence")),
    lastRecheckUnixNanos: asU64(field(m, "last_recheck_unix_nanos")),
    resolvedAtUnixNanos: asU64(field(m, "resolved_at_unix_nanos")),
  };
}

export interface AdminListMergeProposalsResponse {
  proposals: MergeProposalView[];
}

export function encodeAdminListMergeProposalsResponse(
  p: AdminListMergeProposalsResponse,
): Uint8Array {
  return toCbor(new Map<string, unknown>([["proposals", p.proposals.map(mergeProposalViewToMap)]]));
}

export function decodeAdminListMergeProposalsResponse(
  bytes: Uint8Array,
): AdminListMergeProposalsResponse {
  const m = asMap(fromCbor(bytes));
  return {
    proposals: asArray(field(m, "proposals")).map(mergeProposalViewFromValue),
  };
}

export interface AdminApproveMergeRequest {
  proposalId: WireUuid;
}

export function encodeAdminApproveMerge(p: AdminApproveMergeRequest): Uint8Array {
  return toCbor(new Map<string, unknown>([["proposal_id", p.proposalId]]));
}

export function decodeAdminApproveMerge(bytes: Uint8Array): AdminApproveMergeRequest {
  const m = asMap(fromCbor(bytes));
  return {
    proposalId: asUuidBytes(field(m, "proposal_id")),
  };
}

export interface AdminApproveMergeResponse {
  proposalId: WireUuid;
  auditId: WireUuid;
}

export function encodeAdminApproveMergeResponse(p: AdminApproveMergeResponse): Uint8Array {
  return toCbor(
    new Map<string, unknown>([
      ["proposal_id", p.proposalId],
      ["audit_id", p.auditId],
    ]),
  );
}

export function decodeAdminApproveMergeResponse(bytes: Uint8Array): AdminApproveMergeResponse {
  const m = asMap(fromCbor(bytes));
  return {
    proposalId: asUuidBytes(field(m, "proposal_id")),
    auditId: asUuidBytes(field(m, "audit_id")),
  };
}

export interface AdminRejectMergeRequest {
  proposalId: WireUuid;
}

export function encodeAdminRejectMerge(p: AdminRejectMergeRequest): Uint8Array {
  return toCbor(new Map<string, unknown>([["proposal_id", p.proposalId]]));
}

export function decodeAdminRejectMerge(bytes: Uint8Array): AdminRejectMergeRequest {
  const m = asMap(fromCbor(bytes));
  return {
    proposalId: asUuidBytes(field(m, "proposal_id")),
  };
}

export interface AdminRejectMergeResponse {
  proposalId: WireUuid;
}

export function encodeAdminRejectMergeResponse(p: AdminRejectMergeResponse): Uint8Array {
  return toCbor(new Map<string, unknown>([["proposal_id", p.proposalId]]));
}

export function decodeAdminRejectMergeResponse(bytes: Uint8Array): AdminRejectMergeResponse {
  const m = asMap(fromCbor(bytes));
  return {
    proposalId: asUuidBytes(field(m, "proposal_id")),
  };
}

export interface AdminListPendingContradictionsRequest {
  limit: number;
}

export function encodeAdminListPendingContradictions(
  p: AdminListPendingContradictionsRequest,
): Uint8Array {
  return toCbor(new Map<string, unknown>([["limit", p.limit]]));
}

export function decodeAdminListPendingContradictions(
  bytes: Uint8Array,
): AdminListPendingContradictionsRequest {
  const m = asMap(fromCbor(bytes));
  return {
    limit: asU32(field(m, "limit")),
  };
}

/** Current Facts with distinct objects for one subject and predicate. */
export interface ContradictionAuditView {
  auditId: WireUuid;
  subjectId: WireUuid;
  predicateId: number;
  contradictingStatementIds: WireUuid[];
  detectedAtUnixNanos: bigint;
  /** Zero means Pending; this listing returns only Pending rows. */
  outcome: number;
}
function contradictionAuditViewToMap(p: ContradictionAuditView): Map<string, unknown> {
  return new Map<string, unknown>([
    ["audit_id", p.auditId],
    ["subject_id", p.subjectId],
    ["predicate_id", p.predicateId],
    ["contradicting_statement_ids", p.contradictingStatementIds],
    ["detected_at_unix_nanos", p.detectedAtUnixNanos],
    ["outcome", p.outcome],
  ]);
}
function contradictionAuditViewFromValue(value: unknown): ContradictionAuditView {
  const m = asMap(value);
  return {
    auditId: asUuidBytes(field(m, "audit_id")),
    subjectId: asUuidBytes(field(m, "subject_id")),
    predicateId: asU32(field(m, "predicate_id")),
    contradictingStatementIds: asArray(field(m, "contradicting_statement_ids")).map(asUuidBytes),
    detectedAtUnixNanos: asU64(field(m, "detected_at_unix_nanos")),
    outcome: asU8(field(m, "outcome")),
  };
}

export interface AdminListPendingContradictionsResponse {
  contradictions: ContradictionAuditView[];
}

export function encodeAdminListPendingContradictionsResponse(
  p: AdminListPendingContradictionsResponse,
): Uint8Array {
  return toCbor(
    new Map<string, unknown>([
      ["contradictions", p.contradictions.map(contradictionAuditViewToMap)],
    ]),
  );
}

export function decodeAdminListPendingContradictionsResponse(
  bytes: Uint8Array,
): AdminListPendingContradictionsResponse {
  const m = asMap(fromCbor(bytes));
  return {
    contradictions: asArray(field(m, "contradictions")).map(contradictionAuditViewFromValue),
  };
}

// Native event operators and diagnostic projections.

function distinctEventEntities(values: Uint8Array[]): Uint8Array[] {
  const distinct = new Map<string, Uint8Array>();
  for (const value of values) {
    const key = value.toString();
    if (!distinct.has(key)) distinct.set(key, value);
  }
  return checkedEventFilters([...distinct.values()]);
}

function distinctEventPredicates(values: number[]): number[] {
  return checkedEventFilters([...new Set(values)]);
}

function checkedEventFilters<T>(values: T[]): T[] {
  if (values.length > 32)
    throw new CborError("an event operand accepts at most 32 distinct filters per kind");
  return values;
}

function checkedEventWitnesses(witnesses: EventWitness[]): EventWitness[] {
  if (witnesses.length > 8) throw new CborError("an event witness list accepts at most 8 entries");
  return witnesses;
}

function decodeEventScalar(value: unknown): StatementValueWire {
  const [tag, entry] = asTagged(value);
  if (tag === "Blob") {
    return {
      kind: "Blob",
      value: Uint8Array.from(asArray(entry).map((byte) => asU8(byte))),
    };
  }
  if (tag === "UnixNanos") return { kind: "UnixNanos", value: asU64(entry) };
  if (tag === "Integer") return { kind: "Integer", value: asI64(entry) };
  return decodeStatementValue(value);
}

export type EventOperator =
  | {
      op: "list";
      operand: EventOperand;
      projection: EventProjection;
      cursor?: Uint8Array | null;
      pageSize?: number | null;
    }
  | { op: "count_distinct"; operand: EventOperand; projection: EventProjection }
  | {
      op: "intersect";
      operands: EventOperand[];
      projection: EventProjection;
      cursor?: Uint8Array | null;
      pageSize?: number | null;
    }
  | {
      op: "time_window";
      operand: EventOperand;
      projection: EventProjection;
      interval: EventInterval;
      cursor?: Uint8Array | null;
      pageSize?: number | null;
    };

function encodeEventOperator(value: EventOperator): Map<string, unknown> {
  switch (value.op) {
    case "list":
      return new Map<string, unknown>([
        ["op", "list"],
        ["operand", encodeEventOperand(value.operand)],
        ["projection", encodeEventProjection(value.projection)],
        ...optionalField("cursor", value.cursor, asBytes),
        ...optionalField("page_size", value.pageSize, (entry) => entry),
      ]);
    case "count_distinct":
      return new Map<string, unknown>([
        ["op", "count_distinct"],
        ["operand", encodeEventOperand(value.operand)],
        ["projection", encodeEventProjection(value.projection)],
      ]);
    case "intersect":
      return new Map<string, unknown>([
        ["op", "intersect"],
        ["operands", value.operands.map(encodeEventOperand)],
        ["projection", encodeEventProjection(value.projection)],
        ...optionalField("cursor", value.cursor, asBytes),
        ...optionalField("page_size", value.pageSize, (entry) => entry),
      ]);
    case "time_window":
      return new Map<string, unknown>([
        ["op", "time_window"],
        ["operand", encodeEventOperand(value.operand)],
        ["projection", encodeEventProjection(value.projection)],
        ["interval", encodeEventInterval(value.interval)],
        ...optionalField("cursor", value.cursor, asBytes),
        ...optionalField("page_size", value.pageSize, (entry) => entry),
      ]);
  }
}

function decodeEventOperator(value: unknown): EventOperator {
  const map = asMap(value);
  switch (field(map, "op")) {
    case "list": {
      closedMap(map, ["op", "operand", "projection", "cursor", "page_size"]);
      return {
        op: "list",
        operand: decodeEventOperand(field(map, "operand")),
        projection: decodeEventProjection(field(map, "projection")),
        cursor: map.has("cursor") ? asBytes(field(map, "cursor")) : null,
        pageSize: asOpt(map.get("page_size"), (entry) => asU32(entry)),
      };
    }
    case "count_distinct": {
      closedMap(map, ["op", "operand", "projection"]);
      return {
        op: "count_distinct",
        operand: decodeEventOperand(field(map, "operand")),
        projection: decodeEventProjection(field(map, "projection")),
      };
    }
    case "intersect": {
      closedMap(map, ["op", "operands", "projection", "cursor", "page_size"]);
      return {
        op: "intersect",
        operands: asArray(field(map, "operands")).map(decodeEventOperand),
        projection: decodeEventProjection(field(map, "projection")),
        cursor: map.has("cursor") ? asBytes(field(map, "cursor")) : null,
        pageSize: asOpt(map.get("page_size"), (entry) => asU32(entry)),
      };
    }
    case "time_window": {
      closedMap(map, ["op", "operand", "projection", "interval", "cursor", "page_size"]);
      return {
        op: "time_window",
        operand: decodeEventOperand(field(map, "operand")),
        projection: decodeEventProjection(field(map, "projection")),
        interval: decodeEventInterval(field(map, "interval")),
        cursor: map.has("cursor") ? asBytes(field(map, "cursor")) : null,
        pageSize: asOpt(map.get("page_size"), (entry) => asU32(entry)),
      };
    }
    default:
      throw new CborError("unknown EventOperator variant");
  }
}

export type EventProjection = { kind: "event_id" } | { kind: "value"; schemaType?: number | null };

function encodeEventProjection(value: EventProjection): Map<string, unknown> {
  switch (value.kind) {
    case "event_id":
      return new Map<string, unknown>([["kind", "event_id"]]);
    case "value":
      return new Map<string, unknown>([
        ["kind", "value"],
        ...optionalField("schema_type", value.schemaType, (entry) => entry),
      ]);
  }
}

function decodeEventProjection(value: unknown): EventProjection {
  const map = asMap(value);
  switch (field(map, "kind")) {
    case "event_id": {
      closedMap(map, ["kind"]);
      return { kind: "event_id" };
    }
    case "value": {
      closedMap(map, ["kind", "schema_type"]);
      return {
        kind: "value",
        schemaType: asOpt(map.get("schema_type"), (entry) => asU32(entry)),
      };
    }
    default:
      throw new CborError("unknown EventProjection variant");
  }
}

export type EventResult =
  | { status: "complete_page"; values: EventPageValue[]; nextCursor?: Uint8Array | null }
  | { status: "complete_count"; total: bigint; witnesses: EventWitness[]; moreWitnesses: boolean }
  | { status: "incomplete"; reason: EventIncompleteReason };

function encodeEventResult(value: EventResult): Map<string, unknown> {
  switch (value.status) {
    case "complete_page":
      return new Map<string, unknown>([
        ["status", "complete_page"],
        ["values", value.values.map(encodeEventPageValue)],
        ...optionalField("next_cursor", value.nextCursor, asBytes),
      ]);
    case "complete_count":
      return new Map<string, unknown>([
        ["status", "complete_count"],
        ["total", value.total],
        ["witnesses", value.witnesses.map(encodeEventWitness)],
        ["more_witnesses", value.moreWitnesses],
      ]);
    case "incomplete":
      return new Map<string, unknown>([
        ["status", "incomplete"],
        ["reason", value.reason],
      ]);
  }
}

function decodeEventResult(value: unknown): EventResult {
  const map = asMap(value);
  switch (field(map, "status")) {
    case "complete_page": {
      closedMap(map, ["status", "values", "next_cursor"]);
      return {
        status: "complete_page",
        values: asArray(field(map, "values")).map(decodeEventPageValue),
        nextCursor: map.has("next_cursor") ? asBytes(field(map, "next_cursor")) : null,
      };
    }
    case "complete_count": {
      closedMap(map, ["status", "total", "witnesses", "more_witnesses"]);
      return {
        status: "complete_count",
        total: asU64(field(map, "total")),
        witnesses: checkedEventWitnesses(asArray(field(map, "witnesses")).map(decodeEventWitness)),
        moreWitnesses: asBool(field(map, "more_witnesses")),
      };
    }
    case "incomplete": {
      closedMap(map, ["status", "reason"]);
      return {
        status: "incomplete",
        reason: asTextEnum(field(map, "reason"), eventIncompleteReasonValues),
      };
    }
    default:
      throw new CborError("unknown EventResult variant");
  }
}

export type EventIncompleteReason =
  | "work_budget_exhausted"
  | "deadline_exceeded"
  | "page_budget_exhausted";
const eventIncompleteReasonValues = [
  "work_budget_exhausted",
  "deadline_exceeded",
  "page_budget_exhausted",
] as const;

/** Most distinct results carried by a checked list. */
export const MAX_CHECKED_ROWS = 10;
/** Most distinct source memories cited across a checked result. */
export const MAX_CHECKED_SOURCES = 10;

const checkedStopValues = [
  "unbound",
  "binding_budget",
  "unavailable",
  "deadline",
  "row_budget",
  "work_budget",
  "frontier_budget",
  "page_budget",
  "source_unavailable",
  "unsupported_projection",
  "premise_unproven",
  "execution",
] as const;

export type CheckedStop = (typeof checkedStopValues)[number];

export type CheckedValue =
  | { kind: "claim"; value: ClaimValue }
  | { kind: "boolean"; value: boolean }
  | { kind: "statement"; value: StatementObjectWire };

export interface CheckedRow {
  value: CheckedValue;
  sources: bigint[];
}

export type CheckedAnswer =
  | { status: "value"; row: CheckedRow }
  | { status: "list"; rows: CheckedRow[] }
  | { status: "count"; count: bigint; sources: bigint[] }
  | { status: "absent" }
  | { status: "ambiguous" }
  | { status: "incomplete"; reason: CheckedStop };

function requireCheckedFinal(frame: RecallResponseFrame): void {
  if (!frame.isFinal || frame.eventResult != null) {
    throw new CborError("a checked answer belongs on a final non-event recall frame");
  }
}

function encodeCheckedValue(value: CheckedValue): Map<string, unknown> {
  switch (value.kind) {
    case "claim":
      return new Map<string, unknown>([
        ["kind", "claim"],
        ["value", encodeClaimValue(value.value)],
      ]);
    case "boolean":
      return new Map<string, unknown>([
        ["kind", "boolean"],
        ["value", asBool(value.value)],
      ]);
    case "statement":
      return new Map<string, unknown>([
        ["kind", "statement"],
        ["value", encodeStatementObject(value.value)],
      ]);
  }
}

function decodeCheckedValue(value: unknown): CheckedValue {
  const map = closedMap(value, ["kind", "value"]);
  const data = field(map, "value");
  switch (field(map, "kind")) {
    case "claim":
      return { kind: "claim", value: decodeClaimValue(data) };
    case "boolean":
      return { kind: "boolean", value: asBool(data) };
    case "statement":
      return { kind: "statement", value: decodeStatementObject(data) };
    default:
      throw new CborError("unknown CheckedValue variant");
  }
}

function checkedSources(value: unknown): bigint[] {
  return cappedArray(value, MAX_CHECKED_SOURCES).map(asU128);
}

function encodeCheckedRow(row: CheckedRow): Map<string, unknown> {
  return new Map<string, unknown>([
    ["value", encodeCheckedValue(row.value)],
    ["sources", checkedSources(row.sources)],
  ]);
}

function decodeCheckedRow(value: unknown): CheckedRow {
  const map = closedMap(value, ["value", "sources"]);
  return {
    value: decodeCheckedValue(field(map, "value")),
    sources: checkedSources(field(map, "sources")),
  };
}

function validateCheckedRows(rows: CheckedRow[]): void {
  cappedArray(rows, MAX_CHECKED_ROWS);
  if (rows.length === 0) throw new CborError("a checked list must carry at least one row");
  if (new Set(rows.flatMap((row) => row.sources)).size > MAX_CHECKED_SOURCES) {
    throw new CborError("a checked list cites too many distinct sources");
  }
}

function encodeCheckedAnswer(value: CheckedAnswer): Map<string, unknown> {
  switch (value.status) {
    case "value":
      return new Map<string, unknown>([
        ["status", "value"],
        ["row", encodeCheckedRow(value.row)],
      ]);
    case "list":
      validateCheckedRows(value.rows);
      return new Map<string, unknown>([
        ["status", "list"],
        ["rows", value.rows.map(encodeCheckedRow)],
      ]);
    case "count":
      return new Map<string, unknown>([
        ["status", "count"],
        ["count", asU64(value.count)],
        ["sources", checkedSources(value.sources)],
      ]);
    case "absent":
    case "ambiguous":
      return new Map<string, unknown>([["status", value.status]]);
    case "incomplete":
      return new Map<string, unknown>([
        ["status", "incomplete"],
        ["reason", asTextEnum(value.reason, checkedStopValues)],
      ]);
  }
}

function decodeCheckedAnswer(value: unknown): CheckedAnswer {
  const map = asMap(value);
  const status = field(map, "status");
  switch (status) {
    case "value":
      closedMap(map, ["status", "row"]);
      return { status, row: decodeCheckedRow(field(map, "row")) };
    case "list": {
      closedMap(map, ["status", "rows"]);
      const rows = cappedArray(field(map, "rows"), MAX_CHECKED_ROWS).map(decodeCheckedRow);
      validateCheckedRows(rows);
      return { status, rows };
    }
    case "count":
      closedMap(map, ["status", "count", "sources"]);
      return {
        status,
        count: asU64(field(map, "count")),
        sources: checkedSources(field(map, "sources")),
      };
    case "absent":
    case "ambiguous":
      closedMap(map, ["status"]);
      return { status };
    case "incomplete":
      closedMap(map, ["status", "reason"]);
      return { status, reason: asTextEnum(field(map, "reason"), checkedStopValues) };
    default:
      throw new CborError("unknown CheckedAnswer variant");
  }
}

export type EventValue =
  | { kind: "event_id"; eventId: Uint8Array }
  | { kind: "entity"; entityId: Uint8Array }
  | { kind: "scalar"; value: StatementValueWire };

function encodeEventValue(value: EventValue): Map<string, unknown> {
  switch (value.kind) {
    case "event_id":
      return new Map<string, unknown>([
        ["kind", "event_id"],
        ["event_id", asUuidBytes(value.eventId)],
      ]);
    case "entity":
      return new Map<string, unknown>([
        ["kind", "entity"],
        ["entity_id", asUuidBytes(value.entityId)],
      ]);
    case "scalar":
      return new Map<string, unknown>([
        ["kind", "scalar"],
        ["value", encodeStatementValue(value.value)],
      ]);
  }
}

function decodeEventValue(value: unknown): EventValue {
  const map = asMap(value);
  switch (field(map, "kind")) {
    case "event_id": {
      closedMap(map, ["kind", "event_id"]);
      return { kind: "event_id", eventId: asUuidBytes(field(map, "event_id")) };
    }
    case "entity": {
      closedMap(map, ["kind", "entity_id"]);
      return { kind: "entity", entityId: asUuidBytes(field(map, "entity_id")) };
    }
    case "scalar": {
      closedMap(map, ["kind", "value"]);
      return { kind: "scalar", value: decodeEventScalar(field(map, "value")) };
    }
    default:
      throw new CborError("unknown EventValue variant");
  }
}

export type RecallTraceSlot =
  | {
      kind: "subject";
      operand: number;
      direction?: EdgeDirectionWire | null;
      resolution: RecallTraceSlotResolution<Uint8Array>;
    }
  | { kind: "relation"; resolution: RecallTraceSlotResolution<number> }
  | { kind: "answer_type"; resolution: RecallTraceSlotResolution<number> }
  | { kind: "time"; resolution: RecallTraceSlotResolution<TraceTimeBounds> }
  | { kind: "shape"; resolution: RecallTraceSlotResolution<WantWire> };

function encodeRecallTraceSlot(value: RecallTraceSlot): Map<string, unknown> {
  switch (value.kind) {
    case "subject":
      return new Map<string, unknown>([
        ["kind", "subject"],
        ["operand", value.operand],
        ...optionalField("direction", value.direction, (entry) => entry),
        ["resolution", encodeRecallTraceSlotResolution(value.resolution, asUuidBytes)],
      ]);
    case "relation":
      return new Map<string, unknown>([
        ["kind", "relation"],
        ["resolution", encodeRecallTraceSlotResolution(value.resolution, (entry) => entry)],
      ]);
    case "answer_type":
      return new Map<string, unknown>([
        ["kind", "answer_type"],
        ["resolution", encodeRecallTraceSlotResolution(value.resolution, (entry) => entry)],
      ]);
    case "time":
      return new Map<string, unknown>([
        ["kind", "time"],
        [
          "resolution",
          encodeRecallTraceSlotResolution(value.resolution, (entry) =>
            encodeTraceTimeBounds(entry),
          ),
        ],
      ]);
    case "shape":
      return new Map<string, unknown>([
        ["kind", "shape"],
        ["resolution", encodeRecallTraceSlotResolution(value.resolution, (entry) => entry)],
      ]);
  }
}

function decodeRecallTraceSlot(value: unknown): RecallTraceSlot {
  const map = asMap(value);
  switch (field(map, "kind")) {
    case "subject": {
      return {
        kind: "subject",
        operand: asU32(field(map, "operand")),
        direction: asOpt(
          map.get("direction"),
          (entry) => asWireEnum(entry, EdgeDirectionWire) as EdgeDirectionWire,
        ),
        resolution: decodeRecallTraceSlotResolution(field(map, "resolution"), (entry) =>
          asUuidBytes(entry),
        ),
      };
    }
    case "relation": {
      return {
        kind: "relation",
        resolution: decodeRecallTraceSlotResolution(field(map, "resolution"), (entry) =>
          asU32(entry),
        ),
      };
    }
    case "answer_type": {
      return {
        kind: "answer_type",
        resolution: decodeRecallTraceSlotResolution(field(map, "resolution"), (entry) =>
          asU32(entry),
        ),
      };
    }
    case "time": {
      return {
        kind: "time",
        resolution: decodeRecallTraceSlotResolution(field(map, "resolution"), (entry) =>
          decodeTraceTimeBounds(entry),
        ),
      };
    }
    case "shape": {
      return {
        kind: "shape",
        resolution: decodeRecallTraceSlotResolution(
          field(map, "resolution"),
          (entry) => asWireEnum(entry, WantWire) as WantWire,
        ),
      };
    }
    default:
      throw new CborError("unknown RecallTraceSlot variant");
  }
}

export type RecallTraceSlotResolution<T> =
  | { status: "unknown" }
  | { status: "ambiguous"; matches: bigint }
  | { status: "resolved"; value: T };

function encodeRecallTraceSlotResolution<T>(
  value: RecallTraceSlotResolution<T>,
  encode: (value: T) => unknown,
): Map<string, unknown> {
  switch (value.status) {
    case "unknown":
      return new Map<string, unknown>([["status", "unknown"]]);
    case "ambiguous":
      return new Map<string, unknown>([
        ["status", "ambiguous"],
        ["matches", value.matches],
      ]);
    case "resolved":
      return new Map<string, unknown>([
        ["status", "resolved"],
        ["value", encode(value.value)],
      ]);
  }
}

function decodeRecallTraceSlotResolution<T>(
  value: unknown,
  decode: (value: unknown) => T,
): RecallTraceSlotResolution<T> {
  const map = asMap(value);
  switch (field(map, "status")) {
    case "unknown": {
      return { status: "unknown" };
    }
    case "ambiguous": {
      return { status: "ambiguous", matches: asU64(field(map, "matches")) };
    }
    case "resolved": {
      return { status: "resolved", value: decode(field(map, "value")) };
    }
    default:
      throw new CborError("unknown RecallTraceSlotResolution variant");
  }
}

const recallTraceClauseOccurrenceValues = ["required", "optional", "excluded"] as const;

function encodeRecallTraceClauseKind(value: RecallTraceClauseKind): Map<string, unknown> {
  switch (value.kind) {
    case "term":
      return new Map<string, unknown>([["kind", "term"]]);
    case "phrase":
      return new Map<string, unknown>([
        ["kind", "phrase"],
        ["slop", value.slop],
      ]);
    case "filter":
      return new Map<string, unknown>([["kind", "filter"]]);
  }
}

function decodeRecallTraceClauseKind(value: unknown): RecallTraceClauseKind {
  const map = asMap(value);
  switch (field(map, "kind")) {
    case "term": {
      return { kind: "term" };
    }
    case "phrase": {
      return { kind: "phrase", slop: asU32(field(map, "slop")) };
    }
    case "filter": {
      return { kind: "filter" };
    }
    default:
      throw new CborError("unknown RecallTraceClauseKind variant");
  }
}

const recallTraceLaneValues = [
  "semantic",
  "memory_lexical",
  "statement_lexical",
  "statement_vector",
  "hype",
  "statement_subject",
  "reverse_index",
  "typed_graph",
  "occurrence_walk",
  "coverage",
  "hydration",
] as const;

const recallTraceWorkValues = [
  "candidates",
  "posting_visits",
  "evidence_lookups",
  "decoded_citations",
  "edge_visits",
  "windows",
  "tokens",
] as const;

const recallTraceStatementBucketValues = [
  "facts",
  "occurrence_and_relationship_documents",
  "generated_questions",
] as const;

const recallTraceLexicalFallbackValues = [
  "no_reader",
  "search_failed",
  "query_rejected",
  "search_timed_out",
  "unproven_frontier",
  "records_frontier_unavailable",
  "wrong_generation",
  "ahead_of_records",
  "regressed",
  "malformed_hits",
  "inconsistent_covered_hit",
  "shortlist_limit",
  "missing_covered_match",
] as const;

const recallTraceStopValues = [
  "work_limit",
  "candidate_limit",
  "evidence_limit",
  "window_limit",
  "token_limit",
  "deadline",
  "cancelled",
] as const;

export type TraceEvidenceId =
  | { kind: "memory"; id: bigint }
  | { kind: "fact"; id: Uint8Array }
  | { kind: "event"; id: Uint8Array }
  | { kind: "episode"; id: Uint8Array };
function encodeTraceEvidenceId(value: TraceEvidenceId): Map<string, unknown> {
  return new Map<string, unknown>([[value.kind, value.id]]);
}
function decodeTraceEvidenceId(value: unknown): TraceEvidenceId {
  const [kind, id] = asTagged(value);
  switch (kind) {
    case "memory":
      return { kind, id: asU128(id) };
    case "fact":
    case "event":
    case "episode":
      return { kind, id: asUuidBytes(id) };
    default:
      throw new CborError("unknown evidence ID variant");
  }
}

const traceDocumentKindValues = ["occurrence", "relationship", "generated_question"] as const;

const recallTraceRefusalValues = [
  "unresolved_slot",
  "subject_mismatch",
  "relation_mismatch",
  "missing_evidence",
  "not_visible",
  "not_live",
  "outside_time",
  "duplicate",
  "work_limit",
  "deadline",
] as const;

function encodeRecallTraceAdmission(value: RecallTraceAdmission): Map<string, unknown> {
  switch (value.status) {
    case "admitted":
      return new Map<string, unknown>([["status", "admitted"]]);
    case "refused":
      return new Map<string, unknown>([
        ["status", "refused"],
        ["reason", value.reason],
      ]);
  }
}

function decodeRecallTraceAdmission(value: unknown): RecallTraceAdmission {
  const map = asMap(value);
  switch (field(map, "status")) {
    case "admitted": {
      return { status: "admitted" };
    }
    case "refused": {
      return {
        status: "refused",
        reason: asTextEnum(field(map, "reason"), recallTraceRefusalValues),
      };
    }
    default:
      throw new CborError("unknown RecallTraceAdmission variant");
  }
}

const recallTraceCoverageDecisionValues = [
  "adds_evidence",
  "fills_remaining_slot",
  "repeated_window",
  "no_new_evidence",
  "outside_limit",
  "unrenderable",
] as const;

const recallTraceHydrationOutcomeValues = [
  "returned",
  "trimmed_for_budget",
  "duplicate",
  "not_visible",
  "not_live",
  "missing",
  "deadline",
] as const;

export type InspectOccurrenceKind = "occurrence" | "state" | "preference" | "plan" | "attribute";
const inspectOccurrenceKindValues = [
  "occurrence",
  "state",
  "preference",
  "plan",
  "attribute",
] as const;

export type InspectOccurrenceRole =
  | "actor"
  | "participant"
  | "experiencer"
  | "recipient"
  | "patient"
  | "theme"
  | "origin"
  | "destination"
  | "beneficiary"
  | "instrument"
  | "place"
  | "occasion"
  | "reporter";
const inspectOccurrenceRoleValues = [
  "actor",
  "participant",
  "experiencer",
  "recipient",
  "patient",
  "theme",
  "origin",
  "destination",
  "beneficiary",
  "instrument",
  "place",
  "occasion",
  "reporter",
] as const;

export type InspectProjection =
  | "occurrences"
  | "relationships"
  | "posting_membership"
  | "reader_parity"
  | "neighbours"
  | "receipt";
const inspectProjectionValues = [
  "occurrences",
  "relationships",
  "posting_membership",
  "reader_parity",
  "neighbours",
  "receipt",
] as const;

export type InspectSieveReason =
  | "not_visible"
  | "not_live"
  | "missing_citation"
  | "unresolved"
  | "pending"
  | "unavailable"
  | "work_limit"
  | "row_limit"
  | "byte_limit"
  | "witness_limit";
const inspectSieveReasonValues = [
  "not_visible",
  "not_live",
  "missing_citation",
  "unresolved",
  "pending",
  "unavailable",
  "work_limit",
  "row_limit",
  "byte_limit",
  "witness_limit",
] as const;

const tracePostingFieldValues = [
  "body",
  "keyword",
  "memory_kind",
  "speaker",
  "session",
  "record_time",
  "event_time",
  "entity",
  "subject",
  "predicate",
  "object",
  "role",
  "question",
] as const;

const traceReadBackendValues = ["records", "native_postings", "tantivy"] as const;

export type InspectPostingKey =
  | { kind: "term"; field: TracePostingField; label: string }
  | { kind: "speaker" }
  | { kind: "entity"; field: TracePostingField; entityId: Uint8Array }
  | { kind: "predicate"; predicateId: number }
  | { kind: "role"; role: InspectOccurrenceRole; entityId: Uint8Array };

function encodeInspectPostingKey(value: InspectPostingKey): Map<string, unknown> {
  switch (value.kind) {
    case "term":
      return new Map<string, unknown>([
        ["kind", "term"],
        ["field", value.field],
        ["label", value.label],
      ]);
    case "speaker":
      return new Map<string, unknown>([["kind", "speaker"]]);
    case "entity":
      return new Map<string, unknown>([
        ["kind", "entity"],
        ["field", value.field],
        ["entity_id", asUuidBytes(value.entityId)],
      ]);
    case "predicate":
      return new Map<string, unknown>([
        ["kind", "predicate"],
        ["predicate_id", value.predicateId],
      ]);
    case "role":
      return new Map<string, unknown>([
        ["kind", "role"],
        ["role", value.role],
        ["entity_id", asUuidBytes(value.entityId)],
      ]);
  }
}

function decodeInspectPostingKey(value: unknown): InspectPostingKey {
  const map = asMap(value);
  switch (field(map, "kind")) {
    case "term": {
      return {
        kind: "term",
        field: asTextEnum(field(map, "field"), tracePostingFieldValues),
        label: asStr(field(map, "label")),
      };
    }
    case "speaker": {
      return { kind: "speaker" };
    }
    case "entity": {
      return {
        kind: "entity",
        field: asTextEnum(field(map, "field"), tracePostingFieldValues),
        entityId: asUuidBytes(field(map, "entity_id")),
      };
    }
    case "predicate": {
      return { kind: "predicate", predicateId: asU32(field(map, "predicate_id")) };
    }
    case "role": {
      return {
        kind: "role",
        role: asTextEnum(field(map, "role"), inspectOccurrenceRoleValues),
        entityId: asUuidBytes(field(map, "entity_id")),
      };
    }
    default:
      throw new CborError("unknown InspectPostingKey variant");
  }
}

export type InspectReaderState = "visible" | "pending" | "stale" | "missing" | "unavailable";
const inspectReaderStateValues = ["visible", "pending", "stale", "missing", "unavailable"] as const;

export type InspectReaderIndex =
  | "memory_text"
  | "statement_text"
  | "occurrences"
  | "facts"
  | "relationships";
const inspectReaderIndexValues = [
  "memory_text",
  "statement_text",
  "occurrences",
  "facts",
  "relationships",
] as const;

export type InspectNeighbourDirection = "previous" | "next";
const inspectNeighbourDirectionValues = ["previous", "next"] as const;

export type ExtractionAttemptStatus =
  | "pending"
  | "no_model_output"
  | "failed"
  | "incomplete"
  | "complete";
const extractionAttemptStatusValues = [
  "pending",
  "no_model_output",
  "failed",
  "incomplete",
  "complete",
] as const;

export type ExtractionStage = "parse" | "resolve" | "normalize" | "dedup" | "apply";
const extractionStageValues = ["parse", "resolve", "normalize", "dedup", "apply"] as const;

export type ExtractionDropReason =
  | "invalid_shape"
  | "invalid_role"
  | "invalid_quote"
  | "quote_absent"
  | "invalid_precision"
  | "invalid_question"
  | "unknown_entity"
  | "ambiguous_entity"
  | "unknown_predicate"
  | "invalid_value"
  | "duplicate"
  | "not_live"
  | "refused";
const extractionDropReasonValues = [
  "invalid_shape",
  "invalid_role",
  "invalid_quote",
  "quote_absent",
  "invalid_precision",
  "invalid_question",
  "unknown_entity",
  "ambiguous_entity",
  "unknown_predicate",
  "invalid_value",
  "duplicate",
  "not_live",
  "refused",
] as const;

export type ExtractionCandidateDisposition =
  | { status: "applied" }
  | { status: "dropped"; stage: ExtractionStage; reason: ExtractionDropReason };

function encodeExtractionCandidateDisposition(
  value: ExtractionCandidateDisposition,
): Map<string, unknown> {
  switch (value.status) {
    case "applied":
      return new Map<string, unknown>([["status", "applied"]]);
    case "dropped":
      return new Map<string, unknown>([
        ["status", "dropped"],
        ["stage", value.stage],
        ["reason", value.reason],
      ]);
  }
}

function decodeExtractionCandidateDisposition(value: unknown): ExtractionCandidateDisposition {
  const map = asMap(value);
  switch (field(map, "status")) {
    case "applied": {
      return { status: "applied" };
    }
    case "dropped": {
      return {
        status: "dropped",
        stage: asTextEnum(field(map, "stage"), extractionStageValues),
        reason: asTextEnum(field(map, "reason"), extractionDropReasonValues),
      };
    }
    default:
      throw new CborError("unknown ExtractionCandidateDisposition variant");
  }
}

export interface EventOperand {
  entityIds: Uint8Array[];
  predicateIds: number[];
}

function encodeEventOperand(value: EventOperand): Map<string, unknown> {
  return new Map<string, unknown>([
    ["entity_ids", distinctEventEntities(value.entityIds.map(asUuidBytes))],
    ["predicate_ids", distinctEventPredicates(value.predicateIds)],
  ]);
}

function decodeEventOperand(value: unknown): EventOperand {
  const map = closedMap(value, ["entity_ids", "predicate_ids"]);
  return {
    entityIds: distinctEventEntities(
      asArray(map.get("entity_ids") === undefined ? [] : field(map, "entity_ids")).map(asUuidBytes),
    ),
    predicateIds: distinctEventPredicates(
      asArray(map.get("predicate_ids") === undefined ? [] : field(map, "predicate_ids")).map(
        (entry) => asU32(entry),
      ),
    ),
  };
}

export interface EventPageValue {
  value: EventValue;
  witnesses: EventWitness[];
}

function encodeEventPageValue(value: EventPageValue): Map<string, unknown> {
  return new Map<string, unknown>([
    ["value", encodeEventValue(value.value)],
    ["witnesses", value.witnesses.map(encodeEventWitness)],
  ]);
}

function decodeEventPageValue(value: unknown): EventPageValue {
  const map = closedMap(value, ["value", "witnesses"]);
  const result: EventPageValue = {
    value: decodeEventValue(field(map, "value")),
    witnesses: checkedEventWitnesses(asArray(field(map, "witnesses")).map(decodeEventWitness)),
  };
  if (result.witnesses.length === 0) throw new CborError("an event page value requires a witness");
  return result;
}

export interface EventWitness {
  /** The packed `u128` memory id, as every other memory id. */
  memoryId: bigint;
  span: TraceSpan;
}

function encodeEventWitness(value: EventWitness): Map<string, unknown> {
  return new Map<string, unknown>([
    ["memory_id", value.memoryId],
    ["span", encodeTraceSpan(value.span)],
  ]);
}

function decodeEventWitness(value: unknown): EventWitness {
  const map = closedMap(value, ["memory_id", "span"]);
  return {
    memoryId: asU128(field(map, "memory_id")),
    span: decodeTraceSpan(field(map, "span")),
  };
}

export interface TraceSection<T> {
  observed: bigint;
  rows: T[];
  truncated: boolean;
}

function encodeTraceSection<T>(
  value: TraceSection<T>,
  encode: (value: T) => unknown,
): Map<string, unknown> {
  return new Map<string, unknown>([
    ["observed", value.observed],
    ["rows", value.rows.map(encode)],
    ["truncated", value.truncated],
  ]);
}

function decodeTraceSection<T>(value: unknown, decode: (value: unknown) => T): TraceSection<T> {
  const map = asMap(value);
  return {
    observed: asU64(field(map, "observed")),
    rows: asArray(field(map, "rows")).map(decode),
    truncated: asBool(field(map, "truncated")),
  };
}

function encodeTraceSpan(value: TraceSpan): Map<string, unknown> {
  return new Map<string, unknown>([
    ["start", value.start],
    ["end", value.end],
  ]);
}

function decodeTraceSpan(value: unknown): TraceSpan {
  const map = closedMap(value, ["start", "end"]);
  const result: TraceSpan = {
    start: asU32(field(map, "start")),
    end: asU32(field(map, "end")),
  };
  if (result.start >= result.end) throw new CborError("interval start must precede its end");
  return result;
}

export interface TraceCitation {
  memoryId: bigint;
  span: TraceSpan;
}

function encodeTraceCitation(value: TraceCitation): Map<string, unknown> {
  return new Map<string, unknown>([
    ["memory_id", value.memoryId],
    ["span", encodeTraceSpan(value.span)],
  ]);
}

function decodeTraceCitation(value: unknown): TraceCitation {
  const map = asMap(value);
  return {
    memoryId: asU128(field(map, "memory_id")),
    span: decodeTraceSpan(field(map, "span")),
  };
}

export interface RecallTraceIdentity {
  buildId: string;
  queryId: Uint8Array;
  namespaceId: Uint8Array;
  spaceId: Uint8Array;
  generationId: Uint8Array;
  recordsFrontier: bigint;
  overlay?: RecallTraceOverlay | null;
}

function encodeRecallTraceIdentity(value: RecallTraceIdentity): Map<string, unknown> {
  return new Map<string, unknown>([
    ["build_id", value.buildId],
    ["query_id", asUuidBytes(value.queryId)],
    ["namespace_id", asUuidBytes(value.namespaceId)],
    ["space_id", asUuidBytes(value.spaceId)],
    ["generation_id", asUuidBytes(value.generationId)],
    ["records_frontier", value.recordsFrontier],
    ...optionalField("overlay", value.overlay, encodeRecallTraceOverlay),
  ]);
}

function decodeRecallTraceIdentity(value: unknown): RecallTraceIdentity {
  const map = asMap(value);
  return {
    buildId: asStr(field(map, "build_id")),
    queryId: asUuidBytes(field(map, "query_id")),
    namespaceId: asUuidBytes(field(map, "namespace_id")),
    spaceId: asUuidBytes(field(map, "space_id")),
    generationId: asUuidBytes(field(map, "generation_id")),
    recordsFrontier: asU64(field(map, "records_frontier")),
    overlay: asOpt(map.get("overlay"), decodeRecallTraceOverlay),
  };
}

export interface RecallTraceOverlay {
  transactionId: Uint8Array;
  frontier: bigint;
}

function encodeRecallTraceOverlay(value: RecallTraceOverlay): Map<string, unknown> {
  return new Map<string, unknown>([
    ["transaction_id", asUuidBytes(value.transactionId)],
    ["frontier", value.frontier],
  ]);
}

function decodeRecallTraceOverlay(value: unknown): RecallTraceOverlay {
  const map = asMap(value);
  return {
    transactionId: asUuidBytes(field(map, "transaction_id")),
    frontier: asU64(field(map, "frontier")),
  };
}

export interface MultihopRecallTrace {
  identity: RecallTraceIdentity;
  slots?: TraceSection<RecallTraceSlot> | null;
  clauses?: TraceSection<RecallTraceClause> | null;
  lanes?: TraceSection<RecallTraceLaneBudget> | null;
  dispositions?: TraceSection<RecallTraceDisposition> | null;
  ranks?: TraceSection<RecallTraceRanks> | null;
  coverage?: TraceSection<RecallTraceCoverageRow> | null;
  hydration?: TraceSection<RecallTraceHydration> | null;
}

function encodeMultihopRecallTrace(value: MultihopRecallTrace): Map<string, unknown> {
  return new Map<string, unknown>([
    ["identity", encodeRecallTraceIdentity(value.identity)],
    ...optionalField("slots", value.slots, (entry) =>
      encodeTraceSection(entry, encodeRecallTraceSlot),
    ),
    ...optionalField("clauses", value.clauses, (entry) =>
      encodeTraceSection(entry, encodeRecallTraceClause),
    ),
    ...optionalField("lanes", value.lanes, (entry) =>
      encodeTraceSection(entry, encodeRecallTraceLaneBudget),
    ),
    ...optionalField("dispositions", value.dispositions, (entry) =>
      encodeTraceSection(entry, encodeRecallTraceDisposition),
    ),
    ...optionalField("ranks", value.ranks, (entry) =>
      encodeTraceSection(entry, encodeRecallTraceRanks),
    ),
    ...optionalField("coverage", value.coverage, (entry) =>
      encodeTraceSection(entry, encodeRecallTraceCoverageRow),
    ),
    ...optionalField("hydration", value.hydration, (entry) =>
      encodeTraceSection(entry, encodeRecallTraceHydration),
    ),
  ]);
}

function decodeMultihopRecallTrace(value: unknown): MultihopRecallTrace {
  const map = asMap(value);
  return {
    identity: decodeRecallTraceIdentity(field(map, "identity")),
    slots: asOpt(map.get("slots"), (entry) => decodeTraceSection(entry, decodeRecallTraceSlot)),
    clauses: asOpt(map.get("clauses"), (entry) =>
      decodeTraceSection(entry, decodeRecallTraceClause),
    ),
    lanes: asOpt(map.get("lanes"), (entry) =>
      decodeTraceSection(entry, decodeRecallTraceLaneBudget),
    ),
    dispositions: asOpt(map.get("dispositions"), (entry) =>
      decodeTraceSection(entry, decodeRecallTraceDisposition),
    ),
    ranks: asOpt(map.get("ranks"), (entry) => decodeTraceSection(entry, decodeRecallTraceRanks)),
    coverage: asOpt(map.get("coverage"), (entry) =>
      decodeTraceSection(entry, decodeRecallTraceCoverageRow),
    ),
    hydration: asOpt(map.get("hydration"), (entry) =>
      decodeTraceSection(entry, decodeRecallTraceHydration),
    ),
  };
}

export interface TraceTimeBounds {
  fromUnixNanos?: bigint | null;
  untilUnixNanos?: bigint | null;
}

function encodeTraceTimeBounds(value: TraceTimeBounds): Map<string, unknown> {
  return new Map<string, unknown>([
    ...optionalField("from_unix_nanos", value.fromUnixNanos, (entry) => entry),
    ...optionalField("until_unix_nanos", value.untilUnixNanos, (entry) => entry),
  ]);
}

function decodeTraceTimeBounds(value: unknown): TraceTimeBounds {
  const map = asMap(value);
  return {
    fromUnixNanos: asOpt(map.get("from_unix_nanos"), (entry) => asU64(entry)),
    untilUnixNanos: asOpt(map.get("until_unix_nanos"), (entry) => asU64(entry)),
  };
}

function encodeRecallTraceClause(value: RecallTraceClause): Map<string, unknown> {
  return new Map<string, unknown>([
    ["lane", value.lane],
    ["field", value.field],
    ["occurrence", value.occurrence],
    ["kind", encodeRecallTraceClauseKind(value.kind)],
    ...optionalField("label", value.label, (entry) => entry),
  ]);
}

function decodeRecallTraceClause(value: unknown): RecallTraceClause {
  const map = asMap(value);
  return {
    lane: asTextEnum(field(map, "lane"), recallTraceLaneValues),
    field: asTextEnum(field(map, "field"), tracePostingFieldValues),
    occurrence: asTextEnum(field(map, "occurrence"), recallTraceClauseOccurrenceValues),
    kind: decodeRecallTraceClauseKind(field(map, "kind")),
    label: asOpt(map.get("label"), asStr),
  };
}

function encodeRecallTraceLaneBudget(value: RecallTraceLaneBudget): Map<string, unknown> {
  return new Map<string, unknown>([
    ["lane", value.lane],
    ...optionalField("statement_bucket", value.statementBucket, (entry) => entry),
    ...optionalField("backend", value.backend, (entry) => entry),
    ...optionalField("lexical_fallback", value.lexicalFallback, (entry) => entry),
    ["work", value.work],
    ["ceiling", value.ceiling],
    ["consumed", value.consumed],
    ...optionalField("first_stop", value.firstStop, (entry) => entry),
  ]);
}

function decodeRecallTraceLaneBudget(value: unknown): RecallTraceLaneBudget {
  const map = asMap(value);
  return {
    lane: asTextEnum(field(map, "lane"), recallTraceLaneValues),
    statementBucket: asOpt(map.get("statement_bucket"), (entry) =>
      asTextEnum(entry, recallTraceStatementBucketValues),
    ),
    backend: asOpt(map.get("backend"), (entry) => asTextEnum(entry, traceReadBackendValues)),
    lexicalFallback: asOpt(map.get("lexical_fallback"), (entry) =>
      asTextEnum(entry, recallTraceLexicalFallbackValues),
    ),
    work: asTextEnum(field(map, "work"), recallTraceWorkValues),
    ceiling: asU64(field(map, "ceiling")),
    consumed: asU64(field(map, "consumed")),
    firstStop: asOpt(map.get("first_stop"), (entry) => asTextEnum(entry, recallTraceStopValues)),
  };
}

export interface RecallTraceDisposition {
  lane: RecallTraceLane;
  admission: RecallTraceAdmission;
  count: bigint;
  sourceMemoryId?: bigint | null;
  documentId?: Uint8Array | null;
  documentKind?: TraceDocumentKind | null;
  evidence?: TraceEvidenceId | null;
}

function encodeRecallTraceDisposition(value: RecallTraceDisposition): Map<string, unknown> {
  return new Map<string, unknown>([
    ["lane", value.lane],
    ["admission", encodeRecallTraceAdmission(value.admission)],
    ["count", value.count],
    ...optionalField("source_memory_id", value.sourceMemoryId, (entry) => entry),
    ...optionalField("document_id", value.documentId, asUuidBytes),
    ...optionalField("document_kind", value.documentKind, (entry) => entry),
    ...optionalField("evidence", value.evidence, encodeTraceEvidenceId),
  ]);
}

function decodeRecallTraceDisposition(value: unknown): RecallTraceDisposition {
  const map = asMap(value);
  return {
    lane: asTextEnum(field(map, "lane"), recallTraceLaneValues),
    admission: decodeRecallTraceAdmission(field(map, "admission")),
    count: asU64(field(map, "count")),
    sourceMemoryId: asOpt(map.get("source_memory_id"), (entry) => asU128(entry)),
    documentId: asOpt(map.get("document_id"), asUuidBytes),
    documentKind: asOpt(map.get("document_kind"), (entry) =>
      asTextEnum(entry, traceDocumentKindValues),
    ),
    evidence: asOpt(map.get("evidence"), decodeTraceEvidenceId),
  };
}

export interface RecallTraceRanks {
  memoryId: bigint;
  backend?: TraceReadBackend | null;
  lane?: RecallTraceLane | null;
  rawRank?: number | null;
  fusedRank?: number | null;
  weightedRank?: number | null;
}

function encodeRecallTraceRanks(value: RecallTraceRanks): Map<string, unknown> {
  return new Map<string, unknown>([
    ["memory_id", value.memoryId],
    ...optionalField("backend", value.backend, (entry) => entry),
    ...optionalField("lane", value.lane, (entry) => entry),
    ...optionalField("raw_rank", value.rawRank, (entry) => entry),
    ...optionalField("fused_rank", value.fusedRank, (entry) => entry),
    ...optionalField("weighted_rank", value.weightedRank, (entry) => entry),
  ]);
}

function decodeRecallTraceRanks(value: unknown): RecallTraceRanks {
  const map = asMap(value);
  return {
    memoryId: asU128(field(map, "memory_id")),
    backend: asOpt(map.get("backend"), (entry) => asTextEnum(entry, traceReadBackendValues)),
    lane: asOpt(map.get("lane"), (entry) => asTextEnum(entry, recallTraceLaneValues)),
    rawRank: asOpt(map.get("raw_rank"), (entry) => asU32(entry)),
    fusedRank: asOpt(map.get("fused_rank"), (entry) => asU32(entry)),
    weightedRank: asOpt(map.get("weighted_rank"), (entry) => asU32(entry)),
  };
}

export interface RecallTraceCoverageRow {
  memoryId: bigint;
  windowAnchorId: bigint;
  decision: RecallTraceCoverageDecision;
  newEvidence?: TraceSection<TraceEvidenceId> | null;
}

function encodeRecallTraceCoverageRow(value: RecallTraceCoverageRow): Map<string, unknown> {
  return new Map<string, unknown>([
    ["memory_id", value.memoryId],
    ["window_anchor_id", value.windowAnchorId],
    ["decision", value.decision],
    ...optionalField("new_evidence", value.newEvidence, (entry) =>
      encodeTraceSection(entry, encodeTraceEvidenceId),
    ),
  ]);
}

function decodeRecallTraceCoverageRow(value: unknown): RecallTraceCoverageRow {
  const map = asMap(value);
  return {
    memoryId: asU128(field(map, "memory_id")),
    windowAnchorId: asU128(field(map, "window_anchor_id")),
    decision: asTextEnum(field(map, "decision"), recallTraceCoverageDecisionValues),
    newEvidence: asOpt(map.get("new_evidence"), (entry) =>
      decodeTraceSection(entry, decodeTraceEvidenceId),
    ),
  };
}

export interface RecallTraceHydration {
  windowAnchorId: bigint;
  outcome: RecallTraceHydrationOutcome;
  tokensUsed: bigint;
  witnesses?: TraceSection<TraceCitation> | null;
}

function encodeRecallTraceHydration(value: RecallTraceHydration): Map<string, unknown> {
  return new Map<string, unknown>([
    ["window_anchor_id", value.windowAnchorId],
    ["outcome", value.outcome],
    ["tokens_used", value.tokensUsed],
    ...optionalField("witnesses", value.witnesses, (entry) =>
      encodeTraceSection(entry, encodeTraceCitation),
    ),
  ]);
}

function decodeRecallTraceHydration(value: unknown): RecallTraceHydration {
  const map = asMap(value);
  return {
    windowAnchorId: asU128(field(map, "window_anchor_id")),
    outcome: asTextEnum(field(map, "outcome"), recallTraceHydrationOutcomeValues),
    tokensUsed: asU64(field(map, "tokens_used")),
    witnesses: asOpt(map.get("witnesses"), (entry) =>
      decodeTraceSection(entry, decodeTraceCitation),
    ),
  };
}

export interface MemoryInspectDiagnostics {
  occurrences?: TraceSection<InspectOccurrence> | null;
  relationships?: TraceSection<InspectRelationshipDocument> | null;
  sieve?: TraceSection<InspectSieve> | null;
  postingMembership?: TraceSection<InspectPostingMembership> | null;
  readerParity?: TraceSection<InspectReaderParity> | null;
  neighbours?: TraceSection<InspectNeighbour> | null;
  /** Recent live timings for the inspected memory's source revision. */
  derivationTiming?: InspectDerivationTiming | null;
}

const derivationTimingStages = [
  "queue_wait",
  "segment",
  "detect",
  "hint_wait",
  "compose",
  "compose_first_byte",
  "locate_validate",
  "safety_net",
  "ground",
  "ordered_commit_wait",
  "admit_commit",
  "entity_resolution",
  "statement_indexing",
  "lexical_publication",
  "consolidation",
  "end_to_end",
] as const;

/** A write-time derivation stage whose latency Brain observes. */
export type DerivationTimingStage = (typeof derivationTimingStages)[number];

const derivationTimingOutcomes = [
  "skipped",
  "success",
  "cancelled",
  "deferred",
  "deadline",
  "failed",
] as const;

/** How an observed derivation stage ended. */
export type DerivationTimingOutcome = (typeof derivationTimingOutcomes)[number];

export interface InspectDerivationTiming {
  stages: InspectDerivationStage[];
  composeUsage?: InspectComposeUsage | null;
}

export interface InspectDerivationStage {
  stage: DerivationTimingStage;
  outcome: DerivationTimingOutcome;
  elapsedNs: bigint;
}

export interface InspectComposeUsage {
  input: bigint;
  cachedInput: bigint;
  output: bigint;
  reasoning: bigint;
}

function encodeInspectDerivationTiming(value: InspectDerivationTiming): Map<string, unknown> {
  return new Map<string, unknown>([
    [
      "stages",
      value.stages.map(
        (stage) =>
          new Map<string, unknown>([
            ["stage", stage.stage],
            ["outcome", stage.outcome],
            ["elapsed_ns", stage.elapsedNs],
          ]),
      ),
    ],
    ...optionalField(
      "compose_usage",
      value.composeUsage,
      (usage) =>
        new Map<string, unknown>([
          ["input", usage.input],
          ["cached_input", usage.cachedInput],
          ["output", usage.output],
          ["reasoning", usage.reasoning],
        ]),
    ),
  ]);
}

function decodeInspectDerivationTiming(value: unknown): InspectDerivationTiming {
  const map = asMap(value);
  return {
    stages: asArray(field(map, "stages")).map((entry) => {
      const stage = asMap(entry);
      return {
        stage: asTextEnum(field(stage, "stage"), derivationTimingStages),
        outcome: asTextEnum(field(stage, "outcome"), derivationTimingOutcomes),
        elapsedNs: asU64(field(stage, "elapsed_ns")),
      };
    }),
    composeUsage: asOpt(map.get("compose_usage"), (entry) => {
      const usage = asMap(entry);
      return {
        input: asU64(field(usage, "input")),
        cachedInput: asU64(field(usage, "cached_input")),
        output: asU64(field(usage, "output")),
        reasoning: asU64(field(usage, "reasoning")),
      };
    }),
  };
}

function encodeMemoryInspectDiagnostics(value: MemoryInspectDiagnostics): Map<string, unknown> {
  return new Map<string, unknown>([
    ...optionalField("occurrences", value.occurrences, (entry) =>
      encodeTraceSection(entry, encodeInspectOccurrence),
    ),
    ...optionalField("relationships", value.relationships, (entry) =>
      encodeTraceSection(entry, encodeInspectRelationshipDocument),
    ),
    ...optionalField("sieve", value.sieve, (entry) =>
      encodeTraceSection(entry, encodeInspectSieve),
    ),
    ...optionalField("posting_membership", value.postingMembership, (entry) =>
      encodeTraceSection(entry, encodeInspectPostingMembership),
    ),
    ...optionalField("reader_parity", value.readerParity, (entry) =>
      encodeTraceSection(entry, encodeInspectReaderParity),
    ),
    ...optionalField("neighbours", value.neighbours, (entry) =>
      encodeTraceSection(entry, encodeInspectNeighbour),
    ),
    ...optionalField("derivation_timing", value.derivationTiming, encodeInspectDerivationTiming),
  ]);
}

function decodeMemoryInspectDiagnostics(value: unknown): MemoryInspectDiagnostics {
  const map = asMap(value);
  return {
    occurrences: asOpt(map.get("occurrences"), (entry) =>
      decodeTraceSection(entry, decodeInspectOccurrence),
    ),
    relationships: asOpt(map.get("relationships"), (entry) =>
      decodeTraceSection(entry, decodeInspectRelationshipDocument),
    ),
    sieve: asOpt(map.get("sieve"), (entry) => decodeTraceSection(entry, decodeInspectSieve)),
    postingMembership: asOpt(map.get("posting_membership"), (entry) =>
      decodeTraceSection(entry, decodeInspectPostingMembership),
    ),
    readerParity: asOpt(map.get("reader_parity"), (entry) =>
      decodeTraceSection(entry, decodeInspectReaderParity),
    ),
    neighbours: asOpt(map.get("neighbours"), (entry) =>
      decodeTraceSection(entry, decodeInspectNeighbour),
    ),
    derivationTiming: asOpt(map.get("derivation_timing"), decodeInspectDerivationTiming),
  };
}

export interface TraceOccurrenceId {
  memoryId: bigint;
  localId: number;
}

function encodeTraceOccurrenceId(value: TraceOccurrenceId): Map<string, unknown> {
  return new Map<string, unknown>([
    ["memory_id", value.memoryId],
    ["local_id", value.localId],
  ]);
}

function decodeTraceOccurrenceId(value: unknown): TraceOccurrenceId {
  const map = asMap(value);
  return {
    memoryId: asU128(field(map, "memory_id")),
    localId: asU16(field(map, "local_id")),
  };
}

export interface InspectOccurrence {
  citation: TraceCitation;
  localId: number;
  canonicalId: TraceOccurrenceId;
  eventId?: Uint8Array | null;
  kind: InspectOccurrenceKind;
  predicateId?: number | null;
  createdAt?: CreatedAt | null;
  promotedAssertion?: PromotedAssertion | null;
  mentions?: TraceSection<InspectMention> | null;
}

function encodeInspectOccurrence(value: InspectOccurrence): Map<string, unknown> {
  return new Map<string, unknown>([
    ["citation", encodeTraceCitation(value.citation)],
    ["local_id", value.localId],
    ["canonical_id", encodeTraceOccurrenceId(value.canonicalId)],
    ...optionalField("event_id", value.eventId, asUuidBytes),
    ["kind", value.kind],
    ...optionalField("predicate_id", value.predicateId, (entry) => entry),
    ...optionalField("created_at", value.createdAt, encodeCreatedAt),
    ...optionalField("promoted_assertion", value.promotedAssertion, encodePromotedAssertion),
    ...optionalField("mentions", value.mentions, (entry) =>
      encodeTraceSection(entry, encodeInspectMention),
    ),
  ]);
}

function decodeInspectOccurrence(value: unknown): InspectOccurrence {
  const map = asMap(value);
  return {
    citation: decodeTraceCitation(field(map, "citation")),
    localId: asU16(field(map, "local_id")),
    canonicalId: decodeTraceOccurrenceId(field(map, "canonical_id")),
    eventId: asOpt(map.get("event_id"), asUuidBytes),
    kind: asTextEnum(field(map, "kind"), inspectOccurrenceKindValues),
    predicateId: asOpt(map.get("predicate_id"), (entry) => asU32(entry)),
    createdAt: asOpt(map.get("created_at"), decodeCreatedAt),
    promotedAssertion: asOpt(map.get("promoted_assertion"), decodePromotedAssertion),
    mentions: asOpt(map.get("mentions"), (entry) =>
      decodeTraceSection(entry, decodeInspectMention),
    ),
  };
}

export interface InspectMention {
  entityId: Uint8Array;
  role: InspectOccurrenceRole;
  span: TraceSpan;
  extractorId?: number | null;
}

function encodeInspectMention(value: InspectMention): Map<string, unknown> {
  return new Map<string, unknown>([
    ["entity_id", asUuidBytes(value.entityId)],
    ["role", value.role],
    ["span", encodeTraceSpan(value.span)],
    ...optionalField("extractor_id", value.extractorId, (entry) => entry),
  ]);
}

function decodeInspectMention(value: unknown): InspectMention {
  const map = asMap(value);
  return {
    entityId: asUuidBytes(field(map, "entity_id")),
    role: asTextEnum(field(map, "role"), inspectOccurrenceRoleValues),
    span: decodeTraceSpan(field(map, "span")),
    extractorId: asOpt(map.get("extractor_id"), (entry) => asU32(entry)),
  };
}

export interface InspectRelationshipDocument {
  documentId: Uint8Array;
  citation: TraceCitation;
  subjectId: Uint8Array;
  predicateId: number;
  objectId: Uint8Array;
  polarity: AssertionPolarity;
  modality: AssertionModality;
  recurrence: Recurrence;
  promotedAssertion?: PromotedAssertion | null;
}

function encodeInspectRelationshipDocument(
  value: InspectRelationshipDocument,
): Map<string, unknown> {
  return new Map<string, unknown>([
    ["document_id", asUuidBytes(value.documentId)],
    ["citation", encodeTraceCitation(value.citation)],
    ["subject_id", asUuidBytes(value.subjectId)],
    ["predicate_id", value.predicateId],
    ["object_id", asUuidBytes(value.objectId)],
    ["polarity", value.polarity],
    ["modality", value.modality],
    ["recurrence", value.recurrence],
    ...optionalField("promoted_assertion", value.promotedAssertion, encodePromotedAssertion),
  ]);
}

function decodeInspectRelationshipDocument(value: unknown): InspectRelationshipDocument {
  const map = asMap(value);
  return {
    documentId: asUuidBytes(field(map, "document_id")),
    citation: decodeTraceCitation(field(map, "citation")),
    subjectId: asUuidBytes(field(map, "subject_id")),
    predicateId: asU32(field(map, "predicate_id")),
    objectId: asUuidBytes(field(map, "object_id")),
    polarity: asTextEnum(field(map, "polarity"), assertionPolarities),
    modality: asTextEnum(field(map, "modality"), assertionModalities),
    recurrence: asTextEnum(field(map, "recurrence"), recurrences),
    promotedAssertion: asOpt(map.get("promoted_assertion"), decodePromotedAssertion),
  };
}

export interface InspectSieve {
  projection: InspectProjection;
  reason: InspectSieveReason;
  count: bigint;
}

function encodeInspectSieve(value: InspectSieve): Map<string, unknown> {
  return new Map<string, unknown>([
    ["projection", value.projection],
    ["reason", value.reason],
    ["count", value.count],
  ]);
}

function decodeInspectSieve(value: unknown): InspectSieve {
  const map = asMap(value);
  return {
    projection: asTextEnum(field(map, "projection"), inspectProjectionValues),
    reason: asTextEnum(field(map, "reason"), inspectSieveReasonValues),
    count: asU64(field(map, "count")),
  };
}

export interface InspectPostingMembership {
  backend: TraceReadBackend;
  key: InspectPostingKey;
  citation: TraceCitation;
  present: boolean;
  termFrequency?: number | null;
}

function encodeInspectPostingMembership(value: InspectPostingMembership): Map<string, unknown> {
  return new Map<string, unknown>([
    ["backend", value.backend],
    ["key", encodeInspectPostingKey(value.key)],
    ["citation", encodeTraceCitation(value.citation)],
    ["present", value.present],
    ...optionalField("term_frequency", value.termFrequency, (entry) => entry),
  ]);
}

function decodeInspectPostingMembership(value: unknown): InspectPostingMembership {
  const map = asMap(value);
  return {
    backend: asTextEnum(field(map, "backend"), traceReadBackendValues),
    key: decodeInspectPostingKey(field(map, "key")),
    citation: decodeTraceCitation(field(map, "citation")),
    present: asBool(field(map, "present")),
    termFrequency: asOpt(map.get("term_frequency"), (entry) => asU32(entry)),
  };
}

export interface InspectReaderParity {
  backend: TraceReadBackend;
  index: InspectReaderIndex;
  state: InspectReaderState;
  generationId: Uint8Array;
  recordsFrontier: bigint;
  readerGenerationId?: Uint8Array | null;
  readerFrontier?: bigint | null;
}

function encodeInspectReaderParity(value: InspectReaderParity): Map<string, unknown> {
  return new Map<string, unknown>([
    ["backend", value.backend],
    ["index", value.index],
    ["state", value.state],
    ["generation_id", asUuidBytes(value.generationId)],
    ["records_frontier", value.recordsFrontier],
    ...optionalField("reader_generation_id", value.readerGenerationId, (entry) =>
      asUuidBytes(entry),
    ),
    ...optionalField("reader_frontier", value.readerFrontier, (entry) => entry),
  ]);
}

function decodeInspectReaderParity(value: unknown): InspectReaderParity {
  const map = asMap(value);
  return {
    backend: asTextEnum(field(map, "backend"), traceReadBackendValues),
    index: asTextEnum(field(map, "index"), inspectReaderIndexValues),
    state: asTextEnum(field(map, "state"), inspectReaderStateValues),
    generationId: asUuidBytes(field(map, "generation_id")),
    recordsFrontier: asU64(field(map, "records_frontier")),
    readerGenerationId: asOpt(map.get("reader_generation_id"), asUuidBytes),
    readerFrontier: asOpt(map.get("reader_frontier"), (entry) => asU64(entry)),
  };
}

export interface InspectNeighbour {
  direction: InspectNeighbourDirection;
  sessionId: bigint;
  citation: TraceCitation;
}

function encodeInspectNeighbour(value: InspectNeighbour): Map<string, unknown> {
  return new Map<string, unknown>([
    ["direction", value.direction],
    ["session_id", value.sessionId],
    ["citation", encodeTraceCitation(value.citation)],
  ]);
}

function decodeInspectNeighbour(value: unknown): InspectNeighbour {
  const map = asMap(value);
  return {
    direction: asTextEnum(field(map, "direction"), inspectNeighbourDirectionValues),
    sessionId: asU64(field(map, "session_id")),
    citation: decodeTraceCitation(field(map, "citation")),
  };
}

export interface ExtractionReceiptView {
  status: ExtractionAttemptStatus;
  overflowCount?: bigint | null;
  stageTotals?: TraceSection<ExtractionStageTotal> | null;
  candidates?: TraceSection<ExtractionCandidateView> | null;
}

export function encodeExtractionReceiptView(value: ExtractionReceiptView): Map<string, unknown> {
  return new Map<string, unknown>([
    ["status", value.status],
    ...optionalField("overflow_count", value.overflowCount, (entry) => entry),
    ...optionalField("stage_totals", value.stageTotals, (entry) =>
      encodeTraceSection(entry, encodeExtractionStageTotal),
    ),
    ...optionalField("candidates", value.candidates, (entry) =>
      encodeTraceSection(entry, encodeExtractionCandidateView),
    ),
  ]);
}

export function decodeExtractionReceiptView(value: unknown): ExtractionReceiptView {
  const map = asMap(value);
  return {
    status: asTextEnum(field(map, "status"), extractionAttemptStatusValues),
    overflowCount: asOpt(map.get("overflow_count"), (entry) => asU64(entry)),
    stageTotals: asOpt(map.get("stage_totals"), (entry) =>
      decodeTraceSection(entry, decodeExtractionStageTotal),
    ),
    candidates: asOpt(map.get("candidates"), (entry) =>
      decodeTraceSection(entry, decodeExtractionCandidateView),
    ),
  };
}

export interface ExtractionStageTotal {
  stage: ExtractionStage;
  examined: bigint;
  dropped: bigint;
}

function encodeExtractionStageTotal(value: ExtractionStageTotal): Map<string, unknown> {
  return new Map<string, unknown>([
    ["stage", value.stage],
    ["examined", value.examined],
    ["dropped", value.dropped],
  ]);
}

function decodeExtractionStageTotal(value: unknown): ExtractionStageTotal {
  const map = asMap(value);
  return {
    stage: asTextEnum(field(map, "stage"), extractionStageValues),
    examined: asU64(field(map, "examined")),
    dropped: asU64(field(map, "dropped")),
  };
}

export interface ExtractionCandidateView {
  candidateId: Uint8Array;
  disposition: ExtractionCandidateDisposition;
}

function encodeExtractionCandidateView(value: ExtractionCandidateView): Map<string, unknown> {
  return new Map<string, unknown>([
    ["candidate_id", asUuidBytes(value.candidateId)],
    ["disposition", encodeExtractionCandidateDisposition(value.disposition)],
  ]);
}

function decodeExtractionCandidateView(value: unknown): ExtractionCandidateView {
  const map = asMap(value);
  return {
    candidateId: asUuidBytes(field(map, "candidate_id")),
    disposition: decodeExtractionCandidateDisposition(field(map, "disposition")),
  };
}

export interface EventInterval {
  startUnixNanos: bigint;
  endUnixNanos: bigint;
}

function encodeEventInterval(value: EventInterval): Map<string, unknown> {
  return new Map<string, unknown>([
    ["start_unix_nanos", value.startUnixNanos],
    ["end_unix_nanos", value.endUnixNanos],
  ]);
}

function decodeEventInterval(value: unknown): EventInterval {
  const map = closedMap(value, ["start_unix_nanos", "end_unix_nanos"]);
  const result: EventInterval = {
    startUnixNanos: asU64(field(map, "start_unix_nanos")),
    endUnixNanos: asU64(field(map, "end_unix_nanos")),
  };
  if (result.startUnixNanos >= result.endUnixNanos)
    throw new CborError("interval start must precede its end");
  return result;
}
