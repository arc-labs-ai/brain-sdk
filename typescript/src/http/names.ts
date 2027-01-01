/**
 * Open enumerated response fields: a name this build does not know becomes
 * `"unknown"`.
 *
 * The edge sends every enumeration as a lowercase name, and Brain gains kinds,
 * stages and states over time, so a response may carry a name this build was
 * not written with. Each table below lists the names a field's type declares;
 * {@link decodeNames} rewrites any other string in that field to `"unknown"` so
 * a caller's `switch` over the declared union stays exhaustive and the
 * response around the field still decodes.
 *
 * A spec is keyed by the camelCase field names the decoded result carries. A
 * rule applies to the field's value, to every element when the value is an
 * array, and recursively when the rule is itself a spec.
 */
import type {
  GenericRelationSlot,
  RecallAssertionTime,
  RecallCheckedStop,
  TimeAnchor,
  TimePrecision,
  AnswerShape,
  ClaimState,
  StepDirection,
  Coverage,
  DropReason,
  EdgeEndKind,
  EdgeEventKind,
  EdgeKind,
  EdgeOrigin,
  EmptyReason,
  ExtractorKind,
  MemoryHistoryEntry,
  MemoryKind,
  MemoryReextractResult,
  MemoryRelatedGroup,
  MemoryRestoreResult,
  Named,
  ProjectorDropCause,
  ReadStrategy,
  ResolutionOutcome,
  ResolutionTier,
  RetrieverName,
  RetrieverStatus,
  SchemaDropTarget,
  SchemaSeverity,
  DeclaredAgent,
  PremiseClaimBasis,
  PremiseContradiction,
  PremiseExtraction,
  PremiseState,
  PremiseUnknown,
  ReferenceLabel,
  RecallClaimCurrency,
  RecallClaimKind,
  RecallClaimRelation,
  RecallClaimValue,
  RecallDegraded,
  RecallMemberEvidence,
  RecallMemberRole,
  RecallSetReadingKind,
  RecallSetTruncation,
  RecallPathCompletion,
  RecallPathEdge,
  RecallPathStop,
  RecallPropertyCardinality,
  RecallTraceEvidencePart,
  Relevance,
  ShapeDisposition,
  StageKind,
  TombstoneReason,
  TraceItemKind,
  TraceStatus,
  TrustTier,
  UnknownReason,
} from "./types.js";

/** The declared names of one enumeration. */
class Names {
  private readonly known: ReadonlySet<string>;

  constructor(
    declared: readonly string[],
    private readonly closed: boolean,
  ) {
    this.known = new Set(declared);
  }

  decode(value: unknown): unknown {
    if (typeof value === "string" && this.known.has(value)) return value;
    if (this.closed) throw new TypeError("Invalid enumerated response value");
    return typeof value === "string" ? "unknown" : value;
  }
}

/** Every declared name of `T` but `"unknown"`, checked exhaustive by the compiler. */
function names<T extends string>(table: Record<Named<T>, true>, closed = false): Names {
  return new Names(Object.keys(table), closed);
}

/** A closed enumeration held by a single-valued field: a list in its place is refused. */
class ScalarNames extends Names {
  constructor(declared: readonly string[]) {
    super(declared, true);
  }
}

/** Every name of `T`, closed and single-valued, checked exhaustive by the compiler. */
function scalarNames<T extends string>(table: Record<T, true>): ScalarNames {
  return new ScalarNames(Object.keys(table));
}

/** Closed enumerations in recall evidence and checked results. */
export const RECALL_TIME_AXIS = names<RecallAssertionTime["axis"]>(
  { occurred: true, valid: true, recorded: true },
  true,
);
export const RECALL_TIME_PRECISION = new Names(
  Object.keys({
    year: true,
    season: true,
    month: true,
    week: true,
    day: true,
    part_of_day: true,
    hour: true,
    minute: true,
    second: true,
    nanos: true,
    unknown: true,
    unknown_within_range: true,
  } satisfies Record<TimePrecision, true>),
  true,
);
export const RECALL_ANCHOR_RELATION = names<TimeAnchor["relation"]>(
  { before: true, after: true, during: true, starts: true, ends: true, until: true },
  true,
);
export const RECALL_RELATION_SLOT = names<GenericRelationSlot>(
  {
    object: true,
    recipient: true,
    participant: true,
    destination: true,
    location: true,
    origin: true,
    qualifier: true,
    subject: true,
    content: true,
    about: true,
    time: true,
    reason: true,
    manner: true,
    condition: true,
    quantity: true,
  },
  true,
);
export const RECALL_CHECKED_STOP = names<RecallCheckedStop>(
  {
    unbound: true,
    binding_budget: true,
    unavailable: true,
    deadline: true,
    row_budget: true,
    work_budget: true,
    frontier_budget: true,
    page_budget: true,
    source_unavailable: true,
    unsupported_projection: true,
    premise_unproven: true,
    execution: true,
  },
  true,
);

