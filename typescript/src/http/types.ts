import type {
  AdmissionDiagnosticKind,
  ComposeReason,
  ComposeRefusal,
  FactFieldPath,
  OpenedRole,
} from "../assertion-receipt.js";
export type {
  ComposeReason,
  ComposeRefusal,
  DesignationFailure,
  FactFieldPath,
  LinkFailure,
  OpenedRole,
  PlacementFailure,
  ReferentKey,
  RefusalDetail,
} from "../assertion-receipt.js";
import { LifecycleFailureCause, LifecycleStage } from "../wire/lifecycle.js";
import type {
  RecallTraceAdmission,
  RecallTraceClause,
  RecallTraceCoverageDecision,
  RecallTraceHydrationOutcome,
  RecallTraceLane,
  RecallTraceLaneBudget as WireRecallTraceLaneBudget,
  TraceDocumentKind,
  TraceReadBackend,
  TraceSpan,
} from "../wire/recall-trace.js";
export type { RecallTraceLane } from "../wire/recall-trace.js";
import type { AgentKindWire, SourceKindWire } from "../wire/source-kind.js";
export type { AgentKindWire, SourceKindWire } from "../wire/source-kind.js";
import { BrainHttpError } from "./errors.js";
import {
  checkRelationQualifiers,
  decodeAssertionTime,
  isDecimalMemoryId,
  isJsonObject,
  isU32,
  decimalU64 as parseDecimalU64,
} from "./json.js";
import { RECALL_CHECKED_STOP, RECALL_RELATION_SLOT } from "./names.js";
import type { HttpMetadata } from "./metadata.js";
/**
 * The Brain HTTP contract — request/response shapes for {@link BrainHttpClient}.
 *
 * These are the edge's DTOs (`contract/http-routes.json`) field-for-field, but
 * spelled camelCase, as the rest of this SDK's types are. The wire's snake_case
 * is produced and consumed at a single transport seam inside the client, so a
 * snake_case key never appears in this file — see `toSnakeKeys` / `toCamelKeys`
 * in `client.ts`. The Rust and Python SDKs need no such split: snake_case is
 * idiomatic there, so their types match the wire by coincidence.
 *
 * Query types are the exception: a query string does not pass through that
 * seam, so the client snake_cases those parameter names as it builds the URL.
 *
 * A field is `bigint` here when its value can exceed `Number.MAX_SAFE_INTEGER`
 * — the `*UnixNanos` timestamps (around 1.79e18 today), session ids, and feed
 * positions. A `number` cannot hold those digits, so reading one as a `number`
 * returns a timestamp the server never sent; `src/http/json.ts` is where the
 * JSON is parsed so that it does not. The same values are already `bigint` in
 * `src/wire/types.ts`, so the two tiers now agree on one representation.
 *
 * Space-state cardinalities and memories-list totals use exact, non-negative
 * safe integers. The client rejects values outside that range.
 *
 * Other counts and the coarser clocks the edge also stores in 64 bits
 * (`memoryCount`, `memoriesForgotten`, `gracePeriodSeconds`, `fromUnixMs` /
 * `toUnixMs`) stay `number`: 2^53 of anything countable
 * is unreachable and 2^53 milliseconds is the year 287396, so there is nothing
 * to lose and arithmetic on them stays ordinary.
 *
 * Every enumeration is a lowercase snake_case name, never a number. A request
 * must send one of the documented names. A response may carry a name this
 * build was not written with — Brain gains kinds, stages and states over time —
 * so open enumerated response fields also admit `"unknown"`, which is what a
 * name this build does not recognise decodes to; the response around it still
 * decodes. Opaque bytes (cursors, fingerprints, blobs) are lowercase hex
 * strings. Schema generation IDs expose their decoded bytes.
 */

// --- enumerations ----------------------------------------------------------

/** A directed memory-graph edge kind, as `link` and `unlink` take it. */
export type EdgeKind =
  | "caused"
  | "followed_by"
  | "derived_from"
  | "similar_to"
  | "contradicts"
  | "supports"
  | "references"
  | "part_of"
  | "supersedes"
  | "continued_by";

/**
 * The kind of a memory-graph edge event: a memory-to-memory link kind, a
 * memory's mention of an entity, or a typed relation between entities whose
 * type is the event's `relationTypeId`.
 */
export type EdgeEventKind = EdgeKind | "mentions" | "relation";

/**
 * The shape of an answer: what kind of thing the engine found, not how much of
 * it there was.
 */
export type AnswerShape =
  | "singular"
  | "set"
  | "contested"
  | "scalar"
  | "empty"
  | "passages"
  | "unknown";

/** A memory's kind. Requests send one of the three named kinds. */
export type MemoryKind = "episodic" | "semantic" | "consolidated" | "unknown";
/** A derivation stage still to run for a fresh memory. */
export type StageKind = "auto_edge" | "temporal_edge" | "extractor" | "embedding" | "unknown";
/** How long a write waits: the durable ack, or the end of derivation. */
export type WaitMode = "ack" | "derived";
/** The answer shape a recall asks for. */
export type Want = "singular" | "set" | "scalar" | "passages";
/** The order of a memory listing. */
export type MemoryListSort = "created";
/** The audit reason a caller gives for retiring a statement or relation. */
export type RetireReason =
  | "source_memory_forgotten"
  | "user_request"
  | "schema_invalidation"
  | "extractor_retraction";
/** A claim's currency. */
export type ClaimState =
  | "current"
  | "superseded"
  | "contested"
  | "stale"
  | "unsupported"
  | "retracted"
  | "voided"
  | "unspecified";
/** How strongly a claim's source is trusted, weakest first. */
export type TrustTier = "reported" | "observed" | "asserted" | "curated" | "unknown";
/** Why a declared cell answered `"empty"`. */
export type EmptyReason = "no_cell" | "no_current_claim" | "not_in_force" | "unknown";
/** Whether a declared answer shape was honoured, displaced, or never declared. */
export type ShapeDisposition = "not_declared" | "honoured" | "displaced" | "unknown";
/** Whether a `"passages"` answer found anything that answers the query:
 * `"no_match"` (no memories) is a different answer from an empty space,
 * which is `"unjudged"`. */
export type Relevance = "unjudged" | "matched" | "no_match" | "unknown";
/** The part of the read pipeline a recall answered without.
 * `"semantic_unavailable"`: the cue has no eligible cached query vector, so
 * recall uses local term, entity and structured matches.
 * `"graph_walk"`: the walk of the query's chain of
 * relations stopped at the deadline before its last relation, so `paths`
 * includes partial paths stopped at `"deadline"`; a recall that also lost
 * semantic information reports that value instead. `"semantic_partial"`: the
 * semantic lane stopped at the end of its share of the deadline after scoring
 * part of the space, so a memory it did not reach can be missing from the
 * answer; every returned memory's rank and score are exact. Reported over
 * `"semantic_approximate"` and `"graph_walk"`. `"semantic_approximate"`: the
 * semantic lane's candidates came from the space's approximate index, so a
 * memory the index did not offer can be missing from the answer; every
 * returned memory was re-read and re-scored exactly. Reported over
 * `"graph_walk"`. `"slots_partial"`: binding the query's subject slots against
 * the space's inventory stopped at its share of the deadline or its work
 * allowance before every slot was bound, so a memory reached only through an
 * unbound slot can be missing from the answer; every returned memory's rank
 * and score are exact. Reported over `"semantic_approximate"` and
 * `"graph_walk"`. */
export type RecallDegraded =
  | "semantic_unavailable"
  | "graph_walk"
  | "semantic_partial"
  | "semantic_approximate"
  | "slots_partial"
  | "unknown";
/** The outcome of a recall's premise check. */
export type PremiseState = "supported" | "contradicted" | "no_evidence" | "contested" | "unknown";
/** What contradicts a premise: another subject holds the asked thing under a
 * relation the schema declares to hold for one subject per object, the named
 * subject holds another value of a one-value relation, or the named subjects'
 * own claims deny it in more memories than affirm it. */
export type PremiseContradiction = "other_subject" | "value" | "denied" | "unknown";
/** Why a premise could not be judged: a matching fact's subject is
 * unresolved; a memory ranking above every settled one is still being
 * extracted, failed extraction, or could not be read; or other subjects hold
 * the asked fact under no relation that excludes the named one
 * (`"other_holder"`, with `found` naming them and `claims` their claims). */
export type PremiseUnknown =
  | "unresolved"
  | "extraction_pending"
  | "extraction_failed"
  | "read_fault"
  | "other_holder"
  | "unknown";
/** Whether a memory's claims could be read as complete. */
export type PremiseExtraction = "settled" | "pending" | "failed" | "read_fault" | "unknown";
/** How a claim's subject was decided: declared by the source context, named
 * or resolved by the composer (model-derived; `label` null when the role
 * carries no reference label), or unrecorded (the claim was written directly
 * or projected from another memory). */
export type PremiseClaimBasis =
  | { basis: "declared"; agent: DeclaredAgent | "unknown" }
  | { basis: "composer"; label: ReferenceLabel | "unknown" | null }
  | { basis: "unrecorded" }
  | { basis: "unknown" };
/** One claim a premise judgement rests on. */
export interface RecallPremiseClaim {
  /** The statement id. */
  statement: string;
  /** Decimal id of the memory evidencing the claim. */
  memory: string;
  /** The entity the claim binds as its subject. */
  subject: string;
  basis: PremiseClaimBasis;
}
/** One memory a premise judgement read. */
export interface RecallPremiseMemory {
  /** Decimal memory id. */
  memory: string;
  extraction: PremiseExtraction;
  /** The memory's facts bearing on the premise whose subject no reference
   * resolved; never evidence. */
  unresolved: number;
}
/** Whether the entities a recall query names hold the facts that answer it,
 * judged by entity id against the subjects of the matching facts. */
export interface RecallPremise {
  /** `"unknown"` when nothing bound supports or contradicts the premise and
   * the memories read cannot show that nothing matches — not a "no"; the
   * `unknown` field says why. */
  state: PremiseState;
  /** The entity ids the query names, as the recall resolved them. */
  asked: string[];
  /** For `"supported"`, the named entities that hold a matching fact; for
   * `"contradicted"` by another subject, the other subjects that hold the
   * fact the query asks about; for `"contested"`, the entities whose facts
   * disagree; empty otherwise. */
  found: string[];
  /** What contradicts the premise; present exactly when `state` is
   * `"contradicted"`. */
  contradiction?: PremiseContradiction;
  /** Why the premise could not be judged; present when `state` is
   * `"unknown"`, absent when the state was a name this build does not know. */
  unknown?: PremiseUnknown;
  /** The claims the judgement rests on. Empty for `"no_evidence"` and
   * `"unknown"`. */
  claims: RecallPremiseClaim[];
  /** Each memory the judgement read, strongest first. */
  memories: RecallPremiseMemory[];
}
/** A retriever lane. */
export type RetrieverName = "semantic" | "lexical" | "graph" | "statement" | "unknown";
/** The resolver tier that decided an entity resolve; `none` when no tier matched. */
export type ResolutionTier =
  | "none"
  | "exact"
  | "fuzzy"
  | "embedding"
  | "disambiguated"
  | "created"
  | "unknown";
/** How serious a schema finding is. */
export type SchemaSeverity = "info" | "warning" | "error";
/** How an extractor reads a memory. */
export type ExtractorKind = "pattern" | "classifier" | "llm";
/** The kind of declaration a schema drop named. */
export type SchemaDropTarget = "predicate" | "relation_type";
/** Why Brain tombstoned a statement or relation; `none` while it is live. */
export type TombstoneReason =
  | "none"
  | "source_memory_forgotten"
  | "user_request"
  | "schema_invalidation"
  | "extractor_retraction"
  | "retract"
  | "retention_expired"
  | "unknown";
/** What an end of a memory-graph edge is. */
export type EdgeEndKind = "memory" | "entity";
/** Whether a memory-graph edge was written by a caller or derived by Brain. */
export type EdgeOrigin = "explicit" | "auto_derived";
/** Why a space statistic is not reported right now. */
export type UnknownReason = "rebuilding" | "unavailable" | "unknown";
/** How a traced stage ended. */
export type TraceStatus = "ok" | "skipped" | "failed" | "timeout" | "unknown";
/** What a trace item id names. */
export type TraceItemKind = "memory" | "statement" | "entity" | "relation" | "unknown";
/** How a retriever lane ended. */
export type RetrieverStatus = "success" | "skipped" | "timeout" | "failure" | "unknown";
/** How far a space read's index covers its rows. */
export type Coverage = "empty" | "covered" | "behind" | "diverged" | "unavailable";
/** How a space read scored its rows. */
export type ReadStrategy =
  | "rescore"
  | "codes_then_rescore"
  | "resident_hnsw"
  | "shared_hnsw"
  | "mixed"
  | "disk_ivf"
  | "unknown";
/** The mix of cache lookups the disk IVF probe observed. */
export type IvfCacheTemperature = "unobserved" | "cold" | "mixed" | "warm";
/** How a planned memory-vector read takes rows from the space: `"exact"`
 * scores every row exactly (the estimate fits the share, or no cost is
 * measured yet); `"ann"` probes the approximate index and re-scores every
 * candidate exactly; `"exact_bounded"` scores rows exactly until the share
 * ends, because the estimate does not fit it and no index is ready;
 * `"ivf"` probes the disk IVF index and re-ranks candidates exactly. */
export type VectorPath = "exact" | "ann" | "exact_bounded" | "ivf";
/** Which rows feed a planned memory-vector read and how its filter is applied:
 * `"unfiltered"` admits every row of the path; `"scan_filtered"` is an exact
 * scan whose filter drops excluded rows; `"over_matches"` reads and scores
 * only the counted matches; `"match_aware"` probes only index lists holding
 * admitted rows; `"deepened"` deepens the index probe by the filter's inverse
 * selectivity and post-filters its re-read. */
export type VectorRegime =
  | "unfiltered"
  | "scan_filtered"
  | "over_matches"
  | "match_aware"
  | "deepened";
/** Why the statement projector removed a candidate. */
export type ProjectorDropCause =
  | "not_memory_backed"
  | "statement_has_no_evidence_memory"
  | "duplicate_memory"
  | "memory_row_missing"
  | "memory_tombstoned"
  | "out_of_caller_scope"
  | "unknown";
/** How a recall's declared shape was resolved. */
export type ResolutionOutcome =
  | "not_declared"
  | "honoured"
  | "displaced_contested"
  | "displaced_empty_no_cell"
  | "displaced_empty_no_current_claim"
  | "displaced_empty_not_in_force"
  | "displaced_one_current_claim"
  | "displaced_multi_valued"
  | "unknown";
/** Why evidence was left out of an answer. */
export type DropReason =
  | "filter"
  | "exclude"
  | "budget"
  | "diversity"
  | "lane_declined"
  | "set_incomplete"
  | "unknown";
/** What kind of schema declaration a receipt names. */
export type SchemaDeclKind = "entity_type" | "predicate" | "relation_type" | "unknown";

/** A request value: any of an enumeration's names except `"unknown"`. */
export type Named<T extends string> = Exclude<T, "unknown">;

// --- receipt ---------------------------------------------------------------

/** One model's share of the provider calls an operation made. */
export interface HttpProviderUsage {
  model: string;
  calls: number;
  promptTokens?: number;
  completionTokens?: number;
}

/** The schema declaration an operation touched. */
export interface HttpSchemaDecl {
  kind: SchemaDeclKind;
  id: number;
}

/**
 * How an operation ended. A refusal or failure names Brain's error code; a
 * kind this build does not know decodes as `"unknown"`.
 */
export type HttpReceiptOutcome =
  | { kind: "ok" }
  | { kind: "refused"; code: string }
  | { kind: "failed"; code: string }
  | { kind: "unknown" };

/**
 * The receipt Brain attaches to an answer, as the HTTP surface reports it.
 *
 * Accounting only: which operation ran (`op`, by name), where its time went
 * (`stagesUs`, keyed by stage name), what it read and wrote, and how it ended.
 * The identity it ran under is not repeated here — `whoami` reports that.
 */
export interface HttpReceipt {
  /** The operation Brain ran, by name (`encode`, `recall`, ...). */
  op: string;
  /** Brain's id for this request, 32 lowercase hex digits. */
  serverRequestId: string;
  /** `true` when Brain answered from an earlier request with the same
   * idempotency key rather than running the operation again. */
  replayed: boolean;
  /** Microseconds spent per pipeline stage, keyed by stage name. */
  stagesUs: Record<string, number>;
  totalUs: number;
  memoriesRead?: number;
  memoriesWritten?: number;
  rowsScanned?: number;
  bytesRead?: number;
  bytesWritten?: number;
  providerCalls?: number;
  embedTokens?: number;
  cacheHits?: number;
  cacheMisses?: number;
  providerUsage: HttpProviderUsage[];
  schemaVersion?: number;
  schemaDecl?: HttpSchemaDecl;
  outcome: HttpReceiptOutcome;
}

// --- source context and assertion time -------------------------------------

export type TimePrecision =
  | "year"
  | "season"
  | "month"
  | "week"
  | "day"
  | "part_of_day"
  | "hour"
  | "minute"
  | "second"
  | "nanos"
  | "unknown"
  | "unknown_within_range";

export interface CivilDateTime {
  year: number;
  month: number;
  day: number;
  hour: number;
  minute: number;
  second: number;
  nanosecond: number;
}

export type TimePoint =
  | { civil: CivilDateTime; instant?: never }
  | { instant: bigint; civil?: never };
export type TimeZone = "floating" | { iana: string } | { offset: number };

/** A wall clock with no known offset is civil. */
export interface CreatedAt {
  value: TimePoint;
  precision: Exclude<TimePrecision, "unknown" | "unknown_within_range">;
  zone?: TimeZone | null;
}

export interface Source {
  id?: string;
  title?: string;
  partOf?: string;
}

export interface SourceAttachment {
  text: string;
  mediaType: string;
}

export interface AudienceMember {
  agent: string;
  primary: boolean;
}

export interface SourceSegment {
  span: Span;
  createdAt?: CreatedAt | null;
  creator?: string;
}

/** Source metadata for the utterance. Citation offsets address the utterance bytes. */
export interface SourceContext {
  createdAt?: CreatedAt | null;
  creator?: string;
  submitter?: string;
  audience?: AudienceMember[];
  source?: Source;
  attachments?: SourceAttachment[];
  lang?: string;
  region?: string;
  segments?: SourceSegment[];
  /** What kind of content the memory is. */
  sourceKind?: SourceKindWire;
  /** What kind of agent `creator` is. */
  creatorKind?: AgentKindWire;
  /** Everyone taking part in the content, at most 64. With no primary
   * `audience` member, the single participant other than the speaker is the
   * addressee. */
  participants?: string[];
  /** A group the content addresses as its reader, such as `"employees"`. */
  audienceGroup?: string;
  /** The principal an agent creator acts for. */
  onBehalfOf?: string;
  /** The organization the creator speaks for. */
  organization?: string;
}

export interface Span {
  start: number;
  end: number;
}

export type TimeBound =
  | "open"
  | "unknown"
  | "unresolved"
  | { known: TimePoint }
  | { uncertain: TimePoint };

export interface TimeAnchor {
  target: AssertionId;
  relation: "before" | "after" | "during" | "starts" | "ends" | "until";
  offset?: { exact: string } | { atMost: string } | null;
}

export interface AssertionId {
  /** Memory ID as decimal text. */
  memoryId: string;
  generation: bigint;
  ordinal: number;
}

/** The start is inclusive and the end is exclusive when those bounds are specified. */
export interface PromotedTime {
  start: TimeBound;
  end: TimeBound;
  precision: TimePrecision;
  approximate: boolean;
  span?: Span | null;
  anchor?: TimeAnchor | null;
  /** The cited expression, when the source text is visible. */
  text?: string | null;
}

export interface PromotedAssertion {
  id: AssertionId;
  time: PromotedTime | null;
}

export type Polarity = "positive" | "negative";
export type Modality =
  | "actual"
  | "possible"
  | "expected"
  | "intended"
  | "scheduled"
  | "desired"
  | "required"
  | "permitted"
  | "counterfactual"
  | "recommended"
  | "asked";
export type Recurrence = "single" | "recurring";

// --- encode ---------------------------------------------------------------
export interface EncodeInput {
  text: string;
  session?: bigint;
  sourceContext?: SourceContext;
  /** Caller-supplied request identifier. */
  clientRequestId?: string;
  /** `"ack"` (default) returns after the durable ack; `"derived"` waits for
   * async derivation and returns its `trace`. */
  wait?: WaitMode;
  /** Store the text even when the same text is already stored in the space.
   * Default false: a repeat returns the stored memory with `wasDeduplicated`. */
  allowDuplicates?: boolean;
}
export interface EncodeResult extends HttpMetadata {
  memoryId: string;
  wasDeduplicated: boolean;
  salience: number;
  kind: MemoryKind;
  ingestedAt: bigint;
  autoEdgesAdded: number;
  /** The log position the write committed at. */
  lsn: bigint;
  /** The id the deployment names the memory's space by. */
  spaceId: string;
  /** `null` for a sessionless memory. */
  sessionId: bigint | null;
  edgesOutCount: number;
  /** Fingerprint of the embedding model that embedded the text, lowercase hex. */
  embeddingModelFp: string;
  /** Derivation stages still to run for this memory. */
  pendingStages: StageKind[];
  /** Whether the space had an active schema for extraction at write time. */
  hasActiveSchema: boolean;
  /** Memories of the space still queued for embedding and extraction when the
   * write was acknowledged. */
  processingLag: number;
  /** Present when `wait` was `"derived"`. */
  trace?: EncodeTrace;
}

