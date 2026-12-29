/**
 * The ids a recall trace's hop paths and space reads carry, and MEMORY_LIST's
 * entity filter, are 16-byte CBOR byte strings like every other id on the
 * native wire: each encodes as a byte string and an array of 16 integers is
 * refused on decode.
 */

import { describe, expect, it } from "vitest";

import { CborFloat, fromCbor, toCbor } from "../../src/wire/cbor.js";
import {
  decodeMemoryList,
  decodeRecallResponse,
  encodeMemoryList,
  encodeRecallResponse,
  MemoryListDir,
  MemoryListSort,
} from "../../src/wire/types.js";
import { readBin } from "../common/_corpus.js";

type Raw = Record<string, unknown>;

function toMaps(value: unknown): unknown {
  if (value instanceof Uint8Array || value instanceof CborFloat) return value;
  if (Array.isArray(value)) return value.map(toMaps);
  if (value !== null && typeof value === "object") {
    return new Map(Object.entries(value).map(([k, v]): [string, unknown] => [k, toMaps(v)]));
  }
  return value;
}

const integers = (fill: number): number[] => new Array<number>(16).fill(fill);

/** The trace corpus frame with one hop path and one space read, raw. */
function tracedFrame(): Raw {
  const frame = decodeRecallResponse(readBin("resp_recall_trace_space_reads"));
  const trace = frame.trace!;
  trace.occurrence.hop.paths = [
    {
      seed: 1n,
      r1: new Uint8Array(16).fill(7),
      entity: new Uint8Array(16).fill(8),
      r2: null,
      target: 2n,
      pathScore: 0.5,
      depth: 2,
      admitted: true,
    },
  ];
  trace.spaceReads = [{ ...trace.spaceReads[0]!, space: new Uint8Array(16).fill(5) }];
  return fromCbor(encodeRecallResponse(frame)) as Raw;
}

function hopPath(frame: Raw): Raw {
  const occurrence = (frame.trace as Raw).occurrence as Raw;
  return ((occurrence.hop as Raw).paths as Raw[])[0]!;
}

function spaceRead(frame: Raw): Raw {
  return ((frame.trace as Raw).space_reads as Raw[])[0]!;
}

describe("recall trace ids", () => {
  it("encodes hop path and space read ids as 16-byte byte strings", () => {
    const frame = tracedFrame();
    expect(hopPath(frame).r1).toEqual(new Uint8Array(16).fill(7));
    expect(hopPath(frame).entity).toEqual(new Uint8Array(16).fill(8));
    expect(spaceRead(frame).space).toEqual(new Uint8Array(16).fill(5));
    const decoded = decodeRecallResponse(toCbor(toMaps(frame)));
    expect(decoded.trace!.occurrence.hop.paths[0]!.entity).toEqual(new Uint8Array(16).fill(8));
    expect(decoded.trace!.spaceReads[0]!.space).toEqual(new Uint8Array(16).fill(5));
  });

  it.each([
    ["r1", integers(7)],
    ["r2", integers(7)],
    ["entity", integers(8)],
    ["entity", new Uint8Array(15).fill(8)],
  ])("refuses a hop path %s that is not a 16-byte byte string", (key, value) => {
    const frame = tracedFrame();
    hopPath(frame)[key] = value;
    expect(() => decodeRecallResponse(toCbor(toMaps(frame)))).toThrow();
  });

  it.each([[integers(5)], [new Uint8Array(17).fill(5)]])(
    "refuses a space read space that is not a 16-byte byte string",
    (value) => {
      const frame = tracedFrame();
      spaceRead(frame).space = value;
      expect(() => decodeRecallResponse(toCbor(toMaps(frame)))).toThrow();
    },
  );
});

describe("memory list entity filter", () => {
  const request = {
    sort: MemoryListSort.Created,
    dir: MemoryListDir.Desc,
    limit: 50,
    cursor: new Uint8Array(),
    kinds: [],
    entity: new Uint8Array(16).fill(9),
  };

  it("encodes the entity filter as a 16-byte byte string", () => {
    const wire = encodeMemoryList(request);
    expect((fromCbor(wire) as Raw).entity).toEqual(new Uint8Array(16).fill(9));
    expect(decodeMemoryList(wire).entity).toEqual(new Uint8Array(16).fill(9));
  });

  it("refuses an entity filter sent as an array of integers", () => {
    const raw = fromCbor(encodeMemoryList(request)) as Raw;
    raw.entity = integers(9);
    expect(() => decodeMemoryList(toCbor(toMaps(raw)))).toThrow();
  });
});
