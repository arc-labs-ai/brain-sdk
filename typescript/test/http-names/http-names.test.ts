/**
 * The JSON contract's value conventions, as the HTTP tier decodes them:
 * enumerations are names (and a name this build does not know decodes as
 * `"unknown"`), opaque bytes are hex, the receipt names its operation and
 * stages, a recall trace is an object, and no Brain storage id for a space
 * reaches the caller.
 */

import { describe, expect, it, vi } from "vitest";

import { BrainHttpClient, BrainHttpError } from "../../src/http/index.js";
import { Subscription } from "../../src/http/sse.js";

const BASE = "http://127.0.0.1:8080";
const REQUEST_ID = "5eed000100030000000000000000002a";

function edge(...bodies: unknown[]) {
  const sent: { url: string; body: unknown }[] = [];
  const fetch = vi.fn<typeof globalThis.fetch>(async (url, init) => {
    sent.push({
      url: String(url),
      body: typeof init?.body === "string" ? JSON.parse(init.body) : undefined,
    });
    const next = bodies.shift();
    return next instanceof Response ? next : Response.json(next ?? {});
  });
  const client = new BrainHttpClient({
    apiKey: "brain_test",
    baseUrl: BASE,
    retry: { maxAttempts: 1 },
    fetch,
  });
  return { client, sent };
}

const HIT = {
  exchange: [],
  claims: [],
  memory_id: "340282366920938463463374607431768211455",
  text: "kettle",
  similarity_score: 0.5,
  fused_score: 0.1,
  rerank_score: null,
  confidence: 1,
  salience: 0.5,
  kind: "semantic",
  ingested_at: "1700000000123000000",
  space_id: null,
  session_id: "0",
  edges: [{ target: "7", kind: "caused", weight: 1 }],
  contributing_retrievers: ["semantic", "a_lane_from_tomorrow"],
  salience_initial: 0.5,
  lsn: "3",
  flags: 0,
  consolidated_at_unix_nanos: null,
  edges_out_count: 1,
  edges_in_count: 0,
};

const TRACE = {
  diagnostics: {
    lexical_terms: ["kettl"],
    scorer_promotions: [
      { scorer: "claim", memory_ids: ["340282366920938463463374607431768211455"] },
    ],
    scores: [
      {
        memory_id: "340282366920938463463374607431768211455",
        before_weight: 0.5,
        after_weight: 0.25,
        rank_before_diversity: 0,
        rank_after_diversity: 1,
      },
    ],
    graph_seed_ids: ["340282366920938463463374607431768211455"],
    graph_peer_ids: ["340282366920938463463374607431768211455"],
    graph_truncations: 1,
  },
  retrievers: [
    {
      name: "lexical",
      lane: "memory_lexical",
      status: "success",
      status_detail: "",
      latency_ms: 0.5,
      candidate_count: 1,
      candidates: [{ kind: "memory", id: "7", text: "kettle", score: 1 }],
    },
  ],
  space_reads: [
    {
      space_id: "notes",
      tip: { frames: 1, rows: 2 },
      coverage: "unavailable",
      strategy: "resident_hnsw",
      frames_opened: null,
      rows_scored: 2,
      rows_dropped_dead: 0,
      hits: 1,
      latency_micros: 40,
    },
    {
      space_id: "archive",
      tip: null,
      frames_opened: null,
      rows_visited: 5,
      rows_scored: 6,
      rows_dropped_dead: 0,
      hits: 1,
      latency_micros: 23,
      planned: { path: "ivf", regime: "unfiltered", ef: null, index_wanted: false },
      strategy: "disk_ivf",
      coverage: "covered",
      disk_ivf: {
        planned_lists: 2,
        lists_read: 1,
        chunks_opened: 3,
        chunks_erased: 1,
        codes_scored: 6,
        rows_opened: 4,
        rows_reranked: 5,
        bytes_read: 13,
        cache_hits: 2,
        cache_temperature: "mixed",
        io_wait_us: 17,
        hop_us: 19,
        complete: false,
      },
    },
  ],
  filter_chain: {
    before: 2,
    after_salience: 1,
    after_type: 1,
    after_temporal: 1,
    after_confidence: 1,
    after_tombstone: 1,
    after_supersession: 1,
    after_as_of: 1,
    after_summary: 1,
    after_limit: 1,
    dropped_by_salience: [{ kind: "memory", id: "8" }],
    dropped_by_type: [],
    dropped_by_temporal: [],
    dropped_by_confidence: [],
    dropped_by_tombstone: [],
    dropped_by_supersession: [{ kind: "statement", id: "00000000-0000-0000-0000-000000000001" }],
    dropped_by_as_of: [],
    dropped_by_summary: [],
    dropped_by_limit: [],
  },
  rerank: null,
  total_latency_ms: 1.5,
  fusion: null,
  assembly: {
    graph_only: [],
    statement_sourced: [],
    projector_dropped: [{ item: { kind: "memory", id: "9" }, cause: "a_cause_from_tomorrow" }],
    order_into_resolution: ["7"],
  },
  resolution: { outcome: "honoured", gaps: [{ item: { kind: "memory", id: "8" }, reason: null }] },
  embed: {
    cue_latency_ms: 1.25,
    query_latency_ms: 451,
    query_reused_cue: false,
    query_hedge_fired: true,
    query_hedge_won: true,
    semantic_unavailable: true,
  },
};

