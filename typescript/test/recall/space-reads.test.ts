import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";

import { fromCbor, toCbor } from "../../src/wire/cbor.js";
import {
  decodeRecallResponse,
  encodeRecallResponse,
  RecallTraceCoverage,
  RecallTraceReadStrategy,
  RecallTraceRetrieverStatus,
  type RecallTraceSpaceRead,
} from "../../src/wire/types.js";

const corpus = readFileSync(
  new URL("../../../conformance/corpus/resp_recall_trace.bin", import.meta.url),
);

function spaceReads(): RecallTraceSpaceRead[] {
  return [
    {
      space: new Uint8Array(16).fill(7),
      tip: { frames: 2n, rows: 300n },
      coverage: RecallTraceCoverage.Behind,
      strategy: RecallTraceReadStrategy.Rescore,
      framesOpened: 2n,
      rowsScored: 298n,
      rowsDroppedDead: 2n,
      hits: 3n,
      latencyMicros: (1n << 64n) - 1n,
    },
    {
      space: new Uint8Array(16).fill(8),
      tip: null,
      coverage: RecallTraceCoverage.Covered,
      strategy: RecallTraceReadStrategy.SharedHnsw,
      framesOpened: null,
      rowsScored: null,
      rowsDroppedDead: null,
      hits: 0n,
      latencyMicros: 80n,
    },
  ];
}

interface RawSpaceRead {
  space: number[];
  coverage: number;
  strategy: number;
}

interface RawFrame {
  trace: {
    space_reads?: RawSpaceRead[];
    retrievers: { status: number }[];
  };
}

// The reader returns objects; the encoder's value model requires Maps.
function rawFrame(wire: Uint8Array): RawFrame {
  return fromCbor(wire) as RawFrame;
}

function toMaps(value: unknown): unknown {
  if (value instanceof Uint8Array) return value;
  if (Array.isArray(value)) return value.map(toMaps);
  if (value !== null && typeof value === "object") {
    return new Map(Object.entries(value).map(([k, v]): [string, unknown] => [k, toMaps(v)]));
  }
  return value;
}

describe("recall space reads", () => {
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
    expect(raw.trace.space_reads![0]!.space).toEqual(Array(16).fill(7));
    expect(Object.keys(raw.trace).slice(0, 3)).toEqual([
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
      "rows_scored",
      "rows_dropped_dead",
      "hits",
      "latency_micros",
    ]);
  });

  it.each([false, true])("decodes absent or empty space_reads (present=%s)", (present) => {
    const raw = rawFrame(corpus);
    if (present) raw.trace.space_reads = [];
    else delete raw.trace.space_reads;
    expect(decodeRecallResponse(toCbor(toMaps(raw))).trace!.spaceReads).toEqual([]);
  });

  it.each(["coverage", "strategy"] as const)("maps an unknown %s to Unknown", (field) => {
    const frame = decodeRecallResponse(corpus);
    frame.trace!.spaceReads = spaceReads();
    const raw = rawFrame(encodeRecallResponse(frame));
    raw.trace.space_reads![0]![field] = 42;
    raw.trace.retrievers[0]!.status = 42;
    const decoded = decodeRecallResponse(toCbor(toMaps(raw)));
    expect(decoded.trace!.retrievers[0]!.status).toBe(RecallTraceRetrieverStatus.Unknown);
    expect(decoded.trace!.spaceReads[0]![field]).toBe(255);
    expect(decodeRecallResponse(encodeRecallResponse(decoded)).trace!.spaceReads[0]![field]).toBe(
      255,
    );
  });

  it.each([0, 1, 2, 3, 255])("round trips coverage discriminant %s", (value) => {
    const frame = decodeRecallResponse(corpus);
    frame.trace!.spaceReads = spaceReads();
    frame.trace!.spaceReads[0]!.coverage = value;
    expect(decodeRecallResponse(encodeRecallResponse(frame)).trace!.spaceReads[0]!.coverage).toBe(
      value,
    );
  });

  it.each([0, 1, 2, 3, 4, 255])("round trips strategy discriminant %s", (value) => {
    const frame = decodeRecallResponse(corpus);
    frame.trace!.spaceReads = spaceReads();
    frame.trace!.spaceReads[0]!.strategy = value;
    expect(decodeRecallResponse(encodeRecallResponse(frame)).trace!.spaceReads[0]!.strategy).toBe(
      value,
    );
  });
});
