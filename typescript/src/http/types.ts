import type { HttpMetadata } from "./metadata.js";
import type { Receipt } from "../wire/envelope.js";
import type {
  ClaimStateWire,
  EdgeKindWire,
  EmptyReasonWire,
  EncodeTrace as WireEncodeTrace,
  MemoryKindWire,
  MemoryListSort,
  MemoryListTimeAxis,
  RetrieverNameWire,
  ShapeDispositionWire,
  StageKind,
  WaitMode,
  WantWire,
  RecallTrace as WireRecallTrace,
} from "../wire/types.js";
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
 * Counts and the coarser clocks the edge also stores in 64 bits
 * (`memoryCount`, `memoriesForgotten`, `gracePeriodSeconds`, `fromUnixMs` /
 * `toUnixMs`, `createdAtUnixSecs`) stay `number`: 2^53 of anything countable
 * is unreachable and 2^53 milliseconds is the year 287396, so there is nothing
 * to lose and arithmetic on them stays ordinary.
 */

/** A directed memory-graph edge kind. */
export type EdgeKind =
  | "caused"
  | "followed_by"
  | "derived_from"
  | "similar_to"
  | "contradicts"
  | "supports"
  | "references"
  | "part_of";

/**
 * The shape of an answer: what kind of thing the engine found, not how much of
 * it there was.
 *
 * `"unknown"` is what a server one version ahead reports — a shape this build
 * cannot name. The response around it still decodes.
 */
export type AnswerShape =
  | "singular"
  | "set"
  | "contested"
  | "scalar"
  | "empty"
  | "passages"
  | "unknown";

// --- encode ---------------------------------------------------------------
export interface EncodeInput {
  text: string;
  session?: bigint;
  occurredAtUnixNanos?: bigint;
  /** `WaitMode.Ack` (default) returns after the durable ack;
   * `WaitMode.Derived` waits for async derivation and returns its `trace`.
   * Sent as the integer discriminant. */
  wait?: WaitMode;
  /** Store the text even when the same text is already stored in the space.
   * Default false: a repeat returns the stored memory with `wasDeduplicated`. */
  allowDuplicates?: boolean;
}
/** The encode trace returned when `wait` is `WaitMode.Derived`. */
export type EncodeTrace = TraceJson<WireEncodeTrace>;
export interface EncodeResult extends HttpMetadata {
  memoryId: string;
  wasDeduplicated: boolean;
  salience: number;
  kind: number;
  createdAtUnixNanos: bigint;
  autoEdgesAdded: number;
  /** The log position the write committed at. */
  lsn: bigint;
  spaceId: string;
  sessionId: bigint;
  edgesOutCount: number;
  /** Fingerprint of the embedding model that embedded the text. */
  embeddingModelFp: string;
  /** Derivation stages still to run for this memory. */
  pendingStages: StageKind[];
  /** Whether the space had an active schema for extraction at write time. */
  hasActiveSchema: boolean;
  /** Present when `wait` was `WaitMode.Derived`. */
  trace?: EncodeTrace;
}

