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

import { BrainHttpClient, BrainHttpError } from "../../src/http/index.js";
import { parseJsonWithBigInts } from "../../src/http/json.js";
import {
  decodeRequest,
  decodeResponse,
  encodeRequest,
  encodeResponse,
} from "../../src/wire/envelope.js";
import { BrainClient } from "../../src/client.js";
import {
  admissionDiagnosticKinds,
  composeReasons,
  isDiagnosticPath,
  isFactFieldPath,
} from "../../src/assertion-receipt.js";
import { RecallBuilder } from "../../src/verbs.js";
import { CborError, CborFloat, fromCbor, toCbor } from "../../src/wire/cbor.js";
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
  LifecycleFailureCause,
  LifecycleStage,
  RecallDegradedWire,
  RecallTraceCoverage,
  RecallTraceReadStrategy,
  RecallTraceVectorPath,
  RecallTraceVectorRegime,
  recallAnswerFromFrames,
  decodeMemoryListResponse,
  decodeRecall,
  decodeRecallResponse,
  decodeRelationGetResponse,
  decodeRelationListFromResponse,
  decodeStatementGetResponse,
  decodeEntityResolveResponse,
  encodeEntityResolveResponse,
  decodeSchemaUpload,
  decodeSchemaUploadResponse,
  decodeForgetResponse,
  decodeMemoryHistory,
  decodeMemoryHistoryResponse,
  decodeMemoryRelated,
  decodeMemoryRelatedResponse,
  decodeMemorySupersede,
  decodeMemorySupersedeResponse,
  decodeReextractResponse,
  decodeRestoreResponse,
  decodeMemorySimilarResponse,
  decodeMemoryGetResponse,
  decodeMemorySimilar,
  decodeSessionGet,
  AnswerShapeWire,
  ShapeDispositionWire,
  decodeMemoryList,
  decodeSpaceStateResponse,
  decodeSubscriptionEvent,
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
  encodeEncode,
  encodeEncodeResponse,
  encodeError,
  encodeMemoryInspectResponse,
  encodeSubscriptionEvent,
  EventType,
  MemoryKindWire,
  MemoryListDir,
  MemoryListSort,
  encodeSchemaValidate,
  encodeSpaceStatusResponse,
  MAX_PARTICIPANTS,
  PremiseContradictionWire,
  PremiseStateWire,
  RecallHitFlags,
  SchemaScope,
  WireErrorCode,
  WantWire,
  type AssertionInspectRow,
  type AssertionInspectView,
  type AssertionQuantity,
  type CreatedAt,
  type RoleReferenceView,
  type MemoryInspectResponse,
  type PromotedAssertion,
  type SegmentSource,
  type SourceContext,
  recallTimeWindowRange,
  recallTimeWindowReference,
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
    sourceKind: null,
    creatorKind: null,
    participants: [],
    audienceGroup: null,
    onBehalfOf: null,
    organization: null,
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
  expect(items).toHaveLength(2);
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
    polarity: "positive",
    modality: "actual",
    recurrence: "single",
    identity: { symmetric: true, evidence: { count: 0, sources: [] } },
  });

  const { nodes, edges } = decodeGraphFetchResponse(readBin("resp_graph_fetch"));
  expect(nodes[0]).toMatchObject({ typeQname: "org:Person", entityKind: "person", state: null });
  expect(nodes[2]).toMatchObject({ kind: 1, typeQname: null, entityKind: null, state: 2 });
  expect(edges).toHaveLength(7);
  expect(edges[0]).toMatchObject({
    kind: 1,
    statement: { predicate: "brain:works_at--0a1b2c3d4e5f6071" },
  });
  expect(edges[2]).toMatchObject({
    kind: 0,
    polarity: "negative",
    modality: "scheduled",
    recurrence: "single",
  });
  expect(edges[2]?.statement ?? null).toBeNull();
  expect(edges[3]?.relation).toMatchObject({
    relationType: "brain:related_to",
    openLabel: { role: { slot: "qualifier", name: "project" }, predicate: 17 },
    evidence: { count: 3 },
  });
  expect(edges[3]?.relation?.evidence.sources).toHaveLength(2);
  expect(edges[3]?.relation?.evidence.sources[1]?.assertionId ?? null).toBeNull();
  expect(edges[4]).toMatchObject({ kind: 3 });
  expect(edges[4]?.polarity ?? null).toBeNull();
  expect(edges[4]?.modality ?? null).toBeNull();
});

it("names statement and relation endpoints by caption and reads source ids as packed u128", () => {
  const unknown = { name: null, kind: null };
  const { statement } = decodeStatementGetResponse(readBin("resp_statement_get"));
  expect(statement.subjectCaption).toEqual(unknown);
  expect(statement.objectCaption).toEqual(unknown);

  const { relation } = decodeRelationGetResponse(readBin("resp_relation_get"));
  expect(relation.fromCaption).toEqual(unknown);
  expect(relation.toCaption).toEqual(unknown);

  const open = decodeRelationGetResponse(readBin("resp_relation_get_open")).relation;
  expect(open.identity.evidence.sources).toEqual([{ memoryId: 33059591799037110662230n }]);
  for (const row of decodeRelationListFromResponse(readBin("resp_relation_list")).items) {
    for (const source of row.identity.evidence.sources) {
      expect(typeof source.memoryId).toBe("bigint");
    }
  }
  const { edges } = decodeGraphFetchResponse(readBin("resp_graph_fetch"));
  for (const source of edges[3]?.relation?.evidence.sources ?? []) {
    expect(typeof source.memoryId).toBe("bigint");
  }
});

it("round-trips the entity resolution and audit fields", () => {
  const bytes = readBin("resp_entity_resolve");
  const resolved = decodeEntityResolveResponse(bytes);
  expect(resolved).toMatchObject({
    tier: 2,
    resolvedEntity: new Uint8Array(16).fill(0x44),
    candidateIds: [],
    auditId: new Uint8Array(16),
  });
  expect(resolved.confidence).toBeCloseTo(0.95);
  expect(encodeEntityResolveResponse(resolved)).toEqual(bytes);
});

it("separates a transient compose failure from a permanent provider refusal", () => {
  const inspected = decodeMemoryInspectResponse(
    readFileSync(join(corpusDir, "..", "write-receipt-inspect.bin")),
  );
  const assertionInspect = inspected.assertionInspect;
  const receipt = assertionInspect?.receipt;
  if (assertionInspect == null || receipt == null) throw new Error("expected an inspect receipt");
  for (const reason of ["unavailable", "provider"] as const) {
    const failed: MemoryInspectResponse = {
      ...inspected,
      assertionInspect: {
        ...assertionInspect,
        receipt: { ...receipt, compose: { kind: "failed", reason } },
      },
    };
    const decoded = decodeMemoryInspectResponse(encodeMemoryInspectResponse(failed));
    expect(decoded.assertionInspect?.receipt?.compose).toEqual({ kind: "failed", reason });
  }
  const detectUnavailable: MemoryInspectResponse = {
    ...inspected,
    assertionInspect: {
      ...assertionInspect,
      receipt: {
        ...receipt,
        detect: { kind: "failed", reason: "unavailable" } as unknown as typeof receipt.detect,
      },
    },
  };
  expect(() =>
    decodeMemoryInspectResponse(encodeMemoryInspectResponse(detectUnavailable)),
  ).toThrow();
});

