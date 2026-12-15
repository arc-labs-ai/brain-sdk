/**
 * Conformance corpus: the cross-language wire drift guard.
 *
 * For each vendored case the test decodes the golden `.bin`, re-encodes the
 * typed value, and asserts the bytes match. The re-encode == bytes assertion is
 * the load-bearing check: it proves the TS codec puts identical bytes on the
 * wire as the Rust SDK and the server. The cases are driven from `index.json`
 * so a corpus addition that lacks a TS handler surfaces as a failure rather
 * than being silently skipped.
 *
 * `frame_*` cases carry a full 31-byte BRNF header + payload; all other cases
 * are payload-only (CBOR map + any trailing raw-vector section).
 *
 * What this file does NOT prove: that decoded values land in the right
 * properties. Both of its assertions run through the encoder, so inverting a
 * field pair in a decoder and its encoder together passes every check here —
 * verified by injecting exactly that swap into the Python SDK, where the whole
 * suite stayed green. Catching it is `field-names.test.ts`'s job.
 */

import { readFileSync } from "node:fs";
import { join } from "node:path";
import { describe, it, expect, vi } from "vitest";

import {
  decodeRequest,
  decodeResponse,
  encodeRequest,
  encodeResponse,
} from "../../src/wire/envelope.js";
import { BrainClient } from "../../src/client.js";
import { RecallBuilder } from "../../src/verbs.js";
import { CborError, fromCbor, toCbor } from "../../src/wire/cbor.js";
import { Opcode } from "../../src/wire/opcode.js";
import { crc32c } from "../../src/wire/frame.js";
import {
  decodeAdminApproveMerge,
  decodeAdminApproveMergeResponse,
  decodeAdminListMergeProposals,
  decodeAdminListMergeProposalsResponse,
  decodeAdminListPendingContradictions,
  decodeAdminListPendingContradictionsResponse,
  decodeAdminRejectMerge,
  decodeAdminRejectMergeResponse,
  decodeError,
  decodeForgetResponse,
  decodeMemoryHistory,
  decodeMemoryHistoryResponse,
  decodeMemoryRelated,
  decodeMemoryRelatedResponse,
  decodeMemorySupersedeResponse,
  decodeReextractResponse,
  decodeRestoreResponse,
  decodeMemorySimilarResponse,
  decodeMemoryInspectResponse,
  decodeMemoryGetResponse,
  decodeMemoryInspect,
  decodeMemorySimilar,
  decodeRecallResponse,
  decodeSessionGet,
  AnswerShapeWire,
  ShapeDispositionWire,
  decodeMemoryList,
  decodeMemoryListResponse,
  decodeRecall,
  decodeSpaceStateResponse,
  decodeSubscriptionEvent,
  decodeSchemaValidate,
  decodeSubscribe,
  decodeUnsubscribeResponse,
  encodeAdminApproveMerge,
  encodeAdminApproveMergeResponse,
  encodeAdminListMergeProposals,
  encodeAdminListMergeProposalsResponse,
  encodeAdminListPendingContradictions,
  encodeAdminListPendingContradictionsResponse,
  encodeAdminRejectMerge,
  encodeAdminRejectMergeResponse,
  encodeError,
  encodeMemoryInspectResponse,
  encodeRecall,
  encodeSubscriptionEvent,
  ErrorCategoryWire,
  EventType,
  MemoryKindWire,
  MemoryListDir,
  MemoryListSort,
  encodeSchemaValidate,
  WireErrorCode,
} from "../../src/wire/types.js";
import { codecs, corpusDir, corpusIndex, readBin, reencode } from "../common/_corpus.js";