// --- encode trace ---------------------------------------------------------

/** What derivation did for one write, returned when `wait` is `"derived"`. */
export interface EncodeTrace {
  stages: EncodeTraceStage[];
  artifacts: EncodeTraceArtifacts;
  totalLatencyUs: number;
}
export interface EncodeTraceStage {
  name: string;
  status: TraceStatus;
  latencyUs: number;
  detail: string;
  artifact?: StageArtifact;
}
export interface EncodeTraceArtifacts {
  entities: EncodeTraceEntity[];
  statements: EncodeTraceStatement[];
  relations: EncodeTraceRelation[];
  indexes: EncodeTraceIndex[];
  dedup: EncodeTraceDedup;
}
export interface EncodeTraceEntity {
  id: string;
  /** `null` when no readable spelling is left. */
  name: string | null;
  typeQname: string;
}
export interface EncodeTraceStatement {
  id: string;
  subjectName: string | null;
  predicate: string;
  objectName: string | null;
  confidence: number;
  eventAtUnixNanos?: bigint;
}
export interface EncodeTraceRelation {
  sourceName: string | null;
  predicate: string;
  targetName: string | null;
  polarity: Polarity;
  modality: Modality;
}
export interface EncodeTraceIndex {
  name: string;
  status: TraceStatus;
}
export interface EncodeTraceDedup {
  wasDeduplicated: boolean;
  /** The memory the write collapsed onto (128-bit decimal string). */
  matchedMemoryId: string | null;
}

// --- recall ---------------------------------------------------------------
export interface RecallInput {
  query: string;
  /** `1..=1000` (the server rejects anything outside it). */
  maxResults?: number;
  subject?: string;
  /** Return Brain's read-pipeline trace as `RecallResult.trace`.
   *
   * It is large, and it does NOT scale with `maxResults`: the trace reports
   * every candidate each lane considered, so it grows with the size of the
   * space. A three-hit recall over ~700 memories measured 121 KB, nearly all
   * of it per-lane candidate lists. Leave it off in hot paths; switch it on
   * when chasing a bad answer. Free when off — the server only builds the
   * trace when asked. */
  includeTrace?: boolean;
  /** Enable one-hop graph scoring. Defaults to true. */
  includeGraph?: boolean;
  /** Attach each hit's memory-to-memory links as `MemoryResult.edges`. */
  includeEdges?: boolean;
  /** Include each hit's text (default true). */
  includeText?: boolean;
  /** The answer shape the caller wants. */
  want?: Want;
  /** The `(subject, predicate)` cell the question is about. Declaring one is
   * what makes a claim shape (`singular`, `set`, `scalar`, `empty`) reachable. */
  resolvedCell?: RecallCell;
  /** The hex cursor from a previous answer's `claimsNextCursor`, sent back exactly. */
  claimsCursor?: string;
  /** Floor a claim's confidence must clear, `[0, 1]`. */
  confidenceThreshold?: number;
  /** Only memories written in these sessions. */
  sessionFilter?: bigint[];
  /** Only memories newer than this unix-nanosecond instant. */
  ageBoundUnixNanos?: bigint;
  /** Read the space as it was recorded at this unix-nanosecond instant. */
  asOfRecordTimeUnixNanos?: bigint;
  /** Only memories of these kinds. */
  kinds?: Named<MemoryKind>[];
  speaker?: string;
  entity?: string;
  state?: MemoryStateFilter;
  /** Floor a memory's salience must clear. */
  salienceFloor?: number;
  /** When the asked-about memories were said: a range or the instant the
   * question is asked at. Memories said inside rank higher; none is removed.
   * A window naming neither form, both, or an empty range is refused with
   * 400. */
  timeWindow?: RecallTimeWindow;
}
/**
 * A recall's said-at window, in signed Unix nanoseconds. Either a range
 * (`fromUnixNanos` inclusive and/or `untilUnixNanos` exclusive, and the cue's
 * own dates are not read) or only `referenceUnixNanos`, the instant the
 * question is asked at, against which the cue's dates are placed. An unset
 * bound is omitted from the request.
 */
export interface RecallTimeWindow {
  fromUnixNanos?: bigint;
  untilUnixNanos?: bigint;
  referenceUnixNanos?: bigint;
}
/** A `(subject, predicate)` cell a recall reads claims from. */
export interface RecallCell {
  subject: string;
  predicate: string;
}
/** A claim in force (or displaced) for the cell a recall declared. */
export interface RecallClaim {
  statementId: string;
  objectLabel: string;
  objectEntityId: string | null;
  /** The typed literal the claim states (a `time` such as `"T09:30"`, text, an
   * amount), so a caller compares values by type, never by the label; absent
   * for an entity object. */
  objectValue?: StatementValue | null;
  state: ClaimState;
  /** `negative`: the subject does not hold the value. A denied claim is never
   * a member of a `singular`, `set` or `contested` answer, so render it as
   * "not X" or hide it, never as the value held. */
  polarity: Polarity;
  tier: TrustTier;
  confidence: number;
  validFromUnixNanos: bigint;
  validToUnixNanos: bigint;
  /** Memory ids the claim rests on (128-bit decimal strings). */
  evidence: string[];
}
/** A memory-to-memory link on a recalled hit. */
export interface RecallEdge {
  /** The linked memory's id (128-bit decimal string). */
  target: string;
  kind: EdgeKind;
  weight: number;
}
export interface ExchangeMember {
  memoryId: string;
  text: string | null;
  createdAt?: CreatedAt | null;
  assertion?: PromotedAssertion | null;
  ingestedAt: bigint;
  creator: string | null;
  /** What the turn's attachments are described as, in the order they were
   * supplied; absent when it has none or its text was withheld. */
  attachments?: SourceAttachment[];
  matched: boolean;
}

/** Most claims one recall hit carries. */
export const MAX_RECALL_HIT_CLAIMS = 6;
/** Most citing memories a claim lists; `sources.count` keeps the rest. */
export const MAX_RECALL_LISTED_CLAIM_SOURCES = 3;
/** Most entity classes an entity claim value carries. */
export const MAX_RECALL_VALUE_CLASSES = 2;
/** Longest occurrence quote, in UTF-8 bytes. */
export const MAX_RECALL_OCCURRENCE_QUOTE_BYTES = 160;
/** Most graph paths one recall response carries. */
export const MAX_RECALL_PATHS = 6;
/** Most relations one graph path crosses. */
export const MAX_RECALL_PATH_EDGES = 8;
/** Most evidence memories one path edge lists. */
export const MAX_RECALL_EDGE_MEMORIES = 2;

/** An entity a recall claim or set names. */
export interface RecallEntityRef {
  /** The entity's UUID. */
  id: string;
  /** The entity's canonical name; `null` when it is unnamed. */
  name: string | null;
  /** The entity's open, coarse kind (`person`, `place`, `thing` or a user
   * label); `null` when no labelled evidence created it. */
  kind: string | null;
}

/** How many current values a property holds. */
export type RecallPropertyCardinality = "one" | "many" | "unknown";

/** The relation a claim states, by `class`: what the holder has, a property
 * with one value at a time or many, a coined predicate sense, or a predicate
 * the space's schema declares. */
export type RecallClaimRelation =
  | { class: "holding"; label: string }
  | { class: "property"; label: string; cardinality: RecallPropertyCardinality }
  | { class: "sense"; label: string }
  | { class: "declared"; label: string }
  | { class: "unknown"; label: string };

/** The value a claim states, by `type`. */
export type RecallClaimValue =
  /** A resolved entity and at most two of its classes (warfarin has class `anticoagulant`). */
  | { type: "entity"; entity: RecallEntityRef; classes: string[] }
  /** Text the claim states as written. */
  | { type: "literal"; text: string }
  /** An exact decimal amount, or the range `value..=high`, in `unit`. */
  | { type: "quantity"; value: string; high: string | null; unit: string | null }
  /** A stated time in its ISO 8601 / EDTF form. */
  | { type: "time"; stated: string }
  | { type: "unknown" };

/** Whether a claim reports an event or a state. */
export type RecallClaimKind = "event" | "state" | "unknown";

/** Whether a claim is in force when the recall runs: `ended` when its
 * validity window closed, `superseded` when a later claim in its cell
 * displaced it, `contested` when its cell is disputed and none is current. */
export type RecallClaimCurrency = "current" | "ended" | "superseded" | "contested" | "unknown";

/** One memory that cites a claim. */
export interface RecallClaimSource {
  /** Decimal memory id. */
  memoryId: string;
  sessionOrdinal: number | bigint | null;
}

/** How many memories cite a claim; `first` lists exactly
 * `min(count, 3)` of them. */
export interface RecallClaimSources {
  count: number;
  first: RecallClaimSource[];
}

export type RecallAssertionTimeAnchor =
  | { type: "absolute" }
  | { type: "source_created" | "source_recorded"; at: TimePoint | null }
  | { type: "assertion"; ordinal: number; relation: TimeAnchor["relation"] };

export type RecallAssertionTimeAxis = "occurred" | "valid" | "recorded";

export type RecallAssertionTime =
  | { state: "unknown"; axis: RecallAssertionTimeAxis }
  | {
      state: "stated";
      axis: RecallAssertionTimeAxis;
      start: TimeBound;
      end: TimeBound;
      precision: TimePrecision;
      approximate: boolean;
      anchor: RecallAssertionTimeAnchor;
    };

export interface RecallCitedAssertionTime {
  assertionId: AssertionId;
  citation: Span;
  time: RecallAssertionTime;
  recordedAtUnixNanos: bigint;
}

/** One claim a recalled memory evidences, attributed to its holder. */
export interface RecallHitClaim {
  /** The entity the claim is about or that holds the value; `null` when the
   * subject is not a resolved entity. */
  holder: RecallEntityRef | null;
  /** The subject as the citing memory spells it. */
  subjectText: string;
  relation: RecallClaimRelation;
  value: RecallClaimValue;
  /** Whether the source affirms the claim or denies it. */
  polarity: Polarity;
  /** Whether the claim is actual or qualified (intended, possible, ...). */
  modality: Modality;
  kind: RecallClaimKind;
  /** The claim's absolute event time; `null` when it states none. */
  eventAtUnixNanos: bigint | null;
  /** Up to three cited assertion times. */
  assertionTimes: RecallCitedAssertionTime[];
  currency: RecallClaimCurrency;
  sources: RecallClaimSources;
}

/**
 * `relation` reads claims with the holder as subject. `relation_of` reads
 * claims with the holder as object and returns their subjects as members.
 * `class` reads the holder's values of one entity class. `holds` reads
 * everything the holder holds.
 */
export type RecallSetReadingKind = "relation" | "relation_of" | "class" | "holds" | "unknown";

/** One way the words in a cue span bound. */
export interface RecallSetReading {
  /** The relation, class or holds label. */
  label: string;
  kind: RecallSetReadingKind;
}

/** Counts of the holder's occurrences under a cue span. */
export interface RecallSetOccurrences {
  /** Distinct occurrences, counted once regardless of how often they were told. */
  occurrences: number;
  /** Recurring happenings, such as "every morning", which make the count open-ended. */
  openEnded: number;
  /** Possible restatements told in a separate conversation window with no overlapping stated day. */
  possiblyRestated: number;
}

/** One span of the cue and the ways its words bound. */
export interface RecallSetSpan {
  readings: RecallSetReading[];
  /** True only after a complete check finds no admitted member satisfying this span together with the kept spans. */
  relaxed: boolean;
  /** The holder's occurrences under these readings. Absent for holdings and facts. */
  occurrences?: RecallSetOccurrences;
}

/** `object` means the member is what the holder has. `subject` means the holder is the claim's object. */
export type RecallMemberRole = "object" | "subject" | "unknown";

/** Where the words that support a set member can be read. */
export type RecallMemberEvidence =
  | {
      type: "hit";
      /** Zero-based rank of the page hit whose memory tells the member. */
      rank: number;
    }
  | {
      type: "quote";
      /** Decimal memory ID of one of the member's listed occurrences. */
      memoryId: string;
      /** Text quoted from that occurrence, at most 160 UTF-8 bytes. Null when `includeText` is false. */
      text: string | null;
    }
  | { type: "unknown" };

/** One occurrence of a set member. */
export interface RecallSetOccurrence {
  /** Decimal memory id. */
  memoryId: string;
  sessionOrdinal: number | bigint | null;
  /** The event or source time in nanoseconds, when known. */
  atUnixNanos: bigint | null;
}

/** One member of a set and where it occurred. */
export interface RecallSetMember {
  claim: RecallHitClaim;
  role: RecallMemberRole;
  /** The earliest occurrences, up to what fits the response budget. */
  occurrences: RecallSetOccurrence[];
  /** All occurrences the reader may see, including those omitted from the list. */
  occurrenceTotal: number;
  evidence: RecallMemberEvidence;
}

/**
 * `budget` means the response spent its byte budget and `total` is exact.
 * `deadline` means the request deadline stopped the read and `total` is a
 * lower bound. The deadline takes precedence over the budget.
 */
export type RecallSetTruncation = "budget" | "deadline" | "unknown";

/** The members a holder has under its bound cue spans. */
export interface RecallSet {
  holder: RecallEntityRef;
  spans: RecallSetSpan[];
  members: RecallSetMember[];
  /** Members found. This is a lower bound if the read reached its deadline. */
  total: number;
  /** Why members or occurrences were cut, or null when none were cut. */
  truncation: RecallSetTruncation | null;
}

/** Why a walk stopped before a path took every relation of the chain:
 * `deadline` when the request's deadline came before the next read, `rows`
 * when the recall's graph row allowance was spent, `no_edge` when no live
 * claim continues the path, `kind_mismatch` when the path's last entity is not
 * of the class the query asks for. */
export type RecallPathStop = "deadline" | "rows" | "no_edge" | "kind_mismatch" | "unknown";

/** Whether a path took every relation of the chain: `complete`, or `partial`
 * after `reached` of the chain's `of` relations, then `stop`. Only a path
 * stopped by `kind_mismatch` reaches every relation. */
export type RecallPathCompletion =
  | { state: "complete" }
  | { state: "partial"; reached: number; of: number; stop: RecallPathStop }
  | { state: "unknown" };

/** A memory that evidences a path edge. */
export interface RecallPathMemory {
  /** Decimal memory id. */
  memoryId: string;
  /** The cited text, at most 160 UTF-8 bytes; `null` when the memory's text
   * could not be read or the request set `includeText` to false. */
  quote: string | null;
}

export type RecallPathEdgeEvidence =
  | { type: "claim"; statementId: string }
  | {
      type: "assertion_relation";
      relationId: string;
      fromRole: RelationRole;
      toRole: RelationRole;
      time: RecallAssertionTime;
    };

/** One relation a path crossed: `from` is the end the path entered at, `to` the
 * end it left by. */
export interface RecallPathEdge {
  evidence: RecallPathEdgeEvidence;
  relation: RecallClaimRelation;
  /** `forward` when `from` is the claim's subject, `backward` when it is the
   * claim's object. */
  direction: "forward" | "backward" | "unknown";
  from: RecallEntityRef;
  to: RecallClaimValue;
  /** The first admitted memories citing the claim, in source order, at most
   * two; empty for a claim stated directly. */
  memories: RecallPathMemory[];
}

/** The subject a graph path starts from. */
export interface RecallPathAnchor {
  entity: RecallEntityRef;
  /** The position of the query's subject operand the anchor binds. */
  operand: number;
  /** The query's subject named several entities and this is one of them;
   * an answer reached from it is not certain. */
  ambiguous: boolean;
}

/** One discovery or checked path through a chain of relations from a bound
 * subject. A checked path carries one admitted source from the response per
 * edge. A complete path's `answer` is the far end of its last edge. A partial
 * path lists exactly the `reached` edges and has a `null` answer. */
export interface RecallPath {
  anchor: RecallPathAnchor;
  edges: RecallPathEdge[];
  answer: RecallClaimValue | null;
  completion: RecallPathCompletion;
  /** For discovery, the product of edge weights measures evidence support.
   * A checked path has score zero because its proof is unranked. */
  score: number;
  /** Edges read from a relation range with more rows than the walk's share. */
  truncatedSteps: number;
}

/** A part of a recall response's evidence: the claims on its hits, or its
 * sets. */
export type RecallTraceEvidencePart = "claims" | "sets" | "unknown";
export interface RecallRelation {
  fromName: string | null;
  predicate: string;
  toName: string | null;
  polarity: Polarity;
  modality: Modality;
}
export interface RecallGraph {
  entities: unknown[];
  statements: unknown[];
  relations: RecallRelation[];
}
/** One recalled memory. `RecallResult.memories` keeps Brain's order:
 * `fusedScore` descending leads it, but the reranker, a diversity pass for list
 * questions and off-topic graph-only hits can reorder it, so `fusedScore` is
 * not monotonic down the list. */
export interface MemoryResult
  extends Omit<MemoryListItem, "text" | "spaceId" | "speaker" | "source"> {
  creator: string | null;
  text: string;
  /** What the memory's attachments are described as, in the order they were
   * supplied; recall searches them with the text. Absent when it has none. */
  attachments?: SourceAttachment[];
  score: number;
  matchedQuestion: MatchedQuestion | null;
  /** Cosine similarity between the query and this memory from the semantic
   * lane. `0` for a hit found without the semantic lane. It never decides
   * the order. */
  similarityScore: number;
  /** Reciprocal-rank fusion of every retriever lane that found the hit: the
   * primary ranking score, higher first. An unbounded sum, not a probability.
   * Always present. */
  fusedScore: number;
  /** The cross-encoder reranker's raw score for this hit; `null` when the
   * reranker did not score it (it did not run, or the hit was outside its
   * window). */
  rerankScore: number | null;
  confidence: number;
  /** What this memory is connected to, when `includeGraph` was set. */
  graph?: RecallGraph;
  /** The id the deployment names the memory's space by. */
  spaceId: string | null;
  /** Memory-to-memory links, when `includeEdges` was set; otherwise `null`. */
  edges: RecallEdge[] | null;
  /** The retriever lanes that found this hit. */
  contributingRetrievers: RetrieverName[];
  /** The claims this memory evidences that helped retrieve it, each
   * attributed to its holder; at most six, empty when none did. */
  claims: RecallHitClaim[];
  exchange: ExchangeMember[];
  lsn: bigint;
  flags: number;
  consolidatedAtUnixNanos: bigint | null;
  createdAt?: CreatedAt | null;
  assertion?: PromotedAssertion | null;
  edgesOutCount: number;
  edgesInCount: number;
}

export interface MatchedQuestion {
  ordinal: number;
  source: "hyde" | "turn";
  text: string;
  /** The bytes of the memory's text that answer the question. */
  answerRange: { start: number; end: number };
}

// --- recall trace ---------------------------------------------------------

/** An item a trace names: its kind, and its id (a decimal string for a
 * memory, a UUID otherwise). */
export interface TraceItem {
  kind: TraceItemKind;
  id: string;
}
export interface RecallTraceScorerPromotion {
  scorer: string;
  memoryIds: string[];
}

export interface RecallTraceScore {
  memoryId: string;
  beforeWeight: number;
  afterWeight: number | null;
  rankBeforeDiversity: number | null;
  rankAfterDiversity: number | null;
}

export interface RecallTraceCosineScale {
  answering: number;
  other: number;
  floor: number | null;
}

/** The evidence for a judged candidate, identified by a decimal memory ID. */
export interface RecallTraceHitEvidence {
  memoryId: string;
  cosine: number | null;
  memory: number | null;
  questionCosine: number | null;
  question: number | null;
  statementCosine: number | null;
  statement: number | null;
  terms: number | null;
  structured: boolean;
  confidence: number;
}

/** The measured scales and the evidence of each judged candidate in rank order. */
export interface RecallTraceRelevance {
  verdict: Exclude<Relevance, "unknown">;
  memoryScale: RecallTraceCosineScale | null;
  questionScale: RecallTraceCosineScale | null;
  statementScale: RecallTraceCosineScale | null;
  hits: RecallTraceHitEvidence[];
}

/** The observations kept from one section and the total seen. */
export interface RecallTraceSection<T> {
  observed: number | bigint;
  rows: T[];
  truncated: boolean;
}

export interface RecallTraceOverlay {
  transactionId: string;
  frontier: number | bigint;
}

export interface RecallTraceIdentity {
  buildId: string;
  queryId: string;
  namespaceId: string;
  spaceId: string;
  generationId: string;
  recordsFrontier: number | bigint;
  overlay?: RecallTraceOverlay;
}

export type RecallTraceSlotResolution<T> =
  | { status: "unknown" }
  | { status: "ambiguous"; matches: number | bigint }
  | { status: "resolved"; value: T };

