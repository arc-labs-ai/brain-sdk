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
 * The focused assertions also pin the decoded values for source clocks,
 * promoted assertions, and inspection receipts.
 */

import { readFileSync } from "node:fs";
import { join } from "node:path";
import { describe, it, expect, vi } from "vitest";

import { BrainClient } from "../../src/client.js";

import { parseJsonWithBigInts } from "../../src/http/json.js";
import { fromCbor, toCbor } from "../../src/wire/cbor.js";
import {
  decodeRequest,
  decodeResponse,
  encodeRequest,
  encodeResponse,
} from "../../src/wire/envelope.js";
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
  decodeEncode,
  decodeEncodeResponse,
  decodeEncodeVectorDirect,
  decodeError,
  decodeGraphFetchResponse,
  decodeMemoryInspect,
  decodeMemoryInspectResponse,
  ErrorCategoryWire,
  decodeMemoryListResponse,
  decodeRecall,
  decodeRecallResponse,
  decodeRelationGetResponse,
  decodeSchemaUpload,
  decodeSchemaUploadResponse,
  decodeSchemaValidate,
  decodeSpaceStatusResponse,
  decodeSubscribe,
  decodeUnsubscribeResponse,
  encodeAdminApproveMerge,
  encodeRecall,
  encodeRecallResponse,
  encodeAdminApproveMergeResponse,
  encodeAdminListMergeProposals,
  encodeAdminListMergeProposalsResponse,
  encodeAdminListPendingContradictions,
  encodeAdminListPendingContradictionsResponse,
  encodeAdminRejectMerge,
  encodeAdminRejectMergeResponse,
  encodeEncodeResponse,
  encodeError,
  encodeMemoryInspectResponse,
  encodeSchemaValidate,
  encodeSpaceStatusResponse,
  SchemaScope,
  WireErrorCode,
  type AssertionInspectRow,
  type AssertionInspectView,
  type CreatedAt,
  type PromotedAssertion,
  type SegmentSource,
  type SourceContext,
} from "../../src/wire/types.js";
import {
  codecs,
  corpusDir,
  corpusIndex,
  isEnvelopeMirror,
  readBin,
  readJsonText,
  reencode,
} from "../common/_corpus.js";

codecs.resp_memory_inspect_truncated = {
  decode: decodeMemoryInspectResponse,
  encode: (value: never) => encodeMemoryInspectResponse(value),
};
codecs.resp_error_operator_intervention = {
  decode: decodeError,
  encode: (value: never) => encodeError(value),
};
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

function readMirrorBody<T>(name: string): T {
  const mirror = parseJsonWithBigInts(readJsonText(name));
  if (!isEnvelopeMirror(mirror)) throw new Error(`missing payload mirror for ${name}`);
  return mirror.body as T;
}

const civilMinute = {
  value: {
    kind: "civil",
    dt: { year: 2022, month: 11, day: 11, hour: 0, minute: 6, second: 0, nanosecond: 0 },
  },
  precision: "Minute",
  zone: null,
} satisfies CreatedAt;
const ingestedAt = 1_700_000_000_123_000_000n;

