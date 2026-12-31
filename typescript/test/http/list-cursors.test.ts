/**
 * `GET /v1/sessions`, `/v1/spaces`, `/v1/entity-types` and `/v1/extractors`:
 * each sends `limit` and the hex `cursor`, and decodes a `{data, meta}` page
 * whose `meta.nextCursor` is absent on the last page.
 */

import { describe, expect, it } from "vitest";
import { BrainHttpClient, NO_HTTP_RETRY } from "../../src/http/index.js";

function mockEdge(...responses: Response[]) {
  const requests: Request[] = [];
  const client = new BrainHttpClient({
    apiKey: "brain_fixture",
    baseUrl: "http://127.0.0.1:1",
    space: "memory-notes",
    retry: NO_HTTP_RETRY,
    fetch: async (input, init) => {
      const request = new Request(input, init);
      requests.push(request);
      const response = responses.shift();
      if (response === undefined) throw new Error("unexpected request");
      return response;
    },
  });
  const urls = () => requests.map((request) => `${request.method} ${request.url}`);
  return { client, urls };
}

const decodeFailure = (operation: string) => ({
  status: 0,
  code: "transport",
  message: expect.stringContaining(`decode ${operation}:`),
});

describe("list cursors over HTTP", () => {
  it("pages sessions and names the space in meta", async () => {
    const session = {
      session_id: "18446744073709551615",
      created_at_unix_nanos: 1,
      last_active_unix_nanos: 2,
      title: "t",
      memory_count: 3,
    };
    const { client, urls } = mockEdge(
      Response.json({ data: [session], meta: { space_id: "notes", next_cursor: "00ff" } }),
      Response.json({ data: [], meta: { space_id: "notes" } }),
      Response.json({ data: [], meta: { next_cursor: "00" } }),
      Response.json({ sessions: [session], space_id: "notes" }),
    );

    const first = await client.listSessions({ limit: 1, cursor: "abcd" });
    expect(first.data).toEqual([
      {
        sessionId: 18446744073709551615n,
        createdAtUnixNanos: 1n,
        lastActiveUnixNanos: 2n,
        title: "t",
        memoryCount: 3,
      },
    ]);
    expect(first.meta).toEqual({ spaceId: "notes", nextCursor: "00ff" });
    const last = await client.listSessions({ cursor: "00ff" });
    expect(last.data).toEqual([]);
    expect(last.meta.nextCursor).toBeUndefined();
    await expect(client.listSessions()).rejects.toMatchObject(decodeFailure("sessions list"));
    await expect(client.listSessions()).rejects.toMatchObject(decodeFailure("sessions list"));
    expect(urls()).toEqual([
      "GET http://127.0.0.1:1/v1/sessions?limit=1&cursor=abcd",
      "GET http://127.0.0.1:1/v1/sessions?cursor=00ff",
      "GET http://127.0.0.1:1/v1/sessions",
      "GET http://127.0.0.1:1/v1/sessions",
    ]);
  });

  it("pages spaces and keeps cross-shard completeness in meta", async () => {
    const space = {
      space_id: "s",
      created_at_unix_nanos: 1,
      last_active_unix_nanos: 2,
      memory_count: 3,
      session_count: 4,
    };
    const { client, urls } = mockEdge(
      Response.json({ data: [space], meta: { next_cursor: "0a", cross_shard_complete: false } }),
      Response.json({ data: [], meta: { cross_shard_complete: true } }),
      Response.json({ data: [], meta: {} }),
      Response.json({ data: [], meta: { next_cursor: 7, cross_shard_complete: true } }),
    );

    const first = await client.listSpaces({ limit: 1000, cursor: "ff" });
    expect(first.data[0]).toEqual({
      spaceId: "s",
      createdAtUnixNanos: 1n,
      lastActiveUnixNanos: 2n,
      memoryCount: 3,
      sessionCount: 4,
    });
    expect(first.meta).toEqual({ nextCursor: "0a", crossShardComplete: false });
    const last = await client.listSpaces({ cursor: "0a" });
    expect(last.meta).toEqual({ crossShardComplete: true });
    await expect(client.listSpaces()).rejects.toMatchObject(decodeFailure("spaces list"));
    await expect(client.listSpaces()).rejects.toMatchObject(decodeFailure("spaces list"));
    expect(urls()).toEqual([
      "GET http://127.0.0.1:1/v1/spaces?limit=1000&cursor=ff",
      "GET http://127.0.0.1:1/v1/spaces?cursor=0a",
      "GET http://127.0.0.1:1/v1/spaces",
      "GET http://127.0.0.1:1/v1/spaces",
    ]);
  });

  it("filters spaces by comma-joined ids alongside limit and cursor", async () => {
    const page = { data: [], meta: { cross_shard_complete: true } };
    const { client, urls } = mockEdge(Response.json(page), Response.json(page));

    await client.listSpaces({ limit: 2, cursor: "ff", ids: ["a", "b"] });
    await client.listSpaces({ limit: 2, ids: [] });
    expect(urls()).toEqual([
      "GET http://127.0.0.1:1/v1/spaces?limit=2&cursor=ff&ids=a%2Cb",
      "GET http://127.0.0.1:1/v1/spaces?limit=2",
    ]);
  });

  it("pages entity types", async () => {
    const type = {
      entity_type_id: 1,
      type_qname: "org:Person",
      declared: true,
      created_at_unix_nanos: 5,
    };
    const { client, urls } = mockEdge(
      Response.json({ data: [type], meta: { next_cursor: "6f" } }),
      Response.json({ data: [], meta: {} }),
      Response.json({ items: [type], total: 1 }),
    );

    const first = await client.listEntityTypes({ limit: 7, cursor: "6f7267" });
    expect(first.data).toEqual([
      { entityTypeId: 1, typeQname: "org:Person", declared: true, createdAtUnixNanos: 5n },
    ]);
    expect(first.meta).toEqual({ nextCursor: "6f" });
    expect((await client.listEntityTypes({ cursor: "6f" })).meta.nextCursor).toBeUndefined();
    await expect(client.listEntityTypes()).rejects.toMatchObject(
      decodeFailure("entity types list"),
    );
    expect(urls()).toEqual([
      "GET http://127.0.0.1:1/v1/entity-types?limit=7&cursor=6f7267",
      "GET http://127.0.0.1:1/v1/entity-types?cursor=6f",
      "GET http://127.0.0.1:1/v1/entity-types",
    ]);
  });

  it("pages extractors and decodes their kind", async () => {
    const extractor = {
      extractor_id: 7,
      namespace: "org",
      name: "org.default",
      kind: "llm",
      schema_version: 1,
      created_at_unix_nanos: 5,
    };
    const { client, urls } = mockEdge(
      Response.json({ data: [extractor], meta: { next_cursor: "01" } }),
      Response.json({ data: [], meta: {} }),
      Response.json({ data: [], meta: { next_cursor: ["01"] } }),
    );

    const first = await client.listExtractors({ limit: 1, cursor: "00" });
    expect(first.data).toEqual([
      {
        extractorId: 7,
        namespace: "org",
        name: "org.default",
        kind: "llm",
        schemaVersion: 1,
        createdAtUnixNanos: 5n,
      },
    ]);
    expect(first.meta).toEqual({ nextCursor: "01" });
    expect((await client.listExtractors({ cursor: "01" })).meta.nextCursor).toBeUndefined();
    await expect(client.listExtractors()).rejects.toMatchObject(decodeFailure("extractors list"));
    expect(urls()).toEqual([
      "GET http://127.0.0.1:1/v1/extractors?limit=1&cursor=00",
      "GET http://127.0.0.1:1/v1/extractors?cursor=01",
      "GET http://127.0.0.1:1/v1/extractors",
    ]);
  });
});