codecs.resp_memory_inspect_truncated = {
  decode: decodeMemoryInspectResponse,
  encode: (value: never) => encodeMemoryInspectResponse(value),
};
codecs.resp_error_operator_intervention = {
  decode: decodeError,
  encode: (value: never) => encodeError(value),
};
const lifecycleErrorReasons = [
  "already_superseded",
  "forgotten",
  "hard_forgotten",
  "restore_window_closed",
] as const;
for (const reason of lifecycleErrorReasons) {
  codecs[`resp_error_lifecycle_${reason}`] = { decode: decodeError, encode: encodeError };
}
codecs.req_admin_list_merge_proposals = {
  decode: decodeAdminListMergeProposals,
  encode: (value: never) => encodeAdminListMergeProposals(value),
};
codecs.resp_admin_list_merge_proposals = {
  decode: decodeAdminListMergeProposalsResponse,
  encode: (value: never) => encodeAdminListMergeProposalsResponse(value),
};
codecs.req_admin_approve_merge = {
  decode: decodeAdminApproveMerge,
  encode: (value: never) => encodeAdminApproveMerge(value),
};
codecs.resp_admin_approve_merge = {
  decode: decodeAdminApproveMergeResponse,
  encode: (value: never) => encodeAdminApproveMergeResponse(value),
};
codecs.req_admin_reject_merge = {
  decode: decodeAdminRejectMerge,
  encode: (value: never) => encodeAdminRejectMerge(value),
};
codecs.resp_admin_reject_merge = {
  decode: decodeAdminRejectMergeResponse,
  encode: (value: never) => encodeAdminRejectMergeResponse(value),
};
codecs.req_admin_list_pending_contradictions = {
  decode: decodeAdminListPendingContradictions,
  encode: (value: never) => encodeAdminListPendingContradictions(value),
};
codecs.resp_admin_list_pending_contradictions = {
  decode: decodeAdminListPendingContradictionsResponse,
  encode: (value: never) => encodeAdminListPendingContradictionsResponse(value),
};

function toHex(b: Uint8Array): string {
  return Buffer.from(b).toString("hex");
}

function expectBytesEqual(actual: Uint8Array, expected: Uint8Array, name: string): void {
  expect(toHex(actual), `re-encode mismatch for ${name}`).toBe(toHex(expected));
}

it("req_schema_validate preserves omitted scope", () => {
  const request = { schemaDocument: "namespace people" };
  expect(decodeSchemaValidate(encodeSchemaValidate(request))).toEqual(request);
});

it("decodes the native subscription resume and final cursors", () => {
  const request = decodeSubscribe(readBin("req_subscribe"));
  const response = decodeUnsubscribeResponse(readBin("resp_unsubscribe"));
  const generation = new Uint8Array(16).fill(1);
  expect(request.fromCursor).toEqual({ generation, position: 4096n });
  expect(response.finalCursor).toEqual({ generation, position: 4211n });
});

it("crc32c check vector pins the polynomial choice", () => {
  expect(crc32c(new TextEncoder().encode("123456789"))).toBe(0xe3069283);
});

it("every corpus case has a TS handler", () => {
  const missing = corpusIndex.map((e) => e.name).filter((n) => !(n in codecs));
  expect(missing, `corpus cases without a handler: ${missing.join(", ")}`).toEqual([]);
});

it.each([
  ["resp_error_space_required", WireErrorCode.SpaceRequired],
  ["resp_error_exact_space_unsupported", WireErrorCode.ExactSpaceUnsupported],
] as const)("%s decodes to its wire error code", (name, code) => {
  expect(decodeError(readBin(name)).code).toBe(code);
});

describe("re-encode == golden bytes (all corpus cases)", () => {
  for (const entry of corpusIndex) {
    it(`${entry.name} (${entry.kind})`, () => {
      const bytes = readBin(entry.name);
      const codec = codecs[entry.name];
      expect(codec, `no handler for ${entry.name}`).toBeDefined();
      expectBytesEqual(reencode(codec!, bytes), bytes, entry.name);
    });
  }
});

const envelopeVectors = JSON.parse(
  readFileSync(join(corpusDir, "..", "c1-envelope-vectors.json"), "utf8"),
) as Record<string, string>;

it("round-trips the C1 request envelope and leaves the body intact", () => {
  const golden = Buffer.from(envelopeVectors.request!, "hex");
  const body = Uint8Array.of(0xa0);
  const { options, body: decoded } = decodeRequest(Buffer.concat([golden, body]));
  expectBytesEqual(decoded, body, "C1 request body");
  expect(options.idempotencyKey).toEqual(Uint8Array.from({ length: 16 }, (_, i) => i));
  expect(options.traceContext?.traceparent).toBe(
    "00-0af7651916cd43dd8448eb211c80319c-b7ad6b7169203331-01",
  );
  expectBytesEqual(
    encodeRequest(Opcode.EncodeReq, body, options),
    Buffer.concat([golden, body]),
    "C1 request",
  );
});

