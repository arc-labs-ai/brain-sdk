import { describe, expect, it } from "vitest";

import { BrainHttpClient } from "../../src/http/index.js";
import { stringifyJsonWithBigInts } from "../../src/http/json.js";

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
  assertion_times: [],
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
  assertion_times: [],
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

function recallSet(overrides: Record<string, unknown> = {}) {
  return {
    holder: ada,
    spans: [
      {
        readings: [{ label: "pet", kind: "relation" }],
        relaxed: false,
        occurrences: { occurrences: 2, open_ended: 1, possibly_restated: 0 },
      },
      { readings: [{ label: "friend", kind: "relation_of" }], relaxed: true },
    ],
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
        role: "object",
        occurrences: [{ memory_id: "9007199254740993", session_ordinal: 3, at_unix_nanos: 5 }],
        occurrence_total: 2,
        evidence: { type: "quote", memory_id: "9007199254740993", text: null },
      },
    ],
    total: 2,
    truncation: "budget",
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

function body(memories: unknown[], sets: unknown[], omitted: string[] = [], paths: unknown[] = []) {
  return stringifyJsonWithBigInts({
    shape: "passages",
    memories,
    sets,
    paths,
    checked_answer: null,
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
  it("decodes a hit's claims, the response's sets and the omitted evidence", async () => {
    const out = await recallHttp(
      body([hit([entityClaim, literalClaim]), hit([])], [recallSet()], ["sets"]),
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
        assertionTimes: [],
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
        assertionTimes: [],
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
    expect(out.sets).toHaveLength(1);
    const [only] = out.sets;
    expect(only?.spans).toEqual([
      {
        readings: [{ label: "pet", kind: "relation" }],
        relaxed: false,
        occurrences: { occurrences: 2, openEnded: 1, possiblyRestated: 0 },
      },
      { readings: [{ label: "friend", kind: "relation_of" }], relaxed: true },
    ]);
    expect(only?.total).toBe(2);
    expect(only?.truncation).toBe("budget");
    expect(only?.members[0]).toMatchObject({
      role: "object",
      occurrenceTotal: 2,
      evidence: { type: "quote", memoryId: "9007199254740993", text: null },
    });
    expect(only?.members[0]?.claim.value).toEqual({
      type: "quantity",
      value: "2.5",
      high: "3",
      unit: "kg",
    });
    expect(only?.members[0]?.occurrences).toEqual([
      { memoryId: "9007199254740993", sessionOrdinal: 3, atUnixNanos: 5n },
    ]);
    expect(out.trace?.diagnostics.omittedEvidence).toEqual(["sets"]);
  });

  it("an empty recall carries no claims and no sets", async () => {
    const out = await recallHttp(body([hit([])], []));
    expect(out.memories[0]?.claims).toEqual([]);
    expect(out.sets).toEqual([]);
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
      body(
        [hit([claim])],
        [
          recallSet({
            spans: [{ readings: [{ label: "pet", kind: "a_reading" }], relaxed: false }],
          }),
        ],
        ["tomorrow"],
      ),
    );
    expect(out.memories[0]?.claims[0]).toMatchObject({
      relation: { class: "unknown", label: "x" },
      value: { type: "unknown" },
      kind: "unknown",
      currency: "unknown",
    });
    expect(out.sets[0]?.spans[0]?.readings[0]?.kind).toBe("unknown");
    expect(out.trace?.diagnostics.omittedEvidence).toEqual(["unknown"]);
  });

  function firstItem<T>(items: readonly T[]): T {
    const [item] = items;
    if (item === undefined) throw new Error("fixture list is empty");
    return item;
  }

  const setMember = firstItem(recallSet().members);
  const setOccurrence = firstItem(setMember.occurrences);
  const setSpan = firstItem(recallSet().spans);

  it("accepts a quote citing a listed occurrence", async () => {
    const out = await recallHttp(body([], [recallSet()]));
    const member = out.sets[0]?.members[0];
    expect(member?.evidence).toEqual({
      type: "quote",
      memoryId: member?.occurrences[0]?.memoryId,
      text: null,
    });
  });

  it("refuses a quote citing an unlisted occurrence", async () => {
    const set = recallSet({
      members: [{ ...setMember, evidence: { ...setMember.evidence, memory_id: "171" } }],
    });
    await expect(recallHttp(body([], [set]))).rejects.toThrow(
      /sets\.members\.evidence\.memory_id must match a listed occurrence/,
    );
  });

  const maxMemoryId = "340282366920938463463374607431768211455";

  function setWithMemoryId(memory_id: string) {
    return recallSet({
      members: [
        {
          ...setMember,
          occurrences: [{ ...setOccurrence, memory_id }],
          evidence: { ...setMember.evidence, memory_id },
        },
      ],
    });
  }

  it("accepts the largest native memory ID as a decimal string", async () => {
    const out = await recallHttp(body([], [setWithMemoryId(maxMemoryId)]));
    expect(out.sets[0]?.members[0]).toMatchObject({
      occurrences: [{ memoryId: maxMemoryId }],
      evidence: { type: "quote", memoryId: maxMemoryId },
    });
  });

  it("refuses a memory ID above the native maximum", async () => {
    const set = setWithMemoryId("340282366920938463463374607431768211456");
    await expect(recallHttp(body([], [set]))).rejects.toThrow(/sets\.members\.occurrences/);
  });

  const maxU64 = 18_446_744_073_709_551_615n;

  it.each([
    ["session_ordinal", -1],
    ["session_ordinal", 1.5],
    ["session_ordinal", maxU64 + 1n],
    ["at_unix_nanos", -5],
    ["at_unix_nanos", maxU64 + 1n],
  ])("refuses invalid occurrence %s (%s)", async (field, value) => {
    const occurrences = [{ ...setOccurrence, [field]: value }];
    const set = recallSet({ members: [{ ...setMember, occurrences }] });
    await expect(recallHttp(body([], [set]))).rejects.toThrow(/sets\.members\.occurrences/);
  });

  it.each([
    ["memory_id", 170],
    ["memory_id", "340282366920938463463374607431768211456"],
    ["session_ordinal", -1],
  ])("refuses invalid claim source %s (%s)", async (field, value) => {
    const sources = { count: 1, first: [{ memory_id: "170", session_ordinal: 1, [field]: value }] };
    const claim = { ...setMember.claim, sources };
    const set = recallSet({ members: [{ ...setMember, claim }] });
    for (const response of [body([], [set]), body([hit([claim])], [])]) {
      await expect(recallHttp(response)).rejects.toThrow(/claims\.sources\.first/);
    }
  });

  it("accepts the largest native occurrence and claim source scalars", async () => {
    const occurrences = [{ ...setOccurrence, session_ordinal: maxU64, at_unix_nanos: maxU64 }];
    const sources = { count: 1, first: [{ memory_id: maxMemoryId, session_ordinal: maxU64 }] };
    const claim = { ...setMember.claim, sources };
    const set = recallSet({ members: [{ ...setMember, occurrences, claim }] });
    const out = await recallHttp(body([hit([claim])], [set]));
    const first = [{ memoryId: maxMemoryId, sessionOrdinal: maxU64 }];
    expect(out.sets[0]?.members[0]).toMatchObject({
      occurrences: [{ sessionOrdinal: maxU64, atUnixNanos: maxU64 }],
      claim: { sources: { first } },
    });
    expect(out.memories[0]?.claims[0]?.sources.first).toEqual(first);
  });

  it.each([
    [
      "a numeric occurrence memory ID",
      { occurrences: [{ ...setOccurrence, memory_id: 170 }], evidence: { type: "hit", rank: 0 } },
    ],
    ["a fractional occurrence total", { occurrence_total: 2.5 }],
    ["a fractional rank", { evidence: { type: "hit", rank: 0.5 } }],
  ])("refuses %s in a set member", async (_case, overrides) => {
    const set = recallSet({ members: [{ ...setMember, ...overrides }] });
    await expect(recallHttp(body([hit([])], [set]))).rejects.toThrow(/sets\.members\./);
  });

  it("decodes an unfamiliar set evidence tag as unknown", async () => {
    const set = recallSet({
      members: [{ ...setMember, evidence: { type: "a_tag_from_tomorrow" } }],
    });
    const out = await recallHttp(body([], [set]));
    expect(out.sets[0]?.members[0]?.evidence).toEqual({ type: "unknown" });
  });

  it.each<[string, string]>([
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
    [
      "an untruncated set whose total disagrees",
      body([], [recallSet({ members: [], truncation: null })]),
    ],
    ["a set without truncation", body([], [recallSet({ truncation: undefined })])],
    [
      "an uncut member whose occurrence total exceeds its listed occurrences",
      body([], [recallSet({ total: 1, truncation: null })]),
    ],
    [
      "a truncated member whose occurrence total is below its listed occurrences",
      body([], [recallSet({ members: [{ ...setMember, occurrence_total: 0 }] })]),
    ],
    ...["0x1", "01"].map((memory_id): [string, string] => [
      `a set occurrence with memory ID ${memory_id}`,
      body(
        [],
        [
          recallSet({
            members: [{ ...setMember, occurrences: [{ ...setOccurrence, memory_id }] }],
          }),
        ],
      ),
    ]),
    [
      "a member quote with a nondecimal memory ID",
      body(
        [],
        [
          recallSet({
            members: [{ ...setMember, evidence: { ...setMember.evidence, memory_id: "abc" } }],
          }),
        ],
      ),
    ],
    [
      "a set member without evidence",
      body([], [recallSet({ members: [{ ...setMember, evidence: undefined }] })]),
    ],
    [
      "a hit with a negative rank",
      body(
        [hit([])],
        [recallSet({ members: [{ ...setMember, evidence: { type: "hit", rank: -1 } }] })],
      ),
    ],
    [
      "a set span with a nonboolean relaxed flag",
      body([], [recallSet({ spans: [{ ...setSpan, relaxed: "no" }] })]),
    ],
    [
      "a set span with a negative open-ended occurrence count",
      body(
        [],
        [
          recallSet({
            spans: [{ ...setSpan, occurrences: { ...setSpan.occurrences, open_ended: -1 } }],
          }),
        ],
      ),
    ],
    [
      "a set member without a role",
      body([], [recallSet({ members: [{ ...setMember, role: undefined }] })]),
    ],
    [
      "a truncated set whose total is below its listed members",
      body([], [recallSet({ total: 0 })]),
    ],
    [
      "a quote over 160 UTF-8 bytes",
      body(
        [],
        [
          recallSet({
            members: [
              {
                claim: literalClaim,
                role: "object",
                occurrences: [{ memory_id: "1", session_ordinal: null, at_unix_nanos: 5 }],
                occurrence_total: 1,
                evidence: { type: "quote", memory_id: "1", text: "é".repeat(81) },
              },
            ],
            total: 1,
            truncation: null,
          }),
        ],
      ),
    ],
  ])("refuses %s", async (_case, text) => {
    await expect(recallHttp(text)).rejects.toThrow(/invalid recall field/);
  });

  it("decodes seven uncut sets with undated hit evidence", async () => {
    const undated = recallSet({
      members: [
        {
          claim: literalClaim,
          role: "subject",
          occurrences: [{ memory_id: "170", session_ordinal: null, at_unix_nanos: null }],
          occurrence_total: 1,
          evidence: { type: "hit", rank: 0 },
        },
      ],
      total: 1,
      truncation: null,
    });
    const out = await recallHttp(body([hit([])], Array(7).fill(undated)));
    expect(out.sets).toHaveLength(7);
    expect(out.sets[0]?.truncation).toBeNull();
    expect(out.sets[0]?.total).toBe(out.sets[0]?.members.length);
    expect(out.sets[0]?.spans[0]).toMatchObject({
      relaxed: false,
      occurrences: { occurrences: 2, openEnded: 1, possiblyRestated: 0 },
    });
    expect(out.sets[0]?.members[0]).toMatchObject({
      role: "subject",
      occurrenceTotal: 1,
      evidence: { type: "hit", rank: 0 },
      occurrences: [{ memoryId: "170", sessionOrdinal: null, atUnixNanos: null }],
    });
  });

  describe("premise", () => {
    const asked = "11111111-1111-1111-1111-111111111111";
    const other = "33333333-3333-3333-3333-333333333333";
    const statement = "44444444-4444-4444-4444-444444444444";

    function withPremise(premise: unknown): string {
      return JSON.stringify({
        shape: "passages",
        memories: [],
        sets: [],
        paths: [],
        checked_answer: null,
        settled_through_lsn: "0",
        accepted_write_lsn: "0",
        premise,
      });
    }

    it("an unknown premise carries its reason and the memories it read, and no contradiction", async () => {
      const out = await recallHttp(
        withPremise({
          state: "unknown",
          asked: [asked],
          found: [],
          unknown: "extraction_pending",
          claims: [],
          memories: [
            { memory: "170", extraction: "pending", unresolved: 0 },
            { memory: "171", extraction: "settled", unresolved: 2 },
          ],
        }),
      );
      expect(out.premise).toEqual({
        state: "unknown",
        asked: [asked],
        found: [],
        unknown: "extraction_pending",
        claims: [],
        memories: [
          { memory: "170", extraction: "pending", unresolved: 0 },
          { memory: "171", extraction: "settled", unresolved: 2 },
        ],
      });
      expect(out.premise).not.toHaveProperty("contradiction");
    });

    it("a contradicted premise names how and each claim's subject basis", async () => {
      const claim = (memory: string, basis: unknown) => ({
        statement,
        memory,
        subject: other,
        basis,
      });
      const out = await recallHttp(
        withPremise({
          state: "contradicted",
          asked: [asked],
          found: [other],
          contradiction: "other_subject",
          claims: [
            claim("1", { basis: "declared", agent: "segment_creator" }),
            claim("2", { basis: "composer", label: "pro_form" }),
            claim("3", { basis: "composer", label: null }),
            claim("4", { basis: "unrecorded" }),
          ],
          memories: [{ memory: "1", extraction: "read_fault", unresolved: 1 }],
        }),
      );
      expect(out.premise?.state).toBe("contradicted");
      expect(out.premise?.contradiction).toBe("other_subject");
      expect(out.premise).not.toHaveProperty("unknown");
      expect(out.premise?.claims).toEqual([
        {
          statement,
          memory: "1",
          subject: other,
          basis: { basis: "declared", agent: "segment_creator" },
        },
        { statement, memory: "2", subject: other, basis: { basis: "composer", label: "pro_form" } },
        { statement, memory: "3", subject: other, basis: { basis: "composer", label: null } },
        { statement, memory: "4", subject: other, basis: { basis: "unrecorded" } },
      ]);
      expect(out.premise?.memories).toEqual([
        { memory: "1", extraction: "read_fault", unresolved: 1 },
      ]);
    });

    it("a premise name this build does not know reads as unknown", async () => {
      const out = await recallHttp(
        withPremise({
          state: "a_state_from_tomorrow",
          asked: [],
          found: [],
          contradiction: "a_contradiction_from_tomorrow",
          claims: [
            {
              statement,
              memory: "1",
              subject: asked,
              basis: { basis: "declared", agent: "an_agent_from_tomorrow" },
            },
            {
              statement,
              memory: "2",
              subject: asked,
              basis: { basis: "composer", label: "a_label_from_tomorrow" },
            },
            { statement, memory: "3", subject: asked, basis: { basis: "a_basis_from_tomorrow" } },
          ],
          memories: [{ memory: "1", extraction: "an_outcome_from_tomorrow", unresolved: 0 }],
        }),
      );
      expect(out.premise?.state).toBe("unknown");
      expect(out.premise?.unknown).toBeUndefined();
      expect(out.premise?.contradiction).toBe("unknown");
      expect(out.premise?.claims.map((claim) => claim.basis)).toEqual([
        { basis: "declared", agent: "unknown" },
        { basis: "composer", label: "unknown" },
        { basis: "unknown" },
      ]);
      expect(out.premise?.memories[0]?.extraction).toBe("unknown");
    });
  });

  it("refuses a hit without claims", async () => {
    const { claims: _omitted, ...withoutClaims } = hit([]);
    await expect(recallHttp(body([withoutClaims], []))).rejects.toThrow(
      "expected claims to be an array in a recall hit",
    );
  });
});

describe("HTTP recall paths", () => {
  const vet = { id: "22222222-2222-2222-2222-222222222222", name: "Dr. Lee", kind: "person" };
  const clinic = { type: "literal", text: "Northside Clinic" };
  const sees = {
    evidence: { type: "claim", statement_id: "33333333-3333-3333-3333-333333333333" },
    relation: { class: "sense", label: "sees" },
    direction: "forward",
    from: ada,
    to: { type: "entity", entity: vet, classes: ["vet"] },
    memories: [{ memory_id: "170", quote: "Ada sees Dr. Lee" }],
  };
  const worksAt = {
    evidence: { type: "claim", statement_id: "44444444-4444-4444-4444-444444444444" },
    relation: { class: "declared", label: "works_at" },
    direction: "backward",
    from: vet,
    to: clinic,
    memories: [{ memory_id: "171", quote: null }],
  };

  function path(overrides: Record<string, unknown> = {}) {
    return {
      anchor: { entity: ada, operand: 0, ambiguous: false },
      edges: [sees, worksAt],
      answer: clinic,
      completion: { state: "complete" },
      score: 0.5,
      truncated_steps: 1,
      ...overrides,
    };
  }

  const partial = path({
    anchor: { entity: ada, operand: 1, ambiguous: true },
    edges: [sees],
    answer: null,
    completion: { state: "partial", reached: 1, of: 2, stop: "no_edge" },
    score: 0.25,
    truncated_steps: 0,
  });

  function withPaths(paths: unknown[], extra: Record<string, unknown> = {}): string {
    return JSON.stringify({
      shape: "passages",
      memories: [],
      sets: [],
      paths,
      checked_answer: null,
      settled_through_lsn: "0",
      accepted_write_lsn: "0",
      ...extra,
    });
  }

  it("decodes complete and partial paths with their answer and completion", async () => {
    const out = await recallHttp(withPaths([path(), partial]));
    expect(out.paths).toHaveLength(2);
    const [complete, stopped] = out.paths;
    expect(complete?.answer).toEqual({ type: "literal", text: "Northside Clinic" });
    expect(complete?.completion).toEqual({ state: "complete" });
    expect(complete?.truncatedSteps).toBe(1);
    expect(complete?.edges[1]).toMatchObject({
      direction: "backward",
      relation: { class: "declared", label: "works_at" },
      memories: [{ memoryId: "171", quote: null }],
    });
    expect(stopped?.anchor.ambiguous).toBe(true);
    expect(stopped?.answer).toBeNull();
    expect(stopped?.completion).toEqual({ state: "partial", reached: 1, of: 2, stop: "no_edge" });
  });

  it("a path stopped by kind_mismatch may reach every relation", async () => {
    const out = await recallHttp(
      withPaths([
        path({
          answer: null,
          completion: { state: "partial", reached: 2, of: 2, stop: "kind_mismatch" },
        }),
      ]),
    );
    expect(out.paths[0]?.completion).toMatchObject({ stop: "kind_mismatch" });
  });

  it("names a stop or direction this build does not know as unknown", async () => {
    const out = await recallHttp(
      withPaths([
        path({
          edges: [{ ...sees, direction: "sideways" }],
          answer: null,
          completion: { state: "partial", reached: 1, of: 2, stop: "a_stop_from_tomorrow" },
        }),
      ]),
    );
    expect(out.paths[0]?.edges[0]?.direction).toBe("unknown");
    expect(out.paths[0]?.completion).toMatchObject({ stop: "unknown" });
  });

  it.each([
    ["a complete path without an answer", [path({ answer: null })]],
    [
      "a complete path whose answer is not its last edge's far end",
      [path({ answer: { type: "literal", text: "Eastside" } })],
    ],
    ["a complete path without edges", [path({ edges: [] })]],
    ["a partial path with an answer", [{ ...partial, answer: clinic }]],
    ["a partial path listing more edges than it reached", [{ ...partial, edges: [sees, worksAt] }]],
    [
      "a partial path that reached every relation without a kind mismatch",
      [{ ...partial, completion: { state: "partial", reached: 1, of: 1, stop: "rows" } }],
    ],
    ["truncated steps past the edges", [path({ truncated_steps: 3 })]],
    ["paths over six", Array(7).fill(path())],
    ["a path over eight edges", [path({ edges: Array(9).fill(sees), answer: sees.to })]],
    [
      "an edge over two memories",
      [path({ edges: [sees, { ...worksAt, memories: Array(3).fill(worksAt.memories[0]) }] })],
    ],
    [
      "a path quote over 160 UTF-8 bytes",
      [
        path({
          edges: [sees, { ...worksAt, memories: [{ memory_id: "1", quote: "é".repeat(81) }] }],
        }),
      ],
    ],
    [
      "a path memory ID that is not a decimal string",
      [path({ edges: [sees, { ...worksAt, memories: [{ memory_id: "abc", quote: null }] }] })],
    ],
    [
      "a path memory ID above the native maximum",
      [
        path({
          edges: [
            sees,
            {
              ...worksAt,
              memories: [{ memory_id: "340282366920938463463374607431768211456", quote: null }],
            },
          ],
        }),
      ],
    ],
  ])("refuses %s", async (_case, paths) => {
    await expect(recallHttp(withPaths(paths))).rejects.toThrow(/invalid recall field/);
  });

  it("refuses a response without paths", async () => {
    const { paths: _omitted, ...without } = JSON.parse(withPaths([])) as Record<string, unknown>;
    await expect(recallHttp(JSON.stringify(without))).rejects.toThrow(
      /invalid recall field: paths/,
    );
  });

  it("a walk cut short at the deadline is degraded graph_walk and traced", async () => {
    const out = await recallHttp(
      withPaths([], {
        degraded: "graph_walk",
        trace: {
          diagnostics: { omitted_evidence: [] },
          walk: {
            depths: [
              { rows_allowed: 64, rows_read: 3, states_expanded: 1, pruned: 0, truncated: 1 },
            ],
            refused: {
              superseded: 1,
              denied: 0,
              modality: 2,
              unbound: 0,
              not_admitted: 0,
              out_of_window: 1,
            },
            cycles_skipped: 0,
            witness_rejects: 1,
            stop: { reason: "deadline", depth: 2 },
            reads: 3,
            elapsed_us: 420,
            slowest_read_us: 180,
            paths: [{ complete: false, reserved: 0 }],
          },
        },
      }),
    );
    expect(out.degraded).toBe("graph_walk");
    expect(out.trace?.walk).toMatchObject({
      depths: [{ rowsAllowed: 64, rowsRead: 3, statesExpanded: 1, pruned: 0, truncated: 1 }],
      refused: { notAdmitted: 0, outOfWindow: 1 },
      stop: { reason: "deadline", depth: 2 },
      elapsedUs: 420,
      paths: [{ complete: false, reserved: 0 }],
    });
  });

  it("a premise held only by another subject is unknown with other_holder", async () => {
    const out = await recallHttp(
      withPaths([], {
        premise: {
          state: "unknown",
          asked: ["55555555-5555-5555-5555-555555555555"],
          found: [ada.id],
          unknown: "other_holder",
          claims: [],
          memories: [],
        },
      }),
    );
    expect(out.premise?.unknown).toBe("other_holder");
    expect(out.premise?.found).toEqual([ada.id]);
  });
});
