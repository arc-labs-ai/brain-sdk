/**
 * The HTTP tier: routing, auth, error mapping, and retry.
 *
 * `BrainHttpClient` is what talks to `brain-edge`, and it had no tests in any of
 * the three SDKs. The wire client's mock-server suites do not cover it — it is a
 * separate transport with its own error taxonomy and its own retry policy.
 *
 * Driven against a real in-process `node:http` server rather than the injectable
 * `fetch` seam, and rather than a live edge. A real server exercises actual
 * bytes, header casing and status handling, which a fake fetch does not; and the
 * interesting behaviour here is what happens when things go *wrong* — a 503 mid
 * retry, a `Retry-After` hint, a body that is not JSON, a socket that dies —
 * none of which is reachable on demand from a healthy edge.
 */

import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { readFileSync } from "node:fs";
import * as http from "node:http";

import { BrainHttpClient, BrainHttpError, type ListEntitiesQuery } from "../../src/http/index.js";
import { jitteredDelayMs } from "../../src/http/client.js";

const API_KEY = "brain_test-key";
const TRAVERSAL_RELATIONS = new URL(
  "../../../contract/fixtures/traversal-relations.json",
  import.meta.url,
);

const INSPECT_BODY = {
  memory_id: "m1",
  text: "Ada remembers the meeting.",
  sections: { links: { items: [], total: 0, truncated: false } },
  pending: ["entities"],
};

interface Seen {
  method: string;
  path: string;
  auth: string | undefined;
  contentType: string | undefined;
  idempotencyKey: string | undefined;
  body: unknown;
}

let server: http.Server;
let client: BrainHttpClient;
let seen: Seen[];
/** Queued replies, consumed in order: [status, body, extraHeaders]. */
let replies: Array<[number, unknown, Record<string, string>?]>;
/**
 * Memory id already stored for a given text, when this edge applies the dedup
 * rule. `null` leaves replies entirely to the queue.
 */
let deduped: Map<string, string> | null;
/** Memory ids handed out so far, so each fresh write gets its own. */
let minted: number;

/**
 * The dedup rule the edge applies to a memory write, used as these tests'
 * oracle: a body that asks for dedup and repeats text already stored returns
 * the first memory's id with `was_deduplicated` set and stores nothing new,
 * while a body that opts out stores a fresh memory every time. A body carrying
 * no `deduplicate` field is deduped: that is the edge's default. `null` when
 * this edge does not apply the rule.
 */
function dedupReply(body: unknown): [number, unknown] | null {
  if (deduped === null) return null;
  const sent = (body ?? {}) as { text?: string; deduplicate?: boolean };
  const text = sent.text ?? "";
  const asked = sent.deduplicate !== false;
  if (asked) {
    const hit = deduped.get(text);
    if (hit !== undefined) return [200, encodeReply(hit, true)];
  }
  minted += 1;
  const id = `mem-${minted}`;
  if (asked) deduped.set(text, id);
  return [200, encodeReply(id, false)];
}

/** An `EncodeResponseDto` body naming one memory. */
function encodeReply(memoryId: string, wasDeduplicated: boolean) {
  return {
    memory_id: memoryId,
    was_deduplicated: wasDeduplicated,
    salience: 0.5,
    kind: "episodic",
    ingested_at: "7",
    auto_edges_added: 0,
  };
}

beforeEach(async () => {
  seen = [];
  replies = [];
  deduped = null;
  minted = 0;
  server = http.createServer((req, res) => {
    const chunks: Buffer[] = [];
    req.on("data", (c: Buffer) => chunks.push(c));
    req.on("end", () => {
      const raw = Buffer.concat(chunks).toString();
      seen.push({
        method: req.method ?? "",
        path: req.url ?? "",
        auth: req.headers.authorization,
        contentType: req.headers["content-type"],
        idempotencyKey: req.headers["idempotency-key"] as string | undefined,
        body: raw ? JSON.parse(raw) : null,
      });
      // The write is applied first and the queue second, so a queued failure
      // loses the reply to a write that landed.
      const applied = dedupReply(seen[seen.length - 1]!.body);
      const [status, body, extra] = replies.shift() ?? applied ?? [200, {}, {}];
      const payload = typeof body === "string" ? body : JSON.stringify(body);
      res.writeHead(status, { "content-type": "application/json", ...(extra ?? {}) });
      res.end(payload);
    });
  });
  await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", resolve));
  const { port } = server.address() as import("node:net").AddressInfo;
  client = new BrainHttpClient({
    apiKey: API_KEY,
    baseUrl: `http://127.0.0.1:${port}`,
    // No sleeping in tests: the schedule is asserted separately from the
    // decision to retry.
    retry: { maxAttempts: 3, baseDelayMs: 0, maxDelayMs: 0 },
  });
});

afterEach(async () => {
  await new Promise<void>((resolve) => server.close(() => resolve()));
});

const PERMISSIONS = {
  can_encode: true,
  can_recall: true,
  can_plan: true,
  can_reason: true,
  can_forget: true,
  can_admin: false,
};
const WHOAMI = {
  namespace: "ns",
  space_id: "s",
  space: "notes",

  permissions: PERMISSIONS,
};

const civilClock = { year: 2022, month: 11, day: 11, hour: 0, minute: 6, second: 0, nanosecond: 0 };
const civilMinute = {
  value: { civil: civilClock },
  precision: "minute",
  zone: "floating",
} as const;

// --- routing and auth ------------------------------------------------------

describe("routing and auth", () => {
  it("encode posts to the right route, carrying the key", async () => {
    replies = [
      [
        200,
        {
          memory_id: "42",
          was_deduplicated: false,
          salience: 0.5,
          kind: "episodic",
          ingested_at: "7",
          auto_edges_added: 1,
        },
      ],
    ];
    const out = await client.encode({ text: "the sky is teal" });

    expect(seen).toHaveLength(1);
    expect([seen[0]!.method, seen[0]!.path]).toEqual(["POST", "/v1/memories"]);
    expect(seen[0]!.auth, "the API key must ride every request").toBe(`Bearer ${API_KEY}`);
    expect(seen[0]!.contentType).toBe("application/json");
    expect(seen[0]!.body).toEqual({ text: "the sky is teal" });
    expect(out.memoryId).toBe("42");
    expect(out.autoEdgesAdded).toBe(1);
  });

  it("speaks camelCase to callers and snake_case on the wire", async () => {
    // The rest of this SDK is camelCase, including its wire types; the edge's
    // JSON is snake_case. Both halves are asserted here so a change to either
    // side of the mapping shows up as a failure rather than as silently wrong
    // JSON that the mock happens to accept.
    replies = [
      [
        200,
        {
          memory_id: "7",
          was_deduplicated: true,
          salience: 0.25,
          kind: "episodic",
          ingested_at: "11",
          auto_edges_added: 0,
        },
      ],
    ];
    const text = "I took my turtles to the beach in Tampa yesterday!";
    const out = await client.encode({
      text,
      sourceContext: {
        createdAt: civilMinute,
        creator: "Nate",
        submitter: "archive-import",
        audience: [
          { agent: "Jo", primary: true },
          { agent: "Sam", primary: false },
        ],
        source: { id: "turn-6", title: "Conversation", partOf: "conversation-42" },
        attachments: [{ text: "Turtles on the beach", mediaType: "image/jpeg" }],
        lang: "en",
        region: "US",
        sourceKind: "conversation_turn",
        creatorKind: "person",
        participants: ["Jo", "Nate"],
        audienceGroup: "family",
        onBehalfOf: "Nate",
        organization: "Acme",
      },
    });

    expect(seen[0]!.body, "the edge must receive snake_case").toEqual({
      text,
      source_context: {
        created_at: civilMinute,
        creator: "Nate",
        submitter: "archive-import",
        audience: [
          { agent: "Jo", primary: true },
          { agent: "Sam", primary: false },
        ],
        source: { id: "turn-6", title: "Conversation", part_of: "conversation-42" },
        attachments: [{ text: "Turtles on the beach", media_type: "image/jpeg" }],
        lang: "en",
        region: "US",
        source_kind: "conversation_turn",
        creator_kind: "person",
        participants: ["Jo", "Nate"],
        audience_group: "family",
        on_behalf_of: "Nate",
        organization: "Acme",
      },
    });
    expect(out.memoryId, "the caller must receive camelCase").toBe("7");
    expect(out.wasDeduplicated).toBe(true);
    expect(out.ingestedAt).toBe(11n);
    expect(
      (out as unknown as Record<string, unknown>).memory_id,
      "no snake_case leaks through to the public type",
    ).toBeUndefined();
  });

  // A wrong path is a 404 against a real edge and silence against a mock, so
  // the route each verb uses is asserted directly.
  const routes: Array<[string, () => Promise<unknown>, string, string, unknown]> = [
    [
      "recall",
      () => client.recall({ query: "q" }),
      "POST",
      "/v1/recall",
      {
        answer_kind: "none",
        memories: [],
        sets: [],
        checked_answer: null,
        paths: [],
        settled_through_lsn: "0",
        accepted_write_lsn: "0",
      },
    ],
    [
      "forget",
      () => client.forget({ memoryId: "42" }),
      "DELETE",
      "/v1/memories",
      { memory_id: "1", was_already_forgotten: false, edges_removed: 0 },
    ],
    [
      "link",
      () => client.link({ source: "1", target: "2", kind: "caused" }),
      "POST",
      "/v1/links",
      {
        source: "1",
        target: "2",
        kind: "caused",
        weight: 1,
        created_at_unix_nanos: 0,
        already_existed: false,
      },
    ],
    [
      "unlink",
      () => client.unlink({ source: "1", target: "2", kind: "caused" }),
      "DELETE",
      "/v1/links",
      { source: "1", target: "2", kind: "caused", removed: true },
    ],
    ["whoami", () => client.whoami(), "GET", "/v1/whoami", WHOAMI],
    ["capabilities", () => client.capabilities(), "GET", "/v1/capabilities", {}],
  ];

  for (const [name, call, method, path, body] of routes) {
    it(`${name} hits ${method} ${path}`, async () => {
      replies = [[200, body]];
      await call().catch(() => {
        // A minimal body may not populate every field of the result type; the
        // assertion here is about the request, not the response shape.
      });
      expect(seen, `${method} ${path}: no request reached the server`).not.toHaveLength(0);
      expect([seen[0]!.method, seen[0]!.path]).toEqual([method, path]);
    });
  }
});

// --- the read-side, entity, graph and schema routes ------------------------

