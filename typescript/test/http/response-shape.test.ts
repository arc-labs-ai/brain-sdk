import { describe, expect, it } from "vitest";

import { BrainHttpClient } from "../../src/http/index.js";
import { toCamelKeys } from "../../src/http/json.js";

// brain-edge src/dto/memory.rs: RecallEntityRefDto sends `id` as a string and
// `name`/`kind` as string-or-null, always present; claim values, path edge
// `to` and path `answer` are internally tagged objects.
const ada = { id: "11111111-1111-1111-1111-111111111111", name: "Ada", kind: "person" };
const literal = { type: "literal", text: "glare" };

function claim(overrides: Record<string, unknown> = {}) {
  return {
    holder: ada,
    subject_text: "Ada",
    relation: { class: "sense", label: "reduces" },
    value: literal,
    polarity: "positive",
    modality: "actual",
    kind: "state",
    event_at_unix_nanos: null,
    assertion_times: [],
    currency: "current",
    sources: { count: 1, first: [{ memory_id: "170", session_ordinal: null }] },
    ...overrides,
  };
}

function recallSet(overrides: Record<string, unknown> = {}) {
  return {
    holder: ada,
    spans: [{ readings: [{ label: "pet", kind: "relation" }], relaxed: false }],
    members: [],
    total: 0,
    truncation: null,
    ...overrides,
  };
}

function edge(overrides: Record<string, unknown> = {}) {
  return {
    evidence: { type: "claim", statement_id: "33333333-3333-3333-3333-333333333333" },
    relation: { class: "sense", label: "sees" },
    direction: "forward",
    from: ada,
    to: literal,
    memories: [{ memory_id: "170", quote: null }],
    ...overrides,
  };
}

function path(overrides: Record<string, unknown> = {}) {
  return {
    anchor: { entity: ada, operand: 0, ambiguous: false },
    edges: [edge()],
    answer: literal,
    completion: { state: "complete" },
    score: 0.5,
    truncated_steps: 0,
    ...overrides,
  };
}

function recall(response: { claims?: unknown[]; sets?: unknown[]; paths?: unknown[] }) {
  const text = JSON.stringify({
    shape: "passages",
    memories: [
      {
        memory_id: "170",
        creator: null,
        ingested_at: "1",
        contributing_retrievers: ["statement"],
        exchange: [],
        claims: response.claims ?? [],
      },
    ],
    sets: response.sets ?? [],
    paths: response.paths ?? [],
    checked_answer: null,
    settled_through_lsn: "0",
    accepted_write_lsn: "0",
  });
  const client = new BrainHttpClient({
    baseUrl: "https://brain.example.test",
    apiKey: "brain_test-key",
    fetch: async () => new Response(text, { headers: { "content-type": "application/json" } }),
  });
  return client.recall({ query: "Ada" });
}

const refused = /invalid recall field/;

describe("recall refuses an array where an object belongs", () => {
  it("accepts objects in every position", async () => {
    const out = await recall({ claims: [claim()], sets: [recallSet()], paths: [path()] });
    expect(out.memories[0]?.claims[0]?.value).toEqual(literal);
    expect(out.sets[0]?.holder).toEqual(ada);
    expect(out.paths[0]?.edges[0]?.to).toEqual(literal);
    expect(out.paths[0]?.answer).toEqual(literal);
  });

  it.each([
    ["a claim", { claims: [[]] }],
    ["a claim value", { claims: [claim({ value: [] })] }],
    ["a claim holder", { claims: [claim({ holder: [] })] }],
    ["a set", { sets: [[]] }],
    ["a set holder", { sets: [recallSet({ holder: [] })] }],
    ["a path", { paths: [[]] }],
    ["a path anchor", { paths: [path({ anchor: [] })] }],
    [
      "a path anchor entity",
      { paths: [path({ anchor: { entity: [], operand: 0, ambiguous: false } })] },
    ],
    [
      "a path edge",
      { paths: [path({ edges: [[]], answer: null, completion: { state: "unknown" } })] },
    ],
    ["a path edge from", { paths: [path({ edges: [edge({ from: [] })] })] }],
    [
      "a path edge to",
      {
        paths: [
          path({
            edges: [edge({ to: [] })],
            answer: null,
            completion: { state: "partial", reached: 1, of: 2, stop: "no_edge" },
          }),
        ],
      },
    ],
    ["a path answer", { paths: [path({ answer: [], completion: { state: "unknown" } })] }],
  ])("refuses an array as %s", async (_case, response) => {
    await expect(recall(response)).rejects.toThrow(refused);
  });

  it("refuses a path without an answer", async () => {
    const { answer: _omitted, ...withoutAnswer } = path({ completion: { state: "unknown" } });
    await expect(recall({ paths: [withoutAnswer] })).rejects.toThrow(/paths\.answer/);
  });

  it("refuses null as a claim", async () => {
    await expect(recall({ claims: [null] })).rejects.toThrow(/invalid recall field: claims$/);
  });

  it("refuses null as an entity ref", async () => {
    await expect(recall({ sets: [recallSet({ holder: null })] })).rejects.toThrow(
      /invalid recall field: sets\.holder/,
    );
  });
});