/** Which fields of a decoded object hold names, and the names they may hold. */
export interface NameSpec {
  readonly [field: string]: Names | NameSpec;
}

const MEMORY_KIND = names<MemoryKind>({ episodic: true, semantic: true, consolidated: true });
const STAGE_KIND = names<StageKind>({
  auto_edge: true,
  temporal_edge: true,
  extractor: true,
  embedding: true,
});
const ANSWER_SHAPE = names<AnswerShape>({
  singular: true,
  set: true,
  contested: true,
  scalar: true,
  empty: true,
  passages: true,
});
const CLAIM_STATE = names<ClaimState>(
  {
    current: true,
    superseded: true,
    contested: true,
    stale: true,
    unsupported: true,
    retracted: true,
    voided: true,
    unspecified: true,
  },
  true,
);
const TRUST_TIER = names<TrustTier>({
  reported: true,
  observed: true,
  asserted: true,
  curated: true,
});
const EMPTY_REASON = names<EmptyReason>({
  no_cell: true,
  no_current_claim: true,
  not_in_force: true,
});
const RELEVANCE = names<Relevance>({
  unjudged: true,
  matched: true,
  no_match: true,
});
const RECALL_DEGRADED = names<RecallDegraded>({
  semantic_unavailable: true,
  graph_walk: true,
  semantic_partial: true,
  semantic_approximate: true,
  slots_partial: true,
});
const PREMISE_STATE = names<PremiseState>({
  supported: true,
  contradicted: true,
  no_evidence: true,
  contested: true,
});
const RECALL_PREMISE: NameSpec = {
  state: PREMISE_STATE,
  contradiction: names<PremiseContradiction>({ other_subject: true, value: true, denied: true }),
  unknown: names<PremiseUnknown>({
    unresolved: true,
    extraction_pending: true,
    extraction_failed: true,
    read_fault: true,
    other_holder: true,
  }),
  claims: {
    basis: {
      basis: names<PremiseClaimBasis["basis"]>({
        declared: true,
        composer: true,
        unrecorded: true,
      }),
      agent: names<DeclaredAgent | "unknown">({
        creator: true,
        segment_creator: true,
        audience: true,
        audience_group: true,
        organization: true,
        source: true,
      }),
      label: names<ReferenceLabel | "unknown">({
        speaker: true,
        addressee: true,
        reader: true,
        speaker_group: true,
        narrator: true,
        named: true,
        pro_form: true,
        described: true,
      }),
    },
  },
  memories: {
    extraction: names<PremiseExtraction>({
      settled: true,
      pending: true,
      failed: true,
      read_fault: true,
    }),
  },
};
const SHAPE_DISPOSITION = names<ShapeDisposition>({
  not_declared: true,
  honoured: true,
  displaced: true,
});
const RETRIEVER_NAME = names<RetrieverName>({
  semantic: true,
  lexical: true,
  graph: true,
  statement: true,
});
const MEMORY_EDGE_KINDS: Record<EdgeKind, true> = {
  caused: true,
  followed_by: true,
  derived_from: true,
  similar_to: true,
  contradicts: true,
  supports: true,
  references: true,
  part_of: true,
  supersedes: true,
  continued_by: true,
};
const EDGE_KIND = scalarNames<EdgeKind>(MEMORY_EDGE_KINDS);
const EDGE_EVENT_KIND = scalarNames<EdgeEventKind>({
  ...MEMORY_EDGE_KINDS,
  mentions: true,
  relation: true,
});
const RESOLUTION_TIER = names<ResolutionTier>({
  none: true,
  exact: true,
  fuzzy: true,
  embedding: true,
  disambiguated: true,
  created: true,
});
const SCHEMA_SEVERITY = names<SchemaSeverity>({ info: true, warning: true, error: true }, true);
const EXTRACTOR_KIND = names<ExtractorKind>({ pattern: true, classifier: true, llm: true }, true);
const SCHEMA_DROP_TARGET = names<SchemaDropTarget>({ predicate: true, relation_type: true }, true);
const TOMBSTONE_REASON = names<TombstoneReason>({
  none: true,
  source_memory_forgotten: true,
  user_request: true,
  schema_invalidation: true,
  extractor_retraction: true,
  retract: true,
  retention_expired: true,
});
const EDGE_END_KIND = scalarNames<EdgeEndKind>({ memory: true, entity: true });
const EDGE_ORIGIN = scalarNames<EdgeOrigin>({ explicit: true, auto_derived: true });
const UNKNOWN_REASON = names<UnknownReason>({ rebuilding: true, unavailable: true });
const TRACE_STATUS = names<TraceStatus>({ ok: true, skipped: true, failed: true, timeout: true });
const TRACE_ITEM_KIND = names<TraceItemKind>({
  memory: true,
  statement: true,
  entity: true,
  relation: true,
});
const RETRIEVER_STATUS = names<RetrieverStatus>({
  success: true,
  skipped: true,
  timeout: true,
  failure: true,
});
const COVERAGE = names<Coverage>(
  {
    empty: true,
    covered: true,
    behind: true,
    diverged: true,
    unavailable: true,
  },
  true,
);
const READ_STRATEGY = names<ReadStrategy>({
  rescore: true,
  codes_then_rescore: true,
  resident_hnsw: true,
  shared_hnsw: true,
  mixed: true,
  disk_ivf: true,
});
const PROJECTOR_DROP_CAUSE = names<ProjectorDropCause>({
  not_memory_backed: true,
  statement_has_no_evidence_memory: true,
  duplicate_memory: true,
  memory_row_missing: true,
  memory_tombstoned: true,
  out_of_caller_scope: true,
});
const RESOLUTION_OUTCOME = names<ResolutionOutcome>({
  not_declared: true,
  honoured: true,
  displaced_contested: true,
  displaced_empty_no_cell: true,
  displaced_empty_no_current_claim: true,
  displaced_empty_not_in_force: true,
  displaced_one_current_claim: true,
  displaced_multi_valued: true,
});
const DROP_REASON = names<DropReason>({
  filter: true,
  exclude: true,
  budget: true,
  diversity: true,
  lane_declined: true,
  set_incomplete: true,
});