describe("read-side, entity, graph and schema routes", () => {
  // The other 16 of the edge's 25 method+path combos. Three of them share a
  // path with a verb above under a different method (`/v1/memories`, and
  // `/v1/schema` under GET/POST/PUT), which is exactly the case a path-only
  // check misses — so the method is asserted alongside the path.
  const routes: Array<[string, () => Promise<unknown>, string, string]> = [
    ["memoryInspect", () => client.memoryInspect("m1"), "GET", "/v1/memories/m1/inspect"],
    ["listEntities", () => client.listEntities(), "GET", "/v1/entities"],
    ["getEntity", () => client.getEntity("e1"), "GET", "/v1/entities/e1"],
    [
      "createEntity",
      () => client.createEntity({ entityTypeId: 1, canonicalName: "Ada" }),
      "POST",
      "/v1/entities",
    ],
    [
      "resolveEntity",
      () => client.resolveEntity({ candidateName: "Ada" }),
      "POST",
      "/v1/entities/resolve",
    ],
    ["traverse", () => client.traverseRelations("e1"), "POST", "/v1/entities/e1/traverse"],
    ["listRelations", () => client.listRelations("e1"), "GET", "/v1/entities/e1/relations"],
    ["getRelation", () => client.getRelation("r1"), "GET", "/v1/relations/r1"],
    ["listStatements", () => client.listStatements(), "GET", "/v1/statements"],
    ["getStatement", () => client.getStatement("s1"), "GET", "/v1/statements/s1"],
    ["graphFetch", () => client.graphFetch(), "GET", "/v1/graph"],
    ["getSchema", () => client.getSchema(), "GET", "/v1/schema"],
    ["uploadSchema", () => client.uploadSchema({ schemaDocument: "x" }), "POST", "/v1/schema"],
    [
      "validateSchema",
      () => client.validateSchema({ schemaDocument: "x" }),
      "POST",
      "/v1/schema/validate",
    ],
    [
      "replaceSchema",
      () => client.replaceSchema({ schemaDocument: "x", forceDropExisting: false }),
      "PUT",
      "/v1/schema",
    ],
  ];

  for (const [name, call, method, path] of routes) {
    it(`${name} hits ${method} ${path}`, async () => {
      replies = [[200, {}]];
      await call().catch(() => {
        // As above: an empty body does not populate the result type, and the
        // assertion here is about the request.
      });
      expect(seen, `${method} ${path}: no request reached the server`).not.toHaveLength(0);
      expect([seen[0]!.method, seen[0]!.path]).toEqual([method, path]);
    });
  }

  it("traversal carries relation identity, walk direction and the reached nodes", async () => {
    replies = [[200, readFileSync(TRAVERSAL_RELATIONS, "utf8")]];
    const start = "00000000-0000-0000-0000-000000000001";
    const result = await client.traverseRelations(start, { maxDepth: 3 });
    expect(result.totalPaths).toBe(1);
    expect(result.truncated).toBe(false);
    const steps = result.paths[0]!.steps;
    const [declared, open, projected] = steps;
    expect(steps.map((step) => step.depth)).toEqual([1, 2, 3]);
    expect(steps.map((step) => step.direction)).toEqual(["forward", "reverse", "forward"]);
    expect(declared!.from).toBe(start);
    expect(declared!.to).toBe(open!.from);
    expect(open!.to).toBe(projected!.from);
    expect(declared).toMatchObject({
      relationId: "00000000-0000-0000-0000-000000000011",
      relationType: "org:works_at",
      openLabel: null,
      symmetric: false,
      evidence: { count: 1, sources: [{ memoryId: "42", assertionId: null }] },
      recurrence: "recurring",
    });
    expect(open!.symmetric).toBe(true);
    expect(open!.openLabel).toEqual({
      text: "coaches",
      definition: "provides regular training",
      role: null,
      predicateId: null,
    });
    expect(projected!.openLabel).toEqual({
      text: "sent",
      definition: "cause to be delivered",
      role: { slot: "recipient" },
      predicateId: 17,
    });
    expect(projected!.evidence.count).toBe(3);
    expect(projected!.evidence.sources[0]!.assertionId).toEqual({
      memoryId: "170141183460469231731687303715884105728",
      generation: 9007199254740993n,
      ordinal: 2,
    });
    expect(projected).toMatchObject({
      polarity: "negative",
      modality: "possible",
      recurrence: "single",
    });
    expect(result.nodes).toEqual([
      { entityId: start, name: "Ada", kind: "person" },
      { entityId: "00000000-0000-0000-0000-000000000002", name: "Acme", kind: "organization" },
      { entityId: "00000000-0000-0000-0000-000000000003", name: null, kind: null },
      { entityId: "00000000-0000-0000-0000-000000000004", name: "Lima", kind: "place" },
    ]);
  });

  it("traversal rejects a step without its relation identity", async () => {
    const response = JSON.parse(readFileSync(TRAVERSAL_RELATIONS, "utf8"));
    delete response.paths[0].steps[0].evidence;
    replies = [[200, response]];
    await expect(client.traverseRelations("e1")).rejects.toThrow("invalid HTTP relation identity");
  });

  it("traversal rejects an unknown walk direction", async () => {
    const response = JSON.parse(readFileSync(TRAVERSAL_RELATIONS, "utf8"));
    response.paths[0].steps[0].direction = "sideways";
    replies = [[200, response]];
    await expect(client.traverseRelations("e1")).rejects.toThrow();
  });

  it("traversal sends labels, validity bounds and the qualified-walk flag in its body", async () => {
    replies = [[200, { paths: [], nodes: [], total_paths: 0, truncated: false }]];
    await client.traverseRelations("e1", {
      labels: ["coaches"],
      validFromUnixNanos: 10n,
      validToUnixNanos: 20n,
      includeQualified: true,
    });
    expect(seen[0]!.body).toEqual({
      labels: ["coaches"],
      valid_from_unix_nanos: 10,
      valid_to_unix_nanos: 20,
      include_qualified: true,
    });
  });

  it("relation writes send open wording and omit an unspecified definition", async () => {
    replies = [
      [200, { relation_id: "r1" }],
      [200, { relation_id: "r2" }],
      [200, { new_relation_id: "r3", version: 2 }],
    ];
    const endpoints = { fromEntity: "e1", toEntity: "e2" };
    const open = await client.createRelation({
      ...endpoints,
      relationType: "coaches",
      definition: "provides regular training",
    });
    expect(open.relationId).toBe("r1");
    expect(
      (await client.createRelation({ ...endpoints, relationType: "org:works_at" })).relationId,
    ).toBe("r2");
    const replacement = await client.supersedeRelation("r1", {
      ...endpoints,
      relationType: "brain:related_to",
    });
    expect(replacement.newRelationId).toBe("r3");
    expect(seen.map(({ method, path }) => [method, path])).toEqual([
      ["POST", "/v1/relations"],
      ["POST", "/v1/relations"],
      ["POST", "/v1/relations/r1/supersede"],
    ]);
    expect(seen.map(({ body }) => body)).toEqual([
      {
        from_entity: "e1",
        to_entity: "e2",
        relation_type: "coaches",
        definition: "provides regular training",
      },
      { from_entity: "e1", to_entity: "e2", relation_type: "org:works_at" },
      { from_entity: "e1", to_entity: "e2", relation_type: "brain:related_to" },
    ]);
  });

  it.each([1, 200])("decodes inspect with section_limit=%s", async (sectionLimit) => {
    replies = [[200, { ...INSPECT_BODY, vector: [0.5] }]];

    await expect(
      client.memoryInspect("m1", { asOf: 42n, include: "vector", sectionLimit }),
    ).resolves.toMatchObject({
      memoryId: "m1",
      sections: INSPECT_BODY.sections,
      pending: ["entities"],
      vector: [0.5],
    });
    expect(seen[0]!.path).toBe(
      `/v1/memories/m1/inspect?as_of=42&include=vector&section_limit=${sectionLimit}`,
    );
  });

  it("refuses a malformed inspect response through memoryInspect", async () => {
    replies = [[200, { ...INSPECT_BODY, sections: { links: { items: [], total: 0 } } }]];

    const result = client.memoryInspect("m1");
    await expect(result).rejects.toBeInstanceOf(BrainHttpError);
    await expect(result).rejects.toMatchObject({
      code: "protocol",
      message: expect.stringContaining("sections.links.truncated"),
    });
    expect(seen).toHaveLength(1);
  });

  it.each([0, 201, 1.5])(
    "refuses section_limit=%s before sending inspect",
    async (sectionLimit) => {
      replies = [[200, INSPECT_BODY]];

      const result = client.memoryInspect("m1", { sectionLimit });
      await expect(result).rejects.toBeInstanceOf(BrainHttpError);
      await expect(result).rejects.toMatchObject({
        code: "config",
        message: expect.stringContaining("section_limit"),
      });
      expect(seen).toHaveLength(0);
    },
  );

  it("decodes the memory list page from GET /v1/memories", async () => {
    replies = [
      [
        200,
        {
          data: [{ memory_id: "1", kind: "episodic", ingested_at: "1" }],
          meta: { next_cursor: "next", total: { exactness: "exact", value: 3 } },
        },
      ],
    ];

    const page = await client.memoryList();

    expect([seen[0]!.method, seen[0]!.path]).toEqual(["GET", "/v1/memories"]);
    expect(page.data[0]?.kind).toBe("episodic");
    expect(page.meta.nextCursor).toBe("next");
    expect(page.meta.total).toEqual({ exactness: "exact", value: 3 });
  });

  it("omits the query string entirely when no options are passed", async () => {
    replies = [[200, {}]];
    await client.listEntities();
    expect(seen[0]!.path, "a bare '?' is not a valid empty query").toBe("/v1/entities");
  });

  it("escapes a path id rather than splicing it into the path", async () => {
    // An id is caller data. Unescaped, a `/` in it would silently address a
    // different route.
    replies = [[200, {}]];
    await client.getEntity("weird/id?x").catch(() => {
      /* the request is expected to fail; the assertion is on what was sent */
    });
    expect(seen[0]!.path).toBe("/v1/entities/weird%2Fid%3Fx");
  });
});

// --- query strings ---------------------------------------------------------

describe("query parameters", () => {
  // Query filters use the edge's snake_case names.
  it("snake_cases query parameter names", async () => {
    replies = [[200, { entities: [], count: 0 }]];
    await client.listEntities({
      typeId: 3,
      kind: "person",
      prefix: "Ada",
      mentionCountMin: 2,
      includeTombstoned: true,
      includeMerged: false,
      limit: 10,
    });
    expect(seen[0]!.path).toBe(
      "/v1/entities?type_id=3&kind=person&prefix=Ada&mention_count_min=2" +
        "&include_tombstoned=true&include_merged=false&limit=10",
    );
  });

  it("snake_cases query names on every query-bearing route", async () => {
    const cases: Array<[() => Promise<unknown>, string, unknown?]> = [
      [
        () => client.memoryList({ dir: "asc", ingestedFrom: 0n, ingestedTo: 100n }),
        "/v1/memories?dir=asc&ingested_from=0&ingested_to=100",
        { data: [], meta: { total: { exactness: "exact", value: 0 } } },
      ],
      [
        () => client.getRelation("r1", { followSupersession: false }),
        "/v1/relations/r1?follow_supersession=false",
      ],
      [
        () => client.getStatement("s1", { followSupersession: true }),
        "/v1/statements/s1?follow_supersession=true",
      ],
      [
        () => client.listStatements({ minConfidence: 0.5, onlyCurrent: false }),
        "/v1/statements?min_confidence=0.5&only_current=false",
      ],
      [
        () => client.graphFetch({ includeMemories: true, includeMemoryEdges: true }),
        "/v1/graph?include_memories=true&include_memory_edges=true",
      ],
      [
        () => client.getSchema({ namespace: "ns", version: 2 }),
        "/v1/schema?namespace=ns&version=2",
      ],
      [
        () => client.listRelations("e1", { includeSuperseded: true }),
        "/v1/entities/e1/relations?include_superseded=true",
      ],
      [
        () => client.listRelations("e1", { label: "coaches", asOfUnixNanos: 5n }),
        "/v1/entities/e1/relations?label=coaches&as_of_unix_nanos=5",
      ],
      [
        () => client.graphFetch({ validFromUnixNanos: 1n, validToUnixNanos: 9n }),
        "/v1/graph?valid_from_unix_nanos=1&valid_to_unix_nanos=9",
      ],
    ];
    for (const [call, expected, body = {}] of cases) {
      seen = [];
      replies = [[200, body]];
      await call().catch(() => {
        /* the request is expected to fail; the assertion is on what was sent */
      });
      expect(seen[0]!.path).toBe(expected);
    }
  });

  it("sends the relation-type filter as `type`, the name the edge reads", async () => {
    // The edge's field is `relation_type` with `#[serde(rename = "type")]`, so
    // the mechanical snake_case of a `relationType` property would be wrong.
    replies = [[200, { relations: [], count: 0 }]];
    await client.listRelations("e1", { direction: "to", type: "org:employs" });
    expect(seen[0]!.path).toBe("/v1/entities/e1/relations?direction=to&type=org%3Aemploys");
  });

  it("drops an undefined option instead of sending it", async () => {
    // `exactOptionalPropertyTypes` stops a TS caller writing `limit: undefined`
    // literally, but an object spread — or a JS caller — still produces one.
    const query = { prefix: "Ada", limit: undefined } as unknown as ListEntitiesQuery;
    replies = [[200, {}]];
    await client.listEntities(query);
    expect(seen[0]!.path, "`limit=undefined` would be a 400, not a default").toBe(
      "/v1/entities?prefix=Ada",
    );
  });
});

// --- camelCase across the new routes ---------------------------------------