it("preserves the civil source clock on both native writes and the raw vector trailer", () => {
  const request = decodeEncode(readBin("req_encode"));
  const direct = decodeEncodeVectorDirect(readBin("req_encode_vector_direct"));
  const segment: SegmentSource = {
    span: { start: 0, end: 15 },
    createdAt: {
      value: { kind: "instant", nanos: 1_667_000_000_000_000_000n },
      precision: "Second",
      zone: { kind: "offset", seconds: 0 },
    },
    creator: "Morgan",
  };
  const sourceContext: SourceContext = {
    createdAt: civilMinute,
    creator: "alice",
    submitter: "archive-import",
    audience: [
      { agent: "Bo", primary: true },
      { agent: "Chen", primary: false },
    ],
    source: { id: "note-42", title: "Observations", partOf: "journal-7" },
    attachments: [{ text: "Observation", mediaType: "image/png" }],
    lang: "en",
    region: "US",
    segments: [segment],
  };
  expect(request.text).toBe("the sky is blue");
  expect(request.sourceContext).toEqual(sourceContext);
  expect(direct.text).toBe("precomputed");
  expect(direct.sourceContext).toEqual({
    ...sourceContext,
    segments: [{ ...segment, span: { start: 0, end: 11 } }],
  });
  expect(Array.from(direct.vector)).toEqual([1, 0.5, -0.25, 0.125]);
  expect(decodeEncode(readBin("req_encode_act_as")).sourceContext).toBeNull();
  expect(decodeEncodeResponse(readBin("resp_encode"))).toMatchObject({
    memoryId: 33059591799037110662230n,
    ingestedAt,
  });
  expect(decodeEncodeResponse(readBin("resp_encode_vector_direct"))).toMatchObject({
    memoryId: 42503532131241983733195n,
    ingestedAt: 1_700_000_000_200_000_000n,
  });

  const { items } = decodeMemoryListResponse(readBin("resp_memory_list"));
  expect(items).toHaveLength(1);
  expect(items[0]).toMatchObject({
    memoryId: 90741964512250256923566561981804856388n,
    createdAt: civilMinute,
    ingestedAt,
  });
});

it.each([
  ["recall", "resp_recall"],
  ["traced recall", "resp_recall_trace"],
] as const)(
  "attaches the promoting assertion only to the matching %s hit and exchange turn",
  (_, name) => {
    const { memories } = decodeRecallResponse(readBin(name));
    expect(memories).toHaveLength(1);
    const hit = memories[0]!;
    const memoryId = (7n << 96n) | (43n << 48n) | (2n << 16n);
    const midnight = { ...civilMinute.value.dt, minute: 0 };
    const promotedAssertion: PromotedAssertion = {
      assertionId: { memoryId, generation: 3n, ordinal: 2 },
      time: {
        start: { kind: "known", point: { kind: "civil", dt: { ...midnight, day: 10 } } },
        end: { kind: "known", point: { kind: "civil", dt: midnight } },
        precision: "Day",
        approximate: false,
        anchor: null,
        span: { start: 23, end: 32 },
        text: "yesterday",
      },
    };
    expect(hit).toMatchObject({ memoryId, speaker: "alice", createdAt: civilMinute, ingestedAt });
    expect(hit.promotedAssertion).toEqual(promotedAssertion);
    expect(hit.exchange).toHaveLength(2);
    const [before, matched] = hit.exchange;
    expect(before).toMatchObject({
      speaker: "Bo",
      matched: false,
      createdAt: null,
      promotedAssertion: null,
      ingestedAt: 1_700_000_000_023_000_000n,
    });
    expect(matched).toMatchObject({ memoryId, matched: true, createdAt: civilMinute, ingestedAt });
    expect(matched?.promotedAssertion).toEqual(promotedAssertion);
  },
);

it("retains qualification in native relation and graph reads", () => {
  const { relation, returnedViaSupersession } = decodeRelationGetResponse(
    readBin("resp_relation_get"),
  );
  expect(returnedViaSupersession).toBe(true);
  expect(relation).toMatchObject({
    typed: { polarity: "positive", modality: "actual", recurrence: "single" },
  });

  const { edges } = decodeGraphFetchResponse(readBin("resp_graph_fetch"));
  expect(edges).toHaveLength(5);
  expect(edges[0]).toMatchObject({
    kind: 0,
    polarity: "negative",
    modality: "scheduled",
    recurrence: "single",
  });
  expect(edges[1]?.relation).toHaveProperty("generic");
  expect(edges[2]).toMatchObject({ kind: 3 });
  expect(edges[2]?.polarity ?? null).toBeNull();
  expect(edges[2]?.modality ?? null).toBeNull();
});

