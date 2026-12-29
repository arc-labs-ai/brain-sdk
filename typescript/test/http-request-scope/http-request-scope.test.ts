/**
 * What the HTTP client puts on the wire for a request's scope and its entity
 * type filter, and how it reads a recall hit's scores (offline, injected
 * `fetch`).
 */

import { describe, expect, it } from "vitest";

import {
  BrainHttpClient,
  BrainHttpError,
  isSpaceForbidden,
  isSpaceInvalid,
  isSpaceLimitReached,
  isSpaceNotApplicable,
  isSpaceNotFound,
  isSpaceRequired,
  type LlmProviderDefaults,
} from "../../src/http/index.js";
import {
  isHttpSpaceForbidden,
  isHttpSpaceInvalid,
  isHttpSpaceLimitReached,
  isHttpSpaceNotApplicable,
  isHttpSpaceRequired,
} from "../../src/index.js";

interface Sent {
  url: string;
  method: string | undefined;
  headers: Record<string, string>;
  body: unknown;
}

/** A client whose `fetch` records each request and answers with `reply`. */
function recording(
  reply: unknown,
  opts: { space?: string; subject?: string } = {},
  status = 200,
): { client: BrainHttpClient; sent: Sent[] } {
  const sent: Sent[] = [];
  const fetchImpl = (async (url: string, init: RequestInit) => {
    sent.push({
      url,
      method: init.method,
      headers: { ...(init.headers as Record<string, string>) },
      body: init.body === undefined ? undefined : JSON.parse(init.body as string),
    });
    return new Response(JSON.stringify(reply), {
      status,
      headers: { "content-type": "application/json" },
    });
  }) as unknown as typeof fetch;
  const client = new BrainHttpClient({
    apiKey: "brain_test",
    baseUrl: "http://127.0.0.1:1",
    fetch: fetchImpl,
    ...opts,
  });
  return { client, sent };
}

const EMPTY_RECALL = {
  shape: "passages",
  evidence_complete: true,
  memories: [],
  sets: [],
  paths: [],
  checked_answer: null,
  settled_through_lsn: "0",
  accepted_write_lsn: "0",
};

describe("entity type filter", () => {
  it("listEntities sends typeId as type_id", async () => {
    const { client, sent } = recording({ items: [], next_cursor: null });
    await client.listEntities({ typeId: 7, limit: 2 });
    expect(sent[0]!.url).toBe("http://127.0.0.1:1/v1/entities?type_id=7&limit=2");
    expect(sent[0]!.url).not.toContain("entity_type_id");
  });

  it("createEntity sends entityTypeId as entity_type_id", async () => {
    const { client, sent } = recording({ entity_id: "1", created: true });
    await client.createEntity({ entityTypeId: 7, canonicalName: "Ada" });
    expect(sent[0]!.body).toMatchObject({ entity_type_id: 7, canonical_name: "Ada" });
    expect(sent[0]!.body).not.toHaveProperty("type_id");
  });

  it("createEntity sends aliases as given and names no subject", async () => {
    const { client, sent } = recording({ entity_id: "1" });
    await client.createEntity({
      entityTypeId: 1,
      canonicalName: "Grace Hopper",
      aliases: ["Amazing Grace", "Grandma COBOL"],
    });
    expect(sent[0]!.body).toEqual({
      entity_type_id: 1,
      canonical_name: "Grace Hopper",
      aliases: ["Amazing Grace", "Grandma COBOL"],
    });
    expect(sent[0]!.headers).not.toHaveProperty("x-brain-subject");
  });
});