describe("field names on the new routes", () => {
  it("sends a camelCase body as snake_case JSON", async () => {
    replies = [[200, { entity_id: "e9" }]];
    const out = await client.createEntity({
      entityTypeId: 7,
      canonicalName: "Ada Lovelace",
      aliases: ["Ada"],
    });
    expect(seen[0]!.body).toEqual({
      entity_type_id: 7,
      canonical_name: "Ada Lovelace",
      aliases: ["Ada"],
    });
    expect(out.entityId).toBe("e9");
  });

  it("camelCases a nested response, including through arrays", async () => {
    replies = [
      [
        200,
        {
          entities: [
            {
              entity_id: "e1",
              entity_type_id: 2,
              canonical_name: "Ada",
              aliases: [],
              mention_count: 3,
              created_at_unix_nanos: 1,
              updated_at_unix_nanos: 2,
              merged_into: null,
            },
          ],
          count: 1,
        },
      ],
    ];
    const out = await client.listEntities();
    expect(out.count).toBe(1);
    expect(out.entities[0]!.entityTypeId).toBe(2);
    expect(out.entities[0]!.createdAtUnixNanos).toBe(1n);
    expect(out.entities[0]!.mergedInto).toBeNull();
    expect(
      (out.entities[0] as unknown as Record<string, unknown>).entity_id,
      "no snake_case leaks through to the public type",
    ).toBeUndefined();
  });

  it("leaves a tagged union's tag alone — it is a value, not a key", async () => {
    // `unix_nanos` is the discriminant of StatementValue. Only keys are
    // rewritten; camelCasing the tag would break every `switch` on it.
    replies = [
      [
        200,
        {
          statement_id: "s1",
          kind: "fact",
          subject: "e1",
          predicate: "born_at",
          object: { kind: "value", value: { type: "unix_nanos", value: 42 } },
          confidence: 1,
          event_at_unix_nanos: 42,
          valid_from_unix_nanos: 1,
          valid_to_unix_nanos: 0,
          tombstoned: false,
        },
      ],
    ];
    const out = await client.getStatement("s1");
    expect(out.statementId).toBe("s1");
    expect(out.object.kind).toBe("value");
    if (out.object.kind !== "value") throw new Error("unreachable");
    expect(out.object.value.type).toBe("unix_nanos");
  });
});

// --- supersession, provenance and merge redirects --------------------------

describe("supersession, provenance and merge redirects", () => {
  it("carries a statement's chain and provenance", async () => {
    // Without these the head of a chain was indistinguishable from a row that
    // had never been revised: an absent `supersededBy` is what makes this one
    // current, and `supersedes`/`chainRoot` are what make its history
    // reachable at all.
    replies = [
      [
        200,
        {
          statement_id: "s2",
          kind: "fact",
          subject: "e1",
          subject_name: "Ada Lovelace",
          subject_kind: "person",
          predicate: "knows",
          object: { kind: "entity", id: "e2" },
          object_name: "Charles Babbage",
          object_kind: null,
          confidence: 0.9,
          event_at_unix_nanos: 1,
          valid_from_unix_nanos: 2,
          valid_to_unix_nanos: 0,
          tombstoned: false,
          version: 2,
          supersedes: "s1",
          chain_root: "s1",
          extractor_id: 4,
          extracted_at_unix_nanos: 77,
          schema_version: 3,
          tombstoned_at_unix_nanos: 0,
          tombstone_reason: "none",
        },
      ],
    ];
    const out = await client.getStatement("s2");
    expect(out).toMatchObject({
      subjectName: "Ada Lovelace",
      subjectKind: "person",
      objectName: "Charles Babbage",
      objectKind: null,
    });
    expect(out.version).toBe(2);
    expect(out.supersedes).toBe("s1");
    expect(out.supersededBy, "nothing replaced it — it is the head").toBeUndefined();
    expect(out.chainRoot, "the claim's identity, not this row's").toBe("s1");
    expect(out.extractorId).toBe(4);
    expect(out.extractedAtUnixNanos).toBe(77n);
    expect(out.schemaVersion).toBe(3);
    expect(out.tombstonedAtUnixNanos).toBe(0n);
    expect(out.tombstoneReason).toBe("none");
  });

  it("carries a relation's chain, provenance and property blob", async () => {
    replies = [
      [
        200,
        {
          relation_id: "r2",
          relation_type: "org:works_at",
          open_label: null,
          symmetric: false,
          evidence: { count: 2, sources: [{ memory_id: "42", assertion_id: null }] },
          from_entity: "e1",
          from_name: "Ada Lovelace",
          from_kind: "person",
          to_entity: "e2",
          to_name: null,
          to_kind: null,
          polarity: "negative",
          modality: "intended",
          recurrence: "single",
          record: {
            confidence: 0.9,
            valid_from_unix_nanos: 1,
            valid_to_unix_nanos: 0,
            tombstoned: false,
            properties: "0badc0de",
            version: 2,
            superseded_by: null,
            supersedes: "r1",
            chain_root: "r1",
            extractor_id: 4,
            extracted_at_unix_nanos: 77,
            tombstoned_at_unix_nanos: 0,
          },
        },
      ],
    ];
    const out = await client.getRelation("r2");
    expect(out).toMatchObject({ polarity: "negative", modality: "intended", recurrence: "single" });
    expect(out).toMatchObject({
      fromName: "Ada Lovelace",
      fromKind: "person",
      toName: null,
      toKind: null,
    });
    expect(out.relationId).toBe("r2");
    expect(out.evidence).toEqual({ count: 2, sources: [{ memoryId: "42", assertionId: null }] });
    const record = out.record;
    // The blob a supersede would otherwise drop, read back as hex.
    expect(record.properties).toBe("0badc0de");
    expect(record.version).toBe(2);
    expect(record.supersedes).toBe("r1");
    expect(record.supersededBy).toBeNull();
    expect(record.chainRoot).toBe("r1");
    expect(record.extractorId).toBe(4);
    expect(record.extractedAtUnixNanos).toBe(77n);
    expect(record.tombstonedAtUnixNanos).toBe(0n);
  });

  it("decodes declared and open relation rows from one shape", async () => {
    const record = {
      confidence: 0.5,
      valid_from_unix_nanos: 0,
      valid_to_unix_nanos: 0,
      tombstoned: false,
      properties: null,
      version: 1,
      superseded_by: null,
      supersedes: null,
      chain_root: "r1",
      extractor_id: 0,
      extracted_at_unix_nanos: 1,
      tombstoned_at_unix_nanos: 0,
    };
    const declared = {
      relation_id: "r1",
      relation_type: "org:works_at",
      open_label: null,
      symmetric: false,
      evidence: { count: 1, sources: [{ memory_id: "7", assertion_id: null }] },
      from_entity: "e1",
      from_name: "Ada Lovelace",
      from_kind: "person",
      to_entity: "e2",
      to_name: "Analytical Engine",
      to_kind: "thing",
      polarity: "positive",
      modality: "actual",
      recurrence: "single",
      record,
    };
    const open = {
      ...declared,
      relation_id: "r3",
      relation_type: "brain:related_to",
      open_label: {
        text: "works alongside",
        definition: "collaborate with on assigned work",
        role: { slot: "participant" },
        predicate_id: 9,
      },
      symmetric: true,
      evidence: {
        count: 40,
        sources: [
          { memory_id: "42", assertion_id: { memory_id: "42", generation: "1", ordinal: 2 } },
        ],
      },
      to_entity: "e3",
      to_name: null,
      to_kind: null,
      recurrence: "recurring",
    };
    replies = [[200, { relations: [declared, open], count: 2 }]];
    const [typed, projected] = (await client.listRelations("e1")).relations;
    expect(typed!.record.chainRoot).toBe("r1");
    expect(typed).toMatchObject({ toName: "Analytical Engine", toKind: "thing" });
    expect(projected).toMatchObject({ fromName: "Ada Lovelace", toName: null, toKind: null });
    expect(typed!.symmetric).toBe(false);
    expect(projected!.symmetric).toBe(true);
    expect(projected!.openLabel?.predicateId).toBe(9);
    expect(projected!.evidence.count).toBe(40);
    expect(projected!.evidence.sources[0]!.assertionId).toEqual({
      memoryId: "42",
      generation: 1n,
      ordinal: 2,
    });

    replies = [[200, { relations: [{ ...open, to_name: 7 }], count: 1 }]];
    await expect(client.listRelations("e1")).rejects.toThrow(
      "invalid HTTP relation endpoint caption",
    );

    replies = [[200, { relations: [{ ...open, record: null }], count: 1 }]];
    await expect(client.listRelations("e1")).rejects.toThrow("invalid HTTP relation record");

    const tooMany = Array.from({ length: 33 }, () => ({ memory_id: "1", assertion_id: null }));
    replies = [
      [200, { relations: [{ ...open, evidence: { count: 33, sources: tooMany } }], count: 1 }],
    ];
    await expect(client.listRelations("e1")).rejects.toThrow("invalid HTTP relation identity");
  });

  it("discloses a merged-away id through resolvedFrom", async () => {
    // The edge walked `e1 -> e5 -> e9` and answered with e9. Nothing else in
    // the body says the id moved, so a caller blind to `resolvedFrom` files
    // e9's name and mentions under the e1 it asked for.
    replies = [
      [
        200,
        {
          entity_id: "e9",
          entity_type_id: 7,
          canonical_name: "Ada Lovelace",
          aliases: ["Ada"],
          attributes: "0badc0de",
          mention_count: 3,
          created_at_unix_nanos: 1,
          updated_at_unix_nanos: 2,
          merged_into: null,
          resolved_from: ["e1", "e5"],
          duplicate_candidates: ["e3"],
        },
      ],
    ];
    const out = await client.getEntity("e1");
    expect(out.entityId, "the survivor, not the id requested").toBe("e9");
    expect(out.resolvedFrom).toEqual(["e1", "e5"]);
    expect(out.duplicateCandidates).toEqual(["e3"]);
    // `updateEntity` replaces this blob, so a caller must be able to read it.
    expect(out.attributes).toBe("0badc0de");
  });

  it("still decodes a reply that omits every one of them", async () => {
    // A missing field must cost the caller that field, not the whole read.
    replies = [
      [
        200,
        {
          entity_id: "e1",
          entity_type_id: 7,
          canonical_name: "Ada Lovelace",
          aliases: [],
          mention_count: 0,
          created_at_unix_nanos: 1,
          updated_at_unix_nanos: 2,
          merged_into: null,
        },
      ],
    ];
    const out = await client.getEntity("e1");
    expect(out.resolvedFrom).toBeUndefined();
    expect(out.duplicateCandidates).toBeUndefined();
    expect(out.attributes).toBeUndefined();
    expect(out.canonicalName, "the rest of the row still arrives").toBe("Ada Lovelace");
  });

  it("decodes a structured recall trace with exact IDs and camelCase fields", async () => {
    replies = [
      [
        200,
        `{
                "shape":"passages","evidence_complete":true,"memories":[],"sets":[],"paths":[],"checked_answer":null,
                "settled_through_lsn":"9007199254740993","accepted_write_lsn":"18446744073709551615",
                "trace":{
                    "retrievers": [],
                    "space_reads": [],
                    "filter_chain": {"before":1,"after_salience":1,"after_type":1,"after_temporal":1,"after_confidence":1,"after_tombstone":1,"after_supersession":1,"after_as_of":1,"after_summary":1,"after_limit":1,"dropped_by_salience":[],"dropped_by_type":[],"dropped_by_temporal":[],"dropped_by_confidence":[],"dropped_by_tombstone":[],"dropped_by_supersession":[],"dropped_by_as_of":[],"dropped_by_summary":[],"dropped_by_limit":[]},
                    "rerank": null,
                    "total_latency_ms": 1.5,
                    "fusion": {"items":[{"memory_id":"340282366920938463463374607431768211455","rrf_score":0.5,"lane_scores":[{"retriever":"lexical","score":0.5}]}]},
                    "occurrence": {"seeds": 2, "admissions": 1, "reached": 3, "visited": 9, "cap": "peers",
                      "hop": {"reads": 4, "hubs_skipped": 0, "steps_rejected_by_witness": 1, "paths": [
                        {"seed": "7", "r1": "07070707-0707-0707-0707-070707070707",
                         "entity": "08080808-0808-0808-0808-080808080808", "r2": null, "target": "8",
                         "path_score": 0.25, "depth": 2, "admitted": true}]}},
                    "diagnostics": {"lexical_terms":["kettl"],"scorer_promotions":[{"scorer":"claim:lexical","memory_ids":["340282366920938463463374607431768211455"]}],"scores":[{"memory_id":"340282366920938463463374607431768211455","before_weight":0.5,"after_weight":0.25,"rank_before_diversity":0,"rank_after_diversity":1}],"graph_seed_ids":["340282366920938463463374607431768211455"],"graph_peer_ids":["340282366920938463463374607431768211455"],"graph_truncations":1},
                    "assembly": {"graph_only":[],"statement_sourced":[],"projector_dropped":[],"order_into_resolution":[]},
                    "resolution": {"outcome":"not_declared","gaps":[]},
                    "embed": {"cue_latency_ms":1.25,"query_latency_ms":0,"query_reused_cue":true,"query_hedge_fired":false,"query_hedge_won":false,"semantic_unavailable":false},
                    "future_stage": {}
                }
            }`,
      ],
    ];
    const out = await client.recall({ query: "kettle", includeTrace: true });
    expect([out.settledThroughLsn, out.acceptedWriteLsn]).toEqual([
      9_007_199_254_740_993n,
      18_446_744_073_709_551_615n,
    ]);
    expect(seen[0]!.body).toEqual({ query: "kettle", include_trace: true });
    expect(out.trace?.filterChain.afterLimit).toBe(1);
    expect(out.trace?.occurrence).toMatchObject({ admissions: 1, reached: 3 });
    expect(out.trace?.occurrence.hop.stepsRejectedByWitness).toBe(1);
    expect(out.trace?.occurrence.hop.paths[0]).toEqual({
      seed: "7",
      r1: "07070707-0707-0707-0707-070707070707",
      entity: "08080808-0808-0808-0808-080808080808",
      r2: null,
      target: "8",
      pathScore: 0.25,
      depth: 2,
      admitted: true,
    });
    expect(out.trace?.fusion?.items[0]?.memoryId).toBe("340282366920938463463374607431768211455");
    expect(out.trace?.fusion?.items[0]?.laneScores[0]?.retriever).toBe("lexical");
    expect(out.trace?.resolution.outcome).toBe("not_declared");
  });

  it.each([
    ["settledThroughLsn", { accepted_write_lsn: "0" }],
    ["acceptedWriteLsn", { settled_through_lsn: "0" }],
    ["settledThroughLsn", { settled_through_lsn: 7, accepted_write_lsn: "0" }],
    [
      "acceptedWriteLsn",
      {
        sets: [],
        checked_answer: null,
        paths: [],
        settled_through_lsn: "0",
        accepted_write_lsn: "18446744073709551616",
      },
    ],
  ] as const)(
    "rejects a recall answer whose %s watermark is absent or malformed",
    async (field, marks) => {
      replies = [[200, { answer_kind: "none", memories: [], checked_answer: null, ...marks }]];
      await expect(client.recall({ query: "kettle" })).rejects.toMatchObject({
        status: 0,
        code: "protocol",
        message: `invalid recall field: ${field}`,
      });
    },
  );

  it("sends recall filters only when supplied", async () => {
    replies = [
      [
        200,
        {
          answer_kind: "none",
          memories: [],
          sets: [],
          checked_answer: null,
          paths: [],
          settled_through_lsn: "0",
          accepted_write_lsn: "0",
        },
      ],
      [
        200,
        {
          answer_kind: "none",
          memories: [],
          sets: [],
          checked_answer: null,
          paths: [],
          settled_through_lsn: "0",
          accepted_write_lsn: "0",
        },
      ],
    ];
    await client.recall({ query: "kettle" });
    expect(seen[0]!.body).toEqual({ query: "kettle" });
    await client.recall({ query: "kettle", speaker: "Ada", kinds: ["episodic"] });
    expect(seen[1]!.body).toEqual({ query: "kettle", speaker: "Ada", kinds: ["episodic"] });
  });

  it("sends a said-at window with only the bounds it names, as signed integers", async () => {
    const empty = {
      answer_kind: "none",
      memories: [],
      sets: [],
      checked_answer: null,
      paths: [],
      settled_through_lsn: "0",
      accepted_write_lsn: "0",
    };
    replies = [
      [200, empty],
      [200, empty],
    ];
    await client.recall({ query: "kettle", timeWindow: { fromUnixNanos: -5n } });
    expect(seen[0]!.body).toEqual({ query: "kettle", time_window: { from_unix_nanos: -5 } });
    await client.recall({
      query: "what did I say on 3/14?",
      timeWindow: { referenceUnixNanos: 1_700_000_000_000n },
    });
    expect(seen[1]!.body).toEqual({
      query: "what did I say on 3/14?",
      time_window: { reference_unix_nanos: 1_700_000_000_000 },
    });
  });
});

