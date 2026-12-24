/**
 * The native decoder reads each integer field as the server's `ciborium`
 * decoder does: a float is refused even when its value is whole, and a value
 * outside the field's declared width (negative for an unsigned field, or above
 * its width) is refused. Each float field (`f32`/`f64`) accepts only a CBOR
 * float, as `ciborium` does: an integer is refused even when the field's value
 * is whole. A map that repeats a key is refused (RFC 8949 §5.6).
 */

import { describe, expect, it } from "vitest";

import { CborError, CborFloat, fromCbor, toCbor } from "../../src/wire/cbor.js";
import {
  type EncodeResponse,
  type ForgetResponse,
  MemoryKindWire,
  decodeEncodeResponse,
  decodeForgetResponse,
  encodeEncodeResponse,
  encodeForgetResponse,
} from "../../src/wire/types.js";

const response: EncodeResponse = {
  memoryId: 42n,
  wasDeduplicated: false,
  salience: 1,
  autoEdgesAdded: 3,
  lsn: 7n,
  spaceId: new Uint8Array(16).fill(0x11),
  sessionId: 9n,
  kind: MemoryKindWire.Episodic,
  ingestedAt: 1_700_000_000n,
  edgesOutCount: 2,
  embeddingModelFp: new Uint8Array([1, 2, 3, 4]),
  pendingStages: [],
  hasActiveSchema: true,
  processingLag: 0n,
};

function rawFrame(): Map<string, unknown> {
  return fromCbor(encodeEncodeResponse(response), true) as Map<string, unknown>;
}

function withField(name: string, value: unknown): Uint8Array {
  const frame = rawFrame();
  expect(frame.has(name)).toBe(true);
  frame.set(name, value);
  return toCbor(frame);
}

/** Append `key: value` to a definite-length map whose header fits one byte. */
function withRepeatedKey(bytes: Uint8Array, key: string, value: unknown): Uint8Array {
  const header = bytes[0] as number;
  expect(header >> 5).toBe(5);
  expect(header & 0x1f).toBeLessThan(23);
  const tail = toCbor(new Map([[key, value]])).subarray(1);
  const out = new Uint8Array(bytes.length + tail.length);
  out.set(bytes);
  out[0] = header + 1;
  out.set(tail, bytes.length);
  return out;
}

describe("native CBOR strictness", () => {
  it("accepts a frame whose fields carry their declared major types", () => {
    const bytes = encodeEncodeResponse(response);
    // The whole-number salience still rides as a half-precision float.
    expect(rawFrame().get("salience")).toEqual(new CborFloat(1));
    expect(decodeEncodeResponse(bytes)).toEqual(response);
    expect(toCbor(rawFrame())).toEqual(bytes);
  });

  it.each([
    ["auto_edges_added", "a u32 count"],
    ["lsn", "a u64"],
    ["memory_id", "a u128 id"],
    ["kind", "an enum discriminant"],
  ])("refuses a whole-number float in %s (%s)", (name) => {
    const bytes = withField(name, new CborFloat(3));
    expect(() => decodeEncodeResponse(bytes)).toThrow(CborError);
    expect(() => decodeEncodeResponse(bytes)).toThrow("expected an integer");
  });

  it.each([
    ["an unsigned integer", 1],
    ["zero", 0],
    ["a negative integer", -1],
    ["a bignum-width integer", 1n << 64n],
  ])("refuses %s in the f32 salience field", (_case, value) => {
    const bytes = withField("salience", value);
    expect(() => decodeEncodeResponse(bytes)).toThrow(CborError);
    expect(() => decodeEncodeResponse(bytes)).toThrow("expected a float");
  });

  it.each([0, 1, -2, 0.25])("accepts the CBOR float %s in the f32 salience field", (value) => {
    const bytes = withField("salience", new CborFloat(value));
    expect(decodeEncodeResponse(bytes).salience).toBe(value);
  });

  it.each([
    ["auto_edges_added", -1n, "expected an unsigned 32-bit integer"],
    ["auto_edges_added", 1n << 32n, "expected an unsigned 32-bit integer"],
    ["kind", 256n, "expected an unsigned 8-bit integer"],
    ["lsn", -1n, "expected an unsigned 64-bit integer"],
    ["lsn", 1n << 64n, "expected an unsigned 64-bit integer"],
    ["memory_id", 1n << 128n, "expected an unsigned 128-bit integer"],
  ])("refuses %s = %s outside its declared width", (name, value, message) => {
    const bytes = withField(name, value);
    expect(() => decodeEncodeResponse(bytes)).toThrow(message);
  });

  it("accepts each width's bounds", () => {
    const bounds: EncodeResponse = {
      ...response,
      memoryId: (1n << 128n) - 1n,
      autoEdgesAdded: 0xffff_ffff,
      lsn: (1n << 64n) - 1n,
    };
    expect(decodeEncodeResponse(encodeEncodeResponse(bounds))).toEqual(bounds);
  });

  describe("FORGET_RESP edges_removed (u32)", () => {
    const forget: ForgetResponse = {
      memoryId: 7n,
      wasAlreadyForgotten: false,
      edgesRemoved: 3,
      restoreUntil: null,
    };

    it("accepts a valid frame", () => {
      expect(decodeForgetResponse(encodeForgetResponse(forget))).toEqual(forget);
    });

    it.each([-1, 2 ** 32])("refuses %s", (edgesRemoved) => {
      const bytes = encodeForgetResponse({ ...forget, edgesRemoved });
      expect(() => decodeForgetResponse(bytes)).toThrow("expected an unsigned 32-bit integer");
    });
  });

  it("refuses a map that repeats a key", () => {
    const valid = encodeEncodeResponse(response);
    const repeated = withRepeatedKey(valid, "kind", MemoryKindWire.Episodic);
    expect(() => fromCbor(repeated, true)).toThrow(CborError);
    expect(() => fromCbor(repeated, false)).toThrow(CborError);
    expect(() => decodeEncodeResponse(repeated)).toThrow(CborError);
  });
});