describe("enumerations", () => {
  it("decodes names, and an unrecognised one as unknown", async () => {
    const { client } = edge({
      sets: [],
      paths: [],
      checked_answer: null,
      settled_through_lsn: "0",
      accepted_write_lsn: "0",
      shape: "a_shape_from_tomorrow",
      evidence_complete: true,
      memories: [HIT],
      shape_disposition: "displaced",
      relevance: "a_verdict_from_tomorrow",
      empty_reason: "no_cell",
      emptied_by_state: "unspecified",
      claims: [
        {
          statement_id: "00000000-0000-0000-0000-000000000001",
          object_label: "teal",
          object_entity_id: null,
          state: "contested",
          tier: "curated",
          confidence: 0.9,
          valid_from_unix_nanos: 0,
          valid_to_unix_nanos: 0,
          evidence: [],
        },
      ],
      is_final: true,
      cumulative_count: 1,
    });
    const out = await client.recall({ query: "kettle" });
    expect(out.shape).toBe("unknown");
    expect(out.memories[0]).toMatchObject({ sessionId: 0n, lsn: 3n });
    expect(out.shapeDisposition).toBe("displaced");
    expect(out.relevance).toBe("unknown");
    expect(out.emptyReason).toBe("no_cell");
    expect(out.emptiedByState).toBe("unspecified");
    expect(out.memories[0]?.kind).toBe("semantic");
    expect(out.memories[0]?.contributingRetrievers).toEqual(["semantic", "unknown"]);
    expect(out.memories[0]?.edges?.[0]?.kind).toBe("caused");
    expect(out.memories[0]?.spaceId).toBeNull();
    expect(out.memories[0]?.createdAt ?? null).toBeNull();
    expect(out.memories[0]?.ingestedAt).toBe(1_700_000_000_123_000_000n);
    expect(out.claims[0]?.state).toBe("contested");
    expect(out.claims[0]?.tier).toBe("curated");
    expect(out.claimsNextCursor).toBeUndefined();
    expect(out.premise).toBeUndefined();
    expect(out.degraded).toBeUndefined();
  });

  it("names a continued_by edge and refuses an edge kind from a later build", async () => {
    const answer = (kind: string) => ({
      sets: [],
      paths: [],
      checked_answer: null,
      settled_through_lsn: "0",
      accepted_write_lsn: "0",
      shape: "list",
      evidence_complete: true,
      memories: [{ ...HIT, edges: [{ target: "7", kind, weight: 1 }] }],
      shape_disposition: "honoured",
      relevance: "answered",
      claims: [],
      is_final: true,
      cumulative_count: 1,
    });
    const { client } = edge(answer("continued_by"), answer("a_kind_from_tomorrow"));
    const out = await client.recall({ query: "kettle" });
    expect(out.memories[0]?.edges?.map((link) => link.kind)).toEqual(["continued_by"]);
    await expect(client.recall({ query: "kettle" })).rejects.toThrow(
      new TypeError("Invalid enumerated response value"),
    );
  });

  it("names the pipeline part a recall was read without, an unknown part as unknown", async () => {
    const body = (degraded: string) => ({
      sets: [],
      paths: [],
      checked_answer: null,
      settled_through_lsn: "0",
      accepted_write_lsn: "0",
      shape: "passages",
      evidence_complete: true,
      memories: [],
      shape_disposition: "not_declared",
      relevance: "unjudged",
      degraded,
      claims: [],
      is_final: true,
      cumulative_count: 0,
    });
    const { client } = edge(body("semantic_unavailable"), body("a_part_from_tomorrow"));
    expect((await client.recall({ query: "kettle" })).degraded).toBe("semantic_unavailable");
    expect((await client.recall({ query: "kettle" })).degraded).toBe("unknown");
  });

  it("reports a recall's premise check by entity id, an unknown state as unknown", async () => {
    const body = (state: string) => ({
      sets: [],
      paths: [],
      checked_answer: null,
      settled_through_lsn: "0",
      accepted_write_lsn: "0",
      shape: "passages",
      evidence_complete: true,
      memories: [],
      shape_disposition: "not_declared",
      relevance: "matched",
      premise: {
        state,
        asked: ["11111111-1111-1111-1111-111111111111"],
        found: ["22222222-2222-2222-2222-222222222222"],
      },
      claims: [],
      is_final: true,
      cumulative_count: 0,
    });
    const { client } = edge(body("contradicted"), body("a_state_from_tomorrow"), body("contested"));
    const checked = await client.recall({ query: "who moved to Lyon" });
    expect(checked.premise).toEqual({
      state: "contradicted",
      asked: ["11111111-1111-1111-1111-111111111111"],
      found: ["22222222-2222-2222-2222-222222222222"],
    });
    const future = await client.recall({ query: "who moved to Lyon" });
    expect(future.premise?.state).toBe("unknown");
    const contested = await client.recall({ query: "who moved to Lyon" });
    expect(contested.premise?.state).toBe("contested");
  });

  it("decodes the names on writes, listings, statements and schema findings", async () => {
    const { client } = edge(
      {
        memory_id: "1",
        kind: "episodic",
        pending_stages: ["embedding", "extractor", "a_stage_from_tomorrow"],
        ingested_at: "1",
        processing_lag: 4,
      },
      {
        data: [
          {
            memory_id: "1",
            kind: "a_kind_from_tomorrow",
            ingested_at: "1",
            lifecycle: { state: "superseded", superseded_by: "2" },
          },
        ],
        meta: { next_cursor: "next", total: { exactness: "exact", value: 3 } },
      },
      {
        outcome: "ambiguous",
        tier: "fuzzy",
        confidence: 0.45,
        entity_id: null,
        candidate_ids: ["ent-2", "ent-1"],
      },
      { statements: [{ statement_id: "s", tombstone_reason: "retention_expired" }], count: 1 },
      {
        namespace: "ns",
        would_be_version: 2,
        validation_errors: [{ code: "x", message: "y", severity: "warning" }],
      },
      { data: [{ extractor_id: 1, kind: "llm" }], meta: {} },
      { namespace: "ns", target_kind: "relation_type", validation_errors: [] },
      {
        counts: { state: "unknown", reason: "rebuilding" },
        by_kind: { state: "unknown", reason: "rebuilding" },
        stored_bytes: { state: "exact", value: { records: 1, vectors: 2, lexical: 3, graph: 4 } },
        stats_epoch: 1,
        extraction: "disabled",
      },
    );
    const encoded = await client.encode({ text: "a" });
    expect(encoded.kind).toBe("episodic");
    expect(encoded.pendingStages).toEqual(["embedding", "extractor", "unknown"]);
    expect(encoded.processingLag).toBe(4);
    const page = await client.memoryList();
    expect(page.data[0]?.kind).toBe("unknown");
    expect(page.data[0]?.lifecycle).toEqual({ state: "superseded", supersededBy: "2" });
    expect(page.meta.nextCursor).toBe("next");
    expect(page.meta.total).toEqual({ exactness: "exact", value: 3 });
    expect(await client.resolveEntity({ candidateName: "Ada" })).toMatchObject({
      tier: "fuzzy",
      candidateIds: ["ent-2", "ent-1"],
    });
    expect((await client.listStatements()).statements[0]?.tombstoneReason).toBe(
      "retention_expired",
    );
    const validated = await client.validateSchema({ schemaDocument: "x" });
    expect(validated.validationErrors[0]?.severity).toBe("warning");
    expect((await client.listExtractors()).data[0]?.kind).toBe("llm");
    expect((await client.dropSchema("relation_type", "knows")).targetKind).toBe("relation_type");
    const state = await client.spaceState("notes");
    expect(state.counts).toEqual({ state: "unknown", reason: "rebuilding" });
    expect(state.byKind).toEqual({ state: "unknown", reason: "rebuilding" });
  });

  it("sends request enumerations and cursors as the names and hex the edge takes", async () => {
    const { client, sent } = edge(
      { ingested_at: "1" },
      {
        memories: [],
        sets: [],
        paths: [],
        checked_answer: null,
        settled_through_lsn: "0",
        accepted_write_lsn: "0",
      },
      {},
      {
        data: [],
        meta: { total: { exactness: "exact", value: 0 } },
      },
    );
    await client.encode({ text: "a", wait: "derived" });
    await client.recall({
      query: "q",
      want: "set",
      kinds: ["episodic", "semantic"],
      claimsCursor: "00ff",
    });
    await client.tombstoneStatement("s1", { reason: "extractor_retraction" });
    await client.memoryList({
      sort: "created",
      pipeline: "failed",
      kinds: ["episodic", "semantic"],
    });
    expect(sent[0]?.body).toEqual({ text: "a", wait: "derived" });
    expect(sent[1]?.body).toEqual({
      query: "q",
      want: "set",
      kinds: ["episodic", "semantic"],
      claims_cursor: "00ff",
    });
    expect(sent[2]?.url).toBe(`${BASE}/v1/statements/s1?reason=extractor_retraction`);
    expect(sent[3]?.url).toBe(
      `${BASE}/v1/memories?sort=created&pipeline=failed&kinds=episodic%2Csemantic`,
    );
  });
});