export type RecallTraceSlot =
  | {
      kind: "subject";
      operand: number;
      direction?: 0 | 1;
      resolution: RecallTraceSlotResolution<string>;
    }
  | { kind: "relation" | "answer_type"; resolution: RecallTraceSlotResolution<number> }
  | {
      kind: "time";
      resolution: RecallTraceSlotResolution<{
        fromUnixNanos?: number | bigint;
        untilUnixNanos?: number | bigint;
      }>;
    }
  | { kind: "shape"; resolution: RecallTraceSlotResolution<0 | 1 | 2 | 3> };

export type RecallTraceLaneBudget = Omit<WireRecallTraceLaneBudget, "ceiling" | "consumed"> & {
  ceiling: number | bigint;
  consumed: number | bigint;
};

export type RecallTraceEvidenceId =
  | { memory: string }
  | { fact: string }
  | { event: string }
  | { episode: string };

export interface RecallTraceDisposition {
  lane: RecallTraceLane;
  admission: RecallTraceAdmission;
  count: number | bigint;
  sourceMemoryId?: string;
  documentId?: string;
  documentKind?: TraceDocumentKind;
  evidence?: RecallTraceEvidenceId;
}

export interface RecallTraceRanks {
  memoryId: string;
  backend?: TraceReadBackend;
  lane?: RecallTraceLane;
  rawRank?: number;
  fusedRank?: number;
  weightedRank?: number;
}

export interface RecallTraceCoverageRow {
  memoryId: string;
  windowAnchorId: string;
  decision: RecallTraceCoverageDecision;
  newEvidence?: RecallTraceSection<RecallTraceEvidenceId>;
}

export interface RecallTraceCitation {
  memoryId: string;
  span: TraceSpan;
}

export interface RecallTraceHydration {
  windowAnchorId: string;
  outcome: RecallTraceHydrationOutcome;
  tokensUsed: number | bigint;
  witnesses?: RecallTraceSection<RecallTraceCitation>;
}

/** Bounded observations from the multihop recall pipeline. */
export interface MultihopRecallTrace {
  identity: RecallTraceIdentity;
  slots?: RecallTraceSection<RecallTraceSlot>;
  clauses?: RecallTraceSection<RecallTraceClause>;
  lanes?: RecallTraceSection<RecallTraceLaneBudget>;
  dispositions?: RecallTraceSection<RecallTraceDisposition>;
  ranks?: RecallTraceSection<RecallTraceRanks>;
  coverage?: RecallTraceSection<RecallTraceCoverageRow>;
  hydration?: RecallTraceSection<RecallTraceHydration>;
}

export interface RecallTraceDiagnostics {
  lexicalTerms: string[];
  scorerPromotions: RecallTraceScorerPromotion[];
  scores: RecallTraceScore[];
  graphSeedIds: string[];
  graphPeerIds: string[];
  graphTruncations: number;
  multihop?: MultihopRecallTrace;
  /** How a passage recall judged whether it found an answer. */
  relevance?: RecallTraceRelevance;
  /** Parts of the response's evidence a read fault left out; empty when it
   * carries every claim and set the recall read. */
  omittedEvidence: RecallTraceEvidencePart[];
}

/** How one memory was reached: `seed -[r1]-> entity -[r2]-> target`.
 * Memory ids are decimal strings; statement and entity ids are UUIDs. */
export interface RecallTraceHopPath {
  seed: string;
  /** The seed's statement binding the entity; `null` when the seed binds it by
   * mention only. */
  r1: string | null;
  entity: string;
  /** The target's statement binding the entity; `null` when the target is
   * reached through a mention or a witnessed spelling. */
  r2: string | null;
  target: string;
  /** The seed's fused score times the cue's similarity to the target's evidence. */
  pathScore: number;
  /** Edges from the seed: always 2. */
  depth: number;
  /** Whether the target entered the ranking through this path; `false` when a
   * direct lane had already found it. */
  admitted: boolean;
}

/** The second hop: seed memory, bridge entity, target memory. */
export interface RecallTraceHop {
  /** Index reads spent; never more than the hop's fixed bound. */
  reads: number;
  /** Bridges skipped because more memories mention them than one bridge may reach. */
  hubsSkipped: number;
  /** Steps refused because the target's text does not witness a spelling
   * consistent with the seed's. */
  stepsRejectedByWitness: number;
  /** One path per reached memory, strongest first. */
  paths: RecallTraceHopPath[];
}

/** Work performed by the occurrence walk and the second hop. */
export interface RecallTraceOccurrence {
  seeds: number;
  /** Reached memories no direct lane found, admitted below every lane candidate. */
  admissions: number;
  /** Distinct memories the walk and the hop reached, lane-found ones included. */
  reached: number;
  visited: number;
  cap: "record_seeds" | "peers" | "visited" | "candidates" | "hydration" | "deadline" | null;
  hop: RecallTraceHop;
}

/** Brain's read-pipeline trace, returned when `includeTrace` was set. */
export interface RecallTrace {
  occurrence: RecallTraceOccurrence;
  diagnostics: RecallTraceDiagnostics;
  retrievers: RecallTraceRetriever[];
  spaceReads: RecallTraceSpaceRead[];
  filterChain: RecallTraceFilterChain;
  rerank: RecallTraceRerank | null;
  totalLatencyMs: number;
  fusion: RecallTraceFusion | null;
  assembly: RecallTraceAssembly;
  resolution: RecallTraceResolution;
  embed: RecallTraceEmbed;
  /** Discovery graph walk trace when one ran. Checked paths omit this trace. */
  walk?: RecallTraceWalk;
}

/** One depth of a graph walk. */
export interface RecallTraceWalkDepth {
  /** Index rows this depth was allowed. */
  rowsAllowed: number;
  rowsRead: number;
  statesExpanded: number;
  /** States left unexpanded when the depth's allowance ran out. */
  pruned: number;
  /** Range reads that left rows past their share unread. */
  truncated: number;
}

/** Claims the walk read and did not step, by reason. */
export interface RecallTraceWalkRefusals {
  superseded: number;
  denied: number;
  modality: number;
  unbound: number;
  notAdmitted: number;
  /** Terminal claims whose event falls outside the query's event window. */
  outOfWindow: number;
}

/** What a recall's graph walk did. */
export interface RecallTraceWalk {
  /** One entry per depth the walk reached, in order. */
  depths: RecallTraceWalkDepth[];
  refused: RecallTraceWalkRefusals;
  /** Edges skipped because their far entity was already on the path. */
  cyclesSkipped: number;
  /** Steps refused because the bridge entity's spellings in the two edges'
   * evidence do not nest. */
  witnessRejects: number;
  /** Why the walk stopped before every state took every relation, at the
   * one-based depth whose read it did not make; `null` when it ran out of
   * states to expand. */
  stop: { reason: RecallPathStop; depth: number } | null;
  /** Range reads, each one relation sense at one end of one entity. */
  reads: number;
  elapsedUs: number;
  /** The slowest single range read. */
  slowestReadUs: number;
  /** One entry per path on the response, in response order: whether it is
   * complete, and the page places its evidence memories took that no lane
   * had filled. */
  paths: { complete: boolean; reserved: number }[];
}
export interface RecallTraceRetriever {
  name: RetrieverName;
  /** The lane this entry reports: several statement lanes share the
   * `statement` name, and `hype` is the answered-question lane. */
  lane: RecallTraceLane;
  status: RetrieverStatus;
  statusDetail: string;
  latencyMs: number;
  candidateCount: number;
  candidates: RecallTraceCandidate[];
}
export interface RecallTraceCandidate {
  kind: TraceItemKind;
  id: string;
  text: string;
  score: number;
}
export interface RecallTraceSpaceRead {
  /** The id the deployment names the space by; `null` when it has no name to report. */
  spaceId: string | null;
  tip: RecallTraceSpaceTip | null;
  coverage: Coverage;
  strategy: ReadStrategy;
  framesOpened: number | null;
  /** Rows the read took from the space: every row an exact scan visited, or
   * every candidate an index probe re-read; `null` without a scan report. */
  rowsVisited: number | bigint | null;
  rowsScored: number | null;
  rowsDroppedDead: number | null;
  hits: number;
  latencyMicros: number;
  /** The access path the plan chose for this read before it ran, beside what
   * `strategy`, `coverage` and the counters report it carried out; `null`
   * when the read was not planned from the space's statistics. */
  planned: RecallTraceVectorPlan | null;
  /** Measured work of an executed disk IVF probe. */
  diskIvf?: RecallTraceDiskIvf;
}
/** Measured list and rerank work of a disk IVF probe. */
export interface RecallTraceDiskIvf {
  plannedLists: number | bigint;
  listsRead: number | bigint;
  chunksOpened: number | bigint;
  chunksErased: number | bigint;
  codesScored: number | bigint;
  rowsOpened: number | bigint;
  rowsReranked: number | bigint;
  bytesRead: number | bigint;
  cacheHits: number | bigint;
  cacheTemperature: IvfCacheTemperature;
  ioWaitUs: number | bigint;
  hopUs: number | bigint;
  complete: boolean;
}
/** The memory-vector access path a recall planned for one space. */
export interface RecallTraceVectorPlan {
  path: VectorPath;
  /** Which rows feed the path and how the read's filter is applied. */
  regime: VectorRegime;
  /** The probe beam of an `"ann"` path; `null` on every other path. */
  ef: number | null;
  /** Committed memory rows the plan counted: the counted matches for an
   * `"over_matches"` or `"match_aware"` regime, else the space's rows. A
   * transaction's own pending writes are scored beside them and not counted.
   * `null` when the plan had no row count. */
  rows: number | bigint | null;
  /** The planned cost of the path in microseconds: the whole exact scan for
   * `"exact"` and `"exact_bounded"`, one probe with its re-scores for
   * `"ann"`; `null` while the shard has not measured that cost. */
  estimateMicros: number | bigint | null;
  /** The part of the request's remaining time the read may spend, in
   * microseconds; `null` when the read runs to the request deadline. */
  shareMicros: number | bigint | null;
  /** The plan asked for the space's approximate index to be built for later
   * reads. */
  indexWanted: boolean;
}
export interface RecallTraceSpaceTip {
  frames: number;
  rows: number;
}
/** `before` counts every fused candidate; each one is either returned or
 * named in exactly one `droppedBy*` list (each list holds at most 64 ids; the
 * counts are exact). */
export interface RecallTraceFilterChain {
  before: number;
  /** Candidates whose salience at the read time reaches the recall's floor. */
  afterSalience: number;
  afterType: number;
  afterTemporal: number;
  afterConfidence: number;
  afterTombstone: number;
  afterSupersession: number;
  afterAsOf: number;
  /** Candidates left once every consolidated memory whose sources all rank
   * ahead of it is withheld. */
  afterSummary: number;
  afterLimit: number;
  droppedBySalience: TraceItem[];
  droppedByType: string[];
  droppedByTemporal: string[];
  droppedByConfidence: string[];
  droppedByTombstone: string[];
  droppedBySupersession: TraceItem[];
  droppedByAsOf: TraceItem[];
  droppedBySummary: TraceItem[];
  droppedByLimit: TraceItem[];
}
export interface RecallTraceRerank {
  applied: boolean;
  candidates: number;
  latencyMs: number;
  beforeOrder: string[];
  afterOrder: string[];
}
export interface RecallTraceFusion {
  items: RecallTraceFusionItem[];
}
export interface RecallTraceFusionItem {
  memoryId: string;
  rrfScore: number;
  laneScores: LaneScore[];
}
export interface LaneScore {
  retriever: RetrieverName;
  score: number;
}
export interface RecallTraceAssembly {
  graphOnly: string[];
  statementSourced: RecallTraceStatementSource[];
  projectorDropped: RecallTraceProjectorDrop[];
  orderIntoResolution: string[];
}
export interface RecallTraceStatementSource {
  memoryId: string;
  statementId: string;
  fusedRank: number;
  fusedScore: number;
}
export interface RecallTraceProjectorDrop {
  item: TraceItem;
  cause: ProjectorDropCause;
}
export interface RecallTraceResolution {
  outcome: ResolutionOutcome;
  gaps: RecallTraceGap[];
}
export interface RecallTraceGap {
  item: TraceItem;
  reason: DropReason | null;
}
/** The cache-only query vector lookup in a traced recall. */
export interface RecallTraceEmbed {
  /** Zero for RECALL. */
  cueLatencyMs: number;
  /** Wall-time of the local query vector cache lookup, in milliseconds. */
  queryLatencyMs: number;
  /** False for RECALL. */
  queryReusedCue: boolean;
  /** False for RECALL. */
  queryHedgeFired: boolean;
  /** False for RECALL. */
  queryHedgeWon: boolean;
  /** Whether no eligible cached query vector was available for the cue. */
  semanticUnavailable: boolean;
}

export type RecallCheckedStop =
  | "unbound"
  | "binding_budget"
  | "unavailable"
  | "deadline"
  | "row_budget"
  | "work_budget"
  | "frontier_budget"
  | "page_budget"
  | "source_unavailable"
  | "unsupported_projection"
  | "premise_unproven"
  | "execution";

export type RecallCheckedValue =
  | { type: "claim"; value: Exclude<RecallClaimValue, { type: "unknown" }> }
  | { type: "boolean"; value: boolean }
  | { type: "statement"; value: StatementObject };

export interface RecallCheckedRow {
  value: RecallCheckedValue;
  /** Decimal memory IDs in citation order. */
  sources: string[];
}

export type RecallCheckedAnswer =
  | { state: "value"; row: RecallCheckedRow }
  | { state: "list"; rows: RecallCheckedRow[] }
  | { state: "count"; count: bigint; sources: string[] }
  | { state: "absent" }
  | { state: "ambiguous" }
  | { state: "incomplete"; reason: RecallCheckedStop };

export interface RecallResult extends HttpMetadata {
  /**
   * The shape of the answer.
   *
   * A claim shape is reachable only when the caller declares the
   * `(subject, predicate)` cell the question is about
   * ({@link RecallInput.resolvedCell}); without one the answer is
   * `"passages"`. `"empty"` means a declared cell held no claim in force,
   * which is a different answer from `"passages"` with no memories.
   */
  shape: AnswerShape;
  /**
   * Whether every memory the answer rests on is in `memories`.
   *
   * `false` means *this is the answer and it is not all of the evidence*: a
   * filter, the result bound, the token budget or a declining retriever lane
   * removed some. For a `"passages"` answer the returned set IS the evidence,
   * so any drop makes it false — most often because `maxResults` cut a longer
   * list. It never changes the shape.
   */
  evidenceComplete: boolean;
  /** Whether a `"passages"` answer found anything that answers the query. */
  relevance: Relevance;
  /** Whether the entities the query names hold the facts that answer it;
   * absent when the recall did not check: a cell, event or scalar answer, or
   * a query that names no known entity. */
  premise?: RecallPremise;
  memories: MemoryResult[];
  /** Whether the declared shape was honoured, displaced, or never declared. */
  shapeDisposition: ShapeDisposition;
  /** Why a declared cell answered `"empty"`. */
  emptyReason?: EmptyReason;
  /** The state that removed the last claim in force, on an empty cell. */
  emptiedByState?: ClaimState;
  /** The cell the answer was read from. */
  cell?: RecallCell;
  /** The claims read from the declared cell. */
  claims: RecallClaim[];
  /** Sets bound by the query, with members and occurrences limited by the response byte budget. */
  sets: RecallSet[];
  /** Discovery paths or one complete checked path from the final frame,
   * at most six. Discovery lists complete paths before partial ones, each
   * group by descending score. */
  paths: RecallPath[];
  checkedAnswer: RecallCheckedAnswer | null;
  /** The hex cursor for the next page of claims; absent on the last page.
   * Send it back as `claimsCursor`. */
  claimsNextCursor?: string;
  isFinal: boolean;
  cumulativeCount: number;
  estimatedRemaining?: number;
  /** The read-pipeline trace, present when `includeTrace` was requested. */
  trace?: RecallTrace;
  /** The space's settled watermark when the read started: every write at or
   * below it is fully visible to this read (meaning, links, facts). A memory
   * matched by text can be newer. */
  settledThroughLsn: bigint;
  /** The space's newest accepted write when the read started. */
  acceptedWriteLsn: bigint;
  /** The part of the read pipeline this answer was read without; absent when
   * the recall ran whole. */
  degraded?: RecallDegraded;
}

/** Decode the recall watermarks, which the edge always sends as canonical
 * decimal strings; an absent or malformed watermark is a protocol error. A
 * traced recall's space reads are checked too. */
export function decodeRecallResult(value: RecallResult): RecallResult {
  const wire = value as unknown as Record<string, unknown>;
  if (value.trace != null) checkRecallSpaceReads(value.trace.spaceReads);
  return {
    ...value,
    checkedAnswer: decodeCheckedAnswer(wire.checkedAnswer),
    settledThroughLsn: decimalU64(wire.settledThroughLsn, "settledThroughLsn", invalidRecallField),
    acceptedWriteLsn: decimalU64(wire.acceptedWriteLsn, "acceptedWriteLsn", invalidRecallField),
  };
}

function invalidRecallField(field: string): never {
  throw new BrainHttpError(0, "protocol", `invalid recall field: ${field}`);
}

function checkCheckedSources(sources: unknown): asserts sources is string[] {
  if (!Array.isArray(sources) || !sources.every(isDecimalMemoryId)) {
    invalidRecallField("checkedAnswer.sources");
  }
}

function checkCheckedStatement(object: unknown): void {
  const field = "checkedAnswer.row.value.statement";
  if (!isJsonObject(object)) invalidRecallField(field);
  switch (object.kind) {
    case "entity":
    case "statement":
      if (typeof object.id !== "string") invalidRecallField(field);
      return;
    case "memory":
      if (!isDecimalMemoryId(object.id)) invalidRecallField(field);
      return;
    case "value": {
      if (!isJsonObject(object.value)) invalidRecallField(field);
      const { type, value } = object.value;
      switch (type) {
        case "text":
        case "blob":
        case "time":
          if (typeof value === "string") return;
          break;
        case "float":
          if (typeof value === "number" && Number.isFinite(value)) return;
          break;
        case "bool":
          if (typeof value === "boolean") return;
          break;
        case "unix_nanos":
          if (typeof value === "bigint" && isU64(value)) return;
          break;
        case "integer":
          if (typeof value === "bigint" && value >= -(1n << 63n) && value < 1n << 63n) return;
          break;
      }
      break;
    }
  }
  invalidRecallField(field);
}

function checkCheckedRow(row: unknown): asserts row is RecallCheckedRow {
  const field = "checkedAnswer.row.value";
  if (!isJsonObject(row) || !isJsonObject(row.value)) invalidRecallField(field);
  checkCheckedSources(row.sources);
  const { type, value } = row.value;
  switch (type) {
    case "claim":
      checkClaimValue(value, field);
      switch (value.type) {
        case "entity":
          return;
        case "literal":
          if (typeof value.text === "string") return;
          break;
        case "quantity":
          if (
            typeof value.value === "string" &&
            (value.high === null || typeof value.high === "string") &&
            (value.unit === null || typeof value.unit === "string")
          )
            return;
          break;
        case "time":
          if (typeof value.stated === "string") return;
          break;
      }
      break;
    case "boolean":
      if (typeof value === "boolean") return;
      break;
    case "statement":
      checkCheckedStatement(value);
      return;
  }
  invalidRecallField(field);
}

function decodeCheckedAnswer(answer: unknown): RecallCheckedAnswer | null {
  if (answer === null) return null;
  if (!isJsonObject(answer)) invalidRecallField("checkedAnswer");
  switch (answer.state) {
    case "value":
      checkCheckedRow(answer.row);
      return { state: "value", row: answer.row };
    case "list":
      if (!Array.isArray(answer.rows)) invalidRecallField("checkedAnswer.rows");
      answer.rows.forEach(checkCheckedRow);
      return { state: "list", rows: answer.rows };
    case "count":
      checkCheckedSources(answer.sources);
      return {
        state: "count",
        count: decimalU64(answer.count, "checkedAnswer.count", invalidRecallField),
        sources: answer.sources,
      };
    case "absent":
    case "ambiguous":
      return { state: answer.state };
    case "incomplete":
      return {
        state: "incomplete",
        reason: RECALL_CHECKED_STOP.decode(answer.reason) as RecallCheckedStop,
      };
    default:
      return invalidRecallField("checkedAnswer.state");
  }
}

function checkRecallRole(role: unknown): void {
  if (
    !isJsonObject(role) ||
    (role.name !== undefined && typeof role.name !== "string") ||
    (role.slot === "qualifier" && typeof role.name !== "string")
  )
    invalidRecallField("paths.edges.evidence.role");
  RECALL_RELATION_SLOT.decode(role.slot);
}

function checkPathEvidence(evidence: RecallPathEdgeEvidence): void {
  if (!isJsonObject(evidence)) invalidRecallField("paths.edges.evidence");
  if (evidence.type === "claim" && typeof evidence.statementId === "string") return;
  if (evidence.type !== "assertion_relation" || typeof evidence.relationId !== "string") {
    invalidRecallField("paths.edges.evidence");
  }
  checkRecallRole(evidence.fromRole);
  checkRecallRole(evidence.toRole);
  evidence.time = decodeAssertionTime(evidence.time, invalidRecallField);
}

