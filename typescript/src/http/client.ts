import {
  admissionDiagnosticKinds,
  admissionReasons,
  composeReasons,
  isDiagnosticPath,
  isFactFieldPath,
  isRefusalDetailFor,
  readOpenedRole,
  readRefusalDetail,
} from "../assertion-receipt.js";
import { currentContext } from "../otel.js";
import { parseReceipt, parseRequestId } from "./metadata.js";
import {
  assertSafeCount,
  checkRecallSets,
  checkRecallHitClaims,
  checkRecallPaths,
  decodeMemoryInspect,
  decodeRecallResult,
  decodeSpaceState,
  decodeSpaceStatus,
  type FeedItem,
  type HttpReceipt,
} from "./types.js";
/**
 * {@link BrainHttpClient} — the HTTP tier of the Brain SDK.
 *
 * Talks JSON to the Brain HTTP edge (`brain-edge` self-hosted, or the Arc cloud
 * gateway). Same verb surface and field names as the Rust and Python HTTP
 * clients. For the native wire protocol (streaming, transactions, typed-graph
 * management), use {@link BrainClient} instead.
 */
import { BrainHttpError, InsecureTransport } from "./errors.js";
import {
  checkGraphEdgeQualifiers,
  checkRecurrence,
  checkRelationQualifiers,
  encodeSourceContext,
  isU32,
  parseJsonWithBigInts,
  snakeCase,
  stringifyJsonWithBigInts,
  toCamelKeys,
  toSnakeKeys,
} from "./json.js";
import { isLoopback } from "../credential-transport.js";
import { SDK_VERSION } from "../version.js";
import { describeThrown } from "../describe.js";
import { decodeNames, type NameSpec, RESULT_NAMES } from "./names.js";
import { Subscription } from "./sse.js";
import type {
  AssertionInspectView,
  Capabilities,
  CreateEntityInput,
  CreateEntityResult,
  CreateRelationInput,
  CreateRelationResult,
  CreateSessionInput,
  CreateSpaceInput,
  CreateStatementInput,
  CreateStatementResult,
  DeleteSessionQuery,
  DerivationReceiptView,
  InspectPage,
  InspectReceiptView,
  DropSchemaQuery,
  DropSchemaResult,
  EncodeInput,
  EncodeResult,
  EncodeVectorInput,
  EntityDetail,
  ForgetInput,
  ForgetResult,
  GetRelationQuery,
  GetStatementQuery,
  GraphFetchQuery,
  GraphPage,
  HttpWaitSettledOptions,
  LinkInput,
  LinkResult,
  ListEntitiesQuery,
  ListEntitiesResult,
  ListEntityTypesQuery,
  ListEntityTypesResult,
  ListExtractorsQuery,
  ListExtractorsResult,
  ListRelationsQuery,
  ListRelationsResult,
  ListSchemasQuery,
  ListSchemasResult,
  ListSessionsQuery,
  ListSessionsResult,
  ListSpacesQuery,
  ListSpacesResult,
  ListStatementsQuery,
  ListStatementsResult,
  LlmCredential,
  LlmCredentialCheck,
  LlmCredentialDeleted,
  LlmProviderDefaults,
  MaterializeProceduralInput,
  MaterializeProceduralResult,
  MemoryDetail,
  MemoryFeedbackInput,
  MemoryFeedbackResult,
  MemoryHistoryQuery,
  MemoryHistoryResult,
  MemoryInspect,
  MemoryInspectQuery,
  MemoryListPage,
  MemoryListQuery,
  MemoryReextractResult,
  MemoryRelatedQuery,
  MemoryRelatedResult,
  MemoryRestoreResult,
  MemorySimilarQuery,
  MemorySimilarResult,
  MemorySpeakersPage,
  MemorySpeakersQuery,
  MemorySupersedeInput,
  MemorySupersedeResult,
  MergeEntitiesInput,
  MergeEntitiesResult,
  PlanInput,
  PlanResult,
  PutLlmCredentialInput,
  PutLlmCredentialResult,
  QueryExplainResult,
  QueryInput,
  QueryTraceResult,
  ReceiptRows,
  ReasonInput,
  ReasonResult,
  RecallInput,
  RecallResult,
  RelationDetail,
  RelationIdentity,
  RenameEntityInput,
  ResolveEntityInput,
  ResolveEntityResult,
  RetireStatementQuery,
  RetractStatementResult,
  Schema,
  SchemaGetQuery,
  SchemaReplaceInput,
  SchemaReplaceResult,
  SchemaUploadInput,
  SchemaUploadResult,
  SchemaValidateInput,
  SchemaValidateResult,
  SessionDetail,
  SessionErased,
  SessionProvision,
  SpaceErased,
  SpaceProvision,
  SpaceState,
  SpaceStatus,
  StageArtifact,
  StatementDetail,
  StatementHistoryQuery,
  StatementHistoryResult,
  SubscribeQuery,
  SupersedeRelationResult,
  SupersedeStatementResult,
  TombstoneEntityQuery,
  TombstoneRelationQuery,
  TombstoneResult,
  TraversalNode,
  TraverseInput,
  TraverseResult,
  UnlinkInput,
  UnlinkResult,
  UnmergeEntityResult,
  UpdateEntityInput,
  Whoami,
} from "./types.js";

/**
 * HTTP retry policy. These verbs retry only overload and rate-limit refusals: `link`, `createEntity`, `resolveEntity`,
 * `createStatement`, `createRelation`, `supersedeStatement`,
 * `supersedeRelation`, `mergeEntities`, `unmergeEntity`, `uploadSchema`,
 * `replaceSchema`, `dropSchema`, `putLlmCredential`. `subscribe` opens a
 * stream and never enters the retry path at all: only the caller knows where
 * to resume it.
 *
 * Everything else is retried: every read whatever its method (`recall`,
 * `plan`, `reason`, `traverseRelations`, `validateSchema`, `queryExplain`,
 * `queryTrace`, `verifyLlmCredential`, every `GET`),
 * every delete and tombstone (`forget`, `unlink`, `deleteSpace`,
 * `deleteSession`, `deleteLlmCredential`, `tombstoneEntity`,
 * `tombstoneStatement`, `tombstoneRelation`, `retractStatement`),
 * `updateEntity` and `renameEntity`, `createSpace` and `createSession`,
 * `materializeProcedural`, and `encode`, which Brain dedupes on
 * `(space, session, BLAKE3(text))` so a repeat returns the first memory's id
 * with `wasDeduplicated` set. `encodeVector` is retried on the same grounds:
 * it dedupes on the same key by default, so a repeated attempt converges on
 * the first memory unless the caller set `deduplicate` to `false` to ask for
 * two.
 *
 * Idempotent calls also retry transport/timeout errors and other HTTP 503s.
 * HTTP 429 is retryable with a valid integer-seconds `Retry-After` or the
 * `rate_limited` code. These 429s and engine overloads use the server hint
 * as the minimum wait, or exponential backoff when no hint is available.
 * Retries stop when the next wait or attempt would exceed the budget.
 */
export interface HttpRetryPolicy {
  /** Maximum cumulative backoff per logical request (default 10,000ms). */
  maxTotalWaitMs?: number;
  /** Total attempts including the first. `1` disables retry. */
  maxAttempts: number;
  /** First backoff; doubles each subsequent attempt (milliseconds). */
  baseDelayMs: number;
  /** Upper bound on any single backoff (also caps a server `Retry-After`). */
  maxDelayMs: number;
}

/** The default HTTP retry policy: 5 attempts, 100ms base backoff, 2s cap. */
export const DEFAULT_HTTP_RETRY: HttpRetryPolicy = {
  maxAttempts: 5,
  maxTotalWaitMs: 10_000,
  baseDelayMs: 100,
  maxDelayMs: 2000,
};

/** No retry: a single attempt. */
export const NO_HTTP_RETRY: HttpRetryPolicy = {
  maxAttempts: 1,
  baseDelayMs: 0,
  maxDelayMs: 0,
};

/** The `X-Brain-Client` value of a client that names no product of its own. */
const DEFAULT_CLIENT = `brain-sdk-ts/${SDK_VERSION}`;

/** An `X-Brain-Client` value: 1–64 printable ASCII, no surrounding space. */
function isClientHeader(value: string): boolean {
  return /^[!-~](?:[ -~]{0,62}[!-~])?$/.test(value);
}

/** Options for {@link BrainHttpClient}. */
export interface BrainHttpClientOptions {
  /** Key for retries of one logical HTTP write. */
  idempotencyKey?: string;
  /** The API key, sent as `Authorization: Bearer <apiKey>`. */
  apiKey: string;
  /** Base URL of the edge. Defaults to `http://127.0.0.1:8080` (self-host). */
  baseUrl?: string;
  /** Per-request timeout in milliseconds (default 30_000). */
  timeoutMs?: number;
  /** Retry policy for overload and idempotent requests. Defaults to {@link DEFAULT_HTTP_RETRY}. */
  retry?: Partial<HttpRetryPolicy>;
  /** Override the `fetch` implementation (defaults to the global). */
  fetch?: typeof fetch;
  /**
   * The space every request addresses, sent as `X-Brain-Space`: a space UUID
   * or a slug (lowercase `a-z0-9`, `-`, `.`, `_`, 1–63 characters, starting
   * with a letter or digit). A namespace key must name a space on every memory
   * route and may address any space in its namespace; a space key accepts
   * only its own space.
   */
  space?: string;
  /**
   * The `User-Agent` every request carries, naming the calling product (for
   * example `my-agent/1.2.0`). Visible ASCII and spaces only. Runtimes that
   * own the header (browsers) ignore it.
   */
  userAgent?: string;
  /**
   * The client every request names in `X-Brain-Client`, as
   * `<client>/<version>` with an optional ` <host-app>` token. Defaults to
   * `brain-sdk-ts/<SDK_VERSION>`; a product built on this SDK names itself
   * instead (brain-mcp sends `brain-mcp/<version> claude-code`). 1–64
   * printable ASCII characters with no surrounding space. Name software here,
   * never a person.
   */
  client?: string;
  /**
   * The end user every request acts for, sent as `X-Brain-Subject`, so
   * extraction attributes memories to one stable person. Printable ASCII,
   * non-empty, with no surrounding whitespace.
   */
  subject?: string;
}

type Method = "GET" | "POST" | "PUT" | "DELETE";

/** Options for one ordinary (non-streaming) request. */
export interface RequestOptions {
  /**
   * Ends the request: the attempt in flight, any retry, and the wait before
   * one. It composes with the client's `timeoutMs`, which still bounds each
   * attempt. A request ended this way raises {@link BrainHttpError} with
   * `status: 0` and `code: "aborted"`, its `cause` the signal's reason, and is
   * never retried.
   */
  signal?: AbortSignal;
}

/** What one route call sends, besides its method and path. */
interface RequestShape {
  body?: unknown;
  query?: Query | undefined;
  headers?: Record<string, string>;
  redirect?: RequestInit["redirect"];
  level?: RouteLevel;
  /** The result's enumerated fields; see `names.ts`. */
  names?: NameSpec;
}