describe("write assertion contracts", () => {
  it("sends a direct vector with separate source context", async () => {
    const text = "The instrument was calibrated.";
    const modelFingerprint = "31".repeat(16);
    const memoryId = "340282366920938463463374607431768211455";
    const ingestedAt = 1_749_721_200_000_000_005n;
    const sourceNanos = -9_007_199_254_740_993n;
    const zone = { offset: 0 };
    replies = [[200, { ...encodeReply(memoryId, false), ingested_at: ingestedAt.toString() }]];

    const out = await client.encodeVector({
      text,
      vector: [0.5],
      modelFingerprint,
      sourceContext: { createdAt: { value: { instant: sourceNanos }, precision: "nanos", zone } },
    });

    expect(out).toMatchObject({ memoryId, ingestedAt });
    expect(seen[0]).toMatchObject({ method: "POST", path: "/v1/memories/vector" });
    expect(seen[0]!.body).toEqual({
      text,
      vector: [0.5],
      model_fingerprint: modelFingerprint,
      deduplicate: true,
      source_context: {
        created_at: { value: { instant: sourceNanos.toString() }, precision: "nanos", zone },
      },
    });
  });

  it("preserves exact IDs and the interval of the promoting assertion in recall", async () => {
    const memoryId = "340282366920938463463374607431768211455";
    const text = "The deployment started at 02:10 UTC.";
    const quote = "at 02:10 UTC";
    const start = Buffer.byteLength(text.slice(0, text.indexOf(quote)));
    const span = { start, end: start + Buffer.byteLength(quote) };
    const lower = 1_749_694_200_000_000_001n;
    const upper = lower + 60_000_000_000n;
    const createdAtNanos = 1_749_721_200_000_000_003n;
    const ingestedAt = createdAtNanos + 1_000n;
    const generation = 9_007_199_254_740_993n;
    const zone = { offset: 0 };
    const member = {
      memory_id: memoryId,
      text,
      ingested_at: ingestedAt.toString(),
      creator: null,
      created_at: { value: { instant: createdAtNanos.toString() }, precision: "nanos", zone },
      assertion: {
        id: { memory_id: memoryId, generation: generation.toString(), ordinal: 3 },
        time: {
          start: { known: { instant: lower.toString() } },
          end: { known: { instant: upper.toString() } },
          precision: "minute",
          approximate: false,
          span,
          anchor: null,
          text: quote,
        },
      },
    };
    const neighbor = {
      memory_id: "41",
      text: "Beginning the deployment.",
      ingested_at: (ingestedAt - 1n).toString(),
      creator: null,
      attachments: [{ text: "rollout plan", media_type: "application/pdf" }],
      matched: false,
    };
    replies = [
      [
        200,
        {
          shape: "passages",
          evidence_complete: true,
          sets: [],
          checked_answer: null,
          paths: [],
          settled_through_lsn: "0",
          accepted_write_lsn: "0",
          memories: [
            {
              ...member,
              attachments: [
                { text: "deploy dashboard screenshot", media_type: "image/png" },
                { text: "release notes", media_type: "text/markdown" },
              ],
              claims: [],
              exchange: [neighbor, { ...member, matched: true }],
            },
          ],
        },
      ],
    ];

    const { memories } = await client.recall({ query: "When did the deployment start?" });
    expect(memories).toHaveLength(1);
    const hit = memories[0]!;
    expect(hit.memoryId).toBe(memoryId);
    expect(hit.createdAt).toEqual({ value: { instant: createdAtNanos }, precision: "nanos", zone });
    expect(hit.ingestedAt).toBe(ingestedAt);
    expect(hit.assertion).toEqual({
      id: { memoryId, generation, ordinal: 3 },
      time: {
        start: { known: { instant: lower } },
        end: { known: { instant: upper } },
        precision: "minute",
        approximate: false,
        span,
        anchor: null,
        text: quote,
      },
    });
    expect(hit.exchange).toHaveLength(2);
    const [before, matched] = hit.exchange;
    expect(before?.matched).toBe(false);
    expect(before?.createdAt).toBeUndefined();
    expect(before?.ingestedAt).toBe(ingestedAt - 1n);
    expect(before?.assertion).toBeUndefined();
    expect(hit.attachments).toEqual([
      { text: "deploy dashboard screenshot", mediaType: "image/png" },
      { text: "release notes", mediaType: "text/markdown" },
    ]);
    expect(before?.attachments).toEqual([{ text: "rollout plan", mediaType: "application/pdf" }]);
    expect(matched?.attachments).toBeUndefined();
    expect(matched).toMatchObject({
      memoryId,
      matched: true,
      createdAt: hit.createdAt,
      ingestedAt,
      assertion: hit.assertion,
    });
  });

  it("preserves qualification on a graph relation and leaves a mention unqualified", async () => {
    replies = [
      [
        200,
        {
          nodes: [],
          edges: [
            {
              from_id: "e1",
              to_id: "e2",
              kind: "relation",
              relation_id: "r2",
              relation_type: "org:works_at",
              open_label: null,
              symmetric: false,
              evidence: { count: 1, sources: [] },
              polarity: "negative",
              modality: "permitted",
              recurrence: "single",
            },
            { from_id: "42", to_id: "e2", kind: "mentions", label: "" },
          ],
        },
      ],
    ];

    const page = await client.graphFetch();
    expect(page.nextCursor).toBeUndefined();
    expect(page.edges).toHaveLength(2);
    const [relation, mention] = page.edges;
    expect(relation).toMatchObject({
      fromId: "e1",
      toId: "e2",
      polarity: "negative",
      modality: "permitted",
      recurrence: "single",
    });
    expect(mention).toMatchObject({ fromId: "42", toId: "e2", kind: "mentions" });
    expect(mention?.polarity ?? null).toBeNull();
    expect(mention?.modality ?? null).toBeNull();
    expect(mention?.recurrence ?? null).toBeNull();
  });

  it("reads graph statement edges, node kinds and states, and supersedes links", async () => {
    const statement = (state: string) => ({
      statement_id: "s1",
      predicate: "brain:works_at--0a1b2c3d4e5f6071",
      state,
      polarity: "negative",
    });
    replies = [
      [
        200,
        {
          nodes: [
            { id: "e1", kind: "entity", label: "Ada", type_qname: null, entity_kind: "person" },
            {
              id: "s1",
              kind: "statement",
              label: "salary: 1",
              type_qname: null,
              entity_kind: null,
              state: "contested",
            },
          ],
          edges: [
            {
              from_id: "e1",
              to_id: "e2",
              kind: "fact",
              label: "works at",
              statement: statement("current"),
            },
            {
              from_id: "e1",
              to_id: "s1",
              kind: "has_statement",
              label: "salary",
              statement: statement("contested"),
            },
            { from_id: "7", to_id: "6", kind: "supersedes", label: "supersedes" },
          ],
        },
      ],
    ];
    const page = await client.graphFetch();
    expect(page.nodes[0]).toEqual({
      id: "e1",
      kind: "entity",
      label: "Ada",
      typeQname: null,
      entityKind: "person",
    });
    expect(page.nodes[1]!.state).toBe("contested");
    expect(page.edges[0]).toMatchObject({
      kind: "fact",
      statement: {
        statementId: "s1",
        predicate: "brain:works_at--0a1b2c3d4e5f6071",
        state: "current",
        polarity: "negative",
      },
    });
    expect(page.edges[2]).toMatchObject({ kind: "supersedes", fromId: "7", toId: "6" });

    replies = [
      [200, { nodes: [], edges: [{ from_id: "e1", to_id: "e2", kind: "fact", label: "x" }] }],
    ];
    await expect(client.graphFetch()).rejects.toThrow("invalid HTTP graph edge statement");
    replies = [
      [
        200,
        {
          nodes: [],
          edges: [
            {
              from_id: "1",
              to_id: "2",
              kind: "mentions",
              label: "",
              statement: statement("current"),
            },
          ],
        },
      ],
    ];
    await expect(client.graphFetch()).rejects.toThrow("invalid HTTP graph edge statement");
  });

  it("preserves cited assertion fallbacks, references and clocks in memory inspection", async () => {
    const memoryId = "340282366920938463463374607431768211455";
    const low = "9007199254740993.01";
    const high = "9007199254740993.03";
    const rangeText = `${low}–${high}`;
    const quote = "within 48 h of calibration";
    const observationText = `Réservoir held ${rangeText} Pa ${quote}.`;
    const fragment = "Service desk.";
    const text = `${observationText} ${fragment}`;
    const cite = (surface: string) => {
      const start = Buffer.byteLength(text.slice(0, text.indexOf(surface)));
      return { start, end: start + Buffer.byteLength(surface) };
    };
    const schemaGenerationId = Uint8Array.from({ length: 32 }, (_, i) => i);
    const generationHex = Buffer.from(schemaGenerationId).toString("hex");
    const generation = 0xffff_ffff_ffff_ffffn;
    const wireId = (ordinal: number) => ({
      memory_id: memoryId,
      generation: generation.toString(),
      ordinal,
    });
    const assertionId = (ordinal: number) => ({ memoryId, generation, ordinal });
    const range: { low: string | number; high: string } = { low, high };
    const quantity = {
      value: { range },
      unit: { text: "Pa", code: "Pa" },
      property: "pressure",
      bound: "at_most",
      inferred: false,
      derived: false,
      spans: { value: cite(rangeText), unit: cite("Pa") },
    };
    const anchoredTime = {
      text: quote,
      span: cite(quote),
      value: null,
      precision: "hour",
      zone: "floating",
      approximate: false,
      anchor: { target: wireId(1), relation: "after", offset: { at_most: "PT48H" } },
      rule: "FREQ=WEEKLY;INTERVAL=2;BYDAY=TU,TH",
    };
    const common = {
      schema_generation_id: generationHex,
      kind: "state",
      polarity: "positive",
      modality: "actual",
      recurrence: "single",
      roles: [],
      circumstances: [],
      attribution: [],
      links: [],
      nested: false,
    };
    const empty = { rows: [], total: 0 };
    const assertionInspect = {
      assertions: {
        rows: [
          {
            ...common,
            assertion_id: wireId(1),
            text: "calibration",
            span: cite("calibration"),
            kind: "event",
            predicate: {
              base_form: "calibrate",
              definition: "Adjust an instrument to a reference standard",
              text: "calibration",
              span: cite("calibration"),
              lang: "en",
              resolution: { declared: 7 },
              symmetric: false,
            },
            fallback: "declared",
          },
          {
            ...common,
            assertion_id: wireId(2),
            text: observationText,
            span: cite(observationText),
            predicate: {
              base_form: "hold",
              definition: "Maintain pressure",
              text: "held",
              span: cite("held"),
              lang: "en",
              resolution: "open",
              symmetric: false,
            },
            circumstances: [
              { slot: "quantity", value: { quantity }, citation: { span: cite(rangeText) } },
              { slot: "time", value: { time: anchoredTime }, citation: { span: cite(quote) } },
            ],
            attribution: [{ agent: "creator", basis: "shared", span: null }],
            fallback: "open",
          },
          {
            ...common,
            assertion_id: wireId(3),
            text: fragment,
            span: cite(fragment),
            predicate: null,
            roles: [
              { slot: "content", value: { literal: fragment }, citation: { span: cite(fragment) } },
            ],
            fallback: { unstructured: { created_at: civilMinute } },
          },
        ],
        total: 4,
        next: "next_assertions",
      },
      receipt: {
        schema_generation_id: generationHex,
        detect: { completed: { findings: empty } },
        compose: {
          completed: {
            used: empty,
            unused: empty,
            outcomes: {
              rows: [
                ...[1, 2, 3].map((ordinal) => ({ ordinal, outcome: "decoded" })),
                {
                  ordinal: 5,
                  outcome: {
                    rejected: {
                      reason: "malformed_time",
                      path: "facts[4].time.value",
                      detail: null,
                    },
                  },
                },
              ],
              total: 5,
              next: "next_compose",
            },
            opened: { rows: [], total: 0, returned: 0 },
          },
        },
        admit: {
          completed: {
            outcomes: {
              rows: [
                ...[1, 2, 3, 4].map((ordinal) => ({
                  ordinal,
                  disposition: { admitted: wireId(ordinal) },
                })),
                { ordinal: 5, disposition: { dropped: { compose_rejected: "malformed_time" } } },
              ],
              total: 5,
            },
            downgrades: empty,
            diagnostics: {
              rows: [
                { ordinal: 5, kind: "quote_normalized", path: "facts[4].quote" },
                { ordinal: 5, kind: "quote_normalized", path: "facts[4].quote" },
              ],
              total: 2,
            },
          },
        },
      },
    };
    const response = {
      memory_id: memoryId,
      text,
      sections: { links: { items: [], total: 0, truncated: false } },
      pending: [],
      source_context: { created_at: civilMinute },
      assertion_inspect: assertionInspect,
    };
    replies = [[200, response]];

    const inspection = await client.memoryInspect(memoryId, {
      trace: true,
      limit: 4,
      cursors: { compose_used: "abc" },
    });
    expect(seen[0]).toMatchObject({
      method: "GET",
      path: `/v1/memories/${memoryId}/inspect?compose_used=abc&trace=true&limit=4`,
    });
    expect(inspection).toMatchObject({
      memoryId,
      text,
      sourceContext: { createdAt: civilMinute },
      sections: { links: { items: [], total: 0, truncated: false } },
      pending: [],
    });
    expect(inspection.assertionInspect).toMatchObject({
      assertions: {
        rows: [
          {
            assertionId: assertionId(1),
            schemaGenerationId,
            kind: "event",
            predicate: { baseForm: "calibrate", resolution: { declared: 7 } },
            fallback: "declared",
          },
          {
            assertionId: assertionId(2),
            schemaGenerationId,
            predicate: { baseForm: "hold", resolution: "open" },
            attribution: [{ agent: "creator", basis: "shared", span: null }],
            fallback: "open",
            circumstances: [
              {
                slot: "quantity",
                value: { quantity: { ...quantity, value: { range: { low, high } } } },
                citation: { span: cite(rangeText) },
              },
              {
                slot: "time",
                value: {
                  time: {
                    ...anchoredTime,
                    anchor: {
                      target: assertionId(1),
                      relation: "after",
                      offset: { atMost: "PT48H" },
                    },
                  },
                },
                citation: { span: cite(quote) },
              },
            ],
          },
          {
            assertionId: assertionId(3),
            schemaGenerationId,
            text: fragment,
            predicate: null,
            roles: [
              { slot: "content", value: { literal: fragment }, citation: { span: cite(fragment) } },
            ],
            circumstances: [],
            fallback: { unstructured: { createdAt: civilMinute } },
          },
        ],
        total: 4,
        next: "next_assertions",
      },
      receipt: {
        schemaGenerationId,
        compose: {
          completed: {
            outcomes: {
              rows: [
                ...[1, 2, 3].map((ordinal) => ({ ordinal, outcome: "decoded" })),
                {
                  ordinal: 5,
                  outcome: {
                    rejected: {
                      reason: "malformed_time",
                      path: "facts[4].time.value",
                      detail: null,
                    },
                  },
                },
              ],
              total: 5,
              next: "next_compose",
            },
          },
        },
        admit: {
          completed: {
            diagnostics: {
              rows: [
                { ordinal: 5, kind: "quote_normalized", path: "facts[4].quote" },
                { ordinal: 5, kind: "quote_normalized", path: "facts[4].quote" },
              ],
              total: 2,
            },
            outcomes: {
              rows: [
                ...[1, 2, 3, 4].map((ordinal) => ({
                  ordinal,
                  disposition: { admitted: assertionId(ordinal) },
                })),
                { ordinal: 5, disposition: { dropped: { composeRejected: "malformed_time" } } },
              ],
              total: 5,
            },
          },
        },
      },
    });

    range.low = 1.25;
    replies = [[200, response]];
    await expect(client.memoryInspect(memoryId, { trace: true })).rejects.toMatchObject({
      name: "SyntaxError",
      message: "invalid HTTP response field: quantity.range.low",
    });
  });

  describe("compose refusal detail and opened roles in memory inspection", () => {
    const empty = { rows: [], total: 0 };
    const role = {
      kind: "role",
      relation: "object",
      slot: "subject",
      label: "named",
      words: "Ilse Varga",
      cause: "uncited",
    };
    const opened = {
      ordinal: 1,
      path: "facts[0].roles[0]",
      slot: "subject",
      label: "described",
      key: "description",
      words: "standby generator",
      cause: "no_identity",
    };
    const noneOpened = { rows: [], total: 0, returned: 0 };
    /** A traced inspection whose compose stage holds `outcomes` and, unless
     * `null`, `openedRows`. */
    const inspect = (outcomes: unknown[], openedRows: unknown) => ({
      memory_id: "42",
      text: "Ilse Varga objected",
      sections: { links: { items: [], total: 0, truncated: false } },
      pending: [],
      assertion_inspect: {
        assertions: empty,
        receipt: {
          schema_generation_id: "ab".repeat(32),
          detect: "not_run",
          compose: {
            completed: {
              used: empty,
              unused: empty,
              outcomes: { rows: outcomes, total: outcomes.length },
              ...(openedRows === null ? {} : { opened: openedRows }),
            },
          },
          admit: "not_run",
        },
      },
    });
    const refusal = (reason: string, detail: unknown) => ({
      ordinal: 2,
      outcome: { rejected: { reason, path: "facts[0].roles[0]", detail } },
    });
    const composeOf = async (body: unknown) => {
      replies = [[200, body]];
      const compose = (await client.memoryInspect("42", { trace: true })).assertionInspect?.receipt
        ?.compose;
      if (typeof compose !== "object" || compose === null || !("completed" in compose)) {
        throw new Error("expected a completed composition");
      }
      return compose.completed;
    };

    it("reads a designation refusal, a link refusal, a refusal without detail and an opened role", async () => {
      const link = { kind: "link", relation: null, cause: "no_prior_fact" };
      const completed = await composeOf(
        inspect(
          [
            refusal("invalid_reference", role),
            refusal("invalid_reference", link),
            refusal("quote_not_found", null),
          ],
          {
            rows: [opened, { ...opened, key: null, words: null, cause: "no_members" }],
            total: 3,
            returned: 2,
          },
        ),
      );
      expect(completed.outcomes.rows.map((row) => row.outcome)).toEqual([
        { rejected: { reason: "invalid_reference", path: "facts[0].roles[0]", detail: role } },
        { rejected: { reason: "invalid_reference", path: "facts[0].roles[0]", detail: link } },
        { rejected: { reason: "quote_not_found", path: "facts[0].roles[0]", detail: null } },
      ]);
      expect(completed.opened).toEqual({
        rows: [opened, { ...opened, key: null, words: null, cause: "no_members" }],
        total: 3,
        returned: 2,
      });
    });

    it.each([
      ["a detail on another reason", refusal("quote_not_found", role)],
      ["an invalid_reference without detail", refusal("invalid_reference", null)],
      ["untrimmed words", refusal("invalid_reference", { ...role, words: " Ilse Varga" })],
      [
        "words longer than 255 bytes",
        refusal("invalid_reference", { ...role, words: "x".repeat(256) }),
      ],
      ["an unknown cause", refusal("invalid_reference", { ...role, cause: "no_referent" })],
      ["an unknown detail kind", refusal("invalid_reference", { ...role, kind: "person" })],
      ["an extra detail field", refusal("invalid_reference", { ...role, extra: 1 })],
      [
        "a missing detail field",
        {
          ordinal: 2,
          outcome: { rejected: { reason: "quote_not_found", path: "facts[0].quote" } },
        },
      ],
    ])("refuses a compose refusal with %s", async (_label, row) => {
      replies = [[200, inspect([row], noneOpened)]];
      await expect(client.memoryInspect("42", { trace: true })).rejects.toMatchObject({
        name: "SyntaxError",
        message: "invalid HTTP compose refusal",
      });
    });

    it.each([
      ["a key with no words", { rows: [{ ...opened, words: null }], total: 1, returned: 1 }],
      ["a missing key", { rows: [{ ...opened, key: undefined }], total: 1, returned: 1 }],
      ["an unknown cause", { rows: [{ ...opened, cause: "uncited" }], total: 1, returned: 1 }],
      ["an inspect page shape", { rows: [opened], total: 1 }],
      ["missing opened roles", null],
    ])("refuses opened roles with %s", async (_label, openedRows) => {
      replies = [[200, inspect([], openedRows)]];
      await expect(client.memoryInspect("42", { trace: true })).rejects.toMatchObject({
        name: "SyntaxError",
      });
    });
  });

  describe("admission drop reasons in memory inspection", () => {
    const empty = { rows: [], total: 0 };
    /** A traced inspection whose admit stage dropped fact 1 for `reason`. */
    const dropped = (reason: unknown) => ({
      memory_id: "42",
      text: "Halvorsen Freight invoiced Halvorsen Freight",
      sections: { links: { items: [], total: 0, truncated: false } },
      pending: [],
      assertion_inspect: {
        assertions: empty,
        receipt: {
          schema_generation_id: "ab".repeat(32),
          detect: "not_run",
          compose: "not_run",
          admit: {
            completed: {
              outcomes: { rows: [{ ordinal: 1, disposition: { dropped: reason } }], total: 1 },
              downgrades: empty,
              diagnostics: empty,
            },
          },
        },
      },
    });

    it("reads a fact refused as a self relation as a dropped admission", async () => {
      replies = [[200, dropped("self_relation")]];
      const admit = (await client.memoryInspect("42", { trace: true })).assertionInspect?.receipt
        ?.admit;
      expect(admit).toMatchObject({
        completed: {
          outcomes: { rows: [{ ordinal: 1, disposition: { dropped: "self_relation" } }], total: 1 },
        },
      });
    });

    it.each([
      ["an unknown reason", "self_reference"],
      ["a reason in another case", "SelfRelation"],
      ["a non-text reason", 13],
    ])("refuses an admission dropped for %s", async (_label, reason) => {
      replies = [[200, dropped(reason)]];
      await expect(client.memoryInspect("42", { trace: true })).rejects.toMatchObject({
        name: "SyntaxError",
      });
    });
  });

  it("reads each filler's reference record and an asked modality in memory inspection", async () => {
    const memoryId = "42";
    const text = "Did she call Nate?";
    const filler = (slot: string, reference: unknown) => ({
      slot,
      value: { literal: "x" },
      citation: "inferred",
      schema_role: null,
      reference,
    });
    const references = [
      { span: { start: 4, end: 7 }, label: "described", resolution: { basis: "generic" } },
      { span: null, label: "speaker", resolution: { basis: "declared", agent: "creator" } },
      {
        span: { start: 13, end: 17 },
        label: "named",
        resolution: { basis: "identity", rule: "short_form" },
      },
      { span: { start: 13, end: 17 }, label: "named", resolution: { basis: "composer" } },
    ];
    replies = [
      [
        200,
        {
          memory_id: memoryId,
          text,
          sections: { links: { items: [], total: 0, truncated: false } },
          pending: [],
          assertion_inspect: {
            assertions: {
              rows: [
                {
                  assertion_id: { memory_id: memoryId, generation: "1", ordinal: 1 },
                  schema_generation_id: "ab".repeat(32),
                  text,
                  span: { start: 0, end: 18 },
                  kind: "event",
                  predicate: null,
                  roles: references.map((reference) => filler("subject", reference)),
                  circumstances: [filler("time", null)],
                  polarity: "positive",
                  modality: "asked",
                  recurrence: "single",
                  attribution: [],
                  links: [],
                  nested: false,
                  fallback: "open",
                },
              ],
              total: 1,
            },
          },
        },
      ],
    ];

    const inspection = await client.memoryInspect(memoryId);
    const [row] = inspection.assertionInspect?.assertions.rows ?? [];
    expect(row?.modality).toBe("asked");
    expect(row?.roles.map((role) => role.reference)).toEqual(references);
    expect(row?.circumstances[0]?.reference).toBeNull();
  });

  it.each([
    ["idle", false, 0n, 0n, 0n],
    ["complete", true, 0xffff_ffff_ffff_ffffn, 0xffff_ffff_ffff_fffdn, 2n],
  ] as const)(
    "maps %s HTTP schema progress and keeps exact decimal counters",
    async (state, scanComplete, examined, replaced, skipped) => {
      const schemaGenerationId = Uint8Array.from({ length: 32 }, (_, i) => 255 - i);
      replies = [
        [
          200,
          {
            accepted_write_lsn: "7",
            settled_through_lsn: "7",
            settled: true,
            quiescent: true,
            embedding_pending: 0,
            extraction_pending: 0,
            entity_resolution_pending: 0,
            statement_indexing_pending: 0,
            lexical_publication_pending: 0,
            statement_vectors_queued: 0,
            statement_vectors_in_flight: 0,
            links_pending: 0,
            auto_edges_pending: 0,
            temporal_edges_pending: 0,
            consolidation_pending: 0,
            failed_writes: 0,
            open_references: 0,
            ambiguous_references: 0,
            unkeyed_references: 0,
            refused_facts: 0,
            processing_lag: 0,
            processing_lag_budget: 1024,
            first_failure: null,
            latest_failure: null,
            schema_rederivation: {
              schema_generation_id: Buffer.from(schemaGenerationId).toString("hex"),
              state,
              scan_complete: scanComplete,
              examined: examined.toString(),
              replaced: replaced.toString(),
              skipped: skipped.toString(),
              pending: "0",
              failed: "0",
            },
          },
        ],
      ];

      const status = await client.spaceStatus("observatory");
      expect(seen[0]).toMatchObject({ method: "GET", path: "/v1/spaces/observatory/status" });
      expect(status).toMatchObject({ settled: true, acceptedWriteLsn: 7n, settledThroughLsn: 7n });
      expect(status.schemaRederivation).toEqual({
        schemaGenerationId,
        state,
        scanComplete,
        examined,
        replaced,
        skipped,
        pending: 0n,
        failed: 0n,
      });
    },
  );

  it("returns each structured schema issue and its location for an invalid overlay", async () => {
    const document = [
      "namespace observatory",
      "define predicate calibrated {",
      "    kind: Event",
      "    subject: Entity<Instrument>",
      "    object: Value<text>",
      "    roles: [subject: required Entity<Instrument>, object: optional text]",
      "}",
    ].join("\n");
    const issues = [
      {
        code: "InvalidRoleShape",
        message: "projection role object must be required",
        line: 6,
        column: 51,
        length: 6,
        severity: "error",
      },
      {
        code: "UnknownSchemaReference",
        message: "undeclared entity type Instrument",
        line: 4,
        column: 21,
        length: 10,
        severity: "error",
      },
    ];
    replies = [[200, { namespace: "observatory", would_be_version: 0, validation_errors: issues }]];

    const out = await client.validateSchema({ schemaDocument: document, scope: "space" });
    expect(seen[0]).toMatchObject({ method: "POST", path: "/v1/schema/validate" });
    expect(seen[0]!.body).toEqual({ schema_document: document, scope: "space" });
    expect(out).toMatchObject({
      namespace: "observatory",
      wouldBeVersion: 0,
      validationErrors: issues,
    });
  });
});

