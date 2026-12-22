import { expect, it } from "vitest";

import { BrainHttpClient } from "../src/http/index.js";
import { fromCbor, toCbor } from "../src/wire/cbor.js";
import {
  AnswerShapeWire,
  MemoryKindWire,
  RetrieverNameWire,
  RecallRelevanceWire,
  ShapeDispositionWire,
  decodeRecallResponse,
  encodeRecallResponse,
  type MemoryResult,
  type RecallResponseFrame,
} from "../src/wire/types.js";

const eventAtUnixNanos = 9_007_199_254_740_993n;
const facts = [
  { text: "Ana moved to Pune", subject: "Ana", eventAtUnixNanos, polarity: "positive" as const },
  { text: "Ana likes tea", subject: "Ana", eventAtUnixNanos: null, polarity: "negative" as const },
];

const hit: MemoryResult = {
  memoryId: 1n,
  text: "Ana moved to Pune and likes tea",
  attachments: [],
  similarityScore: 0.75,
  confidence: 1,
  salienceNow: 0.5,
  kind: MemoryKindWire.Semantic,
  spaceId: new Uint8Array(16),
  sessionId: 0n,
  sessionOrdinal: null,
  lifecycle: { state: "current" },
  counts: {
    state: "exact",
    value: { statements: 2n, entities: 1n, people: 1n, relations: 0n, linksIn: 0n, linksOut: 0n },
  },
  pipeline: { state: "settled" },
  matchedQuestion: null,
  ingestedAt: 1n,
  edges: null,
  contributingRetrievers: [RetrieverNameWire.Statement],
  speaker: null,
  matchedStatements: facts,
  exchange: [
    {
      memoryId: 2n ** 100n,
      text: "",
      createdAt: null,
      promotedAssertion: null,
      ingestedAt: 1n,
      speaker: null,
      attachments: [],
      matched: false,
    },
    {
      memoryId: 1n,
      text: "Ana moved to Pune and likes tea",
      createdAt: {
        value: { kind: "instant", nanos: eventAtUnixNanos },
        precision: "Nanos",
        zone: null,
      },
      promotedAssertion: null,
      ingestedAt: 2n,
      speaker: null,
      attachments: [],
      matched: true,
    },
  ],
  fusedScore: 0.5,
  rerankScore: null,
  salienceInitial: 0.5,
  lsn: 1n,
  flags: 0,
  consolidatedAtUnixNanos: null,
  createdAt: null,
  promotedAssertion: null,
  edgesOutCount: 0,
  edgesInCount: 0,
  graph: null,
};

const frame: RecallResponseFrame = {
  shape: AnswerShapeWire.Passages,
  shapeDisposition: ShapeDispositionWire.NotDeclared,
  emptyReason: null,
  emptiedByState: null,
  cell: null,
  claims: [],
  claimsNextCursor: new Uint8Array(),
  evidenceComplete: true,
  relevance: RecallRelevanceWire.Unjudged,
  memories: [hit],
  isFinal: true,
  cumulativeCount: 1,
  estimatedRemaining: 0,
  settledThroughLsn: 0n,
  acceptedWriteLsn: 0n,
};

function recallHttp(body: string) {
  const client = new BrainHttpClient({
    baseUrl: "https://brain.example.test",
    apiKey: "brain_test-key",
    fetch: async () => new Response(body, { headers: { "content-type": "application/json" } }),
  });
  return client.recall({ query: "Ana" });
}

it("round-trips native recall facts with exact bigint and null timestamps", () => {
  const bytes = encodeRecallResponse(frame);
  expect(fromCbor(bytes)).toMatchObject({
    memories: [
      {
        contributing_retrievers: [3],
        ingested_at: 1,
        exchange: [
          { memory_id: 2n ** 100n, ingested_at: 1 },
          {
            memory_id: 1,
            ingested_at: 2,
            created_at: { value: { Instant: eventAtUnixNanos }, precision: "Nanos", zone: null },
          },
        ],
        matched_statements: [
          {
            text: "Ana moved to Pune",
            subject: "Ana",
            event_at_unix_nanos: eventAtUnixNanos,
            polarity: "positive",
          },
          {
            text: "Ana likes tea",
            subject: "Ana",
            event_at_unix_nanos: null,
            polarity: "negative",
          },
        ],
      },
    ],
  });
  const wire = fromCbor(bytes, true) as Map<string, unknown>;
  const [wireHit] = wire.get("memories") as [Map<string, unknown>];
  const [undatedMember] = wireHit.get("exchange") as [Map<string, unknown>];
  expect(undatedMember.has("created_at")).toBe(false);
  expect(wireHit.has("created_at")).toBe(false);
  expect([...wireHit.keys()].slice(0, 6)).toEqual([
    "speaker",
    "memory_id",
    "text",
    "matched_statements",
    "matched_question",
    "exchange",
  ]);
  expect(decodeRecallResponse(bytes).memories).toEqual([hit]);
});