it.each([
  ["success", 32, "ok"],
  ["refusal", 33, "refused"],
] as const)(
  "round-trips the C1 %s response envelope and exposes its receipt",
  (name, op, outcome) => {
    const golden = Buffer.from(envelopeVectors[name]!, "hex");
    const { envelope, body } = decodeResponse(Buffer.concat([golden, Uint8Array.of(0xa0)]));
    expectBytesEqual(body, Uint8Array.of(0xa0), "C1 response body");
    expect(envelope.serverRequestId).toBe(0x5eed000100030000000000000000002an);
    expect(envelope.receipt.serverRequestId).toBe(envelope.serverRequestId);
    expect(envelope.receipt.op).toBe(op);
    expect(envelope.receipt.outcome.kind).toBe(outcome);
    expectBytesEqual(encodeResponse(envelope), golden, `C1 ${name}`);
  },
);

function fixtureCbor(value: Record<string, unknown>): Uint8Array {
  function asCborValue(item: unknown): unknown {
    if (Array.isArray(item)) return item.map(asCborValue);
    if (item != null && typeof item === "object" && !(item instanceof Uint8Array)) {
      return new Map(Object.entries(item).map(([key, field]) => [key, asCborValue(field)]));
    }
    return item;
  }

  return toCbor(asCborValue(value));
}