describe("recall scores", () => {
  it("decodes fusedScore and a present rerankScore", async () => {
    const { client } = recording({
      ...EMPTY_RECALL,
      memories: [
        {
          memory_id: "1",
          exchange: [],
          claims: [],
          text: "t",
          similarity_score: 0,
          fused_score: 0.031,
          rerank_score: 0.88,
          confidence: 0.9,
          salience: 0.5,
          kind: "episodic",
          ingested_at: "7",
        },
      ],
    });
    const out = await client.recall({ query: "q" });
    expect(out.memories[0]!.similarityScore).toBe(0);
    expect(out.memories[0]!.fusedScore).toBe(0.031);
    expect(out.memories[0]!.rerankScore).toBe(0.88);
  });

  it("decodes a null rerankScore as null", async () => {
    const { client } = recording({
      ...EMPTY_RECALL,
      memories: [
        {
          memory_id: "1",
          exchange: [],
          claims: [],
          text: "t",
          similarity_score: 0.7,
          fused_score: 0.5,
          rerank_score: null,
          confidence: 0.9,
          salience: 0.5,
          kind: "episodic",
          ingested_at: "7",
        },
      ],
    });
    const out = await client.recall({ query: "q" });
    expect(out.memories[0]!.fusedScore).toBe(0.5);
    expect(out.memories[0]!.rerankScore).toBeNull();
  });
});

describe("space and subject headers", () => {
  it("a client-level space and subject ride every request", async () => {
    const { client, sent } = recording(EMPTY_RECALL, { space: "work-notes", subject: "user-42" });
    await client.recall({ query: "q" });
    await client.listEntities({ typeId: 1 });
    expect(sent).toHaveLength(2);
    for (const s of sent) {
      expect(s.headers["x-brain-space"]).toBe("work-notes");
      expect(s.headers["x-brain-subject"]).toBe("user-42");
      expect(s.headers).not.toHaveProperty("x-brain-agent");
    }
  });

  it("withSpace scopes one request and leaves the base client unchanged", async () => {
    const { client, sent } = recording(EMPTY_RECALL);
    const id = "0190a8b2-7c3d-7e4f-8a1b-2c3d4e5f6a7b";
    await client.withSpace(id).withSubject("user-42").recall({ query: "q" });
    await client.recall({ query: "q" });
    expect(sent[0]!.headers["x-brain-space"]).toBe(id);
    expect(sent[0]!.headers["x-brain-subject"]).toBe("user-42");
    expect(sent[1]!.headers).not.toHaveProperty("x-brain-space");
    expect(sent[1]!.headers).not.toHaveProperty("x-brain-subject");
  });

  it("provider credential calls never send the space", async () => {
    const { client, sent } = recording(
      { provider: "openai", model: "m", fingerprint: "abcd", deleted: true, ok: true },
      { space: "work-notes", subject: "user-42" },
    );
    await client.putLlmCredential({ provider: "openai", model: "m", apiKey: "sk-test" });
    await client.getLlmCredential();
    await client.deleteLlmCredential();
    await client.verifyLlmCredential();
    await client.listEntities({ typeId: 1 });
    expect(sent).toHaveLength(5);
    for (const s of sent.slice(0, 4)) {
      expect(s.url).toContain("/v1/llm-credential");
      expect(s.headers, s.url).not.toHaveProperty("x-brain-space");
      expect(s.headers["x-brain-subject"]).toBe("user-42");
    }
    expect(sent[4]!.headers["x-brain-space"]).toBe("work-notes");
  });

  it("routes that refuse a body are sent none", async () => {
    const { client, sent } = recording({
      space_id: "s",
      existed: false,
      memories_forgotten: 0,
      deleted: false,
    });
    await client.deleteSpace();
    await client.deleteLlmCredential();
    expect(sent.map((s) => s.method)).toEqual(["DELETE", "DELETE"]);
    for (const s of sent) {
      expect(s.body, s.url).toBeUndefined();
      expect(s.headers, s.url).not.toHaveProperty("content-type");
    }
  });

  it("maps the provider URL, optional key, and typed verify outcome", async () => {
    const { client, sent } = recording({
      provider: "openai",
      base_url: "https://proxy.example/v1",
      base_url_allowed: false,
      status: "tls_error",
      created_at_unix_nanos: 1,
    });
    const stored = await client.putLlmCredential({
      provider: "openai",
      baseUrl: "HTTPS://proxy.example:443/v1/",
    });
    expect(stored.baseUrl).toBe("https://proxy.example/v1");
    expect((await client.getLlmCredential()).baseUrlAllowed).toBe(false);
    expect((await client.verifyLlmCredential()).status).toBe("tls_error");
    expect(sent[0]!.body).toEqual({
      provider: "openai",
      base_url: "HTTPS://proxy.example:443/v1/",
    });
    const refusal = recording(
      { code: "llm_credential.base_url_key_required", detail: "re-enter the key" },
      {},
      409,
    );
    await expect(refusal.client.putLlmCredential({ provider: "openai" })).rejects.toMatchObject({
      llmCredentialBaseUrlProblem: "llm_credential.base_url_key_required",
    });
  });

  it("getLlmCredentialDefaults reads both deployment models before key registration", async () => {
    const defaults: LlmProviderDefaults = {
      openai: "openai-deployment-model",
      anthropic: "anthropic-deployment-model",
    };
    const { client, sent } = recording(defaults, { space: "work-notes", subject: "user-42" });

    await expect(client.getLlmCredentialDefaults()).resolves.toEqual(defaults);
    expect(sent).toHaveLength(1);
    expect(sent[0]).toMatchObject({
      url: "http://127.0.0.1:1/v1/llm-credential/defaults",
      method: "GET",
      headers: { authorization: "Bearer brain_test", "x-brain-subject": "user-42" },
    });
    expect(sent[0]!.headers).not.toHaveProperty("x-brain-space");
    expect(sent[0]!.body).toBeUndefined();
  });

  it("getLlmCredentialDefaults propagates an auth problem without retrying", async () => {
    const { client, sent } = recording({ code: "auth.invalid_key", detail: "bad key" }, {}, 401);
    await expect(client.getLlmCredentialDefaults()).rejects.toMatchObject({
      status: 401,
      code: "auth.invalid_key",
    });
    expect(sent).toHaveLength(1);
  });

  it("refuses a space outside the UUID and slug grammar", () => {
    const { client } = recording({});
    for (const ok of ["a", "0", "my-space", "a.b_c-d", "a".repeat(63)]) {
      expect(() => client.withSpace(ok), ok).not.toThrow();
    }
    for (const bad of ["", "-a", ".a", "Work", "a b", "a/b", "ü", "a".repeat(64)]) {
      expect(() => client.withSpace(bad), bad).toThrow(
        expect.objectContaining({ status: 0, code: "config" }),
      );
    }
  });

  it("refuses a subject outside printable ASCII", () => {
    const { client } = recording({});
    expect(() => client.withSubject("user@example.com")).not.toThrow();
    for (const bad of ["", " user", "user ", "a\nb", "ü"]) {
      expect(() => client.withSubject(bad), JSON.stringify(bad)).toThrow(
        expect.objectContaining({ status: 0, code: "config" }),
      );
    }
  });
});

