import { describe, expect, it } from "vitest";
import {
  BrainHttpClient,
  BrainHttpError,
  decodeMemoryInspect,
  NO_HTTP_RETRY,
} from "../../src/http/index.js";
import { LifecycleFailureCause, LifecycleStage } from "../../src/wire/types.js";

const memoryId = "340282366920938463463374607431768211450";
const peerId = "340282366920938463463374607431768211451";
const sessionId = 9007199254740993n;
const memory = {
  memory_id: memoryId,
  text: "Ada prefers tea",
  kind: "episodic",
  speaker: "Ada",
  session_id: "8",
  session_ordinal: 3,
  lifecycle: { state: "current" },
  ingested_at: "100",
  salience_now: 0.5,
  salience_initial: 0.75,
  counts: {
    state: "exact",
    value: { statements: 1, entities: 2, people: 1, relations: 0, links_in: 1, links_out: 0 },
  },
  pipeline: { state: "settled" },
};

function mockReads(...responses: Response[]) {
  const requests: Request[] = [];
  const client = new BrainHttpClient({
    apiKey: "brain_fixture",
    baseUrl: "http://127.0.0.1:1",
    space: "memory-notes",
    retry: NO_HTTP_RETRY,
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

function memoryReadProblem(path: string) {
  return Response.json(
    {
      type: "urn:brain:resource.not_found",
      title: "Not found",
      status: 404,
      code: "resource.not_found",
      detail: "Memory not found",
      instance: path,
      trace_id: "fixture-trace",
    },
    { status: 404, headers: { "content-type": "application/problem+json" } },
  );
}

describe("scoped Memories HTTP reads", () => {
  it("resumes an empty partial page with the same filters and opaque cursor", async () => {
    const cursor = "page+/=";
    const { client, requests } = mockReads(
      Response.json({
        data: [],
        meta: { total: { exactness: "unknown" }, next_cursor: cursor, scanned_through: 100 },
      }),
      Response.json({
        data: [memory],
        meta: { next_cursor: "final", total: { exactness: "exact", value: 3 } },
      }),
      Response.json({ data: [], meta: { total: { exactness: "estimate", value: 24 } } }),
    );
    const filters = {
      q: "tea & biscuits",
      kinds: ["episodic", "semantic"],
      state: "current",
      pipeline: "settled",
      speaker: "Ada",
      entity: "abce61f0-f878-4deb-a3d3-e5545f367afa",
      session: sessionId,
      ids: [memoryId, peerId],
      createdFrom: 0n,
      createdTo: 120n,
      sort: "created",
      dir: "desc",
      limit: 2,
    } as const;
    const first = await client.memoryList(filters);
    const next = await client.memoryList({ ...filters, cursor: first.meta.nextCursor! });
    const emptyFilters = await client.memoryList({ ids: [], kinds: [] });

    expect(requests.map((request) => request.method)).toEqual(["GET", "GET", "GET"]);
    const firstUrl = new URL(requests[0]!.url);
    const nextUrl = new URL(requests[1]!.url);
    expect(firstUrl.pathname).toBe("/v1/memories");
    expect(nextUrl.pathname).toBe(firstUrl.pathname);
    expect(Object.fromEntries(firstUrl.searchParams)).toEqual({
      q: filters.q,
      kinds: "episodic,semantic",
      state: "current",
      pipeline: "settled",
      speaker: "Ada",
      entity: filters.entity,
      session: sessionId.toString(),
      ids: `${memoryId},${peerId}`,
      created_from: "0",
      created_to: "120",
      sort: "created",
      dir: "desc",
      limit: "2",
    });
    expect(Object.fromEntries(nextUrl.searchParams)).toEqual({
      ...Object.fromEntries(firstUrl.searchParams),
      cursor,
    });
    expect(new URL(requests[2]!.url).search).toBe("");
    expect(first).toEqual({
      data: [],
      meta: { total: { exactness: "unknown" }, nextCursor: cursor, scannedThrough: 100 },
    });
    expect(next.meta.nextCursor).toBe("final");
    expect(next.meta.total).toEqual({ exactness: "exact", value: 3 });
    expect(emptyFilters.meta.nextCursor).toBeUndefined();
    expect(emptyFilters.meta.total).toEqual({ exactness: "estimate", value: 24 });
    expect(next.data[0]).toMatchObject({
      memoryId,
      kind: "episodic",
      sessionId: 8n,
      sessionOrdinal: 3,
      ingestedAt: 100n,
      salienceInitial: 0.75,
      counts: { state: "exact", value: { people: 1, linksIn: 1 } },
      lifecycle: { state: "current" },
    });
  });

  it("reads a sessionless memory row's null session_id as null", async () => {
    const { client } = mockReads(
      Response.json({
        data: [{ ...memory, session_id: null }],
        meta: { total: { exactness: "unknown" } },
      }),
    );
    const page = await client.memoryList();
    expect(page.data[0]?.sessionId).toBeNull();
  });

  it.each(["08", "8a", "18446744073709551616", 8])(
    "rejects a memory row with invalid session_id %j",
    async (invalidSessionId) => {
      const { client } = mockReads(
        Response.json({
          data: [{ ...memory, session_id: invalidSessionId }],
          meta: { total: { exactness: "unknown" } },
        }),
      );
      const page = client.memoryList();
      await expect(page).rejects.toBeInstanceOf(SyntaxError);
      await expect(page).rejects.toThrow(/session_id/);
    },
  );

  it.each([8, "08"])("rejects an encode result with invalid lsn %j", async (lsn) => {
    const { client } = mockReads(Response.json({ memory_id: memoryId, lsn }));
    const result = client.encode({ text: memory.text });
    await expect(result).rejects.toBeInstanceOf(SyntaxError);
    await expect(result).rejects.toThrow(/\blsn\b/);
  });

  it.each([
    ["data", { meta: { total: { exactness: "unknown" } } }],
    ["meta", { data: [] }],
    ["meta.total", { data: [], meta: { total: { exactness: "other" } } }],
  ])("rejects a memories list with invalid %s", async (field, body) => {
    const { client } = mockReads(Response.json(body));
    const page = client.memoryList();
    await expect(page).rejects.toBeInstanceOf(BrainHttpError);
    await expect(page).rejects.toMatchObject({
      status: 0,
      code: "transport",
      message: `decode memories list: invalid ${field}`,
    });
  });

  it("rejects a memories list with invalid meta.total.value", async () => {
    const { client } = mockReads(
      Response.json({ data: [], meta: { total: { exactness: "exact", value: "3" } } }),
    );

    const page = client.memoryList();
    await expect(page).rejects.toBeInstanceOf(BrainHttpError);
    await expect(page).rejects.toMatchObject({
      status: 0,
      code: "protocol",
      message: "invalid count field: meta.total.value",
    });
  });

  it("rejects 2^53+1 as an exact memories list total", async () => {
    const { client } = mockReads(
      new Response('{"data":[],"meta":{"total":{"exactness":"exact","value":9007199254740993}}}'),
    );

    await expect(client.memoryList()).rejects.toMatchObject({
      status: 0,
      code: "protocol",
      message: expect.stringContaining("meta.total.value"),
    });
  });

  it("posts recall filters and decodes the matched question beside the trace", async () => {
    const matchedQuestion = { ordinal: 0, source: "hyde", text: "What does Ada prefer?" };
    const { client, requests } = mockReads(
      Response.json({
        shape: "passages",
        sets: [],
        paths: [],
        checked_answer: null,
        settled_through_lsn: "0",
        accepted_write_lsn: "0",
        memories: [
          {
            ...memory,
            score: 0.8,
            text: undefined,
            matched_question: matchedQuestion,
            exchange: [
              {
                memory_id: memoryId,
                speaker: "Ada",
                text: memory.text,
                ingested_at: "100",
                matched: true,
              },
            ],
            claims: [],
          },
          {
            ...memory,
            memory_id: peerId,
            score: 0.6,
            text: undefined,
            matched_question: null,
            exchange: [],
            claims: [],
          },
        ],
        trace: { total_latency_ms: 2 },
      }),
    );
    const result = await client.recall({
      query: "tea",
      kinds: ["episodic"],
      speaker: "Ada",
      state: "current",
      entity: "abce61f0-f878-4deb-a3d3-e5545f367afa",
      includeText: false,
      includeTrace: true,
    });

    expect(requests[0]?.method).toBe("POST");
    expect(new URL(requests[0]!.url).pathname).toBe("/v1/recall");
    expect(await requests[0]?.json()).toEqual({
      query: "tea",
      kinds: ["episodic"],
      speaker: "Ada",
      state: "current",
      entity: "abce61f0-f878-4deb-a3d3-e5545f367afa",
      include_text: false,
      include_trace: true,
    });
    expect(result.trace?.totalLatencyMs).toBe(2);
    expect(result.memories.map((hit) => hit.matchedQuestion)).toEqual([matchedQuestion, null]);
    expect(result.memories[0]?.sessionId).toBe(8n);
    expect(result.memories[0]?.text).toBeUndefined();
    expect(result.memories[0]?.exchange[0]).toMatchObject({ memoryId, matched: true });
  });

  it("reads forgotten detail and bounded anatomy with a vector only on request", async () => {
    const detail = {
      ...memory,
      text_len: 15,
      lsn: "9007199254740993",
      stored_at: 100,
      counts: {
        statements: "1",
        entities: "2",
        people: "1",
        relations: "0",
        links_in: "1",
        links_out: "0",
      },
      lifecycle: { state: "forgotten", forgotten_at: 110, restore_until: 150 },
      restore_until: 150,
      pipeline: {
        settled: false,
        halted: true,
        stages: [
          { stage: "extraction", state: "skipped", attempt: 0, at: 105 },
          {
            stage: "auto_edges",
            state: "failed",
            attempt: 2,
            at: 108,
            cause: "retry_exhausted",
          },
        ],
      },
    };
    const anatomy = {
      memory_id: memoryId,
      text: memory.text,
      sections: {
        links: {
          items: [
            {
              peer: peerId,
              kind: "supports",
              direction: "outgoing",
              weight: 1,
              created_at_unix_nanos: 105,
              annotation: "same topic",
            },
            {
              peer: peerId,
              kind: "supports",
              direction: "incoming",
              weight: 0.5,
              created_at_unix_nanos: 106,
            },
          ],
          total: null,
          truncated: true,
        },
        questions: {
          items: [
            {
              ordinal: 0,
              source: "hyde",
              text: "What does Ada prefer?",
              answer_range: { start: 0, end: 3 },
            },
          ],
          total: 1,
          truncated: false,
        },
        statements: {
          items: [
            {
              id: "statement-1",
              subject: "Ada",
              predicate: "prefers",
              object: { kind: "value", value: { type: "text", value: "tea" } },
              polarity: "negative",
              kind: "fact",
              confidence: 0.9,
              state: "active",
              valid_from: 99,
              valid_to: null,
              superseded_by: null,
              templated_questions: ["What does Ada prefer?"],
              occurrence: { kind: "preference", role_ranges: { actor: [{ start: 0, end: 3 }] } },
            },
          ],
          total: 1,
          truncated: false,
        },
      },
      pending: ["entities"],
    };
    const { client, requests } = mockReads(
      Response.json(detail),
      Response.json(anatomy),
      Response.json({ ...anatomy, vector: [0.5, 0.25] }),
    );
    const resource = await client.memoryGet(memoryId);
    const inspect = decodeMemoryInspect(await client.memoryInspect(memoryId));
    const withVector = await client.memoryInspect(memoryId, {
      include: "vector",
      asOf: 9007199254740993n,
      sectionLimit: 1,
    });

    expect(requests.map(({ url }) => new URL(url).pathname)).toEqual([
      `/v1/memories/${memoryId}`,
      `/v1/memories/${memoryId}/inspect`,
      `/v1/memories/${memoryId}/inspect`,
    ]);
    expect(new URL(requests[1]!.url).search).toBe("");
    expect(Object.fromEntries(new URL(requests[2]!.url).searchParams)).toEqual({
      include: "vector",
      as_of: "9007199254740993",
      section_limit: "1",
    });
    expect(resource).toMatchObject({
      sessionId: 8n,
      textLen: 15,
      lsn: 9007199254740993n,
      counts: { people: "1", linksIn: "1" },
      lifecycle: { state: "forgotten", forgottenAt: 110, restoreUntil: 150 },
      pipeline: {
        settled: false,
        halted: true,
        stages: [
          { stage: "extraction", state: "skipped", attempt: 0, at: 105 },
          { stage: "auto_edges", state: "failed", attempt: 2, at: 108, cause: "retry_exhausted" },
        ],
      },
    });
    expect(inspect).toMatchObject({ memoryId, text: memory.text, pending: ["entities"] });
    expect(inspect.vector).toBeUndefined();
    expect(inspect.sections.entities).toBeUndefined();
    expect(inspect.sections.links).toMatchObject({
      total: null,
      truncated: true,
      items: [
        { peer: peerId, direction: "outgoing", annotation: "same topic" },
        { peer: peerId, direction: "incoming" },
      ],
    });
    expect(inspect.sections.questions?.items).toEqual([
      {
        ordinal: 0,
        source: "hyde",
        text: "What does Ada prefer?",
        answerRange: { start: 0, end: 3 },
      },
    ]);
    expect(inspect.sections.statements?.items[0]).toMatchObject({
      polarity: "negative",
      templatedQuestions: ["What does Ada prefer?"],
      occurrence: { kind: "preference", roleRanges: { actor: [{ start: 0, end: 3 }] } },
    });
    expect(decodeMemoryInspect(withVector).vector).toEqual([0.5, 0.25]);
  });

  it.each([
    { field: "truncated", section: { items: [], total: 0 } },
    { field: "total", section: { items: [], total: "1", truncated: false } },
    { field: "total", section: { items: [], total: Number(2n ** 53n + 1n), truncated: false } },
  ])("refuses a malformed inspect section at sections.questions.$field", ({ field, section }) => {
    expect(() =>
      decodeMemoryInspect({
        memoryId,
        text: memory.text,
        sections: { links: { items: [], total: 0, truncated: false }, questions: section },
        pending: [],
      }),
    ).toThrow(
      new BrainHttpError(
        0,
        "protocol",
        `invalid ${field === "total" ? "count" : "memory inspect"} field: sections.questions.${field}`,
      ),
    );
  });

  it("reads a history page and rejects invalid history responses", async () => {
    const path = `/v1/memories/${memoryId}/history`;
    const data = [
      { at: 100, change: "stored" },
      { at: 101, change: "fact_added" },
      { at: 102, change: "linked", by_memory: peerId },
      { at: 103, change: "forgotten" },
      { at: 104, change: "restored" },
    ];
    const { client, requests } = mockReads(
      Response.json({ data, meta: { next_cursor: "next/history", truncated_before: 99 } }),
      Response.json({ data: [{ at: 100, change: "unknown_change" }], meta: {} }),
      Response.json({ data: [{ at: 102, change: "linked", by_memory: 123 }], meta: {} }),
      Response.json({ data: [], meta: { truncated_before: "99" } }),
      memoryReadProblem(path),
    );

    const result = await client.memoryHistory(memoryId, { limit: 5, cursor: "prev+/" });
    const url = new URL(requests[0]!.url);
    expect(requests[0]!.method).toBe("GET");
    expect(url.pathname).toBe(path);
    expect(Object.fromEntries(url.searchParams)).toEqual({ limit: "5", cursor: "prev+/" });
    expect(result.data).toHaveLength(5);
    expect(result.data[2]).toEqual({ at: 102, change: "linked", byMemory: peerId });
    expect(result.meta).toEqual({ nextCursor: "next/history", truncatedBefore: 99 });

    const unknownChange = client.memoryHistory(memoryId);
    await expect(unknownChange).rejects.toBeInstanceOf(BrainHttpError);
    await expect(unknownChange).rejects.toMatchObject({
      status: 0,
      code: "transport",
      message: "decode memories history: Invalid enumerated response value",
    });
    await expect(client.memoryHistory(memoryId)).rejects.toMatchObject({
      status: 0,
      code: "transport",
      message: "decode memories history: invalid byMemory",
    });
    await expect(client.memoryHistory(memoryId)).rejects.toMatchObject({
      status: 0,
      code: "transport",
      message: "decode memories history: invalid meta.truncatedBefore",
    });
    const notFound = client.memoryHistory(memoryId);
    await expect(notFound).rejects.toBeInstanceOf(BrainHttpError);
    await expect(notFound).rejects.toMatchObject({ status: 404, code: "resource.not_found" });
  });

  it("reads grouped related memories and rejects invalid related responses", async () => {
    const path = `/v1/memories/${memoryId}/related`;
    const via = "2d82d33f-740f-4441-99a0-2f52f961f17c";
    const otherVia = "5a3c1f0e-1d2b-4c3d-8e4f-5a6b7c8d9e0f";
    const items = Array.from({ length: 5 }, (_, i) => ({
      ...memory,
      memory_id: (BigInt(peerId) + BigInt(i)).toString(),
      via: [via, otherVia],
    }));
    const group = {
      group: "shared_entity",
      count: 6,
      count_exact: false,
      items,
      next_cursor: "next/related",
    };
    const { client, requests } = mockReads(
      Response.json({ data: [group], meta: {} }),
      Response.json({ data: [{ ...group, group: "unknown_group", items: [] }], meta: {} }),
      Response.json({ data: [{ ...group, items: [{ ...memory, memory_id: 123 }] }], meta: {} }),
      Response.json({ data: [{ ...group, items: [{ ...items[0], via }] }], meta: {} }),
      Response.json({ data: [{ ...group, count_exact: undefined }], meta: {} }),
      Response.json({ data: [], meta: [] }),
      memoryReadProblem(path),
    );

    const result = await client.memoryRelated(memoryId, {
      group: "shared_entity",
      limit: 5,
      cursor: "prev+/",
    });
    const url = new URL(requests[0]!.url);
    expect(requests[0]!.method).toBe("GET");
    expect(url.pathname).toBe(path);
    expect(Object.fromEntries(url.searchParams)).toEqual({
      group: "shared_entity",
      limit: "5",
      cursor: "prev+/",
    });
    expect(result.meta).toEqual({});
    expect(result.data).toHaveLength(1);
    expect(result.data[0]).toMatchObject({
      group: "shared_entity",
      count: 6,
      countExact: false,
      nextCursor: "next/related",
    });
    expect(result.data[0]!.items.map((item) => item.memoryId)).toEqual(
      items.map((item) => item.memory_id),
    );
    expect(result.data[0]!.items[0]).toMatchObject({
      via: [via, otherVia],
      kind: "episodic",
      sessionId: 8n,
    });

    const unknownGroup = client.memoryRelated(memoryId);
    await expect(unknownGroup).rejects.toBeInstanceOf(BrainHttpError);
    await expect(unknownGroup).rejects.toMatchObject({
      status: 0,
      code: "transport",
      message: "decode memories related: Invalid enumerated response value",
    });
    const numericId = client.memoryRelated(memoryId);
    await expect(numericId).rejects.toBeInstanceOf(BrainHttpError);
    await expect(numericId).rejects.toMatchObject({
      status: 0,
      code: "transport",
      message: "decode memories related: invalid memoryId",
    });
    await expect(client.memoryRelated(memoryId)).rejects.toMatchObject({
      message: "decode memories related: invalid via",
    });
    await expect(client.memoryRelated(memoryId)).rejects.toMatchObject({
      message: "decode memories related: invalid group",
    });
    await expect(client.memoryRelated(memoryId)).rejects.toMatchObject({
      status: 0,
      code: "transport",
      message: "decode memories related: invalid meta",
    });
    const notFound = client.memoryRelated(memoryId);
    await expect(notFound).rejects.toBeInstanceOf(BrainHttpError);
    await expect(notFound).rejects.toMatchObject({ status: 404, code: "resource.not_found" });
  });

  it("decodes ranked peers, an exact session ID and census exactness", async () => {
    const { client, requests } = mockReads(
      Response.json({
        data: [{ ...memory, memory_id: peerId, score: 0.95 }],
        meta: { incomplete: false },
      }),
      new Response(
        `{"session_id":"${sessionId}","title":"Tea notes","memory_count":2,"created_at":100,"last_active":9007199254740993}`,
      ),
      Response.json({
        counts: {
          state: "exact",
          value: {
            memories: { exactness: "exact", value: 2 },
            entities: { exactness: "exact", value: 0 },
            relations: { exactness: "exact", value: 0 },
            sessions: { exactness: "exact", value: 1 },
            statements: { exactness: "exact", value: 2 },
            forgotten: { exactness: "unindexed" },
          },
        },
        by_kind: {
          state: "exact",
          value: {
            episodic: { exactness: "exact", value: 2 },
            semantic: { exactness: "exact", value: 0 },
            consolidated: { exactness: "unindexed" },
          },
        },
        stored_bytes: {
          state: "exact",
          value: { records: 128, vectors: 64, lexical: 32, graph: 0 },
        },
        stats_epoch: 2,
        extraction: "enabled",
      }),
    );
    const peers = await client.memorySimilar(memoryId, { sameSpeaker: false, minScore: 0.5 });
    const session = await client.getSession(sessionId);
    const census = await client.spaceState("memory-notes");

    const urls = requests.map(({ url }) => new URL(url));
    expect(urls.map(({ pathname }) => pathname)).toEqual([
      `/v1/memories/${memoryId}/similar`,
      `/v1/sessions/${sessionId}`,
      "/v1/spaces/memory-notes/state",
    ]);
    expect(Object.fromEntries(urls[0]!.searchParams)).toEqual({
      same_speaker: "false",
      min_score: "0.5",
    });
    expect(peers.data[0]).toMatchObject({
      memoryId: peerId,
      kind: "episodic",
      sessionId: 8n,
      score: 0.95,
    });
    expect(peers.meta.incomplete).toBe(false);
    expect(session).toEqual({
      sessionId,
      title: "Tea notes",
      memoryCount: 2,
      createdAt: 100,
      lastActive: sessionId,
    });
    expect(census.counts).toMatchObject({
      state: "exact",
      value: {
        statements: { exactness: "exact", value: 2 },
        forgotten: { exactness: "unindexed" },
      },
    });
    expect(census.byKind).toEqual({
      state: "exact",
      value: {
        episodic: { exactness: "exact", value: 2 },
        semantic: { exactness: "exact", value: 0 },
        consolidated: { exactness: "unindexed" },
      },
    });
    expect(census.storedBytes).toEqual({
      state: "exact",
      value: { records: 128, vectors: 64, lexical: 32, graph: 0 },
    });
    expect(census.statsEpoch).toBe(2);
    expect(census.extraction).toBe("enabled");
  });

  it.each(["paused", undefined])("rejects a census with extraction %s", async (extraction) => {
    const { client } = mockReads(
      Response.json({
        counts: { state: "unknown", reason: "rebuilding" },
        by_kind: { state: "unknown", reason: "rebuilding" },
        stored_bytes: { state: "unknown", reason: "unavailable" },
        stats_epoch: 2,
        extraction,
      }),
    );
    const state = client.spaceState("memory-notes");
    await expect(state).rejects.toBeInstanceOf(BrainHttpError);
    await expect(state).rejects.toMatchObject({
      status: 0,
      code: "protocol",
      message: "invalid space state field: extraction",
    });
  });

  it.each([
    ["exactness", { state: "exact", value: 2 }],
    ["value", { exactness: "exact", value: "2" }],
    ["value", { exactness: "exact", value: Number.MAX_SAFE_INTEGER + 1 }],
  ])("rejects a census with an invalid count %s (%j)", async (field, memories) => {
    const { client } = mockReads(
      Response.json({
        counts: {
          state: "exact",
          value: {
            memories,
            entities: { exactness: "exact", value: 0 },
            relations: { exactness: "exact", value: 0 },
            sessions: { exactness: "exact", value: 1 },
            statements: { exactness: "exact", value: 2 },
            forgotten: { exactness: "unindexed" },
          },
        },
        by_kind: { state: "unknown", reason: "rebuilding" },
        stored_bytes: { state: "unknown", reason: "unavailable" },
        stats_epoch: 2,
        extraction: "disabled",
      }),
    );
    await expect(client.spaceState("memory-notes")).rejects.toMatchObject({
      status: 0,
      code: "protocol",
      message: expect.stringContaining(`counts.value.memories.${field}`),
    });
  });

  const spaceStatus = {
    accepted_write_lsn: "9007199254740993",
    settled_through_lsn: "9007199254740992",
    settled: false,
    quiescent: false,
    embedding_pending: 9,
    extraction_pending: 1,
    entity_resolution_pending: 2,
    statement_indexing_pending: 3,
    lexical_publication_pending: 4,
    statement_vectors_queued: 5,
    statement_vectors_in_flight: 6,
    links_pending: 11,
    auto_edges_pending: 7,
    temporal_edges_pending: 8,
    consolidation_pending: 12,
    failed_writes: 1,
    open_references: 13,
    ambiguous_references: 14,
    unkeyed_references: 16,
    refused_facts: 15,
    processing_lag: 10,
    processing_lag_budget: 1_000_000,
    first_failure: {
      write_lsn: "9007199254740993",
      member: 0,
      stage: "extraction",
      cause: "invalid_data",
    },
    latest_failure: {
      write_lsn: "9007199254740993",
      member: 0,
      stage: "extraction",
      cause: "invalid_data",
      at_unix_nanos: 42,
      memory_id: memoryId,
    },
    schema_rederivation: {
      schema_generation_id: "ab".repeat(32),
      state: "idle",
      scan_complete: true,
      examined: "0",
      replaced: "0",
      skipped: "0",
      pending: "0",
      failed: "0",
    },
  };

  it("decodes space status counts, decimal write LSNs, and named failures", async () => {
    const { client, requests } = mockReads(Response.json(spaceStatus));
    const failure = {
      writeLsn: 9007199254740993n,
      member: 0,
      stage: LifecycleStage.Extraction,
      cause: LifecycleFailureCause.InvalidData,
    };

    await expect(client.spaceStatus("memory-notes")).resolves.toMatchObject({
      acceptedWriteLsn: 9007199254740993n,
      settledThroughLsn: 9007199254740992n,
      quiescent: false,
      extractionPending: 1,
      entityResolutionPending: 2,
      statementIndexingPending: 3,
      lexicalPublicationPending: 4,
      statementVectorsQueued: 5,
      statementVectorsInFlight: 6,
      linksPending: 11,
      autoEdgesPending: 7,
      temporalEdgesPending: 8,
      consolidationPending: 12,
      failedWrites: 1,
      openReferences: 13,
      ambiguousReferences: 14,
      unkeyedReferences: 16,
      refusedFacts: 15,
      embeddingPending: 9,
      processingLag: 10,
      processingLagBudget: 1_000_000,
      firstFailure: { ...failure, atUnixNanos: null, memoryId: null },
      latestFailure: { ...failure, atUnixNanos: 42n, memoryId },
    });
    expect(new URL(requests[0]!.url).pathname).toBe("/v1/spaces/memory-notes/status");
  });

  it.each([
    ["first_failure", "stage", LifecycleStage.Extraction],
    ["first_failure", "cause", "unknown_cause"],
    ["latest_failure", "stage", "unknown_stage"],
    ["latest_failure", "cause", LifecycleFailureCause.InvalidData],
  ] as const)("rejects %s.%s with invalid value %s", async (failure, field, value) => {
    const { client } = mockReads(
      Response.json({ ...spaceStatus, [failure]: { ...spaceStatus[failure], [field]: value } }),
    );

    await expect(client.spaceStatus("memory-notes")).rejects.toMatchObject({
      status: 0,
      code: "protocol",
      message: `invalid settlement field: ${field}`,
    });
  });

  it.each([
    ["extraction_pending", "extractionPending"],
    ["entity_resolution_pending", "entityResolutionPending"],
    ["statement_indexing_pending", "statementIndexingPending"],
    ["lexical_publication_pending", "lexicalPublicationPending"],
    ["statement_vectors_queued", "statementVectorsQueued"],
    ["statement_vectors_in_flight", "statementVectorsInFlight"],
    ["links_pending", "linksPending"],
    ["auto_edges_pending", "autoEdgesPending"],
    ["temporal_edges_pending", "temporalEdgesPending"],
    ["consolidation_pending", "consolidationPending"],
    ["failed_writes", "failedWrites"],
    ["open_references", "openReferences"],
    ["ambiguous_references", "ambiguousReferences"],
    ["unkeyed_references", "unkeyedReferences"],
    ["refused_facts", "refusedFacts"],
    ["embedding_pending", "embeddingPending"],
    ["processing_lag", "processingLag"],
    ["processing_lag_budget", "processingLagBudget"],
  ])("rejects a string in the space status count %s", async (wireField, field) => {
    const { client } = mockReads(Response.json({ ...spaceStatus, [wireField]: "1" }));

    await expect(client.spaceStatus("memory-notes")).rejects.toMatchObject({
      status: 0,
      code: "protocol",
      message: `invalid count field: ${field}`,
    });
  });

  it.each([
    ["open_references", "openReferences"],
    ["ambiguous_references", "ambiguousReferences"],
    ["unkeyed_references", "unkeyedReferences"],
    ["refused_facts", "refusedFacts"],
  ])("refuses a space status without the resolution count %s", async (wireField, field) => {
    const { [wireField as keyof typeof spaceStatus]: _omitted, ...missing } = spaceStatus;
    const { client } = mockReads(Response.json(missing));

    await expect(client.spaceStatus("memory-notes")).rejects.toMatchObject({
      status: 0,
      code: "protocol",
      message: `invalid count field: ${field}`,
    });
  });

  describe.each([
    ["open_references", "openReferences"],
    ["ambiguous_references", "ambiguousReferences"],
    ["unkeyed_references", "unkeyedReferences"],
    ["refused_facts", "refusedFacts"],
  ])("the resolution count %s", (wireField, field) => {
    it.each([
      ["negative", -1],
      ["fractional", 1.5],
      ["null", null],
      ["past 2^53 - 1", 2 ** 53],
    ])("is refused when %s", async (_label, value) => {
      const { client } = mockReads(Response.json({ ...spaceStatus, [wireField]: value }));

      await expect(client.spaceStatus("memory-notes")).rejects.toMatchObject({
        status: 0,
        code: "protocol",
        message: `invalid count field: ${field}`,
      });
    });

    it("decodes 2^53 - 1", async () => {
      const max = Number.MAX_SAFE_INTEGER;
      const { client } = mockReads(Response.json({ ...spaceStatus, [wireField]: max }));

      await expect(client.spaceStatus("memory-notes")).resolves.toMatchObject({ [field]: max });
    });
  });

  it("reports open, ambiguous and unkeyed references and refused facts without holding a quiescent space", async () => {
    const quiet = {
      ...spaceStatus,
      settled_through_lsn: spaceStatus.accepted_write_lsn,
      settled: true,
      quiescent: true,
    };
    const { client } = mockReads(Response.json(quiet));

    await expect(client.spaceStatus("memory-notes")).resolves.toMatchObject({
      settled: true,
      quiescent: true,
      openReferences: 13,
      ambiguousReferences: 14,
      unkeyedReferences: 16,
      refusedFacts: 15,
    });
  });

  it.each([
    ["data", { items: [], meta: { incomplete: false } }],
    ["data", { data: {}, meta: { incomplete: false } }],
    ["meta", { data: [] }],
    ["meta", { data: [], meta: [] }],
    ["meta.incomplete", { data: [], meta: {} }],
    ["meta.incomplete", { data: [], meta: { incomplete: "false" } }],
  ])("rejects a similar memories response with invalid %s", async (field, body) => {
    const { client } = mockReads(Response.json(body));
    const peers = client.memorySimilar(memoryId);
    await expect(peers).rejects.toBeInstanceOf(BrainHttpError);
    await expect(peers).rejects.toMatchObject({
      status: 0,
      code: "transport",
      message: `decode memories similar: invalid ${field}`,
    });
  });

  it("preserves status and correlation metadata on a scoped resource Problem", async () => {
    const { client, requests } = mockReads(
      Response.json(
        {
          type: "urn:brain:resource.not_found",
          title: "Not found",
          status: 404,
          code: "resource.not_found",
          detail: "Memory not found",
          instance: `/v1/memories/${memoryId}`,
          trace_id: "fixture-trace",
        },
        {
          status: 404,
          headers: {
            "content-type": "application/problem+json",
            "brain-server-request-id": "00000000000000000000000000000011",
          },
        },
      ),
    );

    const read = client.memoryGet(memoryId);
    await expect(read).rejects.toBeInstanceOf(BrainHttpError);
    await expect(read).rejects.toMatchObject({
      status: 404,
      code: "resource.not_found",
      message: "Memory not found",
      serverRequestId: 17n,
      traceId: "fixture-trace",
    });
    expect(requests).toHaveLength(1);
  });

  it("decodes a skipped lifecycle obligation from a finite feed", async () => {
    const cursor = "07070707-0707-0707-0707-070707070707:1";
    const payload = {
      position: "1",
      write_lsn: "2",
      member: 0,
      attempt: "0",
      state: {
        state: "skipped",
        obligation: { stage: LifecycleStage.Extraction, item: "fixture", token: "3" },
      },
    };
    const { client } = mockReads(
      new Response(`id: ${cursor}\nevent: lifecycle\ndata: ${JSON.stringify(payload)}\n\n`, {
        headers: { "content-type": "text/event-stream" },
      }),
    );
    const feed = await client.subscribe();
    const frames = feed[Symbol.asyncIterator]();
    try {
      expect((await frames.next()).value).toMatchObject({
        kind: "lifecycle",
        event: {
          cursor,
          state: {
            state: "skipped",
            obligation: { stage: LifecycleStage.Extraction, item: "fixture", token: 3n },
          },
        },
      });
    } finally {
      await frames.return?.();
    }
  });
});