it("names how a quantity's amount bounds its value and reads a shared attribution", () => {
  const inspection = decodeMemoryInspectResponse(readBin("resp_memory_inspect"));
  const assertionInspect = inspection.assertionInspect;
  if (assertionInspect == null) throw new Error("expected assertion inspection");
  const row = assertionInspect.assertions.rows[0]!;
  for (const bound of ["exact", "approximate", "at_least", "at_most"] as const) {
    const quantity: AssertionQuantity = {
      value: { kind: "value", value: "3" },
      unit: { text: "doses", code: null },
      property: "count",
      of: null,
      bound,
      subsetOf: null,
      inferred: false,
      derived: false,
      spans: { value: { start: 9, end: 10 }, unit: null, of: null },
    };
    const changed: MemoryInspectResponse = {
      ...inspection,
      assertionInspect: {
        ...assertionInspect,
        assertions: {
          ...assertionInspect.assertions,
          rows: [
            {
              ...row,
              circumstances: [
                {
                  slot: "quantity",
                  value: { kind: "quantity", quantity },
                  citation: { kind: "span", span: { start: 9, end: 10 } },
                  schemaRole: null,
                  reference: null,
                },
              ],
              attribution: [{ agent: { kind: "creator" }, basis: "shared", span: null }],
            },
          ],
        },
      },
    };
    const bytes = encodeMemoryInspectResponse(changed);
    const decoded = decodeMemoryInspectResponse(bytes);
    const [filler] = decoded.assertionInspect!.assertions.rows[0]!.circumstances;
    expect(filler?.value).toEqual({ kind: "quantity", quantity });
    expect(decoded.assertionInspect!.assertions.rows[0]!.attribution[0]?.basis).toBe("shared");
    expect(encodeMemoryInspectResponse(decoded)).toEqual(bytes);
    const raw = fromCbor(bytes) as { assertion_inspect: { assertions: { rows: unknown[] } } };
    const rawRow = raw.assertion_inspect.assertions.rows[0] as {
      circumstances: { value: { quantity: Record<string, unknown> } }[];
    };
    expect(rawRow.circumstances[0]!.value.quantity.bound).toBe(bound);
    expect(rawRow.circumstances[0]!.value.quantity).not.toHaveProperty("approximate");
  }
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
      symmetric: false,
    },
    roles: [
      {
        slot: "subject",
        value: { kind: "entity", id: new Uint8Array(16).fill(0x44), text: "niraj" },
        citation: { kind: "span", span: { start: 0, end: 5 } },
        schemaRole: null,
        reference: {
          span: { start: 0, end: 5 },
          label: "named",
          resolution: { basis: "composer" },
        },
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
        opened: {
          rows: [
            {
              ordinal: 1,
              path: "facts[0].roles[0]",
              slot: "subject",
              label: "described",
              key: "description",
              words: "standby generator",
              cause: "no_identity",
            },
          ],
          total: 1,
          returned: 1,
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
    links: { total: 2n, truncated: false },
    artifact: { record: { memoryId, createdAt: civilMinute, ingestedAt } },
  });
  expect(inspection.assertionInspect).toEqual(assertionInspect);
  expectBytesEqual(encodeMemoryInspectResponse({ ...inspection, assertionInspect }), bytes, name);
});

it("an assertion filler's reference record and an asked modality round-trip", () => {
  const inspection = decodeMemoryInspectResponse(readBin("resp_memory_inspect"));
  const view = inspection.assertionInspect!;
  const row = view.assertions.rows[0]!;
  const references: (RoleReferenceView | null)[] = [
    null,
    {
      span: { start: 0, end: 5 },
      label: "speaker",
      resolution: { basis: "declared", agent: "audience_group" },
    },
    { span: null, label: "speaker_group", resolution: { basis: "generic" } },
    {
      span: { start: 0, end: 5 },
      label: "named",
      resolution: { basis: "identity", rule: "short_form" },
    },
    { span: { start: 0, end: 5 }, label: "pro_form", resolution: { basis: "composer" } },
  ];
  for (const reference of references) {
    const filler = { ...row.roles[0]!, reference };
    const changed = {
      ...inspection,
      assertionInspect: {
        ...view,
        assertions: {
          ...view.assertions,
          rows: [{ ...row, modality: "asked" as const, roles: [filler] }],
        },
      },
    };
    const decoded = decodeMemoryInspectResponse(encodeMemoryInspectResponse(changed));
    const decodedRow = decoded.assertionInspect!.assertions.rows[0]!;
    expect(decodedRow.modality).toBe("asked");
    expect(decodedRow.roles[0]!.reference).toEqual(reference);
  }
});

it("a filler with an unknown reference label is refused; one without a reference reads as null", () => {
  const raw = fromCbor(readBin("resp_memory_inspect"), true) as Map<string, unknown>;
  const filler = (() => {
    const find = (value: unknown): Map<string, unknown> | undefined => {
      if (value instanceof Map) {
        if (value.has("schema_role") && value.has("slot")) return value as Map<string, unknown>;
        for (const child of value.values()) {
          const found = find(child);
          if (found) return found;
        }
      } else if (Array.isArray(value)) {
        for (const child of value) {
          const found = find(child);
          if (found) return found;
        }
      }
      return undefined;
    };
    return find(raw)!;
  })();
  const reference = filler.get("reference") as Map<string, unknown>;
  reference.set("label", "listener");
  expect(() => decodeMemoryInspectResponse(toCbor(raw))).toThrow("unknown text enum variant");
  filler.delete("reference");
  const decoded = decodeMemoryInspectResponse(toCbor(raw));
  expect(decoded.assertionInspect!.assertions.rows[0]!.roles[0]!.reference).toBeNull();
});