describe("Memories lifecycle wire", () => {
  const memoryId = 554597137599862185103829565440n;
  const replacementId = 554597137599862466578806276096n;

  it.each([
    "req_memory_history",
    "resp_memory_history",
    "req_memory_related",
    "resp_memory_related",
    "req_memory_supersede",
    "resp_memory_supersede",
    "req_memory_restore",
    "resp_memory_restore",
    "req_memory_reextract",
    "resp_memory_reextract",
    "resp_memory_lifecycle_event",
    "resp_memory_get",
    "resp_memory_similar",
    "resp_forget",
  ])("round-trips %s", (name) => {
    const codec = codecs[name]!;
    const bytes = readBin(name);
    expectBytesEqual(reencode(codec, bytes), bytes, name);
  });

  it("decodes history, related groups, write results and source attribution", () => {
    expect(decodeMemoryHistory(readBin("req_memory_history"))).toEqual({
      memoryId,
      limit: 3,
      cursor: Uint8Array.of(42, 0, 255),
    });
    expect(decodeMemoryHistoryResponse(readBin("resp_memory_history"))).toMatchObject({
      nextCursor: Uint8Array.of(43, 0, 255),
      truncatedBefore: 1767225599999999999n,
      items: [
        expect.objectContaining({
          at: 1767225600000000000n,
          change: "fact_added",
          objectId: new Uint8Array(16).fill(0x55),
        }),
        expect.objectContaining({ change: "superseded", byMemory: replacementId }),
      ],
    });
    expect(decodeMemoryRelatedResponse(readBin("resp_memory_related"))).toMatchObject({
      groups: [
        {
          group: "shared_entity",
          count: 3n,
          items: [{ memory: { memoryId: replacementId } }],
          nextCursor: Uint8Array.of(43, 0, 255),
        },
      ],
    });
    expect(decodeMemorySupersedeResponse(readBin("resp_memory_supersede"))).toEqual({
      memoryId: replacementId,
      supersededId: memoryId,
      lsn: 43n,
      pendingStages: [2],
    });
    expect(decodeRestoreResponse(readBin("resp_memory_restore"))).toEqual({
      memoryId,
      outcome: "restored",
    });
    expect(decodeReextractResponse(readBin("resp_memory_reextract"))).toEqual({
      memoryId,
      outcome: "queued",
      writeLsn: 44n,
    });
    const source = { clientRequestId: "encode-clouds", keyId: new Uint8Array(16).fill(0x33) };
    expect(decodeMemoryGetResponse(readBin("resp_memory_get"))).toMatchObject({
      memory: { source },
    });
    expect(decodeMemorySimilarResponse(readBin("resp_memory_similar"))).toMatchObject({
      items: [{ memory: { source } }],
    });
    expect(
      decodeForgetResponse(
        fixtureCbor({
          memory_id: memoryId,
          was_already_forgotten: false,
          edges_removed: 0,
          restore_until: 1767225600000000000n,
        }),
      ).restoreUntil,
    ).toBe(1767225600000000000n);
  });

  it("decodes superseded, lagged, restored, and lifecycle events", () => {
    const superseded = decodeSubscriptionEvent(readBin("resp_memory_lifecycle_event"));
    expect(superseded).toMatchObject({
      eventType: EventType.Superseded,
      memoryId,
      journal: {
        type: "superseded",
        data: { memoryId, supersededBy: replacementId, cursor: { position: 43n } },
      },
    });
    const { memoryId: _supersededId, ...base } = superseded;
    const cursor = { generation: new Uint8Array(16), position: 44n };
    const lagged = decodeSubscriptionEvent(
      encodeSubscriptionEvent({
        ...base,
        eventType: EventType.Lagged,
        journal: { type: "lagged", data: { cursor, firstMissed: 41n, lastMissed: 42n } },
      }),
    );
    expect(lagged).toMatchObject({
      eventType: EventType.Lagged,
      journal: { type: "lagged", data: { firstMissed: 41n, lastMissed: 42n } },
    });
    expect(lagged).not.toHaveProperty("memoryId");
    for (const id of [undefined, memoryId]) {
      const target = id === undefined ? {} : { memoryId: id };
      const lifecycle = {
        ...lagged,
        ...target,
        eventType: EventType.Lifecycle,
        journal: {
          type: "lifecycle",
          data: {
            ...target,
            cursor,
            writeLsn: 44n,
            member: 0,
            attempt: 1n,
            state: { state: "settled" },
          },
        },
      } as const;
      const decoded = decodeSubscriptionEvent(encodeSubscriptionEvent(lifecycle));
      expect(decoded).toEqual(lifecycle);
      if (id === undefined) expect(decoded.journal?.data).not.toHaveProperty("memoryId");
    }
    const restored = {
      ...lagged,
      eventType: EventType.Restored,
      memoryId,
      journal: { type: "restored", data: { cursor, memoryId } },
    } as const;
    expect(decodeSubscriptionEvent(encodeSubscriptionEvent(restored))).toEqual(restored);
  });

  it.each(lifecycleErrorReasons)("decodes the %s error response", (reason) => {
    const name = `resp_error_lifecycle_${reason}`;
    const bytes = readBin(name);
    const response = decodeError(bytes);
    expect(response).toEqual({
      code: WireErrorCode.TransactionConflict,
      category: ErrorCategoryWire.Conflict,
      message: "memory lifecycle conflict",
      details: { field: null, expected: null, actual: null, lifecycleReason: reason },
      retryAfterMs: null,
    });
    expectBytesEqual(encodeError(response), bytes, name);
  });

  it("rejects an unknown lifecycle reason", () => {
    const malformed = fixtureCbor({
      code: WireErrorCode.TransactionConflict,
      category: ErrorCategoryWire.Conflict,
      message: "memory lifecycle conflict",
      details: { field: null, expected: null, actual: null, lifecycle_reason: "future" },
      retry_after_ms: null,
    });
    expect(() => decodeError(malformed)).toThrow(CborError);
  });

  it("rejects malformed cursor and outcome shapes", () => {
    expect(() => decodeMemoryHistory(fixtureCbor({ memory_id: memoryId, cursor: [256] }))).toThrow(
      CborError,
    );
    expect(() => decodeMemoryRelated(fixtureCbor({ memory_id: memoryId, cursor: [42] }))).toThrow(
      "cursor requires a related group",
    );
    expect(() =>
      decodeMemoryRelatedResponse(
        fixtureCbor({
          groups: [{ group: "shared_entity", count: 0, items: [], next_cursor: Uint8Array.of(42) }],
        }),
      ),
    ).toThrow(CborError);
    expect(() =>
      decodeRestoreResponse(fixtureCbor({ memory_id: memoryId, outcome: "queued" })),
    ).toThrow(CborError);
    expect(() =>
      decodeReextractResponse(
        fixtureCbor({
          memory_id: memoryId,
          outcome: { queued: true },
          write_lsn: 44,
        }),
      ),
    ).toThrow(CborError);
    expect(() =>
      decodeReextractResponse(fixtureCbor({ memory_id: memoryId, outcome: "queued" })),
    ).toThrow(CborError);
  });

  it("sends each native opcode and keeps write idempotency in the envelope", async () => {
    const envelope = Buffer.from(envelopeVectors.success!, "hex");
    const requestOne = vi.fn();
    const client: BrainClient = Object.assign(Object.create(BrainClient.prototype), {
      conn: { requestOne },
    });
    const key = Uint8Array.of(...new Array<number>(16).fill(5));
    const cases = [
      [
        0x0035,
        0x00b5,
        "memory_history",
        () =>
          client.memoryHistory({
            memoryId,
            limit: 3,
            cursor: Uint8Array.of(42, 0, 255),
          }),
      ],
      [
        0x0036,
        0x00b6,
        "memory_related",
        () =>
          client.memoryRelated({
            memoryId,
            limit: 1,
            group: "shared_entity",
            cursor: Uint8Array.of(42, 0, 255),
          }),
      ],
      [
        0x0037,
        0x00b7,
        "memory_supersede",
        () =>
          client.memorySupersede(
            {
              memoryId,
              text: "the sky scatters sunlight",
              speaker: "alice",
              sessionId: 1n,
              occurredAtUnixNanos: 1767225600000000000n,
            },
            { idempotencyKey: key },
          ),
      ],
      [0x0038, 0x00b8, "memory_restore", () => client.restore({ memoryId })],
      [0x0039, 0x00b9, "memory_reextract", () => client.reextract({ memoryId })],
    ] as const;
    for (const [req, resp, name, call] of cases) {
      requestOne.mockResolvedValueOnce({
        opcode: resp,
        payload: Buffer.concat([envelope, readBin(`resp_${name}`)]),
      });
      await call();
      const [opcode, payload] = requestOne.mock.lastCall!;
      expect(opcode).toBe(req);
      const { options, body } = decodeRequest(payload);
      expectBytesEqual(body, readBin(`req_${name}`), name);
      if (req === 0x0037) expect(options.idempotencyKey).toEqual(key);
      if (req === 0x0038 || req === 0x0039) expect(options.idempotencyKey).toHaveLength(16);
    }
  });
});

