/**
 * Round-trip (encode -> decode -> deep-equal) for every wire type added to
 * reach verb parity with the Rust + Python SDKs: LINK/UNLINK, PLAN, REASON,
 * TXN, GET_CAPABILITIES, ENTITY/STATEMENT read-side views, RELATION views,
 * SCHEMA get/list/validate, and the SUBSCRIBE event union (cognitive +
 * typed-graph + edge + stage variants).
 *
 * These ops have no conformance corpus, so correctness rides on the encoders
 * mirroring the Rust structs field-for-field; a stable round-trip plus the
 * shared CBOR codec (already corpus-pinned) is the drift guard here.
 */

import { describe, expect, it } from "vitest";

import {
  ClaimStateWire,
  EdgeKindWire,
  EventType,
  MemoryKindWire,
  PlanStatus,
  PlanStrategy,
  ReasonStatus,
  SchemaScope,
  StageAuditStatus,
  StageKind,
  StageOutcome,
  decodeEmbedCredentialDelete,
  decodeEmbedCredentialDeleteResponse,
  decodeEmbedCredentialGet,
  decodeEmbedCredentialGetResponse,
  decodeEmbedCredentialPut,
  decodeEmbedCredentialPutResponse,
  decodeEntityGetResponse,
  decodeEntityList,
  decodeEntityListResponse,
  decodeEntityResolve,
  decodeEntityResolveResponse,
  decodeGetCapabilitiesResponse,
  decodeLink,
  decodeLinkResponse,
  decodePlan,
  decodePlanResponse,
  decodeReason,
  decodeReasonResponse,
  decodeRelationListFrom,
  decodeRelationListFromResponse,
  decodeRelationListTo,
  decodeSchemaGet,
  decodeSchemaGetResponse,
  decodeSchemaList,
  decodeSchemaListResponse,
  decodeSchemaValidate,
  decodeSchemaValidateResponse,
  decodeStatementGet,
  decodeStatementGetResponse,
  decodeStatementList,
  decodeStatementListResponse,
  decodeSubscribe,
  decodeSubscriptionEvent,
  decodeTxnAbort,
  decodeTxnAbortResponse,
  decodeTxnBegin,
  decodeTxnBeginResponse,
  decodeTxnCommit,
  decodeTxnCommitResponse,
  decodeUnlink,
  decodeUnlinkResponse,
  decodeUnsubscribe,
  decodeUnsubscribeResponse,
  encodeEmbedCredentialDelete,
  encodeEmbedCredentialDeleteResponse,
  encodeEmbedCredentialGet,
  encodeEmbedCredentialGetResponse,
  encodeEmbedCredentialPut,
  encodeEmbedCredentialPutResponse,
  encodeEntityGetResponse,
  encodeEntityList,
  encodeEntityListResponse,
  encodeEntityResolve,
  encodeEntityResolveResponse,
  encodeGetCapabilitiesResponse,
  encodeLink,
  encodeLinkResponse,
  encodePlan,
  encodePlanResponse,
  encodeReason,
  encodeReasonResponse,
  encodeRelationListFrom,
  encodeRelationListFromResponse,
  encodeRelationListTo,
  encodeSchemaGet,
  encodeSchemaGetResponse,
  encodeSchemaList,
  encodeSchemaListResponse,
  encodeSchemaValidate,
  encodeSchemaValidateResponse,
  encodeStatementGet,
  encodeStatementGetResponse,
  encodeStatementList,
  encodeStatementListResponse,
  encodeSubscribe,
  encodeSubscriptionEvent,
  encodeTxnAbort,
  encodeTxnAbortResponse,
  encodeTxnBegin,
  encodeTxnBeginResponse,
  encodeTxnCommit,
  encodeTxnCommitResponse,
  encodeUnlink,
  encodeUnlinkResponse,
  encodeUnsubscribe,
  encodeUnsubscribeResponse,
  ResolutionOutcomeWire,
  type EntityView,
  type RelationView,
  type StatementView,
  type SubscriptionEvent,
} from "../../src/wire/types.js";

const ID16 = (b: number): Uint8Array => new Uint8Array(16).fill(b);