describe("space refusal predicates", () => {
  const cases: Array<[number, string, (e: unknown) => boolean]> = [
    [400, "scope.space_required", isSpaceRequired],
    [400, "scope.space_invalid", isSpaceInvalid],
    [400, "scope.space_not_applicable", isSpaceNotApplicable],
    [403, "scope.space_forbidden", isSpaceForbidden],
    [403, "space.limit_reached", isSpaceLimitReached],
    [404, "space.not_found", isSpaceNotFound],
  ];

  it("each recognises its own status and code and no other", () => {
    for (const [i, [status, code, predicate]] of cases.entries()) {
      const err = new BrainHttpError(status, code, "D");
      expect(predicate(err), code).toBe(true);
      for (const [j, [, , other]] of cases.entries()) {
        if (i !== j) expect(other(err), `${code} matched another predicate`).toBe(false);
      }
      expect(predicate(new BrainHttpError(500, code, "D")), `${code} at 500`).toBe(false);
    }
    expect(isSpaceInvalid(new BrainHttpError(400, "scope.space_unknown", "D"))).toBe(false);
    expect(isSpaceInvalid(new Error("scope.space_invalid"))).toBe(false);
    expect(isSpaceRequired(new Error("scope.space_required"))).toBe(false);
  });

  it("are exported from the package root under the http prefix", () => {
    expect(isHttpSpaceRequired).toBe(isSpaceRequired);
    expect(isHttpSpaceForbidden).toBe(isSpaceForbidden);
    expect(isHttpSpaceLimitReached).toBe(isSpaceLimitReached);
    expect(isHttpSpaceInvalid).toBe(isSpaceInvalid);
    expect(isHttpSpaceNotApplicable).toBe(isSpaceNotApplicable);
  });
});