function checkCitedAssertionTimes(times: unknown): void {
  if (!Array.isArray(times) || times.length > 3) invalidRecallField("claims.assertionTimes");
  for (const time of times) {
    if (
      !isJsonObject(time) ||
      !isJsonObject(time.assertionId) ||
      !isJsonObject(time.citation) ||
      !isU32(time.citation.start) ||
      !isU32(time.citation.end) ||
      time.citation.start >= time.citation.end ||
      typeof time.recordedAtUnixNanos !== "bigint" ||
      !isU64(time.recordedAtUnixNanos)
    )
      invalidRecallField("claims.assertionTimes");
  }
}

const UTF8 = new TextEncoder();

function checkEntityRef(entity: unknown, field: string): void {
  if (
    !isJsonObject(entity) ||
    typeof entity.id !== "string" ||
    (entity.name !== null && typeof entity.name !== "string") ||
    (entity.kind !== null && typeof entity.kind !== "string")
  ) {
    invalidRecallField(field);
  }
}

/** Refuse a claim value that is not an object, or an entity value whose ref
 * is malformed, whose classes are not a list of strings, or that carries more
 * classes than an entity value carries. */
function checkClaimValue(value: unknown, field: string): asserts value is Record<string, unknown> {
  if (!isJsonObject(value)) invalidRecallField(field);
  if (value.type === "entity") {
    checkEntityRef(value.entity, `${field}.entity`);
    if (
      !Array.isArray(value.classes) ||
      value.classes.length > MAX_RECALL_VALUE_CLASSES ||
      !value.classes.every((class_) => typeof class_ === "string")
    ) {
      invalidRecallField(`${field}.classes`);
    }
  }
}

/** Refuse a claim that breaks the edge's contract: an unknown qualifier, more
 * classes than an entity value carries, or a source list that is not exactly
 * `min(count, 3)` long. */
function checkHitClaim(claim: RecallHitClaim): void {
  if (!isJsonObject(claim)) invalidRecallField("claims");
  if (claim.holder !== null) checkEntityRef(claim.holder, "claims.holder");
  if (typeof claim.subjectText !== "string") invalidRecallField("claims.subject_text");
  checkRelationQualifiers(claim);
  if (typeof claim.relation?.label !== "string") invalidRecallField("claims.relation");
  checkClaimValue(claim.value, "claims.value");
  checkCitedAssertionTimes(claim.assertionTimes);
  const sources = claim.sources;
  if (!isU32(sources?.count) || !Array.isArray(sources.first)) {
    invalidRecallField("claims.sources");
  }
  if (sources.first.length !== Math.min(sources.count, MAX_RECALL_LISTED_CLAIM_SOURCES)) {
    invalidRecallField("claims.sources.first");
  }
  for (const source of sources.first) {
    if (!isDecimalMemoryId(source?.memoryId) || !isOptionalU64(source.sessionOrdinal)) {
      invalidRecallField("claims.sources.first");
    }
  }
}

/** Refuse a hit whose `claims` is missing, over its cap or malformed. */
export function checkRecallHitClaims(claims: unknown): void {
  if (!Array.isArray(claims)) {
    throw new SyntaxError("expected claims to be an array in a recall hit");
  }
  if (claims.length > MAX_RECALL_HIT_CLAIMS) invalidRecallField("claims");
  for (const claim of claims as RecallHitClaim[]) checkHitClaim(claim);
}

/** Validate set totals and member evidence. */
export function checkRecallSets(sets: unknown): void {
  if (!Array.isArray(sets)) invalidRecallField("sets");
  for (const set of sets as RecallSet[]) {
    checkEntityRef(set?.holder, "sets.holder");
    const { spans, members, total, truncation } = set;
    if (!Array.isArray(spans)) invalidRecallField("sets.spans");
    for (const span of spans) {
      if (!Array.isArray(span?.readings) || typeof span.relaxed !== "boolean") {
        invalidRecallField("sets.spans");
      }
      for (const reading of span.readings) {
        if (typeof reading?.label !== "string" || typeof reading.kind !== "string") {
          invalidRecallField("sets.spans.readings");
        }
      }
      const counts = span.occurrences;
      if (
        counts !== undefined &&
        (!isU32(counts?.occurrences) || !isU32(counts.openEnded) || !isU32(counts.possiblyRestated))
      ) {
        invalidRecallField("sets.spans.occurrences");
      }
    }
    if (!Array.isArray(members)) invalidRecallField("sets.members");
    if (truncation !== null && typeof truncation !== "string") {
      invalidRecallField("sets.truncation");
    }
    if (
      !isU32(total) ||
      total < members.length ||
      (truncation === null && total !== members.length)
    ) {
      invalidRecallField("sets.total");
    }
    for (const member of members) {
      checkHitClaim(member?.claim);
      const { role, occurrences, occurrenceTotal, evidence } = member;
      if (typeof role !== "string") invalidRecallField("sets.members.role");
      if (
        !Array.isArray(occurrences) ||
        !isU32(occurrenceTotal) ||
        occurrenceTotal < occurrences.length ||
        (truncation === null && occurrenceTotal !== occurrences.length)
      ) {
        invalidRecallField("sets.members.occurrences");
      }
      for (const occurrence of occurrences) {
        if (
          !isDecimalMemoryId(occurrence?.memoryId) ||
          !isOptionalU64(occurrence.sessionOrdinal) ||
          !isOptionalU64(occurrence.atUnixNanos)
        ) {
          invalidRecallField("sets.members.occurrences");
        }
      }
      switch (evidence?.type) {
        case "hit":
          if (!isU32(evidence.rank)) invalidRecallField("sets.members.evidence.rank");
          break;
        case "quote":
          if (!isDecimalMemoryId(evidence.memoryId)) {
            invalidRecallField("sets.members.evidence.memory_id");
          }
          if (!occurrences.some((occurrence) => occurrence.memoryId === evidence.memoryId)) {
            invalidRecallField("sets.members.evidence.memory_id must match a listed occurrence");
          }
          if (
            evidence.text !== null &&
            (typeof evidence.text !== "string" ||
              UTF8.encode(evidence.text).length > MAX_RECALL_OCCURRENCE_QUOTE_BYTES)
          ) {
            invalidRecallField("sets.members.evidence.text");
          }
          break;
        case "unknown":
          break;
        default:
          invalidRecallField("sets.members.evidence");
      }
    }
  }
}

const MAX_U64 = 18_446_744_073_709_551_615n;

function isOptionalU64(value: unknown): boolean {
  return value === null || isU64(value);
}

function isU64(value: unknown): boolean {
  if (typeof value === "bigint") return value >= 0n && value <= MAX_U64;
  return typeof value === "number" && Number.isSafeInteger(value) && value >= 0;
}

const VECTOR_PATHS: ReadonlySet<unknown> = new Set<VectorPath>([
  "exact",
  "ann",
  "exact_bounded",
  "ivf",
]);
const VECTOR_REGIMES: ReadonlySet<unknown> = new Set<VectorRegime>([
  "unfiltered",
  "scan_filtered",
  "over_matches",
  "match_aware",
  "deepened",
]);

const IVF_CACHE_TEMPERATURES: ReadonlySet<unknown> = new Set<IvfCacheTemperature>([
  "unobserved",
  "cold",
  "mixed",
  "warm",
]);

const DISK_IVF_COUNTERS = Object.entries({
  plannedLists: "planned_lists",
  listsRead: "lists_read",
  chunksOpened: "chunks_opened",
  chunksErased: "chunks_erased",
  codesScored: "codes_scored",
  rowsOpened: "rows_opened",
  rowsReranked: "rows_reranked",
  bytesRead: "bytes_read",
  cacheHits: "cache_hits",
  ioWaitUs: "io_wait_us",
  hopUs: "hop_us",
} satisfies Record<Exclude<keyof RecallTraceDiskIvf, "cacheTemperature" | "complete">, string>);

function checkDiskIvfWork(read: RecallTraceSpaceRead): void {
  const work = read.diskIvf;
  if ((read.strategy === "disk_ivf") !== (work !== undefined)) {
    invalidRecallField("trace.space_reads.disk_ivf");
  }
  if (work === undefined) return;
  if (!isJsonObject(work)) invalidRecallField("trace.space_reads.disk_ivf");
  for (const [key, name] of DISK_IVF_COUNTERS) {
    if (!isU64(work[key])) invalidRecallField(`trace.space_reads.disk_ivf.${name}`);
  }
  if (!IVF_CACHE_TEMPERATURES.has(work.cacheTemperature)) {
    invalidRecallField("trace.space_reads.disk_ivf.cache_temperature");
  }
  if (typeof work.complete !== "boolean") {
    invalidRecallField("trace.space_reads.disk_ivf.complete");
  }
}

/** Validate executed work and the independent plan of each traced space read. */
function checkRecallSpaceReads(reads: unknown): void {
  if (reads === undefined) return;
  if (!Array.isArray(reads)) invalidRecallField("trace.space_reads");
  for (const read of reads as RecallTraceSpaceRead[]) {
    if (!isJsonObject(read)) invalidRecallField("trace.space_reads");
    read.rowsVisited ??= null;
    read.planned ??= null;
    if (!isOptionalU64(read.rowsVisited)) invalidRecallField("trace.space_reads.rows_visited");
    checkDiskIvfWork(read);
    const plan = read.planned;
    if (plan === null) continue;
    if (!isJsonObject(plan)) invalidRecallField("trace.space_reads.planned");
    if (!VECTOR_PATHS.has(plan.path)) invalidRecallField("trace.space_reads.planned.path");
    if (!VECTOR_REGIMES.has(plan.regime)) invalidRecallField("trace.space_reads.planned.regime");
    plan.ef ??= null;
    plan.rows ??= null;
    plan.estimateMicros ??= null;
    plan.shareMicros ??= null;
    if (plan.ef !== null && !isU32(plan.ef)) invalidRecallField("trace.space_reads.planned.ef");
    if (plan.path === "ann" ? plan.ef === null || plan.ef === 0 : plan.ef !== null) {
      invalidRecallField("trace.space_reads.planned.ef");
    }
    if (!isOptionalU64(plan.rows)) invalidRecallField("trace.space_reads.planned.rows");
    if (!isOptionalU64(plan.estimateMicros)) {
      invalidRecallField("trace.space_reads.planned.estimate_micros");
    }
    if (!isOptionalU64(plan.shareMicros)) {
      invalidRecallField("trace.space_reads.planned.share_micros");
    }
    if (typeof plan.indexWanted !== "boolean") {
      invalidRecallField("trace.space_reads.planned.index_wanted");
    }
  }
}

/** Refuse `paths` over any cap, a quote over its byte bound, or a path whose
 * completion disagrees with its edges or answer. */
export function checkRecallPaths(paths: unknown): void {
  if (!Array.isArray(paths) || paths.length > MAX_RECALL_PATHS) invalidRecallField("paths");
  for (const path of paths as RecallPath[]) {
    if (!isJsonObject(path) || !isJsonObject(path.anchor)) invalidRecallField("paths");
    checkEntityRef(path.anchor.entity, "paths.anchor.entity");
    const { edges, answer, completion, truncatedSteps } = path;
    if (!Array.isArray(edges) || edges.length > MAX_RECALL_PATH_EDGES) {
      invalidRecallField("paths.edges");
    }
    for (const edge of edges) {
      checkEntityRef(edge?.from, "paths.edges.from");
      checkClaimValue(edge.to, "paths.edges.to");
      checkPathEvidence(edge.evidence);
      if (
        typeof edge.relation?.label !== "string" ||
        !Array.isArray(edge.memories) ||
        edge.memories.length > MAX_RECALL_EDGE_MEMORIES
      ) {
        invalidRecallField("paths.edges");
      }
      for (const memory of edge.memories) {
        const quote = memory?.quote;
        if (
          !isDecimalMemoryId(memory?.memoryId) ||
          (quote !== null &&
            (typeof quote !== "string" ||
              UTF8.encode(quote).length > MAX_RECALL_OCCURRENCE_QUOTE_BYTES))
        ) {
          invalidRecallField("paths.edges.memories");
        }
      }
    }
    if (answer !== null) checkClaimValue(answer, "paths.answer");
    const last = edges[edges.length - 1];
    const consistent =
      completion?.state === "complete"
        ? last !== undefined && answer != null && JSON.stringify(answer) === JSON.stringify(last.to)
        : completion?.state === "partial"
          ? answer === null &&
            completion.reached === edges.length &&
            (completion.reached < completion.of ||
              (completion.reached === completion.of && completion.stop === "kind_mismatch"))
          : completion?.state === "unknown";
    if (!consistent || !isU32(truncatedSteps) || truncatedSteps > edges.length) {
      invalidRecallField("paths.completion");
    }
  }
}

// --- forget ---------------------------------------------------------------
export interface ForgetInput {
  memoryId: string;
  hard?: boolean;
}
export interface ForgetResult extends HttpMetadata {
  memoryId: string;
  wasAlreadyForgotten: boolean;
  edgesRemoved: number;
  restoreUntil: MemoryTimestamp | null;
}

// --- link / unlink --------------------------------------------------------
export interface LinkInput {
  source: string;
  target: string;
  kind: EdgeKind;
  weight?: number;
}
export interface LinkResult extends HttpMetadata {
  source: string;
  target: string;
  kind: EdgeKind;
  weight: number;
  createdAtUnixNanos: bigint;
  alreadyExisted: boolean;
}
export interface UnlinkInput {
  source: string;
  target: string;
  kind: EdgeKind;
}
export interface UnlinkResult extends HttpMetadata {
  source: string;
  target: string;
  kind: EdgeKind;
  removed: boolean;
}

// --- plan / reason --------------------------------------------------------
export interface Endpoint {
  text?: string;
  memoryId?: string;
}
export interface PlanInput {
  start: Endpoint;
  goal: Endpoint;
  /** Default 8; the cloud gateway accepts 1..=64. */
  maxSteps?: number;
  /** Default 5000; the cloud gateway accepts 1..=10000. */
  maxWallTimeMs?: number;
  /** Default 32; the cloud gateway accepts 1..=1024. */
  maxBranches?: number;
  /** `auto` (default), `a_star`, `mcts` or `attractor_rollout`. */
  strategy?: string;
  /** Return the engine's search trace as `trace` on the result. Off by
   * default and free when off — the engine builds it only when asked.
   * Mirrors recall's `includeTrace`: it reports everything considered, not
   * only what came back, so it is for diagnosing one answer. */
  includeTrace?: boolean;
}
export interface PlanStep {
  stepIndex: number;
  memoryId: string;
  text: string;
  transitionKind: string;
  confidence: number;
  estimatedDistanceToGoal: number;
}
export interface PlanResult extends HttpMetadata {
  steps: PlanStep[];
  /** How the search ended — goal reached, a budget exhausted, or nothing
   * found. A budget-limited result is a real answer rather than an error, so
   * this is the only place the difference shows. */
  status?: string;
  /** The search trace as a JSON STRING, when `includeTrace` was set.
   * A string because its ids are 128-bit integers a JSON number would round;
   * parse with a big-integer-safe reader. */
  trace?: string;
}
export interface ReasonInput {
  observation: Endpoint;
  /** Default 3; the cloud gateway accepts 1..=8. */
  depth?: number;
  /** Default 0.5, in 0..=1. */
  confidenceThreshold?: number;
  /** Default 10; the cloud gateway accepts 1..=100. */
  maxInferences?: number;
  /** Default 5000; the cloud gateway accepts 1..=10000. */
  budgetWallTimeMs?: number;
  /** Return the engine's search trace as `trace` on the result. Off by
   * default and free when off — the engine builds it only when asked.
   * Mirrors recall's `includeTrace`: it reports everything considered, not
   * only what came back, so it is for diagnosing one answer. */
  includeTrace?: boolean;
}
export interface InferenceStep {
  stepIndex: number;
  claim: string;
  supportingMemories: string[];
  contradictingMemories: string[];
  confidence: number;
  inferenceKind: string;
}
export interface ReasonResult extends HttpMetadata {
  inferences: InferenceStep[];
  /** How the search ended — goal reached, a budget exhausted, or nothing
   * found. A budget-limited result is a real answer rather than an error, so
   * this is the only place the difference shows. */
  status?: string;
  /** The search trace as a JSON STRING, when `includeTrace` was set.
   * A string because its ids are 128-bit integers a JSON number would round;
   * parse with a big-integer-safe reader. */
  trace?: string;
}

// --- identity -------------------------------------------------------------
export interface Permissions {
  canEncode: boolean;
  canRecall: boolean;
  canPlan: boolean;
  canReason: boolean;
  canForget: boolean;
  canAdmin: boolean;
  /**
   * Authorizes the operations that move a claim's currency — on this surface,
   * `retractStatement`.
   *
   * Necessary and not sufficient: each such operation also requires the acting
   * identity's trust tier to be at least the highest tier present in the
   * contest, which a connection-level flag cannot express. A caller holding
   * this can still be refused a particular statement.
   */
  canResolve: boolean;
}
export interface Whoami extends HttpMetadata {
  namespace: string;
  /** The id the deployment names the space by; a request may send it back to address the same space. */
  spaceId: string;
  /** The space's human-readable name: its slug where the deployment has slugs, otherwise equal to `spaceId`. */
  space: string;
  permissions: Permissions;
}
export interface Capabilities extends HttpMetadata {
  rerank: boolean;
  llmExtractor: boolean;
  classifierExtractor: boolean;
  patternExtractor: boolean;
  schemaNamespaces: string[];
  vectorDim: number;
}

// --- memory list / inspect -------------------------------------------------

/** `GET /v1/memories` filters. Every field is optional; the edge defaults it. */
export type MemoryStateFilter = "current" | "superseded" | "forgotten";
export type MemoryPipelineFilter = "settled" | "processing" | "failed";

/** A JSON nanosecond timestamp. Large integers are decoded losslessly. */
export type MemoryTimestamp = number | bigint;

export interface MemoryListQuery {
  /** Page size from 1 to 100 (default 50). */
  limit?: number;
  /** Opaque continuation from the same filters and sort. */
  cursor?: string;
  dir?: "asc" | "desc";
  sort?: MemoryListSort;
  q?: string;
  kinds?: readonly Named<MemoryKind>[];
  state?: MemoryStateFilter;
  pipeline?: MemoryPipelineFilter;
  speaker?: string;
  entity?: string;
  session?: bigint;
  /** Up to 100 decimal memory IDs. */
  ids?: readonly string[];
  ingestedFrom?: MemoryTimestamp;
  ingestedTo?: MemoryTimestamp;
}

export type MemoryLifecycle =
  | { state: "current" }
  | { state: "superseded"; supersededBy: string }
  | { state: "forgotten"; forgottenAt: MemoryTimestamp; restoreUntil?: MemoryTimestamp };

export type MemoryPipelineStage =
  | "embedding"
  | "extraction"
  | "entity_resolution"
  | "statement_indexing"
  | "lexical_publication"
  | "statement_vectors"
  | "auto_edges"
  | "temporal_edges";

export type MemoryPipelineFailureCause =
  | "permanent_provider_failure"
  | "retry_exhausted"
  | "publication_failed"
  | "invalid_data";

export type MemoryPipelineSummary =
  | { state: "settled" }
  | { state: "processing"; stage?: MemoryPipelineStage }
  | { state: "failed"; stage: MemoryPipelineStage; cause: MemoryPipelineFailureCause }
  | { state: "unknown"; reason: UnknownReason };

export interface MemoryRowCounts {
  statements: number;
  entities: number;
  people: number;
  relations: number;
  linksIn: number;
  linksOut: number;
}

export interface MemorySource {
  clientRequestId?: string;
  keyId?: string;
}

export interface MemoryListItem {
  memoryId: string;
  text: string;
  kind: MemoryKind;
  speaker: string | null;
  spaceId?: string;
  /** `null` for a sessionless memory. */
  sessionId: bigint | null;
  sessionOrdinal: number | bigint | null;
  lifecycle: MemoryLifecycle;
  /** Brain ingestion time in Unix nanoseconds. */
  ingestedAt: bigint;
  /** Source creation time at its stated precision. */
  createdAt?: CreatedAt | null;
  salienceNow: number;
  salienceInitial: number;
  counts: Known<MemoryRowCounts>;
  pipeline: MemoryPipelineSummary;
  source?: MemorySource;
}

export type MemoryTotal =
  | { exactness: "exact" | "estimate"; value: number }
  | { exactness: "unknown" };

export interface MemoryListPage extends HttpMetadata {
  data: MemoryListItem[];
  meta: MemoryListMeta;
}

export interface MemoryListMeta {
  /** May be present even when the page is empty. */
  nextCursor?: string;
  total: MemoryTotal;
  scannedThrough?: MemoryTimestamp;
}

export type MemoryPipelineStep = {
  stage: MemoryPipelineStage;
  attempt: number;
  at: MemoryTimestamp | null;
  /** When the stage became runnable in this attempt; `at - queuedAt` is its
   * span, waiting included. Absent when no queue time was recorded. */
  queuedAt?: MemoryTimestamp;
} & (
  | { state: "queued" | "started" | "retrying" | "completed" | "skipped" }
  | { state: "failed"; cause: MemoryPipelineFailureCause }
);

export interface MemoryPipeline {
  /** The attempt ended with all required work complete. */
  settled: boolean;
  /** The attempt ended with nothing outstanding and a failed stage; only an
   * operator repair continues the write. */
  halted: boolean;
  stages: MemoryPipelineStep[];
}