/** Options for opening a streaming response. */
export interface StreamOptions {
  /** Aborts the open and, once open, the stream's reads. */
  signal?: AbortSignal;
  /** Opaque ID of the last journal event received. Takes precedence over fromCursor. */
  lastEventId?: string;
}

/**
 * A query object — one of the `*Query` interfaces in `types.ts`: camelCase
 * keys, scalar values. Typed as `object` rather than `Record<string, …>`
 * because an interface has no implicit index signature and so is not
 * assignable to one; the values here are only ever stringified.
 */
type Query = object;

import { overloadDelayMs } from "../retry-delay.js";

/**
 * Parse a `Retry-After` header into milliseconds: delta-seconds, or an
 * HTTP-date measured from now (RFC 9110 §10.2.3). A date in the past is `0`;
 * anything else unreadable is `undefined`.
 */
export function parseRetryAfter(header: string | null, nowMs = Date.now()): number | undefined {
  if (header === null) return undefined;
  const value = header.trim();
  if (/^\d+$/.test(value)) {
    const secs = Number.parseInt(value, 10);
    return Number.isSafeInteger(secs) ? secs * 1000 : undefined;
  }
  // An HTTP-date always names a weekday and a GMT zone; requiring both keeps
  // `Date.parse` from accepting a bare number or a local-time string.
  if (!/^[A-Za-z]{3},.*GMT$/.test(value)) return undefined;
  const at = Date.parse(value);
  return Number.isNaN(at) ? undefined : Math.max(0, at - nowMs);
}

/**
 * Render a query object as a URL query string, snake_casing its names.
 *
 * The body seam above cannot do this: a query string is not JSON and never
 * passes through `JSON.stringify`. The edge deserializes query parameters with
 * serde under the same snake_case names as its bodies.
 *
 * `undefined` is dropped rather than sent as the string `"undefined"`, so an
 * omitted option means "let the edge default it".
 */
function encodeQuery(query: Query | undefined): string {
  if (query === undefined) return "";
  const parts: string[] = [];
  for (const [k, v] of Object.entries(query as Record<string, unknown>)) {
    if (v === undefined) continue;
    // Every query field on every route is a string, number, bigint or boolean.
    // `Query` cannot say so in the type — a TypeScript `interface` is not
    // assignable to an index-signature type, and all of these are interfaces —
    // so the guarantee is enforced here instead. Without it a nested object
    // would stringify to the literal `[object Object]` and the request would go
    // out silently wrong; the edge would answer 400 or, worse, apply a default.
    if (
      typeof v !== "string" &&
      typeof v !== "number" &&
      typeof v !== "bigint" &&
      typeof v !== "boolean"
    ) {
      throw new TypeError(
        `query parameter \`${k}\` must be a string, number, bigint or boolean, got ${
          v === null ? "null" : typeof v
        }`,
      );
    }
    parts.push(`${encodeURIComponent(snakeCase(k))}=${encodeURIComponent(String(v))}`);
  }
  return parts.length === 0 ? "" : `?${parts.join("&")}`;
}

/**
 * Whether `value` holds a character no HTTP field value may carry.
 *
 * A charCode scan rather than a regex: a regex literal needs the control
 * characters spelled into it, which `noControlCharactersInRegex` distrusts for
 * good reason, and this reads the same as the Rust (`is_ascii_control`) and
 * Python (`ord(ch)`) forms of the identical rule. HTAB passes, because RFC
 * 7230 permits it and all three transports send it.
 */
function hasControlCharacter(value: string): boolean {
  for (let i = 0; i < value.length; i += 1) {
    const code = value.charCodeAt(i);
    if ((code < 0x20 && code !== 0x09) || code === 0x7f) return true;
  }
  return false;
}

/** The most characters a space slug may hold. */
const SPACE_SLUG_MAX_LEN = 63;

const SPACE_SLUG = /^[a-z0-9][a-z0-9._-]*$/;
const SPACE_UUID = /^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$/;

/** `space` as an `X-Brain-Space` value: a space UUID or a slug. */
function spaceHeader(space: string): string {
  const valid =
    typeof space === "string" &&
    (SPACE_UUID.test(space) || (space.length <= SPACE_SLUG_MAX_LEN && SPACE_SLUG.test(space)));
  if (!valid) {
    throw new BrainHttpError(
      0,
      "config",
      "space must be a space UUID or a slug: lowercase a-z, 0-9, '-', '.', '_', " +
        "1-63 characters, starting with a letter or digit",
    );
  }
  return space;
}

/** `subject` as an `X-Brain-Subject` value: printable ASCII, non-empty, unpadded. */
function subjectHeader(subject: string): string {
  let printable = typeof subject === "string";
  for (let i = 0; printable && i < subject.length; i += 1) {
    const code = subject.charCodeAt(i);
    printable = code >= 0x20 && code < 0x7f;
  }
  if (!printable || subject.length === 0 || subject.trim() !== subject) {
    throw new BrainHttpError(
      0,
      "config",
      "subject must be non-empty printable ASCII with no surrounding whitespace",
    );
  }
  return subject;
}

/**
 * What a route addresses, which decides the scope headers it carries: a
 * space-level route carries `X-Brain-Space` when the client names a space; a
 * namespace-level route (the provider credential) never does, and the gateway
 * refuses it there with `400 scope.space_not_applicable`.
 */
type RouteLevel = "space" | "namespace";

/** Interpolate a path id, escaped — an id is caller data, not a path fragment. */
function pathId(id: string): string {
  return encodeURIComponent(id);
}

function assertMemoryEnvelope(
  payload: unknown,
  operation: string,
): asserts payload is { data: unknown[]; meta: Record<string, unknown> } {
  if (
    typeof payload !== "object" ||
    payload === null ||
    !("data" in payload) ||
    !Array.isArray(payload.data)
  ) {
    throw new BrainHttpError(0, "transport", `decode ${operation}: invalid data`);
  }
  const meta = "meta" in payload ? payload.meta : undefined;
  if (typeof meta !== "object" || meta === null || Array.isArray(meta)) {
    throw new BrainHttpError(0, "transport", `decode ${operation}: invalid meta`);
  }
}

/** The `meta` of a cursor-paged `{data, meta}` list, its `nextCursor` checked. */
function decodeListPageMeta(payload: unknown, operation: string): Record<string, unknown> {
  assertMemoryEnvelope(payload, operation);
  const { meta } = payload;
  if (meta.nextCursor !== undefined && typeof meta.nextCursor !== "string") {
    throw new BrainHttpError(0, "transport", `decode ${operation}: invalid meta.nextCursor`);
  }
  return meta;
}

