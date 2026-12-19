import {
  type Answered,
  type CallOptions,
  decodeAnswered,
  decodeResponse,
  encodeRequest,
} from "./wire/envelope.js";
/**
 * The high-level client: connect, handshake, and serve the cognitive and typed-graph
 * verbs over a multiplexed connection.
 *
 * `BrainClient.connect` opens a TCP connection, runs the handshake, and
 * resolves to a client bound to the session the server granted. The client
 * sits on a `MuxConnection`, whose single `data` pump demultiplexes responses
 * by `streamId` — so many requests run in flight at once over the one
 * connection. Pass the options received from `withRetry` to every attempt.
 */

import { createHash } from "node:crypto";
import { setTimeout as delay } from "node:timers/promises";
import { inspect } from "node:util";
import * as admin from "./wire/types.js";

import {
  BrainError,
  BrainTimeout,
  ConnectionClosed,
  InsecureTransport,
  ProtocolError,
  ServerError,
  TransportError,
} from "./errors.js";
import { CborError } from "./wire/cbor.js";
import { MuxConnection, type Subscription } from "./mux.js";
import { Opcode } from "./wire/opcode.js";
import {
  AnswerShapeWire,
  type AuthCredentials,
  AuthMethod,
  type AuthPayload,
  type CancellationReason,
  type CancelStreamAck,
  decodeCancelStreamAck,
  decodeEmbedCredentialDeleteResponse,
  decodeEmbedCredentialGetResponse,
  decodeEmbedCredentialPutResponse,
  decodeEncodeResponse,
  decodeEntityCreateResponse,
  decodeEntityGetResponse,
  decodeEntityListResponse,
  decodeEntityMergeResponse,
  decodeEntityResolveResponse,
  decodeEntityTombstoneResponse,
  decodeEntityTypeListResponse,
  decodeEntityUnmergeResponse,
  decodeEntityViewResponse,
  decodeExtractorListResponse,
  decodeForgetResponse,
  decodeGetCapabilitiesResponse,
  decodeGraphFetchResponse,
  decodeLinkResponse,
  decodeLlmCredentialDeleteResponse,
  decodeLlmCredentialGetResponse,
  decodeLlmCredentialPutResponse,
  decodeLlmCredentialVerifyResponse,
  decodeMaterializeProceduralResponse,
  decodeMemoryInspectResponse,
  decodeMemoryListResponse,
  decodeSessionGetResponse,
  decodeMemorySimilarResponse,
  decodeMemoryGetResponse,
  decodeMemoryHistoryResponse,
  decodeMemoryRelatedResponse,
  decodeMemorySupersedeResponse,
  decodeRestoreResponse,
  decodeReextractResponse,
  decodePlanResponse,
  decodePong,
  decodeQueryExplainResponse,
  decodeQueryTraceResponse,
  decodeReasonResponse,
  decodeRecallResponse,
  decodeRelationCreateResponse,
  decodeRelationGetResponse,
  decodeRelationListFromResponse,
  decodeRelationListToResponse,
  decodeRelationSupersedeResponse,
  decodeRelationTombstoneResponse,
  decodeRelationTraverseResponse,
  decodeSchemaDropResponse,
  decodeSchemaGetResponse,
  decodeSchemaListResponse,
  decodeSchemaReplaceResponse,
  decodeSchemaUploadResponse,
  decodeSchemaValidateResponse,
  decodeSessionCreateResponse,
  decodeSessionDeleteResponse,
  decodeSessionListResponse,
  decodeSpaceCreateResponse,
  decodeSpaceDeleteResponse,
  decodeSpaceStateResponse,
  decodeSpaceStatusResponse,
  decodeReceiptLookupResponse,
  decodeSpaceListResponse,
  decodeStatementCreateResponse,
  decodeStatementGetResponse,
  decodeStatementHistoryResponseFrame,
  decodeStatementListResponse,
  decodeStatementResolveConflictResponse,
  decodeStatementRetierResponse,
  decodeStatementRetractResponse,
  decodeStatementSupersedeResponse,
  decodeStatementTombstoneResponse,
  decodeStatementVoidResponse,
  decodeTxnAbortResponse,
  decodeTxnBeginResponse,
  decodeTxnCommitResponse,
  decodeUnlinkResponse,
  type EmbedCredentialDeleteRequest,
  type EmbedCredentialDeleteResponse,
  type EmbedCredentialGetRequest,
  type EmbedCredentialGetResponse,
  type EmbedCredentialPutRequest,
  type EmbedCredentialPutResponse,
  encodeCancelStream,
  encodeEmbedCredentialDelete,
  encodeEmbedCredentialGet,
  encodeEmbedCredentialPut,
  encodeEncode,
  encodeEncodeVectorDirect,
  encodeEntityCreate,
  encodeEntityGet,
  encodeEntityList,
  encodeEntityMerge,
  encodeEntityRename,
  encodeEntityResolve,
  encodeEntityTombstone,
  encodeEntityTypeList,
  encodeEntityUnmerge,
  encodeEntityUpdate,
  encodeExtractorList,
  encodeForget,
  encodeGetCapabilities,
  encodeGraphFetch,
  encodeLink,
  encodeLlmCredentialDelete,
  encodeLlmCredentialGet,
  encodeLlmCredentialPut,
  encodeLlmCredentialVerify,
  encodeMaterializeProcedural,
  encodeMemoryInspect,
  encodeMemoryList,
  encodeSessionGet,
  encodeMemorySimilar,
  encodeMemoryGet,
  encodeMemoryHistory,
  encodeMemoryRelated,
  encodeMemorySupersede,
  encodeRestore,
  encodeReextract,
  encodePing,
  encodePlan,
  encodeQueryExplain,
  encodeQueryTrace,
  encodeReason,
  encodeRecall,
  encodeRelationCreate,
  encodeRelationGet,
  encodeRelationListFrom,
  encodeRelationListTo,
  encodeRelationSupersede,
  encodeRelationTombstone,
  encodeRelationTraverse,
  type EncodeRequest,
  type EncodeResponse,
  encodeSchemaDrop,
  encodeSchemaGet,
  encodeSchemaList,
  encodeSchemaReplace,
  encodeSchemaUpload,
  encodeSchemaValidate,
  encodeSessionCreate,
  encodeSessionDelete,
  encodeSessionList,
  encodeSpaceCreate,
  encodeSpaceDelete,
  encodeSpaceState,
  encodeSpaceStatus,
  encodeReceiptLookup,
  encodeSpaceList,
  encodeStatementCreate,
  encodeStatementGet,
  encodeStatementHistory,
  encodeStatementList,
  encodeStatementReason,
  encodeStatementResolveConflict,
  encodeStatementRetier,
  encodeStatementSupersede,
  encodeStatementVoid,
  encodeTxnAbort,
  encodeTxnBegin,
  encodeTxnCommit,
  encodeUnlink,
  type EncodeVectorDirectRequest,
  type EntityCreateRequest,
  type EntityCreateResponse,
  type EntityGetRequest,
  type EntityGetResponse,
  type EntityListItem,
  type EntityListRequest,
  type EntityListResponseFrame,
  type EntityMergeRequest,
  type EntityMergeResponse,
  type EntityRenameRequest,
  type EntityResolveRequest,
  type EntityResolveResponse,
  type EntityTombstoneRequest,
  type EntityTombstoneResponse,
  type EntityTypeListRequest,
  type EntityTypeListResponseFrame,
  type EntityUnmergeRequest,
  type EntityUnmergeResponse,
  type EntityUpdateRequest,
  type EntityViewResponse,
  type ExtractorListRequest,
  type ExtractorListResponseFrame,
  type ForgetRequest,
  type ForgetResponse,
  type GetCapabilitiesRequest,
  type GetCapabilitiesResponse,
  type GraphEdge,
  type GraphFetchRequest,
  type GraphFetchResponseFrame,
  type GraphNode,
  type HelloCapabilities,
  type HelloPayload,
  type InferenceStep,
  type LinkRequest,
  type LinkResponse,
  type LlmCredentialDeleteRequest,
  type LlmCredentialDeleteResponse,
  type LlmCredentialGetRequest,
  type LlmCredentialGetResponse,
  type LlmCredentialPutRequest,
  type LlmCredentialPutResponse,
  type LlmCredentialVerifyRequest,
  type LlmCredentialVerifyResponse,
  type MaterializeProceduralRequest,
  type MaterializeProceduralResponse,
  type InspectCollection,
  type InspectRows,
  inspectCollectionPage,
  type MemoryInspectRequest,
  type MemoryInspectResponse,
  type MemoryListRequest,
  type SessionGetRequest,
  type MemorySimilarRequest,
  type MemoryGetRequest,
  type MemoryHistoryRequest,
  type MemoryHistoryResponse,
  type MemoryRelatedRequest,
  type MemoryRelatedResponse,
  type MemorySupersedeRequest,
  type MemorySupersedeResponse,
  type RestoreRequest,
  type RestoreResponse,
  type ReextractRequest,
  type ReextractResponse,
  type MemoryListResponse,
  type SessionView,
  type MemorySimilarResponse,
  type MemoryGetResponse,
  type PingRequest,
  type PlanRequest,
  type PlanResponseFrame,
  type PlanStep,
  type PongResponse,
  type QueryExplainRequest,
  type QueryExplainResponse,
  type QueryTraceRequest,
  type QueryTraceResponse,
  type ReasonRequest,
  type ReasonResponseFrame,
  type RecallAnswer,
  type RecallRequest,
  type RecallResponseFrame,
  type RelationCreateRequest,
  type RelationCreateResponse,
  type RelationGetRequest,
  type RelationGetResponse,
  type RelationListFromRequest,
  type RelationListFromResponseFrame,
  type RelationListToRequest,
  type RelationListToResponseFrame,
  type RelationSupersedeRequest,
  type RelationSupersedeResponse,
  type RelationTombstoneRequest,
  type RelationTombstoneResponse,
  type RelationTraverseRequest,
  type RelationTraverseResponseFrame,
  type RelationView,
  type SchemaDropRequest,
  type SchemaDropResponse,
  type SchemaGetRequest,
  type SchemaGetResponse,
  type SchemaListItemWire,
  type SchemaListRequest,
  type SchemaListResponseFrame,
  type SchemaReplaceRequest,
  type SchemaReplaceResponse,
  type SchemaUploadRequest,
  type SchemaUploadResponse,
  type SchemaValidateRequest,
  type SchemaValidateResponse,
  type ServerFeatures,
  type SessionCreateRequest,
  type SessionCreateResponse,
  type SessionDeleteRequest,
  type SessionDeleteResponse,
  type SessionListRequest,
  type SessionListResponse,
  type SpaceCreateRequest,
  type SpaceCreateResponse,
  type SpaceDeleteRequest,
  type SpaceDeleteResponse,
  type SpaceStateRequest,
  type SpaceStateResponse,
  type SpaceStatusFailure,
  type SpaceStatusRequest,
  type SpaceStatusResponse,
  type ReceiptLookupRequest,
  type ReceiptLookupResponse,
  type SpaceListRequest,
  type SpaceListResponse,
  type SpacePermissions,
  type StatementCreateRequest,
  type StatementCreateResponse,
  type StatementGetRequest,
  type StatementGetResponse,
  type StatementHistoryRequest,
  type StatementHistoryResponseFrame,
  type StatementListRequest,
  type StatementListResponseFrame,
  type StatementReasonRequest,
  type StatementResolveConflictRequest,
  type StatementResolveConflictResponse,
  type StatementRetierRequest,
  type StatementRetierResponse,
  type StatementRetractResponse,
  type StatementSupersedeRequest,
  type StatementSupersedeResponse,
  type StatementTombstoneResponse,
  type StatementView,
  type StatementVoidRequest,
  type StatementVoidResponse,
  type SubscribeRequest,
  type TraversalPathWire,
  type TxnAbortRequest,
  type TxnAbortResponse,
  type TxnBeginRequest,
  type TxnBeginResponse,
  type TxnCommitRequest,
  type TxnCommitResponse,
  type UnlinkRequest,
  type UnlinkResponse,
  WaitMode,
} from "./wire/types.js";

/** Default `clientId` advertised in HELLO. */
const DEFAULT_CLIENT_ID = "brain-db-sdk-typescript";

