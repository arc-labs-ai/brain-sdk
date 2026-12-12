import { decodeReceipt, type Receipt } from "../wire/envelope.js";

const stages = [
  "queue",
  "admit",
  "route",
  "embed",
  "plan",
  "retrieve",
  "rank",
  "wal",
  "apply",
  "index",
  "execute",
  "respond",
];

/**
 * The name the edge gives a receipt stage in JSON (`stages_us` keys), for the
 * stage index a decoded {@link Receipt} keys `stagesUs` by.
 */
export function receiptStageName(index: number): string | undefined {
  return stages[index];
}

export interface HttpMetadata {
  serverRequestId?: bigint;
  receipt?: Receipt;
}

export function parseRequestId(value: string | null): bigint | undefined {
  return value !== null && /^[0-9a-f]{32}$/.test(value) ? BigInt(`0x${value}`) : undefined;
}

function map(value: unknown): Map<string, unknown> {
  if (value === null || typeof value !== "object" || Array.isArray(value)) {
    throw new Error("expected receipt object");
  }
  return new Map(Object.entries(value));
}

function hexBytes(value: unknown, uuid = false): Uint8Array {
  const pattern = uuid ? /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/ : /^[0-9a-f]{32}$/;
  if (typeof value !== "string" || !pattern.test(value))
    throw new Error("invalid receipt identifier");
  const hex = value.replaceAll("-", "");
  return Uint8Array.from({ length: 16 }, (_, i) =>
    Number.parseInt(hex.slice(i * 2, i * 2 + 2), 16),
  );
}

export function parseReceipt(value: unknown): Receipt {
  const receipt = map(value);
  receipt.set("server_request_id", hexBytes(receipt.get("server_request_id")));
  for (const name of ["namespace", "space"]) {
    if (receipt.has(name)) receipt.set(name, hexBytes(receipt.get(name), true));
  }
  receipt.set(
    "stages_us",
    new Map(
      Array.from(map(receipt.get("stages_us")), ([name, micros]) => [stages.indexOf(name), micros]),
    ),
  );
  receipt.set("outcome", map(receipt.get("outcome")));
  if (receipt.has("schema_decl")) receipt.set("schema_decl", map(receipt.get("schema_decl")));
  const providers = receipt.get("provider_usage");
  if (Array.isArray(providers)) receipt.set("provider_usage", providers.map(map));
  return decodeReceipt(receipt);
}
