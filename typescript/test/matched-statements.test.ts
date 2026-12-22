import { expect, it } from "vitest";

import { BrainHttpClient } from "../src/http/index.js";

const eventAtUnixNanos = 9_007_199_254_740_993n;
const facts = [
  { text: "Ana moved to Pune", subject: "Ana", eventAtUnixNanos, polarity: "positive" as const },
  { text: "Ana likes tea", subject: "Ana", eventAtUnixNanos: null, polarity: "negative" as const },
];

function recallHttp(body: string) {
  const client = new BrainHttpClient({
    baseUrl: "https://brain.example.test",
    apiKey: "brain_test-key",
    fetch: async () => new Response(body, { headers: { "content-type": "application/json" } }),
  });
  return client.recall({ query: "Ana" });
}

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