/**
 * Default deadline for an ENCODE that asked to block on derivation
 * ({@link WaitMode.Derived}), as distinct from the flat `requestTimeoutMs`
 * every other verb runs under.
 *
 * A write has two halves. The synchronous half is durable the instant it acks.
 * The asynchronous half — embedding and knowledge-graph extraction — runs
 * afterwards and makes LLM provider round trips, and a
 * derived write is the caller blocking on *that*. Measured against a live
 * server: three derived encodes in isolation took 26.9s end to end (~9s each);
 * under concurrent load a single write's visibility latency ranged 1.9s to
 * 22.5s; and a ten-way concurrent burst put three of the ten past 30s, the
 * slowest at 45.5s. Under the flat 30s default those three failed as a
 * client-side {@link BrainTimeout} that had nothing to do with the server, and
 * a derived write is the only way to get read-your-writes or a populated
 * `trace` — so the correct call was the one that broke.
 *
 * 120s is ~2.5x the slowest write yet observed, which is the headroom a
 * provider hiccup on an already-saturated derivation queue needs. Do NOT fold
 * this back into `requestTimeoutMs`: a read
 * is milliseconds and a derived write is seconds to tens of seconds, and one
 * number raised to cover both leaves every read hanging for two minutes on a
 * dead connection.
 */
export const DEFAULT_DERIVED_WRITE_TIMEOUT_MS = 120_000;

/** Mint a fresh 16-byte identifier. */

/** Root namespace UUID for space-id derivation: the 16 bytes of the ASCII
 * string `"brain-space-root"`. Must match the server's frozen seed. */
const BRAIN_ROOT_NAMESPACE_UUID = new Uint8Array([
  0x6b, 0x72, 0x61, 0x69, 0x6e, 0x2d, 0x73, 0x70, 0x61, 0x63, 0x65, 0x2d, 0x72, 0x6f, 0x6f, 0x74,
]);

/** RFC-4122 name-based UUIDv5 (SHA-1) of `name` under 16-byte `namespace`. */
function uuidV5(namespace: Uint8Array, name: Uint8Array): Uint8Array {
  const h = createHash("sha1");
  h.update(namespace);
  h.update(name);
  const d = new Uint8Array(h.digest()).subarray(0, 16);
  const out = new Uint8Array(d);
  // `noUncheckedIndexedAccess` types every index read as `T | undefined`, so
  // `out[6] & 0x0f` does not compile even though SHA-1 always yields 20 bytes
  // and this slice is always 16. Read through a non-null assertion rather than
  // widening the tsconfig — the length is a property of the digest, not
  // something the type system can see.
  out[6] = (out[6]! & 0x0f) | 0x50; // version 5
  out[8] = (out[8]! & 0x3f) | 0x80; // RFC-4122 variant
  return out;
}

/** Derive the 16-byte storage space id from a structured space string, exactly
 * as the server does at ingress: `UUIDv5(UUIDv5(ROOT, namespace), space)`.
 * Folding the namespace makes equal strings under different namespaces diverge.
 * Clients only ever *send* the space string; this is for the rare cases that
 * need the resolved id locally — e.g. a subscription filter naming the effective
 * space by its resolved id. The seed is frozen and pinned by a golden test on
 * both sides. */
export function deriveSpaceId(namespace: string, space: string): Uint8Array {
  const enc = new TextEncoder();
  const ns = uuidV5(BRAIN_ROOT_NAMESPACE_UUID, enc.encode(namespace));
  return uuidV5(ns, enc.encode(space));
}

/**
 * How the client authenticates after WELCOME. Auth is mandatory: there is no
 * anonymous mode. The credential is the connection's whole identity — the
 * server resolves `(namespace, space, permissions)` from it and refuses any
 * connection it cannot resolve.
 */
export type Auth =
  | { kind: "token"; token: Uint8Array }
  | { kind: "mtls"; certFingerprint: Uint8Array; assertedSubject: string };

function authToWire(auth: Auth): { method: AuthMethod; credentials: AuthCredentials } {
  switch (auth.kind) {
    case "token":
      return { method: AuthMethod.Token, credentials: { kind: "Token", token: auth.token } };
    case "mtls":
      return {
        method: AuthMethod.Mtls,
        credentials: {
          kind: "Mtls",
          certFingerprint: auth.certFingerprint,
          assertedSubject: auth.assertedSubject,
        },
      };
  }
}

/**
 * Connection configuration. `auth` is mandatory — the credential is the
 * connection's identity; the server assigns the agent and namespace. Every
 * other field has a local/dev-friendly default.
 */
export interface ClientConfig {
  /** Retry policy for native overload refusals. */
  retry?: Partial<import("./retry.js").RetryPolicy>;
  /** How to authenticate after WELCOME. Mandatory: a connection with no
   * credential cannot exist. */
  auth: Auth;
  /** Enable TLS with system trust verification; `ca` adds a trusted PEM root. */
  tls?: { ca?: string | undefined; servername?: string | undefined } | undefined;
  clientId?: string;
  capabilities?: HelloCapabilities;
  /** Deadline for the TCP connect. Omit to wait indefinitely. */
  connectTimeoutMs?: number;
  /** Per-response read deadline. Omit to wait indefinitely. */
  requestTimeoutMs?: number;
  /** Deadline for a derived ENCODE only — the one verb that waits on the
   * asynchronous half of a write. Everything else keeps `requestTimeoutMs`;
   * see {@link DEFAULT_DERIVED_WRITE_TIMEOUT_MS} for the measurements behind
   * the default. */
  derivedWriteTimeoutMs?: number;
}

interface ResolvedConfig {
  clientId: string;
  capabilities: HelloCapabilities;
  auth: Auth;
  tls: ClientConfig["tls"];
  connectTimeoutMs: number | undefined;
  requestTimeoutMs: number | undefined;
  derivedWriteTimeoutMs: number | undefined;
}

function withDefaults(config: ClientConfig): ResolvedConfig {
  return {
    clientId: config.clientId ?? DEFAULT_CLIENT_ID,
    capabilities: config.capabilities ?? {
      streaming: true,
    },
    auth: config.auth,
    tls: config.tls,
    connectTimeoutMs: config.connectTimeoutMs ?? 10_000,
    requestTimeoutMs: config.requestTimeoutMs ?? 30_000,
    derivedWriteTimeoutMs: config.derivedWriteTimeoutMs ?? DEFAULT_DERIVED_WRITE_TIMEOUT_MS,
  };
}

/** The connection grant the server issued at handshake time. */
export interface ConnectionInfo {
  /** 16-byte resolved space id the server assigned to this connection. */
  spaceId: Uint8Array;
  /** The name the key binds its space by — the string `spaceId` derives from
   * in `namespace`, which a delegated request names as `act_as.space` for the
   * same space. `null` for a key minted by storage id. */
  spaceName: string | null;
  serverId: string;
  /** 16-byte connection id the server minted for this handshake. */
  connectionId: Uint8Array;
  boundShardId: number;
  permissions: SpacePermissions;
  /** Owning tenant the server bound this connection to (server-derived from
   * auth). Empty when the connection resolves to the reserved `brain` system
   * namespace. Read-only — the client never sends a namespace. */
  namespace: string;
  serverFeatures: ServerFeatures;
}

async function connectWire(host: string, port: number, config: ClientConfig) {
  const cfg = withDefaults(config);
  const hello: HelloPayload = {
    clientId: cfg.clientId,
    protocolVersion: 1,
    capabilities: cfg.capabilities,
  };
  const { method, credentials } = authToWire(cfg.auth);
  const auth: AuthPayload = { method, credentials };

  const { conn, outcome } = await MuxConnection.connect(host, port, hello, auth, {
    connectTimeoutMs: cfg.connectTimeoutMs,
    requestTimeoutMs: cfg.requestTimeoutMs,
    retry: config.retry,
    tls: cfg.tls,
  });
  const { welcome, authOk } = outcome;
  const connection: ConnectionInfo = {
    spaceId: authOk.spaceId,
    spaceName: authOk.spaceName,
    serverId: welcome.serverId,
    connectionId: welcome.connectionId,
    boundShardId: authOk.boundShardId,
    permissions: authOk.permissions,
    namespace: authOk.namespace,
    serverFeatures: welcome.serverFeatures,
  };
  return { conn, connection, derivedWriteTimeoutMs: cfg.derivedWriteTimeoutMs };
}

export interface WaitSettledOptions extends CallOptions {
  timeoutMs: number;
  acceptedWriteLsn?: bigint;
  signal?: AbortSignal;
}

/** A permanently failed write blocks the requested settlement frontier. */
export class SettlementFailed extends BrainError {
  constructor(
    public readonly targetLsn: bigint,
    public readonly failure: SpaceStatusFailure,
  ) {
    super(
      `write ${failure.writeLsn} member ${failure.member} failed settlement for target ${targetLsn}`,
    );
    this.name = "SettlementFailed";
  }
}

export class SettlementCancelled extends BrainError {
  constructor(public override readonly cause: unknown) {
    super("settlement wait cancelled");
    this.name = "SettlementCancelled";
  }
}

/**
 * A connected, handshaken Brain client over a multiplexed connection. Verb
 * calls are concurrency-safe: many can be in flight at once over the one
 * connection.
 */
export class BrainClient {
  private constructor(
    private readonly conn: MuxConnection,
    public readonly connection: ConnectionInfo,
    /** Deadline a {@link WaitMode.Derived} ENCODE runs under, carried from the
     * config so {@link encode} can apply it per request. */
    private readonly derivedWriteTimeoutMs: number | undefined,
  ) {}

  /**
   * Connect to `host:port`, run the handshake, and resolve the bound client.
   * The `auth` credential in `config` is mandatory — the server resolves the
   * connection's identity (agent, namespace, permissions) from it.
   */
  static async connect(host: string, port: number, config: ClientConfig): Promise<BrainClient> {
    const { conn, connection, derivedWriteTimeoutMs } = await connectWire(host, port, config);
    return new BrainClient(conn, connection, derivedWriteTimeoutMs);
  }

  /** The resolved space id this connection acts as, as the server assigned it. */
  get spaceId(): Uint8Array {
    return this.connection.spaceId;
  }

  /**
   * The owning tenant the server bound this connection to (server-derived from
   * auth). Empty string means the reserved `brain` system namespace. Read-only
   * — the client never sends a namespace.
   */
  get namespace(): string {
    return this.connection.namespace;
  }

  /** Whether this connection is dead and should be replaced. */
  get isClosed(): boolean {
    return this.conn.isClosed;
  }

  /**
   * Store an utterance and optional source context (ENCODE). Build the request
   * by hand or with {@link EncodeBuilder}.
   * Brain assigns the ingestion time returned as `ingestedAt`.
   *
   * The acknowledgement means the write is durable and its memory is readable
   * by text at once. Its meaning (vector similarity), similarity and temporal
   * links, and extracted facts follow: `pendingStages` lists that work and
   * `processingLag` counts the space's memories still queued for it. To read
   * the write fully settled, send it with {@link WaitMode.Derived}, wait until
   * SPACE_STATUS `settledThroughLsn` reaches the acknowledged `lsn`
   * ({@link waitSettled}), or follow its stages on SUBSCRIBE.
   *
   * A space whose processing lag stays above its budget refuses the write with
   * `Overloaded` and `retryAfterMs`. A write carrying an idempotency key is
   * retried no sooner than that hint, within the retry budget.
   *
   * A request built with {@link WaitMode.Derived} blocks on the asynchronous
   * half of the write and runs under `derivedWriteTimeoutMs` instead of the
   * flat `requestTimeoutMs`; see {@link encodeTimeoutMs}.
   */
  async encode(
    request: EncodeRequest,
    options: CallOptions = {},
  ): Promise<Answered<EncodeResponse>> {
    const frame = await this.conn.requestOne(
      Opcode.EncodeReq,
      encodeRequest(Opcode.EncodeReq, encodeEncode(request), options),
      this.encodeTimeoutMs(request),
    );
    if (frame.opcode !== Opcode.EncodeResp) {
      throw new ProtocolError(
        `expected ENCODE_RESP (0x${Opcode.EncodeResp.toString(16)}), got ` +
          `0x${frame.opcode.toString(16)}`,
      );
    }
    return decodeAnswered(frame.payload, decodeEncodeResponse);
  }

  /**
   * Write a pre-computed embedding directly (ENCODE_VECTOR_DIRECT), bypassing
   * the server's embedding model. The CBOR map carries the same source context
   * as ENCODE, and Brain assigns the ingestion time.
   * The vector follows in the trailing raw f32 section of the frame.
   */
  async encodeVectorDirect(
    request: EncodeVectorDirectRequest,
    options: CallOptions = {},
  ): Promise<Answered<EncodeResponse>> {
    const frame = await this.conn.requestOne(
      Opcode.EncodeVectorDirectReq,
      encodeRequest(Opcode.EncodeVectorDirectReq, encodeEncodeVectorDirect(request), options),
    );
    this.expect(frame.opcode, Opcode.EncodeVectorDirectResp, "ENCODE_VECTOR_DIRECT_RESP");
    return decodeAnswered(frame.payload, decodeEncodeResponse);
  }

