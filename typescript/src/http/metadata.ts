import type {
  HttpProviderUsage,
  HttpReceipt,
  HttpReceiptOutcome,
  SchemaDeclKind,
} from "./types.js";

export interface HttpMetadata {
  serverRequestId?: bigint;
  receipt?: HttpReceipt;
}

export function parseRequestId(value: string | null): bigint | undefined {
  return value !== null && /^[0-9a-f]{32}$/.test(value) ? BigInt(`0x${value}`) : undefined;
}

function object(value: unknown, what: string): Record<string, unknown> {
  if (value === null || typeof value !== "object" || Array.isArray(value)) {
    throw new Error(`expected ${what} object`);
  }
  return value as Record<string, unknown>;
}

function count(value: unknown, field: string): number {
  if (typeof value === "number" && Number.isInteger(value) && value >= 0) return value;
  if (typeof value === "bigint" && value >= 0n) return Number(value);
  throw new Error(`receipt ${field} must be a non-negative integer`);
}

function text(value: unknown, field: string): string {
  if (typeof value !== "string") throw new Error(`receipt ${field} must be a string`);
  return value;
}

const COUNTERS = [
  ["memories_read", "memoriesRead"],
  ["memories_written", "memoriesWritten"],
  ["rows_scanned", "rowsScanned"],
  ["bytes_read", "bytesRead"],
  ["bytes_written", "bytesWritten"],
  ["provider_calls", "providerCalls"],
  ["embed_tokens", "embedTokens"],
  ["cache_hits", "cacheHits"],
  ["cache_misses", "cacheMisses"],
  ["schema_version", "schemaVersion"],
] as const;

const SCHEMA_DECL_KINDS: ReadonlySet<string> = new Set([
  "entity_type",
  "predicate",
  "relation_type",
]);

function outcome(value: unknown): HttpReceiptOutcome {
  const o = object(value, "receipt outcome");
  switch (o.kind) {
    case "ok":
      return { kind: "ok" };
    case "refused":
    case "failed":
      return { kind: o.kind, code: text(o.code, "outcome.code") };
    default:
      return { kind: "unknown" };
  }
}

/** Read a receipt from the snake_case JSON object the edge sends. */
export function parseReceipt(value: unknown): HttpReceipt {
  const r = object(value, "receipt");
  const serverRequestId = text(r.server_request_id, "server_request_id");
  if (!/^[0-9a-f]{32}$/.test(serverRequestId)) {
    throw new Error("receipt server_request_id must be 32 lowercase hex digits");
  }
  const stagesUs: Record<string, number> = {};
  for (const [stage, micros] of Object.entries(object(r.stages_us, "receipt stages_us"))) {
    stagesUs[stage] = count(micros, `stages_us.${stage}`);
  }
  const receipt: HttpReceipt = {
    op: text(r.op, "op"),
    serverRequestId,
    replayed: r.replayed === true,
    stagesUs,
    totalUs: count(r.total_us, "total_us"),
    providerUsage: [],
    outcome: outcome(r.outcome),
  };
  for (const [wire, field] of COUNTERS) {
    if (r[wire] !== undefined && r[wire] !== null) receipt[field] = count(r[wire], wire);
  }
  if (Array.isArray(r.provider_usage)) {
    receipt.providerUsage = r.provider_usage.map((entry) => {
      const u = object(entry, "provider_usage");
      const usage: HttpProviderUsage = {
        model: text(u.model, "provider_usage.model"),
        calls: count(u.calls, "provider_usage.calls"),
      };
      if (u.prompt_tokens !== undefined && u.prompt_tokens !== null) {
        usage.promptTokens = count(u.prompt_tokens, "provider_usage.prompt_tokens");
      }
      if (u.completion_tokens !== undefined && u.completion_tokens !== null) {
        usage.completionTokens = count(u.completion_tokens, "provider_usage.completion_tokens");
      }
      return usage;
    });
  }
  if (r.schema_decl !== undefined && r.schema_decl !== null) {
    const d = object(r.schema_decl, "schema_decl");
    const kind = text(d.kind, "schema_decl.kind");
    receipt.schemaDecl = {
      kind: SCHEMA_DECL_KINDS.has(kind) ? (kind as SchemaDeclKind) : "unknown",
      id: count(d.id, "schema_decl.id"),
    };
  }
  return receipt;
}