export interface MemoryDetail extends Omit<MemoryListItem, "counts" | "pipeline">, HttpMetadata {
  textLen: number;
  lsn: string;
  counts: Record<keyof MemoryRowCounts, string>;
  /** Brain ingestion time of the stored memory. */
  storedAt: MemoryTimestamp;
  supersedes?: string;
  supersededBy?: string;
  restoreUntil?: MemoryTimestamp;
  pipeline: MemoryPipeline;
}

export interface MemoryReextractResult extends HttpMetadata {
  memoryId: string;
  outcome: "queued" | "already_extracted";
  writeLsn: string;
}

export interface MemoryRestoreResult extends HttpMetadata {
  memoryId: string;
  outcome: "restored" | "already_active";
}

/**
 * What the caller did with one recalled memory: `used` contributed to the
 * answer, `not_used` was recalled and not used, `wrong` states something the
 * caller found to be false. `wrong` is a ranking signal, not a correction: a
 * claim changes only by an explicit supersede or retract.
 */
export type MemoryFeedbackVerdict = "used" | "not_used" | "wrong";

/** One memory's verdict in {@link MemoryFeedbackInput}. */
export interface MemoryFeedbackItem {
  /** Canonical decimal memory id. */
  memoryId: string;
  verdict: MemoryFeedbackVerdict;
  /** The claim (statement UUID) the verdict is about, when the caller can name one. */
  statementId?: string;
}

/**
 * `memoryFeedback` input: 1 to 64 verdicts, each on a distinct memory. The
 * edge refuses any other count, or a memory named twice, with `400` naming
 * `items`.
 */
export interface MemoryFeedbackInput {
  items: MemoryFeedbackItem[];
}

/** What one feedback request recorded. */
export interface MemoryFeedbackResult extends HttpMetadata {
  /** Verdicts applied to memories the space holds. */
  recorded: number;
  /**
   * Memories named in the request that the space does not hold, as canonical
   * decimal strings; their verdicts were not recorded.
   */
  unknown: string[];
  /** Statement UUIDs the `wrong` memories evidence. */
  wrongClaims: string[];
  recordedAtUnixNanos: bigint;
}

/** Paging for the speakers the selected space's memories name. */
export interface MemorySpeakersQuery {
  /** Page size from 1 to 100. Defaults to 50. */
  limit?: number;
  /** Opaque hex continuation from the previous page's `nextCursor`. */
  cursor?: string;
}

/** One speaker named by at least one current memory. */
export interface MemorySpeaker {
  /** The name `memoryList`'s `speaker` filter accepts. */
  name: string;
}

export interface MemorySpeakersMeta {
  /** Absent on the last page. */
  nextCursor?: string;
}

/** One cursor page of speakers, in an order that is stable but carries no meaning. */
export interface MemorySpeakersPage extends HttpMetadata {
  data: MemorySpeaker[];
  meta: MemorySpeakersMeta;
}

export interface MemorySupersedeInput {
  text: string;
  /** Serialized as a decimal string in the HTTP body. */
  session?: bigint;
  /** Source metadata for the replacement, supplied separately from its text. */
  sourceContext?: SourceContext;
  clientRequestId?: string;
}

export interface MemorySupersedeResult extends HttpMetadata {
  memoryId: string;
  supersededId: string;
  lsn: string;
  pendingStages: StageKind[];
}

export interface MemoryHistoryQuery {
  limit?: number;
  cursor?: string;
}

export interface MemoryHistoryEntry {
  at: MemoryTimestamp;
  change:
    | "stored"
    | "fact_added"
    | "fact_superseded"
    | "fact_retracted"
    | "relation_added"
    | "relation_superseded"
    | "linked"
    | "unlinked"
    | "superseded"
    | "forgotten"
    | "restored"
    | "reextracted";
  objectId?: string;
  byMemory?: string;
  /** The subject a `subject` change acted as. */
  actor?: string;
  /** Who made the change; absent when none was recorded. */
  actorKind?: "extraction" | "subject";
}

export interface MemoryHistoryMeta {
  nextCursor?: string;
  truncatedBefore?: MemoryTimestamp;
}

export interface MemoryHistoryResult extends HttpMetadata {
  data: MemoryHistoryEntry[];
  meta: MemoryHistoryMeta;
}

export interface MemoryRelatedQuery {
  group?: MemoryRelatedGroup["group"];
  limit?: number;
  cursor?: string;
}

/** One related memory, listed once per group. */
export interface MemoryRelatedItem extends MemoryListItem {
  /** Every entity or relation-pair id (UUID) the memory shares with the
   * anchor memory in a shared group; empty in the other groups. */
  via: string[];
}

export interface MemoryRelatedGroup {
  group:
    | "shared_entity"
    | "shared_relation"
    | "contradicts"
    | "supersedes"
    | "superseded_by"
    | "same_exchange";
  /** Distinct related memories when `countExact`; otherwise the group's
   * evidence pair count, an upper bound on them. */
  count: number;
  countExact: boolean;
  items: MemoryRelatedItem[];
  nextCursor?: string;
}

export interface MemoryRelatedResult extends HttpMetadata {
  data: MemoryRelatedGroup[];
  meta: Record<string, never>;
}

export interface MemorySimilarQuery {
  limit?: number;
  minScore?: number;
  sameSpeaker?: boolean;
}

export interface MemorySimilarResult extends HttpMetadata {
  data: (MemoryListItem & { score: number })[];
  meta: MemorySimilarMeta;
}

export interface MemorySimilarMeta {
  /** True when the ranked list may omit peers because the search reached an engine bound. */
  incomplete: boolean;
}

/** One extraction stage's record in an encode trace. */
export interface StageRecord {
  memoryId: string;
  kind: MemoryKind;
  salience: number;
  ingestedAt: bigint;
  createdAt?: CreatedAt | null;
  vectorDim: number;
  textLen: number;
  lsn: bigint;
}
export interface StageKeywordField {
  field: string;
  terms: string[];
}
export interface StageGraphNode {
  id: string;
  /**
   * The node's display name, or `null` when no readable spelling is left.
   *
   * A name lives on the mentions that supplied it, sealed under each
   * contributing subject's key; erase every one of those subjects and the name
   * is unrecoverable while the node itself remains. `null` is an erased name,
   * never an empty one — do not render it as `""`, and do not render it as the
   * id either.
   */
  name: string | null;
  kind: string;
  typeQname: string;
}
export interface StageGraphEdge {
  source: string;
  target: string;
  predicate: string;
  kind: string;
  confidence: number;
  /** Absent when the edge carries no event time. */
  eventAtUnixNanos?: bigint;
  /** Present on relation edges. */
  polarity?: Polarity;
  /** Present on relation edges. */
  modality?: Modality;
}
export interface StageGraph {
  nodes: StageGraphNode[];
  edges: StageGraphEdge[];
}
export interface StageArtifact {
  vector: number[];
  record: StageRecord | null;
  keywordFields: StageKeywordField[];
  graph: StageGraph | null;
  receipt?: DerivationReceiptView | null;
}

export type AssertionKind = "event" | "state";

export interface AssertionPredicate {
  baseForm: string;
  definition: string;
  text?: string | null;
  span?: Span | null;
  lang: string;
  resolution: "open" | { declared: number };
  /** Whether the relation holds the same with its participants swapped. */
  symmetric: boolean;
}

export interface QuantityReference {
  assertion: AssertionId;
  ordinal: number;
}

/** Scalar and range endpoints retain their original decimal precision. */
export type QuantityValue = { value: string } | { range: { low: string; high: string } };

export type QuantityBound = "exact" | "approximate" | "at_least" | "at_most";

export interface Quantity {
  value: QuantityValue;
  unit: { text: string; code?: string | null };
  property: string;
  of?: { entity: string } | { role: string } | null;
  /** How the stated amount bounds the value: exactly, roughly, or as a floor
   * or ceiling ("at least 3", "up to 5"). */
  bound: QuantityBound;
  subsetOf?: QuantityReference | null;
  inferred: boolean;
  derived: boolean;
  spans: { value?: Span | null; unit?: Span | null; of?: Span | null };
}

export type AssertionValue =
  | { entity: { id: string; text?: string | null } }
  | { literal: string }
  | { quantity: Quantity }
  | { time: AssertionTime }
  | { assertion: AssertionId };

export type AssertionCitation = "creator" | "primary_audience" | "inferred" | { span: Span };
export type AssertionQuestion = "whether" | { which: string };

/** How the composer labelled a filler's words. */
export type ReferenceLabel =
  | "speaker"
  | "addressee"
  | "reader"
  | "speaker_group"
  | "narrator"
  | "named"
  | "pro_form"
  | "described";
/** The agent a source context declares deictic words denote. */
export type DeclaredAgent =
  | "creator"
  | "segment_creator"
  | "audience"
  | "audience_group"
  | "organization"
  | "source";
/** The identity rule that bound a filler's words to an entity. */
export type IdentityRule = "short_form";
/** How a filler's referent was decided: declared by the source context,
 * named by the composer, bound by an identity rule, or generic (the cited
 * words refer to a kind). */
export type ReferenceResolution =
  | { basis: "declared"; agent: DeclaredAgent }
  | { basis: "composer" }
  | { basis: "identity"; rule: IdentityRule }
  | { basis: "generic" };
/** A filler's reference record: the cited words, their label, and how their
 * referent was decided. */
export interface RoleReference {
  /** The cited words; `null` for an implied subject that cites none. */
  span: Span | null;
  label: ReferenceLabel;
  resolution: ReferenceResolution;
}

export interface AssertionFiller {
  slot: string;
  value: AssertionValue;
  citation: AssertionCitation;
  schemaRole?: string | null;
  /** The composer's label for the filler's words and how their referent was
   * decided; `null` when the composer labels no words for it. */
  reference: RoleReference | null;
  label?: string | null;
  question?: AssertionQuestion | null;
  purpose?: boolean | null;
}

export interface AssertionTime {
  text?: string | null;
  span?: Span | null;
  /** A normalized EDTF value. */
  value?: string | null;
  precision: TimePrecision;
  zone: TimeZone;
  approximate: boolean;
  anchor?: TimeAnchor | null;
  explanation?: AssertionTimeExplanation;
  /** How the time repeats, as a canonical RFC 5545 recurrence rule
   * (`FREQ=MONTHLY;BYDAY=1MO`). A repeating time names no single calendar
   * date: its value is absent, a time of day, a month or year, or the period
   * the rule holds over. Absent for a time that does not repeat. */
  rule?: string;
}

export interface AssertionTimeExplanation {
  precision: string;
  anchor: string | null;
  /** The clock relative expressions resolved against; `null` when the cited
   * segments state different said-at times. */
  reference: "said_at" | "ingested_at" | null;
}

/** The stated property of an assertion's subject: `one` when a later value
 * replaces an earlier one, `many` when values accumulate. */
export interface AssertionProperty {
  name: string;
  values: "one" | "many";
}

export type AssertionFallback =
  | "declared"
  | "open"
  | { unstructured: { createdAt?: CreatedAt | null } };

export interface Attribution {
  agent:
    | "creator"
    | "audience"
    | "source"
    | "segment_creator"
    | { entity: string }
    | { literal: string };
  /** `shared`: the creator shared the source the fact is quoted from, such
   * as an attachment's description. */
  basis: "stated" | "observed" | "reported" | "recorded" | "inferred" | "shared";
  span?: Span | null;
}

export interface AssertionLink {
  kind: "corrects" | "exception_to" | "instead_of" | "part_of" | "supports";
  target: AssertionId;
}

/** The exact 32 bytes identifying a stored or active schema generation. */
export type SchemaGenerationId = Uint8Array;

export interface AssertionInspectRow {
  assertionId: AssertionId;
  schemaGenerationId: SchemaGenerationId;
  text: string;
  span: Span;
  kind: AssertionKind;
  predicate?: AssertionPredicate | null;
  roles: AssertionFiller[];
  circumstances: AssertionFiller[];
  polarity: Polarity;
  modality: Modality;
  recurrence: Recurrence;
  /** The property of the subject whose value the object states; `null` when
   * the assertion states none. */
  property: AssertionProperty | null;
  attribution: Attribution[];
  links: AssertionLink[];
  nested: boolean;
  fallback: AssertionFallback;
  time?: AssertionTime | null;
}

export interface ReceiptRows<T> {
  rows: T[];
  total: number;
  returned: number;
}

export interface DetectedSpanView {
  id: number;
  /** Label ordinal within the receipt's schema generation. */
  label: number;
  span: Span;
  score: number;
}

export interface ComposeReceiptRowView {
  ordinal: number;
  outcome: "decoded" | { rejected: ComposeRefusal };
}

export type AdmissionReason =
  | "invalid_citation"
  | "invalid_reference"
  | "cyclic_reference"
  | "invalid_role_shape"
  | "incompatible_value"
  | "invalid_assertion"
  | "duplicate_identity"
  | "out_of_scope_reference"
  | "stale_reference"
  | "invalid_link"
  | "invalid_time_anchor"
  | "invalid_quantity_reference"
  | "self_relation"
  | { composeRejected: ComposeReason };

export interface AdmitReceiptRowView {
  ordinal: number;
  disposition: { admitted: AssertionId } | { dropped: AdmissionReason };
}

export interface SlotDowngradeView {
  ordinal: number;
  slot: string;
  filler: number;
  reason: "missing_entity_evidence" | "incompatible_entity_evidence" | "unresolved_entity";
}

export interface AdmissionDiagnostic {
  ordinal: number;
  kind: AdmissionDiagnosticKind;
  path: FactFieldPath | null;
}

type StageReceipt<T, Failure> = "not_run" | { failed: Failure } | { completed: T };
type DetectFailure = "deferred" | "deadline" | "provider" | "invalid_output" | "limit_exceeded";
/** `provider` is a permanent provider refusal, terminal on the first failure;
 * `unavailable` is a transient provider failure that retries; `declined` is a
 * served call whose reply holds no composition, and the memory settles with no
 * facts from that window. */
type ComposeFailure =
  | "deferred"
  | "deadline"
  | "provider"
  | "unavailable"
  | "invalid_output"
  | "limit_exceeded"
  | "declined";

export type DetectReceiptView<Findings = ReceiptRows<DetectedSpanView>> = StageReceipt<
  { findings: Findings },
  DetectFailure
>;
export type ComposeReceiptView<
  Spans = ReceiptRows<number>,
  Outcomes = ReceiptRows<ComposeReceiptRowView>,
> = StageReceipt<
  {
    used: Spans;
    unused: Spans;
    outcomes: Outcomes;
    /** The referring roles decoded facts kept open: at most 64 rows and their
     * total, in the same shape on an inspect receipt. */
    opened: ReceiptRows<OpenedRole>;
  },
  ComposeFailure
>;
export type AdmitReceiptView<
  Outcomes = ReceiptRows<AdmitReceiptRowView>,
  Downgrades = ReceiptRows<SlotDowngradeView>,
  Diagnostics = ReceiptRows<AdmissionDiagnostic>,
> = StageReceipt<
  {
    outcomes: Outcomes;
    downgrades: Downgrades;
    diagnostics: Diagnostics;
  },
  "deferred" | "deadline" | "stale_attempt" | "owner_refused"
>;

export interface DerivationReceiptView<
  Detect = DetectReceiptView,
  Compose = ComposeReceiptView,
  Admit = AdmitReceiptView,
> {
  schemaGenerationId: SchemaGenerationId;
  detect: Detect;
  compose: Compose;
  admit: Admit;
}

export interface InspectPage<T> {
  rows: T[];
  total: number;
  next?: string;
}

export type InspectReceiptView = DerivationReceiptView<
  DetectReceiptView<InspectPage<DetectedSpanView>>,
  ComposeReceiptView<InspectPage<number>, InspectPage<ComposeReceiptRowView>>,
  AdmitReceiptView<
    InspectPage<AdmitReceiptRowView>,
    InspectPage<SlotDowngradeView>,
    InspectPage<AdmissionDiagnostic>
  >
>;

export interface AssertionInspectView {
  assertions: InspectPage<AssertionInspectRow>;
  receipt?: InspectReceiptView | null;
}

/** A link anchored at the inspected memory. */
export interface MemoryEdge {
  kind: string;
  direction: "incoming" | "outgoing";
  /** Decimal string of the memory at the other end. */
  peer: string;
  weight: number;
  createdAtUnixNanos: bigint;
  annotation?: string | null;
}

export interface MemoryInspectQuery {
  asOf?: MemoryTimestamp;
  include?: "vector";
  /** Maximum rows per section and link direction, from 1 to 200 (default 50). */
  sectionLimit?: number;
  /** Include the source context and paged assertion rows and stage receipts. */
  trace?: boolean;
  /** Rows per traced collection page; requires `trace`. */
  limit?: number;
  /** Continuation tokens per traced collection; requires `trace`. */
  cursors?: Partial<Record<InspectCollection, string>>;
}

/** A traced inspect collection that pages by its own continuation token. */
export type InspectCollection =
  | "assertions"
  | "detect_findings"
  | "compose_used"
  | "compose_unused"
  | "compose_outcomes"
  | "admit_outcomes"
  | "admit_downgrades"
  | "admit_diagnostics";

/** Half-open UTF-8 byte range. */
export interface MemoryTextRange {
  start: number;
  end: number;
}

export interface MemoryInspectSection<T> {
  items: T[];
  total: number | null;
  truncated: boolean;
}

export interface InspectStatement {
  id: string;
  subject: string;
  predicate: string;
  object: StatementObject;
  /** `negative` for a value the memory denies or replaces: the subject does
   * not hold it. */
  polarity: Polarity;
  kind: string;
  confidence: number;
  state: ClaimState;
  validFrom: MemoryTimestamp | null;
  validTo: MemoryTimestamp | null;
  assertionTimes: RecallCitedAssertionTime[];
  supersededBy: string | null;
  templatedQuestions: string[];
}

export interface InspectEntity {
  id: string;
  name: string | null;
  typeQname: string;
  /** The entity's open kind (`person`, `organization`, `place`, `thing` or a
   * user detection label); `null` when no labelled evidence named it. */
  kind: string | null;
  aliases: string[];
}

export interface InspectRelation {
  id: string;
  subject: string;
  predicate: string;
  object: string;
  validFrom: MemoryTimestamp | null;
  validTo: MemoryTimestamp | null;
  assertionTimes: RecallCitedAssertionTime[];
  state: "active" | "superseded" | "tombstoned";
  /** `negative`: the source denies the relation. */
  polarity: Polarity;
}

export interface InspectQuestion {
  ordinal: number;
  source: MatchedQuestion["source"];
  text: string;
  answerRange?: MemoryTextRange;
}

export interface InspectKeyword {
  field: string;
  term: string;
  ranges: MemoryTextRange[];
}

export interface InspectIndex {
  index: "text" | "meaning" | "question" | "graph" | "relationship_search";
  state: MemoryPipelineSummary["state"];
  at: MemoryTimestamp | null;
  /** What the index holds for this memory, shaped by `index`; present once
   * the index is settled. */
  holds?: InspectIndexHolds;
}

/** What one index holds for a memory. */
export type InspectIndexHolds =
  | { terms: number; fields: number }
  | { dims: number }
  | { questions: number }
  | { entities: number; relations: number }
  | { links: number };

export interface MemoryInspectSections {
  statements?: MemoryInspectSection<InspectStatement>;
  entities?: MemoryInspectSection<InspectEntity>;
  relations?: MemoryInspectSection<InspectRelation>;
  links: MemoryInspectSection<MemoryEdge>;
  questions?: MemoryInspectSection<InspectQuestion>;
  keywords?: MemoryInspectSection<InspectKeyword>;
  indexing?: MemoryInspectSection<InspectIndex>;
  exchange?: MemoryInspectSection<ExchangeMember>;
}

export type MemoryInspectSectionName = keyof MemoryInspectSections;

export interface MemoryInspect extends HttpMetadata {
  memoryId: string;
  text: string;
  sections: MemoryInspectSections;
  pending: MemoryInspectSectionName[];
  vector?: number[];
  /** Source metadata, on traced reads. */
  sourceContext?: SourceContext | null;
  /** Assertion and receipt pages of the published derivation, on traced reads. */
  assertionInspect?: AssertionInspectView | null;
}

const memoryInspectSectionNames = [
  "statements",
  "entities",
  "relations",
  "links",
  "questions",
  "keywords",
  "indexing",
  "exchange",
] satisfies MemoryInspectSectionName[];

function invalidMemoryInspectField(field: string): BrainHttpError {
  return new BrainHttpError(0, "protocol", `invalid memory inspect field: ${field}`);
}

function memoryInspectObject(value: unknown, field: string): Record<string, unknown> {
  if (typeof value !== "object" || value === null || Array.isArray(value)) {
    throw invalidMemoryInspectField(field);
  }
  return value as Record<string, unknown>;
}