/** Encode, decode, and assert structural equality. */
function rt<T>(encode: (v: T) => Uint8Array, decode: (b: Uint8Array) => T, value: T): void {
  const decoded = decode(encode(value));
  expect(decoded).toEqual(value);
}

const ENTITY_VIEW: EntityView = {
  entityId: ID16(0x11),
  entityTypeId: 7,
  canonicalName: "Ada Lovelace",
  normalizedName: "ada lovelace",
  aliases: ["Ada"],
  attributesBlob: new Uint8Array([1, 2, 3]),
  mentionCount: 4,
  createdAtUnixNanos: 100n,
  updatedAtUnixNanos: 200n,
  mergedInto: new Uint8Array(16),
  embeddingVersion: 2,
  flags: 0,
};

const STATEMENT_VIEW: StatementView = {
  statementId: ID16(0x22),
  kind: "Fact",
  subject: ID16(0x11),
  subjectPendingAuditId: new Uint8Array(16),
  predicate: "born_in",
  object: { kind: "Value", value: { kind: "Integer", value: 1815n } },
  confidence: 0.75,
  evidence: { kind: "Inline", ids: [ID16(0x44)] },
  extractorId: 0,
  extractedAtUnixNanos: 5n,
  schemaVersion: 1,
  validFromUnixNanos: 0n,
  validToUnixNanos: 0xffffffffffffffffn,
  eventAtUnixNanos: 0n,
  version: 1,
  supersededBy: new Uint8Array(16),
  supersedes: new Uint8Array(16),
  chainRoot: ID16(0x22),
  tombstoned: false,
  tombstonedAtUnixNanos: 0n,
  tombstoneReason: 0,
  flags: 0,
  isStateful: true,
  state: ClaimStateWire.Current,
};

const RELATION_VIEW: RelationView = {
  relationId: ID16(0x33),
  chainRoot: ID16(0x33),
  relationType: "collaborated_with",
  fromEntity: ID16(0x11),
  toEntity: ID16(0x55),
  propertiesBlob: new Uint8Array(0),
  evidence: { kind: "Overflow", id: ID16(0x66) },
  extractorId: 1,
  extractedAtUnixNanos: 9n,
  confidence: 0.25,
  validFromUnixNanos: 0n,
  validToUnixNanos: 0xffffffffffffffffn,
  version: 1,
  supersededBy: new Uint8Array(16),
  supersedes: new Uint8Array(16),
  tombstoned: false,
  tombstonedAtUnixNanos: 0n,
  flags: 1,
};

describe("LINK / UNLINK round-trip", () => {
  it("link request + response", () => {
    rt(encodeLink, decodeLink, {
      source: 1n,
      target: 2n,
      kind: EdgeKindWire.Caused,
      weight: 0.5,
      requestId: ID16(0xaa),
      txnId: null,
      actAs: null,
    });
    rt(encodeLinkResponse, decodeLinkResponse, {
      source: 1n,
      target: 2n,
      kind: EdgeKindWire.Caused,
      weight: 0.5,
      createdAtUnixNanos: 42n,
      alreadyExisted: false,
    });
  });

  it("unlink request + response", () => {
    rt(encodeUnlink, decodeUnlink, {
      source: 3n,
      target: 4n,
      kind: EdgeKindWire.Contradicts,
      requestId: ID16(0xbb),
      txnId: ID16(0xcc),
      actAs: null,
    });
    rt(encodeUnlinkResponse, decodeUnlinkResponse, {
      source: 3n,
      target: 4n,
      kind: EdgeKindWire.Contradicts,
      removed: true,
    });
  });
});

