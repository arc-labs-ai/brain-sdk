/**
 * Per-client call options a multi-caller server needs: the product it names
 * in `User-Agent`, and what a refusal tells it about waiting (`Retry-After`)
 * and about finding the request in the logs (`trace_id`). Also the
 * space-state route and an abortable change feed.
 */

import { describe, expect, it, vi } from "vitest";

import { parseRetryAfter } from "../../src/http/client.js";
import { BrainHttpClient, BrainHttpError, NO_HTTP_RETRY } from "../../src/http/index.js";
import { SDK_VERSION } from "../../src/version.js";

const BASE = "http://127.0.0.1:8080";

function recording(response: () => Response) {
  const sent: { url: string; headers: Record<string, string> }[] = [];
  const fetchMock = vi.fn<typeof globalThis.fetch>(async (url, init) => {
    sent.push({ url: String(url), headers: { ...(init?.headers as Record<string, string>) } });
    return response();
  });
  return { sent, fetchMock };
}

describe("call options", () => {
  it("sends userAgent on data and namespace routes, and refuses a control character", async () => {
    const { sent, fetchMock } = recording(() => new Response("{}"));
    const client = new BrainHttpClient({
      apiKey: "brain_a",
      baseUrl: BASE,
      fetch: fetchMock,
      userAgent: "brain-mcp/1.0.0",
    });
    await client.whoami();
    await client.getLlmCredential();
    expect(sent.map((s) => s.headers["user-agent"])).toEqual([
      "brain-mcp/1.0.0",
      "brain-mcp/1.0.0",
    ]);
    expect(
      () => new BrainHttpClient({ apiKey: "brain_a", baseUrl: BASE, userAgent: "x\r\ny" }),
    ).toThrow(expect.objectContaining({ status: 0, code: "config" }));
  });

  it("names itself in x-brain-client on data and namespace routes", async () => {
    const { sent, fetchMock } = recording(() => new Response("{}"));
    const client = new BrainHttpClient({ apiKey: "brain_a", baseUrl: BASE, fetch: fetchMock });
    await client.whoami();
    await client.getLlmCredential();
    await client.withSpace("notes").whoami();
    expect(sent.map((s) => s.headers["x-brain-client"])).toEqual([
      `brain-sdk-ts/${SDK_VERSION}`,
      `brain-sdk-ts/${SDK_VERSION}`,
      `brain-sdk-ts/${SDK_VERSION}`,
    ]);
    expect(`brain-sdk-ts/${SDK_VERSION}`).toMatch(/^brain-sdk-ts\/\d+\.\d+\.\d+/);
  });

  it("sends a product's own client name, and refuses one outside the grammar", async () => {
    const { sent, fetchMock } = recording(() => new Response("{}"));
    const client = new BrainHttpClient({
      apiKey: "brain_a",
      baseUrl: BASE,
      fetch: fetchMock,
      client: "brain-mcp/0.4.3 claude-code",
    });
    await client.withSubject("user-1").whoami();
    expect(sent[0]!.headers["x-brain-client"]).toBe("brain-mcp/0.4.3 claude-code");
    for (const bad of ["", " brain-mcp/1", "x\r\ny", "é/1", "a".repeat(65)]) {
      expect(
        () => new BrainHttpClient({ apiKey: "brain_a", baseUrl: BASE, client: bad }),
        bad,
      ).toThrow(expect.objectContaining({ status: 0, code: "config" }));
    }
    expect(
      () => new BrainHttpClient({ apiKey: "brain_a", baseUrl: BASE, client: "a".repeat(64) }),
    ).not.toThrow();
  });

  it("puts Retry-After and trace_id on the error", async () => {
    const { fetchMock } = recording(
      () =>
        new Response(
          JSON.stringify({
            type: "https://errors.arc-labs.ai/rate-limited",
            title: "Too Many Requests",
            status: 429,
            code: "rate_limited",
            detail: "slow down",
            trace_id: "req-123",
          }),
          { status: 429, headers: { "retry-after": "7" } },
        ),
    );
    const client = new BrainHttpClient({
      apiKey: "brain_a",
      baseUrl: BASE,
      fetch: fetchMock,
      retry: NO_HTTP_RETRY,
    });
    const err = await client.whoami().catch((e: unknown) => e);
    expect(err).toBeInstanceOf(BrainHttpError);
    expect(err).toMatchObject({
      status: 429,
      code: "rate_limited",
      message: "slow down",
      retryAfterMs: 7000,
      traceId: "req-123",
    });
  });

  it("reads Retry-After as delta-seconds or an HTTP-date", () => {
    const now = Date.parse("Sun, 06 Nov 1994 08:49:30 GMT");
    expect(parseRetryAfter("120", now)).toBe(120_000);
    expect(parseRetryAfter(" 0 ", now)).toBe(0);
    expect(parseRetryAfter("Sun, 06 Nov 1994 08:49:37 GMT", now)).toBe(7000);
    expect(parseRetryAfter("Sun, 06 Nov 1994 08:49:00 GMT", now)).toBe(0);
    for (const bad of ["", "-1", "1.5", "soon", "2024-01-01", null]) {
      expect(parseRetryAfter(bad, now), String(bad)).toBeUndefined();
    }
  });

  it("rejects an oversized receipt counter with its field name", async () => {
    const { fetchMock } = recording(
      () =>
        new Response(`{
          "receipt": {
            "op": "recall",
            "server_request_id": "0123456789abcdef0123456789abcdef",
            "stages_us": {},
            "total_us": 1,
            "memories_read": 9007199254740993,
            "outcome": { "kind": "ok" }
          }
        }`),
    );
    const client = new BrainHttpClient({ apiKey: "brain_a", baseUrl: BASE, fetch: fetchMock });
    await expect(client.recall({ query: "notes" })).rejects.toMatchObject({
      code: "protocol",
      message: "invalid count field: receipt.memories_read",
    });
  });

  it("rejects a non-numeric list total with its field name", async () => {
    const { fetchMock } = recording(
      () =>
        new Response(
          JSON.stringify({ data: [], meta: { total: { exactness: "exact", value: "3" } } }),
        ),
    );
    const client = new BrainHttpClient({ apiKey: "brain_a", baseUrl: BASE, fetch: fetchMock });
    await expect(client.memoryList()).rejects.toMatchObject({
      code: "protocol",
      message: "invalid count field: meta.total.value",
    });
  });

  it("spaceState reads the named space's state", async () => {
    const counts = {
      state: "exact",
      value: {
        memories: { exactness: "exact", value: 3 },
        entities: { exactness: "exact", value: 2 },
        relations: { exactness: "exact", value: 1 },
        sessions: { exactness: "exact", value: 0 },
        statements: { exactness: "unindexed" },
        forgotten: { exactness: "exact", value: 0 },
      },
    };
    const byKind = {
      state: "exact",
      value: {
        episodic: { exactness: "exact", value: 2 },
        semantic: { exactness: "exact", value: 1 },
        consolidated: { exactness: "exact", value: 0 },
      },
    };
    const storedBytes = {
      state: "exact",
      value: { records: 4096, vectors: 12288, lexical: 512, graph: 256 },
    };
    const { sent, fetchMock } = recording(
      () =>
        new Response(
          JSON.stringify({
            counts,
            by_kind: byKind,
            stored_bytes: storedBytes,
            stats_epoch: 4,
            extraction: "disabled",
          }),
        ),
    );
    const client = new BrainHttpClient({ apiKey: "brain_a", baseUrl: BASE, fetch: fetchMock });
    const state = await client.spaceState("work-notes");
    expect(sent[0]?.url).toBe(`${BASE}/v1/spaces/work-notes/state`);
    expect(state.counts).toEqual(counts);
    expect(state.byKind).toEqual(byKind);
    expect(state.storedBytes).toEqual(storedBytes);
    expect(state.statsEpoch).toBe(4);
  });

  it("subscribe passes the abort signal to the request", async () => {
    const controller = new AbortController();
    const fetchMock = vi.fn<typeof globalThis.fetch>(async (_url, init) => {
      expect(init?.signal).toBe(controller.signal);
      return new Response("", { headers: { "content-type": "text/event-stream" } });
    });
    const client = new BrainHttpClient({ apiKey: "brain_a", baseUrl: BASE, fetch: fetchMock });
    const feed = await client.subscribe({}, { signal: controller.signal });
    await feed.close();
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });
});