it("reads and re-encodes a complete cited assertion under its stored schema generation", () => {
  const name = "resp_memory_inspect";
  const bytes = readBin(name);
  const inspection = decodeMemoryInspectResponse(bytes);
  const memoryId = 554597137599862185103829696512n;
  const assertionId = { memoryId, generation: 5n, ordinal: 1 };
  const schemaGenerationId = new Uint8Array(32).fill(0x66);
  const assertion: AssertionInspectRow = {
    assertionId,
    schemaGenerationId,
    text: "Niraj works on Brain.",
    span: { start: 0, end: 20 },
    kind: "state",
    predicate: {
      baseForm: "work",
      definition: "perform work",
      text: "works",
      span: { start: 6, end: 11 },
      lang: "en",
      resolution: { kind: "open" },
    },
    roles: [
      {
        slot: "subject",
        value: { kind: "entity", id: new Uint8Array(16).fill(0x44), text: "niraj" },
        citation: { kind: "span", span: { start: 0, end: 5 } },
        schemaRole: null,
        label: null,
        question: null,
        purpose: null,
      },
    ],
    circumstances: [],
    polarity: "positive",
    modality: "actual",
    recurrence: "single",
    attribution: [],
    links: [],
    nested: false,
    fallback: { kind: "open" },
  };
  const empty = { rows: [], total: 0 };
  const assertionInspect = {
    assertions: { rows: [assertion], total: 1 },
    receipt: {
      schemaGenerationId,
      detect: { kind: "completed", findings: empty },
      compose: {
        kind: "completed",
        used: empty,
        unused: empty,
        outcomes: {
          rows: [{ ordinal: 1, outcome: { kind: "decoded" } }],
          total: 1,
        },
      },
      admit: {
        kind: "completed",
        outcomes: {
          rows: [{ ordinal: 1, disposition: { kind: "admitted", assertionId } }],
          total: 1,
        },
        downgrades: empty,
        diagnostics: empty,
      },
    },
  } satisfies AssertionInspectView;
  expect(inspection).toMatchObject({
    memoryId,
    edgesTruncated: false,
    artifact: { record: { memoryId, createdAt: civilMinute, ingestedAt } },
  });
  expect(inspection.assertionInspect).toEqual(assertionInspect);
  expectBytesEqual(encodeMemoryInspectResponse({ ...inspection, assertionInspect }), bytes, name);
});

it("retains the generation receipt for an empty assertion set when edges are truncated", () => {
  const inspection = decodeMemoryInspectResponse(readBin("resp_memory_inspect_truncated"));
  expect(inspection).toMatchObject({
    edgesTruncated: true,
    artifact: { record: { createdAt: civilMinute, ingestedAt } },
    assertionInspect: {
      assertions: { rows: [], total: 0 },
      receipt: { schemaGenerationId: new Uint8Array(32).fill(0x66) },
    },
  });
});

it("keeps refusal paths and repeated repairs in inspect and derived encode receipts", () => {
  const inspectBytes = readFileSync(join(corpusDir, "..", "write-receipt-inspect.bin"));
  const encodeBytes = readFileSync(join(corpusDir, "..", "write-receipt-derived-encode.bin"));
  const inspected = decodeMemoryInspectResponse(inspectBytes);
  const encoded = decodeEncodeResponse(encodeBytes);
  expectBytesEqual(encodeMemoryInspectResponse(inspected), inspectBytes, "inspect write receipt");
  expectBytesEqual(encodeEncodeResponse(encoded), encodeBytes, "derived encode write receipt");
  const receipt = inspected.assertionInspect?.receipt;
  const extractor = encoded.trace?.stages.find((stage) => stage.name === "extractor");
  const encodedReceipt = extractor?.artifact?.receipt;
  expect(encodedReceipt?.schemaGenerationId).toEqual(receipt?.schemaGenerationId);
  if (receipt?.admit.kind !== "completed" || encodedReceipt?.admit.kind !== "completed") {
    throw new Error("expected completed admission receipts");
  }
  expect(encodedReceipt.admit.diagnostics).toEqual({ ...receipt.admit.diagnostics, returned: 3 });
  const repair = { ordinal: 2, kind: "stringified_field_repaired", path: "facts[1].time" };
  expect(receipt).toMatchObject({
    detect: { kind: "failed", reason: "deferred" },
    compose: {
      kind: "completed",
      outcomes: {
        rows: [
          { ordinal: 1, outcome: { kind: "decoded" } },
          {
            ordinal: 2,
            outcome: { kind: "rejected", reason: "invalid_edtf", path: "facts[1].time.value" },
          },
        ],
      },
    },
    admit: {
      kind: "completed",
      diagnostics: {
        rows: [{ ordinal: 1, kind: "declared_role_mismatch", path: null }, repair, repair],
      },
    },
  });
  expect(inspected.assertionInspect?.assertions.rows[0]).toMatchObject({
    modality: "recommended",
    attribution: [{ basis: "stated" }],
    circumstances: [
      {
        value: {
          kind: "time",
          time: {
            text: "2022",
            precision: "UnknownWithinRange",
            explanation: { precision: "The quote only bounds the fact to the year.", anchor: null },
          },
        },
      },
    ],
  });
});