const RECALL_CLAIM: NameSpec = {
  relation: {
    class: names<RecallClaimRelation["class"]>({
      holding: true,
      property: true,
      sense: true,
      declared: true,
    }),
    cardinality: names<RecallPropertyCardinality>({ one: true, many: true }),
  },
  value: {
    type: names<RecallClaimValue["type"]>({
      entity: true,
      literal: true,
      quantity: true,
      time: true,
    }),
  },
  kind: names<RecallClaimKind>({ event: true, state: true }),
  currency: names<RecallClaimCurrency>({
    current: true,
    ended: true,
    superseded: true,
    contested: true,
  }),
};
const RECALL_SET: NameSpec = {
  spans: {
    readings: {
      kind: names<RecallSetReadingKind>({
        relation: true,
        relation_of: true,
        class: true,
        holds: true,
      }),
    },
  },
  members: {
    claim: RECALL_CLAIM,
    role: names<RecallMemberRole>({ object: true, subject: true }),
    evidence: { type: names<RecallMemberEvidence["type"]>({ hit: true, quote: true }) },
  },
  truncation: names<RecallSetTruncation>({ budget: true, deadline: true }),
};
const RECALL_EVIDENCE_PART = names<RecallTraceEvidencePart>({ claims: true, sets: true });
const RECALL_PATH_STOP = names<RecallPathStop>({
  deadline: true,
  rows: true,
  no_edge: true,
  kind_mismatch: true,
});
const RECALL_PATH: NameSpec = {
  edges: {
    relation: RECALL_CLAIM.relation as NameSpec,
    direction: names<RecallPathEdge["direction"]>({ forward: true, backward: true }),
    to: RECALL_CLAIM.value as NameSpec,
  },
  answer: RECALL_CLAIM.value as NameSpec,
  completion: {
    state: names<RecallPathCompletion["state"]>({ complete: true, partial: true }),
    stop: RECALL_PATH_STOP,
  },
};

const TRACE_ITEM: NameSpec = { kind: TRACE_ITEM_KIND };
const STAGE_ARTIFACT: NameSpec = { record: { kind: MEMORY_KIND } };

const RECALL_TRACE: NameSpec = {
  diagnostics: { omittedEvidence: RECALL_EVIDENCE_PART },
  walk: { stop: { reason: RECALL_PATH_STOP } },
  retrievers: {
    name: RETRIEVER_NAME,
    status: RETRIEVER_STATUS,
    candidates: { kind: TRACE_ITEM_KIND },
  },
  spaceReads: { coverage: COVERAGE, strategy: READ_STRATEGY },
  filterChain: {
    droppedBySupersession: TRACE_ITEM,
    droppedByAsOf: TRACE_ITEM,
    droppedByLimit: TRACE_ITEM,
  },
  fusion: { items: { laneScores: { retriever: RETRIEVER_NAME } } },
  assembly: { projectorDropped: { item: TRACE_ITEM, cause: PROJECTOR_DROP_CAUSE } },
  resolution: { outcome: RESOLUTION_OUTCOME, gaps: { item: TRACE_ITEM, reason: DROP_REASON } },
};