function decodeMemoryEnvelopeMeta(payload: unknown, operation: string): object {
  assertMemoryEnvelope(payload, operation);
  return payload.meta;
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function isMemoryTimestamp(value: unknown): boolean {
  return typeof value === "bigint"
    ? value >= 0n
    : typeof value === "number" && Number.isSafeInteger(value) && value >= 0;
}

function isDecimalMemoryId(value: unknown): boolean {
  return typeof value === "string" && /^[0-9]+$/.test(value);
}

function decodeMemoryNames(payload: object, operation: string, names: NameSpec): void {
  try {
    decodeNames(payload, names);
  } catch (cause) {
    if (!(cause instanceof TypeError)) throw cause;
    // biome-ignore lint/style/useErrorCause: BrainHttpError takes cause in the fourth argument.
    throw new BrainHttpError(0, "transport", `decode ${operation}: ${cause.message}`, { cause });
  }
}

function decodeMemoryListPage(payload: unknown): MemoryListPage {
  const meta = decodeMemoryEnvelopeMeta(payload, "memories list");
  const total = "total" in meta ? meta.total : undefined;
  if (typeof total !== "object" || total === null || !("exactness" in total)) {
    throw new BrainHttpError(0, "transport", "decode memories list: invalid meta.total");
  }
  const value = "value" in total ? total.value : undefined;
  switch (total.exactness) {
    case "unknown":
      if ("value" in total) {
        throw new BrainHttpError(0, "transport", "decode memories list: invalid meta.total.value");
      }
      break;
    case "exact":
    case "estimate":
      assertSafeCount(value, "meta.total.value");
      break;
    default:
      throw new BrainHttpError(0, "transport", "decode memories list: invalid meta.total");
  }
  return payload as MemoryListPage;
}

export class BrainHttpClient {
  private readonly base: string;
  private readonly canSendProviderKeys: boolean;
  private readonly apiKey: string;
  private readonly timeoutMs: number;
  private readonly retry: HttpRetryPolicy;
  private readonly fetchImpl: typeof fetch;
  private readonly options: BrainHttpClientOptions;
  private readonly scopeHeaders: Record<RouteLevel, Record<string, string>>;

  constructor(opts: BrainHttpClientOptions) {
    // `opts` is non-optional in the type, but this package ships to JavaScript
    // callers too, so the guard covers a missing argument as well as a missing
    // key. `?.` keeps both cases in one expression.
    if (!opts?.apiKey) {
      throw new BrainHttpError(0, "config", "apiKey is required");
    }
    // A credential read from an env file with a trailing newline is the
    // ordinary way a control character gets into a bearer token. `fetch`
    // already refuses to build such a request, but only at request time and
    // with a message that names a header rather than the key; Python's urllib
    // sent a NUL through to the Authorization header entirely. Checking here
    // puts all three SDKs on one rule, at construction.
    //
    // HTAB is deliberately allowed: RFC 7230 permits it in a field value and
    // the transports send it. The check stops below 0x80 so a key carrying a
    // non-ASCII letter still works.
    if (hasControlCharacter(opts.apiKey)) {
      // The message names no part of the key, because it is a credential.
      throw new BrainHttpError(0, "config", "apiKey must not contain control characters");
    }
    if (opts.userAgent !== undefined && !/^[ -~]{1,256}$/.test(opts.userAgent)) {
      throw new BrainHttpError(0, "config", "userAgent must be 1–256 printable ASCII characters");
    }
    if (opts.client !== undefined && !isClientHeader(opts.client)) {
      throw new BrainHttpError(
        0,
        "config",
        "client must be 1–64 printable ASCII characters with no surrounding space",
      );
    }
    if (opts.idempotencyKey !== undefined && !/^[!-~]{1,255}$/.test(opts.idempotencyKey)) {
      throw new BrainHttpError(
        0,
        "config",
        "idempotency key must be 1–255 visible ASCII characters",
      );
    }
    this.base = (opts.baseUrl ?? "http://127.0.0.1:8080").replace(/\/+$/, "");
    this.canSendProviderKeys = hasSecureHttpTransport(this.base);
    this.apiKey = opts.apiKey;
    this.timeoutMs = opts.timeoutMs ?? 30_000;
    this.retry = { ...DEFAULT_HTTP_RETRY, ...(opts.retry ?? {}) };
    const f = opts.fetch ?? globalThis.fetch;
    if (!f) {
      throw new BrainHttpError(0, "config", "no fetch available; pass opts.fetch");
    }
    this.fetchImpl = f;
    const namespaceScope: Record<string, string> = {
      "x-brain-client": opts.client ?? DEFAULT_CLIENT,
    };
    if (opts.userAgent !== undefined) namespaceScope["user-agent"] = opts.userAgent;
    if (opts.subject !== undefined) namespaceScope["x-brain-subject"] = subjectHeader(opts.subject);
    const spaceScope = { ...namespaceScope };
    if (opts.space !== undefined) spaceScope["x-brain-space"] = spaceHeader(opts.space);
    this.scopeHeaders = { space: spaceScope, namespace: namespaceScope };
    this.options = { ...opts };
  }

  /**
   * A client that names `space` in `X-Brain-Space` on every request, with
   * this client's other options. Use it per request to address one space for
   * that request only; this client is unchanged.
   *
   * @throws {BrainHttpError} `status: 0`, `code: "config"` for a value that is
   * neither a space UUID nor a slug.
   */
  withSpace(space: string): BrainHttpClient {
    return new BrainHttpClient({ ...this.options, space });
  }

  /**
   * A client that names `subject` in `X-Brain-Subject` on every request, with
   * this client's other options; this client is unchanged.
   *
   * @throws {BrainHttpError} `status: 0`, `code: "config"` for an empty value,
   * one with surrounding whitespace, or one outside printable ASCII.
   */
  withSubject(subject: string): BrainHttpClient {
    return new BrainHttpClient({ ...this.options, subject });
  }

  /** Return a client scoped to retries of one logical write. */
  withIdempotencyKey(idempotencyKey: string): BrainHttpClient {
    return new BrainHttpClient({ ...this.options, idempotencyKey });
  }

  /**
   * Store a memory. Retried: Brain dedupes on
   * `(space, session, BLAKE3(text))`, so a repeat after an ambiguous failure
   * (the write landed, the response was lost) returns the first attempt's
   * `memoryId` with `wasDeduplicated` set rather than storing the text twice.
   * The same idempotency key is sent on every attempt.
   *
   * An acknowledged write is durable and readable by text at once. Its meaning
   * (vector similarity), similarity and temporal links, and extracted facts
   * follow: `pendingStages` lists that work and `processingLag` counts the
   * space's memories still queued for it. To read the write fully settled,
   * send `wait: "derived"`, call {@link waitSettled} with the returned `lsn`
   * (SPACE_STATUS `settledThroughLsn` reaches it), or follow its lifecycle
   * events on the subscription feed.
   *
   * A space whose processing lag stays above its budget answers 503
   * `overloaded` with `Retry-After`; the client retries no sooner than that
   * hint, within its retry budget.
   */
  async encode(input: EncodeInput, options?: RequestOptions): Promise<EncodeResult> {
    const body = { ...input, sourceContext: encodeSourceContext(input.sourceContext) };
    const result = await this.requestWithRetry<EncodeResult>(
      "POST",
      "/v1/memories",
      { body, names: RESULT_NAMES.encode },
      options,
    );
    checkEncodeTrace(result);
    return result;
  }

  /** Recall memories for a cue. Idempotent and retried: `recall`, `plan`,
   * `reason`, `traverseRelations`, `queryExplain`, `queryTrace` and
   * `validateSchema` are POSTs only because their filters need a body. None of
   * them changes anything, so a transient 503/429 is absorbed rather than
   * raised at the caller. */
  async recall(input: RecallInput, options?: RequestOptions): Promise<RecallResult> {
    const result = decodeRecallResult(
      await this.requestWithRetry<RecallResult>(
        "POST",
        "/v1/recall",
        { body: input, names: RESULT_NAMES.recall },
        options,
      ),
    );
    for (const hit of result.memories) {
      checkIngestionClock(hit);
      if (!Array.isArray(hit.exchange)) {
        throw new SyntaxError("expected exchange to be an array in a recall hit");
      }
      checkRecallHitClaims(hit.claims);
      hit.exchange.forEach(checkIngestionClock);
      hit.graph?.relations.forEach(checkRelationQualifiers);
    }
    checkRecallSets(result.sets);
    checkRecallPaths(result.paths);
    return result;
  }

  /** Forget a memory.
   *
   * Retried like the reads: this DELETE's result type MODELS the repeat —
   * `wasAlreadyForgotten` is the documented answer the second time — so
   * repeating reaches the same end state, and a transient 503/429 on a
   * cleanup path should be absorbed rather than raised at the caller. */
  forget(input: ForgetInput, options?: RequestOptions): Promise<ForgetResult> {
    return this.requestWithRetry("DELETE", "/v1/memories", { body: input }, options);
  }

  /** Create/overwrite a directed edge between two memories. */
  link(input: LinkInput, options?: RequestOptions): Promise<LinkResult> {
    return this.requestOverloadOnly("POST", "/v1/links", { body: input }, options);
  }

  /** Remove a directed edge (idempotent).
   *
   * Retried for the same reason as `forget`: `removed: false` is the
   * documented answer when the edge was not there. */
  unlink(input: UnlinkInput, options?: RequestOptions): Promise<UnlinkResult> {
    return this.requestWithRetry("DELETE", "/v1/links", { body: input }, options);
  }

  /** Plan a path from a start state to a goal state. */
  plan(input: PlanInput, options?: RequestOptions): Promise<PlanResult> {
    return this.requestWithRetry("POST", "/v1/plan", { body: input }, options);
  }

  /** Infer over the graph from an observation. */
  reason(input: ReasonInput, options?: RequestOptions): Promise<ReasonResult> {
    return this.requestWithRetry("POST", "/v1/reason", { body: input }, options);
  }

  /** The identity Brain resolves from the credential. Idempotent GET — retried. */
  whoami(options?: RequestOptions): Promise<Whoami> {
    return this.requestWithRetry<Whoami>("GET", "/v1/whoami", {}, options);
  }

  /** What the connected shard supports. Idempotent GET — retried. */
  capabilities(options?: RequestOptions): Promise<Capabilities> {
    return this.requestWithRetry("GET", "/v1/capabilities", {}, options);
  }

  /** A page of memories, newest first. Idempotent GET — retried. */
  async memoryList(query?: MemoryListQuery, options?: RequestOptions): Promise<MemoryListPage> {
    const params = query && {
      ...query,
      kinds: query.kinds?.length ? query.kinds.join(",") : undefined,
      ids: query.ids?.length ? query.ids.join(",") : undefined,
    };
    const payload = await this.requestWithRetry<unknown>(
      "GET",
      "/v1/memories",
      { query: params, names: RESULT_NAMES.memoryList },
      options,
    );
    const page = decodeMemoryListPage(payload);
    page.data.forEach(checkIngestionClock);
    return page;
  }

  /** Read canonical detail for one memory in the selected space. */
  async memoryGet(memoryId: string, options?: RequestOptions): Promise<MemoryDetail> {
    const detail = await this.requestWithRetry<MemoryDetail>(
      "GET",
      `/v1/memories/${pathId(memoryId)}`,
      { names: { kind: RESULT_NAMES.memoryList.data.kind } },
      options,
    );
    checkIngestionClock(detail);
    return detail;
  }

  async memoryReextract(
    memoryId: string,
    options?: RequestOptions,
  ): Promise<MemoryReextractResult> {
    const payload = await this.requestWithRetry<unknown>(
      "POST",
      `/v1/memories/${pathId(memoryId)}/reextract`,
      {},
      options,
    );
    if (
      !isRecord(payload) ||
      !isDecimalMemoryId(payload.memoryId) ||
      typeof payload.outcome !== "string" ||
      !isDecimalMemoryId(payload.writeLsn)
    ) {
      throw new BrainHttpError(0, "transport", "decode memories reextract: invalid result");
    }
    decodeMemoryNames(payload, "memories reextract", RESULT_NAMES.memoryReextract);
    return payload as unknown as MemoryReextractResult;
  }

  async memoryRestore(memoryId: string, options?: RequestOptions): Promise<MemoryRestoreResult> {
    const payload = await this.requestWithRetry<unknown>(
      "POST",
      `/v1/memories/${pathId(memoryId)}/restore`,
      {},
      options,
    );
    if (
      !isRecord(payload) ||
      !isDecimalMemoryId(payload.memoryId) ||
      typeof payload.outcome !== "string"
    ) {
      throw new BrainHttpError(0, "transport", "decode memories restore: invalid result");
    }
    decodeMemoryNames(payload, "memories restore", RESULT_NAMES.memoryRestore);
    return payload as unknown as MemoryRestoreResult;
  }

  /**
   * Record the caller's verdicts on memories a recall returned. Retried: every
   * attempt carries one idempotency key, so a repeat counts once.
   */
  async memoryFeedback(
    input: MemoryFeedbackInput,
    options?: RequestOptions,
  ): Promise<MemoryFeedbackResult> {
    const payload = await this.requestWithRetry<unknown>(
      "POST",
      "/v1/memories/feedback",
      { body: input },
      options,
    );
    if (
      !isRecord(payload) ||
      !isU32(payload.recorded) ||
      !Array.isArray(payload.unknown) ||
      !payload.unknown.every(isDecimalMemoryId) ||
      !Array.isArray(payload.wrongClaims) ||
      !payload.wrongClaims.every((claim) => typeof claim === "string") ||
      typeof payload.recordedAtUnixNanos !== "bigint" ||
      payload.recordedAtUnixNanos < 0n
    ) {
      throw new BrainHttpError(0, "transport", "decode memories feedback: invalid result");
    }
    return payload as unknown as MemoryFeedbackResult;
  }

  /**
   * Read a page of the speakers the selected space's current memories name.
   * Continue with the cursor from the page metadata. Idempotent GET — retried.
   */
  async listMemorySpeakers(
    query?: MemorySpeakersQuery,
    options?: RequestOptions,
  ): Promise<MemorySpeakersPage> {
    const operation = "memories speakers";
    const payload = await this.requestWithRetry<unknown>(
      "GET",
      "/v1/memories/speakers",
      { query },
      options,
    );
    assertMemoryEnvelope(payload, operation);
    const { data, meta } = payload;
    if (meta.nextCursor !== undefined && typeof meta.nextCursor !== "string") {
      throw new BrainHttpError(0, "transport", `decode ${operation}: invalid meta.nextCursor`);
    }
    if (!data.every((speaker) => isRecord(speaker) && typeof speaker.name === "string")) {
      throw new BrainHttpError(0, "transport", `decode ${operation}: invalid speaker`);
    }
    return payload as unknown as MemorySpeakersPage;
  }

  async memorySupersede(
    memoryId: string,
    input: MemorySupersedeInput,
    options?: RequestOptions,
  ): Promise<MemorySupersedeResult> {
    let payload: unknown;
    try {
      payload = await this.requestWithRetry<unknown>(
        "POST",
        `/v1/memories/${pathId(memoryId)}/supersede`,
        {
          body: { ...input, sourceContext: encodeSourceContext(input.sourceContext) },
          names: RESULT_NAMES.memorySupersede,
        },
        options,
      );
    } catch (cause) {
      if (!(cause instanceof SyntaxError)) throw cause;
      // biome-ignore lint/style/useErrorCause: BrainHttpError takes cause in the fourth argument.
      throw new BrainHttpError(0, "transport", `decode memories supersede: ${cause.message}`, {
        cause,
      });
    }
    if (
      !isRecord(payload) ||
      !isDecimalMemoryId(payload.memoryId) ||
      !isDecimalMemoryId(payload.supersededId) ||
      typeof payload.lsn !== "bigint" ||
      !Array.isArray(payload.pendingStages) ||
      !payload.pendingStages.every((stage) => typeof stage === "string")
    ) {
      throw new BrainHttpError(0, "transport", "decode memories supersede: invalid result");
    }
    return { ...payload, lsn: payload.lsn.toString() } as unknown as MemorySupersedeResult;
  }

  /**
   * Read the available anatomy of one memory. A traced read adds its source
   * context and paged assertion rows and stage receipts. Retried.
   */
  async memoryInspect(
    memoryId: string,
    query?: MemoryInspectQuery,
    options?: RequestOptions,
  ): Promise<MemoryInspect> {
    const sectionLimit = query?.sectionLimit;
    if (
      sectionLimit !== undefined &&
      (!Number.isInteger(sectionLimit) || sectionLimit < 1 || sectionLimit > 200)
    ) {
      throw new BrainHttpError(0, "config", "section_limit must be an integer from 1 to 200");
    }
    const { cursors, ...rest } = query ?? {};
    const payload = await this.requestWithRetry<unknown>(
      "GET",
      `/v1/memories/${pathId(memoryId)}/inspect`,
      { query: query && { ...cursors, ...rest } },
      options,
    );
    const result = decodeMemoryInspect(payload);
    if (result.assertionInspect != null) checkAssertionInspect(result.assertionInspect);
    return result;
  }

  /** Read a memory's history in the selected space. */
  async memoryHistory(
    memoryId: string,
    query?: MemoryHistoryQuery,
    options?: RequestOptions,
  ): Promise<MemoryHistoryResult> {
    const operation = "memories history";
    const payload = await this.requestWithRetry<unknown>(
      "GET",
      `/v1/memories/${pathId(memoryId)}/history`,
      { query },
      options,
    );
    assertMemoryEnvelope(payload, operation);
    const { data, meta } = payload;
    if (meta.nextCursor !== undefined && typeof meta.nextCursor !== "string") {
      throw new BrainHttpError(0, "transport", "decode memories history: invalid meta.nextCursor");
    }
    if (meta.truncatedBefore !== undefined && !isMemoryTimestamp(meta.truncatedBefore)) {
      throw new BrainHttpError(
        0,
        "transport",
        "decode memories history: invalid meta.truncatedBefore",
      );
    }
    for (const entry of data) {
      if (!isRecord(entry) || !isMemoryTimestamp(entry.at) || typeof entry.change !== "string") {
        throw new BrainHttpError(0, "transport", "decode memories history: invalid entry");
      }
      if (entry.byMemory !== undefined && !isDecimalMemoryId(entry.byMemory)) {
        throw new BrainHttpError(0, "transport", "decode memories history: invalid byMemory");
      }
      if (
        (entry.objectId !== undefined && typeof entry.objectId !== "string") ||
        (entry.actor !== undefined && typeof entry.actor !== "string")
      ) {
        throw new BrainHttpError(0, "transport", "decode memories history: invalid entry");
      }
    }
    decodeMemoryNames(payload, operation, RESULT_NAMES.memoryHistory);
    return payload as unknown as MemoryHistoryResult;
  }

  /** Read groups of memories related to a memory in the selected space. */
  async memoryRelated(
    memoryId: string,
    query?: MemoryRelatedQuery,
    options?: RequestOptions,
  ): Promise<MemoryRelatedResult> {
    const operation = "memories related";
    const payload = await this.requestWithRetry<unknown>(
      "GET",
      `/v1/memories/${pathId(memoryId)}/related`,
      { query },
      options,
    );
    assertMemoryEnvelope(payload, operation);
    for (const group of payload.data) {
      if (
        !isRecord(group) ||
        typeof group.group !== "string" ||
        typeof group.count !== "number" ||
        !Number.isSafeInteger(group.count) ||
        group.count < 0 ||
        typeof group.countExact !== "boolean" ||
        !Array.isArray(group.items) ||
        (group.nextCursor !== undefined && typeof group.nextCursor !== "string")
      ) {
        throw new BrainHttpError(0, "transport", "decode memories related: invalid group");
      }
      for (const item of group.items) {
        if (!isRecord(item) || !isDecimalMemoryId(item.memoryId)) {
          throw new BrainHttpError(0, "transport", "decode memories related: invalid memoryId");
        }
        if (!Array.isArray(item.via) || !item.via.every((id) => typeof id === "string")) {
          throw new BrainHttpError(0, "transport", "decode memories related: invalid via");
        }
      }
    }
    decodeMemoryNames(payload, operation, RESULT_NAMES.memoryRelated);
    return payload as unknown as MemoryRelatedResult;
  }

  /** Find memories similar to a stored memory in the selected space. */
  async memorySimilar(
    memoryId: string,
    query?: MemorySimilarQuery,
    options?: RequestOptions,
  ): Promise<MemorySimilarResult> {
    const payload = await this.requestWithRetry<unknown>(
      "GET",
      `/v1/memories/${pathId(memoryId)}/similar`,
      { query, names: { data: { kind: RESULT_NAMES.memoryList.data.kind } } },
      options,
    );
    const meta = decodeMemoryEnvelopeMeta(payload, "memories similar");
    if (!("incomplete" in meta) || typeof meta.incomplete !== "boolean") {
      throw new BrainHttpError(0, "transport", "decode memories similar: invalid meta.incomplete");
    }
    return payload as MemorySimilarResult;
  }

  /**
   * A page of entities matching the filters. Idempotent GET — retried.
   *
   * `typeId` is sent as the `type_id` query parameter; omitted, every type of
   * the space is listed.
   */
  listEntities(query?: ListEntitiesQuery, options?: RequestOptions): Promise<ListEntitiesResult> {
    return this.requestWithRetry("GET", "/v1/entities", { query }, options);
  }

  /** One entity by id. Idempotent GET — retried. */
  getEntity(entityId: string, options?: RequestOptions): Promise<EntityDetail> {
    return this.requestWithRetry("GET", `/v1/entities/${pathId(entityId)}`, {}, options);
  }

  /**
   * Mint an entity. Retries only overload and rate-limit refusals. Needs no `subject`: without
   * one the entity is owned by the tenant and starts with `mentionCount` 0.
   */
  createEntity(input: CreateEntityInput, options?: RequestOptions): Promise<CreateEntityResult> {
    return this.requestOverloadOnly("POST", "/v1/entities", { body: input }, options);
  }

  /**
   * Resolve a name to an entity, optionally creating it on a miss.
   */
  resolveEntity(input: ResolveEntityInput, options?: RequestOptions): Promise<ResolveEntityResult> {
    return this.requestOverloadOnly(
      "POST",
      "/v1/entities/resolve",
      { body: input, names: RESULT_NAMES.resolveEntity },
      options,
    );
  }

  /** Walk the relation graph out from one entity. A read that takes a body —
   * idempotent, and retried. */
  async traverseRelations(
    entityId: string,
    input: TraverseInput = {},
    options?: RequestOptions,
  ): Promise<TraverseResult> {
    const result = await this.requestWithRetry<TraverseResult>(
      "POST",
      `/v1/entities/${pathId(entityId)}/traverse`,
      { body: input, names: RESULT_NAMES.traverse },
      options,
    );
    for (const path of result.paths) path.steps.forEach(checkProjectedRelation);
    result.nodes.forEach(checkTraversalNode);
    return result;
  }

  /** Relations anchored on one entity. Idempotent GET — retried. */
  async listRelations(
    entityId: string,
    query?: ListRelationsQuery,
    options?: RequestOptions,
  ): Promise<ListRelationsResult> {
    const result = await this.requestWithRetry<ListRelationsResult>(
      "GET",
      `/v1/entities/${pathId(entityId)}/relations`,
      { query },
      options,
    );
    result.relations.forEach(checkRelationDetail);
    return result;
  }

  /** One relation by id. Idempotent GET — retried. */
  async getRelation(
    relationId: string,
    query?: GetRelationQuery,
    options?: RequestOptions,
  ): Promise<RelationDetail> {
    const result = await this.requestWithRetry<RelationDetail>(
      "GET",
      `/v1/relations/${pathId(relationId)}`,
      { query },
      options,
    );
    checkRelationDetail(result);
    return result;
  }

  /** A page of statements matching the filters. Idempotent GET — retried. */
  listStatements(
    query?: ListStatementsQuery,
    options?: RequestOptions,
  ): Promise<ListStatementsResult> {
    return this.requestWithRetry(
      "GET",
      "/v1/statements",
      { query, names: RESULT_NAMES.statements },
      options,
    );
  }

  /** One statement by id. Idempotent GET — retried. */
  getStatement(
    statementId: string,
    query?: GetStatementQuery,
    options?: RequestOptions,
  ): Promise<StatementDetail> {
    return this.requestWithRetry(
      "GET",
      `/v1/statements/${pathId(statementId)}`,
      { query, names: RESULT_NAMES.statement },
      options,
    );
  }

  /** A page of the typed graph (nodes + edges). Idempotent GET — retried. */
  async graphFetch(query?: GraphFetchQuery, options?: RequestOptions): Promise<GraphPage> {
    const result = await this.requestWithRetry<GraphPage>(
      "GET",
      "/v1/graph",
      { query, names: RESULT_NAMES.graph },
      options,
    );
    for (const edge of result.edges) {
      checkGraphEdgeQualifiers(edge);
      const statement = edge.kind === "fact" || edge.kind === "has_statement";
      if (statement !== (edge.statement !== undefined)) {
        throw new SyntaxError("invalid HTTP graph edge statement");
      }
      if (edge.kind === "relation") checkProjectedRelation(edge);
      else if (typeof edge.label !== "string" || edge.recurrence !== undefined) {
        throw new SyntaxError("invalid HTTP graph edge label or recurrence");
      }
    }
    return result;
  }

  /** The active schema document. Idempotent GET — retried. */
  getSchema(query?: SchemaGetQuery, options?: RequestOptions): Promise<Schema> {
    return this.requestWithRetry("GET", "/v1/schema", { query }, options);
  }

  /** Upload a schema version. Retries only overload and rate-limit refusals. */
  uploadSchema(input: SchemaUploadInput, options?: RequestOptions): Promise<SchemaUploadResult> {
    return this.requestOverloadOnly(
      "POST",
      "/v1/schema",
      { body: input, names: RESULT_NAMES.schemaErrors },
      options,
    );
  }

  /**
   * Validate a schema document without storing it. A dry run that writes
   * nothing, so it is idempotent despite being a POST — retried.
   */
  validateSchema(
    input: SchemaValidateInput,
    options?: RequestOptions,
  ): Promise<SchemaValidateResult> {
    return this.requestWithRetry(
      "POST",
      "/v1/schema/validate",
      { body: input, names: RESULT_NAMES.schemaErrors },
      options,
    );
  }

  /**
   * Replace the schema wholesale.
   *
   * Destructive: with `forceDropExisting` it drops the types the new document
   * omits, along with their data. Retries only overload and rate-limit refusals.
   */
  replaceSchema(input: SchemaReplaceInput, options?: RequestOptions): Promise<SchemaReplaceResult> {
    return this.requestOverloadOnly(
      "PUT",
      "/v1/schema",
      { body: input, names: RESULT_NAMES.schemaErrors },
      options,
    );
  }

  /** Whether to retry after `attempt` (1-based) produced `err`. */
  private shouldRetry(attempt: number, err: BrainHttpError): boolean {
    return (
      attempt < this.retry.maxAttempts &&
      (isRetryable(err.status, err.retryAfterMs) ||
        (err.status === 429 && err.code === "rate_limited"))
    );
  }

  // --- space lifecycle -----------------------------------------------------
  //
  // All three act on the request's space: the one `X-Brain-Space` names (the
  // `space` option or `withSpace`), or a space key's own space when it names
  // none.

  /**
   * Provision the caller's space. Idempotent — read `created` to tell whether
   * this call made it.
   */
  createSpace(input?: CreateSpaceInput, options?: RequestOptions): Promise<SpaceProvision> {
    return this.requestWithRetry("POST", "/v1/spaces", { body: input ?? {} }, options);
  }

  /**
   * Read one page of the spaces in the caller's namespace. Continue with the
   * cursor from the page metadata until it is absent.
   *
   * Check `meta.crossShardComplete`: `false` means the listing covered one
   * shard, and treating a partial listing as complete is how a caller
   * concludes a space is gone.
   */
  async listSpaces(query?: ListSpacesQuery, options?: RequestOptions): Promise<ListSpacesResult> {
    const operation = "spaces list";
    const params = query && {
      ...query,
      ids: query.ids?.length ? query.ids.join(",") : undefined,
    };
    const payload = await this.requestWithRetry<unknown>(
      "GET",
      "/v1/spaces",
      { query: params },
      options,
    );
    const meta = decodeListPageMeta(payload, operation);
    if (typeof meta.crossShardComplete !== "boolean") {
      throw new BrainHttpError(
        0,
        "transport",
        `decode ${operation}: invalid meta.crossShardComplete`,
      );
    }
    return payload as ListSpacesResult;
  }

  /** Erase the caller's space and everything under it. Hard, immediate. */
  deleteSpace(options?: RequestOptions): Promise<SpaceErased> {
    // Retryable: a repeat reaches the same end state and answers
    // `existed: false`, which the result models.
    return this.requestWithRetry("DELETE", "/v1/spaces", {}, options);
  }

  /**
   * Counts and stored bytes for one space, named by UUID or slug. Each figure
   * is `{ state: "exact", value }`, or `{ state: "unknown", reason }` while
   * the space's statistics are rebuilding or unavailable.
   */
  async spaceState(space: string, options?: RequestOptions): Promise<SpaceState> {
    const payload = await this.requestWithRetry<unknown>(
      "GET",
      `/v1/spaces/${pathId(space)}/state`,
      { names: { ...RESULT_NAMES.spaceState, byKind: RESULT_NAMES.spaceState.counts } },
      options,
    );
    return decodeSpaceState(payload);
  }

  /** Read the settlement frontier for the space named by UUID or slug. */
  async spaceStatus(space: string, options?: RequestOptions): Promise<SpaceStatus> {
    return this.readSpaceStatus("GET", `/v1/spaces/${pathId(space)}/status`, options);
  }

  private async readSpaceStatus(
    method: Method,
    path: string,
    options?: RequestOptions,
  ): Promise<SpaceStatus> {
    const signal = options?.signal;
    if (signal?.aborted) throw abortedError(this.base + path, signal);
    try {
      const payload = await this.requestAttempt<unknown>(
        method,
        path,
        {},
        this.callHeaders(method, path, undefined),
        signal,
      );
      if (signal?.aborted) throw abortedError(this.base + path, signal);
      return decodeSpaceStatus(payload);
    } catch (error) {
      if (error instanceof SyntaxError) {
        // biome-ignore lint/style/useErrorCause: BrainHttpError takes cause in the fourth argument.
        throw new BrainHttpError(0, "protocol", "invalid space status JSON", { cause: error });
      }
      throw error;
    }
  }

  /**
   * Wait until the requested accepted-write watermark is searchable.
   *
   * Returns the snapshot once `settledThroughLsn` reaches the target. A write
   * whose derivation failed terminally is settled with its failure, so a failure
   * never ends the wait: read `failedWrites`, `firstFailure` and `latestFailure`
   * on the returned snapshot.
   */
  async waitSettled(space: string, options: HttpWaitSettledOptions): Promise<SpaceStatus> {
    const { timeoutMs, signal, acceptedWriteLsn } = options;
    if (!Number.isFinite(timeoutMs) || timeoutMs < 0) {
      throw new RangeError("timeoutMs must be finite and nonnegative");
    }
    if (
      acceptedWriteLsn !== undefined &&
      (typeof acceptedWriteLsn !== "bigint" ||
        acceptedWriteLsn < 0n ||
        acceptedWriteLsn > 0xffff_ffff_ffff_ffffn)
    ) {
      throw new RangeError("acceptedWriteLsn must be a u64");
    }

    const deadline = performance.now() + timeoutMs;
    const url = `${this.base}/v1/spaces/${pathId(space)}/status`;
    const controller = new AbortController();
    const cancel = () => {
      if (signal !== undefined) controller.abort(abortedError(url, signal));
    };
    const timeout = () =>
      controller.abort(
        new BrainHttpError(0, "timeout", `settlement wait exceeded ${timeoutMs} ms`),
      );
    let timer: ReturnType<typeof setTimeout> | undefined;
    const remainingTime = () => {
      const remaining = deadline - performance.now();
      if (remaining <= 0) timeout();
      controller.signal.throwIfAborted();
      return remaining;
    };
    const scheduleDeadline = () => {
      const remaining = deadline - performance.now();
      if (remaining <= 0) timeout();
      else timer = setTimeout(scheduleDeadline, Math.min(Math.ceil(remaining), 0x7fff_ffff));
    };

    signal?.addEventListener("abort", cancel, { once: true });
    if (signal?.aborted) cancel();
    scheduleDeadline();
    try {
      let target = acceptedWriteLsn;
      let transientFailures = 0;
      let backoff = 25;
      for (;;) {
        remainingTime();
        try {
          const status = await this.spaceStatus(space, { signal: controller.signal });
          remainingTime();
          transientFailures = 0;
          target ??= status.acceptedWriteLsn;
          if (status.settledThroughLsn >= target) return status;
        } catch (error) {
          controller.signal.throwIfAborted();
          if (!(error instanceof BrainHttpError)) throw error;
          const transient =
            (error.status === 0 && error.code === "transport") ||
            (error.status === 503 && error.engineCode === "overloaded");
          if (!transient || transientFailures === 3) throw error;
          transientFailures += 1;
        }
        await sleep(Math.min(backoff, remainingTime()), controller.signal);
        backoff = Math.min(backoff * 2, 1000);
      }
    } finally {
      clearTimeout(timer);
      signal?.removeEventListener("abort", cancel);
    }
  }

  // --- session lifecycle ---------------------------------------------------

  /** Provision a session in the caller's space. Idempotent on the id. */
  createSession(input: CreateSessionInput, options?: RequestOptions): Promise<SessionProvision> {
    return this.requestWithRetry("POST", "/v1/sessions", { body: input }, options);
  }

  /**
   * Read one page of the sessions in the caller's space, most recently active
   * first. Continue with the cursor from the page metadata until it is absent.
   */
  async listSessions(
    query?: ListSessionsQuery,
    options?: RequestOptions,
  ): Promise<ListSessionsResult> {
    const operation = "sessions list";
    const payload = await this.requestWithRetry<unknown>("GET", "/v1/sessions", { query }, options);
    const meta = decodeListPageMeta(payload, operation);
    if (typeof meta.spaceId !== "string") {
      throw new BrainHttpError(0, "transport", `decode ${operation}: invalid meta.spaceId`);
    }
    return payload as ListSessionsResult;
  }

  /** Read one session in the selected space. */
  getSession(sessionId: bigint, options?: RequestOptions): Promise<SessionDetail> {
    return this.requestWithRetry("GET", `/v1/sessions/${pathId(String(sessionId))}`, {}, options);
  }

  /** Erase a session. Soft unless `hard` is asked for by name. */
  deleteSession(
    sessionId: bigint,
    query?: DeleteSessionQuery,
    options?: RequestOptions,
  ): Promise<SessionErased> {
    return this.requestWithRetry(
      "DELETE",
      `/v1/sessions/${pathId(String(sessionId))}`,
      { query },
      options,
    );
  }

  // --- entity authoring ----------------------------------------------------

  /**
   * Replace an entity's name, aliases and attribute blob.
   *
   * A REPLACE, not a patch: an omitted `aliases` or `attributes` CLEARS it.
   * {@link getEntity} returns both, so a read-modify-write round-trips.
   */
  updateEntity(
    entityId: string,
    input: UpdateEntityInput,
    options?: RequestOptions,
  ): Promise<EntityDetail> {
    // The same replace applied twice is the same end state.
    return this.requestWithRetry(
      "PUT",
      `/v1/entities/${pathId(entityId)}`,
      { body: input },
      options,
    );
  }

  /** Change the canonical name and retain the replaced spelling as an alias. */
  renameEntity(
    entityId: string,
    input: RenameEntityInput,
    options?: RequestOptions,
  ): Promise<EntityDetail> {
    return this.requestWithRetry(
      "POST",
      `/v1/entities/${pathId(entityId)}/rename`,
      { body: input },
      options,
    );
  }

  /**
   * Fold another entity into this one. `survivorId` is what remains.
   *
   * Reversible for `gracePeriodSeconds`, which the result carries so a caller
   * need not know the deployment's configuration.
   */
  mergeEntities(
    survivorId: string,
    input: MergeEntitiesInput,
    options?: RequestOptions,
  ): Promise<MergeEntitiesResult> {
    // Single-shot: a merge writes an audit record, and a retried one writes a
    // second.
    return this.requestOverloadOnly(
      "POST",
      `/v1/entities/${pathId(survivorId)}/merge`,
      { body: input },
      options,
    );
  }

  /** Undo a merge. The id is the entity that was merged away. */
  unmergeEntity(mergedEntityId: string, options?: RequestOptions): Promise<UnmergeEntityResult> {
    return this.requestOverloadOnly(
      "POST",
      `/v1/entities/${pathId(mergedEntityId)}/unmerge`,
      {},
      options,
    );
  }

  /**
   * Tombstone an entity. The row stays and reads stop resolving to it, which
   * is what keeps statements that referenced it interpretable.
   */
  tombstoneEntity(
    entityId: string,
    query?: TombstoneEntityQuery,
    options?: RequestOptions,
  ): Promise<TombstoneResult> {
    return this.requestWithRetry("DELETE", `/v1/entities/${pathId(entityId)}`, { query }, options);
  }

  // --- statement authoring -------------------------------------------------

  /**
   * Assert a claim.
   *
   * Brain may recognise it as a revision of an existing claim and supersede
   * that one; `autoSuperseded` says when it did.
   */
  createStatement(
    input: CreateStatementInput,
    options?: RequestOptions,
  ): Promise<CreateStatementResult> {
    return this.requestOverloadOnly("POST", "/v1/statements", { body: input }, options);
  }

  /**
   * Replace a claim with a revised one, keeping both and the link between
   * them. The replacement is a whole statement rather than a patch.
   */
  supersedeStatement(
    statementId: string,
    input: CreateStatementInput,
    options?: RequestOptions,
  ): Promise<SupersedeStatementResult> {
    return this.requestOverloadOnly(
      "POST",
      `/v1/statements/${pathId(statementId)}/supersede`,
      { body: input },
      options,
    );
  }

  /** Retire a claim. The row stays; reads stop returning it. */
  tombstoneStatement(
    statementId: string,
    query?: RetireStatementQuery,
    options?: RequestOptions,
  ): Promise<TombstoneResult> {
    return this.requestWithRetry(
      "DELETE",
      `/v1/statements/${pathId(statementId)}`,
      { query },
      options,
    );
  }

  /**
   * Withdraw a claim. Stronger than {@link tombstoneStatement}: the content
   * itself is scheduled to be zeroed, and the result says when.
   */
  retractStatement(
    statementId: string,
    query?: RetireStatementQuery,
    options?: RequestOptions,
  ): Promise<RetractStatementResult> {
    return this.requestWithRetry(
      "POST",
      `/v1/statements/${pathId(statementId)}/retract`,
      { query },
      options,
    );
  }

  /** Every version of one claim, oldest first. */
  statementHistory(
    statementId: string,
    query?: StatementHistoryQuery,
    options?: RequestOptions,
  ): Promise<StatementHistoryResult> {
    return this.requestWithRetry(
      "GET",
      `/v1/statements/${pathId(statementId)}/history`,
      { query, names: RESULT_NAMES.statementHistory },
      options,
    );
  }

  // --- relation authoring --------------------------------------------------

  /** Assert a declared or open relation between two entities. */
  createRelation(
    input: CreateRelationInput,
    options?: RequestOptions,
  ): Promise<CreateRelationResult> {
    return this.requestOverloadOnly("POST", "/v1/relations", { body: input }, options);
  }

  /**
   * Replace an edge with a revised one.
   *
   * The replacement REPLACES the property blob, which is why
   * {@link getRelation} returns `properties` — a revision that only meant to
   * change validity can carry the old ones back.
   */
  supersedeRelation(
    relationId: string,
    input: CreateRelationInput,
    options?: RequestOptions,
  ): Promise<SupersedeRelationResult> {
    return this.requestOverloadOnly(
      "POST",
      `/v1/relations/${pathId(relationId)}/supersede`,
      { body: input },
      options,
    );
  }

  /** Retire an edge. */
  tombstoneRelation(
    relationId: string,
    query?: TombstoneRelationQuery,
    options?: RequestOptions,
  ): Promise<TombstoneResult> {
    return this.requestWithRetry(
      "DELETE",
      `/v1/relations/${pathId(relationId)}`,
      { query },
      options,
    );
  }

  // --- schema introspection + drop -----------------------------------------

  /**
   * The namespace's schema version history.
   *
   * Distinct from {@link getSchema}, which returns one document: this is what
   * a caller about to upload needs to see what it is adding to.
   */
  listSchemas(query?: ListSchemasQuery, options?: RequestOptions): Promise<ListSchemasResult> {
    return this.requestWithRetry("GET", "/v1/schemas", { query }, options);
  }

  /**
   * Read one page of the extractors the caller's scope resolves, ordered by
   * qualified name. Read-only: extraction is always-on and cannot be toggled.
   * Here so a caller reading `extractorId` on a statement can find out what
   * produced it. Continue with the cursor from the page metadata until it is
   * absent.
   */
  async listExtractors(
    query?: ListExtractorsQuery,
    options?: RequestOptions,
  ): Promise<ListExtractorsResult> {
    const payload = await this.requestWithRetry<unknown>(
      "GET",
      "/v1/extractors",
      { query, names: RESULT_NAMES.extractors },
      options,
    );
    decodeListPageMeta(payload, "extractors list");
    return payload as ListExtractorsResult;
  }

  /**
   * The entity types this caller can use, with their ids.
   *
   * The id is a number the registry assigns, and nothing else reports it: a
   * schema document names its types without ids, and a type the extractor
   * coined is in no document at all. Read this to turn a `typeQname` seen on a
   * recalled memory into the id `createEntity` takes as `entityTypeId` and
   * `listEntities` takes as `typeId` (`type_id` on the wire). Pages are
   * ordered by type name; continue with the cursor from the page metadata
   * until it is absent.
   */
  async listEntityTypes(
    query?: ListEntityTypesQuery,
    options?: RequestOptions,
  ): Promise<ListEntityTypesResult> {
    const payload = await this.requestWithRetry<unknown>(
      "GET",
      "/v1/entity-types",
      { query },
      options,
    );
    decodeListPageMeta(payload, "entity types list");
    return payload as ListEntityTypesResult;
  }

  /**
   * Drop one declared predicate or relation type.
   *
   * `kind` is `predicate` or `relation_type`. Entity types are not droppable:
   * they are global in the storage model, so dropping one would race rows
   * in other namespaces.
   */
  dropSchema(
    kind: string,
    name: string,
    query?: DropSchemaQuery,
    options?: RequestOptions,
  ): Promise<DropSchemaResult> {
    return this.requestOverloadOnly(
      "DELETE",
      `/v1/schema/${pathId(kind)}/${pathId(name)}`,
      { query, names: RESULT_NAMES.dropSchema },
      options,
    );
  }

  // --- memory extras -------------------------------------------------------

  /**
   * Store a memory with a caller-supplied embedding.
   *
   * Retried under the policy, and safe to retry: Brain dedupes on
   * `(spaceId, sessionId, BLAKE3(text))`, so a repeat after an ambiguous
   * failure returns the first attempt's `memoryId` with `wasDeduplicated` set
   * rather than storing a second memory. Set `deduplicate` to `false` to
   * store every call.
   *
   * `modelFingerprint` is required: vectors from different models are not
   * comparable, so a recall that mixed them would rank nonsense confidently.
   */
  async encodeVector(input: EncodeVectorInput, options?: RequestOptions): Promise<EncodeResult> {
    const body = {
      ...input,
      deduplicate: input.deduplicate ?? true,
      sourceContext: encodeSourceContext(input.sourceContext),
    };
    const result = await this.requestWithRetry<EncodeResult>(
      "POST",
      "/v1/memories/vector",
      { body, names: RESULT_NAMES.encode },
      options,
    );
    checkEncodeTrace(result);
    return result;
  }

  /**
   * Render the caller's remembered directives into a system-prompt block.
   *
   * Check `trimmedByBudget`: `true` means directives did not make it in, so
   * the block is not the whole set.
   */
  materializeProcedural(
    input?: MaterializeProceduralInput,
    options?: RequestOptions,
  ): Promise<MaterializeProceduralResult> {
    return this.requestWithRetry(
      "POST",
      "/v1/procedural/materialize",
      { body: input ?? {} },
      options,
    );
  }

  // --- query introspection -------------------------------------------------

  /**
   * The plan Brain would run, and its estimated cost. Does NOT run it.
   *
   * Pin `retrievers` to answer "what would THIS plan cost"; leaving it to
   * `auto` answers "what would the router pick today".
   */
  queryExplain(input: QueryInput, options?: RequestOptions): Promise<QueryExplainResult> {
    return this.requestWithRetry("POST", "/v1/query/explain", { body: input }, options);
  }

  /**
   * Run the query and report what happened, with the measured latency.
   * Unlike {@link queryExplain}, this costs what the query costs.
   */
  queryTrace(input: QueryInput, options?: RequestOptions): Promise<QueryTraceResult> {
    return this.requestWithRetry("POST", "/v1/query/trace", { body: input }, options);
  }

  // --- BYOK provider credentials -------------------------------------------
  //
  // The provider credential belongs to the namespace: these calls never send
  // `X-Brain-Space`, even from a client with a `space`.

  /**
   * Register (or replace) this tenant's provider key.
   *
   * Supply a provider API prefix to select a compatible endpoint. A new
   * key with no prefix uses the official provider endpoint.
   * The SDK refuses before sending unless the base URL uses HTTPS or HTTP
   * with a loopback host. Redirects are refused to keep the key on that connection.
   */
  async putLlmCredential(
    input: PutLlmCredentialInput,
    options?: RequestOptions,
  ): Promise<PutLlmCredentialResult> {
    if (!this.canSendProviderKeys) throw new InsecureTransport();
    return this.namespaceRequestOverloadOnly(
      "PUT",
      "/v1/llm-credential",
      { body: input, redirect: "error" },
      options,
    );
  }

  /** What is installed for this tenant. The fingerprint is the provider key's
   * last-four display suffix: sensitive key material, not an opaque identifier. */
  getLlmCredential(options?: RequestOptions): Promise<LlmCredential> {
    return this.namespaceRequest("GET", "/v1/llm-credential", {}, options);
  }

  /** Read the deployment's default model for each provider before registering a key. */
  getLlmCredentialDefaults(options?: RequestOptions): Promise<LlmProviderDefaults> {
    return this.namespaceRequest("GET", "/v1/llm-credential/defaults", {}, options);
  }

  /**
   * Remove this tenant's provider key. `deleted: false` means there was
   * nothing there — which matters during an incident response.
   */
  deleteLlmCredential(options?: RequestOptions): Promise<LlmCredentialDeleted> {
    return this.namespaceRequest("DELETE", "/v1/llm-credential", {}, options);
  }

  /**
   * Re-check the key already stored. A key that worked at registration can be
   * revoked or run out of credit later, where the first sign is otherwise an
   * opaque upstream 401 on a write.
   */
  verifyLlmCredential(options?: RequestOptions): Promise<LlmCredentialCheck> {
    return this.namespaceRequest("POST", "/v1/llm-credential/verify", {}, options);
  }

  // --- change feed ---------------------------------------------------------

  /**
   * Open the caller's change feed.
   *
   * Returns a {@link Subscription} you iterate:
   *
   * ```ts
   * for await (const item of await client.subscribe()) {
   *   if (item.kind === "event") console.log(item.event.lsn);
   * }
   * ```
   *
   * Unsubscribing is closing it — the edge tears the Brain-side subscription
   * down when the response closes — and breaking out of the `for await` does
   * that for you.
   *
   * Pass {@link Subscription.lastEventId} as `lastEventId` to resume after the
   * most recent journal event when reconnecting.
   */
  async subscribe(query?: SubscribeQuery, options?: StreamOptions): Promise<Subscription> {
    return this.openStream(
      "GET",
      "/v1/subscribe",
      options?.signal,
      {
        sessions: query?.sessions?.join(","),
        kinds: query?.kinds?.join(","),
        memories: query?.memories?.join(","),
        includeHistory: query?.includeHistory,
        fromCursor: query?.fromCursor,
        maxInflight: query?.maxInflight,
      },
      options?.lastEventId,
    );
  }

  /**
   * Open a streaming response rather than reading a body to completion.
   *
   * Separate from {@link requestOverloadOnly} because the two differ in every way
   * that matters: no retry, no body read, and no request timeout — a
   * subscription is long-lived by definition, and its liveness signal is the
   * edge's keep-alive comment rather than a deadline.
   */
  private async openStream(
    method: Method,
    path: string,
    signal: AbortSignal | undefined,
    query?: Query,
    lastEventId?: string,
  ): Promise<Subscription> {
    const url = this.base + path + encodeQuery(query);
    if (signal?.aborted) throw abortedError(url, signal);
    let res: Response;
    try {
      const init: RequestInit = {
        method,
        headers: {
          ...this.scopeHeaders.space,
          ...traceHeaders(),
          authorization: `Bearer ${this.apiKey}`,
          accept: "text/event-stream",
          ...(lastEventId === undefined ? {} : { "Last-Event-ID": lastEventId }),
        },
      };
      if (signal !== undefined) init.signal = signal;
      res = await this.fetchImpl(url, init);
    } catch (e) {
      if (signal?.aborted) throw abortedError(url, signal);
      // biome-ignore lint/style/useErrorCause: cause is passed in the options bag below
      throw new BrainHttpError(0, "transport", `subscribe to ${url} failed: ${describeThrown(e)}`, {
        cause: e,
      });
    }
    if (!res.ok) {
      const { code, message, ...metadata } = parseErrorBody(res.status, await res.text());
      throw new BrainHttpError(res.status, code, message, {
        ...metadata,
        serverRequestId: parseRequestId(res.headers.get("brain-server-request-id")),
        retryAfterMs: parseRetryAfter(res.headers.get("retry-after")),
      });
    }
    if (!res.body) {
      throw new BrainHttpError(0, "transport", `subscribe to ${url} returned no body`);
    }
    const subscription = new SettlementSubscription(
      res.body,
      parseRequestId(res.headers.get("brain-server-request-id")),
      signal,
    );
    if (signal?.aborted) {
      await subscription.close();
      throw abortedError(url, signal);
    }
    return subscription;
  }

  /** Milliseconds to wait after `attempt` (1-based) failed; a server hint wins. */
  private backoffMs(attempt: number, retryAfterMs: number | undefined): number {
    if (retryAfterMs !== undefined) {
      return Math.min(retryAfterMs, this.retry.maxDelayMs);
    }
    if (this.retry.baseDelayMs <= 0) return 0;
    return Math.min(this.retry.baseDelayMs * 2 ** (attempt - 1), this.retry.maxDelayMs);
  }

  /** The sleep actually taken after a failed attempt: the schedule, jittered. */
  private sleepDelayMs(attempt: number, retryAfterMs: number | undefined): number {
    const delay = this.backoffMs(attempt, retryAfterMs);
    const floor = retryAfterMs !== undefined ? Math.min(retryAfterMs, this.retry.maxDelayMs) : 0;
    return jitteredDelayMs(delay, floor);
  }

  /** {@link requestWithRetry} for a namespace-level route: no `X-Brain-Space`. */
  private namespaceRequest<T>(
    method: Method,
    path: string,
    request: RequestShape,
    options: RequestOptions | undefined,
  ): Promise<T> {
    return this.requestWithRetry(method, path, { ...request, level: "namespace" }, options);
  }

  /** {@link requestOverloadOnly} for a namespace-level route: no `X-Brain-Space`. */
  private namespaceRequestOverloadOnly<T>(
    method: Method,
    path: string,
    request: RequestShape,
    options: RequestOptions | undefined,
  ): Promise<T> {
    return this.requestOverloadOnly(method, path, { ...request, level: "namespace" }, options);
  }

  /**
   * Run an idempotent request, retrying `503`/transport per the policy.
   *
   * The caller's `signal` ends the request, its retries and the waits between
   * them; an aborted request is never retried and raises `code: "aborted"`.
   */
  private async requestWithRetry<T>(
    method: Method,
    path: string,
    request: RequestShape,
    options: RequestOptions | undefined,
    idempotent = true,
  ): Promise<T> {
    const { body, headers: extraHeaders } = request;
    const signal = options?.signal;
    const headers = this.callHeaders(method, path, body, extraHeaders);
    const write = httpWrite(method, path, body);
    let remaining = this.retry.maxTotalWaitMs ?? 10_000;
    let attempt = 1;
    for (;;) {
      if (signal?.aborted) throw abortedError(this.base + path, signal);
      try {
        return await this.requestAttempt<T>(method, path, request, headers, signal);
      } catch (e) {
        const err = e as BrainHttpError;
        if (!(err instanceof BrainHttpError) || err.code === "aborted") throw e;
        const refusedBeforeExecution =
          err.status === 429 || (err.status === 503 && err.engineCode === "overloaded");
        if (
          (write && !headers["idempotency-key"]) ||
          !(idempotent || refusedBeforeExecution) ||
          !this.shouldRetry(attempt, err)
        )
          throw err;
        const delay = refusedBeforeExecution
          ? overloadDelayMs(err.retryAfterMs ?? this.backoffMs(attempt, undefined), remaining)
          : this.sleepDelayMs(attempt, err.retryAfterMs);
        if (delay === null || delay > remaining) throw err;
        remaining -= delay;
        await sleep(delay, signal);
        attempt += 1;
      }
    }
  }

  private callHeaders(
    method: Method,
    path: string,
    body: unknown,
    headers?: Record<string, string>,
  ) {
    const key =
      headers?.["idempotency-key"] ??
      this.options.idempotencyKey ??
      (httpWrite(method, path, body) ? newIdempotencyKey() : undefined);
    return {
      ...traceHeaders(),
      ...headers,
      ...(key === undefined ? {} : { "idempotency-key": key }),
    };
  }

  private async requestOverloadOnly<T>(
    method: Method,
    path: string,
    request: RequestShape,
    options: RequestOptions | undefined,
  ): Promise<T> {
    return this.requestWithRetry(method, path, request, options, false);
  }

  private async requestAttempt<T>(
    method: Method,
    path: string,
    request: RequestShape,
    callHeaders: Record<string, string>,
    signal: AbortSignal | undefined,
  ): Promise<T> {
    const { body, query, redirect, level = "space", names } = request;
    const url = path + encodeQuery(query);
    const controller = new AbortController();
    // The deadline spans headers and body: a stalled or slow-dripping body is
    // otherwise unbounded, and the abort signal is what makes the body read
    // observe it.
    const timer = setTimeout(() => controller.abort(), this.timeoutMs);
    // The caller's signal ends the attempt as the timeout does.
    const onAbort = () => controller.abort(signal?.reason);
    signal?.addEventListener("abort", onAbort, { once: true });

    const headers: Record<string, string> = {
      ...this.scopeHeaders[level],
      ...callHeaders,
      authorization: `Bearer ${this.apiKey}`,
    };
    const init: RequestInit = { method, headers, signal: controller.signal };
    if (redirect !== undefined) init.redirect = redirect;
    if (body !== undefined) {
      headers["content-type"] = "application/json";
      init.body = stringifyJsonWithBigInts(toSnakeKeys(body));
    }

    try {
      let res: Response;
      try {
        res = await this.fetchImpl(this.base + url, init);
      } catch (e) {
        // `cause` keeps the original error (and its stack) reachable; the message
        // alone loses everything about where a transport failure came from.
        //
        // The rule below only recognises the two-argument
        // `new Error(message, options)` shape, so it cannot see the `cause` in
        // `BrainHttpError`'s (status, code, message, options) constructor.
        // biome-ignore lint/style/useErrorCause: cause is passed in the options bag below
        throw new BrainHttpError(
          0,
          "transport",
          `request to ${this.base}${url} failed: ${describeThrown(e)}`,
          { cause: e },
        );
      }

      let text: string;
      try {
        text = await res.text();
      } catch (e) {
        // biome-ignore lint/style/useErrorCause: cause is passed in the options bag below
        throw new BrainHttpError(
          0,
          "transport",
          `read body from ${this.base}${url} failed: ${describeThrown(e)}`,
          { cause: e },
        );
      }

      const serverRequestId = parseRequestId(res.headers.get("brain-server-request-id"));
      if (!res.ok) {
        const { code, message, ...metadata } = parseErrorBody(res.status, text);
        throw new BrainHttpError(res.status, code, message, {
          ...metadata,
          serverRequestId,
          retryAfterMs: parseRetryAfter(res.headers.get("retry-after")),
        });
      }
      const raw = text ? parseJsonWithBigInts(text) : undefined;
      const decoded = toCamelKeys(raw);
      if (decoded && typeof decoded === "object" && !Array.isArray(decoded)) {
        const result = decoded as Record<string, unknown>;
        if (serverRequestId !== undefined) result.serverRequestId = serverRequestId;
        if ("receipt" in result) {
          result.receipt = parseReceipt((raw as Record<string, unknown>).receipt);
        }
        if (names !== undefined) decodeNames(result, names);
      }
      return decoded as T;
    } catch (e) {
      if (signal?.aborted) throw abortedError(this.base + url, signal);
      throw e;
    } finally {
      clearTimeout(timer);
      signal?.removeEventListener("abort", onAbort);
    }
  }
}

function checkIngestionClock(row: { ingestedAt: bigint }): void {
  if (typeof row.ingestedAt !== "bigint") {
    throw new SyntaxError("invalid HTTP response field: ingestedAt");
  }
}

function checkProjectedRelation(
  row: RelationIdentity & Pick<RelationDetail, "polarity" | "modality" | "recurrence">,
): void {
  checkRelationQualifiers(row);
  checkRecurrence(row.recurrence);
  const { evidence, openLabel } = row;
  if (
    typeof row.relationId !== "string" ||
    typeof row.relationType !== "string" ||
    typeof row.symmetric !== "boolean" ||
    (openLabel !== null &&
      (typeof openLabel?.text !== "string" ||
        typeof openLabel.definition !== "string" ||
        (openLabel.predicateId !== null && !isU32(openLabel.predicateId)))) ||
    !isU32(evidence?.count) ||
    !Array.isArray(evidence.sources) ||
    evidence.sources.length > 32 ||
    !evidence.sources.every((source) => isDecimalMemoryId(source?.memoryId))
  ) {
    throw new SyntaxError("invalid HTTP relation identity");
  }
}

/** Every relation row carries its `record`. */
function checkRelationDetail(row: RelationDetail): void {
  checkProjectedRelation(row);
  if (![row.fromName, row.fromKind, row.toName, row.toKind].every(isNullableString)) {
    throw new SyntaxError("invalid HTTP relation endpoint caption");
  }
  if (row.record === null || typeof row.record !== "object") {
    throw new SyntaxError("invalid HTTP relation record");
  }
}

function isNullableString(value: unknown): boolean {
  return value === null || typeof value === "string";
}

function checkTraversalNode(node: TraversalNode): void {
  if (
    typeof node.entityId !== "string" ||
    (node.name !== null && typeof node.name !== "string") ||
    (node.kind !== null && typeof node.kind !== "string")
  ) {
    throw new SyntaxError("invalid HTTP traversal node");
  }
}

function checkReceiptRows({ rows, total, returned }: ReceiptRows<unknown>): void {
  if (
    !Array.isArray(rows) ||
    rows.length > 64 ||
    returned !== rows.length ||
    !isU32(total) ||
    total < returned
  ) {
    throw new SyntaxError("invalid HTTP derivation receipt counts");
  }
}

function checkInspectPage({ rows, total, next }: InspectPage<unknown>): void {
  if (
    !Array.isArray(rows) ||
    rows.length > 64 ||
    !isU32(total) ||
    rows.length > total ||
    (!rows.length && total !== 0) ||
    (next !== undefined &&
      (rows.length === total || typeof next !== "string" || !/^[A-Za-z0-9_-]+$/.test(next)))
  ) {
    throw new SyntaxError("invalid HTTP inspect page");
  }
}

function checkDerivationReceipt(
  { detect, compose, admit }: DerivationReceiptView | InspectReceiptView,
  checkPage: (page: ReceiptRows<unknown> | InspectPage<unknown>) => void,
): void {
  if (typeof detect === "object" && "completed" in detect) {
    checkPage(detect.completed.findings);
  }
  if (typeof compose === "object" && "completed" in compose) {
    const { used, unused, outcomes, opened } = compose.completed;
    [used, unused, outcomes].forEach(checkPage);
    if (opened == null || !("returned" in opened)) {
      throw new SyntaxError("missing HTTP compose opened roles");
    }
    checkReceiptRows(opened);
    if (!opened.rows.every((row) => readOpenedRole(row) !== undefined)) {
      throw new SyntaxError("invalid HTTP compose opened role");
    }
    for (const row of outcomes.rows) {
      if (Object.keys(row).length !== 2 || !isU32(row.ordinal)) {
        throw new SyntaxError("invalid HTTP compose receipt row");
      }
      const outcome = row.outcome;
      if (outcome === "decoded") continue;
      const refusal = outcome?.rejected;
      if (
        refusal == null ||
        Object.keys(outcome).length !== 1 ||
        Object.keys(refusal).length !== 3 ||
        !Object.hasOwn(refusal, "detail") ||
        !composeReasons.includes(refusal.reason) ||
        !isFactFieldPath(refusal.path) ||
        (refusal.detail !== null && readRefusalDetail(refusal.detail) === undefined) ||
        !isRefusalDetailFor(refusal.reason, refusal.detail)
      ) {
        throw new SyntaxError("invalid HTTP compose refusal");
      }
    }
  }
  if (typeof admit === "object" && "completed" in admit) {
    const { outcomes, downgrades, diagnostics } = admit.completed;
    [outcomes, downgrades, diagnostics].forEach(checkPage);
    for (const { disposition } of outcomes.rows) {
      if (!("dropped" in disposition)) continue;
      const reason: unknown = disposition.dropped;
      if (typeof reason === "string") {
        if (!(admissionReasons as readonly string[]).includes(reason)) {
          throw new SyntaxError("unknown HTTP admission reason in admission receipt");
        }
        continue;
      }
      if (
        reason === null ||
        typeof reason !== "object" ||
        Object.keys(reason).length !== 1 ||
        !(composeReasons as readonly unknown[]).includes(
          (reason as { composeRejected?: unknown }).composeRejected,
        )
      ) {
        throw new SyntaxError("invalid HTTP composition rejection in admission receipt");
      }
    }
    for (const { ordinal, kind, path } of diagnostics.rows) {
      if (
        !isU32(ordinal) ||
        !admissionDiagnosticKinds.includes(kind) ||
        !isDiagnosticPath(kind, path)
      ) {
        throw new SyntaxError("invalid HTTP admission diagnostic");
      }
    }
  }
}

function checkAssertionInspect({ assertions, receipt }: AssertionInspectView): void {
  checkInspectPage(assertions);
  for (const assertion of assertions.rows) {
    checkRelationQualifiers(assertion);
    checkRecurrence(assertion.recurrence);
  }
  if (receipt != null) checkDerivationReceipt(receipt, checkInspectPage);
}

function checkStageArtifact(artifact?: StageArtifact): void {
  if (artifact?.record != null) checkIngestionClock(artifact.record);
  if (artifact?.receipt != null)
    checkDerivationReceipt(artifact.receipt, (page) => {
      if (!("returned" in page)) throw new SyntaxError("missing HTTP receipt returned count");
      checkReceiptRows(page);
    });
  artifact?.graph?.edges.forEach(checkGraphEdgeQualifiers);
}

function checkEncodeTrace(result: EncodeResult): void {
  checkIngestionClock(result);
  const { trace } = result;
  if (trace == null) return;
  trace.artifacts.relations.forEach(checkRelationQualifiers);
  for (const stage of trace.stages) checkStageArtifact(stage.artifact);
}

class SettlementSubscription extends Subscription {
  private readonly onAbort = () => {
    void this.close();
  };

  constructor(
    body: ReadableStream<Uint8Array>,
    requestId: bigint | undefined,
    private readonly signal: AbortSignal | undefined,
  ) {
    super(body, requestId);
    signal?.addEventListener("abort", this.onAbort, { once: true });
  }

  override async close(): Promise<void> {
    this.signal?.removeEventListener("abort", this.onAbort);
    await super.close();
  }

  override async *[Symbol.asyncIterator](): AsyncIterator<FeedItem> {
    const frames = super[Symbol.asyncIterator]();
    try {
      while (!this.signal?.aborted) {
        const frame = await frames.next();
        if (frame.done || this.signal?.aborted) return;
        yield frame.value;
      }
    } finally {
      await frames.return?.();
      await this.close();
    }
  }
}

function hasSecureHttpTransport(base: string): boolean {
  try {
    const { protocol, hostname } = new URL(base);
    const host = hostname.startsWith("[") ? hostname.slice(1, -1) : hostname;
    return protocol === "https:" || (protocol === "http:" && isLoopback(host));
  } catch {
    return false;
  }
}

/** The error a request ended by the caller's signal raises. */
function abortedError(url: string, signal: AbortSignal): BrainHttpError {
  const message = `request to ${url} aborted: ${describeThrown(signal.reason)}`;
  return new BrainHttpError(0, "aborted", message, { cause: signal.reason });
}

/** Wait `ms`, or less when `signal` aborts first. */
function sleep(ms: number, signal: AbortSignal | undefined): Promise<void> {
  return new Promise((resolve) => {
    if (signal?.aborted) return resolve();
    const onAbort = () => {
      clearTimeout(timer);
      resolve();
    };
    const timer = setTimeout(() => {
      signal?.removeEventListener("abort", onAbort);
      resolve();
    }, ms);
    signal?.addEventListener("abort", onAbort, { once: true });
  });
}

/** A fresh idempotency key for one logical write (reused across its retries). */
function newIdempotencyKey(): string {
  return Array.from(crypto.getRandomValues(new Uint8Array(16)), (byte) =>
    byte.toString(16).padStart(2, "0"),
  ).join("");
}

function traceHeaders(): Record<string, string> {
  const trace = currentContext();
  if (!trace) return {};
  return trace.tracestate === undefined
    ? { traceparent: trace.traceparent }
    : {
        traceparent: trace.traceparent,
        tracestate: trace.tracestate,
      };
}

function httpWrite(method: Method, path: string, body: unknown): boolean {
  if (method === "GET") return false;
  if (path === "/v1/entities/resolve") {
    return (
      typeof body === "object" &&
      body !== null &&
      "allowCreate" in body &&
      body.allowCreate === true
    );
  }
  return (
    ![
      "/v1/recall",
      "/v1/plan",
      "/v1/reason",
      "/v1/schema/validate",
      "/v1/query/explain",
      "/v1/query/trace",
      "/v1/llm-credential/verify",
    ].includes(path) && !path.endsWith("/traverse")
  );
}

/** Return a full-jitter delay, never earlier than the server's floor. */
export function jitteredDelayMs(delayMs: number, floorMs: number): number {
  const floor = Math.min(floorMs, delayMs);
  if (delayMs <= floor) return floor;
  return floor + Math.random() * (delayMs - floor);
}

function isRetryable(status: number, retryAfterMs: number | undefined): boolean {
  return status === 0 || status === 503 || (status === 429 && retryAfterMs !== undefined);
}

/**
 * Read an error body in either shape a Brain HTTP server sends: brain-edge's
 * `{ error: { code, message } }`, or the cloud gateway's RFC 9457
 * `application/problem+json` (`{ code, title, detail, errors[] }`). A summary
 * that names nothing is replaced by the fields; a real message is kept.
 */
function parseErrorBody(
  status: number,
  text: string,
): {
  code: string;
  message: string;
  fieldErrors: { field: string; code?: string; message: string }[];
  engineCode?: string | undefined;
  receipt?: HttpReceipt | undefined;
  expected?: unknown;
  actual?: unknown;
  traceId?: string | undefined;
} {
  let code = "http_error";
  let message = text || `HTTP ${status}`;
  let fieldErrors: { field: string; code?: string; message: string }[] = [];
  let engineCode: string | undefined;
  let parsed: Record<string, unknown> | null = null;
  try {
    parsed = parseJsonWithBigInts(text) as Record<string, unknown> | null;
    if (parsed) {
      code =
        typeof parsed.code === "string"
          ? parsed.code
          : typeof parsed.type === "string"
            ? (parsed.type.split("/").at(-1) ?? code)
            : code;
      engineCode = typeof parsed.engine_code === "string" ? parsed.engine_code : undefined;
      const detail = typeof parsed.detail === "string" ? parsed.detail : undefined;
      const title = typeof parsed.title === "string" ? parsed.title : undefined;
      message = detail ?? title ?? message;
      fieldErrors = parseFieldErrors(parsed.errors);
      if (fieldErrors.length > 0) {
        // "one or more fields are invalid" says nothing; name the fields.
        message = fieldErrors.map((e) => `${e.field}: ${e.message}`).join("; ");
      }
    }
  } catch {
    // not JSON — keep the raw text
  }
  const receipt = parsed && "receipt" in parsed ? parseReceipt(parsed.receipt) : undefined;
  return {
    code,
    message,
    fieldErrors,
    engineCode,
    receipt,
    expected: parsed?.expected,
    actual: parsed?.actual,
    traceId: typeof parsed?.trace_id === "string" ? parsed.trace_id : undefined,
  };
}

function parseFieldErrors(raw: unknown): { field: string; code?: string; message: string }[] {
  if (!Array.isArray(raw)) return [];
  return (raw as Record<string, unknown>[])
    .filter((e) => typeof e.field === "string" && typeof e.message === "string")
    .map((e) => ({
      field: e.field as string,
      ...(typeof e.code === "string" ? { code: e.code } : {}),
      message: e.message as string,
    }));
}
