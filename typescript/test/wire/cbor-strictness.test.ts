/**
 * The native decoder reads each integer field as the server's `ciborium`
 * decoder does: a float is refused even when its value is whole, and a value
 * outside the field's declared width (negative for an unsigned field, or above
 * its width) is refused. Each float field (`f32`/`f64`) accepts only a CBOR
 * float, as `ciborium` does: an integer is refused even when the field's value
 * is whole. A map that repeats a key is refused (RFC 8949 §5.6); two keys are
 * the same when they are the same CBOR value, so equal floats are the same key
 * at any width, and integer 1 and float 1.0 are different keys.
 */

import { describe, expect, it } from "vitest";

import { CborError, CborFloat, fromCbor, toCbor } from "../../src/wire/cbor.js";
import {
  type EncodeResponse,
  type ForgetResponse,
  MemoryKindWire,
  decodeEncodeResponse,
  decodeForgetResponse,
  decodeReceiptLookupResponse,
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
  embeddingModelFp: new Uint8Array(16).fill(0x22),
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

  describe("map keys compared by CBOR value", () => {
    // RECEIPT_LOOKUP_RESP `{"state": "not_found"}`, then extra key/value pairs.
    const stateField = hex("657374617465696e6f745f666f756e64");

    function receiptLookup(entries: number, extra: string): Uint8Array {
      return Uint8Array.from([0xa0 + entries, ...stateField, ...hex(extra)]);
    }

    it.each([
      // 1.5 as half, twice.
      ["the same float at the same width", "f93e0000f93e0001"],
      // 1.5 as half, then as single.
      ["the same float at different widths", "f93e0000fa3fc0000001"],
      // 1.5 as half, then as double.
      ["the same float as half and double", "f93e0000fb3ff800000000000001"],
      // NaN as half, twice.
      ["NaN", "f97e0000f97e0001"],
      // -0.0 as half, twice.
      ["float -0.0", "f9800000f9800001"],
    ])("refuses a map that repeats %s as a key", (_case, extra) => {
      const bytes = receiptLookup(3, extra);
      expect(() => fromCbor(bytes, true)).toThrow(CborError);
      expect(() => decodeReceiptLookupResponse(bytes)).toThrow(CborError);
    });

    it.each([
      // 1.5 and 2.0 as half.
      ["two different floats", "f93e0000f9400001"],
      // integer 1, then 1.0 as half.
      ["integer 1 and float 1.0", "0100f93c0001"],
      // 0.0 and -0.0 as half.
      ["float 0.0 and -0.0", "f9000000f9800001"],
    ])("accepts %s as keys of one map", (_case, extra) => {
      const bytes = receiptLookup(3, extra);
      expect(decodeReceiptLookupResponse(bytes)).toEqual({ state: "not_found" });
      expect((fromCbor(bytes, true) as Map<unknown, unknown>).size).toBe(3);
    });

    it.each([
      // {1.5: 0, 1.5: 1} as a key, the second 1.5 as single.
      ["a map used as a key", "a2f93e0000fa3fc0000001" + "00"],
      // [{1.5: 0, 1.5: 1}] as a key.
      ["a map inside an array used as a key", "81a2f93e0000fa3fc0000001" + "00"],
    ])("refuses a repeated float key inside %s", (_case, extra) => {
      const bytes = receiptLookup(2, extra);
      expect(() => fromCbor(bytes, true)).toThrow("found repeat map key 1.5");
      expect(() => decodeReceiptLookupResponse(bytes)).toThrow(CborError);
    });

    it("accepts distinct float keys inside a map used as a key", () => {
      // {1.5: 0, 2.0: 1} as a key.
      const bytes = receiptLookup(2, "a2f93e0000f9400001" + "00");
      expect(decodeReceiptLookupResponse(bytes)).toEqual({ state: "not_found" });
    });
  });

  it("detaches a byte string inside a map or array used as a key", () => {
    // {[h'0102']: 0, {1: h'0304'}: 1}
    const frame = fromCbor(hex("a281420102" + "00" + "a10142030401"), true) as Map<
      unknown,
      unknown
    >;
    const [arrayKey, mapKey] = [...frame.keys()] as [Uint8Array[], Map<number, Uint8Array>];
    const inArray = arrayKey[0] as Uint8Array;
    const inMap = mapKey.get(1) as Uint8Array;
    for (const [bytes, expected] of [
      [inArray, [1, 2]],
      [inMap, [3, 4]],
    ] as const) {
      expect([...bytes]).toEqual(expected);
      expect(bytes.byteOffset).toBe(0);
      expect(bytes.buffer.byteLength).toBe(2);
    }
  });

  it("decodes equal floats in separate positions as separate objects", () => {
    // [1.5, 1.5], both as half.
    const values = fromCbor(hex("82f93e00f93e00")) as CborFloat[];
    const [first, second] = values;
    expect(first).not.toBe(second);
    (first as { value: number }).value = 2.5;
    expect(second).toEqual(new CborFloat(1.5));
  });
});

function hex(digits: string): Uint8Array {
  return Uint8Array.from(digits.match(/../g) ?? [], (byte) => Number.parseInt(byte, 16));
}
