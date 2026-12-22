import { describe, expect, it } from "vitest";

import { BrainHttpClient } from "../../src/http/index.js";

const eventAtUnixNanos = 9_007_199_254_740_993n;
const ada = { id: "11111111-1111-1111-1111-111111111111", name: "Ada", kind: "person" };

const entityClaim = {
  holder: ada,
  subject_text: "Ada",
  relation: { class: "property", label: "pet", cardinality: "one" },
  value: {
    type: "entity",
    entity: { id: "22222222-2222-2222-2222-222222222222", name: "Rex", kind: null },
    classes: ["dog"],
  },
  polarity: "positive",
  modality: "actual",
  kind: "state",
  event_at_unix_nanos: "__EVENT__",
  currency: "current",
  sources: { count: 1, first: [{ memory_id: "170", session_ordinal: 4 }] },
};

const literalClaim = {
  holder: null,
  subject_text: "Dark mode",
  relation: { class: "sense", label: "reduces" },
  value: { type: "literal", text: "glare" },
  polarity: "negative",
  modality: "possible",
  kind: "event",
  event_at_unix_nanos: null,
  currency: "superseded",
  sources: {
    count: 4,
    first: [
      { memory_id: "170", session_ordinal: null },
      { memory_id: "171", session_ordinal: null },
      { memory_id: "172", session_ordinal: 2 },
    ],
  },
};

function facet(overrides: Record<string, unknown> = {}) {
  return {
    holder: ada,
    key: { label: "pet", kind: "relation" },
    members: [
      {
        claim: {
          ...literalClaim,
          holder: ada,
          relation: { class: "holding", label: "pet" },
          value: { type: "quantity", value: "2.5", high: "3", unit: "kg" },
          currency: "ended",
          sources: { count: 0, first: [] },
        },
        occurrences: [{ memory_id: "171", session_ordinal: 3, at_unix_nanos: 5, quote: null }],
      },
    ],
    total: 2,
    truncated: true,
    ...overrides,
  };
}

function hit(claims: unknown[]) {
  return {
    memory_id: "170",
    creator: null,
    ingested_at: "1",
    contributing_retrievers: ["statement"],
    exchange: [],
    claims,
  };
}

function body(memories: unknown[], facets: unknown[], omitted: string[] = []) {
  return JSON.stringify({
    shape: "passages",
    memories,
    facets,
    settled_through_lsn: "0",
    accepted_write_lsn: "0",
    trace: { diagnostics: { omitted_evidence: omitted } },
  }).replace('"__EVENT__"', eventAtUnixNanos.toString());
}

function recallHttp(text: string) {
  const client = new BrainHttpClient({
    baseUrl: "https://brain.example.test",
    apiKey: "brain_test-key",
    fetch: async () => new Response(text, { headers: { "content-type": "application/json" } }),
  });
  return client.recall({ query: "Ada" });
}

describe("HTTP recall evidence", () => {
  it("decodes a hit's claims, the response's facets and the omitted evidence", async () => {
    const out = await recallHttp(
      body([hit([entityClaim, literalClaim]), hit([])], [facet()], ["facets"]),
    );
    expect(out.memories[0]?.claims).toEqual([
      {
        holder: ada,
        subjectText: "Ada",
        relation: { class: "property", label: "pet", cardinality: "one" },
        value: {
          type: "entity",
          entity: { id: "22222222-2222-2222-2222-222222222222", name: "Rex", kind: null },
          classes: ["dog"],
        },
        polarity: "positive",
        modality: "actual",
        kind: "state",
        eventAtUnixNanos,
        currency: "current",
        sources: { count: 1, first: [{ memoryId: "170", sessionOrdinal: 4 }] },
      },
      {
        holder: null,
        subjectText: "Dark mode",
        relation: { class: "sense", label: "reduces" },
        value: { type: "literal", text: "glare" },
        polarity: "negative",
        modality: "possible",
        kind: "event",
        eventAtUnixNanos: null,
        currency: "superseded",
        sources: {
          count: 4,
          first: [
            { memoryId: "170", sessionOrdinal: null },
            { memoryId: "171", sessionOrdinal: null },
            { memoryId: "172", sessionOrdinal: 2 },
          ],
        },
      },
    ]);
    expect(out.memories[1]?.claims).toEqual([]);
    expect(out.facets).toHaveLength(1);
    const [only] = out.facets;
    expect(only?.key).toEqual({ label: "pet", kind: "relation" });
    expect(only?.total).toBe(2);
    expect(only?.truncated).toBe(true);
    expect(only?.members[0]?.claim.value).toEqual({
      type: "quantity",
      value: "2.5",
      high: "3",
      unit: "kg",
    });
    expect(only?.members[0]?.occurrences).toEqual([
      { memoryId: "171", sessionOrdinal: 3, atUnixNanos: 5n, quote: null },
    ]);
    expect(out.trace?.diagnostics.omittedEvidence).toEqual(["facets"]);
  });

  it("an empty recall carries no claims and no facets", async () => {
    const out = await recallHttp(body([hit([])], []));
    expect(out.memories[0]?.claims).toEqual([]);
    expect(out.facets).toEqual([]);
    expect(out.trace?.diagnostics.omittedEvidence).toEqual([]);
  });

  it("names a value this build does not know as unknown", async () => {
    const claim = {
      ...literalClaim,
      relation: { class: "a_class_from_tomorrow", label: "x" },
      value: { type: "a_value_from_tomorrow" },
      kind: "a_kind_from_tomorrow",
      currency: "a_currency_from_tomorrow",
    };
    const out = await recallHttp(
      body([hit([claim])], [facet({ key: { label: "pet", kind: "a_key" } })], ["tomorrow"]),
    );
    expect(out.memories[0]?.claims[0]).toMatchObject({
      relation: { class: "unknown", label: "x" },
      value: { type: "unknown" },
      kind: "unknown",
      currency: "unknown",
    });
    expect(out.facets[0]?.key.kind).toBe("unknown");
    expect(out.trace?.diagnostics.omittedEvidence).toEqual(["unknown"]);
  });

  it.each([
    ["claims over six", body([hit(Array(7).fill(literalClaim))], [])],
    [
      "a source list shorter than min(count, 3)",
      body([hit([{ ...literalClaim, sources: { count: 4, first: [] } }])], []),
    ],
    [
      "an entity value with three classes",
      body(
        [hit([{ ...entityClaim, value: { ...entityClaim.value, classes: ["a", "b", "c"] } }])],
        [],
      ),
    ],
    ["facets over six", body([], Array(7).fill(facet()))],
    ["an untruncated facet whose total disagrees", body([], [facet({ truncated: false })])],
    [
      "a quote over 160 UTF-8 bytes",
      body(
        [],
        [
          facet({
            members: [
              {
                claim: literalClaim,
                occurrences: [
                  {
                    memory_id: "1",
                    session_ordinal: null,
                    at_unix_nanos: 5,
                    quote: "é".repeat(81),
                  },
                ],
              },
            ],
            total: 1,
            truncated: false,
          }),
        ],
      ),
    ],
  ])("refuses %s", async (_case, text) => {
    await expect(recallHttp(text)).rejects.toThrow(/invalid recall field/);
  });

  it("refuses a hit without claims", async () => {
    const { claims: _omitted, ...withoutClaims } = hit([]);
    await expect(recallHttp(body([withoutClaims], []))).rejects.toThrow(
      "expected claims to be an array in a recall hit",
    );
  });
});
