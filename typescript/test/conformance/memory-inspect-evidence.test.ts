/**
 * A memory inspect body carries the engine's assertion evidence: the time and
 * citation of each assertion behind a stored claim or relation, a claim with
 * no stated validity, a filler that names no individual (`generic`), a compose
 * refusal located at any fact field the engine can name, and a compose stage
 * the model declined.
 *
 * The `conformance/brain-encoded` bodies are `MemoryInspectResponse` values
 * brain-protocol's own serde accepted and re-encoded, so these tests decode
 * the bytes the engine sends and re-encode them byte for byte.
 */

import { readFileSync } from "node:fs";

import { describe, expect, it } from "vitest";

import { fromCbor, toCbor } from "../../src/wire/cbor.js";
import {
  type MemoryInspectResponse,
  decodeMemoryInspectResponse,
  encodeMemoryInspectResponse,
} from "../../src/wire/types.js";

type CborMap = Map<string, unknown>;

function encoded(name: string): Uint8Array {
  return new Uint8Array(
    readFileSync(new URL(`../../../conformance/brain-encoded/${name}.cbor`, import.meta.url)),
  );
}

function decode(name: string): MemoryInspectResponse {
  const bytes = encoded(name);
  const inspected = decodeMemoryInspectResponse(bytes);
  expect(encodeMemoryInspectResponse(inspected)).toEqual(bytes);
  return inspected;
}

function raw(name: string): CborMap {
  return fromCbor(encoded(name), true) as CborMap;
}

function get(map: unknown, key: string): CborMap {
  const value = (map as CborMap).get(key);
  expect(value, key).toBeDefined();
  return value as CborMap;
}

function firstRow(map: unknown, section: string): CborMap {
  return (get(get(map, section), "rows") as unknown as CborMap[])[0]!;
}

function receipt(body: CborMap): CborMap {
  return get(get(body, "assertion_inspect"), "receipt");
}

function refusal(body: CborMap): string {
  try {
    decodeMemoryInspectResponse(toCbor(body));
  } catch (error) {
    return String(error);
  }
  throw new Error("the body decoded");
}

describe("memory inspect assertion evidence", () => {
  it("a stored claim and relation carry each supporting assertion's time", () => {
    const inspected = decode("memory-inspect-assertion-evidence");
    const [dated, undated] = inspected.statements!.rows;
    const [projected, superseded] = inspected.relations!.rows;
    expect([dated!.validFrom, dated!.validTo]).toEqual([null, null]);
    expect(undated!.validFrom).toBe(1700000000000000000n);
    expect(undated!.assertionTimes).toEqual([]);
    expect(superseded!.validTo).toBe(1700000000000000001n);
    expect(superseded!.assertionTimes).toEqual([]);
    expect(dated!.assertionTimes).toEqual(projected!.assertionTimes);

    const times = dated!.assertionTimes!;
    expect(times.map((time) => time.assertionId.ordinal)).toEqual([1, 2, 3, 4, 5]);
    for (const time of times) expect(time.citation).toEqual({ start: 0, end: 5 });
    const stated = times.slice(0, 4).map((time) => {
      if (time.time.kind !== "stated") throw new Error("expected a stated time");
      return time.time;
    });
    expect(stated.map((time) => time.axis)).toEqual(["occurred", "valid", "recorded", "occurred"]);
    expect(stated[0]!.anchor).toEqual({ kind: "absolute" });
    expect(stated[1]!.anchor.kind).toBe("source_created");
    expect(stated[1]!.anchor).not.toMatchObject({ point: null });
    expect(stated[2]!.anchor).toEqual({ kind: "source_recorded", point: null });
    expect(stated[3]!.anchor).toEqual({ kind: "assertion", ordinal: 1, relation: "after" });
    expect(times[4]!.time).toEqual({ kind: "unknown", axis: "valid" });
  });

  it("a filler that names no individual reads as generic", () => {
    const inspected = decode("memory-inspect-assertion-evidence");
    const subject = inspected.assertionInspect!.assertions.rows[0]!.roles[0]!;
    expect(subject.reference).toEqual({
      span: { start: 0, end: 5 },
      label: "described",
      resolution: { basis: "generic" },
    });
  });

  it("a compose refusal names any field the engine locates", () => {
    const inspected = decode("memory-inspect-assertion-evidence");
    const compose = inspected.assertionInspect!.receipt!.compose;
    if (compose.kind !== "completed") throw new Error("expected a completed composition");
    const paths = compose.outcomes.rows.slice(1).map((row) => {
      if (row.outcome.kind !== "rejected") throw new Error("expected a refusal");
      return row.outcome.path;
    });
    expect(paths).toEqual([
      "facts[0].roles[1].identity",
      "facts[0].roles[0].members",
      "facts[0].roles[2].known",
      "facts[1].predicate.known",
      "facts[1].predicate.text",
      "facts[2].holding",
      "facts[2].time.rule",
      "facts[2].time.approximate",
      "facts[2].value_time.rule",
      "facts[2].value_time.approximate",
      "facts[3].roles[0].holder",
      "facts[3].roles[0].class",
      "facts[3].roles[0].quantity",
      "facts[3].roles[0].flag",
      "facts[4].circumstances[0].quantity",
      "facts[511].circumstances[65535].quantity",
    ]);
  });

  it("a declined composition reads as a failed compose stage", () => {
    const inspected = decode("memory-inspect-compose-declined");
    const stages = inspected.assertionInspect!.receipt!;
    expect(stages.compose).toEqual({ kind: "failed", reason: "declined" });
    expect(stages.admit).toEqual({ kind: "not_run" });
  });

  it.each([
    "facts[0].identity",
    "facts[0].members",
    "facts[0].circumstances[0].identity",
    "facts[0].property.identity",
    "facts[0].roles[0].holder.members",
    "facts[512].roles[0].identity",
  ])("a compose refusal at %s, outside the engine's field grammar, is refused", (path) => {
    const body = raw("memory-inspect-assertion-evidence");
    const completed = get(get(receipt(body), "compose"), "completed");
    const row = (get(get(completed, "outcomes"), "rows") as unknown as CborMap[])[1]!;
    get(get(row, "outcome"), "rejected").set("path", path);
    expect(refusal(body)).toMatch(/fact field path/);
  });

  it("the retired unresolved basis is refused", () => {
    const body = raw("memory-inspect-assertion-evidence");
    const assertion = firstRow(get(body, "assertion_inspect"), "assertions");
    const role = (get(assertion, "roles") as unknown as CborMap[])[0]!;
    get(get(role, "reference"), "resolution").set("basis", "unresolved");
    expect(refusal(body)).toMatch(/reference resolution basis/);
  });

  it.each([
    ["detect", "declined"],
    ["detect", "unavailable"],
    ["compose", "refused"],
  ])("a %s stage failure %s, which that stage cannot report, is refused", (stage, failure) => {
    const body = raw("memory-inspect-compose-declined");
    receipt(body).set(stage, new Map([["failed", failure]]));
    expect(refusal(body)).toMatch(/unknown text enum variant/);
  });

  it("an assertion time outside its shape is refused", () => {
    const body = raw("memory-inspect-assertion-evidence");
    const row = firstRow(body, "statements");
    const time = (get(row, "assertion_times") as unknown as CborMap[])[0]!;
    get(get(time, "time"), "stated").set("axis", "event");
    expect(refusal(body)).toMatch(/unknown text enum variant/);
  });
});