describe("PLAN round-trip", () => {
  it("request with each PlanState variant", () => {
    rt(encodePlan, decodePlan, {
      start: { kind: "ByMemoryId", memoryId: 10n },
      goal: { kind: "ByVector", offset: 0, dim: 384 },
      budget: { maxSteps: 8, maxWallTimeMs: 1000, maxBranchesExplored: 64 },
      strategyHint: PlanStrategy.AStar,
      sessionFilter: [1n, 2n],
      requestId: ID16(0x01),
      txnId: null,
      trace: false,
      actAs: null,
    });
    rt(encodePlan, decodePlan, {
      start: { kind: "ByText", text: "start" },
      goal: { kind: "ByText", text: "goal" },
      budget: { maxSteps: 4, maxWallTimeMs: 500, maxBranchesExplored: 16 },
      strategyHint: null,
      sessionFilter: null,
      requestId: null,
      txnId: null,
      trace: true,
      actAs: null,
    });
  });

  it("response frame with transition variants", () => {
    rt(encodePlanResponse, decodePlanResponse, {
      steps: [
        {
          stepIndex: 0,
          memoryId: 5n,
          text: "first",
          transitionKind: { kind: "Initial" },
          confidence: 1.0,
          estimatedDistanceToGoal: 0.75,
        },
        {
          stepIndex: 1,
          memoryId: 6n,
          text: "second",
          transitionKind: { kind: "Other", value: "jump" },
          confidence: 0.5,
          estimatedDistanceToGoal: 0.125,
        },
      ],
      isFinal: true,
      planStatus: PlanStatus.GoalReached,
    });
  });
});

describe("REASON round-trip", () => {
  it("request + response frame", () => {
    rt(encodeReason, decodeReason, {
      observation: { kind: "ByText", text: "the sky darkened" },
      depth: 3,
      confidenceThreshold: 0.5,
      sessionFilter: [9n],
      maxInferences: 10,
      budgetWallTimeMs: 2000,
      requestId: ID16(0x02),
      txnId: null,
      trace: false,
      actAs: null,
    });
    rt(encodeReasonResponse, decodeReasonResponse, {
      inferences: [
        {
          stepIndex: 0,
          claim: "it will rain",
          supportingMemories: [1n, 2n],
          contradictingMemories: [],
          confidence: 0.75,
          inferenceKind: { kind: "CausalExplanation" },
        },
        {
          stepIndex: 1,
          claim: "bring an umbrella",
          supportingMemories: [],
          contradictingMemories: [3n],
          confidence: 0.25,
          inferenceKind: { kind: "Other", value: "heuristic" },
        },
      ],
      isFinal: true,
      reasonStatus: ReasonStatus.Complete,
    });
  });
});

describe("TXN round-trip", () => {
  it("begin / commit / abort", () => {
    rt(encodeTxnBegin, decodeTxnBegin, { txnId: ID16(0x10), timeoutSeconds: 30, actAs: null });
    rt(encodeTxnBeginResponse, decodeTxnBeginResponse, {
      txnId: ID16(0x10),
      timeoutSeconds: 30,
      startedAtUnixNanos: 999n,
    });
    rt(encodeTxnCommit, decodeTxnCommit, { txnId: ID16(0x10) });
    rt(encodeTxnCommitResponse, decodeTxnCommitResponse, {
      txnId: ID16(0x10),
      committedAtUnixNanos: 1000n,
      operationsApplied: 3,
    });
    rt(encodeTxnAbort, decodeTxnAbort, { txnId: ID16(0x10) });
    rt(encodeTxnAbortResponse, decodeTxnAbortResponse, {
      txnId: ID16(0x10),
      operationsDiscarded: 2,
    });
  });
});

describe("GET_CAPABILITIES round-trip", () => {
  it("response", () => {
    rt(encodeGetCapabilitiesResponse, decodeGetCapabilitiesResponse, {
      capabilities: {
        rerank: true,
        llmExtractor: false,
        classifierExtractor: true,
        patternExtractor: true,
        schemaNamespaces: ["people", "places"],
        vectorDim: 384,
      },
    });
  });
});