  /**
   * Retrieve the answer for a cue. RECALL streams one or more `RECALL_RESP`
   * frames terminated by EOS; this drains them into one {@link RecallAnswer}.
   *
   * The shape and the claims are decided by a cell-index lookup before
   * retrieval runs, so every frame of one recall carries them identically and
   * taking the last frame's is taking them all. `memories` is concatenated
   * across every frame in order, including source creation time and any
   * promoting assertion. For the raw streamed frames (cumulative
   * counts, `estimatedRemaining`, the empty reason), use
   * {@link recallFrames}.
   */
  async recall(request: RecallRequest, options: CallOptions = {}): Promise<Answered<RecallAnswer>> {
    const answer = await this.recallFrames(request, options);
    const frames = answer.value;
    const last = frames[frames.length - 1];
    return {
      ...answer,
      value: {
        // A server that sent nothing said nothing about the shape, and
        // `Passages` is what an undeclared want resolves to.
        shape: last ? last.shape : AnswerShapeWire.Passages,
        claims: last ? last.claims : [],
        memories: frames.flatMap((f) => f.memories),
        eventResult: last?.eventResult ?? null,
        settledThroughLsn: last ? last.settledThroughLsn : 0n,
        acceptedWriteLsn: last ? last.acceptedWriteLsn : 0n,
      },
    };
  }

  /**
   * Retrieve memories by cue, returning each decoded `RECALL_RESP` frame as
   * streamed (preserving `isFinal` / `cumulativeCount` / `estimatedRemaining`).
   * The last frame carries the EOS flag.
   */
  async recallFrames(
    request: RecallRequest,
    options: CallOptions = {},
  ): Promise<Answered<RecallResponseFrame[]>> {
    return this.streamed(
      Opcode.RecallReq,
      Opcode.RecallResp,
      "RECALL_RESP",
      encodeRecall(request),
      decodeRecallResponse,
      options,
    );
  }

  /**
   * Read one MEMORY_LIST page of the caller's `(namespace, space)` memories,
   * including source creation and Brain ingestion times. Continue with
   * `nextCursor` even when `items` is empty.
   */
  async memoryList(
    request: MemoryListRequest,
    options: CallOptions = {},
  ): Promise<Answered<MemoryListResponse>> {
    const frame = await this.conn.requestOne(
      Opcode.MemoryListReq,
      encodeRequest(Opcode.MemoryListReq, encodeMemoryList(request), options),
    );
    this.expect(frame.opcode, Opcode.MemoryListResp, "MEMORY_LIST_RESP");
    return decodeAnswered(frame.payload, decodeMemoryListResponse);
  }

  /** Read one memory and its durable pipeline. */
  async memoryGet(
    request: MemoryGetRequest,
    options: CallOptions = {},
  ): Promise<Answered<MemoryGetResponse>> {
    const frame = await this.conn.requestOne(
      Opcode.MemoryGetReq,
      encodeRequest(Opcode.MemoryGetReq, encodeMemoryGet(request), options),
    );
    this.expect(frame.opcode, Opcode.MemoryGetResp, "MEMORY_GET_RESP");
    return decodeAnswered(frame.payload, decodeMemoryGetResponse);
  }

  /** Read one chronological page of memory changes. */
  async memoryHistory(
    request: MemoryHistoryRequest,
    options: CallOptions = {},
  ): Promise<Answered<MemoryHistoryResponse>> {
    const frame = await this.conn.requestOne(
      Opcode.MemoryHistoryReq,
      encodeRequest(Opcode.MemoryHistoryReq, encodeMemoryHistory(request), options),
    );
    this.expect(frame.opcode, Opcode.MemoryHistoryResp, "MEMORY_HISTORY_RESP");
    return decodeAnswered(frame.payload, decodeMemoryHistoryResponse);
  }

  /** Read related memories grouped by how they are connected. */
  async memoryRelated(
    request: MemoryRelatedRequest,
    options: CallOptions = {},
  ): Promise<Answered<MemoryRelatedResponse>> {
    const frame = await this.conn.requestOne(
      Opcode.MemoryRelatedReq,
      encodeRequest(Opcode.MemoryRelatedReq, encodeMemoryRelated(request), options),
    );
    this.expect(frame.opcode, Opcode.MemoryRelatedResp, "MEMORY_RELATED_RESP");
    return decodeAnswered(frame.payload, decodeMemoryRelatedResponse);
  }

  /** Replace a memory in the effective space. */
  async memorySupersede(
    request: MemorySupersedeRequest,
    options: CallOptions = {},
  ): Promise<Answered<MemorySupersedeResponse>> {
    const frame = await this.conn.requestOne(
      Opcode.MemorySupersedeReq,
      encodeRequest(Opcode.MemorySupersedeReq, encodeMemorySupersede(request), options),
    );
    this.expect(frame.opcode, Opcode.MemorySupersedeResp, "MEMORY_SUPERSEDE_RESP");
    return decodeAnswered(frame.payload, decodeMemorySupersedeResponse);
  }

  /** Restore a soft-forgotten memory within its restore window. */
  async restore(
    request: RestoreRequest,
    options: CallOptions = {},
  ): Promise<Answered<RestoreResponse>> {
    const frame = await this.conn.requestOne(
      Opcode.RestoreReq,
      encodeRequest(Opcode.RestoreReq, encodeRestore(request), options),
    );
    this.expect(frame.opcode, Opcode.RestoreResp, "RESTORE_RESP");
    return decodeAnswered(frame.payload, decodeRestoreResponse);
  }

  /** Queue extraction and report the outcome for this memory. */
  async reextract(
    request: ReextractRequest,
    options: CallOptions = {},
  ): Promise<Answered<ReextractResponse>> {
    const frame = await this.conn.requestOne(
      Opcode.ReextractReq,
      encodeRequest(Opcode.ReextractReq, encodeReextract(request), options),
    );
    this.expect(frame.opcode, Opcode.ReextractResp, "REEXTRACT_RESP");
    return decodeAnswered(frame.payload, decodeReextractResponse);
  }

  /** Find current memories similar to this memory's stored embedding. */
  async memorySimilar(
    request: MemorySimilarRequest,
    options: CallOptions = {},
  ): Promise<Answered<MemorySimilarResponse>> {
    const frame = await this.conn.requestOne(
      Opcode.MemorySimilarReq,
      encodeRequest(Opcode.MemorySimilarReq, encodeMemorySimilar(request), options),
    );
    this.expect(frame.opcode, Opcode.MemorySimilarResp, "MEMORY_SIMILAR_RESP");
    return decodeAnswered(frame.payload, decodeMemorySimilarResponse);
  }

  /**
   * Read the available anatomy sections for one memory. Set `trace` to include
   * the stored source context, bounded assertion rows, and derivation receipt.
   */
  async memoryInspect(
    request: MemoryInspectRequest,
    options: CallOptions = {},
  ): Promise<Answered<MemoryInspectResponse>> {
    const frame = await this.conn.requestOne(
      Opcode.MemoryInspectReq,
      encodeRequest(Opcode.MemoryInspectReq, encodeMemoryInspect(request), options),
    );
    this.expect(frame.opcode, Opcode.MemoryInspectResp, "MEMORY_INSPECT_RESP");
    return decodeAnswered(frame.payload, decodeMemoryInspectResponse);
  }

  /** Read every row of the selected traced collection from its first page. */
  async memoryInspectAll<K extends InspectCollection>(
    request: MemoryInspectRequest,
    collection: K,
    options?: CallOptions,
  ): Promise<InspectRows[K][]> {
    if (Object.keys(request.cursors ?? {}).length > 0) {
      throw new ProtocolError("inspect read-all requires the first page");
    }
    const pageRequest = { ...request, trace: true };
    const rows: InspectRows[K][] = [];
    const seen = new Set<string>();
    let total: number | undefined;
    for (;;) {
      const { value } = await this.memoryInspect(pageRequest, options);
      if (value.memoryId !== request.memoryId) throw new ProtocolError("inspect returned another memory");
      const page = inspectCollectionPage(value.assertionInspect, collection);
      if (page === undefined) {
        if (total === undefined) return rows;
        throw new ProtocolError("inspect collection disappeared during paging");
      }
      total ??= page.total;
      const count = rows.length + page.rows.length;
      const next = page.next;
      const cursor = next === undefined ? "" : Buffer.from(next).toString("hex");
      if (page.total !== total ||
        (next === undefined ? count !== total : !page.rows.length || count >= total || seen.has(cursor))) {
        throw new ProtocolError("inspect page made no progress or changed its total");
      }
      rows.push(...page.rows);
      if (next === undefined) return rows;
      seen.add(cursor);
      pageRequest.cursors = { [collection]: next };
    }
  }


  /**
   * Provision the caller's effective space (SPACE_CREATE), creating its
   * namespace too when that is new. Every read and write in a space is refused
   * until this has run, with `InvalidArgument` (`0x0040`) "space not found" —
   * see {@link isSpaceNotFound}. Idempotent: a create for an existing space
   * returns the existing row with `created = false`.
   */
  async createSpace(
    request: SpaceCreateRequest,
    options: CallOptions = {},
  ): Promise<Answered<SpaceCreateResponse>> {
    const frame = await this.conn.requestOne(
      Opcode.SpaceCreateReq,
      encodeRequest(Opcode.SpaceCreateReq, encodeSpaceCreate(request), options),
    );
    this.expect(frame.opcode, Opcode.SpaceCreateResp, "SPACE_CREATE_RESP");
    return decodeAnswered(frame.payload, decodeSpaceCreateResponse);
  }

  /**
   * List the caller's namespace's spaces (SPACE_LIST). `crossShardComplete` is
   * `false` while the listing covers only the caller shard — treat it as a
   * partial result.
   */
  async listSpaces(
    request: SpaceListRequest,
    options: CallOptions = {},
  ): Promise<Answered<SpaceListResponse>> {
    const frame = await this.conn.requestOne(
      Opcode.SpaceListReq,
      encodeRequest(Opcode.SpaceListReq, encodeSpaceList(request), options),
    );
    this.expect(frame.opcode, Opcode.SpaceListResp, "SPACE_LIST_RESP");
    return decodeAnswered(frame.payload, decodeSpaceListResponse);
  }

  /**
   * GDPR-erase the caller's effective space (SPACE_DELETE): remove every row
   * under `(namespace, space)`. Hard and immediate.
   */
  async deleteSpace(
    request: SpaceDeleteRequest,
    options: CallOptions = {},
  ): Promise<Answered<SpaceDeleteResponse>> {
    const frame = await this.conn.requestOne(
      Opcode.SpaceDeleteReq,
      encodeRequest(Opcode.SpaceDeleteReq, encodeSpaceDelete(request), options),
    );
    this.expect(frame.opcode, Opcode.SpaceDeleteResp, "SPACE_DELETE_RESP");
    return decodeAnswered(frame.payload, decodeSpaceDeleteResponse);
  }

  /**
   * Read the caller's effective space's live counts and stored bytes
   * (SPACE_STATE). A statistic the engine cannot report exactly is unknown
   * with a reason, never zero.
   */
  async spaceState(
    request: SpaceStateRequest = {},
    options: CallOptions = {},
  ): Promise<Answered<SpaceStateResponse>> {
    const frame = await this.conn.requestOne(
      Opcode.SpaceStateReq,
      encodeRequest(Opcode.SpaceStateReq, encodeSpaceState(request), options),
    );
    this.expect(frame.opcode, Opcode.SpaceStateResp, "SPACE_STATE_RESP");
    return decodeAnswered(frame.payload, decodeSpaceStateResponse);
  }

  /** Read the write frontier and schema re-derivation progress for the exact space. */
  async spaceStatus(
    request: SpaceStatusRequest = {},
    options: CallOptions & { signal?: AbortSignal } = {},
  ): Promise<Answered<SpaceStatusResponse>> {
    const payload = encodeRequest(Opcode.SpaceStatusReq, encodeSpaceStatus(request), options);
    try {
      const frame = await this.conn.requestOne(
        Opcode.SpaceStatusReq,
        payload,
        undefined,
        options.signal,
      );
      this.expect(frame.opcode, Opcode.SpaceStatusResp, "SPACE_STATUS_RESP");
      return decodeAnswered(frame.payload, decodeSpaceStatusResponse);
    } catch (err) {
      if (err instanceof CborError) throw new ProtocolError(err.message, { cause: err });
      throw err;
    }
  }