const STATEMENT: NameSpec = { tombstoneReason: TOMBSTONE_REASON };
const SCHEMA_ERRORS: NameSpec = { validationErrors: { severity: SCHEMA_SEVERITY } };

/** The named fields of each result that carries any. */
export const RESULT_NAMES = {
  encode: {
    kind: MEMORY_KIND,
    pendingStages: STAGE_KIND,
    trace: {
      stages: { status: TRACE_STATUS, artifact: STAGE_ARTIFACT },
      artifacts: { indexes: { status: TRACE_STATUS } },
    },
  },
  recall: {
    shape: ANSWER_SHAPE,
    memories: {
      kind: MEMORY_KIND,
      contributingRetrievers: RETRIEVER_NAME,
      edges: { kind: EDGE_KIND },
      claims: RECALL_CLAIM,
    },
    sets: RECALL_SET,
    paths: RECALL_PATH,
    shapeDisposition: SHAPE_DISPOSITION,
    relevance: RELEVANCE,
    premise: RECALL_PREMISE,
    degraded: RECALL_DEGRADED,
    emptyReason: EMPTY_REASON,
    emptiedByState: CLAIM_STATE,
    claims: { state: CLAIM_STATE, tier: TRUST_TIER },
    trace: RECALL_TRACE,
  },
  memoryList: { data: { kind: MEMORY_KIND } },
  memoryReextract: {
    outcome: names<MemoryReextractResult["outcome"]>(
      { queued: true, already_extracted: true },
      true,
    ),
  },
  memoryRestore: {
    outcome: names<MemoryRestoreResult["outcome"]>({ restored: true, already_active: true }, true),
  },
  memorySupersede: { pendingStages: STAGE_KIND },
  memoryHistory: {
    data: {
      change: names<MemoryHistoryEntry["change"]>(
        {
          stored: true,
          fact_added: true,
          fact_superseded: true,
          fact_retracted: true,
          relation_added: true,
          relation_superseded: true,
          linked: true,
          unlinked: true,
          superseded: true,
          forgotten: true,
          restored: true,
          reextracted: true,
        },
        true,
      ),
    },
  },
  memoryRelated: {
    data: {
      group: names<MemoryRelatedGroup["group"]>(
        {
          shared_entity: true,
          shared_relation: true,
          contradicts: true,
          supersedes: true,
          superseded_by: true,
          same_exchange: true,
        },
        true,
      ),
      items: { kind: MEMORY_KIND },
    },
  },
  graph: {
    nodes: { state: CLAIM_STATE },
    edges: { statement: { state: CLAIM_STATE } },
  },
  traverse: {
    paths: { steps: { direction: names<StepDirection>({ forward: true, reverse: true }, true) } },
  },
  resolveEntity: { tier: RESOLUTION_TIER },
  statement: STATEMENT,
  statements: { statements: STATEMENT },
  statementHistory: { items: STATEMENT },
  schemaErrors: SCHEMA_ERRORS,
  dropSchema: { ...SCHEMA_ERRORS, targetKind: SCHEMA_DROP_TARGET },
  extractors: { data: { kind: EXTRACTOR_KIND } },
  spaceState: { counts: { reason: UNKNOWN_REASON }, storedBytes: { reason: UNKNOWN_REASON } },
  subscriptionEvent: {
    kind: MEMORY_KIND,
    edge: {
      kind: EDGE_EVENT_KIND,
      fromKind: EDGE_END_KIND,
      toKind: EDGE_END_KIND,
      origin: EDGE_ORIGIN,
    },
  },
} satisfies Record<string, NameSpec>;

function decodeValue(value: unknown, rule: Names | NameSpec): unknown {
  if (Array.isArray(value)) {
    if (rule instanceof ScalarNames) throw new TypeError("Invalid enumerated response value");
    return value.map((item) => decodeValue(item, rule));
  }
  if (rule instanceof Names) return rule.decode(value);
  if (value !== null && typeof value === "object") decodeNames(value, rule);
  return value;
}

/** Decode each enumerated field according to its name table. */
export function decodeNames(value: unknown, spec: NameSpec): void {
  if (value === null || typeof value !== "object" || Array.isArray(value)) return;
  const fields = value as Record<string, unknown>;
  for (const [field, rule] of Object.entries(spec)) {
    if (fields[field] !== undefined) fields[field] = decodeValue(fields[field], rule);
  }
}