describe("recall entity ref", () => {
  it.each([
    ["a null name and kind", { ...ada, name: null, kind: null }],
    ["a name and kind", ada],
  ])("accepts %s", async (_case, holder) => {
    const out = await recall({ claims: [claim({ holder })] });
    expect(out.memories[0]?.claims[0]?.holder).toEqual(holder);
  });

  it.each([
    ["a missing id", { name: "Ada", kind: "person" }],
    ["a numeric id", { ...ada, id: 7 }],
    ["a null id", { ...ada, id: null }],
    ["a missing name", { id: ada.id, kind: "person" }],
    ["a numeric name", { ...ada, name: 7 }],
    ["a missing kind", { id: ada.id, name: "Ada" }],
    ["a numeric kind", { ...ada, kind: 7 }],
  ])("refuses %s", async (_case, holder) => {
    await expect(recall({ claims: [claim({ holder })] })).rejects.toThrow(/claims\.holder/);
    await expect(recall({ sets: [recallSet({ holder })] })).rejects.toThrow(/sets\.holder/);
  });
});

describe("recall entity value classes", () => {
  const entityValue = (classes: unknown) => ({ type: "entity", entity: ada, classes });

  it.each([
    ["no classes", []],
    ["one class", ["dog"]],
    ["two classes", ["dog", "tournament"]],
  ])("accepts %s", async (_case, classes) => {
    const out = await recall({ claims: [claim({ value: entityValue(classes) })] });
    expect(out.memories[0]?.claims[0]?.value).toEqual(entityValue(classes));
  });

  it.each([
    ["an object", {}],
    ["a string", "dog"],
    ["a number", 7],
    ["a numeric class", [7]],
    ["a numeric second class", ["dog", 7]],
    ["a null class", [null]],
    ["a nested list", [["dog"]]],
  ])("refuses %s", async (_case, classes) => {
    await expect(recall({ claims: [claim({ value: entityValue(classes) })] })).rejects.toThrow(
      /invalid recall field: claims\.value\.classes/,
    );
  });
});

describe("assertion id memory id", () => {
  const assertionId = (memoryId: unknown) => ({
    assertion_id: { memory_id: memoryId, ordinal: 0, generation: "1" },
  });

  it.each(["0", "170", "340282366920938463463374607431768211455"])(
    "accepts the decimal u128 %s",
    (memoryId) => {
      expect(toCamelKeys(assertionId(memoryId))).toEqual({
        assertionId: { memoryId, ordinal: 0, generation: 1n },
      });
    },
  );

  it.each([
    ["u128 max plus one", "340282366920938463463374607431768211456"],
    ["a leading zero", "0170"],
    ["a sign", "+170"],
    ["a number", 170],
    ["the empty string", ""],
  ])("refuses %s", (_case, memoryId) => {
    expect(() => toCamelKeys(assertionId(memoryId))).toThrow(/assertionId\.memoryId/);
  });
});