  /** Wait for the requested write frontier, or capture the first accepted write watermark. */
  async waitSettled(
    request: SpaceStatusRequest,
    options: WaitSettledOptions,
  ): Promise<Answered<SpaceStatusResponse>> {
    const { timeoutMs, acceptedWriteLsn, signal, ...callOptions } = options;
    if (!Number.isFinite(timeoutMs) || timeoutMs < 0) {
      throw new RangeError("timeoutMs must be finite and nonnegative");
    }
    if (
      acceptedWriteLsn !== undefined &&
      (acceptedWriteLsn < 0n || acceptedWriteLsn > 0xffff_ffff_ffff_ffffn)
    ) {
      throw new RangeError("acceptedWriteLsn must be a u64");
    }

    const deadline = performance.now() + timeoutMs;
    const controller = new AbortController();
    const cancel = () => controller.abort(new SettlementCancelled(signal?.reason));
    const timeout = () => controller.abort(new BrainTimeout(timeoutMs));
    let timer: ReturnType<typeof setTimeout> | undefined;
    const scheduleDeadline = () => {
      const remaining = deadline - performance.now();
      if (remaining <= 0) {
        timeout();
      } else {
        timer = setTimeout(scheduleDeadline, Math.min(Math.ceil(remaining), 0x7fff_ffff));
      }
    };
    const remainingTime = () => {
      const remaining = deadline - performance.now();
      if (remaining <= 0) timeout();
      controller.signal.throwIfAborted();
      return remaining;
    };

    signal?.addEventListener("abort", cancel, { once: true });
    if (signal?.aborted) cancel();
    scheduleDeadline();
    try {
      let target = acceptedWriteLsn;
      let backoff = 25;
      for (;;) {
        remainingTime();
        try {
          const answer = await this.spaceStatus(request, {
            ...callOptions,
            signal: controller.signal,
          });
          remainingTime();
          const status = answer.value;
          target ??= status.acceptedWriteLsn;
          if (status.firstFailure !== null && status.firstFailure.writeLsn <= target) {
            throw new SettlementFailed(target, status.firstFailure);
          }
          if (status.settledThroughLsn >= target) return answer;
        } catch (err) {
          controller.signal.throwIfAborted();
          const transient =
            err instanceof BrainTimeout ||
            err instanceof ConnectionClosed ||
            err instanceof TransportError ||
            (err instanceof ServerError && err.code === Number(admin.WireErrorCode.Overloaded));
          if (!transient) throw err;
        }
        await delay(Math.min(backoff, remainingTime()), undefined, { signal: controller.signal });
        backoff = Math.min(backoff * 2, 1000);
      }
    } catch (err) {
      controller.signal.throwIfAborted();
      throw err;
    } finally {
      clearTimeout(timer);
      signal?.removeEventListener("abort", cancel);
    }
  }

  /** Recover an operation's receipt by idempotency key or server request id
   * (RECEIPT_LOOKUP). */
  async receiptLookup(
    request: ReceiptLookupRequest,
    options: CallOptions = {},
  ): Promise<Answered<ReceiptLookupResponse>> {
    const frame = await this.conn.requestOne(
      Opcode.ReceiptLookupReq,
      encodeRequest(Opcode.ReceiptLookupReq, encodeReceiptLookup(request), options),
    );
    this.expect(frame.opcode, Opcode.ReceiptLookupResp, "RECEIPT_LOOKUP_RESP");
    return decodeAnswered(frame.payload, decodeReceiptLookupResponse);
  }

  /**
   * Provision a session under the caller's effective space (SESSION_CREATE).
   * Idempotent: a create for an existing session returns the existing row with
   * `created = false`.
   */
  async createSession(
    request: SessionCreateRequest,
    options: CallOptions = {},
  ): Promise<Answered<SessionCreateResponse>> {
    const frame = await this.conn.requestOne(
      Opcode.SessionCreateReq,
      encodeRequest(Opcode.SessionCreateReq, encodeSessionCreate(request), options),
    );
    this.expect(frame.opcode, Opcode.SessionCreateResp, "SESSION_CREATE_RESP");
    return decodeAnswered(frame.payload, decodeSessionCreateResponse);
  }

  /**
   * List one `(namespace, space)`'s sessions newest-first (SESSION_LIST).
   * A first-class end-user feature for enumerating a space's conversations/runs.
   */
  async listSessions(
    request: SessionListRequest,
    options: CallOptions = {},
  ): Promise<Answered<SessionListResponse>> {
    const frame = await this.conn.requestOne(
      Opcode.SessionListReq,
      encodeRequest(Opcode.SessionListReq, encodeSessionList(request), options),
    );
    this.expect(frame.opcode, Opcode.SessionListResp, "SESSION_LIST_RESP");
    return decodeAnswered(frame.payload, decodeSessionListResponse);
  }

  /** Read one session in the effective space. */
  async sessionGet(
    request: SessionGetRequest,
    options: CallOptions = {},
  ): Promise<Answered<SessionView>> {
    const frame = await this.conn.requestOne(
      Opcode.SessionGetReq,
      encodeRequest(Opcode.SessionGetReq, encodeSessionGet(request), options),
    );
    this.expect(frame.opcode, Opcode.SessionGetResp, "SESSION_GET_RESP");
    return decodeAnswered(frame.payload, decodeSessionGetResponse);
  }

  /**
   * Remove a session's memories + graph rows (SESSION_DELETE). Defaults to soft
   * (7-day grace); set `hard = true` to zero immediately. The default session
   * (`sessionId = 0`) is non-deletable.
   */
  async deleteSession(
    request: SessionDeleteRequest,
    options: CallOptions = {},
  ): Promise<Answered<SessionDeleteResponse>> {
    const frame = await this.conn.requestOne(
      Opcode.SessionDeleteReq,
      encodeRequest(Opcode.SessionDeleteReq, encodeSessionDelete(request), options),
    );
    this.expect(frame.opcode, Opcode.SessionDeleteResp, "SESSION_DELETE_RESP");
    return decodeAnswered(frame.payload, decodeSessionDeleteResponse);
  }

  /**
   * Export the caller's typed graph (GRAPH_FETCH), flattening every streamed
   * frame's nodes + edges into two ordered lists. Nodes/edges may repeat across
   * pages (completeness, not disjointness) — dedup by id if needed. For the raw
   * streamed frames (cursors, `isFinal`), use {@link graphFetchFrames}.
   */
  async graphFetch(
    request: GraphFetchRequest,
    options: CallOptions = {},
  ): Promise<Answered<{ nodes: GraphNode[]; edges: GraphEdge[] }>> {
    const answer = await this.graphFetchFrames(request, options);
    const frames = answer.value;
    return {
      ...answer,
      value: {
        nodes: frames.flatMap((f) => f.nodes),
        edges: frames.flatMap((f) => f.edges),
      },
    };
  }

  /**
   * Export the typed graph, returning each decoded GRAPH_FETCH_RESP frame as
   * streamed (preserving `nextCursor` / `isFinal`).
   */
  async graphFetchFrames(
    request: GraphFetchRequest,
    options: CallOptions = {},
  ): Promise<Answered<GraphFetchResponseFrame[]>> {
    return this.streamed(
      Opcode.GraphFetchReq,
      Opcode.GraphFetchResp,
      "GRAPH_FETCH_RESP",
      encodeGraphFetch(request),
      decodeGraphFetchResponse,
      options,
    );
  }

  /** Forget a memory (soft tombstone or hard zeroing, per the request). */
  async forget(
    request: ForgetRequest,
    options: CallOptions = {},
  ): Promise<Answered<ForgetResponse>> {
    const frame = await this.conn.requestOne(
      Opcode.ForgetReq,
      encodeRequest(Opcode.ForgetReq, encodeForget(request), options),
    );
    if (frame.opcode !== Opcode.ForgetResp) {
      throw new ProtocolError(
        `expected FORGET_RESP (0x${Opcode.ForgetResp.toString(16)}), got ` +
          `0x${frame.opcode.toString(16)}`,
      );
    }
    return decodeAnswered(frame.payload, decodeForgetResponse);
  }

  /**
   * Create a typed entity (ENTITY_CREATE). Idempotent on the name: when the
   * space already holds an entity with this name, the response carries that
   * entity's existing id rather than a conflict.
   */
  async createEntity(
    request: EntityCreateRequest,
    options: CallOptions = {},
  ): Promise<Answered<EntityCreateResponse>> {
    const frame = await this.conn.requestOne(
      Opcode.EntityCreateReq,
      encodeRequest(Opcode.EntityCreateReq, encodeEntityCreate(request), options),
    );
    this.expect(frame.opcode, Opcode.EntityCreateResp, "ENTITY_CREATE_RESP");
    return decodeAnswered(frame.payload, decodeEntityCreateResponse);
  }

  /**
   * Create a statement (STATEMENT_CREATE). The response reports any
   * auto-superseded prior statement and the supersession chain root.
   */
  async createStatement(
    request: StatementCreateRequest,
    options: CallOptions = {},
  ): Promise<Answered<StatementCreateResponse>> {
    const frame = await this.conn.requestOne(
      Opcode.StatementCreateReq,
      encodeRequest(Opcode.StatementCreateReq, encodeStatementCreate(request), options),
    );
    this.expect(frame.opcode, Opcode.StatementCreateResp, "STATEMENT_CREATE_RESP");
    return decodeAnswered(frame.payload, decodeStatementCreateResponse);
  }

  /**
   * Replace an entity's name, aliases, and attributes (ENTITY_UPDATE).
   *
   * Refused on a created space with wire code `ExactSpaceUnsupported` (`0x004E`).
   * See {@link isUnsupportedOnExactSpace}.
   */
  async updateEntity(
    request: EntityUpdateRequest,
    options: CallOptions = {},
  ): Promise<Answered<EntityViewResponse>> {
    const frame = await this.conn.requestOne(
      Opcode.EntityUpdateReq,
      encodeRequest(Opcode.EntityUpdateReq, encodeEntityUpdate(request), options),
    );
    this.expect(frame.opcode, Opcode.EntityUpdateResp, "ENTITY_UPDATE_RESP");
    return decodeAnswered(frame.payload, decodeEntityViewResponse);
  }

  /**
   * Rename an entity, optionally keeping the old name as an alias (ENTITY_RENAME).
   *
   * Refused on a created space with wire code `ExactSpaceUnsupported` (`0x004E`).
   * See {@link isUnsupportedOnExactSpace}.
   */
  async renameEntity(
    request: EntityRenameRequest,
    options: CallOptions = {},
  ): Promise<Answered<EntityViewResponse>> {
    const frame = await this.conn.requestOne(
      Opcode.EntityRenameReq,
      encodeRequest(Opcode.EntityRenameReq, encodeEntityRename(request), options),
    );
    this.expect(frame.opcode, Opcode.EntityRenameResp, "ENTITY_RENAME_RESP");
    return decodeAnswered(frame.payload, decodeEntityViewResponse);
  }

  /**
   * Merge two entities that are the same real-world thing (ENTITY_MERGE).
   * Reversible within the returned grace window via {@link unmergeEntity}.
   *
   * Refused on a created space with wire code `ExactSpaceUnsupported` (`0x004E`).
   * See {@link isUnsupportedOnExactSpace}.
   */
  async mergeEntities(
    request: EntityMergeRequest,
    options: CallOptions = {},
  ): Promise<Answered<EntityMergeResponse>> {
    const frame = await this.conn.requestOne(
      Opcode.EntityMergeReq,
      encodeRequest(Opcode.EntityMergeReq, encodeEntityMerge(request), options),
    );
    this.expect(frame.opcode, Opcode.EntityMergeResp, "ENTITY_MERGE_RESP");
    return decodeAnswered(frame.payload, decodeEntityMergeResponse);
  }

  /**
   * Undo a merge within its grace window (ENTITY_UNMERGE).
   *
   * Refused on a created space with wire code `ExactSpaceUnsupported` (`0x004E`).
   * See {@link isUnsupportedOnExactSpace}.
   */
  async unmergeEntity(
    request: EntityUnmergeRequest,
    options: CallOptions = {},
  ): Promise<Answered<EntityUnmergeResponse>> {
    const frame = await this.conn.requestOne(
      Opcode.EntityUnmergeReq,
      encodeRequest(Opcode.EntityUnmergeReq, encodeEntityUnmerge(request), options),
    );
    this.expect(frame.opcode, Opcode.EntityUnmergeResp, "ENTITY_UNMERGE_RESP");
    return decodeAnswered(frame.payload, decodeEntityUnmergeResponse);
  }