describe("space state", () => {
  function spaceStateReply(memories: unknown) {
    const unindexed = { exactness: "unindexed" };
    return {
      counts: {
        state: "exact",
        value: {
          memories,
          entities: unindexed,
          relations: unindexed,
          sessions: unindexed,
          statements: { exactness: "exact", value: 2 },
          forgotten: { exactness: "exact", value: 0 },
        },
      },
      by_kind: {
        state: "exact",
        value: { episodic: memories, semantic: unindexed, consolidated: unindexed },
      },
      stored_bytes: { state: "unknown", reason: "unavailable" },
      stats_epoch: 1,
      extraction: "disabled",
    };
  }

  it("reads exact and unindexed counts", async () => {
    const body = spaceStateReply({ exactness: "exact", value: Number.MAX_SAFE_INTEGER });
    replies = [[200, body, { "brain-server-request-id": "0000000000000000000000000000002a" }]];

    const state = await client.spaceState("test-space");
    expect(state.counts).toEqual(body.counts);
    expect(state.byKind).toEqual(body.by_kind);
    expect(state.storedBytes).toEqual(body.stored_bytes);
    expect(state.extraction).toBe("disabled");
    expect(state.serverRequestId).toBe(42n);
  });

  it.each([
    { label: "a plain number", count: 12 },
    { label: "a plain string", count: "12" },
    { label: "a missing exactness", count: { value: 12 } },
    { label: "an unknown exactness", count: { exactness: "approximate", value: 12 } },
    { label: "a state-tagged count", count: { state: "exact", value: 12 } },
    { label: "an exact count without a value", count: { exactness: "exact" } },
    { label: "a string exact value", count: { exactness: "exact", value: "12" } },
    { label: "a fractional exact value", count: { exactness: "exact", value: 1.5 } },
    { label: "a negative exact value", count: { exactness: "exact", value: -1 } },
  ])("rejects $label as a memory count", async ({ count }) => {
    const body = spaceStateReply({ exactness: "exact", value: 12 });
    body.counts.value.memories = count;
    replies = [[200, body]];

    const result = client.spaceState("test-space");
    await expect(result).rejects.toBeInstanceOf(BrainHttpError);
    await expect(result).rejects.toMatchObject({
      code: "protocol",
      message: expect.stringContaining("counts.value.memories"),
    });
  });

  it.each([
    ["counts.value.memories.value", '"memories":{"exactness":"exact","value":12}'],
    ["byKind.value.episodic.value", '"episodic":{"exactness":"exact","value":12}'],
  ])("rejects 2^53+1 at %s", async (field, count) => {
    const body = JSON.stringify(spaceStateReply({ exactness: "exact", value: 12 }));
    replies = [[200, body.replace(count, count.replace("12", "9007199254740993"))]];

    await expect(client.spaceState("test-space")).rejects.toMatchObject({
      code: "protocol",
      message: expect.stringContaining(field),
    });
  });
});