it.each([
  [
    "the old rejection value",
    "compose",
    "outcomes",
    1,
    { ordinal: 2, outcome: { rejected: "invalid_edtf" } },
  ],
  [
    "the old path field",
    "compose",
    "outcomes",
    1,
    { ordinal: 2, outcome: "decoded", time_path: null },
  ],
  [
    "an out-of-range index",
    "compose",
    "outcomes",
    1,
    {
      ordinal: 2,
      outcome: { rejected: { reason: "invalid_edtf", path: "facts[1].roles[65536].quote" } },
    },
  ],
  [
    "a missing owner path",
    "admit",
    "diagnostics",
    0,
    { ordinal: 1, kind: "declared_role_mismatch" },
  ],
  [
    "a null repair path",
    "admit",
    "diagnostics",
    1,
    { ordinal: 2, kind: "quote_normalized", path: null },
  ],
] as const)("rejects %s in a native receipt", (_label, stage, section, index, row) => {
  const bytes = readFileSync(join(corpusDir, "..", "write-receipt-inspect.bin"));
  const raw = fromCbor(bytes, true) as Map<string, unknown>;
  const rawInspect = raw.get("assertion_inspect") as Map<string, unknown>;
  const receipt = rawInspect.get("receipt") as Map<string, unknown>;
  const stageReceipt = receipt.get(stage) as Map<string, unknown>;
  const completed = stageReceipt.get("completed") as Map<string, unknown>;
  const rows = completed.get(section) as Map<string, unknown>;
  (rows.get("rows") as unknown[])[index] = row;
  expect(() => decodeMemoryInspectResponse(toCbor(raw))).toThrow();
});

it("decodes the user schema document and typed issue like the JSON mirrors", () => {
  const uploadName = "req_schema_upload_user_labels";
  const upload = decodeSchemaUpload(readBin(uploadName));
  const uploadMirror = readMirrorBody<{ schema_document: string }>(uploadName);
  expect(upload.schemaDocument).toBe(uploadMirror.schema_document);
  expect(upload.schemaDocument).toContain("define label_group instruments");
  expect(upload.scope).toBe(SchemaScope.Space);
  expect(upload.dryRun).toBe(false);

  const issueName = "resp_schema_upload_invalid_role";
  const refusal = decodeSchemaUploadResponse(readBin(issueName));
  const refusalMirror = readMirrorBody<{
    validation_errors: typeof refusal.validationErrors;
  }>(issueName);
  expect(refusal.schemaVersion).toBe(0);
  expect(refusal.validationErrors).toEqual(refusalMirror.validation_errors);
  expect(refusal.validationErrors).toMatchObject([
    { code: "InvalidRoleShape", line: 14, column: 22, length: 6, severity: 2 },
  ]);
});

it("decodes the complete schema progress corpus with exact integers from its JSON mirror", () => {
  const name = "resp_space_status_schema_rederivation";
  const { schemaRederivation } = decodeSpaceStatusResponse(readBin(name));
  const { schema_rederivation: mirror } = readMirrorBody<{
    schema_rederivation: {
      schema_generation_id: number[];
      examined: bigint;
      replaced: bigint | number;
      skipped: bigint | number;
    };
  }>(name);
  expect(schemaRederivation).toEqual({
    schemaGenerationId: Uint8Array.from(mirror.schema_generation_id),
    state: "complete",
    scanComplete: true,
    examined: mirror.examined,
    replaced: BigInt(mirror.replaced),
    skipped: BigInt(mirror.skipped),
    pending: 0n,
    failed: 0n,
  });
  expect(schemaRederivation.examined).toBeGreaterThan(2n ** 53n);
});

