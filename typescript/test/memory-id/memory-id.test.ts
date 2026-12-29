/**
 * `memoryIdBytes` / `memoryIdFromBytes`: a u128 memory id and the 16
 * big-endian bytes relation and statement evidence carry (offline).
 */

import { describe, expect, it } from "vitest";

import { MEMORY_ID_BYTES, memoryIdBytes, memoryIdFromBytes } from "../../src/index.js";

const MAX = (1n << 128n) - 1n;

function hex(b: Uint8Array): string {
  return Array.from(b, (x) => x.toString(16).padStart(2, "0")).join("");
}

describe("memory id evidence bytes", () => {
  it("encodes fixed vectors big-endian", () => {
    expect(MEMORY_ID_BYTES).toBe(16);
    expect(hex(memoryIdBytes(0n))).toBe("00".repeat(16));
    expect(hex(memoryIdBytes(1n))).toBe(`${"00".repeat(15)}01`);
    expect(hex(memoryIdBytes(0x0102030405060708090a0b0c0d0e0f10n))).toBe(
      "0102030405060708090a0b0c0d0e0f10",
    );
    expect(hex(memoryIdBytes(MAX))).toBe("ff".repeat(16));
  });

  it("round-trips across the u128 range", () => {
    for (const id of [0n, 1n, 255n, 256n, (1n << 64n) - 1n, 1n << 64n, 1n << 127n, MAX]) {
      expect(memoryIdFromBytes(memoryIdBytes(id))).toBe(id);
    }
    const bytes = Uint8Array.from({ length: 16 }, (_, i) => (i * 37 + 11) & 0xff);
    expect([...memoryIdBytes(memoryIdFromBytes(bytes))]).toEqual([...bytes]);
  });

  it("refuses an id outside the u128 range", () => {
    expect(() => memoryIdBytes(-1n)).toThrow(RangeError);
    expect(() => memoryIdBytes(1n << 128n)).toThrow(RangeError);
  });

  it("refuses an argument of the wrong type", () => {
    expect(() => memoryIdBytes(5 as unknown as bigint)).toThrow(TypeError);
    expect(() => memoryIdFromBytes([0, 1] as unknown as Uint8Array)).toThrow(TypeError);
  });

  it("refuses bytes that are not 16 long", () => {
    expect(() => memoryIdFromBytes(new Uint8Array(15))).toThrow(RangeError);
    expect(() => memoryIdFromBytes(new Uint8Array(17))).toThrow(RangeError);
    expect(() => memoryIdFromBytes(new Uint8Array(0))).toThrow(RangeError);
  });
});