export function decodeMemoryInspect(value: unknown): MemoryInspect {
  const inspect = memoryInspectObject(value, "body");
  const sections = memoryInspectObject(inspect.sections, "sections");
  for (const name of memoryInspectSectionNames) {
    if (name !== "links" && !Object.hasOwn(sections, name)) continue;
    const path = `sections.${name}`;
    const section = memoryInspectObject(sections[name], path);
    if (!Array.isArray(section.items)) throw invalidMemoryInspectField(`${path}.items`);
    if (section.total !== null) assertSafeCount(section.total, `${path}.total`);
    if (typeof section.truncated !== "boolean") {
      throw invalidMemoryInspectField(`${path}.truncated`);
    }
  }
  if (
    !Array.isArray(inspect.pending) ||
    !inspect.pending.every((name) => memoryInspectSectionNames.some((section) => section === name))
  ) {
    throw invalidMemoryInspectField("pending");
  }
  return value as MemoryInspect;
}

// --- entities --------------------------------------------------------------

/** `GET /v1/entities` filters. Omit a field to leave that filter off. */
export interface ListEntitiesQuery {
  /**
   * The entity type to list, sent as `type_id`: an `EntityType.entityTypeId`
   * from `listEntityTypes`. Omitted, every type of the space is listed.
   */
  typeId?: number;
  /** Open kind to keep (`person`, `organization`, … or a user detection
   * label, with or without its schema namespace); omitted = every kind. */
  kind?: string;
  /** Canonical-name prefix filter. */
  prefix?: string;
  /** Minimum mention count (`0`/omitted = no floor). */
  mentionCountMin?: number;
  /** Include tombstoned entities (default false). */
  includeTombstoned?: boolean;
  /** Include merged-away entities (default false). */
  includeMerged?: boolean;
  /** Page size; omitted → 100, clamped to `1..=1000`. */
  limit?: number;
  /** Resume after the previous page (its `nextCursor`). Keep the other
   * filters identical across pages — the cursor is bound to them. */
  cursor?: string;
}
export interface EntityDetail extends HttpMetadata {
  entityId: string;
  /** The declared entity type; `null` for an entity of open type. */
  entityTypeId: number | null;
  /** The entity's open, coarse kind (`person`, `organization`, `place`,
   * `thing` or a user detection label), taken from the labelled evidence that
   * created it; `null` when no labelled evidence created it. */
  kind: string | null;
  /**
   * Canonical display name, or `null` when no readable spelling is left.
   *
   * An entity row holds no name of its own: the spelling lives on the mentions
   * that supplied it, sealed under each contributing subject's key. Erase
   * every one of those subjects and the name is unrecoverable while the entity
   * itself remains — it keeps its type, its aliases, its edges and this id.
   *
   * `null` is an erased name, never an empty one. Do not substitute `""`: the
   * two are different facts, and only one of them is recoverable by renaming.
   */
  canonicalName: string | null;
  aliases: string[];
  /** The opaque attribute blob as lowercase hex; absent when empty.
   *
   * `updateEntity` REPLACES the blob rather than merging into it, so an
   * update that only meant to change a name wipes attributes the caller never
   * saw. Reading it here is the only way to write it back. */
  attributes?: string;
  mentionCount: number;
  /**
   * First-mention time, or `null` when none is readable.
   *
   * An entity row carries no time of its own; this is read from a readable
   * mention, so it is gone for the same reason the name is. **Never render
   * `null` as `0n`** — the entity was not first mentioned at the epoch, and a
   * caller that substitutes one sorts it to the beginning of every list it
   * appears in.
   */
  createdAtUnixNanos: bigint | null;
  /** Last-mention time, or `null` when none is readable. Same rule as
   * `createdAtUnixNanos`. */
  updatedAtUnixNanos: bigint | null;
  /** The entity this one was merged into, or `null`. */
  mergedInto: string | null;
  /** The merge redirects `getEntity` followed to reach this entity, oldest
   * first and EXCLUDING the entity itself. Empty on a direct hit, and always
   * empty on list/create, which do no redirecting.
   *
   * Non-empty means the row returned is NOT the one asked for: with
   * `A -> B -> C`, `getEntity("A")` answers with `C`. Nothing else in the
   * response says the id changed, so a caller that ignores this field
   * silently attributes `C`'s name, aliases and mentions to `A`. */
  resolvedFrom: string[];
  /** Live entities in the same space that a merge proposal pairs with this
   * one, on either side: at most 8, distinct, never this entity. A non-empty
   * list invites `mergeEntities`; merging or deleting either side removes the
   * pair. Filled only by `getEntity`; always empty on list, update and
   * rename. */
  duplicateCandidates: string[];
}
export interface ListEntitiesResult extends HttpMetadata {
  entities: EntityDetail[];
  count: number;
  /** Present when more rows follow; pass it back as `cursor`. */
  nextCursor?: string;
}
export interface CreateEntityInput {
  /** `>= 1` — `0` is not a type and is rejected (`422`). */
  entityTypeId: number;
  canonicalName: string;
  /**
   * Alternate names: at most 8, each non-blank and at most 256 bytes. Brain
   * deduplicates them after normalising. A breach is a `400` whose
   * `fieldErrors` name `aliases`.
   */
  aliases?: string[];
}
export interface CreateEntityResult extends HttpMetadata {
  entityId: string;
}
export interface ResolveEntityInput {
  candidateName: string;
  /** Free-text context to disambiguate with. */
  resolutionContext?: string;
  /** Entity-type hint; `0` (the default) resolves across every declared type. */
  typeHint?: number;
  /** Mint a new entity on a miss (default false — a pure read). */
  allowCreate?: boolean;
}
export interface ResolveEntityResult extends HttpMetadata {
  /** `"resolved"`, `"created"`, `"ambiguous"` or `"not_found"`. Any other
   * value comes from a server newer than this build. */
  outcome: string;
  tier: ResolutionTier;
  confidence: number;
  /** The resolved entity, or `null` when nothing matched. */
  entityId: string | null;
  candidateIds: string[];
}

// --- traversal -------------------------------------------------------------
export interface TraverseInput {
  /** `"outgoing"` (default), `"incoming"`, or `"both"`. */
  direction?: "outgoing" | "incoming" | "both";
  /** Relation types to follow (empty/omitted = every type). */
  relationTypes?: string[];
  /** Open labels to follow (empty/omitted = every label). */
  labels?: string[];
  /** Max hop depth; omitted → 3, in `1..=5`. */
  maxDepth?: number;
  /** Max entities to reach besides the start; omitted → 100, in `1..=1000`. */
  maxNodes?: number;
  /** Keep only relations valid at this instant. Not with the window bounds. */
  asOfUnixNanos?: bigint;
  /** Keep only relations whose validity overlaps `[validFrom, validTo)`;
   * either bound may be omitted. Not with `asOfUnixNanos`. */
  validFromUnixNanos?: bigint;
  validToUnixNanos?: bigint;
  /** Include superseded relations (default false). */
  includeSuperseded?: boolean;
  /** Follow every relation whatever its polarity and modality (default
   * false). Without it the walk follows affirmed actual or habitual relations,
   * and affirmed intended or scheduled ones whose `validFrom` has come by
   * `asOfUnixNanos` when given, else by the time of the read. */
  includeQualified?: boolean;
}
/** How a step walked its relation: `forward` from the relation's `from`
 * endpoint to its `to`, `reverse` against it. */
export type StepDirection = "forward" | "reverse";
/** One hop in walk order: `from` is the entity the walk left, `to` the one it
 * reached, so each step's `to` is the next step's `from`. */
export interface TraversalStep extends RelationIdentity {
  from: string;
  to: string;
  direction: StepDirection;
  depth: number;
  polarity: Polarity;
  modality: Modality;
  recurrence: Recurrence;
}
export interface TraversalPath {
  steps: TraversalStep[];
}
/** The start, or an entity a returned path reached. */
export interface TraversalNode {
  entityId: string;
  /** Readable name; `null` when no readable mention names it. */
  name: string | null;
  /** Open kind; `null` when no labelled evidence created the entity. */
  kind: string | null;
}
export interface TraverseResult {
  paths: TraversalPath[];
  /** The start and every entity a returned path touches. */
  nodes: TraversalNode[];
  /** Equals `paths.length`; a lower bound when `truncated`. */
  totalPaths: number;
  /** A bound cut the walk short. */
  truncated: boolean;
}

// --- relations -------------------------------------------------------------

/** `GET /v1/entities/{id}/relations` filters; the anchor is the path id. */
export interface ListRelationsQuery {
  /** `"from"` (default) or `"to"`. There is no `both` (`400`): list each
   * direction and merge. */
  direction?: "from" | "to";
  /**
   * Relation-type filter; omitted = any type. Named `type` because that is the
   * query parameter the edge reads — its Rust field is `relation_type` with
   * `#[serde(rename = "type")]`, so the manifest's JSON name is what counts.
   */
  type?: string;
  /** Open-label filter; omitted = any label. */
  label?: string;
  /** Keep only relations valid at this instant. Not with the window bounds. */
  asOfUnixNanos?: bigint;
  /** Keep only relations whose validity overlaps `[validFrom, validTo)`;
   * either bound may be omitted. Not with `asOfUnixNanos`. */
  validFromUnixNanos?: bigint;
  validToUnixNanos?: bigint;
  /** Include superseded relations (default false). */
  includeSuperseded?: boolean;
  /** Include tombstoned relations (default false). */
  includeTombstoned?: boolean;
  /** Page size; omitted → 100, clamped to `1..=1000`. */
  limit?: number;
  /** Resume after the previous page (its `nextCursor`). Keep the other
   * filters identical across pages — the cursor is bound to them. */
  cursor?: string;
}
/** `GET /v1/relations/{id}` options. */
export interface GetRelationQuery {
  /** Follow supersession to the current chain head (default true). */
  followSupersession?: boolean;
}
export type GenericRelationSlot =
  | "object"
  | "recipient"
  | "participant"
  | "destination"
  | "location"
  | "origin"
  | "qualifier"
  | "subject"
  | "content"
  | "about"
  | "time"
  | "reason"
  | "manner"
  | "condition"
  | "quantity";

/** The participant slot an edge's endpoint fills and, when one names it, the
 * role's name. A `qualifier` role always carries its name. */
export interface RelationRole {
  slot: GenericRelationSlot;
  name?: string;
}

/** The open label of a `brain:related_to` relation. */
export interface OpenRelationLabel {
  /** The predicate surface as stated. */
  text: string;
  /** The sense of the surface. */
  definition: string;
  /** The part the target entity plays in the fact that projected the
   * relation; `null` on a directly written relation. */
  role: RelationRole | null;
  /** The source entity's role in the fact, when recorded. */
  sourceRole: RelationRole | null;
  /** The canonical predicate the relation states; `null` on a directly
   * written relation. */
  predicateId: number | null;
}

/** One evidencing memory and, when one projected the relation, its assertion. */
export interface RelationSource {
  /** The memory (decimal string). */
  memoryId: string;
  /** `null` for a directly written relation. */
  assertionId: AssertionId | null;
}

/** The memories behind a relation: `count` distinct memories, of which the
 * first 32 in evidence order are listed in `sources`. */
export interface RelationEvidence {
  count: number;
  sources: RelationSource[];
  assertionTimes: RecallCitedAssertionTime[];
}

/** The identity every relation read names a relation by: list rows, detail,
 * traversal steps and graph-export relation edges. */
export interface RelationIdentity {
  relationId: string;
  /** Canonical relation type, `namespace:name`. */
  relationType: string;
  /** `null` on a declared relation type. */
  openLabel: OpenRelationLabel | null;
  /** The relation reads the same from either endpoint: listed from both and
   * traversed either way. */
  symmetric: boolean;
  evidence: RelationEvidence;
}

interface RelationEndpoints extends HttpMetadata {
  fromEntity: string;
  /** `fromEntity`'s canonical name; `null` when unknown. */
  fromName: string | null;
  /** `fromEntity`'s open kind (`person`, `organization`, ...); `null` when unknown. */
  fromKind: string | null;
  toEntity: string;
  /** `toEntity`'s canonical name; `null` when unknown. */
  toName: string | null;
  /** `toEntity`'s open kind; `null` when unknown. */
  toKind: string | null;
  polarity: Polarity;
  modality: Modality;
  recurrence: Recurrence;
}

/** The validity, version chain and lifecycle of a relation. */
export interface RelationRecord {
  confidence: number;
  validFromUnixNanos: bigint;
  /** `0n` = still valid. */
  validToUnixNanos: bigint;
  /** The opaque property blob as lowercase hex; `null` when empty.
   *
   * A supersede REPLACES the blob, so revising only a relation's validity
   * drops its properties unless the caller read them back first. */
  properties: string | null;

  // --- supersession + provenance ---------------------------------------
  //
  // A relation's history was invisible from here: the read returned the head
  // of a chain with nothing to say it WAS a head, what it replaced, or what
  // replaced it. `followSupersession` defaults to true, so a caller asking
  // for one id could silently be handed another, and `supersedeRelation`
  // lets a client build a chain it could not then read.

  /** Position in the supersession chain, 1-based. */
  version: number;
  /** The relation that replaced this one; `null` while it is current. */
  supersededBy: string | null;
  /** The relation this one replaced; `null` if it is the first. */
  supersedes: string | null;
  /** First relation in the chain — the edge's stable identity across every
   * revision of it, and so the key to group revisions by. `relationId`
   * changes on each supersede; this does not. */
  chainRoot: string;
  /** Which extractor produced it (`0` = written directly). */
  extractorId: number;
  /** When the extractor produced it — distinct from `validFromUnixNanos`,
   * which is when the fact it asserts began. */
  extractedAtUnixNanos: bigint;
  /** When it was tombstoned (`0n` = not tombstoned). `tombstoned` says
   * whether; this says when. */
  tombstonedAtUnixNanos: bigint;
  tombstoned: boolean;
}

/** A relation as detail and both list directions return it: its identity,
 * qualification, endpoints in the direction the fact reads, and `record`. */
export interface RelationDetail extends RelationEndpoints, RelationIdentity {
  record: RelationRecord;
}

export interface ListRelationsResult extends HttpMetadata {
  relations: RelationDetail[];
  count: number;
  /** Present when more rows follow; pass it back as `cursor`. */
  nextCursor?: string;
}

// --- statements ------------------------------------------------------------

/**
 * A statement's object: a tagged union discriminated by `kind`.
 *
 * The manifest's `enums` entry for `StatementObjectDto` carries
 * `tag = "kind", rename_all = "snake_case"`, so the tag rides in the object
 * alongside the variant's own fields: `{ kind: "entity", id }`.
 *
 * The tags are field *values*, not keys, so the camelCase seam leaves them
 * alone — `unix_nanos` on {@link StatementValue} stays `unix_nanos`, which is
 * what makes a `switch` on the discriminant safe.
 */
export type StatementObject =
  | { kind: "entity"; id: string }
  | { kind: "value"; value: StatementValue }
  | { kind: "memory"; id: string }
  | { kind: "statement"; id: string };

/** A scalar statement value: a tagged union discriminated by `type`. */
export type StatementValue =
  | { type: "text"; value: string }
  | { type: "integer"; value: bigint }
  | { type: "float"; value: number }
  | { type: "bool"; value: boolean }
  | { type: "unix_nanos"; value: bigint }
  /** Opaque bytes as a lowercase hex string. */
  | { type: "blob"; value: string }
  /** A stated time in its single ISO 8601 / EDTF form ("T09:30", "2026-12-21", "T10:05/T10:19"),
   * or a repeating time's canonical RFC 5545 rule ("FREQ=MONTHLY;BYDAY=1MO"), never one of its
   * occurrences. */
  | { type: "time"; value: string };

/** `GET /v1/statements` filters. */
export interface ListStatementsQuery {
  /** Subject entity id (UUID); omitted = any subject. */
  subject?: string;
  /** Predicate filter; omitted = any predicate. */
  predicate?: string;
  /** Kind filter (`fact`, `preference`, …); omitted = any kind. */
  kind?: string;
  /** Minimum confidence (`0.0` = no floor). */
  minConfidence?: number;
  /** Only current (non-superseded) statements (default true). */
  onlyCurrent?: boolean;
  /** Include tombstoned statements (default false). */
  includeTombstoned?: boolean;
  /** Page size; omitted → 100, clamped to `1..=1000`. */
  limit?: number;
  /** Resume after the previous page (its `nextCursor`). Keep the other
   * filters identical across pages — the cursor is bound to them. */
  cursor?: string;
}
/** `GET /v1/statements/{id}` options. */
export interface GetStatementQuery {
  /** Follow supersession to the current chain head (default true). */
  followSupersession?: boolean;
}
export interface StatementDetail extends HttpMetadata {
  statementId: string;
  kind: string;
  subject: string;
  /** The entity subject's canonical name; `null` for a pending or memory
   * subject, or when unknown. */
  subjectName: string | null;
  /** The entity subject's open kind; `null` when unknown. */
  subjectKind: string | null;
  predicate: string;
  object: StatementObject;
  /** The entity object's canonical name; `null` for an object that is not an
   * entity, or when unknown. */
  objectName: string | null;
  /** The entity object's open kind; `null` when unknown. */
  objectKind: string | null;
  /** `positive` when the claim affirms its object; `negative` when it denies
   * it: a value the subject does not hold (a replaced or ruled-out value),
   * never to be read as the value the subject has. */
  polarity: Polarity;
  /** Supporting memory IDs as decimal strings. */
  evidence: string[];
  confidence: number;
  /**
   * The claim's stored state: `current`, `superseded`, `contested`, `stale`,
   * `unsupported`, `retracted`, `voided`, or `unspecified`.
   *
   * `contested` is the one that asks something of a caller: the cell's value
   * is disputed, no claim in it is current, and every contesting claim carries
   * it. Closing a contest means naming one of them as the survivor — never a
   * choice the engine makes.
   *
   * Distinct from `tombstoned`, which is whether the row is deleted, and from
   * `supersededBy`, which is one claim's link to its replacement. Read
   * `unspecified` as "this server said nothing", never as `current`.
   */
  state: string;
  /** When the content happened, if it names an instant. */
  eventAtUnixNanos: bigint | null;
  /** When an event happened as its source states it (`"T10:05"`,
   * `"T10:05/T10:19"`, `"2026-12-21"`), whether or not it names an instant;
   * `null` for a claim that is no event or states no time. */
  eventTime: string | null;
  validFromUnixNanos: bigint | null;
  validToUnixNanos: bigint | null;
  assertionTimes: RecallCitedAssertionTime[];
  tombstoned: boolean;

  // --- supersession + provenance ---------------------------------------
  //
  // A statement's history was invisible from here: the read returned the head
  // of a chain with nothing to say it WAS a head, what it replaced, or what
  // replaced it. `followSupersession` defaults to true, so a caller asking
  // for one id could silently be handed another, and `supersedeStatement`
  // lets a client build a chain it could not read.

  /** Position in the supersession chain, 1-based. */
  version: number;
  /** The statement that replaced this one; absent while it is current. */
  supersededBy?: string;
  /** The statement this one replaced; absent if it is the first. */
  supersedes?: string;
  /** First statement in the chain — the claim's stable identity across every
   * revision of it, and so the key to group revisions by. `statementId`
   * changes on each supersede; this does not. */
  chainRoot: string;
  /** Which extractor produced it (`0` = written directly). */
  extractorId: number;
  /** When the extractor produced it — distinct from `eventAtUnixNanos`,
   * which is when the content happened. */
  extractedAtUnixNanos: bigint;
  /** Schema version it was written against, for reading a predicate whose
   * meaning moved between versions. */
  schemaVersion: number;
  /** When it was tombstoned (`0n` = not tombstoned). `tombstoned` says
   * whether; this says when. */
  tombstonedAtUnixNanos: bigint;
  /** Why it was retired (`"none"` while it is live), where `tombstoned`
   * only says that it was. */
  tombstoneReason: TombstoneReason;
}
export interface ListStatementsResult extends HttpMetadata {
  statements: StatementDetail[];
  count: number;
  /** Present when more rows follow; pass it back as `cursor`. */
  nextCursor?: string;
}

// --- graph -----------------------------------------------------------------

/** `GET /v1/graph` options. */
export interface GraphFetchQuery {
  /** Page size, clamped to `1..=500` (default 200). */
  limit?: number;
  /** Opaque keyset cursor from a previous page's `nextCursor`. */
  cursor?: string;
  /** Emit value-object statement nodes + `has_statement` edges. */
  includeStatements?: boolean;
  /** Emit source memory nodes + `mentions` edges. */
  includeMemories?: boolean;
  /** Emit memory↔memory edges. Requires `includeMemories`, else a 400. */
  includeMemoryEdges?: boolean;
  /** Include tombstoned statements/relations (default false). */
  includeTombstoned?: boolean;
  /** Keep only relations and statements valid at this instant. Not with the window bounds. */
  asOfUnixNanos?: bigint;
  /** Keep only relations whose validity overlaps `[validFrom, validTo)`;
   * either bound may be omitted. Not with `asOfUnixNanos`. */
  validFromUnixNanos?: bigint;
  validToUnixNanos?: bigint;
}
export interface GraphNode {
  id: string;
  kind: string;
  label: string;
  /** An entity's declared type qname; `null` for an open-type entity and
   * every other node. */
  typeQname: string | null;
  /** An entity's open kind; `null` when unknown and for every other node. */
  entityKind: string | null;
  /** A statement node's claim state; absent on every other node. */
  state?: ClaimState;
}
/** The statement a `fact` or `has_statement` edge projects. */
export interface GraphStatement {
  statementId: string;
  /** The predicate's registry qname. */
  predicate: string;
  state: ClaimState;
  /** `negative`: the source denies the claim; it is never a value of its
   * subject. */
  polarity: Polarity;
}
interface GraphEdgeEndpoints {
  fromId: string;
  toId: string;
}