// --- recall ---------------------------------------------------------------
export interface RecallInput {
  query: string;
  /** `1..=1000` (the server rejects anything outside it). */
  maxResults?: number;
  subject?: string;
  /** How wide to read: `"space"` (the default — the caller's own space) or
   * `"namespace"`, which fans out across every space in the caller's
   * namespace and merges the hits. Case-insensitive; any other value is
   * rejected rather than quietly narrowed to the default. */
  scope?: string;
  /** Return Brain's read-pipeline trace as `RecallResult.trace`.
   *
   * It is large, and it does NOT scale with `maxResults`: the trace reports
   * every candidate each lane considered, so it grows with the size of the
   * space. A three-hit recall over ~700 memories measured 121 KB, nearly all
   * of it per-lane candidate lists. Leave it off in hot paths; switch it on
   * when chasing a bad answer. Free when off — the server only builds the
   * trace when asked. */
  includeTrace?: boolean;
  /** Attach each hit's typed-graph neighbourhood as `MemoryHit.graph`: the
   * entities, statements and relations the extractor tied to that memory.
   * Off by default and free when off. Costs a few point reads per hit and is
   * capped per memory, so unlike `includeTrace` it does not grow with the
   * size of the space. */
  includeGraph?: boolean;
  /** Attach each hit's memory-to-memory links as `MemoryHit.edges`. */
  includeEdges?: boolean;
  /** Return each hit's text (default true); `false` returns ids and scores only. */
  includeText?: boolean;
  /** The answer shape the caller wants, as the integer discriminant. */
  want?: WantWire;
  /** The `(subject, predicate)` cell the question is about. Declaring one is
   * what makes a claim shape (`singular`, `set`, `scalar`, `empty`) reachable. */
  resolvedCell?: RecallCell;
  /** Opaque cursor bytes from a previous answer's `claimsNextCursor`. */
  claimsCursor?: number[];
  /** Floor a claim's confidence must clear, `[0, 1]`. */
  confidenceThreshold?: number;
  /** Only memories written in these sessions. */
  sessionFilter?: bigint[];
  /** Only memories newer than this unix-nanosecond instant. */
  ageBoundUnixNanos?: bigint;
  /** Read the space as it was recorded at this unix-nanosecond instant. */
  asOfRecordTimeUnixNanos?: bigint;
  /** Only memories of these kinds. */
  kindFilter?: MemoryKindWire[];
  /** Floor a memory's salience must clear. */
  salienceFloor?: number;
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
  state: ClaimStateWire;
  tier: number;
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
  kind: EdgeKindWire;
  weight: number;
}
export interface RecallGraph {
  entities: unknown[];
  statements: unknown[];
  relations: unknown[];
}
/** One recalled memory. `RecallResult.memories` keeps Brain's order:
 * `fusedScore` descending leads it, but the reranker, a diversity pass for list
 * questions and off-topic graph-only hits can reorder it, so `fusedScore` is
 * not monotonic down the list. */
export interface MemoryHit {
  memoryId: string;
  text: string;
  /** Cosine similarity between the query and this memory from the semantic
   * lane. `0` for a hit only the lexical or graph lane found. It never decides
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
  salience: number;
  kind: number;
  createdAtUnixNanos: bigint;
  /** What this memory is connected to, when `includeGraph` was set. */
  graph?: RecallGraph;
  spaceId: string;
  sessionId: bigint;
  lastAccessedAtUnixNanos: bigint;
  /** Memory-to-memory links, when `includeEdges` was set; otherwise `null`. */
  edges: RecallEdge[] | null;
  /** The retriever lanes that found this hit. */
  contributingRetrievers: RetrieverNameWire[];
  salienceInitial: number;
  accessCount: number;
  lsn: bigint;
  flags: number;
  consolidatedAtUnixNanos: bigint | null;
  occurredAtUnixNanos: bigint | null;
  edgesOutCount: number;
  edgesInCount: number;
}
// The HTTP decoder keeps safe integer literals as numbers and preserves
// wider integers as bigints. JSON byte arrays decode as ordinary arrays.
type TraceJson<T> = T extends bigint
  ? number | bigint
  : T extends Uint8Array
    ? number[]
    : T extends object
      ? { [K in keyof T]: TraceJson<T[K]> }
      : T;

