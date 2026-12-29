/**
 * Every 16-byte id on the native wire is a CBOR byte string of exactly 16
 * bytes, as the engine's codec reads it. For each corpus payload, each 16-byte
 * byte string is replaced, one at a time, by the same id as an array of 16
 * integers and by a 15-byte string; the case's decoder must refuse both.
 */
import { describe, expect, it } from "vitest";

import { codecs, corpusIndex, FRAME_CASE, readBin } from "../common/_corpus.js";
import { fromCbor, fromCborPrefix, toCbor } from "../../src/wire/cbor.js";

type Path = (number | unknown)[];

function idPaths(value: unknown, path: Path = []): Path[] {
  if (value instanceof Uint8Array) return value.length === 16 ? [path] : [];
  if (Array.isArray(value)) return value.flatMap((item, at) => idPaths(item, [...path, at]));
  if (value instanceof Map) {
    return [...value.entries()].flatMap(([key, item]) => idPaths(item, [...path, key]));
  }
  return [];
}

function replaced(value: unknown, path: Path, next: unknown): unknown {
  if (path.length === 0) return next;
  const [head, ...rest] = path;
  if (Array.isArray(value)) {
    return value.map((item, at) => (at === head ? replaced(item, rest, next) : item));
  }
  const map = value as Map<unknown, unknown>;
  return new Map([...map.entries()].map(([k, v]) => [k, k === head ? replaced(v, rest, next) : v]));
}

function idAt(value: unknown, path: Path): Uint8Array {
  let node = value;
  for (const step of path) {
    node = Array.isArray(node) ? node[step as number] : (node as Map<unknown, unknown>).get(step);
  }
  return node as Uint8Array;
}

describe("16-byte ids decode only from a 16-byte byte string", () => {
  for (const entry of corpusIndex) {
    const codec = codecs[entry.name];
    if (codec === undefined || codec === FRAME_CASE) continue;
    it(entry.name, () => {
      const bytes = readBin(entry.name);
      // Only ENCODE_VECTOR_DIRECT carries a raw vector after its CBOR map.
      const { value, consumed } =
        entry.name === "req_encode_vector_direct"
          ? fromCborPrefix(bytes, true)
          : { value: fromCbor(bytes, true), consumed: bytes.length };
      const trailer = bytes.subarray(consumed);
      for (const path of idPaths(value)) {
        const id = idAt(value, path);
        for (const [form, wrong] of [
          ["an array of integers", Array.from(id)],
          ["a 15-byte string", id.slice(0, 15)],
        ] as const) {
          const body = toCbor(replaced(value, path, wrong));
          const mutated = new Uint8Array(body.length + trailer.length);
          mutated.set(body);
          mutated.set(trailer, body.length);
          expect(
            () => codec.decode(mutated),
            `${entry.name}: the id at ${JSON.stringify(path, (_, v) => (typeof v === "bigint" ? `${v}` : v))} decoded from ${form}`,
          ).toThrow();
        }
      }
    });
  }
});
