import { Buffer } from "node:buffer";
import { expect, it } from "vitest";

import { f64, fromCbor, fromCborPrefix, toCbor } from "../../src/wire/cbor.js";
import {
  decodeEntityGetResponse,
  decodeMemoryList,
  decodeRecallResponse,
  decodeRelationCreate,
  decodeStatementCreate,
} from "../../src/wire/types.js";
import { readBin } from "../common/_corpus.js";

type Fields = Map<string, unknown>;
const id = new TextEncoder().encode("0123456789abcdef");
const head = Buffer.from([0x50, ...id]);
const forms: [string, Uint8Array, boolean][] = [
  ["definite", head, true],
  ["chunked", Uint8Array.of(0x5f, 0x48, ...id.slice(0, 8), 0x48, ...id.slice(8), 0xff), true],
  ["short", Uint8Array.of(0x4f, ...id.slice(0, 15)), false],
  ["long", Uint8Array.of(0x51, ...id, 0), false],
  ["text", Uint8Array.of(0x70, ...id), false],
  ["integer array", toCbor(Array.from(id)), false],
  ["tagged", Uint8Array.of(0xd9, 0x03, 0xe8, ...head), false],
  ["self-described", Uint8Array.of(0xd9, 0xd9, 0xf7, ...head), false],
  ["short chunked", Uint8Array.of(0x5f, 0x4f, ...id.slice(0, 15), 0xff), false],
];

const fields = (name: string) => fromCbor(readBin(name), true) as Fields;
const map = (parent: Fields, key: string) => parent.get(key) as Fields;

function cases(): [string, Fields, (body: Uint8Array) => Uint8Array | undefined][] {
  const merge = fields("resp_entity_get");
  merge.set("resolved_from", [new Uint8Array(16), id]);

  const list = fields("req_memory_list");
  list.set("entity", id);

  const trace = fields("resp_recall_trace_space_reads");
  const hop = map(map(map(trace, "trace"), "occurrence"), "hop");
  hop.set("paths", [
    new Map(
      Object.entries({
        seed: 1,
        r1: null,
        entity: id,
        r2: null,
        target: 2,
        path_score: f64(0.5),
        depth: 2,
        admitted: true,
      }),
    ),
  ]);

  const reads = fields("resp_recall_trace_space_reads");
  const spaces = map(reads, "trace").get("space_reads") as Fields[];
  spaces[0]?.set("space", id);

  const statement = fields("req_statement_create");
  map(statement, "evidence").set("Inline", [new Uint8Array(16), id]);
  const relation = fields("req_relation_create");
  map(relation, "evidence").set("Inline", [new Uint8Array(16), id]);
  return [
    ["merge trail", merge, (body) => decodeEntityGetResponse(body).resolvedFrom[1]],
    ["entity filter", list, (body) => decodeMemoryList(body).entity],
    [
      "hop path",
      trace,
      (body) => decodeRecallResponse(body).trace?.occurrence.hop.paths[0]?.entity,
    ],
    ["space read", reads, (body) => decodeRecallResponse(body).trace?.spaceReads[0]?.space],
    ["statement evidence", statement, (body) => decodeStatementCreate(body).evidence.ids[1]],
    ["relation evidence", relation, (body) => decodeRelationCreate(body).evidence.ids[1]],
  ];
}

for (const [site, raw, decodeId] of cases()) {
  it.each(forms)(
    `${site} applies the identifier rule to %s wire form`,
    (_form, replacement, accepted) => {
      const baseline = Buffer.from(toCbor(raw));
      const at = baseline.indexOf(head);
      expect(at).toBeGreaterThanOrEqual(0);
      expect(baseline.lastIndexOf(head)).toBe(at);
      const payload = Buffer.concat([
        baseline.subarray(0, at),
        replacement,
        baseline.subarray(at + head.length),
      ]);
      if (accepted) expect(decodeId(payload)).toEqual(id);
      else expect(() => decodeId(payload)).toThrow();
    },
  );
}

it("preserves present empty Inline evidence in statement and relation requests", () => {
  const statement = fields("req_statement_create");
  const relation = fields("req_relation_create");
  map(statement, "evidence").set("Inline", []);
  map(relation, "evidence").set("Inline", []);
  expect(decodeStatementCreate(toCbor(statement)).evidence).toEqual({ kind: "Inline", ids: [] });
  expect(decodeRelationCreate(toCbor(relation)).evidence).toEqual({ kind: "Inline", ids: [] });
});

it("ends the CBOR prefix after a complete chunked string and preserves the raw tail", () => {
  const raw = Uint8Array.of(0x81, 0x5f, 0x42, 1, 2, 0x41, 3, 0xff, 77, 78);
  expect(fromCborPrefix(raw)).toEqual({ value: [Uint8Array.of(1, 2, 3)], consumed: 8 });
});

it.each([
  Uint8Array.of(0x5f, 0x41, 1),
  Uint8Array.of(0x5f, 0x5f, 0xff, 0xff),
  Uint8Array.of(0x5f, 0x61, 1, 0xff),
])("refuses a malformed chunked byte string in both decode entry points", (raw) => {
  expect(() => fromCbor(raw)).toThrow();
  expect(() => fromCborPrefix(raw)).toThrow();
});