describe("subscription lifecycle", () => {
  it("reads skipped events with their obligations", async () => {
    const event = {
      position: "1",
      write_lsn: "2",
      member: 0,
      attempt: "1",
      state: { state: "skipped", obligation: { stage: 2, item: "statement-index", token: "9" } },
    };
    replies = [
      [
        200,
        `id: cursor-1\nevent: lifecycle\ndata: ${JSON.stringify(event)}\n\n`,
        { "content-type": "text/event-stream" },
      ],
    ];

    const subscription = await client.subscribe();
    const items = [];
    for await (const item of subscription) {
      items.push(item);
    }
    expect(items).toEqual([
      {
        kind: "lifecycle",
        event: {
          cursor: "cursor-1",
          position: 1n,
          writeLsn: 2n,
          member: 0,
          attempt: 1n,
          state: { state: "skipped", obligation: { stage: 2, item: "statement-index", token: 9n } },
        },
      },
    ]);
  });
});

it("decodes named superseded, restored and forgotten frames", async () => {
  const memoryId = "340282366920938463463374607431768211455";
  const headers = { "content-type": "text/event-stream" };
  const frame = (name: string, payload: Record<string, string>, cursor?: string) => {
    const id = cursor === undefined ? "" : `id: ${cursor}\n`;
    return `event: ${name}\n${id}data: ${JSON.stringify(payload)}\n\n`;
  };
  const memory = { memory_id: memoryId };
  const restored = frame("restored", memory, "cursor-2");
  const frames = [
    frame("superseded", { ...memory, superseded_by: "42" }, "cursor-1"),
    restored,
    frame("forgotten", { ...memory, mode: "soft" }, "cursor-3"),
  ];
  replies = [[200, frames.join(""), headers]];

  const subscription = await client.subscribe();
  const items = [];
  for await (const item of subscription) {
    items.push(item);
  }
  expect(items).toEqual([
    { kind: "superseded", event: { cursor: "cursor-1", memoryId, supersededBy: "42" } },
    { kind: "restored", event: { cursor: "cursor-2", memoryId } },
    { kind: "forgotten", event: { cursor: "cursor-3", memoryId, mode: "soft" } },
  ]);
  expect(subscription.lastEventId).toBe("cursor-3");

  for (const [mode, cursor, field] of [
    ["purge", "cursor-3", "mode"],
    ["hard", undefined, "cursor"],
  ] as const) {
    const invalid = frame("forgotten", { ...memory, mode }, cursor);
    replies = [[200, restored + invalid, headers]];
    const feed = await client.subscribe();
    const iterator = feed[Symbol.asyncIterator]();
    await expect(iterator.next()).resolves.toMatchObject({
      value: { kind: "restored", event: { cursor: "cursor-2", memoryId } },
    });
    await expect(iterator.next()).rejects.toMatchObject({
      code: "protocol",
      message: expect.stringContaining(`forgotten.${field}`),
    });
    expect(feed.lastEventId).toBe("cursor-2");
  }
});