describe("ENTITY read-side round-trip", () => {
  it("get response + list request/response", () => {
    rt(encodeEntityGetResponse, decodeEntityGetResponse, {
      entity: ENTITY_VIEW,
      resolvedFrom: [new Uint8Array(16).fill(7), new Uint8Array(16).fill(8)],
    });
    rt(encodeEntityList, decodeEntityList, {
      entityTypeId: 7,
      namePrefix: "Ada",
      mentionCountMin: 1,
      includeTombstoned: false,
      includeMerged: false,
      limit: 100,
      cursor: new Uint8Array(0),
      actAs: null,
    });
    rt(encodeEntityListResponse, decodeEntityListResponse, {
      items: [{ entity: ENTITY_VIEW }],
      nextCursor: new Uint8Array([9, 9]),
      cumulativeCount: 1,
      isFinal: true,
    });
  });

  it("resolve request + response", () => {
    rt(encodeEntityResolve, decodeEntityResolve, {
      candidateName: "Ada Lovelace",
      resolutionContext: "she joined in 2020",
      entityTypeHint: 1,
      allowCreate: true,
      requestId: ID16(0x30),
      actAs: null,
    });
    rt(encodeEntityResolveResponse, decodeEntityResolveResponse, {
      outcome: ResolutionOutcomeWire.Resolved,
      tier: 1,
      confidence: 1.0,
      resolvedEntity: ID16(0x11),
      candidateIds: [],
      auditId: new Uint8Array(16),
    });
    rt(encodeEntityResolveResponse, decodeEntityResolveResponse, {
      outcome: ResolutionOutcomeWire.Ambiguous,
      tier: 0,
      confidence: 0.0,
      resolvedEntity: new Uint8Array(16),
      candidateIds: [ID16(0x11), ID16(0x22)],
      auditId: ID16(0x33),
    });
  });
});

describe("STATEMENT read-side round-trip", () => {
  it("get request/response + list request/response", () => {
    rt(encodeStatementGet, decodeStatementGet, {
      statementId: ID16(0x22),
      followSupersession: true,
      actAs: null,
    });
    rt(encodeStatementGetResponse, decodeStatementGetResponse, {
      statement: STATEMENT_VIEW,
      returnedViaSupersession: true,
    });
    rt(encodeStatementList, decodeStatementList, {
      subject: ID16(0x11),
      predicate: "born_in",
      kind: 1,
      minConfidence: 0.5,
      timeRangeStartUnixNanos: 0n,
      timeRangeEndUnixNanos: 0n,
      onlyCurrent: true,
      includeTombstoned: false,
      limit: 50,
      cursor: new Uint8Array(0),
      actAs: null,
    });
    rt(encodeStatementListResponse, decodeStatementListResponse, {
      items: [STATEMENT_VIEW],
      nextCursor: new Uint8Array(0),
      cumulativeCount: 1,
      isFinal: true,
    });
  });
});

describe("RELATION read-side round-trip", () => {
  it("list-from + list-to request/response", () => {
    rt(encodeRelationListFrom, decodeRelationListFrom, {
      fromEntity: ID16(0x11),
      relationTypeFilter: "",
      timeRangeStartUnixNanos: 0n,
      timeRangeEndUnixNanos: 0n,
      includeSuperseded: false,
      includeTombstoned: false,
      limit: 25,
      cursor: new Uint8Array(0),
      actAs: null,
    });
    rt(encodeRelationListFromResponse, decodeRelationListFromResponse, {
      items: [RELATION_VIEW],
      nextCursor: new Uint8Array(0),
      cumulativeCount: 1,
      isFinal: true,
    });
    rt(encodeRelationListTo, decodeRelationListTo, {
      toEntity: ID16(0x55),
      relationTypeFilter: "collaborated_with",
      timeRangeStartUnixNanos: 1n,
      timeRangeEndUnixNanos: 2n,
      includeSuperseded: true,
      includeTombstoned: true,
      limit: 25,
      cursor: new Uint8Array([7]),
      actAs: null,
    });
  });
});

describe("SCHEMA read-side round-trip", () => {
  it("get / list / validate", () => {
    rt(encodeSchemaGet, decodeSchemaGet, { namespace: "people", version: 0 });
    rt(encodeSchemaGetResponse, decodeSchemaGetResponse, {
      namespace: "people",
      schemaVersion: 3,
      schemaDocument: "entity Person {}",
      uploadedAtUnixNanos: 77n,
      validatorVersion: 1,
    });
    rt(encodeSchemaList, decodeSchemaList, {
      namespace: "people",
      limit: 0,
      cursor: new Uint8Array(0),
    });
    rt(encodeSchemaListResponse, decodeSchemaListResponse, {
      namespace: "people",
      items: [
        {
          schemaVersion: 3,
          uploadedAtUnixNanos: 77n,
          validatorVersion: 1,
          hasSourceText: true,
        },
      ],
      total: 1,
      nextCursor: new Uint8Array(0),
      isFinal: true,
    });
    // `scope` is always on the wire — VALIDATE predicts UPLOAD, so it takes
    // the same selector and a caller states it.
    rt(encodeSchemaValidate, decodeSchemaValidate, {
      schemaDocument: "entity Person {}",
      scope: SchemaScope.Namespace,
    });
    rt(encodeSchemaValidate, decodeSchemaValidate, {
      schemaDocument: "entity Person {}",
      scope: SchemaScope.Space,
    });
    rt(encodeSchemaValidateResponse, decodeSchemaValidateResponse, {
      namespace: "people",
      wouldBeVersion: 4,
      validationErrors: [
        { code: "E001", message: "bad", line: 1, column: 2, length: 3, severity: 1 },
      ],
    });
  });
});