  /**
   * Retire an entity with an audit reason (ENTITY_TOMBSTONE). Soft: the row
   * survives but drops out of resolution and traversal.
   *
   * Refused on a created space with wire code `ExactSpaceUnsupported` (`0x004E`).
   * See {@link isUnsupportedOnExactSpace}.
   */
  async tombstoneEntity(
    request: EntityTombstoneRequest,
    options: CallOptions = {},
  ): Promise<Answered<EntityTombstoneResponse>> {
    const frame = await this.conn.requestOne(
      Opcode.EntityTombstoneReq,
      encodeRequest(Opcode.EntityTombstoneReq, encodeEntityTombstone(request), options),
    );
    this.expect(frame.opcode, Opcode.EntityTombstoneResp, "ENTITY_TOMBSTONE_RESP");
    return decodeAnswered(frame.payload, decodeEntityTombstoneResponse);
  }

  /**
   * Replace a statement with a revised one (STATEMENT_SUPERSEDE), keeping both
   * on the same chain so history is preserved.
   *
   * Refused on a created space with wire code `ExactSpaceUnsupported` (`0x004E`).
   * See {@link isUnsupportedOnExactSpace}.
   */
  async supersedeStatement(
    request: StatementSupersedeRequest,
    options: CallOptions = {},
  ): Promise<Answered<StatementSupersedeResponse>> {
    const frame = await this.conn.requestOne(
      Opcode.StatementSupersedeReq,
      encodeRequest(Opcode.StatementSupersedeReq, encodeStatementSupersede(request), options),
    );
    this.expect(frame.opcode, Opcode.StatementSupersedeResp, "STATEMENT_SUPERSEDE_RESP");
    return decodeAnswered(frame.payload, decodeStatementSupersedeResponse);
  }

  /**
   * Retire a statement with a coded reason (STATEMENT_TOMBSTONE). Recoverable.
   *
   * Refused on a created space with wire code `ExactSpaceUnsupported` (`0x004E`).
   * See {@link isUnsupportedOnExactSpace}.
   */
  async tombstoneStatement(
    request: StatementReasonRequest,
    options: CallOptions = {},
  ): Promise<Answered<StatementTombstoneResponse>> {
    const frame = await this.conn.requestOne(
      Opcode.StatementTombstoneReq,
      encodeRequest(Opcode.StatementTombstoneReq, encodeStatementReason(request), options),
    );
    this.expect(frame.opcode, Opcode.StatementTombstoneResp, "STATEMENT_TOMBSTONE_RESP");
    return decodeAnswered(frame.payload, decodeStatementTombstoneResponse);
  }

  /**
   * Assert a statement was wrong (STATEMENT_RETRACT). Unlike a tombstone,
   * retraction schedules a hard-zero so a genuine mistake gets scrubbed.
   *
   * Refused on a created space with wire code `ExactSpaceUnsupported` (`0x004E`).
   * See {@link isUnsupportedOnExactSpace}.
   * There a claim is corrected by writing a new memory or creating a new
   * statement.
   */
  async retractStatement(
    request: StatementReasonRequest,
    options: CallOptions = {},
  ): Promise<Answered<StatementRetractResponse>> {
    const frame = await this.conn.requestOne(
      Opcode.StatementRetractReq,
      encodeRequest(Opcode.StatementRetractReq, encodeStatementReason(request), options),
    );
    this.expect(frame.opcode, Opcode.StatementRetractResp, "STATEMENT_RETRACT_RESP");
    return decodeAnswered(frame.payload, decodeStatementRetractResponse);
  }

  /**
   * Close a contested cell in favour of one claim (STATEMENT_RESOLVE_CONFLICT).
   *
   * Every other contesting claim is superseded by the survivor and the
   * survivor returns to current. Brain never picks a winner on its own, so a
   * cell stays contested — and reads keep seeing the disagreement — until a
   * caller resolves it.
   *
   * Needs RESOLVE and an acting trust tier at least the highest in the
   * contest: defeating a curated claim takes a curated identity, whichever
   * side of the contest that claim is on. Rejected when the named claim is not
   * one of the contesting claims.
   *
   * Refused on a created space with wire code `ExactSpaceUnsupported` (`0x004E`).
   * See {@link isUnsupportedOnExactSpace}.
   * There a claim is corrected by writing a new memory or creating a new
   * statement.
   */
  async resolveStatementConflict(
    request: StatementResolveConflictRequest,
    options: CallOptions = {},
  ): Promise<Answered<StatementResolveConflictResponse>> {
    const frame = await this.conn.requestOne(
      Opcode.StatementResolveConflictReq,
      encodeRequest(
        Opcode.StatementResolveConflictReq,
        encodeStatementResolveConflict(request),
        options,
      ),
    );
    this.expect(
      frame.opcode,
      Opcode.StatementResolveConflictResp,
      "STATEMENT_RESOLVE_CONFLICT_RESP",
    );
    return decodeAnswered(frame.payload, decodeStatementResolveConflictResponse);
  }

  /**
   * Record that a claim's interval was never valid (STATEMENT_VOID).
   *
   * "Was never true", not "stopped being true": the interval is excluded from
   * world-time reads rather than ended, and every `validTo` this claim wrote
   * onto the rows it beat is given back. Use it for an import that
   * double-counted or a mis-extraction, and supersession for a fact that
   * changed.
   *
   * Carries the same gate as the other currency-moving ops, and the claims the
   * target displaced count towards the contest's tier. Rejected when the claim
   * is already voided.
   *
   * Refused on a created space with wire code `ExactSpaceUnsupported` (`0x004E`).
   * See {@link isUnsupportedOnExactSpace}.
   * There a claim is corrected by writing a new memory or creating a new
   * statement.
   */
  async voidStatement(
    request: StatementVoidRequest,
    options: CallOptions = {},
  ): Promise<Answered<StatementVoidResponse>> {
    const frame = await this.conn.requestOne(
      Opcode.StatementVoidReq,
      encodeRequest(Opcode.StatementVoidReq, encodeStatementVoid(request), options),
    );
    this.expect(frame.opcode, Opcode.StatementVoidResp, "STATEMENT_VOID_RESP");
    return decodeAnswered(frame.payload, decodeStatementVoidResponse);
  }

  /**
   * Change a claim's provenance tier (STATEMENT_RETIER).
   *
   * A tier is immutable once written, so moving one is an explicit audited
   * operation — otherwise re-stating a claim at a higher tier becomes the
   * upgrade path the tier gate exists to close. The target tier may not exceed
   * the acting identity's own: a writer may lower a tier, never raise one past
   * its own ceiling. Rejected when the claim already carries the target tier.
   *
   * Refused on a created space with wire code `ExactSpaceUnsupported` (`0x004E`).
   * See {@link isUnsupportedOnExactSpace}.
   * There a claim is corrected by writing a new memory or creating a new
   * statement.
   */
  async retierStatement(
    request: StatementRetierRequest,
    options: CallOptions = {},
  ): Promise<Answered<StatementRetierResponse>> {
    const frame = await this.conn.requestOne(
      Opcode.StatementRetierReq,
      encodeRequest(Opcode.StatementRetierReq, encodeStatementRetier(request), options),
    );
    this.expect(frame.opcode, Opcode.StatementRetierResp, "STATEMENT_RETIER_RESP");
    return decodeAnswered(frame.payload, decodeStatementRetierResponse);
  }

  /**
   * Walk a claim's full version chain (STATEMENT_HISTORY), flattening every
   * streamed frame's `items`. For the raw frames, use {@link statementHistoryFrames}.
   */
  async statementHistory(
    request: StatementHistoryRequest,
    options: CallOptions = {},
  ): Promise<Answered<StatementView[]>> {
    const answer = await this.statementHistoryFrames(request, options);
    const frames = answer.value;
    return { ...answer, value: frames.flatMap((f) => f.items) };
  }

  /** Walk a claim's version chain, returning each decoded STATEMENT_HISTORY frame. */
  async statementHistoryFrames(
    request: StatementHistoryRequest,
    options: CallOptions = {},
  ): Promise<Answered<StatementHistoryResponseFrame[]>> {
    return this.streamed(
      Opcode.StatementHistoryReq,
      Opcode.StatementHistoryResp,
      "STATEMENT_HISTORY_RESP",
      encodeStatementHistory(request),
      decodeStatementHistoryResponseFrame,
      options,
    );
  }

  /**
   * Create a relation between two entities (RELATION_CREATE).
   *
   * `evidence` must name 1 to 8 active memories in the caller's space, each id
   * the 16-byte big-endian form of an ENCODE `memoryId` — see `memoryIdBytes`. On a created space a
   * non-empty `propertiesBlob` is refused with wire code `ExactSpaceUnsupported`
   * (`0x004E`). See {@link isUnsupportedOnExactSpace}.
   */
  async createRelation(
    request: RelationCreateRequest,
    options: CallOptions = {},
  ): Promise<Answered<RelationCreateResponse>> {
    const frame = await this.conn.requestOne(
      Opcode.RelationCreateReq,
      encodeRequest(Opcode.RelationCreateReq, encodeRelationCreate(request), options),
    );
    this.expect(frame.opcode, Opcode.RelationCreateResp, "RELATION_CREATE_RESP");
    return decodeAnswered(frame.payload, decodeRelationCreateResponse);
  }

  /**
   * Fetch one relation by id (RELATION_GET). With `followSupersession` set, the
   * server returns the current chain head when the id has been superseded.
   */
  async getRelation(
    request: RelationGetRequest,
    options: CallOptions = {},
  ): Promise<Answered<RelationGetResponse>> {
    const frame = await this.conn.requestOne(
      Opcode.RelationGetReq,
      encodeRequest(Opcode.RelationGetReq, encodeRelationGet(request), options),
    );
    this.expect(frame.opcode, Opcode.RelationGetResp, "RELATION_GET_RESP");
    return decodeAnswered(frame.payload, decodeRelationGetResponse);
  }

  /**
   * Revise a relation with a new one (RELATION_SUPERSEDE), keeping both on the
   * same chain so history is preserved.
   *
   * Refused on a created space with wire code `ExactSpaceUnsupported` (`0x004E`).
   * See {@link isUnsupportedOnExactSpace}.
   */
  async supersedeRelation(
    request: RelationSupersedeRequest,
    options: CallOptions = {},
  ): Promise<Answered<RelationSupersedeResponse>> {
    const frame = await this.conn.requestOne(
      Opcode.RelationSupersedeReq,
      encodeRequest(Opcode.RelationSupersedeReq, encodeRelationSupersede(request), options),
    );
    this.expect(frame.opcode, Opcode.RelationSupersedeResp, "RELATION_SUPERSEDE_RESP");
    return decodeAnswered(frame.payload, decodeRelationSupersedeResponse);
  }

  /**
   * Soft-retire a relation with an audit reason (RELATION_TOMBSTONE). The row
   * survives but drops out of traversal.
   *
   * Refused on a created space with wire code `ExactSpaceUnsupported` (`0x004E`).
   * See {@link isUnsupportedOnExactSpace}.
   */
  async tombstoneRelation(
    request: RelationTombstoneRequest,
    options: CallOptions = {},
  ): Promise<Answered<RelationTombstoneResponse>> {
    const frame = await this.conn.requestOne(
      Opcode.RelationTombstoneReq,
      encodeRequest(Opcode.RelationTombstoneReq, encodeRelationTombstone(request), options),
    );
    this.expect(frame.opcode, Opcode.RelationTombstoneResp, "RELATION_TOMBSTONE_RESP");
    return decodeAnswered(frame.payload, decodeRelationTombstoneResponse);
  }

  /**
   * Multi-hop walk of the relation graph from an entity (RELATION_TRAVERSE),
   * flattening every streamed frame's `paths`. For the raw frames (with
   * `truncated` / `totalPaths`), use {@link traverseRelationsFrames}.
   */
  async traverseRelations(
    request: RelationTraverseRequest,
    options: CallOptions = {},
  ): Promise<Answered<TraversalPathWire[]>> {
    const answer = await this.traverseRelationsFrames(request, options);
    const frames = answer.value;
    return { ...answer, value: frames.flatMap((f) => f.paths) };
  }

