import { expect, it } from "vitest";

import { BrainHttpClient } from "../src/http/index.js";
import { fromCbor, toCbor } from "../src/wire/cbor.js";
import {
  AnswerShapeWire,
  MemoryKindWire,
  RetrieverNameWire,
  ShapeDispositionWire,
  decodeRecallResponse,
  encodeRecallResponse,
  type MemoryResult,
  type RecallResponseFrame,
} from "../src/wire/types.js";

const eventAtUnixNanos = 9_007_199_254_740_993n;
const facts = [
  { text: "Ana moved to Pune", subject: "Ana", eventAtUnixNanos },
  { text: "Ana likes tea", subject: "Ana", eventAtUnixNanos: null },
];

const hit: MemoryResult = {
  memoryId: 1n,
  text: "Ana moved to Pune and likes tea",
  similarityScore: 0.75,
  confidence: 1,
  salience: 0.5,
  kind: MemoryKindWire.Semantic,
  spaceId: new Uint8Array(16),
  sessionId: 0n,
  createdAtUnixNanos: 1n,
  lastAccessedAtUnixNanos: 1n,
  edges: null,
  contributingRetrievers: [RetrieverNameWire.Statement],
  matchedStatements: facts,
  fusedScore: 0.5,
  rerankScore: null,
  salienceInitial: 0.5,
  accessCount: 0,
  lsn: 1n,
  flags: 0,
  consolidatedAtUnixNanos: null,
  occurredAtUnixNanos: null,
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
  memories: [hit],
  isFinal: true,
  cumulativeCount: 1,
  estimatedRemaining: 0,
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
        matched_statements: [
          { text: "Ana moved to Pune", subject: "Ana", event_at_unix_nanos: eventAtUnixNanos },
          { text: "Ana likes tea", subject: "Ana", event_at_unix_nanos: null },
        ],
      },
    ],
  });
  const wire = fromCbor(bytes, true) as Map<string, unknown>;
  const [wireHit] = wire.get("memories") as [Map<string, unknown>];
  expect([...wireHit.keys()].slice(0, 4)).toEqual([
    "memory_id",
    "text",
    "matched_statements",
    "similarity_score",
  ]);
  expect(decodeRecallResponse(bytes).memories).toEqual([hit]);
});

it("round-trips an explicit empty native recall fact array", () => {
  const emptyHit = { ...hit, contributingRetrievers: [], matchedStatements: [] };
  const bytes = encodeRecallResponse({ ...frame, memories: [emptyHit] });
  expect(fromCbor(bytes)).toMatchObject({ memories: [{ matched_statements: [] }] });
  expect(decodeRecallResponse(bytes).memories).toEqual([emptyHit]);
});

it("rejects an omitted native recall fact array", () => {
  const wire = fromCbor(encodeRecallResponse(frame), true) as Map<string, unknown>;
  const [wireHit] = wire.get("memories") as [Map<string, unknown>];
  wireHit.delete("matched_statements");

  expect(() => decodeRecallResponse(toCbor(wire))).toThrow("missing field: matched_statements");
});

it("maps an unfamiliar native recall retriever to Unknown", () => {
  const wire = fromCbor(encodeRecallResponse(frame), true) as Map<string, unknown>;
  const [wireHit] = wire.get("memories") as [Map<string, unknown>];
  wireHit.set("contributing_retrievers", [0, 42]);

  expect(decodeRecallResponse(toCbor(wire)).memories).toEqual([
    {
      ...hit,
      contributingRetrievers: [RetrieverNameWire.Semantic, RetrieverNameWire.Unknown],
    },
  ]);
});

it("reads HTTP recall facts with exact bigint and null timestamps", async () => {
  const { memories } = await recallHttp(`{"memories":[
    {"memory_id":"1","contributing_retrievers":["statement"],"matched_statements":[
      {"text":"Ana moved to Pune","subject":"Ana","event_at_unix_nanos":${eventAtUnixNanos}},
      {"text":"Ana likes tea","subject":"Ana","event_at_unix_nanos":null}
    ]},
    {"memory_id":"2","contributing_retrievers":[],"matched_statements":[]}
  ]}`);

  expect(memories).toMatchObject([
    { matchedStatements: facts, contributingRetrievers: ["statement"] },
    { matchedStatements: [], contributingRetrievers: [] },
  ]);
});

it("rejects an omitted HTTP recall fact array", async () => {
  await expect(recallHttp('{"memories":[{"memory_id":"1"}]}')).rejects.toThrow(SyntaxError);
});

it("maps an unfamiliar HTTP recall retriever to unknown", async () => {
  const { memories } = await recallHttp(
    '{"memories":[{"memory_id":"1","contributing_retrievers":["semantic","future_retriever"],"matched_statements":[]}]}',
  );
  expect(memories).toMatchObject([
    { matchedStatements: [], contributingRetrievers: ["semantic", "unknown"] },
  ]);
});
