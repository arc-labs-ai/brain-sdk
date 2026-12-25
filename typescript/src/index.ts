/**
 * @brain-db/sdk — hand-written TypeScript client for the Brain memory database.
 *
 * Speaks Brain's BRNF wire protocol (31-byte frame header + CBOR payload +
 * optional trailing little-endian f32 vector section) directly. No dependency
 * on Brain's internal code; the wire protocol is the only contract.
 *
 * Public surface: the high-level {@link BrainClient} (every verb — encode /
 * recall / forget, typed-graph create + read, schema, link / unlink, plan /
 * reason, txn, subscribe), the multiplexed {@link MuxConnection} and
 * {@link Subscription}, the connection {@link Pool}, the retry combinator,
 * request builders, the error taxonomy, and the wire layer (frame codec, CBOR
 * codec, opcodes, typed payload structs).
 */

// Native wire layer, including source context and the canonical assertion and receipt types.
export * from "./wire/frame.js";
export * from "./wire/opcode.js";
export * from "./wire/cbor.js";
export * from "./wire/types.js";
export type * from "./wire/recall-trace.js";

// Client + transport layers.
export {
  BrainClient,
  OperatorClient,
  OperatorCredentials,
  deriveSpaceId,
  DEFAULT_DERIVED_WRITE_TIMEOUT_MS,
} from "./client.js";
export type { Auth, ClientConfig, ConnectionInfo, WaitSettledOptions } from "./client.js";
export {
  brainUrlFromEnv,
  parseBrainUrl,
  brainHttpClientFromEnv,
  brainHttpClientFromUrl,
} from "./url.js";
export type { BrainUrl, BrainUrlEndpoint, BrainUrlParts, BrainUrlSslMode } from "./url.js";
export { MuxConnection, Subscription } from "./mux.js";
export type { HandshakeOutcome } from "./connection.js";
export { Pool } from "./pool.js";
export { DEFAULT_RETRY_POLICY, NO_RETRY, backoffMs, withRetry } from "./retry.js";
export type { RetryPolicy } from "./retry.js";
export { EncodeBuilder, ForgetBuilder, RecallBuilder } from "./verbs.js";
export { MEMORY_ID_BYTES, memoryIdBytes, memoryIdFromBytes } from "./memory-id.js";
export {
  BrainError,
  BrainUrlError,
  BrainTimeout,
  ConnectionClosed,
  InsecureTransport,
  TransportError,
  ProtocolError,
  ServerError,
  AdminPermissionRequired,
  isRetryable,
  isActAsDenied,
  isLlmCredentialBaseUrlKeyRequired,
  isLlmCredentialMissing,
  isLlmCredentialUnavailable,
  isShardStorageFaulted,
  invalidField,
  isSpaceNotFound,
  isUnsupportedOnExactSpace,
} from "./errors.js";

// HTTP tier — the hosted-edge client (talks to `brain-edge` / the Arc gateway).
// The contract types are namespaced under `http` to avoid colliding with the
// wire types (`PlanStep`, `Capabilities`, …) exported above.
export {
  BrainHttpClient,
  BrainHttpError,
  InsecureTransport as HttpInsecureTransport,
  isSpaceForbidden as isHttpSpaceForbidden,
  isSpaceInvalid as isHttpSpaceInvalid,
  isSpaceLimitReached as isHttpSpaceLimitReached,
  isSpaceNotApplicable as isHttpSpaceNotApplicable,
  isSpaceNotFound as isHttpSpaceNotFound,
  isSpaceRequired as isHttpSpaceRequired,
  isUnsupportedOnExactSpace as isHttpUnsupportedOnExactSpace,
  DEFAULT_HTTP_RETRY,
  NO_HTTP_RETRY,
} from "./http/index.js";
export type {
  BrainHttpClientOptions,
  HttpRetryPolicy,
  RequestOptions,
  StreamOptions,
} from "./http/client.js";
export type { LlmCredentialBaseUrlProblem } from "./http/errors.js";
export * as http from "./http/types.js";

export { SDK_VERSION } from "./version.js";

export type {
  Answered,
  CallOptions,
  Receipt,
  ResponseEnvelope,
  TraceContext,
} from "./wire/envelope.js";