describe("recall trace", () => {
  it("is an object whose names, ids and hedge flags decode", async () => {
    const { client } = edge({
      shape: "passages",
      evidence_complete: true,
      memories: [],
      shape_disposition: "not_declared",
      sets: [],
      paths: [],
      checked_answer: null,
      settled_through_lsn: "0",
      accepted_write_lsn: "0",
      claims: [],
      claims_next_cursor: "0a0b",
      is_final: true,
      cumulative_count: 0,
      trace: TRACE,
    });
    const out = await client.recall({ query: "kettle", includeTrace: true });
    expect(out.claimsNextCursor).toBe("0a0b");
    const trace = out.trace;
    if (trace === undefined) throw new Error("expected a trace");
    expect(trace.diagnostics.graphSeedIds).toEqual(["340282366920938463463374607431768211455"]);
    expect(trace.diagnostics.scores[0]?.afterWeight).toBe(0.25);
    expect(trace.retrievers[0]?.name).toBe("lexical");
    expect(trace.retrievers[0]?.lane).toBe("memory_lexical");
    expect(trace.filterChain.afterSalience).toBe(1);
    expect(trace.filterChain.droppedBySalience).toEqual([{ kind: "memory", id: "8" }]);
    expect(trace.retrievers[0]?.candidates[0]).toEqual({
      kind: "memory",
      id: "7",
      text: "kettle",
      score: 1,
    });
    expect(trace.spaceReads[0]?.spaceId).toBe("notes");
    expect(trace.spaceReads[0]?.coverage).toBe("unavailable");
    expect(trace.spaceReads[0]?.strategy).toBe("resident_hnsw");
    expect(trace.spaceReads[1]).toMatchObject({
      strategy: "disk_ivf",
      diskIvf: { chunksErased: 1, cacheTemperature: "mixed", ioWaitUs: 17, complete: false },
    });
    expect(trace.filterChain.droppedBySupersession[0]?.kind).toBe("statement");
    expect(trace.assembly.projectorDropped[0]?.cause).toBe("unknown");
    expect(trace.resolution.outcome).toBe("honoured");
    expect(trace.resolution.gaps[0]?.reason).toBeNull();
    expect(trace.embed).toEqual({
      cueLatencyMs: 1.25,
      queryLatencyMs: 451,
      queryReusedCue: false,
      queryHedgeFired: true,
      queryHedgeWon: true,
      semanticUnavailable: true,
    });
  });
});