/** The structured read-pipeline trace returned by RECALL. */
export type RecallTrace = TraceJson<WireRecallTrace>;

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
  memories: MemoryHit[];
  /** Whether the declared shape was honoured, displaced, or never declared. */
  shapeDisposition: ShapeDispositionWire;
  /** Why a declared cell answered `"empty"`. */
  emptyReason?: EmptyReasonWire;
  /** The state that removed the last claim in force, on an empty cell. */
  emptiedByState?: ClaimStateWire;
  /** The cell the answer was read from. */
  cell?: RecallCell;
  /** The claims read from the declared cell. */
  claims: RecallClaim[];
  /** Cursor bytes for the next page of claims; empty on the last page. */
  claimsNextCursor: number[];
  isFinal: boolean;
  cumulativeCount: number;
  estimatedRemaining?: number;
  /** The read-pipeline trace, present when `includeTrace` was requested. */
  trace?: RecallTrace;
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
  /** `auto` (default), `astar`, `mcts` or `attractor_rollout`. */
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
  /** The space's slug, which addresses it as well; `null` where the deployment names spaces by id only. */
  space: string | null;
  /** Brain's storage id for the space. Equal to `spaceId` on a self-host edge; not an address any request accepts. */
  brainSpaceId: string;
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
export interface MemoryListQuery {
  /** Page size, clamped to `1..=100` (default 50). */
  limit?: number;
  /** Opaque keyset cursor from a previous page's `nextCursor`. */
  cursor?: string;
  /** `desc` (default, newest first) or `asc`. */
  dir?: string;
  /** Include tombstoned memories (default false). */
  includeTombstoned?: boolean;
  /** Order by, as the integer discriminant (default `MemoryListSort.Created`). */
  sort?: MemoryListSort;
  /** Comma-separated memory kinds: `episodic`, `semantic`, `consolidated`. */
  kinds?: string;
  /** Which clock `fromUnixNanos`/`toUnixNanos` bound (default created). */
  timeAxis?: MemoryListTimeAxis;
  /** Inclusive lower bound on the time axis; `0` is unbounded. */
  fromUnixNanos?: bigint;
  /** Upper bound on the time axis; `0` is unbounded. */
  toUnixNanos?: bigint;
  salienceMin?: number;
  salienceMax?: number;
  /** Only memories whose text contains this substring. */
  textContains?: string;
}
export interface MemoryListItem {
  memoryId: string;
  text: string;
  kind: number;
  state: number;
  createdAtUnixNanos: bigint;
  occurredAtUnixNanos: bigint;
  lastAccessedAtUnixNanos: bigint;
  salience: number;
  accessCount: number;
  statementCount: number;
  entityCount: number;
  relationCount: number;
  spaceId: string;
  sessionId: bigint;
  sourceRequestId: string;
}
export interface MemoryListPage extends HttpMetadata {
  items: MemoryListItem[];
  cumulativeCount: number;
  isFinal: boolean;
  /** Absent on the last page. */
  nextCursor?: string;
}

/** One extraction stage's record for `GET /v1/memories/{id}/inspect`. */
export interface StageRecord {
  memoryId: string;
  kind: number;
  salience: number;
  createdAtUnixNanos: bigint;
  occurredAtUnixNanos: bigint;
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
}
/** One memory↔memory edge, as returned by `memoryInspect`. */
export interface MemoryEdge {
  /** Snake-case kind name — the same vocabulary `link` accepts. */
  kind: string;
  /** `"outgoing"` when this memory is the edge's source, else `"incoming"`. */
  direction: string;
  /** Decimal string of the memory at the other end. */
  peer: string;
  weight: number;
  createdAtUnixNanos: bigint;
  annotation?: string | null;
}

/**
 * `memoryInspect` result.
 *
 * There is no `found` flag: the edge answers an unknown (or another tenant's)
 * id with `404`, which surfaces here as a thrown `BrainHttpError`.
 */
export interface MemoryInspect extends HttpMetadata {
  memoryId: string;
  text: string;
  artifact: StageArtifact;
  /**
   * Memory↔memory edges anchored at this memory, both directions.
   *
   * The read side of `link`. Distinct from `artifact.graph`, which is the
   * extractor's write-time knowledge graph and never contains an edge
   * asserted through `link`.
   */
  edges: MemoryEdge[];
  /** How many edges are anchored at this memory before the per-direction cap; show this to users instead of `edges.length`. */
  edgeTotalCount?: number | null | undefined;
  /** True when `edges` is only part of the set; code that treats `edges` as complete without reading this is wrong. */
  edgesTruncated: boolean;
}

// --- entities --------------------------------------------------------------

/** `GET /v1/entities` filters. Omit a field to leave that filter off. */
export interface ListEntitiesQuery {
  /**
   * The entity type to list, sent as `type_id`: an `EntityType.entityTypeId`
   * from `listEntityTypes`. Brain refuses a listing without it with a `400`.
   */
  typeId?: number;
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
  entityTypeId: number;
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
  tier: number;
  confidence: number;
  /** The resolved entity, or `null` when nothing matched. */
  entityId: string | null;
  candidateIds: string[];
}