describe("SUBSCRIBE round-trip", () => {
  it("subscribe request with filter", () => {
    rt(encodeSubscribe, decodeSubscribe, {
      filter: {
        sessionFilter: [1n, 2n],
        kinds: [MemoryKindWire.Semantic],
        similarTo: { referenceMemoryId: 5n, threshold: 0.75 },
        spaces: [ID16(0x01)],
        memoryIds: [42n, 43n],
      },
      includeHistory: true,
      fromLsn: 100n,
      maxInflight: 64,
      actAs: { namespace: "acme", space: "acme:user2" },
    });
    rt(encodeSubscribe, decodeSubscribe, {
      filter: { sessionFilter: null, kinds: null, similarTo: null, spaces: null, memoryIds: null },
      includeHistory: false,
      fromLsn: null,
      maxInflight: 8,
      actAs: null,
    });
  });

  it("unsubscribe request + response", () => {
    rt(encodeUnsubscribe, decodeUnsubscribe, { targetStreamId: 5 });
    rt(encodeUnsubscribeResponse, decodeUnsubscribeResponse, {
      targetStreamId: 5,
      finalLsn: 999n,
    });
  });

  it("cognitive event (no graph/edge/stage payload)", () => {
    const ev: SubscriptionEvent = {
      eventType: EventType.Encoded,
      memoryId: 42n,
      sessionId: 1n,
      text: "remembered",
      kind: MemoryKindWire.Episodic,
      salience: 0.5,
      timestampUnixNanos: 123n,
      lsn: 7n,
      graphPayload: null,
      edgePayload: null,
      stageKind: null,
      stageOutcome: null,
      stagePayload: null,
    };
    rt(encodeSubscriptionEvent, decodeSubscriptionEvent, ev);
  });

  it("typed-graph event (graph_payload populated)", () => {
    const ev: SubscriptionEvent = {
      eventType: EventType.EntityCreated,
      memoryId: 0n,
      sessionId: 0n,
      text: "",
      kind: MemoryKindWire.Semantic,
      salience: 0.0,
      timestampUnixNanos: 1n,
      lsn: 2n,
      graphPayload: {
        kind: "EntityCreated",
        value: { entityId: ID16(0x11), entityTypeId: 7, canonicalName: "Ada" },
      },
      edgePayload: null,
      stageKind: null,
      stageOutcome: null,
      stagePayload: null,
    };
    rt(encodeSubscriptionEvent, decodeSubscriptionEvent, ev);
  });

  it("edge event (edge_payload populated)", () => {
    const ev: SubscriptionEvent = {
      eventType: EventType.EdgeAdded,
      memoryId: 0n,
      sessionId: 0n,
      text: "",
      kind: MemoryKindWire.Semantic,
      salience: 0.0,
      timestampUnixNanos: 1n,
      lsn: 2n,
      graphPayload: null,
      edgePayload: {
        fromKind: 0,
        fromId: ID16(0x01),
        toKind: 1,
        toId: ID16(0x02),
        edgeKindTag: 2,
        edgeKindByte: 0,
        relationTypeId: 9,
        weight: 0.5,
        relationId: ID16(0x03),
        supersededRelationId: null,
        origin: 1,
      },
      stageKind: null,
      stageOutcome: null,
      stagePayload: null,
    };
    rt(encodeSubscriptionEvent, decodeSubscriptionEvent, ev);
  });

  it("stage-completed event (stage fields populated)", () => {
    const ev: SubscriptionEvent = {
      eventType: EventType.StageCompleted,
      memoryId: 42n,
      sessionId: 1n,
      text: "",
      kind: MemoryKindWire.Episodic,
      salience: 0.0,
      timestampUnixNanos: 1n,
      lsn: 2n,
      graphPayload: null,
      edgePayload: null,
      stageKind: StageKind.Extractor,
      stageOutcome: StageOutcome.Ok,
      stagePayload: {
        kind: "Extractor",
        value: {
          entityCount: 2,
          statementCount: 3,
          relationCount: 1,
          // Non-zero so the yield counts are pinned to survive the round
          // trip rather than defaulting. `hasActiveSchema` is the
          // denominator for `undeclaredEntityCount`: without a declared
          // schema there is no vocabulary to be outside of.
          droppedCount: 4,
          contradictionCount: 1,
          undeclaredEntityCount: 2,
          hasActiveSchema: true,
          auditStatus: StageAuditStatus.Succeeded,
          errorMessage: "",
        },
      },
    };
    rt(encodeSubscriptionEvent, decodeSubscriptionEvent, ev);
  });

  it("stage-completed event (hype stage)", () => {
    const ev: SubscriptionEvent = {
      eventType: EventType.StageCompleted,
      memoryId: 42n,
      sessionId: 1n,
      text: "",
      kind: MemoryKindWire.Episodic,
      salience: 0.0,
      timestampUnixNanos: 1n,
      lsn: 2n,
      graphPayload: null,
      edgePayload: null,
      stageKind: StageKind.Hype,
      stageOutcome: StageOutcome.Ok,
      stagePayload: {
        kind: "Hype",
        value: {
          questionsWritten: 4,
          costMicroUsd: 1200n,
          errorMessage: "",
        },
      },
    };
    rt(encodeSubscriptionEvent, decodeSubscriptionEvent, ev);
  });
});