  /** Traverse the relation graph, returning each decoded RELATION_TRAVERSE frame. */
  async traverseRelationsFrames(
    request: RelationTraverseRequest,
    options: CallOptions = {},
  ): Promise<Answered<RelationTraverseResponseFrame[]>> {
    return this.streamed(
      Opcode.RelationTraverseReq,
      Opcode.RelationTraverseResp,
      "RELATION_TRAVERSE_RESP",
      encodeRelationTraverse(request),
      decodeRelationTraverseResponse,
      options,
    );
  }

  /**
   * Upload a schema document (SCHEMA_UPLOAD). With `dryRun` set the server
   * validates without applying; the response carries any validation errors and
   */
  async uploadSchema(
    request: SchemaUploadRequest,
    options: CallOptions = {},
  ): Promise<Answered<SchemaUploadResponse>> {
    const frame = await this.conn.requestOne(
      Opcode.SchemaUploadReq,
      encodeRequest(Opcode.SchemaUploadReq, encodeSchemaUpload(request), options),
    );
    this.expect(frame.opcode, Opcode.SchemaUploadResp, "SCHEMA_UPLOAD_RESP");
    return decodeAnswered(frame.payload, decodeSchemaUploadResponse);
  }

  /** Return a query's plan without running it (QUERY_EXPLAIN). */
  async queryExplain(
    request: QueryExplainRequest,
    options: CallOptions = {},
  ): Promise<Answered<QueryExplainResponse>> {
    const frame = await this.conn.requestOne(
      Opcode.QueryExplainReq,
      encodeRequest(Opcode.QueryExplainReq, encodeQueryExplain(request), options),
    );
    this.expect(frame.opcode, Opcode.QueryExplainResp, "QUERY_EXPLAIN_RESP");
    return decodeAnswered(frame.payload, decodeQueryExplainResponse);
  }

  /** Run a query and return its per-stage execution trace (QUERY_TRACE). */
  async queryTrace(
    request: QueryTraceRequest,
    options: CallOptions = {},
  ): Promise<Answered<QueryTraceResponse>> {
    const frame = await this.conn.requestOne(
      Opcode.QueryTraceReq,
      encodeRequest(Opcode.QueryTraceReq, encodeQueryTrace(request), options),
    );
    this.expect(frame.opcode, Opcode.QueryTraceResp, "QUERY_TRACE_RESP");
    return decodeAnswered(frame.payload, decodeQueryTraceResponse);
  }

  /** Materialize a procedural-memory system block (MATERIALIZE_PROCEDURAL). */
  async materializeProcedural(
    request: MaterializeProceduralRequest,
    options: CallOptions = {},
  ): Promise<Answered<MaterializeProceduralResponse>> {
    const frame = await this.conn.requestOne(
      Opcode.MaterializeProceduralReq,
      encodeRequest(Opcode.MaterializeProceduralReq, encodeMaterializeProcedural(request), options),
    );
    this.expect(frame.opcode, Opcode.MaterializeProceduralResp, "MATERIALIZE_PROCEDURAL_RESP");
    return decodeAnswered(frame.payload, decodeMaterializeProceduralResponse);
  }

  /** Create or reweight an edge between two memories (LINK). */
  async link(request: LinkRequest, options: CallOptions = {}): Promise<Answered<LinkResponse>> {
    const frame = await this.conn.requestOne(
      Opcode.LinkReq,
      encodeRequest(Opcode.LinkReq, encodeLink(request), options),
    );
    this.expect(frame.opcode, Opcode.LinkResp, "LINK_RESP");
    return decodeAnswered(frame.payload, decodeLinkResponse);
  }

  /** Remove an edge identified by `(source, kind, target)` (UNLINK). Idempotent. */
  async unlink(
    request: UnlinkRequest,
    options: CallOptions = {},
  ): Promise<Answered<UnlinkResponse>> {
    const frame = await this.conn.requestOne(
      Opcode.UnlinkReq,
      encodeRequest(Opcode.UnlinkReq, encodeUnlink(request), options),
    );
    this.expect(frame.opcode, Opcode.UnlinkResp, "UNLINK_RESP");
    return decodeAnswered(frame.payload, decodeUnlinkResponse);
  }

  /**
   * Introspect the connected shard's live capabilities (GET_CAPABILITIES):
   * whether the reranker is loaded, which extractor tiers are enabled, the
   * active user schema namespaces, and the embedding dimensionality.
   * Passing `actAs` makes the server filter `schemaNamespaces` to that
   * tenant's effective namespace, which a shared-pool caller needs when acting
   * for a tenant.
   */
  async capabilities(
    request: GetCapabilitiesRequest = {},
    options: CallOptions = {},
  ): Promise<Answered<GetCapabilitiesResponse>> {
    const frame = await this.conn.requestOne(
      Opcode.GetCapabilitiesReq,
      encodeRequest(Opcode.GetCapabilitiesReq, encodeGetCapabilities(request), options),
    );
    this.expect(frame.opcode, Opcode.GetCapabilitiesResp, "GET_CAPABILITIES_RESP");
    return decodeAnswered(frame.payload, decodeGetCapabilitiesResponse);
  }

  /**
   * List the entity types the caller's scope resolves (ENTITY_TYPE_LIST): the
   * built-ins, the tenant's declared types, and any the extractor coined —
   * each with the `entityTypeId` that ENTITY_CREATE and ENTITY_LIST take.
   */
  async entityTypeList(
    request: EntityTypeListRequest = {},
    options: CallOptions = {},
  ): Promise<Answered<EntityTypeListResponseFrame>> {
    const frame = await this.conn.requestOne(
      Opcode.EntityTypeListReq,
      encodeRequest(Opcode.EntityTypeListReq, encodeEntityTypeList(request), options),
    );
    this.expect(frame.opcode, Opcode.EntityTypeListResp, "ENTITY_TYPE_LIST_RESP");
    return decodeAnswered(frame.payload, decodeEntityTypeListResponse);
  }

  /**
   * List the always-on extractors registered on the connected shard
   * (EXTRACTOR_LIST). Read-only introspection: extraction is always-on, so
   * there is no enable/disable; the request carries only the optional `actAs`
   * identity field for scoping. Each row carries the extractor's id, namespace,
   * name, tier kind, schema version, and creation timestamp.
   */
  async extractorList(
    request: ExtractorListRequest = {},
    options: CallOptions = {},
  ): Promise<Answered<ExtractorListResponseFrame>> {
    const frame = await this.conn.requestOne(
      Opcode.ExtractorListReq,
      encodeRequest(Opcode.ExtractorListReq, encodeExtractorList(request), options),
    );
    this.expect(frame.opcode, Opcode.ExtractorListResp, "EXTRACTOR_LIST_RESP");
    return decodeAnswered(frame.payload, decodeExtractorListResponse);
  }

  /**
   * Client-initiated liveness probe (PING → PONG). Distinct from the server's
   * idle-timer SERVER_PING keepalive, which the mux auto-answers with
   * CLIENT_PONG: this is an on-demand round-trip to the server. The client
   * timestamp defaults to the current wall clock (ns); the PONG echoes it back
   * alongside the server's timestamp, so the caller can measure RTT.
   *
   * Travels on stream 0, not the unary path. Brain classifies PING/PONG as
   * connection-level alongside HELLO/AUTH/BYE and refuses them on any other
   * stream with `connection-level opcode requires stream_id = 0`, so the unary
   * form this used to take could never complete a round trip. Only running
   * against live Brain shows it — the rule lives in the server's dispatch
   * layer, so a mock answers the wrong-stream PING quite happily.
   */
  async ping(request: Partial<PingRequest> = {}): Promise<PongResponse> {
    const req: PingRequest = {
      clientTimestampUnixNanos: request.clientTimestampUnixNanos ?? BigInt(Date.now()) * 1_000_000n,
    };
    const frames = await this.conn.requestOnConnection(Opcode.Ping, encodePing(req));
    if (frames.length !== 1) {
      throw new ProtocolError(`expected a single PONG frame, got ${frames.length}`);
    }
    const frame = frames[0]!;
    this.expect(frame.opcode, Opcode.Pong, "PONG");
    return decodePong(frame.payload);
  }

  /** Fetch one entity by id (ENTITY_GET). */
  async getEntity(
    request: EntityGetRequest,
    options: CallOptions = {},
  ): Promise<Answered<EntityGetResponse>> {
    const frame = await this.conn.requestOne(
      Opcode.EntityGetReq,
      encodeRequest(Opcode.EntityGetReq, encodeEntityGet(request), options),
    );
    this.expect(frame.opcode, Opcode.EntityGetResp, "ENTITY_GET_RESP");
    return decodeAnswered(frame.payload, decodeEntityGetResponse);
  }

  /**
   * Resolve a candidate name to an entity (ENTITY_RESOLVE). The server
   * currently requires `entityTypeHint !== 0` and resolves by exact canonical
   * name; `allowCreate` lets it mint a new entity on a miss.
   */
  async resolveEntity(
    request: EntityResolveRequest,
    options: CallOptions = {},
  ): Promise<Answered<EntityResolveResponse>> {
    const frame = await this.conn.requestOne(
      Opcode.EntityResolveReq,
      encodeRequest(Opcode.EntityResolveReq, encodeEntityResolve(request), options),
    );
    this.expect(frame.opcode, Opcode.EntityResolveResp, "ENTITY_RESOLVE_RESP");
    return decodeAnswered(frame.payload, decodeEntityResolveResponse);
  }

  /**
   * Fetch one statement by id (STATEMENT_GET). With `followSupersession` set,
   * the server may redirect to the current entry in the chain.
   */
  async getStatement(
    request: StatementGetRequest,
    options: CallOptions = {},
  ): Promise<Answered<StatementGetResponse>> {
    const frame = await this.conn.requestOne(
      Opcode.StatementGetReq,
      encodeRequest(Opcode.StatementGetReq, encodeStatementGet(request), options),
    );
    this.expect(frame.opcode, Opcode.StatementGetResp, "STATEMENT_GET_RESP");
    return decodeAnswered(frame.payload, decodeStatementGetResponse);
  }

  /** Fetch one schema version (SCHEMA_GET). `version === 0` selects the active. */
  async getSchema(
    request: SchemaGetRequest,
    options: CallOptions = {},
  ): Promise<Answered<SchemaGetResponse>> {
    const frame = await this.conn.requestOne(
      Opcode.SchemaGetReq,
      encodeRequest(Opcode.SchemaGetReq, encodeSchemaGet(request), options),
    );
    this.expect(frame.opcode, Opcode.SchemaGetResp, "SCHEMA_GET_RESP");
    return decodeAnswered(frame.payload, decodeSchemaGetResponse);
  }

  /** Validate a schema document without persisting it (SCHEMA_VALIDATE). */
  async validateSchema(
    request: SchemaValidateRequest,
    options: CallOptions = {},
  ): Promise<Answered<SchemaValidateResponse>> {
    const frame = await this.conn.requestOne(
      Opcode.SchemaValidateReq,
      encodeRequest(Opcode.SchemaValidateReq, encodeSchemaValidate(request), options),
    );
    this.expect(frame.opcode, Opcode.SchemaValidateResp, "SCHEMA_VALIDATE_RESP");
    return decodeAnswered(frame.payload, decodeSchemaValidateResponse);
  }

  /**
   * Replace a namespace's schema wholesale (SCHEMA_REPLACE).
   *
   * DESTRUCTIVE. Every declared row in the namespace is dropped before the new
   * document lands; entities whose type disappears survive as orphans,
   * readable as plain memories but no longer enriched from the typed-graph
   * tables. Use {@link uploadSchema} for the additive, versioned path — this is
   * for when the shape itself is wrong.
   *
   * `forceDropExisting` must be `true`; the server rejects `false` with
   * `InvalidRequest`.
   */
  async replaceSchema(
    request: SchemaReplaceRequest,
    options: CallOptions = {},
  ): Promise<Answered<SchemaReplaceResponse>> {
    const frame = await this.conn.requestOne(
      Opcode.SchemaReplaceReq,
      encodeRequest(Opcode.SchemaReplaceReq, encodeSchemaReplace(request), options),
    );
    this.expect(frame.opcode, Opcode.SchemaReplaceResp, "SCHEMA_REPLACE_RESP");
    return decodeAnswered(frame.payload, decodeSchemaReplaceResponse);
  }