it("retains the generation receipt for an empty assertion set when links are truncated", () => {
  const inspection = decodeMemoryInspectResponse(readBin("resp_memory_inspect_truncated"));
  expect(inspection).toMatchObject({
    links: { total: 517n, truncated: true },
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
            outcome: {
              kind: "rejected",
              reason: "malformed_time",
              path: "facts[1].time.value",
              detail: null,
            },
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
            explanation: {
              precision: "The quote only bounds the fact to the year.",
              anchor: null,
              reference: "said_at",
            },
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
    { ordinal: 2, outcome: { rejected: "malformed_time" } },
  ],
  [
    "the old path field",
    "compose",
    "outcomes",
    1,
    { ordinal: 2, outcome: "decoded", time_path: null },
  ],
  [
    "a refusal without its detail field",
    "compose",
    "outcomes",
    1,
    {
      ordinal: 2,
      outcome: { rejected: { reason: "malformed_time", path: "facts[1].time.value" } },
    },
  ],
  [
    "an out-of-range index",
    "compose",
    "outcomes",
    1,
    {
      ordinal: 2,
      outcome: {
        rejected: { reason: "malformed_time", path: "facts[1].roles[65536].quote", detail: null },
      },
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
  [
    "a null replaced-value path",
    "admit",
    "diagnostics",
    1,
    { ordinal: 2, kind: "replaced_value_denied", path: null },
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

it("names every second-hop path a traced recall reached", () => {
  const bytes = readBin("resp_recall_trace");
  const frame = decodeRecallResponse(bytes);
  const occurrence = frame.trace?.occurrence;
  if (occurrence === undefined) throw new Error("expected a trace");
  expect([occurrence.admissions, occurrence.reached]).toEqual([1, 3]);
  const { hop } = occurrence;
  expect([hop.reads, hop.hubsSkipped, hop.stepsRejectedByWitness]).toEqual([4, 0, 1]);
  expect(hop.paths).toHaveLength(1);
  const [path] = hop.paths;
  expect(path?.r1).toEqual(new Uint8Array(16).fill(7));
  expect(path?.entity).toEqual(new Uint8Array(16).fill(8));
  expect(path?.r2).toBeNull();
  expect(path?.target).toBe((path?.seed ?? 0n) + 1n);
  expect([path?.pathScore, path?.depth, path?.admitted]).toEqual([0.25, 2, true]);
  expect(Buffer.from(encodeRecallResponse(frame))).toEqual(Buffer.from(bytes));
});

it("reads a recall's statement relevance evidence, keeps it through a round trip and refuses it missing", () => {
  const raw = fromCbor(readBin("resp_recall_trace"), true) as Map<string, unknown>;
  const trace = raw.get("trace") as Map<string, unknown>;
  const diagnostics = trace.get("diagnostics") as Map<string, unknown>;
  const scale = (answering: number, other: number, floor: number | null) =>
    new Map<string, unknown>([
      ["answering", answering],
      ["other", other],
      ["floor", floor],
    ]);
  diagnostics.set(
    "relevance",
    new Map<string, unknown>([
      ["verdict", 1],
      ["memory_scale", null],
      ["question_scale", scale(1, 4, null)],
      ["statement_scale", scale(6, 14, 0.5)],
      [
        "hits",
        [
          new Map<string, unknown>([
            ["memory_id", 7n],
            ["cosine", 0.625],
            ["memory", 0.125],
            ["question_cosine", 0.6875],
            ["question", 0.25],
            ["statement_cosine", 0.75],
            ["statement", 0.625],
            ["terms", null],
            ["structured", false],
            ["confidence", 0.625],
          ]),
        ],
      ],
    ]),
  );
  const bytes = toCbor(raw);
  const relevance = decodeRecallResponse(bytes).trace?.diagnostics.relevance;
  expect(relevance?.statementScale).toEqual({ answering: 6, other: 14, floor: 0.5 });
  expect(relevance?.hits[0]?.statementCosine).toBe(0.75);
  expect(relevance?.hits[0]?.statement).toBe(0.625);
  const frame = decodeRecallResponse(bytes);
  expect(decodeRecallResponse(encodeRecallResponse(frame))).toEqual(frame);
  (diagnostics.get("relevance") as Map<string, unknown>).delete("statement_scale");
  expect(() => decodeRecallResponse(toCbor(raw))).toThrow();
});

it("reads a denied claim with negative polarity and refuses a claim without one", () => {
  const raw = fromCbor(readBin("resp_recall_contested"), true) as Map<string, unknown>;
  const claims = raw.get("claims") as Map<string, unknown>[];
  expect(decodeRecallResponse(toCbor(raw)).claims.map((c) => c.polarity)).toEqual([
    "positive",
    "positive",
  ]);
  claims[0]?.set("polarity", "negative");
  expect(decodeRecallResponse(toCbor(raw)).claims[0]?.polarity).toBe("negative");
  claims[0]?.delete("polarity");
  expect(() => decodeRecallResponse(toCbor(raw))).toThrow();
});

it("reads a repeating time with its rule and re-encodes it after the explanation", () => {
  const bytes = readFileSync(join(corpusDir, "..", "write-receipt-inspect.bin"));
  const raw = fromCbor(bytes, true) as Map<string, unknown>;
  const rows = (
    (raw.get("assertion_inspect") as Map<string, unknown>).get("assertions") as Map<string, unknown>
  ).get("rows") as Map<string, unknown>[];
  const [row] = rows;
  if (row === undefined) throw new Error("expected an assertion row");
  const [circumstance] = row.get("circumstances") as Map<string, unknown>[];
  if (circumstance === undefined) throw new Error("expected a time circumstance");
  const time = (circumstance.get("value") as Map<string, unknown>).get("time") as Map<
    string,
    unknown
  >;
  const onceTime = toCbor(time);
  const at = bytes.indexOf(onceTime);
  expect(at).toBeGreaterThanOrEqual(0);
  expect(bytes.indexOf(onceTime, at + 1)).toBe(-1);
  time.set("value", null);
  time.set("rule", "FREQ=MONTHLY;BYDAY=1MO");
  const repeating = Buffer.concat([
    bytes.subarray(0, at),
    toCbor(time),
    bytes.subarray(at + onceTime.length),
  ]);
  const inspected = decodeMemoryInspectResponse(repeating);
  expect(inspected.assertionInspect?.assertions.rows[0]).toMatchObject({
    circumstances: [
      { value: { kind: "time", time: { value: null, rule: "FREQ=MONTHLY;BYDAY=1MO" } } },
    ],
  });
  expectBytesEqual(encodeMemoryInspectResponse(inspected), repeating, "repeating time");

  time.delete("rule");
  const once = decodeMemoryInspectResponse(toCbor(raw));
  const filler = once.assertionInspect?.assertions.rows[0]?.circumstances[0];
  expect(filler?.value.kind === "time" && "rule" in filler.value.time).toBe(false);

  time.set("rule", 5);
  expect(() => decodeMemoryInspectResponse(toCbor(raw))).toThrow();
});

it("reports both recurrence repairs at a required time path", () => {
  expect(admissionDiagnosticKinds).toEqual(
    expect.arrayContaining(["time_invalid_recurrence", "time_recurring_point"]),
  );
  expect(isDiagnosticPath("time_invalid_recurrence", "facts[1].time.value")).toBe(true);
  expect(isDiagnosticPath("time_recurring_point", "facts[1].value_time.value")).toBe(true);
  expect(isDiagnosticPath("time_invalid_recurrence", null)).toBe(false);
  expect(isDiagnosticPath("time_recurring_point", null)).toBe(false);
});

it("names an unsourced denial among compose refusals", () => {
  expect(composeReasons).toContain("unsourced_denial");
});

it("refuses a speech act at its path and reports an ignored agent designation at the role name", () => {
  expect(composeReasons).toContain("speech_act");
  expect(admissionDiagnosticKinds).toContain("agent_designation_ignored");
  expect(admissionDiagnosticKinds).not.toContain("unresolved_reference");
  expect(isFactFieldPath("facts[0].speech_act")).toBe(true);
  expect(isDiagnosticPath("agent_designation_ignored", "facts[1].roles[0].name")).toBe(true);
  expect(isDiagnosticPath("agent_designation_ignored", null)).toBe(false);
});

it.each(["same_as_malformed", "same_as_no_entity"] as const)(
  "reports the dropped same-as claim %s at the role's same_as and refuses it without a path",
  (kind) => {
    // Ops ticket "db-7, which ops call Bluebird": the claim is dropped.
    const withDiagnostic = (path: string | null): Uint8Array => {
      const bytes = readFileSync(join(corpusDir, "..", "write-receipt-inspect.bin"));
      const raw = fromCbor(bytes, true) as Map<string, unknown>;
      const receipt = (raw.get("assertion_inspect") as Map<string, unknown>).get("receipt") as Map<
        string,
        unknown
      >;
      const admit = (receipt.get("admit") as Map<string, unknown>).get("completed") as Map<
        string,
        unknown
      >;
      const rows = (admit.get("diagnostics") as Map<string, unknown>).get("rows") as Map<
        string,
        unknown
      >[];
      rows[0]!.set("kind", kind).set("path", path);
      return toCbor(raw);
    };
    expect(admissionDiagnosticKinds).toContain(kind);
    const bytes = withDiagnostic("facts[0].roles[1].same_as");
    const decoded = decodeMemoryInspectResponse(bytes);
    const admit = decoded.assertionInspect?.receipt?.admit;
    if (admit?.kind !== "completed") throw new Error("expected a completed admission receipt");
    expect(admit.diagnostics.rows[0]).toEqual({
      ordinal: 1,
      kind,
      path: "facts[0].roles[1].same_as",
    });
    expectBytesEqual(encodeMemoryInspectResponse(decoded), bytes, kind);
    expect(() => decodeMemoryInspectResponse(withDiagnostic(null))).toThrow(
      "invalid admission diagnostic path",
    );
  },
);

it("decodes a fact refused as a self relation as a dropped admission and refuses an unknown reason", () => {
  // Ledger "Halvorsen Freight invoiced Halvorsen Freight", both roles citing
  // the first mention: the fact is dropped as a self relation.
  const withDropReason = (reason: unknown): Uint8Array => {
    const bytes = readFileSync(join(corpusDir, "..", "write-receipt-inspect.bin"));
    const raw = fromCbor(bytes, true) as Map<string, unknown>;
    const receipt = (raw.get("assertion_inspect") as Map<string, unknown>).get("receipt") as Map<
      string,
      unknown
    >;
    const admit = (receipt.get("admit") as Map<string, unknown>).get("completed") as Map<
      string,
      unknown
    >;
    const rows = (admit.get("outcomes") as Map<string, unknown>).get("rows") as Map<
      string,
      unknown
    >[];
    rows[0]!.set("disposition", new Map([["dropped", reason]]));
    return toCbor(raw);
  };
  const bytes = withDropReason("self_relation");
  const decoded = decodeMemoryInspectResponse(bytes);
  const admit = decoded.assertionInspect?.receipt?.admit;
  if (admit?.kind !== "completed") throw new Error("expected a completed admission receipt");
  expect(admit.outcomes.rows[0]?.disposition).toEqual({ kind: "dropped", reason: "self_relation" });
  expectBytesEqual(encodeMemoryInspectResponse(decoded), bytes, "self_relation drop");
  for (const unknown of ["self_reference", "SelfRelation", ""]) {
    expect(() => decodeMemoryInspectResponse(withDropReason(unknown))).toThrow(
      "unknown text enum variant",
    );
  }
  expect(() => decodeMemoryInspectResponse(withDropReason(13))).toThrow(CborError);
});

it("locates a role's same_as claim and refuses one outside a role", () => {
  expect(isFactFieldPath("facts[2].roles[1].same_as")).toBe(true);
  expect(isFactFieldPath("facts[511].roles[65535].same_as")).toBe(true);
  expect(isFactFieldPath("facts[0].same_as")).toBe(false);
  expect(isFactFieldPath("facts[0].circumstances[0].same_as")).toBe(false);
  expect(isFactFieldPath("facts[0].roles[0].holder.same_as")).toBe(false);
});

it("locates a role's description and refuses a description outside a role", () => {
  expect(isFactFieldPath("facts[0].roles[0].description")).toBe(true);
  expect(isFactFieldPath("facts[511].roles[65535].description")).toBe(true);
  expect(isFactFieldPath("facts[0].description")).toBe(false);
  expect(isFactFieldPath("facts[0].circumstances[0].description")).toBe(false);
});

function inspectReceiptWithComposePath(path: string): Uint8Array {
  const bytes = readFileSync(join(corpusDir, "..", "write-receipt-inspect.bin"));
  const raw = fromCbor(bytes, true) as Map<string, unknown>;
  const rawInspect = raw.get("assertion_inspect") as Map<string, unknown>;
  const receipt = rawInspect.get("receipt") as Map<string, unknown>;
  const compose = receipt.get("compose") as Map<string, unknown>;
  const completed = compose.get("completed") as Map<string, unknown>;
  const outcomes = completed.get("outcomes") as Map<string, unknown>;
  const rows = outcomes.get("rows") as Map<string, unknown>[];
  const outcome = rows[1]!.get("outcome") as Map<string, unknown>;
  const rejected = outcome.get("rejected") as Map<string, unknown>;
  rejected.set("path", path);
  return toCbor(raw);
}

it.each([
  "facts[0].property.known",
  "facts[0].predicate.symmetric",
  "facts[0].predicate.text",
  "facts[0].holding",
  "facts[0].time.rule",
  "facts[0].time.approximate",
  "facts[0].value_time.precision",
  "facts[0].value_time.rule",
  "facts[0].value_time.approximate",
  "facts[0].roles[2].name",
  "facts[0].roles[2].description",
  "facts[0].roles[2].kind",
  "facts[0].roles[2].holder",
  "facts[0].roles[2].class",
  "facts[0].roles[2].quantity",
  "facts[0].roles[2].flag",
  "facts[511].circumstances[65535].quantity",
])("accepts the engine compose path %s in an inspect receipt", (path) => {
  const bytes = inspectReceiptWithComposePath(path);
  const inspected = decodeMemoryInspectResponse(bytes);
  const compose = inspected.assertionInspect?.receipt?.compose;
  if (compose?.kind !== "completed") throw new Error("expected completed compose");
  expect(compose.outcomes.rows[1]?.outcome).toEqual({
    kind: "rejected",
    reason: "malformed_time",
    path,
    detail: null,
  });
  expectBytesEqual(encodeMemoryInspectResponse(inspected), bytes, path);
});

it.each([
  "facts[512].holding",
  "facts[00].holding",
  "facts[0].holding.kind",
  "facts[0].value_time.anchor",
  "facts[0].roles[02].holder",
  "facts[0].roles[65536].quantity",
  "facts[0].roles.quantity",
  "facts[0].circumstances[0].holder",
  "facts[0].predicate[0].text",
  "facts[0].holding\n",
  "facts[０].holding",
])("rejects the invalid compose path %s in an inspect receipt", (path) => {
  expect(() => decodeMemoryInspectResponse(inspectReceiptWithComposePath(path))).toThrow(
    "invalid compose fact field path",
  );
});

it("round-trips a declared utterance and omits an undeclared one", () => {
  const declared: SourceContext = {
    creator: "HR",
    lang: "en",
    sourceKind: "document",
    creatorKind: "service",
    participants: ["HR", "Li"],
    audienceGroup: "employees",
    onBehalfOf: "Acme board",
    organization: "Acme",
  };
  const request = { text: "We require badges", sessionId: 1n, txnId: null };
  const decoded = decodeEncode(encodeEncode({ ...request, sourceContext: declared }));
  expect(decoded.sourceContext).toMatchObject(declared);
  const raw = fromCbor(encodeEncode({ ...request, sourceContext: { lang: "en" } }), true) as Map<
    string,
    unknown
  >;
  const context = raw.get("source_context") as Map<string, unknown>;
  for (const key of ["source_kind", "creator_kind", "participants", "organization"]) {
    expect(context.has(key)).toBe(false);
  }
});

it("refuses a 65th participant and an unknown kind in a source context", () => {
  const request = { text: "x", sessionId: 1n, txnId: null };
  const names = Array.from({ length: MAX_PARTICIPANTS + 1 }, (_, i) => `p${i}`);
  const withContext = (patch: (context: Map<string, unknown>) => void) => {
    const raw = fromCbor(encodeEncode({ ...request, sourceContext: {} }), true) as Map<
      string,
      unknown
    >;
    patch(raw.get("source_context") as Map<string, unknown>);
    return () => decodeEncode(toCbor(raw));
  };
  expect(withContext((c) => c.set("participants", names.slice(1)))).not.toThrow();
  expect(withContext((c) => c.set("participants", names))).toThrow();
  expect(withContext((c) => c.set("source_kind", "diary"))).toThrow();
  expect(withContext((c) => c.set("creator_kind", "robot"))).toThrow();
});

it("decodes a recall premise by entity id", () => {
  const raw = fromCbor(readBin("resp_recall_contested"), true) as Map<string, unknown>;
  expect(decodeRecallResponse(toCbor(raw)).premise).toBeNull();
  raw.set(
    "premise",
    new Map<string, unknown>([
      ["state", 2],
      ["asked", [new Uint8Array(16).fill(0x11)]],
      ["found", [new Uint8Array(16).fill(0x22)]],
      ["contradiction", 1],
      ["claims", []],
      ["memories", []],
    ]),
  );
  const premise = decodeRecallResponse(toCbor(raw)).premise;
  expect(premise?.state).toBe(PremiseStateWire.Contradicted);
  expect(premise?.asked).toEqual([new Uint8Array(16).fill(0x11)]);
  expect(premise?.found).toEqual([new Uint8Array(16).fill(0x22)]);
  expect(premise?.contradiction).toBe(PremiseContradictionWire.OtherSubject);
});

it("decodes a contested premise as state four; its hits carry bit four", () => {
  const raw = fromCbor(readBin("resp_recall_contested"), true) as Map<string, unknown>;
  raw.set(
    "premise",
    new Map<string, unknown>([
      ["state", 4],
      ["asked", [new Uint8Array(16).fill(0x11)]],
      ["found", [new Uint8Array(16).fill(0x11)]],
      ["claims", []],
      ["memories", []],
    ]),
  );
  expect(decodeRecallResponse(toCbor(raw)).premise?.state).toBe(PremiseStateWire.Contested);
  expect([RecallHitFlags.Stale, RecallHitFlags.Contested]).toEqual([0x08, 0x10]);
});

function rawAttachments(rows: [string, string][]): Map<string, unknown>[] {
  return rows.map(
    ([text, mediaType]) =>
      new Map<string, unknown>([
        ["text", text],
        ["media_type", mediaType],
      ]),
  );
}

it("decodes a recall hit's and its turns' attachments in the order supplied", () => {
  const raw = fromCbor(readBin("resp_recall"), true) as Map<string, unknown>;
  const hit = (raw.get("memories") as Map<string, unknown>[])[0]!;
  hit.set(
    "attachments",
    rawAttachments([
      ["a red kite over the beach", "image/jpeg"],
      ["ticket stub", "image/png"],
    ]),
  );
  const turn = (hit.get("exchange") as Map<string, unknown>[])[0]!;
  turn.set("attachments", rawAttachments([["the agenda", "application/pdf"]]));

  const frame = decodeRecallResponse(toCbor(raw));
  const decoded = frame.memories[0]!;
  expect(decoded.attachments).toEqual([
    { text: "a red kite over the beach", mediaType: "image/jpeg" },
    { text: "ticket stub", mediaType: "image/png" },
  ]);
  const [before, matched] = decoded.exchange;
  expect(before?.attachments).toEqual([{ text: "the agenda", mediaType: "application/pdf" }]);
  expect(matched?.attachments).toEqual([]);
  expect(decodeRecallResponse(encodeRecallResponse(frame))).toEqual(frame);
});

it("decodes a recall hit without attachments as empty and re-encodes it without the key", () => {
  const frame = decodeRecallResponse(readBin("resp_recall"));
  const hit = frame.memories[0]!;
  expect(hit.attachments).toEqual([]);
  for (const turn of hit.exchange) expect(turn.attachments).toEqual([]);

  const encoded = fromCbor(encodeRecallResponse(frame), true) as Map<string, unknown>;
  const rawHit = (encoded.get("memories") as Map<string, unknown>[])[0]!;
  expect(rawHit.has("attachments")).toBe(false);
  for (const turn of rawHit.get("exchange") as Map<string, unknown>[]) {
    expect(turn.has("attachments")).toBe(false);
  }
});

it("local recall wire preserves sparse and checked selectors", () => {
  const request = new RecallBuilder("scope membership").build();
  const raw = encodeRecall(request);
  const payload = fromCbor(raw, true) as Map<string, unknown>;
  expect(payload.has("want")).toBe(false);
  expect(decodeRecall(raw).want).toBeNull();

  const selected = new RecallBuilder("scope membership").want(WantWire.CheckedCount).build();
  const rawSelected = encodeRecall(selected);
  expect((fromCbor(rawSelected, true) as Map<string, unknown>).get("want")).toBe(6);
  expect(decodeRecall(rawSelected).want).toBe(WantWire.CheckedCount);

  payload.set("want", 7);
  expect(() => decodeRecall(toCbor(payload))).toThrow("unknown enum discriminant: 7");
});

it("checked recall SDK retains exact counts and sources from the final frame", () => {
  const request = new RecallBuilder("scope membership").want(WantWire.CheckedCount).build();
  expect(decodeRecall(encodeRecall(request)).want).toBe(6);

  const first = { ...decodeRecallResponse(readBin("resp_recall")), isFinal: false };
  const source = (1n << 100n) | 0x1234n;
  const count = (1n << 54n) | 1n;
  const encoded = encodeRecallResponse({
    ...first,
    isFinal: true,
    checkedAnswer: { status: "count", count, sources: [source] },
  });
  const final = decodeRecallResponse(encoded);
  expect(final.checkedAnswer).toEqual({ status: "count", count, sources: [source] });
  expect(encodeRecallResponse(final)).toEqual(encoded);
  expect(recallAnswerFromFrames([first, final]).checkedAnswer).toEqual(final.checkedAnswer);
  expect(recallAnswerFromFrames([first]).checkedAnswer).toBeNull();
  expect(
    (fromCbor(encodeRecallResponse(first), true) as Map<string, unknown>).has("checked_answer"),
  ).toBe(false);

  const list = decodeRecallResponse(
    encodeRecallResponse({
      ...final,
      checkedAnswer: {
        status: "list",
        rows: [{ value: { kind: "boolean", value: true }, sources: [source] }],
      },
    }),
  );
  expect(list.checkedAnswer).toEqual({
    status: "list",
    rows: [{ value: { kind: "boolean", value: true }, sources: [source] }],
  });
  const incomplete = decodeRecallResponse(
    encodeRecallResponse({
      ...final,
      checkedAnswer: { status: "incomplete", reason: "page_budget" },
    }),
  );
  expect(incomplete.checkedAnswer).toEqual({ status: "incomplete", reason: "page_budget" });

  const raw = fromCbor(encoded, true) as Map<string, unknown>;
  const result = raw.get("checked_answer") as Map<string, unknown>;
  result.set("sources", new Array<bigint>(11).fill(source));
  expect(() => decodeRecallResponse(toCbor(raw))).toThrow(CborError);
  expect(() => encodeRecallResponse({ ...final, isFinal: false })).toThrow(/final non-event/);
});

it("reports a replaced value kept denied at the fact's polarity", () => {
  const bytes = readFileSync(join(corpusDir, "..", "write-receipt-inspect.bin"));
  const raw = fromCbor(bytes, true) as Map<string, unknown>;
  const rawInspect = raw.get("assertion_inspect") as Map<string, unknown>;
  const rawReceipt = rawInspect.get("receipt") as Map<string, unknown>;
  const admit = (rawReceipt.get("admit") as Map<string, unknown>).get("completed") as Map<
    string,
    unknown
  >;
  const rows = (admit.get("diagnostics") as Map<string, unknown>).get("rows") as unknown[];
  rows[1] = new Map<string, unknown>([
    ["ordinal", 2],
    ["kind", "replaced_value_denied"],
    ["path", "facts[1].polarity"],
  ]);
  const receipt = decodeMemoryInspectResponse(toCbor(raw)).assertionInspect?.receipt;
  if (receipt?.admit.kind !== "completed") throw new Error("expected a completed admission");
  expect(receipt.admit.diagnostics.rows[1]).toEqual({
    ordinal: 2,
    kind: "replaced_value_denied",
    path: "facts[1].polarity",
  });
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
        ["quiescent", true],
        ["embedding_pending", 0],
        ["extraction_pending", 0],
        ["entity_resolution_pending", 0],
        ["statement_indexing_pending", 0],
        ["lexical_publication_pending", 0],
        ["statement_vectors_queued", 0],
        ["statement_vectors_in_flight", 0],
        ["links_pending", 0],
        ["auto_edges_pending", 0],
        ["temporal_edges_pending", 0],
        ["consolidation_pending", 0],
        ["failed_writes", 0],
        ["open_references", 0],
        ["ambiguous_references", 0],
        ["unkeyed_references", 0],
        ["refused_facts", 0],
        ["first_failure", null],
        ["latest_failure", null],
        ["schema_rederivation", progress],
        ["processing_lag", 0],
        ["processing_lag_budget", 1024],
      ]),
    );
    const status = decodeSpaceStatusResponse(bytes);
    expect(status).toMatchObject({
      settled: true,
      quiescent: true,
      acceptedWriteLsn: 7n,
      settledThroughLsn: 7n,
    });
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

type Count = number | bigint;

function quietStatus(counts: [Count, Count, Count, Count]) {
  return new Map<string, unknown>([
    ["accepted_write_lsn", 7],
    ["settled_through_lsn", 7],
    ["settled", true],
    ["quiescent", true],
    ["embedding_pending", 0],
    ["extraction_pending", 0],
    ["entity_resolution_pending", 0],
    ["statement_indexing_pending", 0],
    ["lexical_publication_pending", 0],
    ["statement_vectors_queued", 0],
    ["statement_vectors_in_flight", 0],
    ["links_pending", 0],
    ["auto_edges_pending", 0],
    ["temporal_edges_pending", 0],
    ["consolidation_pending", 0],
    ["failed_writes", 0],
    ["open_references", counts[0]],
    ["ambiguous_references", counts[1]],
    ["unkeyed_references", counts[2]],
    ["refused_facts", counts[3]],
    ["first_failure", null],
    ["latest_failure", null],
    [
      "schema_rederivation",
      new Map<string, unknown>([
        ["schema_generation_id", new Uint8Array(32)],
        ["state", "idle"],
        ["scan_complete", false],
        ["examined", 0],
        ["replaced", 0],
        ["skipped", 0],
        ["pending", 0],
        ["failed", 0],
      ]),
    ],
    ["processing_lag", 0],
    ["processing_lag_budget", 1024],
  ]);
}

it("native space status carries open, ambiguous and unkeyed references and refused facts as unsigned counts", () => {
  const bytes = toCbor(quietStatus([0xffff_ffff_ffff_ffffn, 1n << 32n, 1n << 33n, 24]));
  const status = decodeSpaceStatusResponse(bytes);
  expect(status).toMatchObject({
    openReferences: 0xffff_ffff_ffff_ffffn,
    ambiguousReferences: 1n << 32n,
    unkeyedReferences: 1n << 33n,
    refusedFacts: 24n,
    failedWrites: 0n,
  });
  expectBytesEqual(encodeSpaceStatusResponse(status), bytes, "resolution counts");
});

it("open, ambiguous and unkeyed references and refused facts leave a space settled and quiescent", () => {
  const status = decodeSpaceStatusResponse(toCbor(quietStatus([3, 2, 5, 1])));
  expect([status.settled, status.quiescent]).toEqual([true, true]);
  expect([
    status.openReferences,
    status.ambiguousReferences,
    status.unkeyedReferences,
    status.refusedFacts,
  ]).toEqual([3n, 2n, 5n, 1n]);
});

it.each(["open_references", "ambiguous_references", "unkeyed_references", "refused_facts"])(
  "refuses a native space status without %s",
  (name) => {
    const status = quietStatus([0, 0, 0, 0]);
    status.delete(name);
    expect(() => decodeSpaceStatusResponse(toCbor(status))).toThrow(`missing field: ${name}`);
  },
);

it.each([["3"], [-1], [3.5], [null], [true]])(
  "refuses a native space status whose unkeyed_references is %j",
  (value) => {
    const status = quietStatus([0, 0, 0, 0]);
    status.set("unkeyed_references", value);
    expect(() => decodeSpaceStatusResponse(toCbor(status))).toThrow();
  },
);

it("resp_space_status pins the resolution counts the engine reports", () => {
  expect(decodeSpaceStatusResponse(readBin("resp_space_status"))).toMatchObject({
    failedWrites: 2n,
    openReferences: 5n,
    ambiguousReferences: 1n,
    unkeyedReferences: 3n,
    refusedFacts: 4n,
  });
});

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

it("preserves the deadline in the request envelope", () => {
  const body = Uint8Array.of(0xa0);
  const payload = (timeout: unknown) =>
    Buffer.concat([toCbor(new Map(timeout === undefined ? [] : [["timeout_ms", timeout]])), body]);

  for (const timeout of [undefined, null, 1500, 1, 2 ** 32 - 1]) {
    const { options, body: remaining } = decodeRequest(payload(timeout));
    expectBytesEqual(remaining, body, "request body");
    expect(options.timeoutMs).toBe(timeout ?? undefined);
    expectBytesEqual(
      encodeRequest(Opcode.RecallReq, remaining, options),
      payload(timeout ?? undefined),
      "request envelope",
    );
  }

  expectBytesEqual(encodeRequest(Opcode.RecallReq, body, {}), payload(undefined), "no deadline");
  expectBytesEqual(
    encodeRequest(Opcode.RecallReq, body, { timeoutMs: 1500 }),
    payload(1500),
    "caller deadline",
  );
  for (const invalid of [0, 2 ** 32, -1, 1.5, true, "1500"]) {
    const input = payload(invalid);
    expect(() => decodeRequest(input)).toThrow(CborError);
  }
  for (const invalid of [0, 2 ** 32, -1, 1.5, true, "1500", null, NaN, Infinity]) {
    expect(() => encodeRequest(Opcode.RecallReq, body, { timeoutMs: invalid as number })).toThrow(
      CborError,
    );
  }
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
    const result = response.eventResult;
    if (name === "resp_event_count_18446744073709551615" && result?.status === "complete_count") {
      expect(result.witnesses[1]?.memoryId).toBe(0x01010101010101010101010101010101n);
    } else if (name === "resp_event_page" && result?.status === "complete_page") {
      expect(result.values[0]?.witnesses[0]?.memoryId).toBe(0x7002a00000000123456n);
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
    code,
    category,
    message: "inspect refused",
    details: { field: "cursors.assertions", expected: null, actual: null },
    retryAfterMs: null,
  };
  expect(decodeError(encodeError(error))).toEqual(error);
});

it.each([false, true])(
  "follows every page of the chosen inspect collection (assertions = %s)",
  async (assertions) => {
    const prototype = decodeMemoryInspectResponse(readBin("resp_memory_inspect_page"));
    const envelope = {
      serverRequestId: 1n,
      receipt: {
        op: 0x28,
        serverRequestId: 1n,
        replayed: false,
        stagesUs: new Map(),
        totalUs: 0n,
        outcome: { kind: "ok" as const },
      },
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
            assertions: {
              rows: [{ ...row, assertionId: { ...row.assertionId, ordinal } }],
              total: 3,
              ...next,
            },
            receipt: {
              ...receipt,
              compose: {
                kind: "completed",
                used: { rows: [ordinal], total: 3, ...next },
                unused,
                outcomes: unused,
                opened: { rows: [], total: 0, returned: 0 },
              },
            },
          },
        },
      } satisfies Awaited<ReturnType<BrainClient["memoryInspect"]>>;
    });
    const rows = await client.memoryInspectAll({ memoryId: prototype.memoryId, limit: 1 }, member);
    expect(
      rows.map((listed) => (typeof listed === "number" ? listed : listed.assertionId.ordinal)),
    ).toEqual([0, 1, 2]);
    expect(cursors).toEqual([
      undefined,
      { [member]: new Uint8Array(52).fill(1) },
      { [member]: new Uint8Array(52).fill(2) },
    ]);
  },
);

it("refuses repeated inspect cursors before requesting another page", async () => {
  const prototype = decodeMemoryInspectResponse(readBin("resp_memory_inspect_page"));
  const envelope = {
    serverRequestId: 1n,
    receipt: {
      op: 0x28,
      serverRequestId: 1n,
      replayed: false,
      stagesUs: new Map(),
      totalUs: 0n,
      outcome: { kind: "ok" as const },
    },
  };
  const client = Object.create(BrainClient.prototype) as BrainClient;
  client.memoryInspect = vi.fn(
    async () =>
      ({
        ...envelope,
        value: {
          ...prototype,
          assertionInspect: {
            ...prototype.assertionInspect!,
            assertions: { ...prototype.assertionInspect!.assertions, total: 3 },
          },
        },
      }) satisfies Awaited<ReturnType<BrainClient["memoryInspect"]>>,
  );
  await expect(
    client.memoryInspectAll({ memoryId: prototype.memoryId }, "assertions"),
  ).rejects.toThrow("no progress");
  expect(client.memoryInspect).toHaveBeenCalledTimes(2);
});

function fixtureCbor(value: Record<string, unknown>): Uint8Array {
  function asCborValue(item: unknown): unknown {
    if (Array.isArray(item)) return item.map(asCborValue);
    if (
      item != null &&
      typeof item === "object" &&
      !(item instanceof Uint8Array) &&
      !(item instanceof CborFloat)
    ) {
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

  it("a halted write names its failure and the detail reports it halted", () => {
    const halted = decodeSubscriptionEvent(readBin("resp_memory_halted_event"));
    expect(halted.journal).toMatchObject({
      type: "lifecycle",
      data: {
        state: {
          state: "halted",
          stage: LifecycleStage.Extraction,
          cause: LifecycleFailureCause.RetryExhausted,
        },
      },
    });
    expect(decodeMemoryGetResponse(readBin("resp_memory_get")).pipeline).toMatchObject({
      state: "exact",
      value: { settled: false, halted: true },
    });
  });

  it("a recall read without the semantic lane says so", () => {
    expect(decodeRecallResponse(readBin("resp_recall_semantic_unavailable")).degraded).toBe(
      RecallDegradedWire.SemanticUnavailable,
    );
    expect(decodeRecallResponse(readBin("resp_recall_empty"))).not.toHaveProperty("degraded");
    expect(decodeError(readBin("resp_error_vector_space_mismatch"))).toMatchObject({
      code: WireErrorCode.VectorSpaceMismatch,
      category: ErrorCategoryWire.OperatorIntervention,
    });
  });

  it("a recall whose semantic lane read part of the space says how", () => {
    expect(decodeRecallResponse(readBin("resp_recall_semantic_partial")).degraded).toBe(
      RecallDegradedWire.SemanticPartial,
    );
    expect(decodeRecallResponse(readBin("resp_recall_semantic_approximate")).degraded).toBe(
      RecallDegradedWire.SemanticApproximate,
    );
  });

  it("a recall whose slot binding stopped at its share says slots partial", () => {
    expect(decodeRecallResponse(readBin("resp_recall_slots_partial")).degraded).toBe(
      RecallDegradedWire.SlotsPartial,
    );
  });

  it("a traced space read reports its planned path beside what ran", () => {
    const frame = decodeRecallResponse(readBin("resp_recall_trace_space_reads"));
    expect(frame.degraded).toBe(RecallDegradedWire.SemanticPartial);
    const [probe, bounded] = frame.trace!.spaceReads;
    expect(frame.trace!.spaceReads).toHaveLength(2);
    expect(probe).toMatchObject({
      strategy: RecallTraceReadStrategy.ResidentHnsw,
      coverage: RecallTraceCoverage.Covered,
      rowsVisited: 96n,
      planned: {
        path: RecallTraceVectorPath.Ann,
        regime: RecallTraceVectorRegime.Deepened,
        ef: 64,
        rows: 9_000n,
        estimateMicros: 700n,
        shareMicros: 2_000n,
        indexWanted: false,
      },
    });
    expect(bounded).toMatchObject({
      strategy: RecallTraceReadStrategy.Rescore,
      coverage: RecallTraceCoverage.Behind,
      rowsVisited: 3_100n,
      rowsScored: 3_096n,
      planned: {
        path: RecallTraceVectorPath.ExactBounded,
        regime: RecallTraceVectorRegime.Unfiltered,
        ef: null,
        indexWanted: true,
      },
    });
  });

  it("a recall answer says which part of the read it ran without", () => {
    const degraded = decodeRecallResponse(readBin("resp_recall_semantic_unavailable"));
    const whole = decodeRecallResponse(readBin("resp_recall_empty"));
    expect(recallAnswerFromFrames([whole, degraded]).degraded).toBe(
      RecallDegradedWire.SemanticUnavailable,
    );
    expect(recallAnswerFromFrames([whole]).degraded).toBeNull();
    expect(recallAnswerFromFrames([]).degraded).toBeNull();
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

  it("decodes a live-feed loss notice with its cursor and missed count", () => {
    // One `live_lagged` notice under event type 35 reports live business events
    // lost: the journal cursor already reached and the missed count, no memory id.
    const bytes = readBin("resp_memory_live_lagged_event");
    const event = decodeSubscriptionEvent(bytes);
    expect(event.eventType).toBe(EventType.Lagged);
    expect(event).not.toHaveProperty("memoryId");
    expect(event.journal).toEqual({
      type: "live_lagged",
      data: { cursor: { generation: new Uint8Array(16).fill(34), position: 42n }, missed: 7n },
    });
    expect(encodeSubscriptionEvent(event)).toEqual(bytes);

    // A `lagged` tag is a journal-retention gap and cannot carry these fields.
    const retagged = fromCbor(bytes, true) as Map<string, unknown>;
    (retagged.get("journal") as Map<string, unknown>).set("type", "lagged");
    expect(() => decodeSubscriptionEvent(toCbor(retagged))).toThrow(CborError);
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
              sessionId: 1n,
              sourceContext: decodeMemorySupersede(readBin("req_memory_supersede")).sourceContext!,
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
      ingested_at: 42,
      salience_now: 0.5,
      salience_initial: new CborFloat(1),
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
          halted: false,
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
      claims: [],
      matched_question: {
        ordinal: 3,
        source: "hyde",
        text: "When is the launch?",
        answer_range: { start: 0, end: 6 },
      },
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
      ingested_at: 9,
      edges: null,
      contributing_retrievers: [],
      fused_score: 0.125,
      rerank_score: null,
      salience_initial: 0.5,
      lsn: 12,
      flags: 1,
      consolidated_at_unix_nanos: null,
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
        matchedQuestion: {
          ordinal: 3,
          source: "hyde",
          text: "When is the launch?",
          answerRange: { start: 0, end: 6 },
        },
      },
      { memoryId: memoryId + 1n, matchedQuestion: null },
    ]);
  });

  it("carries a said-at window with only the bounds it names and refuses unknown keys", () => {
    const plain = encodeRecall(new RecallBuilder("launch").build());
    expect((fromCbor(plain) as Record<string, unknown>).time_window).toBeUndefined();
    expect(decodeRecall(plain).timeWindow).toBeNull();

    const i64Max = (1n << 63n) - 1n;
    const ranged = new RecallBuilder("launch")
      .timeWindow(recallTimeWindowRange(-1n, i64Max))
      .build();
    const rangedBytes = encodeRecall(ranged);
    const rangedWindow = (fromCbor(rangedBytes) as Record<string, unknown>).time_window;
    expect(rangedWindow).toEqual({ from_unix_nanos: -1, until_unix_nanos: i64Max });
    expect(decodeRecall(rangedBytes).timeWindow).toEqual({
      fromUnixNanos: -1n,
      untilUnixNanos: i64Max,
      referenceUnixNanos: null,
    });
    expect(encodeRecall(decodeRecall(rangedBytes))).toEqual(rangedBytes);

    const referenced = encodeRecall(
      new RecallBuilder("launch").timeWindow(recallTimeWindowReference(-(1n << 63n))).build(),
    );
    expect((fromCbor(referenced) as Record<string, unknown>).time_window).toEqual({
      reference_unix_nanos: -(1n << 63n),
    });

    const unknown = fromCbor(plain, true) as Map<string, unknown>;
    unknown.set("time_window", new Map([["at", 1]]));
    expect(() => decodeRecall(toCbor(unknown))).toThrow();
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

  it("carries the extraction yield on a completed extraction and omits it otherwise", () => {
    const obligation = { stage: 0, item: spaceId, token: 5 };
    const event = (state: Record<string, unknown>) =>
      fixtureCbor({
        event_type: EventType.Lifecycle,
        memory_id: memoryId,
        session_id: 1,
        text: "",
        kind: MemoryKindWire.Episodic,
        salience: new CborFloat(0),
        timestamp_unix_nanos: 2,
        lsn: 3,
        graph_payload: null,
        edge_payload: null,
        journal: {
          type: "lifecycle",
          data: {
            cursor: { generation: spaceId, position: 4 },
            write_lsn: 3,
            member: 0,
            attempt: 1,
            state,
          },
        },
      });
    const usage = {
      prompt_tokens: 120,
      cached_tokens: 100,
      completion_tokens: 30,
      reasoning_tokens: 0,
    };
    const cases = [
      { state: "completed", obligation, count: 1 },
      {
        state: "completed",
        obligation,
        count: 1,
        extracted: { entities: 2, statements: 3, relations: 1, dropped: 0 },
      },
      {
        state: "completed",
        obligation,
        count: 1,
        extracted: { entities: 2, statements: 3, relations: 1, dropped: 1, usage },
      },
    ];
    const decodedStates = cases.map((state) => {
      const bytes = event(state);
      const decoded = decodeSubscriptionEvent(bytes);
      const reencoded = encodeSubscriptionEvent(decoded);
      expect(decodeSubscriptionEvent(reencoded)).toEqual(decoded);
      const wireState = (
        fromCbor(reencoded, true) as Map<string, Map<string, Map<string, unknown>>>
      )
        .get("journal")
        ?.get("data")
        ?.get("state") as Map<string, unknown>;
      expect(wireState.has("extracted")).toBe("extracted" in state);
      const journal = decoded.journal;
      if (journal?.type !== "lifecycle") throw new Error("expected a lifecycle journal");
      return journal.data.state;
    });
    expect(decodedStates[0]).not.toHaveProperty("extracted");
    expect(decodedStates[1]).toMatchObject({
      state: "completed",
      count: 1n,
      extracted: { entities: 2, statements: 3, relations: 1, dropped: 0 },
    });
    expect(decodedStates[1]).not.toHaveProperty("extracted.usage");
    expect(decodedStates[2]).toMatchObject({
      extracted: {
        dropped: 1,
        usage: {
          promptTokens: 120n,
          cachedTokens: 100n,
          completionTokens: 30n,
          reasoningTokens: 0n,
        },
      },
    });
  });

  it("retains the obligation on a skipped lifecycle event", () => {
    const event = fixtureCbor({
      event_type: EventType.Lifecycle,
      memory_id: memoryId,
      session_id: 1,
      text: "",
      kind: MemoryKindWire.Episodic,
      salience: new CborFloat(0),
      timestamp_unix_nanos: 2,
      lsn: 3,
      graph_payload: null,
      edge_payload: null,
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

const httpRecallEntity = {
  id: "11111111-1111-1111-1111-111111111111",
  name: "Ada",
  kind: null,
};
const httpRecallValue = { type: "literal", text: "ready" };
const httpClaimEvidence = {
  type: "claim",
  statement_id: "22222222-2222-2222-2222-222222222222",
};
const httpUnknownTime = { state: "unknown", axis: "recorded" };
const httpCivilPoint = {
  civil: { year: 2024, month: 2, day: 29, hour: 0, minute: 0, second: 0, nanosecond: 0 },
};
const httpStatedTime = {
  state: "stated",
  axis: "valid",
  start: { known: { instant: "-9007199254740993" } },
  end: { uncertain: httpCivilPoint },
  precision: "unknown_within_range",
  approximate: true,
  anchor: { type: "absolute" },
};
const httpAssertionEvidence = {
  type: "assertion_relation",
  relation_id: "33333333-3333-3333-3333-333333333333",
  from_role: { slot: "subject" },
  to_role: { slot: "qualifier", name: "destination" },
  time: httpStatedTime,
};
const httpCitedTime = {
  assertion_id: { memory_id: "170", ordinal: 0, generation: "9007199254740993" },
  citation: { start: 0, end: 5 },
  time: httpUnknownTime,
  recorded_at_unix_nanos: 17,
};
const httpCheckedRows = [
  { value: { type: "claim", value: httpRecallValue }, sources: ["170"] },
  { value: { type: "boolean", value: false }, sources: [] },
  { value: { type: "statement", value: { kind: "memory", id: "170" } }, sources: ["170"] },
];

function httpRecallFixture(checkedAnswer: unknown, evidence: unknown[], assertionTimes: unknown) {
  const relation = { class: "sense", label: "is ready" };
  const response = JSON.stringify({
    shape: "passages",
    settled_through_lsn: "0",
    accepted_write_lsn: "0",
    checked_answer: checkedAnswer,
    sets: [],
    memories: [
      {
        ingested_at: "1",
        exchange: [],
        claims: [
          {
            holder: httpRecallEntity,
            subject_text: "Ada",
            relation,
            value: httpRecallValue,
            polarity: "positive",
            modality: "actual",
            kind: "state",
            event_at_unix_nanos: null,
            assertion_times: assertionTimes,
            currency: "current",
            sources: { count: 0, first: [] },
          },
        ],
      },
    ],
    paths: [
      {
        anchor: { entity: httpRecallEntity },
        edges: evidence.map((item) => ({
          evidence: item,
          relation,
          direction: "forward",
          from: httpRecallEntity,
          to: httpRecallValue,
          memories: [],
        })),
        answer: httpRecallValue,
        completion: { state: "complete" },
        truncated_steps: 0,
      },
    ],
  });
  return new BrainHttpClient({
    apiKey: "brain_test-key",
    fetch: async () => new Response(response, { headers: { "content-type": "application/json" } }),
  }).recall({ query: "Ada" });
}

it("decodes HTTP recall evidence, assertion times and checked answers", async () => {
  const result = await httpRecallFixture(
    null,
    [httpClaimEvidence, httpAssertionEvidence],
    [
      httpCitedTime,
      {
        ...httpCitedTime,
        time: {
          ...httpStatedTime,
          start: "open",
          end: "unknown",
          anchor: { type: "source_created", at: null },
        },
      },
      {
        ...httpCitedTime,
        time: {
          ...httpStatedTime,
          start: "unresolved",
          anchor: { type: "source_recorded", at: { instant: "9007199254740993" } },
        },
      },
    ],
  );
  expect(result.checkedAnswer).toBeNull();
  expect(result.paths[0]?.edges.map((edge) => edge.evidence)).toEqual([
    { type: "claim", statementId: httpClaimEvidence.statement_id },
    {
      type: "assertion_relation",
      relationId: httpAssertionEvidence.relation_id,
      fromRole: { slot: "subject" },
      toRole: { slot: "qualifier", name: "destination" },
      time: { ...httpStatedTime, start: { known: { instant: -9007199254740993n } } },
    },
  ]);
  expect(result.memories[0]?.claims[0]?.assertionTimes).toEqual([
    {
      assertionId: { memoryId: "170", ordinal: 0, generation: 9007199254740993n },
      citation: { start: 0, end: 5 },
      time: httpUnknownTime,
      recordedAtUnixNanos: 17n,
    },
    expect.objectContaining({
      time: {
        ...httpStatedTime,
        start: "open",
        end: "unknown",
        anchor: { type: "source_created", at: null },
      },
    }),
    expect.objectContaining({
      time: {
        ...httpStatedTime,
        start: "unresolved",
        anchor: { type: "source_recorded", at: { instant: 9007199254740993n } },
      },
    }),
  ]);

  const evidence = {
    ...httpAssertionEvidence,
    time: { ...httpStatedTime, anchor: { type: "assertion", ordinal: 2, relation: "before" } },
  };
  const count = { state: "count", count: "18446744073709551615", sources: ["170"] };
  for (const [wire, expected] of [
    [
      { state: "value", row: httpCheckedRows[0] },
      { state: "value", row: httpCheckedRows[0] },
    ],
    [
      { state: "list", rows: httpCheckedRows },
      { state: "list", rows: httpCheckedRows },
    ],
    [count, { ...count, count: 18446744073709551615n }],
    [{ state: "absent" }, { state: "absent" }],
    [{ state: "ambiguous" }, { state: "ambiguous" }],
    [
      { state: "incomplete", reason: "page_budget" },
      { state: "incomplete", reason: "page_budget" },
    ],
  ]) {
    const decoded = await httpRecallFixture(wire, [evidence], []);
    expect(decoded.checkedAnswer).toEqual(expected);
    expect(decoded.memories[0]?.claims[0]?.assertionTimes).toEqual([]);
    expect(decoded.paths[0]?.edges[0]?.evidence).toMatchObject({
      time: { anchor: evidence.time.anchor },
    });
  }
});

it("refuses malformed HTTP recall evidence, assertion times and checked answers", async () => {
  for (const evidence of [
    { type: "other" },
    { ...httpAssertionEvidence, time: { ...httpStatedTime, state: "other" } },
    { ...httpAssertionEvidence, time: { ...httpStatedTime, anchor: { type: "other" } } },
  ]) {
    await expect(httpRecallFixture(null, [evidence], [])).rejects.toBeInstanceOf(BrainHttpError);
  }
  await expect(
    httpRecallFixture(null, [httpClaimEvidence], Array(4).fill(httpCitedTime)),
  ).rejects.toBeInstanceOf(BrainHttpError);
  await expect(httpRecallFixture(null, [httpClaimEvidence], undefined)).rejects.toBeInstanceOf(
    BrainHttpError,
  );
  for (const answer of [
    { state: "other" },
    { state: "count", count: "18446744073709551616", sources: [] },
    { state: "value", row: { value: { type: "other" }, sources: [] } },
    { state: "value", row: { value: { type: "claim", value: { type: "unknown" } }, sources: [] } },
  ]) {
    await expect(httpRecallFixture(answer, [httpClaimEvidence], [])).rejects.toBeInstanceOf(
      BrainHttpError,
    );
  }
  await expect(
    httpRecallFixture({ state: "incomplete", reason: "other" }, [httpClaimEvidence], []),
  ).rejects.toBeInstanceOf(TypeError);
});

function httpReadFixture(body: unknown) {
  return new BrainHttpClient({
    apiKey: "brain_test-key",
    fetch: async () => Response.json(body),
  });
}

const httpStatedCitation = { ...httpCitedTime, time: httpStatedTime };
const decodedStatedCitation = {
  assertionId: { memoryId: "170", ordinal: 0, generation: 9007199254740993n },
  citation: { start: 0, end: 5 },
  recordedAtUnixNanos: 17n,
  time: {
    ...httpStatedTime,
    start: { known: { instant: -9007199254740993n } },
  },
};

it("decodes nullable HTTP statement instants and cited assertion times", async () => {
  const result = await httpReadFixture({
    statement_id: httpClaimEvidence.statement_id,
    event_at_unix_nanos: null,
    valid_from_unix_nanos: null,
    valid_to_unix_nanos: null,
    assertion_times: [httpStatedCitation],
  }).getStatement(httpClaimEvidence.statement_id);

  expect(result.eventAtUnixNanos).toBeNull();
  expect(result.validFromUnixNanos).toBeNull();
  expect(result.validToUnixNanos).toBeNull();
  expect(result.assertionTimes).toEqual([decodedStatedCitation]);
});

it.each([{ slot: "qualifier", name: "destination" }, { slot: "subject" }, null])(
  "decodes an asked HTTP relation with source role %j",
  async (sourceRole) => {
    const result = await httpReadFixture({
      relation_id: httpAssertionEvidence.relation_id,
      relation_type: "brain:related_to",
      open_label: {
        text: "call",
        definition: "contact by phone",
        role: { slot: "object" },
        source_role: sourceRole,
        predicate_id: null,
      },
      symmetric: false,
      polarity: "positive",
      modality: "asked",
      recurrence: "single",
      from_entity: httpRecallEntity.id,
      from_name: "Ada",
      from_kind: null,
      to_entity: httpClaimEvidence.statement_id,
      to_name: null,
      to_kind: null,
      record: { valid_from_unix_nanos: 17, valid_to_unix_nanos: 0 },
      evidence: {
        count: 1,
        sources: [{ memory_id: "170", assertion_id: httpCitedTime.assertion_id }],
        assertion_times: [httpStatedCitation],
      },
    }).getRelation(httpAssertionEvidence.relation_id);

    expect(result.modality).toBe("asked");
    expect(result.openLabel?.sourceRole).toEqual(sourceRole);
    expect(result.evidence.assertionTimes).toEqual([decodedStatedCitation]);
  },
);

function httpInspectFixture(basis: string) {
  const section = (items: unknown[]) => ({ items, total: items.length, truncated: false });
  const validity = {
    valid_from: null,
    valid_to: null,
    assertion_times: [httpStatedCitation],
  };
  return httpReadFixture({
    memory_id: "170",
    sections: {
      links: section([]),
      statements: section([validity]),
      relations: section([validity]),
    },
    pending: [],
    assertion_inspect: {
      assertions: {
        total: 1,
        rows: [
          {
            polarity: "positive",
            modality: "asked",
            recurrence: "single",
            roles: [
              {
                slot: "subject",
                reference: {
                  span: { start: 0, end: 3 },
                  label: "pro_form",
                  resolution: { basis },
                },
              },
            ],
          },
        ],
      },
    },
  }).memoryInspect("170");
}

it("decodes HTTP inspect validity, cited assertion times and generic references", async () => {
  const result = await httpInspectFixture("generic");
  expect(result.assertionInspect?.assertions.rows[0]?.roles[0]?.reference?.resolution).toEqual({
    basis: "generic",
  });
  for (const row of [result.sections.statements?.items[0], result.sections.relations?.items[0]]) {
    expect(row?.validFrom).toBeNull();
    expect(row?.assertionTimes).toEqual([decodedStatedCitation]);
  }
});

it("refuses an unknown HTTP inspect reference basis", async () => {
  await expect(httpInspectFixture("other")).rejects.toThrow(SyntaxError);
  await expect(httpInspectFixture("unresolved")).rejects.toThrow(SyntaxError);
});
