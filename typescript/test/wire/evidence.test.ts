/**
 * Statement and relation evidence is `{"Inline": [id, ...]}`: the 16-byte ids
 * of the source memories, each a CBOR byte string. The engine reads no other
 * form.
 */
import { describe, expect, it } from "vitest";

import { f32, fromCbor, toCbor } from "../../src/wire/cbor.js";
import { decodeStatementCreate, encodeStatementCreate } from "../../src/wire/types.js";

describe("statement evidence", () => {
  const statement = (evidence: unknown) =>
    new Map<string, unknown>([
      ["kind", "Fact"],
      ["subject", new Uint8Array(16).fill(1)],
      ["predicate", "p"],
      ["object", new Map([["EntityRef", new Uint8Array(16).fill(2)]])],
      ["confidence", f32(0.5)],
      ["evidence", evidence],
      ["extractor_id", 1],
      ["valid_from_unix_nanos", 0],
      ["valid_to_unix_nanos", 0],
      ["event_at_unix_nanos", 0],
      ["schema_version", 0],
      ["session_id", 0],
    ]);
  const memory = new Uint8Array(16).fill(3);

  it("is Inline memory ids, each a 16-byte byte string", () => {
    const decoded = decodeStatementCreate(toCbor(statement(new Map([["Inline", [memory]]]))));
    expect(decoded.evidence).toEqual({ kind: "Inline", ids: [memory] });
    expect(fromCbor(encodeStatementCreate(decoded), true)).toEqual(
      fromCbor(toCbor(statement(new Map([["Inline", [memory]]]))), true),
    );
  });

  it("refuses any form but Inline", () => {
    for (const evidence of [
      new Map([["Overflow", memory]]),
      new Map<string, unknown>([
        ["Inline", [memory]],
        ["Overflow", memory],
      ]),
      new Map([["Inline", [Array.from(memory)]]]),
      new Map([["Inline", [memory.slice(0, 15)]]]),
    ]) {
      expect(() => decodeStatementCreate(toCbor(statement(evidence)))).toThrow();
    }
  });
});
