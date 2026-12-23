import { CborError, fromCbor, fromCborPrefix, toCbor } from "./cbor.js";
import { Opcode } from "./opcode.js";
import { currentContext } from "../otel.js";

export interface TraceContext {
  traceparent: string;
  tracestate?: string;
}

export interface CallOptions {
  idempotencyKey?: Uint8Array;
  traceContext?: TraceContext;
  clientRequestId?: string;
  timeoutMs?: number;
}

export type ReceiptOutcome = { kind: "ok" } | { kind: "refused" | "failed"; code: number };

export interface ProviderUsage {
  model: string;
  calls: bigint;
  promptTokens?: bigint;
  completionTokens?: bigint;
}

export interface Receipt {
  op: number;
  namespace?: Uint8Array;
  space?: Uint8Array;
  serverRequestId: bigint;
  replayed: boolean;
  stagesUs: ReadonlyMap<number, bigint>;
  totalUs: bigint;
  memoriesRead?: bigint;
  memoriesWritten?: bigint;
  rowsScanned?: bigint;
  bytesRead?: bigint;
  bytesWritten?: bigint;
  providerCalls?: bigint;
  embedTokens?: bigint;
  cacheHits?: bigint;
  cacheMisses?: bigint;
  providerUsage?: readonly ProviderUsage[];
  schemaVersion?: bigint;
  schemaDecl?: { kind: number; id: bigint };
  outcome: ReceiptOutcome;
}

export interface ResponseEnvelope {
  serverRequestId: bigint;
  receipt: Receipt;
  traceId?: Uint8Array;
}

export interface Answered<T> extends ResponseEnvelope {
  value: T;
}

const mutating = new Set<number>([
  Opcode.EncodeReq,
  Opcode.EncodeVectorDirectReq,
  Opcode.ForgetReq,
  Opcode.MemorySupersedeReq,
  Opcode.RestoreReq,
  Opcode.ReextractReq,
  Opcode.LinkReq,
  Opcode.UnlinkReq,
  Opcode.MemoryFeedbackReq,
  Opcode.MaterializeProceduralReq,
  Opcode.EntityCreateReq,
  Opcode.EntityUpdateReq,
  Opcode.EntityRenameReq,
  Opcode.EntityMergeReq,
  Opcode.EntityUnmergeReq,
  Opcode.EntityTombstoneReq,
  Opcode.StatementCreateReq,
  Opcode.StatementSupersedeReq,
  Opcode.StatementTombstoneReq,
  Opcode.StatementRetractReq,
  Opcode.StatementResolveConflictReq,
  Opcode.StatementVoidReq,
  Opcode.StatementRetierReq,
  Opcode.RelationCreateReq,
  Opcode.RelationSupersedeReq,
  Opcode.RelationTombstoneReq,
  Opcode.SchemaUploadReq,
  Opcode.SchemaReplaceReq,
  Opcode.SchemaDropReq,
  Opcode.AdminApproveMergeReq,
  Opcode.AdminRejectMergeReq,
  Opcode.TxnBegin,
  Opcode.TxnCommit,
  Opcode.TxnAbort,
  Opcode.SpaceCreateReq,
  Opcode.SpaceDeleteReq,
  Opcode.SessionCreateReq,
  Opcode.SessionDeleteReq,
  Opcode.LlmCredentialPutReq,
  Opcode.LlmCredentialDeleteReq,
  Opcode.EmbedCredentialPutReq,
  Opcode.EmbedCredentialDeleteReq,
]);

function isMutating(opcode: number, body: Uint8Array): boolean {
  return (
    mutating.has(opcode) ||
    (opcode === Opcode.EntityResolveReq &&
      metadataMap(fromCbor(body, true)).get("allow_create") === true)
  );
}

/** Check replay eligibility using the metadata sent on the wire. */
export function canRetryOverload(opcode: number, payload: Uint8Array): boolean {
  try {
    const { options, body } = decodeRequest(payload);
    return options.idempotencyKey !== undefined || !isMutating(opcode, body);
  } catch (error) {
    if (error instanceof CborError) return false;
    throw error;
  }
}

export function encodeRequest(opcode: number, body: Uint8Array, options: CallOptions): Uint8Array {
  const fields = new Map<string, unknown>();
  const trace = options.traceContext ?? currentContext();
  if (trace !== undefined) {
    if (!isTraceParent(trace.traceparent)) {
      throw new CborError("traceparent must contain 55 ASCII characters");
    }
    const context = new Map([["traceparent", trace.traceparent]]);
    if (trace.tracestate !== undefined) {
      if (new TextEncoder().encode(trace.tracestate).length > 512) {
        throw new CborError("tracestate exceeds 512 bytes");
      }
      context.set("tracestate", trace.tracestate);
    }
    fields.set("trace_context", context);
  }
  const timeoutMs =
    options.timeoutMs === undefined ? undefined : validateTimeoutMs(options.timeoutMs);
  const writes = isMutating(opcode, body);
  const key =
    options.idempotencyKey ?? (writes ? crypto.getRandomValues(new Uint8Array(16)) : undefined);
  if (key !== undefined) fields.set("idempotency_key", id(key));
  if (options.clientRequestId !== undefined) {
    fields.set("client_request_id", validateClientRequestId(options.clientRequestId));
  }
  if (timeoutMs !== undefined) fields.set("timeout_ms", timeoutMs);
  return prefixBody(toCbor(fields), body);
}