describe("recall trace gaps", () => {
  it("names an incomplete set by its holder entity", async () => {
    const holder = "11111111-1111-1111-1111-111111111111";
    const { client } = edge({
      shape: "passages",
      evidence_complete: false,
      memories: [],
      shape_disposition: "not_declared",
      sets: [],
      paths: [],
      checked_answer: null,
      settled_through_lsn: "0",
      accepted_write_lsn: "0",
      claims: [],
      is_final: true,
      cumulative_count: 0,
      trace: {
        ...TRACE,
        resolution: {
          outcome: "honoured",
          gaps: [{ item: { kind: "entity", id: holder }, reason: "set_incomplete" }],
        },
      },
    });
    const out = await client.recall({ query: "kettle", includeTrace: true });
    expect(out.evidenceComplete).toBe(false);
    expect(out.trace?.resolution.gaps).toEqual([
      { item: { kind: "entity", id: holder }, reason: "set_incomplete" },
    ]);
  });
});

describe("receipt", () => {
  it("names its operation, stages and outcome, and carries no space", async () => {
    const receipt = {
      op: "recall",
      server_request_id: REQUEST_ID,
      replayed: false,
      stages_us: { embed: 40, retrieve: 120 },
      total_us: 200,
      embed_tokens: 12,
      provider_usage: [{ model: "m", calls: 1, prompt_tokens: 12 }],
      schema_decl: { kind: "a_decl_from_tomorrow", id: 4 },
      outcome: { kind: "ok" },
    };
    const { client } = edge(
      {
        shape: "passages",
        evidence_complete: true,
        memories: [],
        claims: [],
        sets: [],
        paths: [],
        checked_answer: null,
        settled_through_lsn: "0",
        accepted_write_lsn: "0",
        receipt,
      },
      new Response(
        JSON.stringify({
          code: "permission_denied",
          receipt: { ...receipt, outcome: { kind: "refused", code: "permission_denied" } },
        }),
        { status: 403 },
      ),
    );
    const out = await client.recall({ query: "q" });
    expect(out.receipt).toEqual({
      op: "recall",
      serverRequestId: REQUEST_ID,
      replayed: false,
      stagesUs: { embed: 40, retrieve: 120 },
      totalUs: 200,
      embedTokens: 12,
      providerUsage: [{ model: "m", calls: 1, promptTokens: 12 }],
      schemaDecl: { kind: "unknown", id: 4 },
      outcome: { kind: "ok" },
    });
    const refused = await client.recall({ query: "q" }).catch((e: unknown) => e);
    expect(refused).toBeInstanceOf(BrainHttpError);
    expect((refused as BrainHttpError).receipt?.outcome).toEqual({
      kind: "refused",
      code: "permission_denied",
    });
  });
});