it("decodes a live-feed loss frame and keeps the feed open", async () => {
  const headers = { "content-type": "text/event-stream" };
  const restored = `event: restored\nid: cursor-43\ndata: {"memory_id":"42"}\n\n`;
  const notice = `event: live_lagged\nid: cursor-42\ndata: {"missed":"7"}\n\n`;
  replies = [[200, notice + restored, headers]];

  const subscription = await client.subscribe();
  const items = [];
  for await (const item of subscription) {
    items.push(item);
  }
  expect(items).toEqual([
    { kind: "live_lagged", event: { cursor: "cursor-42", missed: 7n } },
    { kind: "restored", event: { cursor: "cursor-43", memoryId: "42" } },
  ]);
  expect(subscription.lastEventId).toBe("cursor-43");

  for (const [invalid, field] of [
    [`event: live_lagged\ndata: {"missed":"7"}\n\n`, "cursor"],
    [`event: live_lagged\nid: cursor-44\ndata: {"missed":7}\n\n`, "missed"],
  ] as const) {
    replies = [[200, restored + invalid, headers]];
    const feed = await client.subscribe();
    const iterator = feed[Symbol.asyncIterator]();
    await expect(iterator.next()).resolves.toMatchObject({
      value: { kind: "restored", event: { cursor: "cursor-43", memoryId: "42" } },
    });
    await expect(iterator.next()).rejects.toMatchObject({
      code: "protocol",
      message: expect.stringContaining(field),
    });
    expect(feed.lastEventId).toBe("cursor-43");
  }
});

// --- idempotency of the new routes -----------------------------------------

describe("idempotency of the new routes", () => {
  const retried: Array<[string, () => Promise<unknown>, unknown?]> = [
    ["listEntities", () => client.listEntities()],
    ["getEntity", () => client.getEntity("e1")],
    ["listRelations", () => client.listRelations("e1")],
    ["graphFetch", () => client.graphFetch()],
    ["memoryInspect", () => client.memoryInspect("m1"), INSPECT_BODY],
    [
      "memoryList",
      () => client.memoryList(),
      { data: [], meta: { total: { exactness: "exact", value: 0 } } },
    ],
    ["getRelation", () => client.getRelation("r1")],
    ["getSchema", () => client.getSchema()],
    ["listStatements", () => client.listStatements()],
    ["getStatement", () => client.getStatement("s1")],
    // A dry run: it validates and stores nothing, so replaying it is free.
    ["validateSchema", () => client.validateSchema({ schemaDocument: "x" })],
  ];

  for (const [name, call, body = {}] of retried) {
    it(`${name} retries a 503`, async () => {
      replies = [
        [
          503,
          {
            type: "https://errors.arc-labs.ai/engine/unavailable",
            code: "engine.unavailable",
            detail: "shard restarting",
          },
        ],
        [200, body],
      ];
      await call().catch(() => {
        /* the request is expected to fail; the assertion is on what was sent */
      });
      expect(seen, `${name} is idempotent and must be retried`).toHaveLength(2);
    });
  }

  // A PURE READ IS RETRYABLE, whatever its method. `traverse` moved out of
  // the list below: it is a POST only because its filters need a body, and it
  // changes nothing — the same reasoning that always applied to
  // `validateSchema`, which is a dry run.
  const notRetried: Array<[string, () => Promise<unknown>]> = [
    ["createEntity", () => client.createEntity({ entityTypeId: 1, canonicalName: "Ada" })],
    ["resolveEntity", () => client.resolveEntity({ candidateName: "Ada", allowCreate: true })],
    ["uploadSchema", () => client.uploadSchema({ schemaDocument: "x" })],
    // Destructive: a replay could drop against a schema the first attempt
    // already replaced.
    ["replaceSchema", () => client.replaceSchema({ schemaDocument: "x", forceDropExisting: true })],
  ];

  for (const [name, call] of notRetried) {
    it(`${name} never retries a 503`, async () => {
      replies = [
        [
          503,
          {
            type: "https://errors.arc-labs.ai/engine/unavailable",
            code: "engine.unavailable",
            detail: "shard restarting",
          },
        ],
        [200, {}],
      ];
      await expect(call()).rejects.toBeInstanceOf(BrainHttpError);
      expect(seen, `${name} is not idempotent and must run exactly once`).toHaveLength(1);
    });
  }
});

// --- error mapping ---------------------------------------------------------

describe("error mapping", () => {
  it("turns an error body into a structured error", async () => {
    replies = [
      [
        404,
        {
          type: "https://errors.arc-labs.ai/resource/not-found",
          code: "resource.not_found",
          detail: "no such memory",
        },
      ],
    ];
    const err = await client.forget({ memoryId: "999" }).catch((e) => e);
    expect(err).toBeInstanceOf(BrainHttpError);
    expect(err.status).toBe(404);
    expect(err.code).toBe("resource.not_found");
    expect(err.message).toBe("no such memory");
  });

  it("survives a non-JSON error body", async () => {
    // An edge behind a proxy can return HTML; the client must not die parsing it.
    replies = [[502, "<html>Bad Gateway</html>"]];
    const err = await client.whoami().catch((e) => e);
    expect(err).toBeInstanceOf(BrainHttpError);
    expect(err.status).toBe(502);
  });

  it("reports a transport failure as a BrainHttpError, not a raw fetch error", async () => {
    // A caller catching BrainHttpError must not also have to catch TypeError.
    const dead = new BrainHttpClient({
      apiKey: API_KEY,
      baseUrl: "http://127.0.0.1:1",
      retry: { maxAttempts: 1, baseDelayMs: 0, maxDelayMs: 0 },
    });
    const err = await dead.whoami().catch((e) => e);
    expect(err).toBeInstanceOf(BrainHttpError);
    expect(err.status).toBe(0);
    expect(err.code).toBe("transport");
  });

  it("maps a stalled response body to a timed-out BrainHttpError", async () => {
    const stalled = http.createServer((_req, res) => {
      res.writeHead(200, { "content-type": "application/json" });
      res.write('{"memory_id":');
    });
    const sockets = new Set<import("node:net").Socket>();
    stalled.on("connection", (socket) => {
      sockets.add(socket);
      socket.on("close", () => sockets.delete(socket));
    });
    await new Promise<void>((resolve) => stalled.listen(0, "127.0.0.1", resolve));
    const { port } = stalled.address() as import("node:net").AddressInfo;
    const stalledClient = new BrainHttpClient({
      apiKey: API_KEY,
      baseUrl: `http://127.0.0.1:${port}`,
      timeoutMs: 150,
      retry: { maxAttempts: 1, baseDelayMs: 0, maxDelayMs: 0 },
    });

    try {
      // The request deadline covers the body, so headers followed by silence
      // cannot pin a caller forever.
      const err = await stalledClient.whoami().catch((e) => e);
      expect(err).toBeInstanceOf(BrainHttpError);
      expect(err.status).toBe(0);
      expect(err.code).toBe("transport");
    } finally {
      for (const socket of sockets) socket.destroy();
      await new Promise<void>((resolve) => stalled.close(() => resolve()));
    }
  }, 5000);
});

// --- retry -----------------------------------------------------------------

describe("retry", () => {
  it("jittered delays spread clients without crossing their bounds", () => {
    const samples = Array.from({ length: 200 }, () => jitteredDelayMs(100, 0));
    // A deterministic backoff synchronises every client that one 503 knocked
    // down, making them retry in the same burst.
    expect(new Set(samples).size).toBeGreaterThan(1);
    expect(samples.every((sample) => sample >= 0 && sample <= 100)).toBe(true);
    expect(jitteredDelayMs(500, 500)).toBe(500);
    expect(
      Array.from({ length: 200 }, () => jitteredDelayMs(100, 40)).every(
        (sample) => sample >= 40 && sample <= 100,
      ),
    ).toBe(true);
  });

  it("retries a 503 on an idempotent verb and succeeds", async () => {
    replies = [
      [
        503,
        {
          type: "https://errors.arc-labs.ai/engine/unavailable",
          code: "engine.unavailable",
          detail: "shard restarting",
        },
      ],
      [200, WHOAMI],
    ];
    await client.whoami();
    expect(seen, "a 503 on an idempotent GET must be retried").toHaveLength(2);
  });

  it("never retries a state-creating verb", async () => {
    // This used to use `recall` on the reasoning that a POST "risks applying
    // it twice" — but recall applies nothing. The line is not the method, it
    // is whether the call CREATES something: `link` mints an edge and has no
    // request id to collapse a repeat, so it runs exactly once.
    replies = [
      [
        503,
        {
          type: "https://errors.arc-labs.ai/engine/unavailable",
          code: "engine.unavailable",
          detail: "shard restarting",
        },
      ],
      [200, {}],
    ];
    await expect(client.link({ source: "1", target: "2", kind: "caused" })).rejects.toBeInstanceOf(
      BrainHttpError,
    );
    expect(seen, "a state-creating verb must run exactly once").toHaveLength(1);
  });

  it("retries a pure read even though it is a POST", async () => {
    replies = [
      [
        503,
        {
          type: "https://errors.arc-labs.ai/engine/unavailable",
          code: "engine.unavailable",
          detail: "shard restarting",
        },
      ],
      [
        200,
        {
          answer_kind: "none",
          memories: [],
          sets: [],
          checked_answer: null,
          paths: [],
          settled_through_lsn: "0",
          accepted_write_lsn: "0",
        },
      ],
    ];
    await client.recall({ query: "anything" });
    expect(seen, "recall changes nothing, so a 503 is worth asking again").toHaveLength(2);
  });

  it("gives up after maxAttempts", async () => {
    replies = Array.from(
      { length: 5 },
      () =>
        [
          503,
          {
            type: "https://errors.arc-labs.ai/engine/unavailable",
            code: "engine.unavailable",
            detail: "no",
          },
        ] as [number, unknown],
    );
    const err = await client.whoami().catch((e) => e);
    expect(err.status).toBe(503);
    expect(seen, "maxAttempts=3 means three requests, not three retries").toHaveLength(3);
  });

  it("does not retry a 4xx", async () => {
    // Retrying a client error just multiplies it — the request will not become
    // valid on a second attempt.
    replies = [
      [
        401,
        {
          type: "https://errors.arc-labs.ai/auth/invalid-key",
          code: "auth.invalid_key",
          detail: "bad key",
        },
      ],
    ];
    const err = await client.whoami().catch((e) => e);
    expect(err.status).toBe(401);
    expect(seen).toHaveLength(1);
  });
});

// --- cloud-gateway compatibility ------------------------------------------

