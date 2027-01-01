/**
 * The recall degradation markers and the planned access path and regime of a
 * space read, as brain-db declares them: every engine discriminant decodes to its
 * named member and re-encodes to the same integer, and a discriminant the
 * engine does not declare is refused.
 */

import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";

import { CborFloat, fromCbor, toCbor } from "../../src/wire/cbor.js";
import { decodeResponse } from "../../src/wire/envelope.js";
import {
  decodeRecallResponse,
  encodeRecallResponse,
  RankedItemKindWire,
  RecallDegradedWire,
  RecallTraceCoverage,
  RecallTraceDropReason,
  RecallTraceIvfCacheTemperature,
  RecallTraceReadStrategy,
  type RecallTraceSpaceRead,
  type RecallTraceVectorPlan,
  RecallTraceVectorPath,
  RecallTraceVectorRegime,
  recallAnswerFromFrames,
} from "../../src/wire/types.js";
import { readBin } from "../common/_corpus.js";

interface ManifestEnum {
  variants: { name: string; discriminant: number }[];
}

const manifest = JSON.parse(
  readFileSync(new URL("../../../conformance/protocol.json", import.meta.url), "utf8"),
) as { enums: Record<string, ManifestEnum> };

const degradedCorpus = readBin("resp_recall_semantic_unavailable");
const traceCorpus = readBin("resp_recall_trace");

function toMaps(value: unknown): unknown {
  if (value instanceof Uint8Array || value instanceof CborFloat) return value;
  if (Array.isArray(value)) return value.map(toMaps);
  if (value !== null && typeof value === "object") {
    return new Map(Object.entries(value).map(([k, v]): [string, unknown] => [k, toMaps(v)]));
  }
  return value;
}

type Raw = Record<string, unknown>;

function raw(wire: Uint8Array): Raw {
  return fromCbor(wire) as Raw;
}

function rewire(frame: Raw): Uint8Array {
  return toCbor(toMaps(frame));
}

function plan(
  path: RecallTraceVectorPath,
  regime: RecallTraceVectorRegime = RecallTraceVectorRegime.Unfiltered,
): RecallTraceVectorPlan {
  return {
    path,
    regime,
    ef: path === RecallTraceVectorPath.Ann ? 0xffff_ffff : null,
    rows: 300n,
    estimateMicros: 9000n,
    shareMicros: path === RecallTraceVectorPath.Exact ? null : 4000n,
    indexWanted: path === RecallTraceVectorPath.ExactBounded,
  };
}

function spaceRead(planned: RecallTraceVectorPlan | null): RecallTraceSpaceRead {
  return {
    space: new Uint8Array(16).fill(5),
    tip: { frames: 1n, rows: 300n },
    coverage: RecallTraceCoverage.Covered,
    strategy: RecallTraceReadStrategy.Rescore,
    framesOpened: 1n,
    rowsVisited: 300n,
    rowsScored: 298n,
    rowsDroppedDead: 2n,
    hits: 4n,
    latencyMicros: 120n,
    planned,
  };
}

/** The raw first space read of a trace frame carrying `planned`. */
function rawWithPlan(planned: RecallTraceVectorPlan | null): Raw {
  const frame = decodeRecallResponse(traceCorpus);
  frame.trace!.spaceReads = [spaceRead(planned)];
  return raw(encodeRecallResponse(frame));
}

function ivfBody(): Uint8Array {
  const wire = new Uint8Array(
    readFileSync(
      new URL("../../../conformance/recall-ivf/resp_recall_trace_ivf.bin", import.meta.url),
    ),
  );
  return decodeResponse(wire).body;
}

function firstRead(frame: Raw): Raw {
  return ((frame.trace as Raw).space_reads as Raw[])[0]!;
}

describe("recall degraded markers", () => {
  it("names every engine marker with its discriminant", () => {
    const variants = manifest.enums.RecallDegradedWire!.variants;
    expect(variants.map((v) => v.name)).toContain("SemanticPartial");
    for (const { name, discriminant } of variants) {
      expect(RecallDegradedWire[discriminant]).toBe(name);
    }
    expect(RecallDegradedWire.SemanticPartial).toBe(2);
    expect(RecallDegradedWire.SemanticApproximate).toBe(3);
    expect(RecallDegradedWire.SlotsPartial).toBe(4);
  });

  it.each([
    RecallDegradedWire.SemanticUnavailable,
    RecallDegradedWire.GraphWalk,
    RecallDegradedWire.SemanticPartial,
    RecallDegradedWire.SemanticApproximate,
    RecallDegradedWire.SlotsPartial,
  ])("decodes and re-encodes degraded %s", (code) => {
    const frame = raw(degradedCorpus);
    frame.degraded = code;
    const decoded = decodeRecallResponse(rewire(frame));
    expect(decoded.degraded).toBe(code);
    expect(recallAnswerFromFrames([decoded]).degraded).toBe(code);
    expect(raw(encodeRecallResponse(decoded)).degraded).toBe(code);
  });

  it.each([5, 255])("refuses degraded %s", (code) => {
    const frame = raw(degradedCorpus);
    frame.degraded = code;
    expect(() => decodeRecallResponse(rewire(frame))).toThrow("unknown enum discriminant");
  });
});