export type GraphEdge = GraphEdgeEndpoints &
  (
    | ({
        kind: "relation";
        statement?: never;
        polarity: Polarity;
        modality: Modality;
        recurrence: Recurrence;
      } & RelationIdentity)
    | {
        kind: "fact" | "has_statement";
        label: string;
        statement: GraphStatement;
        polarity?: never;
        modality?: never;
        recurrence?: never;
      }
    | {
        kind: EdgeKind | "mentions";
        label: string;
        statement?: never;
        polarity?: never;
        modality?: never;
        recurrence?: never;
      }
  );
export interface GraphPage extends HttpMetadata {
  nodes: GraphNode[];
  edges: GraphEdge[];
  /** Absent on the last page. */
  nextCursor?: string;
}

// --- schema ----------------------------------------------------------------

/** `GET /v1/schema` selector. */
export interface SchemaGetQuery {
  /** Namespace; omitted = the credential's default. */
  namespace?: string;
  /** Version; `0`/omitted = the current one. */
  version?: number;
}
export interface Schema extends HttpMetadata {
  namespace: string;
  schemaVersion: number;
  schemaDocument: string;
  uploadedAtUnixNanos: bigint;
}
export interface SchemaError {
  /** Stable schema validation issue code. */
  code: string;
  message: string;
  line: number;
  column: number;
  length: number;
  severity: SchemaSeverity;
}
export interface SchemaUploadInput {
  schemaDocument: string;
  /** Validate without persisting (default false). */
  dryRun?: boolean;
  /** Accept a backward-incompatible change (default false). */
  /** Where this document declares: `"namespace"` (the default — the tenant's
   * base, which every space resolves) or `"space"` (an overlay at the caller's
   * effective space, which only that space resolves). Anything else the edge
   * refuses rather than narrowing to the base.
   *
   * Omitted reads as the namespace base. It is NOT inferred from the
   * effective space, which almost every request names. */
  scope?: "namespace" | "space";
}
export interface SchemaUploadResult extends HttpMetadata {
  namespace: string;
  schemaVersion: number;
  validationErrors: SchemaError[];
}
export interface SchemaValidateInput {
  schemaDocument: string;
  /** Which scope the declaration applies at: `"namespace"` (the default —
   * the tenant's base, which every space resolves) or `"space"`, an overlay
   * only the caller's own space sees. Never inferred from the effective
   * space; anything but those two values is rejected. */
  scope?: string;
}
export interface SchemaValidateResult extends HttpMetadata {
  namespace: string;
  wouldBeVersion: number;
  validationErrors: SchemaError[];
}
export interface SchemaReplaceInput {
  schemaDocument: string;
  /** Required, and not defaulted by the edge: drop what the new schema omits. */
  forceDropExisting: boolean;
  /** Which scope the declaration applies at: `"namespace"` (the default —
   * the tenant's base, which every space resolves) or `"space"`, an overlay
   * only the caller's own space sees. Never inferred from the effective
   * space; anything but those two values is rejected. */
  scope?: string;
}
export interface SchemaReplaceResult extends HttpMetadata {
  namespace: string;
  schemaVersion: number;
  droppedCount: number;
  validationErrors: SchemaError[];
}

// --- space lifecycle -------------------------------------------------------
//
// All three act on the caller's effective space: Brain resolves it from the
// credential and never takes it from the request, so none of them names one.

export interface CreateSpaceInput {
  /** Opaque caller metadata. Write-only: no op returns it. */
  metadata?: string;
}
export interface SpaceProvision extends HttpMetadata {
  /** The id the deployment names the space by. */
  spaceId: string;
  /**
   * Whether THIS call created it. The op is idempotent, so the rest of the
   * body is identical either way and this is the only thing that tells
   * "made it" from "it was already there".
   */
  created: boolean;
  createdAtUnixNanos: bigint;
  lastActiveUnixNanos: bigint;
  memoryCount: number;
  sessionCount: number;
}
/** Paging for the spaces in the caller's namespace. */
export interface ListSpacesQuery {
  /** Page size from 1 to 1000. Defaults to 50. */
  limit?: number;
  /** Opaque lowercase hex continuation from the previous page's `meta.nextCursor`. */
  cursor?: string;
  /** Only these spaces, 1 to 200 distinct `spaceId`s; ones not in the caller's namespace are absent from the page. Empty sends no filter. */
  ids?: string[];
}
export interface SpaceSummary {
  /** The id the deployment names the space by. */
  spaceId: string;
  createdAtUnixNanos: bigint;
  lastActiveUnixNanos: bigint;
  memoryCount: number;
  sessionCount: number;
}
export interface ListSpacesMeta {
  /** Absent on the last page. */
  nextCursor?: string;
  /**
   * `false` when the listing covered only the caller's shard. Treat a `false`
   * as partial: concluding a space is gone from an incomplete listing is the
   * failure this field exists to prevent.
   */
  crossShardComplete: boolean;
}
/**
 * One cursor page of spaces. A page can hold fewer than `limit` spaces, even
 * none, and still carry `meta.nextCursor`: page until it is absent.
 */
export interface ListSpacesResult extends HttpMetadata {
  data: SpaceSummary[];
  meta: ListSpacesMeta;
}
/** A figure the engine reports exactly, or says it cannot report now. */
export type Known<T> = { state: "exact"; value: T } | { state: "unknown"; reason: UnknownReason };
export type SpaceCardinality = { exactness: "exact"; value: number } | { exactness: "unindexed" };

export interface SpaceCounts {
  memories: SpaceCardinality;
  entities: SpaceCardinality;
  relations: SpaceCardinality;
  sessions: SpaceCardinality;
  statements: SpaceCardinality;
  forgotten: SpaceCardinality;
}

export interface MemoryKindCounts {
  episodic: SpaceCardinality;
  semantic: SpaceCardinality;
  consolidated: SpaceCardinality;
}
/** Bytes stored per store class. */
export interface StoreClassBytes {
  records: number;
  vectors: number;
  lexical: number;
  graph: number;
}
export type ExtractionMode = "enabled" | "disabled";

/** `GET /v1/spaces/{space}/state`. */
export interface SpaceState extends HttpMetadata {
  extraction: ExtractionMode;
  counts: Known<SpaceCounts>;
  byKind: Known<MemoryKindCounts>;
  storedBytes: Known<StoreClassBytes>;
  /** Advances whenever the space's statistics are recomputed. */
  statsEpoch: number;
}

export function assertSafeCount(value: unknown, field: string): asserts value is number {
  if (typeof value !== "number" || !Number.isSafeInteger(value) || value < 0) {
    throw new BrainHttpError(0, "protocol", `invalid count field: ${field}`);
  }
}

function spaceStateObject(value: unknown, field: string): Record<string, unknown> {
  if (typeof value !== "object" || value === null || Array.isArray(value)) {
    throw new BrainHttpError(0, "protocol", `invalid space state field: ${field}`);
  }
  return value as Record<string, unknown>;
}

function spaceStateValues(value: unknown, group: string): Record<string, unknown> | undefined {
  const figure = spaceStateObject(value, group);
  if (figure.state === "unknown") return undefined;
  if (figure.state !== "exact") {
    throw new BrainHttpError(0, "protocol", `invalid space state field: ${group}.state`);
  }
  return spaceStateObject(figure.value, `${group}.value`);
}

function validateSpaceCounts(value: unknown, group: string, fields: readonly string[]): void {
  const values = spaceStateValues(value, group);
  if (values === undefined) return;
  for (const field of fields) {
    const path = `${group}.value.${field}`;
    const count = spaceStateObject(values[field], path);
    switch (count.exactness) {
      case "unindexed":
        break;
      case "exact":
        assertSafeCount(count.value, `${path}.value`);
        break;
      default:
        throw new BrainHttpError(0, "protocol", `invalid space state field: ${path}.exactness`);
    }
  }
}

export function decodeSpaceState(value: unknown): SpaceState {
  const state = spaceStateObject(value, "state");
  if (state.extraction !== "enabled" && state.extraction !== "disabled") {
    throw new BrainHttpError(0, "protocol", "invalid space state field: extraction");
  }
  validateSpaceCounts(state.counts, "counts", [
    "memories",
    "entities",
    "relations",
    "sessions",
    "statements",
    "forgotten",
  ] satisfies (keyof SpaceCounts)[]);
  validateSpaceCounts(state.byKind, "byKind", [
    "episodic",
    "semantic",
    "consolidated",
  ] satisfies (keyof MemoryKindCounts)[]);
  const storedBytes = spaceStateValues(state.storedBytes, "storedBytes");
  if (storedBytes !== undefined) {
    for (const field of [
      "records",
      "vectors",
      "lexical",
      "graph",
    ] satisfies (keyof StoreClassBytes)[]) {
      assertSafeCount(storedBytes[field], `storedBytes.value.${field}`);
    }
  }
  assertSafeCount(state.statsEpoch, "statsEpoch");
  return value as SpaceState;
}

/** Options for waiting on an accepted-write watermark. */
export interface HttpWaitSettledOptions {
  timeoutMs: number;
  acceptedWriteLsn?: bigint;
  signal?: AbortSignal;
}

export interface SpaceStatusFailure {
  writeLsn: bigint;
  member: number;
  stage: LifecycleStage;
  cause: LifecycleFailureCause;
  /** When the failure was recorded, if known. */
  atUnixNanos: bigint | null;
  /** Decimal ID of the memory the failed member wrote, if known. */
  memoryId: string | null;
}

export type SchemaRederivationState = "idle" | "running" | "complete" | "failed";

/** Background progress for the active schema generation. */
export interface SchemaRederivationStatus {
  schemaGenerationId: SchemaGenerationId;
  state: SchemaRederivationState;
  scanComplete: boolean;
  examined: bigint;
  replaced: bigint;
  skipped: bigint;
  pending: bigint;
  failed: bigint;
}

/** Settlement snapshot for the addressed space. */
export interface SpaceStatus extends HttpMetadata {
  acceptedWriteLsn: bigint;
  settledThroughLsn: bigint;
  settled: boolean;
  /**
   * Every write is settled and no derivation stage has work queued or in
   * flight, consolidation and schema re-derivation included. Only work started
   * by a later write or schema change makes it false again.
   */
  quiescent: boolean;
  /** Writes whose memory still waits for its embedding. */
  embeddingPending: number;
  extractionPending: number;
  entityResolutionPending: number;
  statementIndexingPending: number;
  lexicalPublicationPending: number;
  statementVectorsQueued: number;
  statementVectorsInFlight: number;
  /** Memories queued for their similarity and temporal links. */
  linksPending: number;
  autoEdgesPending: number;
  temporalEdgesPending: number;
  /** Memories queued for consolidation, including those a running pass holds until it commits. */
  consolidationPending: number;
  failedWrites: number;
  /** Open entities waiting under the identity keys their referring roles
   * carried; each resolves whenever identity arrives for one of its keys.
   * Neither verdict waits for them. */
  openReferences: number;
  /** Open references with a review proposal pending against the confirmed
   * entities holding their key. Neither verdict waits for them. */
  ambiguousReferences: number;
  /** Referring roles the space's current publications keep as their words
   * because they carry no key any identity could resolve. They never become
   * entities and close only when the memory publishes again without them or
   * is forgotten. Neither verdict waits for them. */
  unkeyedReferences: number;
  /** Facts refused when they were composed, such as a malformed extraction.
   * They are not failed writes. */
  refusedFacts: number;
  firstFailure: SpaceStatusFailure | null;
  latestFailure: SpaceStatusFailure | null;
  schemaRederivation: SchemaRederivationStatus;
  /** Memories queued for embedding and extraction, as the space last measured them. */
  processingLag: number;
  /** The lag the space may reach before new writes wait for it to drain. */
  processingLagBudget: number;
}

function invalidField(field: string): never {
  throw new BrainHttpError(0, "protocol", `invalid settlement field: ${field}`);
}

function objectField(value: unknown, field: string): Record<string, unknown> {
  if (value === null || typeof value !== "object" || Array.isArray(value)) {
    return invalidField(field);
  }
  return value as Record<string, unknown>;
}

function decimalU64(
  value: unknown,
  field: string,
  invalid: (field: string) => never = invalidField,
): bigint {
  return parseDecimalU64(value, field, invalid);
}

function lifecycleStage(value: unknown): LifecycleStage {
  if (typeof value === "number" && typeof LifecycleStage[value] === "string") {
    return value as LifecycleStage;
  }
  return invalidField("stage");
}

function lifecycleFailureCause(value: unknown): LifecycleFailureCause {
  if (typeof value === "number" && typeof LifecycleFailureCause[value] === "string") {
    return value as LifecycleFailureCause;
  }
  return invalidField("cause");
}

function memberField(value: unknown): number {
  if (typeof value !== "number" || !Number.isInteger(value) || value < 0 || value > 0xffff_ffff) {
    return invalidField("member");
  }
  return value;
}

const statusFailureStages = new Map([
  ["extraction", LifecycleStage.Extraction],
  ["entity_resolution", LifecycleStage.EntityResolution],
  ["statement_indexing", LifecycleStage.StatementIndexing],
  ["lexical_publication", LifecycleStage.LexicalPublication],
  ["statement_vectors", LifecycleStage.StatementVectors],
  ["auto_edges", LifecycleStage.AutoEdges],
  ["temporal_edges", LifecycleStage.TemporalEdges],
  ["embedding", LifecycleStage.Embedding],
]);

const statusFailureCauses = new Map([
  ["permanent_provider_failure", LifecycleFailureCause.PermanentProviderFailure],
  ["retry_exhausted", LifecycleFailureCause.RetryExhausted],
  ["publication_failed", LifecycleFailureCause.PublicationFailed],
  ["invalid_data", LifecycleFailureCause.InvalidData],
]);

function namedEnumField<T>(value: unknown, names: ReadonlyMap<string, T>, field: string): T {
  if (typeof value !== "string") return invalidField(field);
  return names.get(value) ?? invalidField(field);
}

function failureFields(value: Record<string, unknown>) {
  return {
    stage: lifecycleStage(value.stage),
    cause: lifecycleFailureCause(value.cause),
  };
}

function optionalNanos(value: unknown): bigint | null {
  if (value === null || value === undefined) return null;
  if (typeof value === "bigint") return value;
  if (typeof value === "number" && Number.isSafeInteger(value) && value >= 0) return BigInt(value);
  return invalidField("atUnixNanos");
}

function optionalMemoryId(value: unknown): string | null {
  if (value === null || value === undefined) return null;
  if (typeof value === "string" && /^(?:0|[1-9][0-9]{0,38})$/.test(value)) return value;
  return invalidField("memoryId");
}

function decodeFailure(value: unknown): SpaceStatusFailure | null {
  if (value === null) return null;
  const failure = objectField(value, "failure");
  return {
    writeLsn: decimalU64(failure.writeLsn, "writeLsn"),
    member: memberField(failure.member),
    stage: namedEnumField(failure.stage, statusFailureStages, "stage"),
    cause: namedEnumField(failure.cause, statusFailureCauses, "cause"),
    atUnixNanos: optionalNanos(failure.atUnixNanos),
    memoryId: optionalMemoryId(failure.memoryId),
  };
}

function decodeSchemaRederivation(value: unknown): SchemaRederivationStatus {
  const progress = objectField(value, "schemaRederivation");
  const { schemaGenerationId, state, scanComplete } = progress;
  if (!(schemaGenerationId instanceof Uint8Array)) return invalidField("schemaGenerationId");
  if (state !== "idle" && state !== "running" && state !== "complete" && state !== "failed") {
    return invalidField("schemaRederivation.state");
  }
  if (typeof scanComplete !== "boolean") return invalidField("schemaRederivation.scanComplete");
  return {
    schemaGenerationId,
    state,
    scanComplete,
    examined: decimalU64(progress.examined, "schemaRederivation.examined"),
    replaced: decimalU64(progress.replaced, "schemaRederivation.replaced"),
    skipped: decimalU64(progress.skipped, "schemaRederivation.skipped"),
    pending: decimalU64(progress.pending, "schemaRederivation.pending"),
    failed: decimalU64(progress.failed, "schemaRederivation.failed"),
  };
}

export function decodeSpaceStatus(value: unknown): SpaceStatus {
  const status = objectField(value, "spaceStatus");
  if (typeof status.settled !== "boolean") return invalidField("settled");
  if (typeof status.quiescent !== "boolean") return invalidField("quiescent");
  assertSafeCount(status.embeddingPending, "embeddingPending");
  assertSafeCount(status.extractionPending, "extractionPending");
  assertSafeCount(status.entityResolutionPending, "entityResolutionPending");
  assertSafeCount(status.statementIndexingPending, "statementIndexingPending");
  assertSafeCount(status.lexicalPublicationPending, "lexicalPublicationPending");
  assertSafeCount(status.statementVectorsQueued, "statementVectorsQueued");
  assertSafeCount(status.statementVectorsInFlight, "statementVectorsInFlight");
  assertSafeCount(status.linksPending, "linksPending");
  assertSafeCount(status.autoEdgesPending, "autoEdgesPending");
  assertSafeCount(status.temporalEdgesPending, "temporalEdgesPending");
  assertSafeCount(status.consolidationPending, "consolidationPending");
  assertSafeCount(status.failedWrites, "failedWrites");
  assertSafeCount(status.openReferences, "openReferences");
  assertSafeCount(status.ambiguousReferences, "ambiguousReferences");
  assertSafeCount(status.unkeyedReferences, "unkeyedReferences");
  assertSafeCount(status.refusedFacts, "refusedFacts");
  assertSafeCount(status.processingLag, "processingLag");
  assertSafeCount(status.processingLagBudget, "processingLagBudget");
  return {
    ...status,
    acceptedWriteLsn: decimalU64(status.acceptedWriteLsn, "acceptedWriteLsn"),
    settledThroughLsn: decimalU64(status.settledThroughLsn, "settledThroughLsn"),
    settled: status.settled,
    quiescent: status.quiescent,
    embeddingPending: status.embeddingPending,
    extractionPending: status.extractionPending,
    entityResolutionPending: status.entityResolutionPending,
    statementIndexingPending: status.statementIndexingPending,
    lexicalPublicationPending: status.lexicalPublicationPending,
    statementVectorsQueued: status.statementVectorsQueued,
    statementVectorsInFlight: status.statementVectorsInFlight,
    linksPending: status.linksPending,
    autoEdgesPending: status.autoEdgesPending,
    temporalEdgesPending: status.temporalEdgesPending,
    consolidationPending: status.consolidationPending,
    failedWrites: status.failedWrites,
    openReferences: status.openReferences,
    ambiguousReferences: status.ambiguousReferences,
    unkeyedReferences: status.unkeyedReferences,
    refusedFacts: status.refusedFacts,
    firstFailure: decodeFailure(status.firstFailure),
    latestFailure: decodeFailure(status.latestFailure),
    schemaRederivation: decodeSchemaRederivation(status.schemaRederivation),
    processingLag: status.processingLag,
    processingLagBudget: status.processingLagBudget,
  };
}

export interface SpaceErased extends HttpMetadata {
  /** The id the deployment names the space by. */
  spaceId: string;
  /** `false` when there was no registry row — already erased, or never written to. */
  existed: boolean;
  memoriesForgotten: number;
}

// --- session lifecycle -----------------------------------------------------

export interface CreateSessionInput {
  /**
   * Client-chosen, so a caller's own conversation id can BE the session id
   * rather than needing a mapping. The op is idempotent on it.
   */
  sessionId: bigint;
  title?: string;
}
export interface SessionProvision extends HttpMetadata {
  /** The id the deployment names the space by; a request may send it back to address the same space. */
  spaceId: string;
  sessionId: bigint;
  /** Whether THIS call created it; the op is idempotent. */
  created: boolean;
  createdAtUnixNanos: bigint;
  lastActiveUnixNanos: bigint;
  memoryCount: number;
}
/** Paging for the sessions in the caller's space. */
export interface ListSessionsQuery {
  /** Page size from 1 to 1000. Defaults to 50. */
  limit?: number;
  /** Opaque lowercase hex continuation from the previous page's `meta.nextCursor`. */
  cursor?: string;
}
export interface SessionSummary {
  sessionId: bigint;
  createdAtUnixNanos: bigint;
  lastActiveUnixNanos: bigint;
  title?: string;
  memoryCount: number;
}
export interface SessionDetail extends HttpMetadata {
  sessionId: bigint;
  title?: string;
  memoryCount: number;
  createdAt: MemoryTimestamp;
  lastActive: MemoryTimestamp;
}

export interface ListSessionsMeta {
  /** The id the deployment names the space by; a request may send it back to address the same space. */
  spaceId: string;
  /** Absent on the last page. */
  nextCursor?: string;
}
/**
 * One cursor page of sessions, most recently active first. A page can hold
 * fewer than `limit` sessions, even none, and still carry `meta.nextCursor`:
 * page until it is absent.
 */