  /**
   * Drop a single declared predicate or relation_type (SCHEMA_DROP).
   *
   * The surgical counterpart to {@link replaceSchema}: it narrows the active
   * schema by one type rather than swapping the whole namespace. Existing rows
   * on the dropped type survive as orphans, readable as plain memories but no
   * longer enriched from the typed-graph tables.
   *
   * `force` is required only when the target still has live rows; the server
   * rejects `false` in that case with `Conflict` and mutates nothing.
   */
  async dropSchema(
    request: SchemaDropRequest,
    options: CallOptions = {},
  ): Promise<Answered<SchemaDropResponse>> {
    const frame = await this.conn.requestOne(
      Opcode.SchemaDropReq,
      encodeRequest(Opcode.SchemaDropReq, encodeSchemaDrop(request), options),
    );
    this.expect(frame.opcode, Opcode.SchemaDropResp, "SCHEMA_DROP_RESP");
    return decodeAnswered(frame.payload, decodeSchemaDropResponse);
  }

  /**
   * Register (or replace) this namespace's own LLM provider key.
   *
   * Brain's extraction stage calls an LLM, and under
   * bring-your-own-key that call bills to the key registered here. A
   * deployment holds no provider credential of its own, so this is what makes
   * those stages able to run — and until one is registered, ENCODE is refused
   * with `LlmCredentialMissing`.
   *
   * With `apiKey` omitted only the model changes; a keyless request that
   * would register a credential or change its dialect, label or Base URL is
   * refused with `LlmCredentialBaseUrlKeyRequired`
   * (`isLlmCredentialBaseUrlKeyRequired`).
   *
   * The SDK refuses this call before sending unless the connection uses
   * TLS (including mTLS) or the connected peer is loopback. The
   * key is sealed on arrival and never returned: the response carries its
   * last-four display suffix instead. That suffix is a small amount of key
   * material and must be treated as sensitive, not as an opaque identifier.
   */
  async putLlmCredential(
    request: LlmCredentialPutRequest,
    options: CallOptions = {},
  ): Promise<Answered<LlmCredentialPutResponse>> {
    if (!this.conn.canSendProviderKeys) throw new InsecureTransport();
    const frame = await this.conn.requestOne(
      Opcode.LlmCredentialPutReq,
      encodeRequest(Opcode.LlmCredentialPutReq, encodeLlmCredentialPut(request), options),
    );
    this.expect(frame.opcode, Opcode.LlmCredentialPutResp, "LLM_CREDENTIAL_PUT_RESP");
    return decodeAnswered(frame.payload, decodeLlmCredentialPutResponse);
  }

  /**
   * What this namespace has installed (LLM_CREDENTIAL_GET).
   *
   * Answers with the provider, the model and the key's last-four display
   * suffix. The suffix is a small amount of sensitive key material, not an
   * opaque identifier. `credential` is `null` until the namespace registers one.
   */
  async getLlmCredential(
    request: LlmCredentialGetRequest,
    options: CallOptions = {},
  ): Promise<Answered<LlmCredentialGetResponse>> {
    const frame = await this.conn.requestOne(
      Opcode.LlmCredentialGetReq,
      encodeRequest(Opcode.LlmCredentialGetReq, encodeLlmCredentialGet(request), options),
    );
    this.expect(frame.opcode, Opcode.LlmCredentialGetResp, "LLM_CREDENTIAL_GET_RESP");
    return decodeAnswered(frame.payload, decodeLlmCredentialGetResponse);
  }

  /**
   * Revoke this namespace's key (LLM_CREDENTIAL_DELETE).
   *
   * Reports whether anything was removed rather than always succeeding, so a
   * caller revoking during an incident can tell "revoked" from "there was
   * nothing there".
   */
  async deleteLlmCredential(
    request: LlmCredentialDeleteRequest,
    options: CallOptions = {},
  ): Promise<Answered<LlmCredentialDeleteResponse>> {
    const frame = await this.conn.requestOne(
      Opcode.LlmCredentialDeleteReq,
      encodeRequest(Opcode.LlmCredentialDeleteReq, encodeLlmCredentialDelete(request), options),
    );
    this.expect(frame.opcode, Opcode.LlmCredentialDeleteResp, "LLM_CREDENTIAL_DELETE_RESP");
    return decodeAnswered(frame.payload, decodeLlmCredentialDeleteResponse);
  }

  /**
   * Exercise the registered key against its provider.
   *
   * Resolves with an outcome rather than rejecting: a key the provider refuses
   * is a *successful* verification that says the key is bad. Worth calling
   * right after registering one — the alternative first signal of a bad key is
   * thin recall, several derivation stages later, where nobody is looking.
   * A namespace with no credential is refused with `LlmCredentialMissing`.
   */
  async verifyLlmCredential(
    request: LlmCredentialVerifyRequest,
    options: CallOptions = {},
  ): Promise<Answered<LlmCredentialVerifyResponse>> {
    const frame = await this.conn.requestOne(
      Opcode.LlmCredentialVerifyReq,
      encodeRequest(Opcode.LlmCredentialVerifyReq, encodeLlmCredentialVerify(request), options),
    );
    this.expect(frame.opcode, Opcode.LlmCredentialVerifyResp, "LLM_CREDENTIAL_VERIFY_RESP");
    return decodeAnswered(frame.payload, decodeLlmCredentialVerifyResponse);
  }

  /**
   * Register (or replace) this namespace's own embedding provider key
   * (EMBED_CREDENTIAL_PUT).
   *
   * Every write Brain accepts and every semantic read it serves costs one
   * embedding call, and under bring-your-own-key that call bills to the key
   * registered here.
   *
   * A tenant brings a key, never a model: `provider` names an entry in the
   * operator's embedding registry, and the model, its width and its vector
   * space come from that entry. One shard's index holds every co-tenant's
   * vectors, so a key whose provider measures into a different vector space is
   * refused — as is one whose vector space could not be measured at all.
   *
   * The SDK refuses this call before sending unless the connection uses
   * TLS (including mTLS) or the connected peer is loopback. The key is sealed on
   * arrival and never returned; the response carries a display fingerprint and
   * the probe outcome, which says `"unreachable"` when the provider could not
   * be asked — a credential installed that nothing has yet verified.
   */
  async putEmbedCredential(
    request: EmbedCredentialPutRequest,
    options: CallOptions = {},
  ): Promise<Answered<EmbedCredentialPutResponse>> {
    if (!this.conn.canSendProviderKeys) throw new InsecureTransport();
    const frame = await this.conn.requestOne(
      Opcode.EmbedCredentialPutReq,
      encodeRequest(Opcode.EmbedCredentialPutReq, encodeEmbedCredentialPut(request), options),
    );
    this.expect(frame.opcode, Opcode.EmbedCredentialPutResp, "EMBED_CREDENTIAL_PUT_RESP");
    return decodeAnswered(frame.payload, decodeEmbedCredentialPutResponse);
  }

  /**
   * The embedding credential this namespace resolves (EMBED_CREDENTIAL_GET).
   *
   * `credential` is `null` until one is registered. `inherited` tells an owned
   * credential from one resolved at the namespace base, which is what a caller
   * needs before deciding whether revoking it affects other spaces.
   */
  async getEmbedCredential(
    request: EmbedCredentialGetRequest,
    options: CallOptions = {},
  ): Promise<Answered<EmbedCredentialGetResponse>> {
    const frame = await this.conn.requestOne(
      Opcode.EmbedCredentialGetReq,
      encodeRequest(Opcode.EmbedCredentialGetReq, encodeEmbedCredentialGet(request), options),
    );
    this.expect(frame.opcode, Opcode.EmbedCredentialGetResp, "EMBED_CREDENTIAL_GET_RESP");
    return decodeAnswered(frame.payload, decodeEmbedCredentialGetResponse);
  }

  /**
   * Revoke this namespace's embedding key (EMBED_CREDENTIAL_DELETE).
   *
   * Removes it at the namespace base, so a space that was inheriting it loses
   * it too. Reports whether anything was removed rather than always
   * succeeding, so a caller revoking during an incident can tell "revoked"
   * from "there was nothing there".
   */
  async deleteEmbedCredential(
    request: EmbedCredentialDeleteRequest,
    options: CallOptions = {},
  ): Promise<Answered<EmbedCredentialDeleteResponse>> {
    const frame = await this.conn.requestOne(
      Opcode.EmbedCredentialDeleteReq,
      encodeRequest(Opcode.EmbedCredentialDeleteReq, encodeEmbedCredentialDelete(request), options),
    );
    this.expect(frame.opcode, Opcode.EmbedCredentialDeleteResp, "EMBED_CREDENTIAL_DELETE_RESP");
    return decodeAnswered(frame.payload, decodeEmbedCredentialDeleteResponse);
  }

  /**
   * Cancel an in-flight stream (CANCEL_STREAM).
   *
   * `targetStreamId` is the id of the stream to stop — the `*Frames` methods
   * expose it. The request travels on its OWN stream id, so it does not queue
   * behind the frames it is cancelling; the server replies CANCEL_STREAM_ACK
   * and stops emitting for the target.
   *
   * Without this, a consumer that abandons a streamed `recall` leaves the
   * server producing frames nobody reads.
   *
   * Cancelling a stream that already finished is not an error — the server
   * acknowledges regardless, so a racing consumer needn't coordinate with the
   * reader loop.
   */
  async cancelStream(
    targetStreamId: number,
    reason: CancellationReason = "ClientUnneeded",
  ): Promise<CancelStreamAck> {
    const frame = await this.conn.requestOne(
      Opcode.CancelStream,
      encodeCancelStream({ targetStreamId, reason }),
    );
    this.expect(frame.opcode, Opcode.CancelStreamAck, "CANCEL_STREAM_ACK");
    return decodeCancelStreamAck(frame.payload);
  }

  /** Begin a transaction (TXN_BEGIN). The client mints `txnId`. */
  async txnBegin(
    request: TxnBeginRequest,
    options: CallOptions = {},
  ): Promise<Answered<TxnBeginResponse>> {
    const frame = await this.conn.requestOne(
      Opcode.TxnBegin,
      encodeRequest(Opcode.TxnBegin, encodeTxnBegin(request), options),
    );
    this.expect(frame.opcode, Opcode.TxnBeginResp, "TXN_BEGIN_RESP");
    return decodeAnswered(frame.payload, decodeTxnBeginResponse);
  }

  /** Commit a transaction (TXN_COMMIT). */
  async txnCommit(
    request: TxnCommitRequest,
    options: CallOptions = {},
  ): Promise<Answered<TxnCommitResponse>> {
    const frame = await this.conn.requestOne(
      Opcode.TxnCommit,
      encodeRequest(Opcode.TxnCommit, encodeTxnCommit(request), options),
    );
    this.expect(frame.opcode, Opcode.TxnCommitResp, "TXN_COMMIT_RESP");
    return decodeAnswered(frame.payload, decodeTxnCommitResponse);
  }

  /** Abort a transaction (TXN_ABORT), discarding its buffered operations. */
  async txnAbort(
    request: TxnAbortRequest,
    options: CallOptions = {},
  ): Promise<Answered<TxnAbortResponse>> {
    const frame = await this.conn.requestOne(
      Opcode.TxnAbort,
      encodeRequest(Opcode.TxnAbort, encodeTxnAbort(request), options),
    );
    this.expect(frame.opcode, Opcode.TxnAbortResp, "TXN_ABORT_RESP");
    return decodeAnswered(frame.payload, decodeTxnAbortResponse);
  }

  /**
   * Plan a path from `start` to `goal` (PLAN), flattening every streamed
   * frame's `steps` into one ordered list. For the raw frames (`isFinal`,
   * terminal `planStatus`), use {@link planFrames}.
   */
  async plan(request: PlanRequest, options: CallOptions = {}): Promise<Answered<PlanStep[]>> {
    const answer = await this.planFrames(request, options);
    const frames = answer.value;
    return { ...answer, value: frames.flatMap((f) => f.steps) };
  }

  /** Plan a path, returning each decoded PLAN_RESP frame. */
  async planFrames(
    request: PlanRequest,
    options: CallOptions = {},
  ): Promise<Answered<PlanResponseFrame[]>> {
    return this.streamed(
      Opcode.PlanReq,
      Opcode.PlanResp,
      "PLAN_RESP",
      encodePlan(request),
      decodePlanResponse,
      options,
    );
  }

  /**
   * Reason about an observation (REASON), flattening every streamed frame's
   * `inferences`. For the raw frames, use {@link reasonFrames}.
   */
  async reason(
    request: ReasonRequest,
    options: CallOptions = {},
  ): Promise<Answered<InferenceStep[]>> {
    const answer = await this.reasonFrames(request, options);
    const frames = answer.value;
    return { ...answer, value: frames.flatMap((f) => f.inferences) };
  }