describe("Memories read wire", () => {
  const memoryId = (1n << 105n) + 17n;
  const spaceId = Uint8Array.from({ length: 16 }, (_, i) => i);
  const cursor = Uint8Array.of(3, 255);

  it("keeps the continuation from an empty page and sends it with the same filters", async () => {
    const envelope = Buffer.from(envelopeVectors.success!, "hex");
    const requestOne = vi
      .fn()
      .mockResolvedValueOnce({
        opcode: Opcode.MemoryListResp,
        payload: Buffer.concat([
          envelope,
          fixtureCbor({
            items: [],
            next_cursor: [3, 255],
            total: { exactness: "unknown" },
            scanned_through: 42n,
          }),
        ]),
      })
      .mockResolvedValueOnce({
        opcode: Opcode.MemoryListResp,
        payload: Buffer.concat([
          envelope,
          fixtureCbor({
            items: [],
            next_cursor: [],
            total: { exactness: "estimate", value: 12n },
          }),
        ]),
      });
    const client: BrainClient = Object.assign(Object.create(BrainClient.prototype), {
      conn: { requestOne },
    });
    const query = {
      sort: MemoryListSort.Created,
      dir: MemoryListDir.Desc,
      limit: 10,
      kinds: [],
      cursor: new Uint8Array(),
      q: "speaker",
      pipeline: "failed" as const,
      ids: [memoryId],
    };
    const first = (await client.memoryList(query)).value;
    expect(first).toEqual({
      items: [],
      nextCursor: cursor,
      total: { exactness: "unknown" },
      scannedThrough: 42n,
    });

    const final = (await client.memoryList({ ...query, cursor: first.nextCursor })).value;
    expect(final.nextCursor).toEqual(new Uint8Array());
    expect(final.total).toEqual({ exactness: "estimate", value: 12n });
    expect(requestOne).toHaveBeenCalledTimes(2);
    const [opcode, payload] = requestOne.mock.calls[1]!;
    expect(opcode).toBe(0x0027);
    expect(decodeMemoryList(decodeRequest(payload).body)).toMatchObject({
      cursor,
      q: query.q,
      pipeline: "failed",
      ids: [memoryId],
      state: "current",
    });
  });

  it("decodes tagged detail and rejects malformed lifecycle state or cursor bytes", () => {
    const memory = {
      memory_id: memoryId,
      space_id: spaceId,
      session_id: 4,
      session_ordinal: 7,
      speaker: null,
      text: "memory",
      kind: 0,
      lifecycle: { state: "forgotten", forgotten_at: 51, restore_until: 99 },
      created_at_unix_nanos: 42,
      occurred_at_unix_nanos: 23,
      salience_now: 0.5,
      salience_initial: 1,
      counts: { state: "unknown", reason: "rebuilding" },
      pipeline: { state: "processing", stage: "extraction" },
    };
    const detail = {
      memory,
      text_len: 6,
      lsn: 43,
      stored_at: 42,
      pipeline: {
        state: "exact",
        value: {
          settled: true,
          stages: [{ stage: "statement_vectors", state: "skipped", attempt: 2, at: null }],
        },
      },
    };
    expect(decodeMemoryGetResponse(fixtureCbor(detail))).toMatchObject({
      memory: {
        memoryId,
        sessionOrdinal: 7n,
        lifecycle: { state: "forgotten", forgottenAt: 51n, restoreUntil: 99n },
      },
      pipeline: {
        state: "exact",
        value: { stages: [{ state: "skipped", attempt: 2n, at: null }] },
      },
    });
    expect(() =>
      decodeMemoryGetResponse(
        fixtureCbor({
          ...detail,
          memory: { ...memory, lifecycle: { state: "current", superseded_by: memoryId } },
        }),
      ),
    ).toThrow(CborError);
    expect(() =>
      decodeMemoryListResponse(
        fixtureCbor({
          items: [],
          next_cursor: [256],
          total: { exactness: "unknown" },
        }),
      ),
    ).toThrow(CborError);
  });

  it("uses the assigned similar and session opcodes and decodes bounded anatomy", async () => {
    const envelope = Buffer.from(envelopeVectors.success!, "hex");
    const requestOne = vi
      .fn()
      .mockResolvedValueOnce({
        opcode: 0x00ad,
        payload: Buffer.concat([envelope, fixtureCbor({ items: [], incomplete: true })]),
      })
      .mockResolvedValueOnce({
        opcode: 0x00ac,
        payload: Buffer.concat([
          envelope,
          fixtureCbor({
            session_id: 8,
            created_at_unix_nanos: 1,
            last_active_unix_nanos: 4,
            title: "launch",
            memory_count: 12,
          }),
        ]),
      })
      .mockResolvedValueOnce({
        opcode: 0x00a8,
        payload: Buffer.concat([
          envelope,
          fixtureCbor({
            memory_id: memoryId,
            text: "launch plan",
            artifact: {},
            links: { rows: [], total: 0, truncated: false },
            questions: {
              rows: [{ ordinal: 2, text: "When?", source: "turn" }],
              total: 4,
              truncated: true,
            },
            pending: ["indexing"],
          }),
        ]),
      });
    const client: BrainClient = Object.assign(Object.create(BrainClient.prototype), {
      conn: { requestOne },
    });
    const similar = await client.memorySimilar({ memoryId, minScore: 0.5, sameSpeaker: true });
    expect(similar.value).toEqual({ items: [], incomplete: true });
    const [similarOpcode, similarPayload] = requestOne.mock.calls[0]!;
    expect(similarOpcode).toBe(0x002d);
    expect(decodeMemorySimilar(decodeRequest(similarPayload).body)).toEqual({
      memoryId,
      minScore: 0.5,
      sameSpeaker: true,
    });

    const session = await client.sessionGet({ sessionId: 8n });
    expect(session.value).toMatchObject({ sessionId: 8n, title: "launch", memoryCount: 12 });
    const [sessionOpcode, sessionPayload] = requestOne.mock.calls[1]!;
    expect(sessionOpcode).toBe(0x002c);
    expect(decodeSessionGet(decodeRequest(sessionPayload).body)).toEqual({ sessionId: 8n });

    const inspect = await client.memoryInspect({
      memoryId,
      sectionLimit: 2,
      asOf: 4n,
      include: ["vector"],
    });
    expect(inspect.value).toMatchObject({
      memoryId,
      questions: {
        rows: [{ ordinal: 2, text: "When?", source: "turn" }],
        total: 4n,
        truncated: true,
      },
      pending: ["indexing"],
    });
    expect(inspect.value.indexing).toBeUndefined();
    const [inspectOpcode, inspectPayload] = requestOne.mock.calls[2]!;
    expect(inspectOpcode).toBe(0x0028);
    expect(decodeMemoryInspect(decodeRequest(inspectPayload).body)).toEqual({
      memoryId,
      sectionLimit: 2,
      asOf: 4n,
      include: ["vector"],
    });
  });

  it("retains the matched question on its own recall hit", () => {
    const hit = {
      speaker: "Ada",
      memory_id: memoryId,
      text: "Tuesday",
      matched_statements: [],
      matched_question: { ordinal: 3, source: "hyde", text: "When is the launch?" },
      exchange: [],
      similarity_score: 0.75,
      confidence: 0.5,
      salience_now: 0.25,
      kind: MemoryKindWire.Episodic,
      space_id: spaceId,
      session_id: 8,
      session_ordinal: 2,
      lifecycle: { state: "current" },
      counts: { state: "unknown", reason: "unavailable" },
      pipeline: { state: "settled" },
      created_at_unix_nanos: 9,
      edges: null,
      contributing_retrievers: [],
      fused_score: 0.125,
      rerank_score: null,
      salience_initial: 0.5,
      lsn: 12,
      flags: 1,
      consolidated_at_unix_nanos: null,
      occurred_at_unix_nanos: null,
      edges_out_count: 0,
      edges_in_count: 0,
      graph: null,
    };
    const frame = decodeRecallResponse(
      fixtureCbor({
        shape: AnswerShapeWire.Passages,
        shape_disposition: ShapeDispositionWire.NotDeclared,
        claims: [],
        claims_next_cursor: [],
        evidence_complete: true,
        memories: [hit, { ...hit, memory_id: memoryId + 1n, matched_question: null }],
        is_final: true,
        cumulative_count: 2,
        estimated_remaining: null,
      }),
    );
    expect(frame.memories).toMatchObject([
      {
        memoryId,
        salienceNow: 0.25,
        matchedQuestion: { ordinal: 3, source: "hyde", text: "When is the launch?" },
      },
      { memoryId: memoryId + 1n, matchedQuestion: null },
    ]);
  });

  it("projects the recall filters and preserves unknown census counts", () => {
    const request = new RecallBuilder("launch")
      .kinds([MemoryKindWire.Episodic])
      .speaker("Ada")
      .entity(spaceId)
      .state("superseded")
      .build();
    const bytes = encodeRecall(request);
    expect(fromCbor(bytes)).toMatchObject({
      kinds: [MemoryKindWire.Episodic],
      speaker: "Ada",
      entity: spaceId,
      state: "superseded",
    });
    expect(decodeRecall(bytes)).toMatchObject({
      kinds: [MemoryKindWire.Episodic],
      speaker: "Ada",
      entity: spaceId,
      state: "superseded",
    });

    const exact = { state: "exact", value: 12 };
    const unindexed = { state: "unindexed" };
    const state = decodeSpaceStateResponse(
      fixtureCbor({
        extraction: "disabled",
        counts: {
          state: "exact",
          value: {
            memories: exact,
            entities: exact,
            relations: exact,
            sessions: exact,
            statements: exact,
            forgotten: unindexed,
          },
        },
        by_kind: {
          state: "exact",
          value: { episodic: exact, semantic: unindexed, consolidated: unindexed },
        },
        stored_bytes: { state: "unknown", reason: "rebuilding" },
        stats_epoch: 15,
      }),
    );
    expect(state.extraction).toBe("disabled");
    expect(state.counts).toMatchObject({
      state: "exact",
      value: { statements: { state: "exact", value: 12n }, forgotten: unindexed },
    });
    expect(state.byKind).toMatchObject({
      state: "exact",
      value: { episodic: { value: 12n }, semantic: unindexed },
    });
  });

  it("retains the obligation on a skipped lifecycle event", () => {
    const event = fixtureCbor({
      event_type: EventType.Lifecycle,
      memory_id: memoryId,
      session_id: 1,
      text: "",
      kind: MemoryKindWire.Episodic,
      salience: 0,
      timestamp_unix_nanos: 2,
      lsn: 3,
      graph_payload: null,
      edge_payload: null,
      stage_kind: null,
      stage_outcome: null,
      stage_payload: null,
      journal: {
        type: "lifecycle",
        data: {
          cursor: { generation: spaceId, position: 4 },
          write_lsn: 3,
          member: 0,
          attempt: 1,
          state: { state: "skipped", obligation: { stage: 0, item: spaceId, token: 5 } },
        },
      },
    });
    const decoded = decodeSubscriptionEvent(event);
    expect(decoded.journal).toMatchObject({
      type: "lifecycle",
      data: { state: { state: "skipped", obligation: { item: spaceId, token: 5n } } },
    });
    expect(decodeSubscriptionEvent(encodeSubscriptionEvent(decoded))).toEqual(decoded);
  });
});
