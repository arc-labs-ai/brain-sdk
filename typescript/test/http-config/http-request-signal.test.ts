/**
 * A per-call `AbortSignal` on ordinary requests: it ends the attempt in
 * flight, any retry and the wait before one, raises `code: "aborted"`, and
 * composes with the client's own `timeoutMs` rather than replacing it.
 */

import { describe, expect, it, vi } from "vitest";

import { BrainHttpClient, BrainHttpError, NO_HTTP_RETRY } from "../../src/http/index.js";

const BASE = "http://127.0.0.1:8080";

/** A fetch that never answers on its own and rejects when its signal aborts. */
function hanging() {
  const seen: (AbortSignal | undefined)[] = [];
  const fetchMock = vi.fn<typeof globalThis.fetch>(
    (_url, init) =>
      new Promise((_resolve, reject) => {
        const signal = init?.signal ?? undefined;
        seen.push(signal);
        signal?.addEventListener("abort", () => reject(signal.reason), { once: true });
      }),
  );
  return { seen, fetchMock };
}

const busy = () =>
  new Response(JSON.stringify({ code: "rate_limited", detail: "slow down" }), {
    status: 429,
    headers: { "retry-after": "2" },
  });

describe("per-call abort signal", () => {
  it("sends nothing for a signal already aborted", async () => {
    const fetchMock = vi.fn<typeof globalThis.fetch>();
    const client = new BrainHttpClient({ apiKey: "brain_a", baseUrl: BASE, fetch: fetchMock });
    const err = await client
      .recall({ query: "q" }, { signal: AbortSignal.abort(new Error("gone")) })
      .catch((e: unknown) => e);
    expect(err).toBeInstanceOf(BrainHttpError);
    expect(err).toMatchObject({ status: 0, code: "aborted" });
    expect((err as Error).message).toContain("gone");
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("ends the attempt in flight and does not retry it", async () => {
    const { seen, fetchMock } = hanging();
    const client = new BrainHttpClient({ apiKey: "brain_a", baseUrl: BASE, fetch: fetchMock });
    const controller = new AbortController();
    const pending = client.recall({ query: "q" }, { signal: controller.signal });
    await vi.waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(1));
    const reason = new Error("deadline");
    controller.abort(reason);
    const err = await pending.catch((e: unknown) => e);
    expect(err).toMatchObject({ status: 0, code: "aborted" });
    expect((err as Error).cause).toBe(reason);
    expect(seen[0]?.aborted).toBe(true);
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it("cuts the wait before a retry short", async () => {
    const fetchMock = vi.fn<typeof globalThis.fetch>(async () => busy());
    const client = new BrainHttpClient({ apiKey: "brain_a", baseUrl: BASE, fetch: fetchMock });
    const started = Date.now();
    const err = await client.whoami({ signal: AbortSignal.timeout(50) }).catch((e: unknown) => e);
    expect(err).toMatchObject({ status: 0, code: "aborted" });
    expect((err as Error).cause).toMatchObject({ name: "TimeoutError" });
    expect(Date.now() - started).toBeLessThan(1500);
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it("keeps the client timeout when the signal never fires", async () => {
    const { fetchMock } = hanging();
    const client = new BrainHttpClient({
      apiKey: "brain_a",
      baseUrl: BASE,
      fetch: fetchMock,
      timeoutMs: 20,
      retry: NO_HTTP_RETRY,
    });
    const err = await client
      .recall({ query: "q" }, { signal: new AbortController().signal })
      .catch((e: unknown) => e);
    expect(err).toMatchObject({ status: 0, code: "transport" });
  });

  it("carries the signal on writes, deletes and namespace routes", async () => {
    const { seen, fetchMock } = hanging();
    const client = new BrainHttpClient({
      apiKey: "brain_a",
      baseUrl: BASE,
      fetch: fetchMock,
      space: "proj",
    });
    const controller = new AbortController();
    const calls = [
      client.withIdempotencyKey("k1").encode({ text: "t" }, { signal: controller.signal }),
      client.forget({ memoryId: "1", hard: false }, { signal: controller.signal }),
      client.getLlmCredential({ signal: controller.signal }),
    ].map((p) => p.catch((e: unknown) => e));
    await vi.waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(3));
    controller.abort();
    for (const err of await Promise.all(calls)) {
      expect(err).toMatchObject({ status: 0, code: "aborted" });
    }
    expect(seen.every((s) => s?.aborted)).toBe(true);
  });

  it("leaves a completed request untouched by a later abort", async () => {
    const fetchMock = vi.fn<typeof globalThis.fetch>(
      async () =>
        new Response(
          JSON.stringify({
            memories: [],
            sets: [],
            paths: [],
            checked_answer: null,
            settled_through_lsn: "0",
            accepted_write_lsn: "0",
          }),
        ),
    );
    const client = new BrainHttpClient({ apiKey: "brain_a", baseUrl: BASE, fetch: fetchMock });
    const controller = new AbortController();
    const out = await client.recall({ query: "q" }, { signal: controller.signal });
    controller.abort();
    expect(out).toMatchObject({ memories: [] });
  });
});