export interface ListSessionsResult extends HttpMetadata {
  data: SessionSummary[];
  meta: ListSessionsMeta;
}
export interface DeleteSessionQuery {
  /** The irreversible form, which has to be asked for by name. */
  hard?: boolean;
}
export interface SessionErased extends HttpMetadata {
  /** The id the deployment names the space by; a request may send it back to address the same space. */
  spaceId: string;
  sessionId: bigint;
  existed: boolean;
  memoriesForgotten: number;
}

// --- entity authoring ------------------------------------------------------

/**
 * A WHOLESALE replace, matching the edge's `PUT`: an omitted `aliases` or
 * `attributes` CLEARS it. `getEntity` returns both, so a read-modify-write
 * round-trips.
 */
export interface UpdateEntityInput {
  canonicalName: string;
  aliases?: string[];
  /** The complete attribute blob, lowercase hex. */
  attributes?: string;
}
export interface RenameEntityInput {
  newCanonicalName: string;
}
export interface MergeEntitiesInput {
  /** The entity to fold into the survivor. */
  merged: string;
  confidence?: number;
  reason?: string;
}
export interface MergeEntitiesResult extends HttpMetadata {
  auditId: string;
  /** How long the merge stays reversible. */
  gracePeriodSeconds: number;
}
export interface UnmergeEntityResult extends HttpMetadata {
  restoredEntityId: string;
}
export interface TombstoneEntityQuery {
  reason?: string;
}
export interface TombstoneResult extends HttpMetadata {
  tombstonedAtUnixNanos: bigint;
}

// --- statement authoring ---------------------------------------------------

/**
 * Assert a claim.
 *
 * `eventAt` is when the thing HAPPENED; `validFrom`/`validTo` are when the
 * claim is held to be true. A meeting that happened Monday and is believed
 * from Tuesday has different values for the two.
 */
export interface CreateStatementInput {
  /** `fact` | `preference` | `event` | `attribute` | `relation` | `directive`. */
  kind: string;
  subject: string;
  predicate: string;
  object: StatementObject;
  confidence?: number;
  eventAtUnixNanos?: bigint;
  validFromUnixNanos?: bigint;
  validToUnixNanos?: bigint;
  extractorId?: number;
  schemaVersion?: number;
  sessionId?: bigint;
  /** Memory ids this claim rests on — 128-bit decimal strings. */
  evidence?: string[];
}
export interface CreateStatementResult extends HttpMetadata {
  statementId: string;
  /**
   * A statement this one automatically superseded, when Brain recognised it
   * as a revision of an existing claim.
   */
  autoSuperseded?: string;
  /** The chain this claim belongs to — its identity across revisions. */
  chainRoot: string;
}
export interface SupersedeStatementResult extends HttpMetadata {
  newStatementId: string;
  chainRoot: string;
  version: number;
}
export interface RetireStatementQuery {
  /** Why it is being retired; the edge reads an omitted reason as `"user_request"`. */
  reason?: RetireReason;
  message?: string;
}
export interface RetractStatementResult extends HttpMetadata {
  retractedAtUnixNanos: bigint;
  /**
   * When the content itself is scheduled to be zeroed. A retraction is
   * stronger than a tombstone for exactly this reason.
   */
  willZeroAtUnixNanos: bigint;
}
export interface StatementHistoryQuery {
  includeTombstoned?: boolean;
  limit?: number;
  cursor?: string;
}
export interface StatementHistoryResult extends HttpMetadata {
  items: StatementDetail[];
  chainRoot: string;
  totalVersions: number;
  nextCursor?: string;
}

// --- relation authoring ----------------------------------------------------

export interface CreateRelationInput {
  /** A declared relation type or the wording of an open relation. */
  relationType: string;
  /** Meaning of unmatched wording, stored on an open `brain:related_to` relation. */
  definition?: string;
  fromEntity: string;
  toEntity: string;
  confidence?: number;
  validFromUnixNanos?: bigint;
  validToUnixNanos?: bigint;
  extractorId?: number;
  sessionId?: bigint;
  evidence?: string[];
  /**
   * An opaque property blob, lowercase hex. A supersede REPLACES it, which is
   * why `getRelation` returns it.
   */
  properties?: string;
}
export interface CreateRelationResult extends HttpMetadata {
  relationId: string;
}
export interface SupersedeRelationResult extends HttpMetadata {
  newRelationId: string;
  version: number;
}
export interface TombstoneRelationQuery {
  /** Why the edge is being retired; the edge reads an omitted reason as
   * `"user_request"`. Matches {@link RetireStatementQuery}. */
  reason?: RetireReason;
  /** A human note kept alongside the code. */
  message?: string;
}

// --- schema introspection + drop -------------------------------------------

export interface ListSchemasQuery {
  limit?: number;
  cursor?: string;
}
export interface SchemaVersion {
  schemaVersion: number;
  uploadedAtUnixNanos: bigint;
  /**
   * Which validator accepted it — a document an older validator passed is not
   * necessarily one the current validator would.
   */
  hasSourceText: boolean;
}
export interface ListSchemasResult extends HttpMetadata {
  namespace: string;
  items: SchemaVersion[];
  total: number;
  nextCursor?: string;
}
export interface Extractor {
  /** The id statements carry as `extractorId`. */
  extractorId: number;
  namespace: string;
  name: string;
  kind: ExtractorKind;
  schemaVersion: number;
  createdAtUnixNanos: bigint;
}
/** Paging for the extractors the caller's scope resolves. */
export interface ListExtractorsQuery {
  /** Page size from 1 to 1000. Defaults to 50. */
  limit?: number;
  /** Opaque lowercase hex continuation from the previous page's `meta.nextCursor`. */
  cursor?: string;
}
export interface ListExtractorsMeta {
  /** Absent on the last page. */
  nextCursor?: string;
}
/**
 * One cursor page of extractors, ordered by qualified name. A page can hold
 * fewer than `limit` rows, even none, and still carry `meta.nextCursor`: page
 * until it is absent.
 */
export interface ListExtractorsResult extends HttpMetadata {
  data: Extractor[];
  meta: ListExtractorsMeta;
}
export interface DropSchemaQuery {
  /**
   * Consent to orphan live rows — they survive as plain memories no longer
   * enriched from the typed-graph tables. A type nothing uses drops without
   * it, so this is not a generic "yes I'm sure".
   */
  force?: boolean;
  /** Which scope the declaration applies at: `"namespace"` (the default —
   * the tenant's base, which every space resolves) or `"space"`, an overlay
   * only the caller's own space sees. Never inferred from the effective
   * space; anything but those two values is rejected. */
  scope?: string;
}
export interface DropSchemaResult extends HttpMetadata {
  namespace: string;
  /** The new active version, or `0` when nothing was dropped. */
  schemaVersion: number;
  targetKind: SchemaDropTarget;
  targetName: string;
  /**
   * `false` with `liveRows > 0` means the type is still in use and `force`
   * was not set — nothing changed.
   */
  dropped: boolean;
  liveRows: number;
  validationErrors: SchemaError[];
}

// --- memory extras ---------------------------------------------------------

/**
 * A memory whose embedding the caller computed.
 *
 * `modelFingerprint` is required because vectors from different models are
 * not comparable: a recall that mixed them would rank nonsense confidently.
 */
export interface EncodeVectorInput {
  text: string;
  sourceContext?: SourceContext;
  vector: number[];
  /** 16 bytes as lowercase hex (32 characters). */
  modelFingerprint: string;
  session?: bigint;
  kind?: Named<MemoryKind>;
  salienceHint?: number;
  /**
   * Collapse a repeat onto the memory it duplicates. `true` when left unset:
   * Brain dedupes this route on `(spaceId, sessionId, BLAKE3(text))`, so
   * re-sending the same text returns the existing `memoryId` with
   * `wasDeduplicated` set and writes nothing new. Set `false` when the same
   * text is a genuinely distinct observation that must coexist, and two
   * memories are the intended outcome.
   */
  deduplicate?: boolean;
}
export interface MaterializeProceduralInput {
  sessions?: bigint[];
  topK?: number;
  minConfidence?: number;
  categories?: string[];
}
export interface MaterializeProceduralResult extends HttpMetadata {
  systemBlock: string;
  /** The statements it was rendered from, so a caller can show its work. */
  statementIds: string[];
  totalCandidates: number;
  /**
   * `true` means directives did not make it in — do not read the block as the
   * whole set.
   */
  trimmedByBudget: boolean;
}

// --- query introspection ---------------------------------------------------

export interface FusionConfig {
  k: number;
  semanticWeight: number;
  lexicalWeight: number;
  graphWeight: number;
}
/** A bi-temporal window. Milliseconds, matching the edge. */
export interface TimeRange {
  fromUnixMs?: number;
  toUnixMs?: number;
}
export interface QueryInput {
  text: string;
  entityAnchor?: string;
  kinds?: string[];
  predicates?: string[];
  sessions?: bigint[];
  /** When the content was true. */
  timeRange?: TimeRange;
  /**
   * What was BELIEVED at a point in time — a different axis from
   * `timeRange`. Collapsing them is how bi-temporal data stops being
   * bi-temporal.
   */
  asOfRecordTimeUnixNanos?: bigint;
  confidenceMin?: number;
  includeTombstoned?: boolean;
  includeSuperseded?: boolean;
  limit?: number;
  /**
   * `auto`, or a pinned list of `semantic` / `lexical` / `graph`. Pinning is
   * what makes an explain answer "what would THIS plan cost" rather than
   * "what would the router pick today".
   */
  retrievers?: string[];
  fusion?: FusionConfig;
}
export interface QueryExplainResult extends HttpMetadata {
  planText: string;
  /** An estimate — nothing ran. For the real figure, trace it. */
  estimatedCostMs: number;
}
export interface QueryTraceResult extends HttpMetadata {
  traceText: string;
  /** A measurement — the query RAN to produce this. */
  totalLatencyMs: number;
}

// --- BYOK provider credentials ---------------------------------------------

export interface PutLlmCredentialInput {
  /** `openai` | `anthropic`. */
  provider: string;
  /**
   * Model override. Omission selects the deployment's model for the provider.
   * The built-ins are `gpt-6.2-sol` for OpenAI and `claude-haiku-4-5` for
   * Anthropic. Deployments can override either default. Read the resolved
   * values with `GET /v1/llm-credential/defaults`.
   */
  model?: string;
  /** API prefix. A new key with no URL uses the official provider endpoint. */
  baseUrl?: string;
  /** A fresh key, required for registration or a provider or endpoint
   * change. Omit it to change only the model of the installed credential; a
   * keyless change of provider or endpoint is refused with `409
   * llm_credential.base_url_key_required`. */
  apiKey?: string;
}
/** The credential `PUT /v1/llm-credential` registered. */
export interface PutLlmCredentialResult extends HttpMetadata {
  provider: string;
  model: string;
  /** The endpoint this key is sent to, as registered. */
  baseUrl: string;
  /** Last-four display suffix of the provider key; treat it as sensitive. */
  fingerprint: string;
  /** Registration time. */
  createdAtUnixNanos: bigint;
}
export interface LlmCredential extends HttpMetadata {
  provider: string;
  model: string;
  /** Effective provider API prefix. */
  baseUrl: string;
  /** Whether the stored URL passes the deployment's current policy. */
  baseUrlAllowed: boolean;
  /**
   * Last-four display suffix of the provider key. This is a small amount of
   * key material, so treat it as sensitive rather than as an opaque identifier.
   */
  fingerprint: string;
  /** Registration time. */
  createdAtUnixNanos: bigint;
}
/** Resolved deployment model names for provider registration. */
export interface LlmProviderDefaults {
  openai: string;
  anthropic: string;
}
export interface LlmCredentialDeleted extends HttpMetadata {
  /**
   * `false` when there was nothing to remove — which matters when the call is
   * part of an incident response.
   */
  deleted: boolean;
}
/** Outcome of a provider credential check. */
export type LlmCredentialVerifyOutcome =
  | "ok"
  | "unauthorized"
  | "not_found"
  | "unreachable"
  | "refused_by_policy"
  | "tls_error"
  | "timeout"
  | "rate_limited";

/** Result of checking a provider credential. */
export interface LlmCredentialCheck extends HttpMetadata {
  status: LlmCredentialVerifyOutcome;
  valid?: boolean;
  reason?: string;
  provider: string;
}

// --- change feed (SSE) -----------------------------------------------------

export interface SubscribeQuery {
  sessions?: bigint[];
  kinds?: Named<MemoryKind>[];
  memories?: string[];
  includeHistory?: boolean;
  /** Resume after this opaque SSE event ID. */
  fromCursor?: string;
  maxInflight?: number;
}
export interface SubscriptionEvent {
  eventType: string;
  /** A 128-bit decimal string. */
  memoryId: string;
  /** `null` for a sessionless memory. */
  sessionId: bigint | null;
  text: string;
  kind: MemoryKind;
  salience: number;
  timestampUnixNanos: bigint;
  /** The business event’s WAL position. */
  lsn: bigint;
  /**
   * Typed-graph detail, tagged by `type`. Left open: the 13 variants are a
   * closed set on the edge but an open one here, and a client that switches
   * on `type` reads the same either way.
   */
  graph?: { type: string } & Record<string, unknown>;
  edge?: EdgeEvent;
}
/** A memory-graph edge change on the feed. */
export interface EdgeEvent {
  fromKind: EdgeEndKind;
  /** A decimal string for a memory end, a UUID for an entity end. */
  fromId: string;
  toKind: EdgeEndKind;
  toId: string;
  kind: EdgeEventKind;
  relationTypeId: number | null;
  weight: number;
  relationId: string | null;
  supersededRelationId: string | null;
  origin: EdgeOrigin;
}
/**
 * The terminal item on a feed. Carries where the feed got to, so the next
 * connection resumes exactly rather than replaying or skipping.
 */
export interface SubscriptionClosed {
  finalCursor: string | null;
  /** `unsubscribed` | `ended` | `error`. */
  reason: string;
}
export interface LifecycleObligation {
  stage: LifecycleStage;
  item: string;
  token: bigint;
}

export type LifecycleState =
  | { state: "accepted" | "repair_started" | "settled" }
  | { state: "queued" | "started" | "retrying" | "skipped"; obligation: LifecycleObligation }
  | { state: "completed"; obligation: LifecycleObligation; count: bigint }
  | { state: "replaced"; obligation: LifecycleObligation; replacement: LifecycleObligation }
  /** A stage failed; the write will not settle in this attempt. Independent
   * stages may still drain. */
  | { state: "failed"; stage: LifecycleStage; cause: LifecycleFailureCause }
  /** The attempt ended with nothing outstanding and a stage failure recorded,
   * the failure named here. Sent once per such attempt; only an operator
   * repair continues the write. */
  | { state: "halted"; stage: LifecycleStage; cause: LifecycleFailureCause };

export interface LifecycleEvent {
  cursor: string;
  position: bigint;
  writeLsn: bigint;
  member: number;
  attempt: bigint;
  state: LifecycleState;
}

export interface LaggedEvent {
  cursor: string;
  firstMissed: bigint;
  lastMissed: bigint;
}

/**
 * Live business events lost because the reader fell behind the live feed.
 * The live feed has no replay: refetch the affected state. `cursor` is the
 * journal position already reached.
 */
export interface LiveLaggedEvent {
  cursor: string;
  missed: bigint;
}

export interface SupersededEvent {
  cursor: string;
  memoryId: string;
  supersededBy: string;
}

export interface RestoredEvent {
  cursor: string;
  memoryId: string;
}

export interface ForgottenEvent {
  cursor: string;
  memoryId: string;
  mode: "soft" | "hard";
}

/** The receipt, a change, a journal event, a missed range, or closure. */
export type FeedItem =
  | { kind: "receipt"; receipt: HttpReceipt; serverRequestId: bigint | undefined }
  | { kind: "event"; event: SubscriptionEvent }
  | { kind: "lifecycle"; event: LifecycleEvent }
  | { kind: "lagged"; event: LaggedEvent }
  | { kind: "live_lagged"; event: LiveLaggedEvent }
  | { kind: "superseded"; event: SupersededEvent }
  | { kind: "restored"; event: RestoredEvent }
  | { kind: "forgotten"; event: ForgottenEvent }
  | { kind: "closed"; closed: SubscriptionClosed };

function eventCursor(cursor: string | undefined): string {
  if (!cursor) return invalidField("cursor");
  return cursor;
}

function invalidJournalField(field: string): never {
  throw new BrainHttpError(0, "protocol", `invalid subscription frame field: ${field}`);
}

function journalMemoryId(value: unknown, field: string): string {
  if (
    typeof value !== "string" ||
    !/^(?:0|[1-9][0-9]{0,38})$/.test(value) ||
    BigInt(value) >= 1n << 128n
  ) {
    return invalidJournalField(field);
  }
  return value;
}

function decodeObligation(value: unknown): LifecycleObligation {
  const obligation = objectField(value, "obligation");
  if (typeof obligation.item !== "string") return invalidField("obligation.item");
  return {
    stage: lifecycleStage(obligation.stage),
    item: obligation.item,
    token: decimalU64(obligation.token, "obligation.token"),
  };
}

function decodeLifecycleState(value: unknown): LifecycleState {
  const payload = objectField(value, "state");
  const { state } = payload;
  switch (state) {
    case "accepted":
    case "repair_started":
    case "settled":
      return { state };
    case "queued":
    case "started":
    case "retrying":
    case "skipped":
      return { state, obligation: decodeObligation(payload.obligation) };
    case "completed":
      return {
        state,
        obligation: decodeObligation(payload.obligation),
        count: decimalU64(payload.count, "count"),
      };
    case "replaced":
      return {
        state,
        obligation: decodeObligation(payload.obligation),
        replacement: decodeObligation(payload.replacement),
      };
    case "failed":
    case "halted":
      return { state, ...failureFields(payload) };
    default:
      return invalidField("state");
  }
}

export function decodeSubscriptionItem(
  event: string | undefined,
  body: unknown,
  cursor: string | undefined,
): FeedItem {
  if (event === "closed") {
    const { finalCursor, reason } = objectField(body, "closed");
    if (finalCursor !== null && typeof finalCursor !== "string") return invalidField("finalCursor");
    if (typeof reason !== "string") return invalidField("reason");
    return { kind: "closed", closed: { finalCursor, reason } };
  }
  const payload = objectField(body, "subscription event");
  if (event === "lagged") {
    const firstMissed = decimalU64(payload.firstMissed, "firstMissed");
    const lastMissed = decimalU64(payload.lastMissed, "lastMissed");
    if (firstMissed === 0n || firstMissed > lastMissed) return invalidField("lagged range");
    return { kind: "lagged", event: { cursor: eventCursor(cursor), firstMissed, lastMissed } };
  }
  if (event === "live_lagged") {
    if (!cursor) return invalidJournalField("live_lagged.cursor");
    return {
      kind: event,
      event: { cursor, missed: decimalU64(payload.missed, "live_lagged.missed") },
    };
  }
  if (event === "lifecycle") {
    return {
      kind: "lifecycle",
      event: {
        cursor: eventCursor(cursor),
        position: decimalU64(payload.position, "position"),
        writeLsn: decimalU64(payload.writeLsn, "writeLsn"),
        member: memberField(payload.member),
        attempt: decimalU64(payload.attempt, "attempt"),
        state: decodeLifecycleState(payload.state),
      },
    };
  }
  if (event === "superseded" || event === "restored" || event === "forgotten") {
    if (!cursor) return invalidJournalField(`${event}.cursor`);
    const memoryId = journalMemoryId(payload.memoryId, `${event}.memoryId`);
    if (event === "superseded") {
      const supersededBy = journalMemoryId(payload.supersededBy, "superseded.supersededBy");
      return { kind: event, event: { cursor, memoryId, supersededBy } };
    }
    if (event === "forgotten") {
      const { mode } = payload;
      if (mode !== "soft" && mode !== "hard") return invalidJournalField("forgotten.mode");
      return { kind: event, event: { cursor, memoryId, mode } };
    }
    return { kind: event, event: { cursor, memoryId } };
  }
  const { lsn } = payload;
  if (typeof lsn !== "bigint" || lsn < 0n || lsn > 0xffff_ffff_ffff_ffffn) {
    return invalidField("lsn");
  }
  return { kind: "event", event: payload as unknown as SubscriptionEvent };
}

/** One entity type: its id, its `<namespace>:<Name>` qname, and whether a
 * schema document declared it (`false` when the extractor coined it from a
 * write). */
export interface EntityType {
  /** The type's id: `entityTypeId` on `createEntity`, `typeId` (sent as
   * `type_id`) on `listEntities`. */
  entityTypeId: number;
  typeQname: string;
  declared: boolean;
  createdAtUnixNanos: bigint;
}

/** Paging for the entity types the caller's scope resolves. */
export interface ListEntityTypesQuery {
  /** Page size from 1 to 1000. Defaults to 50. */
  limit?: number;
  /** Opaque lowercase hex continuation from the previous page's `meta.nextCursor`. */
  cursor?: string;
}
export interface ListEntityTypesMeta {
  /** Absent on the last page. */
  nextCursor?: string;
}
/**
 * One cursor page of entity types, ordered by type name. A page can hold
 * fewer than `limit` rows, even none, and still carry `meta.nextCursor`: page
 * until it is absent.
 */
export interface ListEntityTypesResult extends HttpMetadata {
  data: EntityType[];
  meta: ListEntityTypesMeta;
}