it.each([
  ["idle", false, 0n, 0n, 0n],
  ["complete", true, 0xffff_ffff_ffff_ffffn, 0xffff_ffff_ffff_fffdn, 2n],
] as const)(
  "round-trips native %s schema progress without rounding counters",
  (state, scanComplete, examined, replaced, skipped) => {
    const schemaGenerationId = Uint8Array.from({ length: 32 }, (_, i) => i);
    const progress = new Map<string, unknown>([
      ["schema_generation_id", schemaGenerationId],
      ["state", state],
      ["scan_complete", scanComplete],
      ["examined", examined],
      ["replaced", replaced],
      ["skipped", skipped],
      ["pending", 0],
      ["failed", 0],
    ]);
    const bytes = toCbor(
      new Map<string, unknown>([
        ["accepted_write_lsn", 7],
        ["settled_through_lsn", 7],
        ["settled", true],
        ["extraction_pending", 0],
        ["entity_resolution_pending", 0],
        ["statement_indexing_pending", 0],
        ["lexical_publication_pending", 0],
        ["statement_vectors_queued", 0],
        ["statement_vectors_in_flight", 0],
        ["auto_edges_pending", 0],
        ["temporal_edges_pending", 0],
        ["failed_writes", 0],
        ["first_failure", null],
        ["latest_failure", null],
        ["schema_rederivation", progress],
      ]),
    );
    const status = decodeSpaceStatusResponse(bytes);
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
    expectBytesEqual(encodeSpaceStatusResponse(status), bytes, state);
  },
);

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

const multihopVectors: Record<string, string> = JSON.parse(
  readFileSync(join(corpusDir, "..", "multihop-vectors.json"), "utf8"),
);

it.each(Object.entries(multihopVectors))("multihop native body %s", (name, vector) => {
  const bytes = Uint8Array.from(Buffer.from(vector, "hex"));
  if (name.startsWith("bad_req_")) {
    expect(() => decodeRecall(bytes)).toThrow();
  } else if (name.startsWith("bad_resp_inspect_")) {
    expect(() => decodeMemoryInspectResponse(bytes)).toThrow("invalid inspect page counts");
  } else if (name.startsWith("bad_resp_")) {
    expect(() => decodeRecallResponse(bytes)).toThrow();
  } else if (name.startsWith("req_")) {
    const request = decodeRecall(bytes);
    expect(request.eventOperator).toBeTruthy();
    expect(encodeRecall(request)).toEqual(bytes);
  } else if (name.startsWith("resp_inspect_")) {
    const response = decodeMemoryInspectResponse(bytes);
    expect(response.diagnostics?.occurrences?.rows[0]?.localId).toBe(3);
    expect(encodeMemoryInspectResponse(response)).toEqual(bytes);
  } else {
    const response = decodeRecallResponse(bytes);
    if (name === "resp_recall_multihop") {
      const trace = response.trace?.diagnostics.multihop;
      expect(trace?.identity.overlay?.frontier).toBe(79n);
      expect(trace?.hydration?.truncated).toBe(true);
    } else if (name === "resp_recall_multihop_hype") {
      const trace = response.trace?.diagnostics.multihop;
      const lane = trace?.lanes?.rows.find((row) => row.lane === "hype");
      expect(lane?.statementBucket).toBe("generated_questions");
      expect([lane?.work, lane?.consumed]).toEqual(["candidates", 2n]);
      const disposition = trace?.dispositions?.rows.find((row) => row.lane === "hype");
      expect(disposition?.admission).toEqual({ status: "admitted" });
      expect(disposition?.documentKind).toBe("generated_question");
      expect(trace?.ranks?.rows.some((row) => row.lane === "hype" && row.rawRank === 1)).toBe(true);
    } else {
      expect(response.eventResult).toBeTruthy();
    }
    expect(encodeRecallResponse(response)).toEqual(bytes);
  }
});