describe("planned space read", () => {
  it("names every engine path with its discriminant", () => {
    const variants = manifest.enums.RecallTraceVectorPath!.variants;
    expect(variants).toHaveLength(4);
    for (const { name, discriminant } of variants) {
      expect(RecallTraceVectorPath[discriminant]).toBe(name);
    }
  });

  it.each([
    RecallTraceVectorPath.Exact,
    RecallTraceVectorPath.Ann,
    RecallTraceVectorPath.ExactBounded,
  ])("decodes and re-encodes a read planned on path %s", (path) => {
    const frame = rawWithPlan(plan(path));
    const read = firstRead(frame);
    expect(read.rows_visited).toBe(300);
    expect((read.planned as Raw).path).toBe(path);
    const decoded = decodeRecallResponse(rewire(frame));
    expect(decoded.trace!.spaceReads).toEqual([spaceRead(plan(path))]);
    expect(encodeRecallResponse(decoded)).toEqual(rewire(frame));
  });

  it("writes the engine's key order, with null for an absent value", () => {
    const read = firstRead(rawWithPlan(plan(RecallTraceVectorPath.Exact)));
    expect(Object.keys(read).slice(4, 6)).toEqual(["frames_opened", "rows_visited"]);
    expect(Object.keys(read).at(-1)).toBe("planned");
    expect(Object.keys(read.planned as Raw)).toEqual([
      "path",
      "regime",
      "ef",
      "rows",
      "estimate_micros",
      "share_micros",
      "index_wanted",
    ]);
    expect((read.planned as Raw).ef).toBeNull();
    expect(firstRead(rawWithPlan(null)).planned).toBeNull();
  });

  it("reads a missing rows_visited or planned as null", () => {
    const frame = rawWithPlan(plan(RecallTraceVectorPath.Ann));
    const read = firstRead(frame);
    delete read.rows_visited;
    delete read.planned;
    const decoded = decodeRecallResponse(rewire(frame)).trace!.spaceReads[0]!;
    expect(decoded.rowsVisited).toBeNull();
    expect(decoded.planned).toBeNull();
  });

  it("decodes and re-encodes disk IVF work and its plan without a probe beam", () => {
    const body = ivfBody();
    const frame = decodeRecallResponse(body);
    expect(frame.trace?.spaceReads).toHaveLength(1);
    const read = frame.trace!.spaceReads[0]!;
    expect(read.planned).toMatchObject({ path: RecallTraceVectorPath.Ivf, ef: null });
    expect(read.strategy).toBe(RecallTraceReadStrategy.DiskIvf);
    expect(read.diskIvf).toMatchObject({
      chunksErased: 1n,
      cacheTemperature: RecallTraceIvfCacheTemperature.Mixed,
      bytesRead: (1n << 64n) - 1n,
      ioWaitUs: (1n << 53n) + 1n,
      hopUs: 0n,
      complete: false,
    });
    expect(encodeRecallResponse(frame)).toEqual(body);
  });

  it("requires disk IVF work exactly when the executed strategy is disk IVF", () => {
    const missing = raw(ivfBody());
    delete firstRead(missing).disk_ivf;
    expect(() => decodeRecallResponse(rewire(missing))).toThrow("disk_ivf work");

    const unexpected = raw(ivfBody());
    firstRead(unexpected).strategy = 0;
    expect(() => decodeRecallResponse(rewire(unexpected))).toThrow("disk_ivf work");

    firstRead(missing).strategy = 6;
    expect(() => decodeRecallResponse(rewire(missing))).toThrow("unknown enum discriminant");
  });

  it("requires typed disk IVF counters, cache temperature and completion", () => {
    for (const [field, value, error] of [
      ["bytes_read", -1n, "unsigned 64-bit"],
      ["bytes_read", new CborFloat(0.5), "expected an integer"],
      ["bytes_read", 1n << 64n, "unsigned 64-bit"],
      ["cache_temperature", 4, "unknown enum discriminant"],
      ["complete", 1, "expected a boolean"],
    ] as const) {
      const frame = raw(ivfBody());
      (firstRead(frame).disk_ivf as Raw)[field] = value;
      expect(() => decodeRecallResponse(rewire(frame))).toThrow(error);
    }
    const missing = raw(ivfBody());
    delete (firstRead(missing).disk_ivf as Raw).lists_read;
    expect(() => decodeRecallResponse(rewire(missing))).toThrow("missing field: lists_read");

    for (const { name, discriminant } of manifest.enums.RecallTraceIvfCacheTemperature!.variants) {
      const frame = raw(ivfBody());
      const work = firstRead(frame).disk_ivf as Raw;
      work.cache_temperature = discriminant;
      work.complete = true;
      const bytes = rewire(frame);
      const decoded = decodeRecallResponse(bytes);
      expect(RecallTraceIvfCacheTemperature[discriminant]).toBe(name);
      expect(decoded.trace?.spaceReads[0]?.diskIvf).toMatchObject({
        cacheTemperature: discriminant,
        complete: true,
        chunksErased: 1n,
      });
      expect(encodeRecallResponse(decoded)).toEqual(bytes);
    }
  });

  it.each([4, 42, 255])("refuses planned path %s", (path) => {
    const frame = rawWithPlan(plan(RecallTraceVectorPath.Exact));
    (firstRead(frame).planned as Raw).path = path;
    expect(() => decodeRecallResponse(rewire(frame))).toThrow("unknown enum discriminant");
  });

  it("names every engine regime with its discriminant", () => {
    const variants = manifest.enums.RecallTraceVectorRegime!.variants;
    expect(variants).toHaveLength(5);
    for (const { name, discriminant } of variants) {
      expect(RecallTraceVectorRegime[discriminant]).toBe(name);
    }
  });

  it.each([
    RecallTraceVectorRegime.Unfiltered,
    RecallTraceVectorRegime.ScanFiltered,
    RecallTraceVectorRegime.OverMatches,
    RecallTraceVectorRegime.MatchAware,
    RecallTraceVectorRegime.Deepened,
  ])("decodes and re-encodes a read planned in regime %s", (regime) => {
    const frame = rawWithPlan(plan(RecallTraceVectorPath.Exact, regime));
    expect((firstRead(frame).planned as Raw).regime).toBe(regime);
    const decoded = decodeRecallResponse(rewire(frame));
    expect(decoded.trace!.spaceReads[0]!.planned!.regime).toBe(regime);
    expect(encodeRecallResponse(decoded)).toEqual(rewire(frame));
  });

  it.each([5, 42, 255])("refuses planned regime %s", (regime) => {
    const frame = rawWithPlan(plan(RecallTraceVectorPath.Exact));
    (firstRead(frame).planned as Raw).regime = regime;
    expect(() => decodeRecallResponse(rewire(frame))).toThrow("unknown enum discriminant");
  });

  it("refuses a plan without index_wanted, regime or path", () => {
    for (const key of ["index_wanted", "regime", "path"]) {
      const frame = rawWithPlan(plan(RecallTraceVectorPath.Exact));
      delete (firstRead(frame).planned as Raw)[key];
      expect(() => decodeRecallResponse(rewire(frame))).toThrow(`missing field: ${key}`);
    }
  });

  it("refuses an ef above u32 and a rows_visited above u64", () => {
    const ef = rawWithPlan(plan(RecallTraceVectorPath.Ann));
    (firstRead(ef).planned as Raw).ef = 2 ** 32;
    expect(() => decodeRecallResponse(rewire(ef))).toThrow("expected an unsigned 32-bit integer");
    const rows = rawWithPlan(null);
    firstRead(rows).rows_visited = 1n << 64n;
    expect(() => decodeRecallResponse(rewire(rows))).toThrow("expected an unsigned 64-bit integer");
  });
});