describe("identity, spaces, sessions and credentials", () => {
  it("names a space by space_id and never by Brain's storage id", async () => {
    const { client } = edge(
      {
        namespace: "ns",
        space_id: "0190c1a2-0000-7000-8000-000000000001",
        space: "notes",
        permissions: {},
      },
      { space_id: "s", created: true, created_at_unix_nanos: 1, last_active_unix_nanos: 1 },
      {
        data: [{ space_id: "s", created_at_unix_nanos: 1 }],
        meta: { cross_shard_complete: true },
      },
      { space_id: "s", existed: true, memories_forgotten: 2 },
      { space_id: "s", session_id: "7", created: true },
      new Response(
        '{"provider":"openai","model":"m","base_url":"https://api.openai.com",' +
          '"fingerprint":"abcd","created_at_unix_nanos":1792843455566064875}',
      ),
    );
    const me = await client.whoami();
    expect(me.space).toBe("notes");
    expect(me).not.toHaveProperty("brainSpaceId");
    expect((await client.createSpace()).spaceId).toBe("s");
    expect((await client.listSpaces()).data[0]?.spaceId).toBe("s");
    expect((await client.deleteSpace()).spaceId).toBe("s");
    expect(await client.createSession({ sessionId: 7n })).toMatchObject({
      spaceId: "s",
      sessionId: 7n,
    });
    const credential = await client.getLlmCredential();
    expect(credential.createdAtUnixNanos).toBe(1792843455566064875n);
  });
});

describe("change feed", () => {
  it("decodes an edge event's names", async () => {
    const edgeEvent = {
      from_kind: "memory",
      from_id: "1",
      to_kind: "entity",
      to_id: "00000000-0000-0000-0000-000000000002",
      kind: "mentions",
      relation_type_id: null,
      weight: 1,
      relation_id: null,
      superseded_relation_id: null,
      origin: "auto_derived",
    };
    const text =
      `event: message\ndata: ${JSON.stringify({
        event_type: "edge",
        memory_id: "1",
        session_id: "0",
        text: "",
        kind: "episodic",
        salience: 0,
        timestamp_unix_nanos: 1,
        lsn: "2",
        edge: edgeEvent,
      })}\n\n` +
      `event: receipt\ndata: ${JSON.stringify({
        receipt: {
          op: "subscribe",
          server_request_id: REQUEST_ID,
          replayed: false,
          stages_us: {},
          total_us: 1,
          outcome: { kind: "ok" },
        },
      })}\n\n`;
    const feed = new Subscription(
      new ReadableStream<Uint8Array>({
        start(controller) {
          controller.enqueue(new TextEncoder().encode(text));
          controller.close();
        },
      }),
    );
    const items = [];
    for await (const item of feed) items.push(item);
    const [event, receipt] = items;
    if (event?.kind !== "event") throw new Error("expected an event");
    expect(event.event.kind).toBe("episodic");
    expect(event.event.lsn).toBe(2n);
    expect(event.event.edge).toMatchObject({
      fromKind: "memory",
      toKind: "entity",
      kind: "mentions",
      origin: "auto_derived",
    });
    if (receipt?.kind !== "receipt") throw new Error("expected a receipt");
    expect(receipt.receipt.op).toBe("subscribe");
  });
});