function validateTimeoutMs(value: unknown): number {
  if (typeof value !== "number" || !Number.isInteger(value) || value < 1 || value > 0xffffffff) {
    throw new CborError("timeout_ms must be an integer from 1 to 4294967295");
  }
  return value;
}

function validateClientRequestId(value: unknown): string {
  if (
    typeof value !== "string" ||
    value.length === 0 ||
    new TextEncoder().encode(value).length > 128
  ) {
    throw new CborError("client_request_id must contain 1 to 128 UTF-8 bytes");
  }
  return value;
}

function isTraceParent(value: string): boolean {
  if (value.length !== 55) return false;
  for (let i = 0; i < value.length; i++) {
    if (value.charCodeAt(i) > 0x7f) return false;
  }
  return true;
}

function prefixBody(prefix: Uint8Array, body: Uint8Array): Uint8Array {
  const payload = new Uint8Array(prefix.length + body.length);
  payload.set(prefix);
  payload.set(body, prefix.length);
  return payload;
}

function metadataMap(value: unknown): Map<unknown, unknown> {
  if (!(value instanceof Map)) throw new CborError("expected metadata map");
  return value;
}

function id(value: unknown): Uint8Array {
  if (!(value instanceof Uint8Array) || value.length !== 16) {
    throw new CborError("expected a 16-byte identifier");
  }
  return value;
}

/** A server request id from its 16 big-endian wire bytes. */
export function requestId(value: unknown): bigint {
  let packed = 0n;
  for (const byte of id(value)) packed = (packed << 8n) | BigInt(byte);
  return packed;
}

function uint(value: unknown, maximum = 0xffff_ffff_ffff_ffffn): bigint {
  if (typeof value === "number" && Number.isSafeInteger(value)) value = BigInt(value);
  if (typeof value !== "bigint" || value < 0n || value > maximum) {
    throw new CborError("expected an unsigned metadata integer");
  }
  return value;
}

const optionalNumbers = {
  memories_read: "memoriesRead",
  memories_written: "memoriesWritten",
  rows_scanned: "rowsScanned",
  bytes_read: "bytesRead",
  bytes_written: "bytesWritten",
  provider_calls: "providerCalls",
  embed_tokens: "embedTokens",
  cache_hits: "cacheHits",
  cache_misses: "cacheMisses",
  schema_version: "schemaVersion",
} as const;

export function decodeReceipt(value: unknown): Receipt {
  const fields = metadataMap(value);
  const outcomeFields = metadataMap(fields.get("outcome"));
  const kind = outcomeFields.get("kind");
  if (kind !== "ok" && kind !== "failed" && kind !== "refused") {
    throw new CborError("invalid receipt outcome");
  }
  const outcome: ReceiptOutcome =
    kind === "ok" ? { kind } : { kind, code: Number(uint(outcomeFields.get("code"), 65535n)) };
  const replayed = fields.get("replayed");
  if (typeof replayed !== "boolean") throw new CborError("invalid receipt replay flag");
  const stagesUs = new Map<number, bigint>();
  for (const [stage, micros] of metadataMap(fields.get("stages_us"))) {
    stagesUs.set(Number(uint(stage, 11n)), uint(micros));
  }
  const receipt: Receipt = {
    op: Number(uint(fields.get("op"), 65535n)),
    serverRequestId: requestId(fields.get("server_request_id")),
    replayed,
    stagesUs,
    totalUs: uint(fields.get("total_us")),
    outcome,
  };
  for (const [wire, publicName] of Object.entries(optionalNumbers)) {
    if (fields.has(wire)) receipt[publicName] = uint(fields.get(wire));
  }
  for (const name of ["namespace", "space"] as const) {
    if (fields.has(name)) receipt[name] = id(fields.get(name));
  }
  if (fields.has("schema_decl")) {
    const schema = metadataMap(fields.get("schema_decl"));
    const schemaKind = Number(uint(schema.get("kind"), 3n));
    if (schemaKind === 0) throw new CborError("invalid schema declaration kind");
    receipt.schemaDecl = { kind: schemaKind, id: uint(schema.get("id")) };
  }
  if (fields.has("provider_usage")) {
    const usage = fields.get("provider_usage");
    if (!Array.isArray(usage) || usage.length < 1 || usage.length > 4)
      throw new CborError("invalid provider usage");
    receipt.providerUsage = usage.map((entryValue: unknown) => {
      const provider = metadataMap(entryValue);
      const model = provider.get("model");
      if (typeof model !== "string") throw new CborError("invalid receipt model");
      const entry: ProviderUsage = { model, calls: uint(provider.get("calls")) };
      if (provider.has("prompt_tokens")) entry.promptTokens = uint(provider.get("prompt_tokens"));
      if (provider.has("completion_tokens"))
        entry.completionTokens = uint(provider.get("completion_tokens"));
      return entry;
    });
  }
  return receipt;
}

