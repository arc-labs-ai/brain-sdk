import { describe, expect, it } from "vitest";
import { BrainHttpClient, BrainHttpError, NO_HTTP_RETRY } from "../../src/http/index.js";

const memoryId = "340282366920938463463374607431768211450";
const replacementId = "340282366920938463463374607431768211451";
const lsn = "18446744073709551615";

function mockWrites(...responses: Response[]) {
  const requests: Request[] = [];
  const client = new BrainHttpClient({
    apiKey: "brain_fixture",
    baseUrl: "http://127.0.0.1:1",
    space: "memory-notes",
    retry: { ...NO_HTTP_RETRY, maxAttempts: 2 },
    fetch: async (input, init) => {
      const request = new Request(input, init);
      requests.push(request);
      expect(request.headers.get("authorization")).toBe("Bearer brain_fixture");
      expect(request.headers.get("x-brain-space")).toBe("memory-notes");
      const response = responses.shift();
      if (response === undefined) throw new Error("unexpected request");
      return response;
    },
  });
  return { client, requests };
}

function problem(status: number, code: string, path: string): Response {
  return Response.json(
    {
      type: `urn:brain:${code}`,
      title: "Memory operation refused",
      status,
      code,
      detail: "Memory operation refused",
      instance: path,
      trace_id: "fixture-trace",
    },
    { status, headers: { "content-type": "application/problem+json" } },
  );
}

async function expectDecodeError(result: Promise<unknown>, operation: string) {
  await expect(result).rejects.toBeInstanceOf(BrainHttpError);
  await expect(result).rejects.toMatchObject({
    status: 0,
    code: "transport",
    message: expect.stringContaining(`decode memories ${operation}:`),
  });
}

async function expectProblem(result: Promise<unknown>, status: number, code: string) {
  await expect(result).rejects.toBeInstanceOf(BrainHttpError);
  await expect(result).rejects.toMatchObject({ status, code });
}

function expectRequests(requests: Request[], count: number, path: string) {
  expect(requests).toHaveLength(count);
  for (const request of requests) {
    expect(request.method).toBe("POST");
    expect(new URL(request.url).pathname).toBe(path);
  }
}

describe("scoped Memories HTTP writes", () => {
  it("encodes the client request ID only when supplied", async () => {
    const result = {
      memory_id: memoryId,
      was_deduplicated: false,
      salience: 0.5,
      ingested_at: "1",
    };
    const { client, requests } = mockWrites(Response.json(result), Response.json(result));
    const text = "Ada prefers coffee";

    await client.encode({ text, clientRequestId: "r1" });
    await client.encode({ text });

    expectRequests(requests, 2, "/v1/memories");
    expect(await requests[0]?.text()).toContain('"client_request_id":"r1"');
    expect(await requests[1]?.json()).toEqual({ text });
  });

  it("preserves statement evidence as decimal memory ID strings", async () => {
    const evidence = "340282366920938463463374607431768211455";
    const { client, requests } = mockWrites(
      Response.json({ statement_id: "1", evidence: [evidence] }),
    );

    const statement = await client.getStatement("1");

    expect(statement.evidence).toEqual([evidence]);
    expect(requests).toHaveLength(1);
    expect(requests[0]?.method).toBe("GET");
    expect(requests[0] && new URL(requests[0].url).pathname).toBe("/v1/statements/1");
  });

  it("reextracts a memory and checks the outcome and write LSN", async () => {
    const path = `/v1/memories/${memoryId}/reextract`;
    const queued = { memory_id: memoryId, outcome: "queued", write_lsn: lsn };
    const { client, requests } = mockWrites(
      Response.json(queued),
      Response.json({ ...queued, outcome: "already_extracted" }),
      Response.json({ ...queued, outcome: "other" }),
      Response.json({ ...queued, write_lsn: 9 }),
      problem(409, "memory.forgotten", path),
    );

    await expect(client.memoryReextract(memoryId)).resolves.toEqual({
      memoryId,
      outcome: "queued",
      writeLsn: lsn,
    });
    await expect(client.memoryReextract(memoryId)).resolves.toEqual({
      memoryId,
      outcome: "already_extracted",
      writeLsn: lsn,
    });
    await expectDecodeError(client.memoryReextract(memoryId), "reextract");
    await expectDecodeError(client.memoryReextract(memoryId), "reextract");
    await expectProblem(client.memoryReextract(memoryId), 409, "memory.forgotten");
    expectRequests(requests, 5, path);
    expect(requests.every((request) => request.body === null)).toBe(true);
  });

  it("restores a memory and rejects unknown outcomes and missing memories", async () => {
    const path = `/v1/memories/${memoryId}/restore`;
    const restored = { memory_id: memoryId, outcome: "restored" };
    const { client, requests } = mockWrites(
      Response.json(restored),
      Response.json({ ...restored, outcome: "already_active" }),
      Response.json({ ...restored, outcome: "other" }),
      problem(404, "resource.not_found", path),
    );

    await expect(client.memoryRestore(memoryId)).resolves.toEqual({
      memoryId,
      outcome: "restored",
    });
    await expect(client.memoryRestore(memoryId)).resolves.toEqual({
      memoryId,
      outcome: "already_active",
    });
    await expectDecodeError(client.memoryRestore(memoryId), "restore");
    await expectProblem(client.memoryRestore(memoryId), 404, "resource.not_found");
    expectRequests(requests, 4, path);
    expect(requests.every((request) => request.body === null)).toBe(true);
  });

  it("supersedes a memory with the same decimal session and request key across attempts", async () => {
    const path = `/v1/memories/${memoryId}/supersede`;
    const result = {
      memory_id: replacementId,
      superseded_id: memoryId,
      lsn,
      pending_stages: ["extractor", "future_stage"],
    };
    const { client, requests } = mockWrites(
      problem(503, "engine.unavailable", path),
      Response.json(result),
      Response.json({ ...result, lsn: 9 }),
    );
    const input = {
      text: "Ada prefers coffee",
      session: 18446744073709551615n,
      sourceContext: {
        creator: "Ada",
        createdAt: { value: { instant: 1700000000000000001n }, precision: "nanos" as const },
      },
      clientRequestId: "fixture-write",
    };

    await expect(client.memorySupersede(memoryId, input)).resolves.toEqual({
      memoryId: replacementId,
      supersededId: memoryId,
      lsn,
      pendingStages: ["extractor", "unknown"],
    });
    await expectDecodeError(client.memorySupersede(memoryId, { text: input.text }), "supersede");
    expectRequests(requests, 3, path);
    const [first, retry, minimal] = requests;
    if (!first || !retry || !minimal) throw new Error("expected three supersede requests");
    expect(first.headers.get("idempotency-key")).toBeTruthy();
    expect(retry.headers.get("idempotency-key")).toBe(first.headers.get("idempotency-key"));
    const body = await first.text();
    expect(await retry.text()).toBe(body);
    expect(body).toContain('"session":"18446744073709551615"');
    expect(JSON.parse(body)).toMatchObject({
      text: input.text,
      source_context: {
        creator: "Ada",
        created_at: { value: { instant: "1700000000000000001" }, precision: "nanos" },
      },
      client_request_id: input.clientRequestId,
    });
    expect(await minimal.json()).toEqual({ text: input.text });
  });
});
