import { describe, expect, it } from "vitest";
import {
  BrainHttpClient,
  BrainHttpError,
  type MemoryFeedbackInput,
  NO_HTTP_RETRY,
} from "../../src/http/index.js";

const wideId = "340282366920938463463374607431768211455";
const claim = "0190a8b2-7c3d-7e4f-8a1b-2c3d4e5f6a7b";

function mockEdge(idempotencyKey: string | undefined, ...responses: Response[]) {
  const requests: Request[] = [];
  const client = new BrainHttpClient({
    apiKey: "brain_fixture",
    baseUrl: "http://127.0.0.1:1",
    space: "memory-notes",
    retry: { ...NO_HTTP_RETRY, maxAttempts: 2 },
    ...(idempotencyKey === undefined ? {} : { idempotencyKey }),
    fetch: async (input, init) => {
      const request = new Request(input, init);
      requests.push(request);
      expect(request.headers.get("x-brain-space")).toBe("memory-notes");
      const response = responses.shift();
      if (response === undefined) throw new Error("unexpected request");
      return response;
    },
  });
  return { client, requests };
}

function json(body: string): Response {
  return new Response(body, { headers: { "content-type": "application/json" } });
}

function refusal(path: string, detail: string): Response {
  return Response.json(
    {
      type: "about:blank",
      title: "Bad Request",
      status: 400,
      code: "request.invalid",
      detail,
      instance: path,
      trace_id: "fixture-trace",
    },
    { status: 400, headers: { "content-type": "application/problem+json" } },
  );
}

const verdicts: MemoryFeedbackInput = {
  items: [
    { memoryId: "42", verdict: "used" },
    { memoryId: wideId, verdict: "wrong", statementId: claim },
    { memoryId: "7", verdict: "not_used" },
  ],
};

describe("memory feedback over HTTP", () => {
  it("posts the verdicts with one key across a retry and decodes the receipt", async () => {
    const path = "/v1/memories/feedback";
    const { client, requests } = mockEdge(
      "feedback-42",
      Response.json({ code: "engine.unavailable", detail: "shard restarting" }, { status: 503 }),
      json(
        `{"recorded":1,"unknown":["${wideId}"],"wrong_claims":["${claim}"],` +
          `"recorded_at_unix_nanos":1792843455566064875}`,
      ),
      json(`{"recorded":1,"unknown":[42],"wrong_claims":[],"recorded_at_unix_nanos":1}`),
      refusal(path, "items: must hold 1 to 64 distinct memories"),
    );

    await expect(client.memoryFeedback(verdicts)).resolves.toEqual({
      recorded: 1,
      unknown: [wideId],
      wrongClaims: [claim],
      recordedAtUnixNanos: 1792843455566064875n,
    });
    const decode = client.memoryFeedback(verdicts);
    await expect(decode).rejects.toBeInstanceOf(BrainHttpError);
    await expect(decode).rejects.toMatchObject({
      status: 0,
      code: "transport",
      message: expect.stringContaining("decode memories feedback:"),
    });
    const refused = client.memoryFeedback({ items: [] });
    await expect(refused).rejects.toMatchObject({
      status: 400,
      code: "request.invalid",
      message: expect.stringMatching(/^items:/),
    });

    expect(requests).toHaveLength(4);
    for (const request of requests) {
      expect(request.method).toBe("POST");
      expect(new URL(request.url).pathname).toBe(path);
      expect(request.headers.get("idempotency-key")).toBe("feedback-42");
    }
    const expected = {
      items: [
        { memory_id: "42", verdict: "used" },
        { memory_id: wideId, verdict: "wrong", statement_id: claim },
        { memory_id: "7", verdict: "not_used" },
      ],
    };
    expect(await requests[0]?.json()).toEqual(expected);
    expect(await requests[1]?.json()).toEqual(expected);
    expect(await requests[3]?.json()).toEqual({ items: [] });
  });

  it("mints one key per call when the client names none", async () => {
    const reply = `{"recorded":1,"unknown":[],"wrong_claims":[],"recorded_at_unix_nanos":1}`;
    const { client, requests } = mockEdge(
      undefined,
      Response.json({ code: "engine.unavailable", detail: "shard restarting" }, { status: 503 }),
      json(reply),
      json(reply),
    );
    const one = { items: [{ memoryId: "42", verdict: "used" as const }] };

    await expect(client.memoryFeedback(one)).resolves.toMatchObject({ recordedAtUnixNanos: 1n });
    await client.memoryFeedback(one);

    const keys = requests.map((request) => request.headers.get("idempotency-key"));
    expect(keys).toHaveLength(3);
    expect(keys.every((key) => key !== null && key.length > 0)).toBe(true);
    expect(keys[1]).toBe(keys[0]);
    expect(keys[2]).not.toBe(keys[1]);
  });
});

describe("memory speakers over HTTP", () => {
  it("reads pages by hex cursor, ends without one and surfaces a refusal", async () => {
    const path = "/v1/memories/speakers";
    const { client, requests } = mockEdge(
      undefined,
      Response.json({
        data: [{ name: "Ada" }, { name: "Grace Hopper" }],
        meta: { next_cursor: "0a1b" },
      }),
      Response.json({ data: [], meta: {} }),
      Response.json({ data: [{ name: 7 }], meta: {} }),
      refusal(path, "limit: must be in 1..=100"),
    );

    await expect(client.listMemorySpeakers({ limit: 2, cursor: "ff00" })).resolves.toEqual({
      data: [{ name: "Ada" }, { name: "Grace Hopper" }],
      meta: { nextCursor: "0a1b" },
    });
    const last = await client.listMemorySpeakers();
    expect(last.data).toEqual([]);
    expect(last.meta.nextCursor).toBeUndefined();
    await expect(client.listMemorySpeakers()).rejects.toMatchObject({
      status: 0,
      code: "transport",
      message: expect.stringContaining("decode memories speakers:"),
    });
    await expect(client.listMemorySpeakers({ limit: 0 })).rejects.toMatchObject({
      status: 400,
      code: "request.invalid",
    });

    expect(requests.map((request) => `${request.method} ${request.url}`)).toEqual([
      "GET http://127.0.0.1:1/v1/memories/speakers?limit=2&cursor=ff00",
      "GET http://127.0.0.1:1/v1/memories/speakers",
      "GET http://127.0.0.1:1/v1/memories/speakers",
      "GET http://127.0.0.1:1/v1/memories/speakers?limit=0",
    ]);
    expect(requests.every((request) => request.headers.get("idempotency-key") === null)).toBe(true);
  });
});