  /** Reason about an observation, returning each decoded REASON_RESP frame. */
  async reasonFrames(
    request: ReasonRequest,
    options: CallOptions = {},
  ): Promise<Answered<ReasonResponseFrame[]>> {
    return this.streamed(
      Opcode.ReasonReq,
      Opcode.ReasonResp,
      "REASON_RESP",
      encodeReason(request),
      decodeReasonResponse,
      options,
    );
  }

  /**
   * List entities (ENTITY_LIST), flattening every streamed frame's `items`.
   * For the raw frames (cursors, cumulative counts), use {@link listEntitiesFrames}.
   */
  async listEntities(
    request: EntityListRequest,
    options: CallOptions = {},
  ): Promise<Answered<EntityListItem[]>> {
    const answer = await this.listEntitiesFrames(request, options);
    const frames = answer.value;
    return { ...answer, value: frames.flatMap((f) => f.items) };
  }

  /** List entities, returning each decoded ENTITY_LIST_RESP frame. */
  async listEntitiesFrames(
    request: EntityListRequest,
    options: CallOptions = {},
  ): Promise<Answered<EntityListResponseFrame[]>> {
    return this.streamed(
      Opcode.EntityListReq,
      Opcode.EntityListResp,
      "ENTITY_LIST_RESP",
      encodeEntityList(request),
      decodeEntityListResponse,
      options,
    );
  }

  /** List statements (STATEMENT_LIST), flattening every frame's `items`. */
  async listStatements(
    request: StatementListRequest,
    options: CallOptions = {},
  ): Promise<Answered<StatementView[]>> {
    const answer = await this.listStatementsFrames(request, options);
    const frames = answer.value;
    return { ...answer, value: frames.flatMap((f) => f.items) };
  }

  /** List statements, returning each decoded STATEMENT_LIST_RESP frame. */
  async listStatementsFrames(
    request: StatementListRequest,
    options: CallOptions = {},
  ): Promise<Answered<StatementListResponseFrame[]>> {
    return this.streamed(
      Opcode.StatementListReq,
      Opcode.StatementListResp,
      "STATEMENT_LIST_RESP",
      encodeStatementList(request),
      decodeStatementListResponse,
      options,
    );
  }

  /** List relations from an entity (RELATION_LIST_FROM), flattening `items`. */
  async listRelationsFrom(
    request: RelationListFromRequest,
    options: CallOptions = {},
  ): Promise<Answered<RelationView[]>> {
    const answer = await this.listRelationsFromFrames(request, options);
    const frames = answer.value;
    return { ...answer, value: frames.flatMap((f) => f.items) };
  }

  /** List relations from an entity, returning each decoded frame. */
  async listRelationsFromFrames(
    request: RelationListFromRequest,
    options: CallOptions = {},
  ): Promise<Answered<RelationListFromResponseFrame[]>> {
    return this.streamed(
      Opcode.RelationListFromReq,
      Opcode.RelationListFromResp,
      "RELATION_LIST_FROM_RESP",
      encodeRelationListFrom(request),
      decodeRelationListFromResponse,
      options,
    );
  }

  /** List relations to an entity (RELATION_LIST_TO), flattening `items`. */
  async listRelationsTo(
    request: RelationListToRequest,
    options: CallOptions = {},
  ): Promise<Answered<RelationView[]>> {
    const answer = await this.listRelationsToFrames(request, options);
    const frames = answer.value;
    return { ...answer, value: frames.flatMap((f) => f.items) };
  }

  /** List relations to an entity, returning each decoded frame. */
  async listRelationsToFrames(
    request: RelationListToRequest,
    options: CallOptions = {},
  ): Promise<Answered<RelationListToResponseFrame[]>> {
    return this.streamed(
      Opcode.RelationListToReq,
      Opcode.RelationListToResp,
      "RELATION_LIST_TO_RESP",
      encodeRelationListTo(request),
      decodeRelationListToResponse,
      options,
    );
  }

  /** List schema versions in a namespace (SCHEMA_LIST), flattening `items`. */
  async listSchemas(
    request: SchemaListRequest,
    options: CallOptions = {},
  ): Promise<Answered<SchemaListItemWire[]>> {
    const answer = await this.listSchemasFrames(request, options);
    const frames = answer.value;
    return { ...answer, value: frames.flatMap((f) => f.items) };
  }

  /** List schema versions, returning each decoded SCHEMA_LIST_RESP frame. */
  async listSchemasFrames(
    request: SchemaListRequest,
    options: CallOptions = {},
  ): Promise<Answered<SchemaListResponseFrame[]>> {
    return this.streamed(
      Opcode.SchemaListReq,
      Opcode.SchemaListResp,
      "SCHEMA_LIST_RESP",
      encodeSchemaList(request),
      decodeSchemaListResponse,
      options,
    );
  }

  /**
   * Open a long-lived change-feed subscription (SUBSCRIBE). Returns a
   * {@link Subscription} the caller drains with `nextEvent()` (or `for await`);
   * call `unsubscribe()` for a clean teardown.
   */
  async subscribe(
    request: SubscribeRequest,
    options: CallOptions = {},
  ): Promise<Answered<Subscription>> {
    return this.conn.subscribe(request, options);
  }

  /**
   * Send a request and decode every streamed response frame up to and including
   * EOS, asserting each frame's opcode. The shape every LIST/streamed verb's
   * `*Frames` method shares (mirrors {@link recallFrames}).
   */
  private async streamed<T>(
    reqOpcode: number,
    respOpcode: number,
    respName: string,
    payload: Uint8Array,
    decode: (b: Uint8Array) => T,
    options: CallOptions,
  ): Promise<Answered<T[]>> {
    const frames = await this.conn.request(reqOpcode, encodeRequest(reqOpcode, payload, options));
    const first = frames[0];
    if (!first) throw new ProtocolError("missing opening response");
    this.expect(first.opcode, respOpcode, respName);
    const { envelope, body } = decodeResponse(first.payload);
    const values = [decode(body)];
    for (const frame of frames.slice(1)) {
      this.expect(frame.opcode, respOpcode, respName);
      values.push(decode(decodeResponse(frame.payload).body));
    }
    return { ...envelope, value: values };
  }

  /**
   * The deadline this one ENCODE waits under.
   *
   * {@link WaitMode.Ack} returns on durability — milliseconds — and keeps the
   * connection default (`undefined` defers to it). {@link WaitMode.Derived}
   * waits out embedding and graph extraction, so it gets
   * `derivedWriteTimeoutMs`. Reading it off the request is what lets the two
   * populations differ without a second argument on every verb.
   */
  private encodeTimeoutMs(request: EncodeRequest): number | undefined {
    return request.wait === WaitMode.Derived ? this.derivedWriteTimeoutMs : undefined;
  }

  /** Assert a response carried the expected opcode, else a protocol error. */
  private expect(got: number, want: number, name: string): void {
    if (got !== want) {
      throw new ProtocolError(
        `expected ${name} (0x${want.toString(16)}), got 0x${got.toString(16)}`,
      );
    }
  }

  /** Send BYE and close the socket. */
  async close(): Promise<void> {
    try {
      await this.conn.sendBye();
    } finally {
      this.conn.close();
    }
  }
}

const operatorTokens = new WeakMap<OperatorCredentials, Uint8Array>();

/** An explicit bearer credential with `can_admin`, validated by the server. */
export class OperatorCredentials {
  readonly #token: Uint8Array;

  private constructor(token: Uint8Array) {
    this.#token = token.slice();
    operatorTokens.set(this, this.#token);
  }

  static token(token: Uint8Array): OperatorCredentials {
    return new OperatorCredentials(token);
  }

  toString(): string {
    return "OperatorCredentials([redacted])";
  }

  toJSON(): string {
    return this.toString();
  }

  [inspect.custom](): string {
    return this.toString();
  }
}

/**
 * A separate connection for operator review calls requiring `can_admin`.
 * Calls use the operator credential's bound scope. Permission refusals raise
 * `AdminPermissionRequired`.
 */
export class OperatorClient {
  readonly #conn: MuxConnection;

  private constructor(
    conn: MuxConnection,
    public readonly connection: ConnectionInfo,
  ) {
    this.#conn = conn;
  }

  /** Open a new connection authenticated with the supplied operator token. */
  static async connect(
    host: string,
    port: number,
    credentials: OperatorCredentials,
    config: Omit<ClientConfig, "auth"> = {},
  ): Promise<OperatorClient> {
    const token = operatorTokens.get(credentials);
    if (token === undefined) throw new TypeError("operator credentials required");
    const { conn, connection } = await connectWire(host, port, {
      ...config,
      auth: { kind: "token", token: token.slice() },
    });
    return new OperatorClient(conn, connection);
  }

  /** List pending merge proposals. Zero limit requests the server default. Requires `can_admin`. */
  async listMergeProposals(
    request: admin.AdminListMergeProposalsRequest,
    options: CallOptions = {},
  ): Promise<Answered<admin.AdminListMergeProposalsResponse>> {
    const frame = await this.#conn.requestOne(
      Opcode.AdminListMergeProposalsReq,
      encodeRequest(
        Opcode.AdminListMergeProposalsReq,
        admin.encodeAdminListMergeProposals(request),
        options,
      ),
    );
    if (frame.opcode !== Opcode.AdminListMergeProposalsResp) {
      throw new ProtocolError(
        `expected AdminListMergeProposalsResp, got 0x${frame.opcode.toString(16)}`,
      );
    }
    return decodeAnswered(frame.payload, admin.decodeAdminListMergeProposalsResponse);
  }

  /** Approve a pending proposal and merge its entities. Requires `can_admin`.
   * Unknown, out-of-scope, or terminal proposals are refused. Reuse the same call option key on retry. */
  async approveMerge(
    request: admin.AdminApproveMergeRequest,
    options: CallOptions = {},
  ): Promise<Answered<admin.AdminApproveMergeResponse>> {
    const frame = await this.#conn.requestOne(
      Opcode.AdminApproveMergeReq,
      encodeRequest(Opcode.AdminApproveMergeReq, admin.encodeAdminApproveMerge(request), options),
    );
    if (frame.opcode !== Opcode.AdminApproveMergeResp) {
      throw new ProtocolError(`expected AdminApproveMergeResp, got 0x${frame.opcode.toString(16)}`);
    }
    return decodeAnswered(frame.payload, admin.decodeAdminApproveMergeResponse);
  }

  /** Reject a pending proposal, leaving its entities untouched. Requires `can_admin`.
   * Unknown, out-of-scope, or terminal proposals are refused. Reuse the same call option key on retry. */
  async rejectMerge(
    request: admin.AdminRejectMergeRequest,
    options: CallOptions = {},
  ): Promise<Answered<admin.AdminRejectMergeResponse>> {
    const frame = await this.#conn.requestOne(
      Opcode.AdminRejectMergeReq,
      encodeRequest(Opcode.AdminRejectMergeReq, admin.encodeAdminRejectMerge(request), options),
    );
    if (frame.opcode !== Opcode.AdminRejectMergeResp) {
      throw new ProtocolError(`expected AdminRejectMergeResp, got 0x${frame.opcode.toString(16)}`);
    }
    return decodeAnswered(frame.payload, admin.decodeAdminRejectMergeResponse);
  }

  /** List open Fact-vs-Fact contradictions. Requires `can_admin`.
   * Zero limit requests the server default. */
  async listPendingContradictions(
    request: admin.AdminListPendingContradictionsRequest,
    options: CallOptions = {},
  ): Promise<Answered<admin.AdminListPendingContradictionsResponse>> {
    const frame = await this.#conn.requestOne(
      Opcode.AdminListPendingContradictionsReq,
      encodeRequest(
        Opcode.AdminListPendingContradictionsReq,
        admin.encodeAdminListPendingContradictions(request),
        options,
      ),
    );
    if (frame.opcode !== Opcode.AdminListPendingContradictionsResp) {
      throw new ProtocolError(
        `expected AdminListPendingContradictionsResp, got 0x${frame.opcode.toString(16)}`,
      );
    }
    return decodeAnswered(frame.payload, admin.decodeAdminListPendingContradictionsResponse);
  }

  /** Send BYE and close the operator connection. */
  async close(): Promise<void> {
    try {
      await this.#conn.sendBye();
    } finally {
      this.#conn.close();
    }
  }
}