export function decodeResponse(payload: Uint8Array): {
  envelope: ResponseEnvelope;
  body: Uint8Array;
} {
  const { value, consumed } = fromCborPrefix(payload, true);
  const fields = metadataMap(value);
  const envelope: ResponseEnvelope = {
    serverRequestId: requestId(fields.get("server_request_id")),
    receipt: decodeReceipt(fields.get("receipt")),
  };
  if (fields.has("trace_id")) envelope.traceId = id(fields.get("trace_id"));
  return { envelope, body: payload.subarray(consumed) };
}

export function decodeAnswered<T>(
  payload: Uint8Array,
  decode: (body: Uint8Array) => T,
): Answered<T> {
  const { envelope, body } = decodeResponse(payload);
  return { ...envelope, value: decode(body) };
}

export function decodeRequest(payload: Uint8Array): { options: CallOptions; body: Uint8Array } {
  const { value, consumed } = fromCborPrefix(payload, true);
  const fields = metadataMap(value);
  const options: CallOptions = {};
  if (fields.has("trace_context")) {
    const trace = metadataMap(fields.get("trace_context"));
    const parent = trace.get("traceparent");
    const state = trace.get("tracestate");
    if (typeof parent !== "string" || !isTraceParent(parent)) {
      throw new CborError("traceparent must contain 55 ASCII characters");
    }
    options.traceContext = { traceparent: parent };
    if (trace.has("tracestate")) {
      if (typeof state !== "string" || new TextEncoder().encode(state).length > 512) {
        throw new CborError("invalid tracestate");
      }
      options.traceContext.tracestate = state;
    }
  }
  if (fields.has("idempotency_key")) options.idempotencyKey = id(fields.get("idempotency_key"));
  if (fields.has("client_request_id")) {
    options.clientRequestId = validateClientRequestId(fields.get("client_request_id"));
  }
  const timeoutMs = fields.get("timeout_ms");
  if (fields.has("timeout_ms") && timeoutMs !== null) {
    options.timeoutMs = validateTimeoutMs(timeoutMs);
  }
  return { options, body: payload.subarray(consumed) };
}

/** A server request id's 16 big-endian wire bytes. */
export function packedRequestId(value: bigint): Uint8Array {
  if (value < 0n || value >= 1n << 128n) throw new CborError("request id outside u128");
  const bytes = new Uint8Array(16);
  for (let index = 15; index >= 0; index -= 1) {
    bytes[index] = Number(value & 255n);
    value >>= 8n;
  }
  return bytes;
}

/** A receipt's wire map, in wire field order. */
export function encodeReceipt(receipt: Receipt): Map<string, unknown> {
  const fields = new Map<string, unknown>([["op", receipt.op]]);
  if (receipt.namespace !== undefined) fields.set("namespace", id(receipt.namespace));
  if (receipt.space !== undefined) fields.set("space", id(receipt.space));
  fields.set("server_request_id", packedRequestId(receipt.serverRequestId));
  fields.set("replayed", receipt.replayed);
  fields.set("stages_us", new Map([...receipt.stagesUs].sort(([a], [b]) => a - b)));
  fields.set("total_us", receipt.totalUs);
  for (const [name, property] of Object.entries(optionalNumbers)) {
    if (name === "schema_version") continue;
    const value = receipt[property];
    if (value !== undefined) fields.set(name, value);
  }
  if (receipt.providerUsage?.length) {
    fields.set(
      "provider_usage",
      receipt.providerUsage.map((item) => {
        const model = new Map<string, unknown>([
          ["model", item.model],
          ["calls", item.calls],
        ]);
        if (item.promptTokens !== undefined) model.set("prompt_tokens", item.promptTokens);
        if (item.completionTokens !== undefined)
          model.set("completion_tokens", item.completionTokens);
        return model;
      }),
    );
  }
  if (receipt.schemaVersion !== undefined) fields.set("schema_version", receipt.schemaVersion);
  if (receipt.schemaDecl !== undefined)
    fields.set(
      "schema_decl",
      new Map<string, unknown>([
        ["kind", receipt.schemaDecl.kind],
        ["id", receipt.schemaDecl.id],
      ]),
    );
  const outcome = new Map<string, unknown>([["kind", receipt.outcome.kind]]);
  if ("code" in receipt.outcome) outcome.set("code", receipt.outcome.code);
  fields.set("outcome", outcome);
  return fields;
}

export function encodeResponse(
  envelope: ResponseEnvelope,
  body: Uint8Array = new Uint8Array(),
): Uint8Array {
  const response = new Map<string, unknown>([
    ["server_request_id", packedRequestId(envelope.serverRequestId)],
    ["receipt", encodeReceipt(envelope.receipt)],
  ]);
  if (envelope.traceId !== undefined) response.set("trace_id", id(envelope.traceId));
  return prefixBody(toCbor(response), body);
}
