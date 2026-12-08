/**
 * The high-level client: connect, handshake, and serve the v1 + typed-graph
 * verbs over a multiplexed connection.
 *
 * `BrainClient.connect` opens a TCP connection, runs the handshake, and
 * resolves to a client bound to the session the server granted. The client
 * sits on a `MuxConnection`, whose single `data` pump demultiplexes responses
 * by `streamId` — so many requests run in flight at once over the one
 * connection. To add retry, wrap a verb call in `withRetry`; the stable
 * `requestId` each builder mints makes the resend idempotent.
 */

import { createHash, randomBytes } from "node:crypto";
import { inspect } from "node:util";
import * as admin from "./wire/types.js";

import { InsecureTransport, ProtocolError } from "./errors.js";
import { MuxConnection, type Subscription } from "./mux.js";
import type { Frame } from "./wire/frame.js";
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
  type MemoryInspectRequest,
  type MemoryInspectResponse,
  type MemoryListItem,
  type MemoryListRequest,
  type MemoryListResponseFrame,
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
 * The asynchronous half — embedding and knowledge-graph extraction (HyPE
 * question generation does not run for a write into a space) — runs afterwards and makes LLM provider round trips, and a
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
export function newId(): Uint8Array {
  return new Uint8Array(randomBytes(16));
}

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
  /** How to authenticate after WELCOME. Mandatory: a connection with no
   * credential cannot exist. */
  auth: Auth;
  /** Enable TLS with system trust verification; `ca` adds a trusted PEM root. */
  tls?: { ca?: string | undefined; servername?: string | undefined } | undefined;
  clientId?: string;
  supportedVersions?: number[];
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
  supportedVersions: number[];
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
    supportedVersions: config.supportedVersions ?? [1],
    capabilities: config.capabilities ?? {
      streaming: true,
      compressionZstd: false,
      serverPush: false,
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
  serverId: string;
  chosenVersion: number;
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
    supportedVersions: cfg.supportedVersions,
    capabilities: cfg.capabilities,
    clientConnectionToken: null,
  };
  const { method, credentials } = authToWire(cfg.auth);
  const auth: AuthPayload = { method, credentials };

  const { conn, outcome } = await MuxConnection.connect(host, port, hello, auth, {
    connectTimeoutMs: cfg.connectTimeoutMs,
    requestTimeoutMs: cfg.requestTimeoutMs,
    tls: cfg.tls,
  });
  const { welcome, authOk } = outcome;
  const connection: ConnectionInfo = {
    spaceId: authOk.spaceId,
    serverId: welcome.serverId,
    chosenVersion: welcome.chosenVersion,
    connectionId: welcome.connectionId,
    boundShardId: authOk.boundShardId,
    permissions: authOk.permissions,
    namespace: authOk.namespace,
    serverFeatures: welcome.serverFeatures,
  };
  return { conn, connection, derivedWriteTimeoutMs: cfg.derivedWriteTimeoutMs };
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
   * Store a memory from text (ENCODE). Build the request by hand or with the
   * {@link EncodeBuilder}, which fills defaults and mints the `requestId`.
   *
   * A request built with {@link WaitMode.Derived} blocks on the asynchronous
   * half of the write and runs under `derivedWriteTimeoutMs` instead of the
   * flat `requestTimeoutMs`; see {@link encodeTimeoutMs}.
   */
  async encode(request: EncodeRequest): Promise<EncodeResponse> {
    const frame = await this.conn.requestOne(
      Opcode.EncodeReq,
      encodeEncode(request),
      this.encodeTimeoutMs(request),
    );
    if (frame.opcode !== Opcode.EncodeResp) {
      throw new ProtocolError(
        `expected ENCODE_RESP (0x${Opcode.EncodeResp.toString(16)}), got ` +
          `0x${frame.opcode.toString(16)}`,
      );
    }
    return decodeEncodeResponse(frame.payload);
  }

  /**
   * Write a pre-computed embedding directly (ENCODE_VECTOR_DIRECT), bypassing
   * the server's owned embedding model. The vector rides the trailing raw f32
   * section of the frame, not the CBOR map; the reply is an ordinary
   * {@link EncodeResponse}.
   */
  async encodeVectorDirect(request: EncodeVectorDirectRequest): Promise<EncodeResponse> {
    const frame = await this.conn.requestOne(
      Opcode.EncodeVectorDirectReq,
      encodeEncodeVectorDirect(request),
    );
    this.expect(frame.opcode, Opcode.EncodeVectorDirectResp, "ENCODE_VECTOR_DIRECT_RESP");
    return decodeEncodeResponse(frame.payload);
  }

  /**
   * Retrieve the answer for a cue. RECALL streams one or more `RECALL_RESP`
   * frames terminated by EOS; this drains them into one {@link RecallAnswer}.
   *
   * The shape and the claims are decided by a cell-index lookup before
   * retrieval runs, so every frame of one recall carries them identically and
   * taking the last frame's is taking them all. `memories` is concatenated
   * across every frame in order. For the raw streamed frames (cumulative
   * counts, `estimatedRemaining`, the empty reason), use
   * {@link recallFrames}.
   */
  async recall(request: RecallRequest): Promise<RecallAnswer> {
    const frames = await this.recallFrames(request);
    const last = frames[frames.length - 1];
    return {
      // A server that sent nothing said nothing about the shape, and
      // `Passages` is what an undeclared want resolves to.
      shape: last ? last.shape : AnswerShapeWire.Passages,
      claims: last ? last.claims : [],
      memories: frames.flatMap((f) => f.memories),
    };
  }

  /**
   * Retrieve memories by cue, returning each decoded `RECALL_RESP` frame as
   * streamed (preserving `isFinal` / `cumulativeCount` / `estimatedRemaining`).
   * The last frame carries the EOS flag.
   */
  async recallFrames(request: RecallRequest): Promise<RecallResponseFrame[]> {
    const frames = await this.conn.request(Opcode.RecallReq, encodeRecall(request));
    return frames.map((frame) => {
      if (frame.opcode !== Opcode.RecallResp) {
        throw new ProtocolError(
          `expected RECALL_RESP (0x${Opcode.RecallResp.toString(16)}), got ` +
            `0x${frame.opcode.toString(16)}`,
        );
      }
      return decodeRecallResponse(frame.payload);
    });
  }

  /**
   * List memories (MEMORY_LIST), flattening every streamed frame's `items` into
   * one ordered list. A pure paginated enumeration of the caller's
   * `(namespace, agent)` memories — no query, no ranking. For the raw streamed
   * frames (cursors, cumulative counts, `isFinal`), use {@link memoryListFrames}.
   */
  async memoryList(request: MemoryListRequest): Promise<MemoryListItem[]> {
    const frames = await this.memoryListFrames(request);
    return frames.flatMap((f) => f.items);
  }

  /**
   * List memories, returning each decoded MEMORY_LIST_RESP frame as streamed
   * (preserving `nextCursor` / `cumulativeCount` / `isFinal`).
   */
  async memoryListFrames(request: MemoryListRequest): Promise<MemoryListResponseFrame[]> {
    return this.streamed(
      Opcode.MemoryListReq,
      Opcode.MemoryListResp,
      "MEMORY_LIST_RESP",
      encodeMemoryList(request),
      decodeMemoryListResponse,
    );
  }

  /**
   * Inspect one memory's durable write-artifact bundle (MEMORY_INSPECT):
   * the embedding vector, redb record, analyzed keyword terms, write-time HyPE
   * questions (empty for a memory in a space, where HyPE does not run), and
   * the extracted knowledge graph. Single-shot — the reply
   * carries the whole bundle. `found = false` (with an empty `artifact`) when no
   * memory / no bundle exists for the id.
   */
  async memoryInspect(request: MemoryInspectRequest): Promise<MemoryInspectResponse> {
    const frame = await this.conn.requestOne(Opcode.MemoryInspectReq, encodeMemoryInspect(request));
    this.expect(frame.opcode, Opcode.MemoryInspectResp, "MEMORY_INSPECT_RESP");
    return decodeMemoryInspectResponse(frame.payload);
  }

  /**
   * Provision the caller's effective space (SPACE_CREATE), creating its
   * namespace too when that is new. Every read and write in a space is refused
   * until this has run, with `InvalidArgument` (`0x0040`) "space not found" —
   * see {@link isSpaceNotFound}. Idempotent: a create for an existing space
   * returns the existing row with `created = false`.
   */
  async createSpace(request: SpaceCreateRequest): Promise<SpaceCreateResponse> {
    const frame = await this.conn.requestOne(Opcode.SpaceCreateReq, encodeSpaceCreate(request));
    this.expect(frame.opcode, Opcode.SpaceCreateResp, "SPACE_CREATE_RESP");
    return decodeSpaceCreateResponse(frame.payload);
  }

  /**
   * List the caller's namespace's spaces (SPACE_LIST). `crossShardComplete` is
   * `false` while the listing covers only the caller shard — treat it as a
   * partial result.
   */
  async listSpaces(request: SpaceListRequest): Promise<SpaceListResponse> {
    const frame = await this.conn.requestOne(Opcode.SpaceListReq, encodeSpaceList(request));
    this.expect(frame.opcode, Opcode.SpaceListResp, "SPACE_LIST_RESP");
    return decodeSpaceListResponse(frame.payload);
  }

  /**
   * GDPR-erase the caller's effective space (SPACE_DELETE): remove every row
   * under `(namespace, space)`. Hard and immediate.
   */
  async deleteSpace(request: SpaceDeleteRequest): Promise<SpaceDeleteResponse> {
    const frame = await this.conn.requestOne(Opcode.SpaceDeleteReq, encodeSpaceDelete(request));
    this.expect(frame.opcode, Opcode.SpaceDeleteResp, "SPACE_DELETE_RESP");
    return decodeSpaceDeleteResponse(frame.payload);
  }

  /**
   * Provision a session under the caller's effective space (SESSION_CREATE).
   * Idempotent: a create for an existing session returns the existing row with
   * `created = false`.
   */
  async createSession(request: SessionCreateRequest): Promise<SessionCreateResponse> {
    const frame = await this.conn.requestOne(Opcode.SessionCreateReq, encodeSessionCreate(request));
    this.expect(frame.opcode, Opcode.SessionCreateResp, "SESSION_CREATE_RESP");
    return decodeSessionCreateResponse(frame.payload);
  }

  /**
   * List one `(namespace, space)`'s sessions newest-first (SESSION_LIST).
   * A first-class end-user feature for enumerating a space's conversations/runs.
   */
  async listSessions(request: SessionListRequest): Promise<SessionListResponse> {
    const frame = await this.conn.requestOne(Opcode.SessionListReq, encodeSessionList(request));
    this.expect(frame.opcode, Opcode.SessionListResp, "SESSION_LIST_RESP");
    return decodeSessionListResponse(frame.payload);
  }

  /**
   * Remove a session's memories + graph rows (SESSION_DELETE). Defaults to soft
   * (7-day grace); set `hard = true` to zero immediately. The default session
   * (`sessionId = 0`) is non-deletable.
   */
  async deleteSession(request: SessionDeleteRequest): Promise<SessionDeleteResponse> {
    const frame = await this.conn.requestOne(Opcode.SessionDeleteReq, encodeSessionDelete(request));
    this.expect(frame.opcode, Opcode.SessionDeleteResp, "SESSION_DELETE_RESP");
    return decodeSessionDeleteResponse(frame.payload);
  }

  /**
   * Export the caller's typed graph (GRAPH_FETCH), flattening every streamed
   * frame's nodes + edges into two ordered lists. Nodes/edges may repeat across
   * pages (completeness, not disjointness) — dedup by id if needed. For the raw
   * streamed frames (cursors, `isFinal`), use {@link graphFetchFrames}.
   */
  async graphFetch(
    request: GraphFetchRequest,
  ): Promise<{ nodes: GraphNode[]; edges: GraphEdge[] }> {
    const frames = await this.graphFetchFrames(request);
    return {
      nodes: frames.flatMap((f) => f.nodes),
      edges: frames.flatMap((f) => f.edges),
    };
  }

  /**
   * Export the typed graph, returning each decoded GRAPH_FETCH_RESP frame as
   * streamed (preserving `nextCursor` / `isFinal`).
   */
  async graphFetchFrames(request: GraphFetchRequest): Promise<GraphFetchResponseFrame[]> {
    return this.streamed(
      Opcode.GraphFetchReq,
      Opcode.GraphFetchResp,
      "GRAPH_FETCH_RESP",
      encodeGraphFetch(request),
      decodeGraphFetchResponse,
    );
  }

  /** Forget a memory (soft tombstone or hard zeroing, per the request). */
  async forget(request: ForgetRequest): Promise<ForgetResponse> {
    const frame = await this.conn.requestOne(Opcode.ForgetReq, encodeForget(request));
    if (frame.opcode !== Opcode.ForgetResp) {
      throw new ProtocolError(
        `expected FORGET_RESP (0x${Opcode.ForgetResp.toString(16)}), got ` +
          `0x${frame.opcode.toString(16)}`,
      );
    }
    return decodeForgetResponse(frame.payload);
  }

  /**
   * Create a typed entity (ENTITY_CREATE). Idempotent on the name: when the
   * space already holds an entity with this name, the response carries that
   * entity's existing id rather than a conflict.
   */
  async createEntity(request: EntityCreateRequest): Promise<EntityCreateResponse> {
    const frame = await this.conn.requestOne(Opcode.EntityCreateReq, encodeEntityCreate(request));
    this.expect(frame.opcode, Opcode.EntityCreateResp, "ENTITY_CREATE_RESP");
    return decodeEntityCreateResponse(frame.payload);
  }

  /**
   * Create a statement (STATEMENT_CREATE). The response reports any
   * auto-superseded prior statement and the supersession chain root.
   */
  async createStatement(request: StatementCreateRequest): Promise<StatementCreateResponse> {
    const frame = await this.conn.requestOne(
      Opcode.StatementCreateReq,
      encodeStatementCreate(request),
    );
    this.expect(frame.opcode, Opcode.StatementCreateResp, "STATEMENT_CREATE_RESP");
    return decodeStatementCreateResponse(frame.payload);
  }

  /**
   * Replace an entity's name, aliases, and attributes (ENTITY_UPDATE).
   *
   * Refused on a created space with `InvalidArgument` (`0x0040`), "is not
   * supported on an exact space" — see {@link isUnsupportedOnExactSpace}.
   */
  async updateEntity(request: EntityUpdateRequest): Promise<EntityViewResponse> {
    const frame = await this.conn.requestOne(Opcode.EntityUpdateReq, encodeEntityUpdate(request));
    this.expect(frame.opcode, Opcode.EntityUpdateResp, "ENTITY_UPDATE_RESP");
    return decodeEntityViewResponse(frame.payload);
  }

  /**
   * Rename an entity, optionally keeping the old name as an alias (ENTITY_RENAME).
   *
   * Refused on a created space with `InvalidArgument` (`0x0040`), "is not
   * supported on an exact space" — see {@link isUnsupportedOnExactSpace}.
   */
  async renameEntity(request: EntityRenameRequest): Promise<EntityViewResponse> {
    const frame = await this.conn.requestOne(Opcode.EntityRenameReq, encodeEntityRename(request));
    this.expect(frame.opcode, Opcode.EntityRenameResp, "ENTITY_RENAME_RESP");
    return decodeEntityViewResponse(frame.payload);
  }

  /**
   * Merge two entities that are the same real-world thing (ENTITY_MERGE).
   * Reversible within the returned grace window via {@link unmergeEntity}.
   *
   * Refused on a created space with `InvalidArgument` (`0x0040`), "is not
   * supported on an exact space" — see {@link isUnsupportedOnExactSpace}.
   */
  async mergeEntities(request: EntityMergeRequest): Promise<EntityMergeResponse> {
    const frame = await this.conn.requestOne(Opcode.EntityMergeReq, encodeEntityMerge(request));
    this.expect(frame.opcode, Opcode.EntityMergeResp, "ENTITY_MERGE_RESP");
    return decodeEntityMergeResponse(frame.payload);
  }

  /**
   * Undo a merge within its grace window (ENTITY_UNMERGE).
   *
   * Refused on a created space with `InvalidArgument` (`0x0040`), "is not
   * supported on an exact space" — see {@link isUnsupportedOnExactSpace}.
   */
  async unmergeEntity(request: EntityUnmergeRequest): Promise<EntityUnmergeResponse> {
    const frame = await this.conn.requestOne(Opcode.EntityUnmergeReq, encodeEntityUnmerge(request));
    this.expect(frame.opcode, Opcode.EntityUnmergeResp, "ENTITY_UNMERGE_RESP");
    return decodeEntityUnmergeResponse(frame.payload);
  }

  /**
   * Retire an entity with an audit reason (ENTITY_TOMBSTONE). Soft: the row
   * survives but drops out of resolution and traversal.
   *
   * Refused on a created space with `InvalidArgument` (`0x0040`), "is not
   * supported on an exact space" — see {@link isUnsupportedOnExactSpace}.
   */
  async tombstoneEntity(request: EntityTombstoneRequest): Promise<EntityTombstoneResponse> {
    const frame = await this.conn.requestOne(
      Opcode.EntityTombstoneReq,
      encodeEntityTombstone(request),
    );
    this.expect(frame.opcode, Opcode.EntityTombstoneResp, "ENTITY_TOMBSTONE_RESP");
    return decodeEntityTombstoneResponse(frame.payload);
  }

  /**
   * Replace a statement with a revised one (STATEMENT_SUPERSEDE), keeping both
   * on the same chain so history is preserved.
   *
   * Refused on a created space with `InvalidArgument` (`0x0040`), "is not
   * supported on an exact space" — see {@link isUnsupportedOnExactSpace}.
   */
  async supersedeStatement(
    request: StatementSupersedeRequest,
  ): Promise<StatementSupersedeResponse> {
    const frame = await this.conn.requestOne(
      Opcode.StatementSupersedeReq,
      encodeStatementSupersede(request),
    );
    this.expect(frame.opcode, Opcode.StatementSupersedeResp, "STATEMENT_SUPERSEDE_RESP");
    return decodeStatementSupersedeResponse(frame.payload);
  }

  /**
   * Retire a statement with a coded reason (STATEMENT_TOMBSTONE). Recoverable.
   *
   * Refused on a created space with `InvalidArgument` (`0x0040`), "is not
   * supported on an exact space" — see {@link isUnsupportedOnExactSpace}.
   */
  async tombstoneStatement(request: StatementReasonRequest): Promise<StatementTombstoneResponse> {
    const frame = await this.conn.requestOne(
      Opcode.StatementTombstoneReq,
      encodeStatementReason(request),
    );
    this.expect(frame.opcode, Opcode.StatementTombstoneResp, "STATEMENT_TOMBSTONE_RESP");
    return decodeStatementTombstoneResponse(frame.payload);
  }

  /**
   * Assert a statement was wrong (STATEMENT_RETRACT). Unlike a tombstone,
   * retraction schedules a hard-zero so a genuine mistake gets scrubbed.
   *
   * Refused on a created space with `InvalidArgument` (`0x0040`), "is not
   * supported on an exact space" — see {@link isUnsupportedOnExactSpace}.
   * There a claim is corrected by writing a new memory or creating a new
   * statement.
   */
  async retractStatement(request: StatementReasonRequest): Promise<StatementRetractResponse> {
    const frame = await this.conn.requestOne(
      Opcode.StatementRetractReq,
      encodeStatementReason(request),
    );
    this.expect(frame.opcode, Opcode.StatementRetractResp, "STATEMENT_RETRACT_RESP");
    return decodeStatementRetractResponse(frame.payload);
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
   * Refused on a created space with `InvalidArgument` (`0x0040`), "is not
   * supported on an exact space" — see {@link isUnsupportedOnExactSpace}.
   * There a claim is corrected by writing a new memory or creating a new
   * statement.
   */
  async resolveStatementConflict(
    request: StatementResolveConflictRequest,
  ): Promise<StatementResolveConflictResponse> {
    const frame = await this.conn.requestOne(
      Opcode.StatementResolveConflictReq,
      encodeStatementResolveConflict(request),
    );
    this.expect(
      frame.opcode,
      Opcode.StatementResolveConflictResp,
      "STATEMENT_RESOLVE_CONFLICT_RESP",
    );
    return decodeStatementResolveConflictResponse(frame.payload);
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
   * Refused on a created space with `InvalidArgument` (`0x0040`), "is not
   * supported on an exact space" — see {@link isUnsupportedOnExactSpace}.
   * There a claim is corrected by writing a new memory or creating a new
   * statement.
   */
  async voidStatement(request: StatementVoidRequest): Promise<StatementVoidResponse> {
    const frame = await this.conn.requestOne(Opcode.StatementVoidReq, encodeStatementVoid(request));
    this.expect(frame.opcode, Opcode.StatementVoidResp, "STATEMENT_VOID_RESP");
    return decodeStatementVoidResponse(frame.payload);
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
   * Refused on a created space with `InvalidArgument` (`0x0040`), "is not
   * supported on an exact space" — see {@link isUnsupportedOnExactSpace}.
   * There a claim is corrected by writing a new memory or creating a new
   * statement.
   */
  async retierStatement(request: StatementRetierRequest): Promise<StatementRetierResponse> {
    const frame = await this.conn.requestOne(
      Opcode.StatementRetierReq,
      encodeStatementRetier(request),
    );
    this.expect(frame.opcode, Opcode.StatementRetierResp, "STATEMENT_RETIER_RESP");
    return decodeStatementRetierResponse(frame.payload);
  }

  /**
   * Walk a claim's full version chain (STATEMENT_HISTORY), flattening every
   * streamed frame's `items`. For the raw frames, use {@link statementHistoryFrames}.
   */
  async statementHistory(request: StatementHistoryRequest): Promise<StatementView[]> {
    const frames = await this.statementHistoryFrames(request);
    return frames.flatMap((f) => f.items);
  }

  /** Walk a claim's version chain, returning each decoded STATEMENT_HISTORY frame. */
  async statementHistoryFrames(
    request: StatementHistoryRequest,
  ): Promise<StatementHistoryResponseFrame[]> {
    return this.streamed(
      Opcode.StatementHistoryReq,
      Opcode.StatementHistoryResp,
      "STATEMENT_HISTORY_RESP",
      encodeStatementHistory(request),
      decodeStatementHistoryResponseFrame,
    );
  }

  /**
   * Create a relation between two entities (RELATION_CREATE).
   *
   * `evidence` must name 1 to 8 active memories in the caller's space, each id
   * the 16-byte big-endian form of an ENCODE `memoryId` — see `memoryIdBytes`. On a created space a
   * non-empty `propertiesBlob` is refused with `InvalidArgument` (`0x0040`),
   * "not supported on an exact space" — see {@link isUnsupportedOnExactSpace}.
   */
  async createRelation(request: RelationCreateRequest): Promise<RelationCreateResponse> {
    const frame = await this.conn.requestOne(
      Opcode.RelationCreateReq,
      encodeRelationCreate(request),
    );
    this.expect(frame.opcode, Opcode.RelationCreateResp, "RELATION_CREATE_RESP");
    return decodeRelationCreateResponse(frame.payload);
  }

  /**
   * Fetch one relation by id (RELATION_GET). With `followSupersession` set, the
   * server returns the current chain head when the id has been superseded.
   */
  async getRelation(request: RelationGetRequest): Promise<RelationGetResponse> {
    const frame = await this.conn.requestOne(Opcode.RelationGetReq, encodeRelationGet(request));
    this.expect(frame.opcode, Opcode.RelationGetResp, "RELATION_GET_RESP");
    return decodeRelationGetResponse(frame.payload);
  }

  /**
   * Revise a relation with a new one (RELATION_SUPERSEDE), keeping both on the
   * same chain so history is preserved.
   *
   * Refused on a created space with `InvalidArgument` (`0x0040`), "is not
   * supported on an exact space" — see {@link isUnsupportedOnExactSpace}.
   */
  async supersedeRelation(request: RelationSupersedeRequest): Promise<RelationSupersedeResponse> {
    const frame = await this.conn.requestOne(
      Opcode.RelationSupersedeReq,
      encodeRelationSupersede(request),
    );
    this.expect(frame.opcode, Opcode.RelationSupersedeResp, "RELATION_SUPERSEDE_RESP");
    return decodeRelationSupersedeResponse(frame.payload);
  }

  /**
   * Soft-retire a relation with an audit reason (RELATION_TOMBSTONE). The row
   * survives but drops out of traversal.
   *
   * Refused on a created space with `InvalidArgument` (`0x0040`), "is not
   * supported on an exact space" — see {@link isUnsupportedOnExactSpace}.
   */
  async tombstoneRelation(request: RelationTombstoneRequest): Promise<RelationTombstoneResponse> {
    const frame = await this.conn.requestOne(
      Opcode.RelationTombstoneReq,
      encodeRelationTombstone(request),
    );
    this.expect(frame.opcode, Opcode.RelationTombstoneResp, "RELATION_TOMBSTONE_RESP");
    return decodeRelationTombstoneResponse(frame.payload);
  }

  /**
   * Multi-hop walk of the relation graph from an entity (RELATION_TRAVERSE),
   * flattening every streamed frame's `paths`. For the raw frames (with
   * `truncated` / `totalPaths`), use {@link traverseRelationsFrames}.
   */
  async traverseRelations(request: RelationTraverseRequest): Promise<TraversalPathWire[]> {
    const frames = await this.traverseRelationsFrames(request);
    return frames.flatMap((f) => f.paths);
  }

  /** Traverse the relation graph, returning each decoded RELATION_TRAVERSE frame. */
  async traverseRelationsFrames(
    request: RelationTraverseRequest,
  ): Promise<RelationTraverseResponseFrame[]> {
    return this.streamed(
      Opcode.RelationTraverseReq,
      Opcode.RelationTraverseResp,
      "RELATION_TRAVERSE_RESP",
      encodeRelationTraverse(request),
      decodeRelationTraverseResponse,
    );
  }

  /**
   * Upload a schema document (SCHEMA_UPLOAD). With `dryRun` set the server
   * validates without applying; the response carries any validation errors and
   * a backward-compatibility verdict.
   */
  async uploadSchema(request: SchemaUploadRequest): Promise<SchemaUploadResponse> {
    const frame = await this.conn.requestOne(Opcode.SchemaUploadReq, encodeSchemaUpload(request));
    this.expect(frame.opcode, Opcode.SchemaUploadResp, "SCHEMA_UPLOAD_RESP");
    return decodeSchemaUploadResponse(frame.payload);
  }

  /** Return a query's plan without running it (QUERY_EXPLAIN). */
  async queryExplain(request: QueryExplainRequest): Promise<QueryExplainResponse> {
    const frame = await this.conn.requestOne(Opcode.QueryExplainReq, encodeQueryExplain(request));
    this.expect(frame.opcode, Opcode.QueryExplainResp, "QUERY_EXPLAIN_RESP");
    return decodeQueryExplainResponse(frame.payload);
  }

  /** Run a query and return its per-stage execution trace (QUERY_TRACE). */
  async queryTrace(request: QueryTraceRequest): Promise<QueryTraceResponse> {
    const frame = await this.conn.requestOne(Opcode.QueryTraceReq, encodeQueryTrace(request));
    this.expect(frame.opcode, Opcode.QueryTraceResp, "QUERY_TRACE_RESP");
    return decodeQueryTraceResponse(frame.payload);
  }

  /** Materialize a procedural-memory system block (MATERIALIZE_PROCEDURAL). */
  async materializeProcedural(
    request: MaterializeProceduralRequest,
  ): Promise<MaterializeProceduralResponse> {
    const frame = await this.conn.requestOne(
      Opcode.MaterializeProceduralReq,
      encodeMaterializeProcedural(request),
    );
    this.expect(frame.opcode, Opcode.MaterializeProceduralResp, "MATERIALIZE_PROCEDURAL_RESP");
    return decodeMaterializeProceduralResponse(frame.payload);
  }

  /** Create or reweight an edge between two memories (LINK). */
  async link(request: LinkRequest): Promise<LinkResponse> {
    const frame = await this.conn.requestOne(Opcode.LinkReq, encodeLink(request));
    this.expect(frame.opcode, Opcode.LinkResp, "LINK_RESP");
    return decodeLinkResponse(frame.payload);
  }

  /** Remove an edge identified by `(source, kind, target)` (UNLINK). Idempotent. */
  async unlink(request: UnlinkRequest): Promise<UnlinkResponse> {
    const frame = await this.conn.requestOne(Opcode.UnlinkReq, encodeUnlink(request));
    this.expect(frame.opcode, Opcode.UnlinkResp, "UNLINK_RESP");
    return decodeUnlinkResponse(frame.payload);
  }

  /**
   * Introspect the connected shard's live capabilities (GET_CAPABILITIES):
   * whether the reranker is loaded, which extractor tiers are enabled, the
   * active user schema namespaces, and the embedding dimensionality.
   * Passing `actAs` makes the server filter `schemaNamespaces` to that
   * tenant's effective namespace, which a shared-pool caller needs when acting
   * for a tenant.
   */
  async capabilities(request: GetCapabilitiesRequest = {}): Promise<GetCapabilitiesResponse> {
    const frame = await this.conn.requestOne(
      Opcode.GetCapabilitiesReq,
      encodeGetCapabilities(request),
    );
    this.expect(frame.opcode, Opcode.GetCapabilitiesResp, "GET_CAPABILITIES_RESP");
    return decodeGetCapabilitiesResponse(frame.payload);
  }

  /**
   * List the entity types the caller's scope resolves (ENTITY_TYPE_LIST): the
   * built-ins, the tenant's declared types, and any the extractor coined —
   * each with the `entityTypeId` that ENTITY_CREATE and ENTITY_LIST take.
   */
  async entityTypeList(request: EntityTypeListRequest = {}): Promise<EntityTypeListResponseFrame> {
    const frame = await this.conn.requestOne(
      Opcode.EntityTypeListReq,
      encodeEntityTypeList(request),
    );
    this.expect(frame.opcode, Opcode.EntityTypeListResp, "ENTITY_TYPE_LIST_RESP");
    return decodeEntityTypeListResponse(frame.payload);
  }

  /**
   * List the always-on extractors registered on the connected shard
   * (EXTRACTOR_LIST). Read-only introspection: extraction is always-on, so
   * there is no enable/disable; the request carries only the optional `actAs`
   * identity field for scoping. Each row carries the extractor's id, namespace,
   * name, tier kind, schema version, and creation timestamp.
   */
  async extractorList(request: ExtractorListRequest = {}): Promise<ExtractorListResponseFrame> {
    const frame = await this.conn.requestOne(Opcode.ExtractorListReq, encodeExtractorList(request));
    this.expect(frame.opcode, Opcode.ExtractorListResp, "EXTRACTOR_LIST_RESP");
    return decodeExtractorListResponse(frame.payload);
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
  async getEntity(request: EntityGetRequest): Promise<EntityGetResponse> {
    const frame = await this.conn.requestOne(Opcode.EntityGetReq, encodeEntityGet(request));
    this.expect(frame.opcode, Opcode.EntityGetResp, "ENTITY_GET_RESP");
    return decodeEntityGetResponse(frame.payload);
  }

  /**
   * Resolve a candidate name to an entity (ENTITY_RESOLVE). The server
   * currently requires `entityTypeHint !== 0` and resolves by exact canonical
   * name; `allowCreate` lets it mint a new entity on a miss.
   */
  async resolveEntity(request: EntityResolveRequest): Promise<EntityResolveResponse> {
    const frame = await this.conn.requestOne(Opcode.EntityResolveReq, encodeEntityResolve(request));
    this.expect(frame.opcode, Opcode.EntityResolveResp, "ENTITY_RESOLVE_RESP");
    return decodeEntityResolveResponse(frame.payload);
  }

  /**
   * Fetch one statement by id (STATEMENT_GET). With `followSupersession` set,
   * the server may redirect to the current entry in the chain.
   */
  async getStatement(request: StatementGetRequest): Promise<StatementGetResponse> {
    const frame = await this.conn.requestOne(Opcode.StatementGetReq, encodeStatementGet(request));
    this.expect(frame.opcode, Opcode.StatementGetResp, "STATEMENT_GET_RESP");
    return decodeStatementGetResponse(frame.payload);
  }

  /** Fetch one schema version (SCHEMA_GET). `version === 0` selects the active. */
  async getSchema(request: SchemaGetRequest): Promise<SchemaGetResponse> {
    const frame = await this.conn.requestOne(Opcode.SchemaGetReq, encodeSchemaGet(request));
    this.expect(frame.opcode, Opcode.SchemaGetResp, "SCHEMA_GET_RESP");
    return decodeSchemaGetResponse(frame.payload);
  }

  /** Validate a schema document without persisting it (SCHEMA_VALIDATE). */
  async validateSchema(request: SchemaValidateRequest): Promise<SchemaValidateResponse> {
    const frame = await this.conn.requestOne(
      Opcode.SchemaValidateReq,
      encodeSchemaValidate(request),
    );
    this.expect(frame.opcode, Opcode.SchemaValidateResp, "SCHEMA_VALIDATE_RESP");
    return decodeSchemaValidateResponse(frame.payload);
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
  async replaceSchema(request: SchemaReplaceRequest): Promise<SchemaReplaceResponse> {
    const frame = await this.conn.requestOne(Opcode.SchemaReplaceReq, encodeSchemaReplace(request));
    this.expect(frame.opcode, Opcode.SchemaReplaceResp, "SCHEMA_REPLACE_RESP");
    return decodeSchemaReplaceResponse(frame.payload);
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
  async dropSchema(request: SchemaDropRequest): Promise<SchemaDropResponse> {
    const frame = await this.conn.requestOne(Opcode.SchemaDropReq, encodeSchemaDrop(request));
    this.expect(frame.opcode, Opcode.SchemaDropResp, "SCHEMA_DROP_RESP");
    return decodeSchemaDropResponse(frame.payload);
  }

  /**
   * Register (or replace) this namespace's own LLM provider key.
   *
   * Brain's extraction stage (and HyPE, where it runs) calls an LLM, and under
   * bring-your-own-key that call bills to the key registered here. A
   * deployment holds no provider credential of its own, so this is what makes
   * those stages able to run — and until one is registered, ENCODE is refused
   * with `LlmCredentialMissing`.
   *
   * The SDK refuses this call before sending unless the connection uses
   * TLS (including mTLS) or the connected peer is loopback. The
   * key is sealed on arrival and never returned: the response carries its
   * last-four display suffix instead. That suffix is a small amount of key
   * material and must be treated as sensitive, not as an opaque identifier.
   */
  async putLlmCredential(request: LlmCredentialPutRequest): Promise<LlmCredentialPutResponse> {
    if (!this.conn.canSendProviderKeys) throw new InsecureTransport();
    const frame = await this.conn.requestOne(
      Opcode.LlmCredentialPutReq,
      encodeLlmCredentialPut(request),
    );
    this.expect(frame.opcode, Opcode.LlmCredentialPutResp, "LLM_CREDENTIAL_PUT_RESP");
    return decodeLlmCredentialPutResponse(frame.payload);
  }

  /**
   * What this namespace has installed (LLM_CREDENTIAL_GET).
   *
   * Answers with the provider, the model and the key's last-four display
   * suffix. The suffix is a small amount of sensitive key material, not an
   * opaque identifier. `credential` is `null` until the namespace registers one.
   */
  async getLlmCredential(request: LlmCredentialGetRequest): Promise<LlmCredentialGetResponse> {
    const frame = await this.conn.requestOne(
      Opcode.LlmCredentialGetReq,
      encodeLlmCredentialGet(request),
    );
    this.expect(frame.opcode, Opcode.LlmCredentialGetResp, "LLM_CREDENTIAL_GET_RESP");
    return decodeLlmCredentialGetResponse(frame.payload);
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
  ): Promise<LlmCredentialDeleteResponse> {
    const frame = await this.conn.requestOne(
      Opcode.LlmCredentialDeleteReq,
      encodeLlmCredentialDelete(request),
    );
    this.expect(frame.opcode, Opcode.LlmCredentialDeleteResp, "LLM_CREDENTIAL_DELETE_RESP");
    return decodeLlmCredentialDeleteResponse(frame.payload);
  }

  /**
   * Exercise the registered key against its provider.
   *
   * Resolves with an outcome rather than rejecting: a key the provider refuses
   * is a *successful* verification that says the key is bad. Worth calling
   * right after registering one — the alternative first signal of a bad key is
   * thin recall, several derivation stages later, where nobody is looking.
   */
  async verifyLlmCredential(
    request: LlmCredentialVerifyRequest,
  ): Promise<LlmCredentialVerifyResponse> {
    const frame = await this.conn.requestOne(
      Opcode.LlmCredentialVerifyReq,
      encodeLlmCredentialVerify(request),
    );
    this.expect(frame.opcode, Opcode.LlmCredentialVerifyResp, "LLM_CREDENTIAL_VERIFY_RESP");
    return decodeLlmCredentialVerifyResponse(frame.payload);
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
  ): Promise<EmbedCredentialPutResponse> {
    if (!this.conn.canSendProviderKeys) throw new InsecureTransport();
    const frame = await this.conn.requestOne(
      Opcode.EmbedCredentialPutReq,
      encodeEmbedCredentialPut(request),
    );
    this.expect(frame.opcode, Opcode.EmbedCredentialPutResp, "EMBED_CREDENTIAL_PUT_RESP");
    return decodeEmbedCredentialPutResponse(frame.payload);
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
  ): Promise<EmbedCredentialGetResponse> {
    const frame = await this.conn.requestOne(
      Opcode.EmbedCredentialGetReq,
      encodeEmbedCredentialGet(request),
    );
    this.expect(frame.opcode, Opcode.EmbedCredentialGetResp, "EMBED_CREDENTIAL_GET_RESP");
    return decodeEmbedCredentialGetResponse(frame.payload);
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
  ): Promise<EmbedCredentialDeleteResponse> {
    const frame = await this.conn.requestOne(
      Opcode.EmbedCredentialDeleteReq,
      encodeEmbedCredentialDelete(request),
    );
    this.expect(frame.opcode, Opcode.EmbedCredentialDeleteResp, "EMBED_CREDENTIAL_DELETE_RESP");
    return decodeEmbedCredentialDeleteResponse(frame.payload);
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
  async txnBegin(request: TxnBeginRequest): Promise<TxnBeginResponse> {
    const frame = await this.conn.requestOne(Opcode.TxnBegin, encodeTxnBegin(request));
    this.expect(frame.opcode, Opcode.TxnBeginResp, "TXN_BEGIN_RESP");
    return decodeTxnBeginResponse(frame.payload);
  }

  /** Commit a transaction (TXN_COMMIT). */
  async txnCommit(request: TxnCommitRequest): Promise<TxnCommitResponse> {
    const frame = await this.conn.requestOne(Opcode.TxnCommit, encodeTxnCommit(request));
    this.expect(frame.opcode, Opcode.TxnCommitResp, "TXN_COMMIT_RESP");
    return decodeTxnCommitResponse(frame.payload);
  }

  /** Abort a transaction (TXN_ABORT), discarding its buffered operations. */
  async txnAbort(request: TxnAbortRequest): Promise<TxnAbortResponse> {
    const frame = await this.conn.requestOne(Opcode.TxnAbort, encodeTxnAbort(request));
    this.expect(frame.opcode, Opcode.TxnAbortResp, "TXN_ABORT_RESP");
    return decodeTxnAbortResponse(frame.payload);
  }

  /**
   * Plan a path from `start` to `goal` (PLAN), flattening every streamed
   * frame's `steps` into one ordered list. For the raw frames (`isFinal`,
   * terminal `planStatus`), use {@link planFrames}.
   */
  async plan(request: PlanRequest): Promise<PlanStep[]> {
    const frames = await this.planFrames(request);
    return frames.flatMap((f) => f.steps);
  }

  /** Plan a path, returning each decoded PLAN_RESP frame. */
  async planFrames(request: PlanRequest): Promise<PlanResponseFrame[]> {
    return this.streamed(
      Opcode.PlanReq,
      Opcode.PlanResp,
      "PLAN_RESP",
      encodePlan(request),
      decodePlanResponse,
    );
  }

  /**
   * Reason about an observation (REASON), flattening every streamed frame's
   * `inferences`. For the raw frames, use {@link reasonFrames}.
   */
  async reason(request: ReasonRequest): Promise<InferenceStep[]> {
    const frames = await this.reasonFrames(request);
    return frames.flatMap((f) => f.inferences);
  }

  /** Reason about an observation, returning each decoded REASON_RESP frame. */
  async reasonFrames(request: ReasonRequest): Promise<ReasonResponseFrame[]> {
    return this.streamed(
      Opcode.ReasonReq,
      Opcode.ReasonResp,
      "REASON_RESP",
      encodeReason(request),
      decodeReasonResponse,
    );
  }

  /**
   * List entities (ENTITY_LIST), flattening every streamed frame's `items`.
   * For the raw frames (cursors, cumulative counts), use {@link listEntitiesFrames}.
   */
  async listEntities(request: EntityListRequest): Promise<EntityListItem[]> {
    const frames = await this.listEntitiesFrames(request);
    return frames.flatMap((f) => f.items);
  }

  /** List entities, returning each decoded ENTITY_LIST_RESP frame. */
  async listEntitiesFrames(request: EntityListRequest): Promise<EntityListResponseFrame[]> {
    return this.streamed(
      Opcode.EntityListReq,
      Opcode.EntityListResp,
      "ENTITY_LIST_RESP",
      encodeEntityList(request),
      decodeEntityListResponse,
    );
  }

  /** List statements (STATEMENT_LIST), flattening every frame's `items`. */
  async listStatements(request: StatementListRequest): Promise<StatementView[]> {
    const frames = await this.listStatementsFrames(request);
    return frames.flatMap((f) => f.items);
  }

  /** List statements, returning each decoded STATEMENT_LIST_RESP frame. */
  async listStatementsFrames(request: StatementListRequest): Promise<StatementListResponseFrame[]> {
    return this.streamed(
      Opcode.StatementListReq,
      Opcode.StatementListResp,
      "STATEMENT_LIST_RESP",
      encodeStatementList(request),
      decodeStatementListResponse,
    );
  }

  /** List relations from an entity (RELATION_LIST_FROM), flattening `items`. */
  async listRelationsFrom(request: RelationListFromRequest): Promise<RelationView[]> {
    const frames = await this.listRelationsFromFrames(request);
    return frames.flatMap((f) => f.items);
  }

  /** List relations from an entity, returning each decoded frame. */
  async listRelationsFromFrames(
    request: RelationListFromRequest,
  ): Promise<RelationListFromResponseFrame[]> {
    return this.streamed(
      Opcode.RelationListFromReq,
      Opcode.RelationListFromResp,
      "RELATION_LIST_FROM_RESP",
      encodeRelationListFrom(request),
      decodeRelationListFromResponse,
    );
  }

  /** List relations to an entity (RELATION_LIST_TO), flattening `items`. */
  async listRelationsTo(request: RelationListToRequest): Promise<RelationView[]> {
    const frames = await this.listRelationsToFrames(request);
    return frames.flatMap((f) => f.items);
  }

  /** List relations to an entity, returning each decoded frame. */
  async listRelationsToFrames(
    request: RelationListToRequest,
  ): Promise<RelationListToResponseFrame[]> {
    return this.streamed(
      Opcode.RelationListToReq,
      Opcode.RelationListToResp,
      "RELATION_LIST_TO_RESP",
      encodeRelationListTo(request),
      decodeRelationListToResponse,
    );
  }

  /** List schema versions in a namespace (SCHEMA_LIST), flattening `items`. */
  async listSchemas(request: SchemaListRequest): Promise<SchemaListItemWire[]> {
    const frames = await this.listSchemasFrames(request);
    return frames.flatMap((f) => f.items);
  }

  /** List schema versions, returning each decoded SCHEMA_LIST_RESP frame. */
  async listSchemasFrames(request: SchemaListRequest): Promise<SchemaListResponseFrame[]> {
    return this.streamed(
      Opcode.SchemaListReq,
      Opcode.SchemaListResp,
      "SCHEMA_LIST_RESP",
      encodeSchemaList(request),
      decodeSchemaListResponse,
    );
  }

  /**
   * Open a long-lived change-feed subscription (SUBSCRIBE). Returns a
   * {@link Subscription} the caller drains with `nextEvent()` (or `for await`);
   * call `unsubscribe()` for a clean teardown.
   */
  async subscribe(request: SubscribeRequest): Promise<Subscription> {
    return this.conn.subscribe(request);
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
  ): Promise<T[]> {
    const frames = await this.conn.request(reqOpcode, payload);
    return frames.map((frame: Frame) => {
      this.expect(frame.opcode, respOpcode, respName);
      return decode(frame.payload);
    });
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
  ): Promise<admin.AdminListMergeProposalsResponse> {
    const frame = await this.#conn.requestOne(
      Opcode.AdminListMergeProposalsReq,
      admin.encodeAdminListMergeProposals(request),
    );
    if (frame.opcode !== Opcode.AdminListMergeProposalsResp) {
      throw new ProtocolError(
        `expected AdminListMergeProposalsResp, got 0x${frame.opcode.toString(16)}`,
      );
    }
    return admin.decodeAdminListMergeProposalsResponse(frame.payload);
  }

  /** Approve a pending proposal and merge its entities. Requires `can_admin`.
   * Unknown, out-of-scope, or terminal proposals are refused. Reuse `requestId` on retry. */
  async approveMerge(
    request: admin.AdminApproveMergeRequest,
  ): Promise<admin.AdminApproveMergeResponse> {
    const frame = await this.#conn.requestOne(
      Opcode.AdminApproveMergeReq,
      admin.encodeAdminApproveMerge(request),
    );
    if (frame.opcode !== Opcode.AdminApproveMergeResp) {
      throw new ProtocolError(`expected AdminApproveMergeResp, got 0x${frame.opcode.toString(16)}`);
    }
    return admin.decodeAdminApproveMergeResponse(frame.payload);
  }

  /** Reject a pending proposal, leaving its entities untouched. Requires `can_admin`.
   * Unknown, out-of-scope, or terminal proposals are refused. Reuse `requestId` on retry. */
  async rejectMerge(
    request: admin.AdminRejectMergeRequest,
  ): Promise<admin.AdminRejectMergeResponse> {
    const frame = await this.#conn.requestOne(
      Opcode.AdminRejectMergeReq,
      admin.encodeAdminRejectMerge(request),
    );
    if (frame.opcode !== Opcode.AdminRejectMergeResp) {
      throw new ProtocolError(`expected AdminRejectMergeResp, got 0x${frame.opcode.toString(16)}`);
    }
    return admin.decodeAdminRejectMergeResponse(frame.payload);
  }

  /** List open Fact-vs-Fact contradictions. Requires `can_admin`.
   * Zero limit requests the server default. */
  async listPendingContradictions(
    request: admin.AdminListPendingContradictionsRequest,
  ): Promise<admin.AdminListPendingContradictionsResponse> {
    const frame = await this.#conn.requestOne(
      Opcode.AdminListPendingContradictionsReq,
      admin.encodeAdminListPendingContradictions(request),
    );
    if (frame.opcode !== Opcode.AdminListPendingContradictionsResp) {
      throw new ProtocolError(
        `expected AdminListPendingContradictionsResp, got 0x${frame.opcode.toString(16)}`,
      );
    }
    return admin.decodeAdminListPendingContradictionsResponse(frame.payload);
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