describe("cloud gateway wire shapes", () => {
  it("reads an RFC 9457 problem document, keeping the field errors", async () => {
    replies.push([
      422,
      {
        type: "https://errors.arc-labs.ai/validation/failed",
        title: "Request validation failed",
        status: 422,
        code: "validation.failed",
        detail: "one or more fields are invalid",
        errors: [{ field: "max_results", code: "range", message: "must be 1..=1000" }],
      },
    ]);
    const err = (await client
      .recall({ query: "x", maxResults: 0 })
      .catch((e) => e)) as BrainHttpError;
    expect(err).toBeInstanceOf(BrainHttpError);
    expect(err.status).toBe(422);
    expect(err.code).toBe("validation.failed");
    expect(err.message).toBe("max_results: must be 1..=1000");
    expect(err.fieldErrors).toEqual([
      { field: "max_results", code: "range", message: "must be 1..=1000" },
    ]);
  });

  it("reads brain-edge's problem detail", async () => {
    replies.push([
      400,
      { type: "https://errors.arc-labs.ai/request/invalid", code: "request.invalid", detail: "no" },
    ]);
    const err = (await client.recall({ query: "x" }).catch((e) => e)) as BrainHttpError;
    expect([err.code, err.message]).toEqual(["request.invalid", "no"]);
    expect(err.fieldErrors).toEqual([]);
  });

  it("does not retry a quota verdict without Retry-After", async () => {
    replies.push([429, { type: "https://brain.test/problems/quota.exceeded", detail: "quota" }]);
    const err = (await client.recall({ query: "x" }).catch((e) => e)) as BrainHttpError;
    expect(err.status).toBe(429);
    expect(seen).toHaveLength(1);
  });

  it("keeps edge field errors and engine code", async () => {
    replies.push([
      400,
      {
        type: "https://errors.arc-labs.ai/request/invalid",
        code: "request.invalid",
        engine_code: "invalid_argument",
        detail: "text is invalid",
        errors: [{ field: "text", code: "invalid_argument", message: "text is invalid" }],
      },
    ]);
    const err = (await client.recall({ query: "x" }).catch((e) => e)) as BrainHttpError;
    expect(err.fieldErrors[0]?.field).toBe("text");
    expect(err.engineCode).toBe("invalid_argument");
    expect(err.message).toBe("text: text is invalid");
  });

  /*
   * `permissions` is an object of named flags, full stop. The gateway used to
   * send its internal `u32` bitset here and this client carried a converter
   * for it; the gateway sends flags now, so the converter was translating a
   * shape no server emits and it is gone. A server old enough to send a
   * number is simply not supported.
   */
  it("reads whoami's named permission flags", async () => {
    replies.push([200, WHOAMI]);
    const me = await client.whoami();
    expect(me.permissions.canEncode).toBe(true);
    expect(me.namespace).toBe("ns");
    expect([me.spaceId, me.space]).toEqual(["s", "notes"]);
    expect(me).not.toHaveProperty("brainSpaceId");
  });

  it("sends one Idempotency-Key per encode, reused across its retries", async () => {
    replies.push([
      503,
      {
        type: "https://errors.arc-labs.ai/engine/unavailable",
        code: "engine.unavailable",
        detail: "x",
      },
    ]);
    replies.push([200, encodeReply("1", false)]);
    await client.encode({ text: "a" });
    replies.push([200, encodeReply("2", false)]);
    await client.encode({ text: "b" });
    const keys = seen.map((s) => s.idempotencyKey);
    expect(keys[0]).toBeTruthy();
    expect(keys[1]).toBe(keys[0]);
    expect(keys[2]).toBeTruthy();
    expect(keys[2]).not.toBe(keys[0]);
  });

  it.each([{ "retry-after": "0" }, undefined])(
    "retries rate_limited on a read (%j)",
    async (headers) => {
      replies.push([429, { code: "rate_limited", title: "Too many requests" }, headers ?? {}]);
      replies.push([200, WHOAMI]);
      await client.whoami();
      expect(seen).toHaveLength(2);
    },
  );
});

// --- encode_vector dedup ---------------------------------------------------

describe("encodeVector dedup", () => {
  /** The same vector write twice over, with `deduplicate` left unset. */
  const vectorInput = () => ({
    text: "the kettle whistled",
    vector: [0.5, 0.5],
    modelFingerprint: "0".repeat(32),
  });

  it("converges on a repeat by default", async () => {
    deduped = new Map();

    const first = await client.encodeVector(vectorInput());
    const second = await client.encodeVector(vectorInput());

    expect(seen).toHaveLength(2);
    expect(
      (seen[0]!.body as { deduplicate?: boolean }).deduplicate,
      "the default must ask the edge to dedupe — an absent field is the edge's own no-dedup default, and a repeat then stores twice",
    ).toBe(true);
    expect(second.memoryId, "a repeat must collapse onto the first memory").toBe(first.memoryId);
    expect(first.wasDeduplicated, "the first write is a real write").toBe(false);
    expect(second.wasDeduplicated, "the repeat writes nothing new").toBe(true);
  });

  it("stores two when duplicates are asked for", async () => {
    deduped = new Map();
    const input = { ...vectorInput(), deduplicate: false };

    const first = await client.encodeVector(input);
    const second = await client.encodeVector(input);

    expect(
      (seen[0]!.body as { deduplicate?: boolean }).deduplicate,
      "an explicit opt-out must reach the edge as false",
    ).toBe(false);
    expect(second.memoryId, "the opt-out must store a distinct memory per call").not.toBe(
      first.memoryId,
    );
    expect(second.wasDeduplicated).toBe(false);
  });

  it("stores one memory across a retry", async () => {
    // The write lands and its reply is lost: the edge records the memory, then
    // answers 503, which sends the client back around. The retry must name the
    // memory already stored rather than add a second one.
    deduped = new Map();
    replies.push([503, { code: "engine.unavailable", title: "upstream is away" }]);

    const out = await client.encodeVector(vectorInput());

    expect(seen, "one lost reply, one retry").toHaveLength(2);
    for (const s of seen) {
      expect(
        (s.body as { deduplicate?: boolean }).deduplicate,
        "every attempt must carry the flag, or the retry adds a memory",
      ).toBe(true);
    }
    expect(out.memoryId, "the retry names the memory the lost attempt stored").toBe("mem-1");
    expect(
      out.wasDeduplicated,
      "a retry must converge on the first attempt's write, not add a second",
    ).toBe(true);
  });
});

describe("edge kinds", () => {
  const MEMORY_EDGE_KINDS = [
    "caused",
    "followed_by",
    "derived_from",
    "similar_to",
    "contradicts",
    "supports",
    "references",
    "part_of",
    "supersedes",
    "continued_by",
  ] as const;
  /** Edge kind values no client accepts: an unlisted name, the edge's own
   * `unknown`, other spellings of a listed name, and non-text values. */
  const REFUSED_EDGE_KINDS: Array<[string, unknown]> = [
    ["the edge's unknown", "unknown"],
    ["an unlisted name", "refines"],
    ["a capitalised name", "Caused"],
    ["an upper-case name", "FOLLOWED_BY"],
    ["a camel-case name", "followedBy"],
    ["a number", 3],
    ["null", null],
    ["a list", ["caused"]],
  ];

  /** A recall answer whose one hit links to memory 7 by each of `kinds`. */
  const recallWithEdges = (kinds: unknown[]) => ({
    sets: [],
    paths: [],
    checked_answer: null,
    settled_through_lsn: "0",
    accepted_write_lsn: "0",
    shape: "list",
    evidence_complete: true,
    shape_disposition: "honoured",
    relevance: "matched",
    memories: [
      {
        exchange: [],
        claims: [],
        memory_id: "42",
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
        edges: kinds.map((kind) => ({ target: "7", kind, weight: 1 })),
        contributing_retrievers: ["semantic"],
        salience_initial: 0.5,
        lsn: "3",
        flags: 0,
        consolidated_at_unix_nanos: null,
        edges_out_count: kinds.length,
        edges_in_count: 0,
      },
    ],
  });

  /** A change feed carrying one edge event of `kind`, with `fields` replaced. */
  const feedWithEdgeEvent = (
    kind: unknown,
    fields: Record<string, unknown> = {},
  ): [number, string, Record<string, string>] => {
    const payload = {
      event_type: "edge",
      memory_id: "1",
      session_id: "0",
      text: "",
      kind: "episodic",
      salience: 0,
      timestamp_unix_nanos: 1,
      lsn: "2",
      edge: {
        from_kind: "memory",
        from_id: "1",
        to_kind: "entity",
        to_id: "00000000-0000-0000-0000-000000000002",
        kind,
        relation_type_id: null,
        weight: 1,
        relation_id: null,
        superseded_relation_id: null,
        origin: "explicit",
        ...fields,
      },
    };
    return [
      200,
      `event: message\ndata: ${JSON.stringify(payload)}\n\n`,
      { "content-type": "text/event-stream" },
    ];
  };

  it("reads every memory edge kind on a recalled hit by its name", async () => {
    replies = [[200, recallWithEdges([...MEMORY_EDGE_KINDS])]];
    const out = await client.recall({ query: "kettle" });
    expect(out.memories[0]?.edges?.map((link) => link.kind)).toEqual([...MEMORY_EDGE_KINDS]);
  });

  it.each(REFUSED_EDGE_KINDS)(
    "refuses a recalled hit whose edge kind is %s",
    async (_label, kind) => {
      replies = [[200, recallWithEdges(["caused", kind])]];
      await expect(client.recall({ query: "kettle" })).rejects.toThrow(
        new TypeError("Invalid enumerated response value"),
      );
    },
  );

  it("reads every edge event kind on the change feed by its name", async () => {
    for (const kind of [...MEMORY_EDGE_KINDS, "mentions", "relation"]) {
      replies = [feedWithEdgeEvent(kind)];
      const items = [];
      for await (const item of await client.subscribe()) items.push(item);
      expect(items).toMatchObject([{ kind: "event", event: { edge: { kind } } }]);
    }
  });

  it.each([
    ...REFUSED_EDGE_KINDS,
    ["a capitalised mention", "Mentions"],
    ["an upper-case relation", "RELATION"],
  ])("refuses an edge event whose kind is %s", async (_label, kind) => {
    replies = [feedWithEdgeEvent(kind)];
    const iterator = (await client.subscribe())[Symbol.asyncIterator]();
    await expect(iterator.next()).rejects.toThrow(
      new TypeError("Invalid enumerated response value"),
    );
  });

  const ENTITY_ID = "00000000-0000-0000-0000-000000000002";

  it("reads every edge end kind on the change feed by its name", async () => {
    for (const fromKind of ["memory", "entity"]) {
      for (const toKind of ["memory", "entity"]) {
        replies = [
          feedWithEdgeEvent("supports", {
            from_kind: fromKind,
            from_id: fromKind === "memory" ? "1" : ENTITY_ID,
            to_kind: toKind,
            to_id: toKind === "memory" ? "1" : ENTITY_ID,
          }),
        ];
        const items = [];
        for await (const item of await client.subscribe()) items.push(item);
        expect(items).toMatchObject([{ kind: "event", event: { edge: { fromKind, toKind } } }]);
      }
    }
  });

  it("reads every edge origin on the change feed by its name", async () => {
    for (const origin of ["explicit", "auto_derived"]) {
      replies = [feedWithEdgeEvent("supports", { origin })];
      const items = [];
      for await (const item of await client.subscribe()) items.push(item);
      expect(items).toMatchObject([{ kind: "event", event: { edge: { origin } } }]);
    }
  });

  /** End-kind and origin values no client accepts: the retired `unknown`, an
   * unlisted name, and non-text values. */
  const REFUSED_EDGE_NAMES: [string, unknown][] = [
    ["the retired unknown", "unknown"],
    ["an unlisted name", "statement"],
    ["a number", 0],
    ["null", null],
    ["a list", ["memory"]],
  ];

  it.each(
    [
      ...REFUSED_EDGE_NAMES,
      ["a capitalised memory", "Memory"],
      ["an upper-case entity", "ENTITY"],
    ].flatMap(([label, value]) =>
      ["from_kind", "to_kind"].map((field): [string, string, unknown] => [
        field,
        label as string,
        value,
      ]),
    ),
  )("refuses an edge event whose %s is %s", async (field, _label, value) => {
    replies = [feedWithEdgeEvent("supports", { [field]: value })];
    const iterator = (await client.subscribe())[Symbol.asyncIterator]();
    await expect(iterator.next()).rejects.toThrow(
      new TypeError("Invalid enumerated response value"),
    );
  });

  it.each([
    ...REFUSED_EDGE_NAMES,
    ["a capitalised explicit", "Explicit"],
    ["a camel-case auto_derived", "autoDerived"],
    ["an upper-case auto_derived", "AUTO_DERIVED"],
  ])("refuses an edge event whose origin is %s", async (_label, origin) => {
    replies = [feedWithEdgeEvent("supports", { origin })];
    const iterator = (await client.subscribe())[Symbol.asyncIterator]();
    await expect(iterator.next()).rejects.toThrow(
      new TypeError("Invalid enumerated response value"),
    );
  });
});