it("round-trips an explicit empty native recall fact array", () => {
  const emptyHit = { ...hit, contributingRetrievers: [], matchedStatements: [] };
  const bytes = encodeRecallResponse({ ...frame, memories: [emptyHit] });
  expect(fromCbor(bytes)).toMatchObject({ memories: [{ matched_statements: [] }] });
  expect(decodeRecallResponse(bytes).memories).toEqual([emptyHit]);
});

it("rejects an omitted native recall exchange", () => {
  const wire = fromCbor(encodeRecallResponse(frame), true) as Map<string, unknown>;
  const [wireHit] = wire.get("memories") as [Map<string, unknown>];
  wireHit.delete("exchange");
  expect(() => decodeRecallResponse(toCbor(wire))).toThrow("missing field: exchange");
});

it("rejects an omitted native recall fact array", () => {
  const wire = fromCbor(encodeRecallResponse(frame), true) as Map<string, unknown>;
  const [wireHit] = wire.get("memories") as [Map<string, unknown>];
  wireHit.delete("matched_statements");

  expect(() => decodeRecallResponse(toCbor(wire))).toThrow("missing field: matched_statements");
});

it("rejects an unfamiliar native recall retriever", () => {
  const wire = fromCbor(encodeRecallResponse(frame), true) as Map<string, unknown>;
  const [wireHit] = wire.get("memories") as [Map<string, unknown>];
  wireHit.set("contributing_retrievers", [0, 42]);

  expect(() => decodeRecallResponse(toCbor(wire))).toThrow();
});

it("reads HTTP recall facts with exact bigint and null timestamps", async () => {
  const createdAt = `{"value":{"instant":"${eventAtUnixNanos}"},"precision":"nanos"}`;
  const { memories } = await recallHttp(`{"memories":[
    {"memory_id":"1","creator":null,"ingested_at":"2","created_at":${createdAt},
     "contributing_retrievers":["statement"],"exchange":[
      {"memory_id":"1","text":null,"creator":null,"ingested_at":"2","matched":true,
       "created_at":${createdAt}}
    ],"matched_statements":[
      {"text":"Ana moved to Pune","subject":"Ana","event_at_unix_nanos":${eventAtUnixNanos},"polarity":"positive"},
      {"text":"Ana likes tea","subject":"Ana","event_at_unix_nanos":null,"polarity":"negative"}
    ]},
    {"memory_id":"2","creator":null,"ingested_at":"3","contributing_retrievers":[],"exchange":[],"matched_statements":[]}
  ],"settled_through_lsn":"0","accepted_write_lsn":"0"}`);

  expect(memories).toMatchObject([
    {
      matchedStatements: facts,
      contributingRetrievers: ["statement"],
      exchange: [
        {
          memoryId: "1",
          text: null,
          createdAt: { value: { instant: eventAtUnixNanos }, precision: "nanos" },
          ingestedAt: 2n,
          matched: true,
        },
      ],
    },
    { matchedStatements: [], contributingRetrievers: [] },
  ]);
});

it.each(["exchange", "matched_statements"] as const)(
  "rejects omitted HTTP recall %s",
  async (field) => {
    const arrays = { exchange: [], matched_statements: [] };
    const { [field]: _omitted, ...remaining } = arrays;
    const body = JSON.stringify({
      memories: [{ memory_id: "1", creator: null, ingested_at: "2", ...remaining }],
      settled_through_lsn: "0",
      accepted_write_lsn: "0",
    });
    await expect(recallHttp(body)).rejects.toThrow(`expected ${field} to be an array`);
  },
);

it("maps an unfamiliar HTTP recall retriever to unknown", async () => {
  const { memories } = await recallHttp(
    '{"memories":[{"memory_id":"1","creator":null,"ingested_at":"2","contributing_retrievers":["semantic","future_retriever"],"exchange":[],"matched_statements":[]}],"settled_through_lsn":"0","accepted_write_lsn":"0"}',
  );
  expect(memories).toMatchObject([
    { matchedStatements: [], contributingRetrievers: ["semantic", "unknown"] },
  ]);
});