it("preserves opaque cursors for distinct inspect collections", () => {
  const request = decodeMemoryInspect(readBin("req_memory_inspect_page"));
  const view = decodeMemoryInspectResponse(readBin("resp_memory_inspect_page")).assertionInspect;
  expect(request.limit).toBe(2);
  expect(view?.assertions.next).toEqual(request.cursors?.assertions);
  if (view?.receipt?.compose.kind !== "completed") throw new Error("expected completed compose");
  expect(view.receipt.compose.outcomes.next).toEqual(request.cursors?.compose_outcomes);
  expect(view.receipt.compose.unused.next).toBeUndefined();
});

it.each([
  [WireErrorCode.InspectRowTooLarge, 0x0043, ErrorCategoryWire.Validation],
  [WireErrorCode.InvalidInspectCursor, 0x004f, ErrorCategoryWire.Validation],
  [WireErrorCode.StaleInspectCursor, 0x0067, ErrorCategoryWire.Conflict],
])("keeps the inspect error code %s and collection field", (code, number, category) => {
  expect(code).toBe(number);
  const error = {
    code, category, message: "inspect refused",
    details: { field: "cursors.assertions", expected: null, actual: null },
    retryAfterMs: null,
  };
  expect(decodeError(encodeError(error))).toEqual(error);
});

it.each([false, true])("follows every page of the chosen inspect collection (assertions = %s)", async (assertions) => {
  const prototype = decodeMemoryInspectResponse(readBin("resp_memory_inspect_page"));
  const envelope = {
    serverRequestId: 1n,
    receipt: { op: 0x28, serverRequestId: 1n, replayed: false, stagesUs: new Map(),
               totalUs: 0n, outcome: { kind: "ok" as const } },
  };
  const view = prototype.assertionInspect!;
  const row = view.assertions.rows[0]!;
  const receipt = view.receipt!;
  const member = assertions ? "assertions" : "compose_used";
  const cursors: unknown[] = [];
  const client = Object.create(BrainClient.prototype) as BrainClient;
  client.memoryInspect = vi.fn(async (request) => {
    const ordinal = cursors.length;
    expect(request.trace).toBe(true);
    expect(request.limit).toBe(1);
    cursors.push(request.cursors);
    const next = ordinal < 2 ? { next: new Uint8Array(52).fill(ordinal + 1) } : {};
    const unused = { rows: [], total: 0 };
    return {
      ...envelope,
      value: {
        ...prototype,
        assertionInspect: {
          assertions: { rows: [{ ...row, assertionId: { ...row.assertionId, ordinal } }], total: 3, ...next },
          receipt: { ...receipt, compose: {
            kind: "completed", used: { rows: [ordinal], total: 3, ...next }, unused, outcomes: unused,
          } },
        },
      },
    } satisfies Awaited<ReturnType<BrainClient["memoryInspect"]>>;
  });
  const rows = await client.memoryInspectAll({ memoryId: prototype.memoryId, limit: 1 }, member);
  expect(rows.map((row) => typeof row === "number" ? row : row.assertionId.ordinal)).toEqual([0, 1, 2]);
  expect(cursors).toEqual([undefined, { [member]: new Uint8Array(52).fill(1) }, { [member]: new Uint8Array(52).fill(2) }]);
});

it("refuses repeated inspect cursors before requesting another page", async () => {
  const prototype = decodeMemoryInspectResponse(readBin("resp_memory_inspect_page"));
  const envelope = {
    serverRequestId: 1n,
    receipt: { op: 0x28, serverRequestId: 1n, replayed: false, stagesUs: new Map(),
               totalUs: 0n, outcome: { kind: "ok" as const } },
  };
  const client = Object.create(BrainClient.prototype) as BrainClient;
  client.memoryInspect = vi.fn(async () => ({
    ...envelope,
    value: { ...prototype, assertionInspect: {
      ...prototype.assertionInspect!, assertions: { ...prototype.assertionInspect!.assertions, total: 3 },
    } },
  } satisfies Awaited<ReturnType<BrainClient["memoryInspect"]>>));
  await expect(client.memoryInspectAll({ memoryId: prototype.memoryId }, "assertions")).rejects.toThrow("no progress");
  expect(client.memoryInspect).toHaveBeenCalledTimes(2);
});
