/**
 * A memory's thread link is its own edge kind: `ContinuedBy` is 9 among the
 * memory edge kinds and 13 among graph export edges (`4 + 9`), labelled
 * `continued_by`. The sets are closed; the next discriminant is refused.
 */

import { describe, expect, it } from "vitest";

import { f32, fromCbor, toCbor } from "../../src/wire/cbor.js";
import {
  EdgeDirectionWire,
  EdgeKindWire,
  GraphEdgeKindWire,
  decodeGraphFetchResponse,
  decodeLink,
  decodeMemoryInspectResponse,
  encodeGraphFetchResponse,
  encodeLink,
  encodeMemoryInspectResponse,
} from "../../src/wire/types.js";
import { readBin } from "../common/_corpus.js";

type CborMap = Map<string, unknown>;

/** `resp_memory_inspect`, without its assertion pages, holding one link of
 * wire kind `kind`. */
function inspectWithLink(kind: number): Uint8Array {
  const raw = fromCbor(readBin("resp_memory_inspect"), true) as CborMap;
  raw.delete("assertion_inspect");
  raw.set(
    "links",
    new Map<string, unknown>([
      [
        "rows",
        [
          new Map<string, unknown>([
            ["kind", kind],
            ["direction", EdgeDirectionWire.Outgoing],
            ["peer", 7n],
            ["weight", f32(1)],
            ["created_at_unix_nanos", 1_700_000_000_000_000_000n],
            ["annotation", null],
          ]),
        ],
      ],
      ["total", 1],
      ["truncated", false],
    ]),
  );
  return toCbor(raw);
}

function graphFrameWithEdge(kind: number, label: string): Uint8Array {
  return toCbor(
    new Map<string, unknown>([
      ["nodes", []],
      [
        "edges",
        [
          new Map<string, unknown>([
            ["from_id", new Uint8Array(16).fill(1)],
            ["to_id", new Uint8Array(16).fill(2)],
            ["kind", kind],
            ["label", label],
          ]),
        ],
      ],
      ["next_cursor", []],
      ["is_final", true],
    ]),
  );
}

describe("continued_by edges", () => {
  it("names the thread link 9 among memory edge kinds and 13 among graph edges", () => {
    expect(EdgeKindWire.ContinuedBy).toBe(9);
    expect(GraphEdgeKindWire.ContinuedBy).toBe(13);
    expect(GraphEdgeKindWire.ContinuedBy).toBe(4 + EdgeKindWire.ContinuedBy);
  });

  it("an inspected memory reads a continued_by link and refuses the next kind", () => {
    const decoded = decodeMemoryInspectResponse(inspectWithLink(9));
    expect(decoded.links.rows[0]?.kind).toBe(EdgeKindWire.ContinuedBy);
    expect(decodeMemoryInspectResponse(encodeMemoryInspectResponse(decoded))).toEqual(decoded);
    expect(() => decodeMemoryInspectResponse(inspectWithLink(10))).toThrow(
      "unknown enum discriminant: 10",
    );
  });

  it("a graph export reads a continued_by edge and refuses the next kind", () => {
    const bytes = graphFrameWithEdge(13, "continued_by");
    const frame = decodeGraphFetchResponse(bytes);
    expect(frame.edges[0]).toMatchObject({
      kind: GraphEdgeKindWire.ContinuedBy,
      label: "continued_by",
    });
    expect(encodeGraphFetchResponse(frame)).toEqual(bytes);
    expect(() => decodeGraphFetchResponse(graphFrameWithEdge(14, "next"))).toThrow(
      "unknown enum discriminant: 14",
    );
  });

  it("a link request carries the continued_by kind", () => {
    const request = {
      source: 1n << 16n,
      target: 2n << 16n,
      kind: EdgeKindWire.ContinuedBy,
      weight: 1,
      txnId: null,
    };
    expect(decodeLink(encodeLink(request))).toMatchObject({ kind: 9 });
  });
});