// --- traversal -------------------------------------------------------------
export interface TraverseInput {
  /** `outgoing` (default), `incoming`, or `both`. */
  direction?: string;
  /** Relation types to follow (empty/omitted = every type). */
  relationTypes?: string[];
  /** Max hop depth; omitted → 3, clamped to `1..=5`. */
  maxDepth?: number;
  /** Max nodes to visit; omitted → 100, clamped to `1..=1000`. */
  maxNodes?: number;
  /** Include superseded relations (default false). */
  includeSuperseded?: boolean;
}
export interface TraversalStep {
  relationId: string;
  from: string;
  to: string;
  relationType: string;
  depth: number;
}
export interface TraversalPath {
  steps: TraversalStep[];
}
export interface TraverseResult {
  paths: TraversalPath[];
  totalPaths: number;
  truncated: boolean;
}

// --- relations -------------------------------------------------------------

/** `GET /v1/entities/{id}/relations` filters; the anchor is the path id. */
export interface ListRelationsQuery {
  /** `from`/`outgoing`/`out` (default) or `to`/`incoming`/`in`. There is no
   * `both` (`400`): list each direction and merge. */
  direction?: string;
  /**
   * Relation-type filter; omitted = any type. Named `type` because that is the
   * query parameter the edge reads — its Rust field is `relation_type` with
   * `#[serde(rename = "type")]`, so the manifest's JSON name is what counts.
   */
  type?: string;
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
export interface RelationDetail extends HttpMetadata {
  relationId: string;
  relationType: string;
  fromEntity: string;
  toEntity: string;
  confidence: number;
  validFromUnixNanos: bigint;
  /** `0n` = still valid. */
  validToUnixNanos: bigint;
  isSymmetric: boolean;
  /** The opaque property blob as lowercase hex; absent when empty.
   *
   * A supersede REPLACES the blob, so revising only a relation's validity
   * drops its properties unless the caller read them back first. */
  properties?: string;

  // --- supersession + provenance ---------------------------------------
  //
  // A relation's history was invisible from here: the read returned the head
  // of a chain with nothing to say it WAS a head, what it replaced, or what
  // replaced it. `followSupersession` defaults to true, so a caller asking
  // for one id could silently be handed another, and `supersedeRelation`
  // lets a client build a chain it could not then read.