describe("recall trace gap reasons", () => {
  const holder = 0x2222_2222_2222_2222_2222_2222_2222_2222n;

  function rawWithGap(reason: number): Raw {
    const frame = raw(traceCorpus);
    (frame.trace as Raw).resolution = {
      outcome: 0,
      gaps: [{ item: { kind: RankedItemKindWire.Entity, id: holder }, reason }],
    };
    return frame;
  }

  it("names every engine reason with its discriminant", () => {
    const variants = manifest.enums.RecallTraceDropReason!.variants;
    expect(variants.map((v) => v.name)).toContain("SetIncomplete");
    for (const { name, discriminant } of variants) {
      expect(RecallTraceDropReason[discriminant]).toBe(name);
    }
    expect(RecallTraceDropReason.SetIncomplete).toBe(5);
  });

  it("decodes and re-encodes an incomplete set named by its holder entity", () => {
    const decoded = decodeRecallResponse(rewire(rawWithGap(5)));
    expect(decoded.trace!.resolution.gaps).toEqual([
      {
        item: { kind: RankedItemKindWire.Entity, id: holder },
        reason: RecallTraceDropReason.SetIncomplete,
      },
    ]);
    const gap = (
      ((raw(encodeRecallResponse(decoded)).trace as Raw).resolution as Raw).gaps as Raw[]
    )[0]!;
    expect(gap.reason).toBe(5);
    expect((gap.item as Raw).kind).toBe(RankedItemKindWire.Entity);
  });

  it("refuses a reason the engine does not declare", () => {
    expect(() => decodeRecallResponse(rewire(rawWithGap(6)))).toThrow("unknown enum discriminant");
  });
});