/**
 * The embedding-credential family has no conformance corpus — brain blesses no
 * vectors for 0x007A..0x007C — so the round-trip below plus the corpus-pinned
 * CBOR codec is the only drift guard these three ops have. It is weaker than a
 * golden vector and does not substitute for one.
 *
 * `credential: null` is covered because the server's `Option` carries no
 * `skip_serializing_if`: absence is an explicit CBOR null, not a missing key,
 * and an encoder that omitted it would still decode back to `null` here —
 * which is exactly the hole a golden vector closes.
 */
describe("EMBED_CREDENTIAL round-trip", () => {
  it("put request + response", () => {
    rt(encodeEmbedCredentialPut, decodeEmbedCredentialPut, {
      provider: "openai-small",
      apiKey: "sk-not-a-real-key",
      requestId: ID16(0x11),
      actAs: null,
    });
    rt(encodeEmbedCredentialPut, decodeEmbedCredentialPut, {
      provider: "openai-small",
      apiKey: "sk-not-a-real-key",
      requestId: ID16(0x11),
      actAs: { namespace: "tenant-acme", space: "support-bot:user123" },
    });
    rt(encodeEmbedCredentialPutResponse, decodeEmbedCredentialPutResponse, {
      provider: "openai-small",
      model: "text-embedding-3-small",
      vectorSpace: "openai/text-embedding-3-small@1536",
      fingerprint: "…4f2a",
      createdAtUnixNanos: 1_767_225_600_000_000_000n,
      replaced: true,
      probe: "ok",
    });
  });

  it("get request + response, installed and absent", () => {
    rt(encodeEmbedCredentialGet, decodeEmbedCredentialGet, { actAs: null });
    rt(encodeEmbedCredentialGetResponse, decodeEmbedCredentialGetResponse, {
      credential: {
        provider: "openai-small",
        model: "text-embedding-3-small",
        vectorSpace: "openai/text-embedding-3-small@1536",
        fingerprint: "…4f2a",
        createdAtUnixNanos: 1_767_225_600_000_000_000n,
        inherited: true,
      },
    });
    rt(encodeEmbedCredentialGetResponse, decodeEmbedCredentialGetResponse, {
      credential: null,
    });
  });

  it("delete request + response", () => {
    rt(encodeEmbedCredentialDelete, decodeEmbedCredentialDelete, {
      requestId: ID16(0x22),
      actAs: null,
    });
    rt(encodeEmbedCredentialDeleteResponse, decodeEmbedCredentialDeleteResponse, {
      existed: false,
    });
  });
});