  /** Position in the supersession chain, 1-based. */
  version: number;
  /** The relation that replaced this one; absent while it is current. */
  supersededBy?: string;
  /** The relation this one replaced; absent if it is the first. */
  supersedes?: string;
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
  /** Display name of `fromEntity`; absent when it could not be resolved.
   *
   * The server resolves these so a caller does not have to; without them every consumer re-queries each id just to print a name. */
  fromName?: string;
  /** Display name of `toEntity`; absent when it could not be resolved. */
  toName?: string;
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
  | { type: "blob"; value: number[] };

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
  predicate: string;
  object: StatementObject;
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
  /** When the content happened (`0n` = unset). */
  eventAtUnixNanos: bigint;
  validFromUnixNanos: bigint;
  /** `0n` = still valid. */
  validToUnixNanos: bigint;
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
  /** Tombstone reason code (`0` = none) — why it was retired, where
   * `tombstoned` only says that it was. */
  tombstoneReason: number;
  /** Display name of `subject`; absent when it could not be resolved.
   *
   * The server resolves these so a caller does not have to; without them every consumer re-queries each id just to print a name. */
  subjectName?: string;
  /** Display name of an entity object (absent for values); absent when it could not be resolved. */
  objectName?: string;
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
}
export interface GraphNode {
  id: string;
  kind: string;
  label: string;
  typeQname: string;
}
export interface GraphEdge {
  fromId: string;
  toId: string;
  kind: string;
  label: string;
}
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
  validatorVersion: number;
}
export interface SchemaError {
  code: string;
  message: string;
  line: number;
  column: number;
  length: number;
  severity: number;
}
export interface SchemaUploadInput {
  schemaDocument: string;
  /** Validate without persisting (default false). */
  dryRun?: boolean;
  /** Accept a backward-incompatible change (default false). */
  allowBreaking?: boolean;
  /** Where this document declares: `"namespace"` (the default — the tenant's
   * base, which every space resolves) or `"space"` (an overlay at the caller's
   * effective space, which only that space resolves). Case-insensitive;
   * anything else the edge refuses rather than narrowing to the base.
   *
   * Omitted reads as the namespace base. It is NOT inferred from the
   * effective space, which almost every request names. */
  scope?: "namespace" | "space";
}
export interface SchemaUploadResult extends HttpMetadata {
  namespace: string;
  schemaVersion: number;
  backwardCompatible: boolean;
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
  space: string;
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
export interface ListSpacesQuery {
  limit?: number;
}
export interface SpaceSummary {
  space: string;
  createdAtUnixNanos: bigint;
  lastActiveUnixNanos: bigint;
  memoryCount: number;
  sessionCount: number;
}
export interface ListSpacesResult extends HttpMetadata {
  spaces: SpaceSummary[];
  /**
   * `false` when the listing covered only the caller's shard. Treat a `false`
   * as partial: concluding a space is gone from an incomplete listing is the
   * failure this field exists to prevent.
   */
  crossShardComplete: boolean;
}
/** A figure the engine reports exactly, or says it cannot report now. */
export type Known<T> =
  | { state: "exact"; value: T }
  | { state: "unknown"; reason: "rebuilding" | "unavailable" };
export interface SpaceCounts {
  memories: number;
  entities: number;
  relations: number;
  sessions: number;
}
/** Bytes stored per store class. */
export interface StoreClassBytes {
  records: number;
  vectors: number;
  lexical: number;
  graph: number;
}
/** `GET /v1/spaces/{space}/state`. */
export interface SpaceState extends HttpMetadata {
  counts: Known<SpaceCounts>;
  storedBytes: Known<StoreClassBytes>;
  /** Advances whenever the space's statistics are recomputed. */
  statsEpoch: number;
}
export interface SpaceErased extends HttpMetadata {
  space: string;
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
  /** Brain's storage id for the space. Equal to `spaceId` on a self-host edge; not an address any request accepts. */
  brainSpaceId: string;
  sessionId: bigint;
  /** Whether THIS call created it; the op is idempotent. */
  created: boolean;
  createdAtUnixNanos: bigint;
  lastActiveUnixNanos: bigint;
  memoryCount: number;
}
export interface ListSessionsQuery {
  limit?: number;
}
export interface SessionSummary {
  sessionId: bigint;
  createdAtUnixNanos: bigint;
  lastActiveUnixNanos: bigint;
  title?: string;
  memoryCount: number;
}
export interface ListSessionsResult extends HttpMetadata {
  /** The id the deployment names the space by; a request may send it back to address the same space. */
  spaceId: string;
  /** Brain's storage id for the space. Equal to `spaceId` on a self-host edge; not an address any request accepts. */
  brainSpaceId: string;
  sessions: SessionSummary[];
}
export interface DeleteSessionQuery {
  /** The irreversible form, which has to be asked for by name. */
  hard?: boolean;
}
export interface SessionErased extends HttpMetadata {
  /** The id the deployment names the space by; a request may send it back to address the same space. */
  spaceId: string;
  /** Brain's storage id for the space. Equal to `spaceId` on a self-host edge; not an address any request accepts. */
  brainSpaceId: string;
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
  /**
   * Keep the old canonical name as an alias. Defaults to `true`: a name an
   * entity was known by is how a later mention still resolves to it.
   */
  moveToAlias?: boolean;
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
  reason?: number;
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
  relationType: string;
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
  /** Why the edge is being retired, from Brain's closed audit set:
   * `1` SourceMemoryForgotten, `2` UserRequest, `3` SchemaInvalidation,
   * `4` ExtractorRetraction. Matches {@link RetireStatementQuery}. */
  reason?: number;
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
  validatorVersion: number;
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
  /** `0` = pattern, `1` = classifier, `2` = llm. */
  kind: number;
  schemaVersion: number;
  createdAtUnixNanos: bigint;
}
export interface ListExtractorsResult extends HttpMetadata {
  items: Extractor[];
  total: number;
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
  targetKind: number;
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
  vector: number[];
  /** 16 bytes as lowercase hex (32 characters). */
  modelFingerprint: string;
  session?: bigint;
  kind?: number;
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
  /** Model override; omitted selects the deployment's model for the provider. */
  model?: string;
  /** Sealed by the edge on arrival; never returned. */
  apiKey: string;
}
/** The credential `PUT /v1/llm-credential` registered. */
export interface PutLlmCredentialResult extends HttpMetadata {
  provider: string;
  model: string;
  /** The endpoint this key is sent to, as registered. */
  baseUrl: string;
  /** Last-four display suffix of the provider key; treat it as sensitive. */
  fingerprint: string;
  /** Registration time, unix seconds. */
  createdAt: number;
}
export interface LlmCredential extends HttpMetadata {
  provider: string;
  model: string;
  /**
   * The endpoint this key is sent to, as registered — the host root, with
   * Brain appending the provider's own request path.
   *
   * Reported because a credential names its host and this surface does not let
   * a caller choose one: registration uses the provider's public endpoint,
   * which is also the one the key was probed against. Reading it back is how a
   * caller confirms which host a write will bill.
   */
  baseUrl: string;
  /**
   * Last-four display suffix of the provider key. This is a small amount of
   * key material, so treat it as sensitive rather than as an opaque identifier.
   */
  fingerprint: string;
  createdAtUnixSecs: number;
}
export interface LlmCredentialDeleted extends HttpMetadata {
  /**
   * `false` when there was nothing to remove — which matters when the call is
   * part of an incident response.
   */
  deleted: boolean;
}
/**
 * What a provider said about a key.
 *
 * Three outcomes, not a boolean: "the provider rejected this key" and "I
 * could not reach the provider" demand opposite responses. On `unreachable`,
 * `valid` is absent — the probe learned nothing about the key, and reporting
 * `false` would read as a rejection.
 */
export interface LlmCredentialCheck extends HttpMetadata {
  /** `valid` | `rejected` | `unreachable`. */
  status: string;
  valid?: boolean;
  reason?: string;
  provider: string;
}

// --- change feed (SSE) -----------------------------------------------------

export interface SubscribeQuery {
  sessions?: bigint[];
  kinds?: string[];
  memories?: string[];
  includeHistory?: boolean;
  /** Resume after this feed position. */
  fromLsn?: bigint;
  maxInflight?: number;
}
export interface SubscriptionEvent {
  eventType: string;
  /** A 128-bit decimal string. */
  memoryId: string;
  sessionId: bigint;
  text: string;
  kind: number;
  salience: number;
  timestampUnixNanos: bigint;
  /** The feed position. Pass the last one back as `fromLsn` to resume. */
  lsn: bigint;
  /**
   * Typed-graph detail, tagged by `type`. Left open: the 13 variants are a
   * closed set on the edge but an open one here, and a client that switches
   * on `type` reads the same either way.
   */
  graph?: { type: string } & Record<string, unknown>;
  edge?: Record<string, unknown>;
  stageKind?: string;
  stageOutcome?: string;
  stage?: { type: string } & Record<string, unknown>;
}
/**
 * The terminal item on a feed. Carries where the feed got to, so the next
 * connection resumes exactly rather than replaying or skipping.
 */
export interface SubscriptionClosed {
  finalLsn: bigint;
  /** `unsubscribed` | `ended` | `error`. */
  reason: string;
}
/** What arrives on the feed: a change, or the terminal close. */
export type FeedItem =
  | { kind: "receipt"; receipt: Receipt; serverRequestId: bigint | undefined }
  | { kind: "event"; event: SubscriptionEvent }
  | { kind: "closed"; closed: SubscriptionClosed };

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

/** `listEntityTypes` result. */
export interface ListEntityTypesResult extends HttpMetadata {
  items: EntityType[];
  total: number;
}
