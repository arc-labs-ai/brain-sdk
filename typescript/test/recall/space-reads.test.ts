import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";

import { readBin } from "../common/_corpus.js";
import { CborFloat, fromCbor, toCbor } from "../../src/wire/cbor.js";
import {
  decodeRecallResponse,
  encodeRecallResponse,
  RecallTraceCoverage,
  RecallTraceReadStrategy,
  type RecallTraceSpaceRead,
  RecallTraceVectorPath,
  RecallTraceVectorRegime,
} from "../../src/wire/types.js";

const corpus = readBin("resp_recall_trace");

function spaceReads(): RecallTraceSpaceRead[] {
  return [
    {
      space: new Uint8Array(16).fill(7),
      tip: { frames: 2n, rows: 300n },
      coverage: RecallTraceCoverage.Behind,
      strategy: RecallTraceReadStrategy.Rescore,
      framesOpened: 2n,
      rowsVisited: 300n,
      rowsScored: 298n,
      rowsDroppedDead: 2n,
      hits: 3n,
      latencyMicros: (1n << 64n) - 1n,
      planned: {
        path: RecallTraceVectorPath.ExactBounded,
        regime: RecallTraceVectorRegime.OverMatches,
        ef: null,
        rows: 300n,
        estimateMicros: 9000n,
        shareMicros: 4000n,
        indexWanted: true,
      },
    },
    {
      space: new Uint8Array(16).fill(8),
      tip: null,
      coverage: RecallTraceCoverage.Covered,
      strategy: RecallTraceReadStrategy.SharedHnsw,
      framesOpened: null,
      rowsVisited: null,
      rowsScored: null,
      rowsDroppedDead: null,
      hits: 0n,
      latencyMicros: 80n,
      planned: null,
    },
  ];
}

interface RawSpaceRead {
  space: Uint8Array;
  coverage: number;
  strategy: number;
}

interface RawFrame {
  trace: {
    space_reads?: RawSpaceRead[];
    occurrence: { cap: string | null };
    retrievers: { status: number }[];
  };
}

// The reader returns objects; the encoder's value model requires Maps.
function rawFrame(wire: Uint8Array): RawFrame {
  return fromCbor(wire) as RawFrame;
}

function toMaps(value: unknown): unknown {
  if (value instanceof Uint8Array || value instanceof CborFloat) return value;
  if (Array.isArray(value)) return value.map(toMaps);
  if (value !== null && typeof value === "object") {
    return new Map(Object.entries(value).map(([k, v]): [string, unknown] => [k, toMaps(v)]));
  }
  return value;
}

describe("recall space reads", () => {
  it("decodes occurrence counters and rejects unknown caps", () => {
    expect(decodeRecallResponse(corpus).trace?.occurrence).toMatchObject({
      seeds: 2,
      admissions: 1,
      reached: 3,
      visited: 9,
      cap: "peers",
    });
    const raw = rawFrame(corpus);
    raw.trace.occurrence.cap = "unknown";
    expect(() => decodeRecallResponse(toCbor(toMaps(raw)))).toThrow("unknown occurrence cap");
  });

  it("round trips two attributed spaces, null counters, and full-width u64s", () => {
    const frame = decodeRecallResponse(corpus);
    frame.trace!.spaceReads = spaceReads();
    frame.trace!.spaceReads[0]!.tip = { frames: (1n << 64n) - 1n, rows: (1n << 53n) + 1n };
    const wire = encodeRecallResponse(frame);
    const decoded = decodeRecallResponse(wire);
    expect(decoded.trace!.spaceReads).toEqual(frame.trace!.spaceReads);
    expect(decoded.trace!.spaceReads.map((r) => r.space)).toEqual([
      new Uint8Array(16).fill(7),
      new Uint8Array(16).fill(8),
    ]);
    expect(encodeRecallResponse(decoded)).toEqual(wire);
    const raw = rawFrame(wire);
    expect(raw.trace.space_reads![0]!.space).toEqual(new Uint8Array(16).fill(7));
    expect(Object.keys(raw.trace).slice(0, 4)).toEqual([
      "occurrence",
      "retrievers",
      "space_reads",
      "filter_chain",
    ]);
    expect(Object.keys(raw.trace.space_reads![0]!)).toEqual([
      "space",
      "tip",
      "coverage",
      "strategy",
      "frames_opened",
      "rows_visited",
      "rows_scored",
      "rows_dropped_dead",
      "hits",
      "latency_micros",
      "planned",
    ]);
  });

  it.each([false, true])("requires space_reads (present=%s)", (present) => {
    const raw = rawFrame(corpus);
    if (present) raw.trace.space_reads = [];
    else delete raw.trace.space_reads;
    const bytes = toCbor(toMaps(raw));
    if (present) expect(decodeRecallResponse(bytes).trace!.spaceReads).toEqual([]);
    else expect(() => decodeRecallResponse(bytes)).toThrow();
  });

  it.each(["coverage", "strategy"] as const)("rejects an unknown %s", (field) => {
    const frame = decodeRecallResponse(corpus);
    frame.trace!.spaceReads = spaceReads();
    const raw = rawFrame(encodeRecallResponse(frame));
    raw.trace.space_reads![0]![field] = 42;
    expect(() => decodeRecallResponse(toCbor(toMaps(raw)))).toThrow();
  });

  it("round trips every engine coverage discriminant", () => {
    const manifest = JSON.parse(
      readFileSync(new URL("../../../conformance/protocol.json", import.meta.url), "utf8"),
    );
    const frame = decodeRecallResponse(corpus);
    frame.trace!.spaceReads = spaceReads();
    const raw = rawFrame(encodeRecallResponse(frame));
    for (const { name, discriminant } of manifest.enums.RecallTraceCoverage.variants) {
      expect(RecallTraceCoverage[discriminant]).toBe(name);
      raw.trace.space_reads![0]!.coverage = discriminant;
      const decoded = decodeRecallResponse(toCbor(toMaps(raw)));
      expect(decoded.trace!.spaceReads[0]!.coverage).toBe(discriminant);
      expect(rawFrame(encodeRecallResponse(decoded)).trace.space_reads![0]!.coverage).toBe(
        discriminant,
      );
    }
  });

  it.each([0, 1, 2, 3, 4])("round trips strategy discriminant %s", (value) => {
    const frame = decodeRecallResponse(corpus);
    frame.trace!.spaceReads = spaceReads();
    frame.trace!.spaceReads[0]!.strategy = value;
    expect(decodeRecallResponse(encodeRecallResponse(frame)).trace!.spaceReads[0]!.strategy).toBe(
      value,
    );
  });
});
