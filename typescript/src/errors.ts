/**
 * Client error taxonomy.
 *
 * Every connection operation rejects with a `BrainError` (or a subclass) on
 * failure. The subclasses separate the layers a caller reacts to differently:
 * a protocol-sequence violation, a structured error the server returned,
 * version negotiation failure, a clean peer close, and a timeout. Frame-codec
 * failures keep throwing `FrameError` from the wire layer (a corrupt frame is
 * fatal for the connection). `isRetryable` reads the server category so a
 * future retry policy can branch on it.
 */

import { INSECURE_TRANSPORT_MESSAGE } from "./credential-transport.js";
import { ErrorCategoryWire, WireErrorCode, type ErrorResponse } from "./wire/types.js";

/** Base class for every client-side failure. */
export class BrainError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "BrainError";
  }
}

/** A provider key was refused before sending because the transport is insecure. */
export class InsecureTransport extends BrainError {
  constructor() {
    super(INSECURE_TRANSPORT_MESSAGE);
    this.name = "InsecureTransport";
  }
}

/** A connection URL was rejected before any network operation was attempted. */
export class BrainUrlError extends BrainError {
  constructor(
    public readonly code: string,
    message: string,
  ) {
    super(message);
    this.name = "BrainUrlError";
  }
}

/**
 * The peer broke the protocol sequence — e.g. an unexpected opcode where the
 * handshake expects WELCOME, or a response on an unknown stream.
 */
export class ProtocolError extends BrainError {
  constructor(message: string) {
    super(message);
    this.name = "ProtocolError";
  }
}

/**
 * A socket-level I/O failure — a reset, a broken pipe, a DNS or connect error.
 *
 * Distinct from {@link ConnectionClosed}, which is an orderly close. This is
 * the counterpart of Rust's `BrainError::Io` and Python's `OSError`, both of
 * which their `is_retryable` treats as transient. TypeScript had no such class:
 * a socket `error` event became a bare {@link BrainError}, which
 * {@link isRetryable} answers `false` for — so an ECONNRESET mid-request was
 * retried by two SDKs and not by this one.
 */
export class TransportError extends BrainError {
  constructor(message: string) {
    super(message);
    this.name = "TransportError";
  }
}

/** The peer closed the connection. */
export class ConnectionClosed extends BrainError {
  constructor(message = "connection closed by peer") {
    super(message);
    this.name = "ConnectionClosed";
  }
}

/** An operation did not complete within its deadline. */
export class BrainTimeout extends BrainError {
  constructor(public readonly timeoutMs: number) {
    super(`operation timed out after ${timeoutMs}ms`);
    this.name = "BrainTimeout";
  }
}

/** The server chose a wire version the client did not offer. */
export class VersionMismatch extends BrainError {
  constructor(
    public readonly chosen: number,
    public readonly supported: number[],
  ) {
    super(`version mismatch: server chose ${chosen}, client supports [${supported.join(", ")}]`);
    this.name = "VersionMismatch";
  }
}

/**
 * The server returned a structured ERROR frame. The full payload is preserved
 * for code/category branching and `retryAfterMs`.
 */
export class ServerError extends BrainError {
  readonly code: number;
  readonly category: ErrorCategoryWire;
  readonly retryAfterMs: number | null;
  readonly response: ErrorResponse;

  constructor(response: ErrorResponse) {
    super(
      `server error [code=0x${response.code.toString(16).padStart(4, "0")} ` +
        `category=${response.category}]: ${response.message}`,
    );
    this.name = "ServerError";
    this.code = response.code;
    this.category = response.category;
    this.retryAfterMs = response.retryAfterMs;
    this.response = response;
  }
}

/** The credential lacks the `can_admin` permission required by the call. */
export class AdminPermissionRequired extends ServerError {
  readonly permission = "can_admin";

  constructor(response: ErrorResponse) {
    super(response);
    this.name = "AdminPermissionRequired";
    this.message = `admin permission required: credential lacks can_admin: ${response.message}`;
  }
}

/** Preserve the server payload and classify admin permission refusals. */
export function serverError(response: ErrorResponse): ServerError {
  return response.code === Number(WireErrorCode.AdminPermissionRequired)
    ? new AdminPermissionRequired(response)
    : new ServerError(response);
}

/**
 * Whether retrying the operation could plausibly succeed. A transient
 * transport drop or timeout, or a resource-exhaustion / unavailable server
 * verdict, is retryable; a malformed-input or auth verdict is not. This is the
 * category signal the `withRetry` combinator consults.
 */
export function isRetryable(err: unknown): boolean {
  if (err instanceof AdminPermissionRequired) return false;
  if (
    err instanceof ConnectionClosed ||
    err instanceof BrainTimeout ||
    // Matches Rust's `BrainError::Io` and Python's `OSError` arms.
    err instanceof TransportError
  ) {
    return true;
  }
  if (err instanceof ServerError) {
    return (
      err.category === ErrorCategoryWire.ResourceExhausted ||
      err.category === ErrorCategoryWire.Unavailable
    );
  }
  return false;
}

/**
 * Whether the failure is a missing BYOK provider credential
 * (`LlmCredentialMissing`, `0x0066`): the write's namespace has no LLM
 * provider key registered.
 *
 * **Never retryable** — retrying cannot create a key. Brain refuses the write
 * rather than storing a memory it cannot ground, because extraction is
 * mandatory; an admitted write would land as text with no entities or
 * statements and recall would quietly degrade. Surface this to the
 * operator as "register a provider key", not as a transient failure.
 */
export function isLlmCredentialMissing(err: unknown): boolean {
  // See `isActAsDenied` for why `code` is compared as a plain number.
  // eslint-disable-next-line @typescript-eslint/no-unsafe-enum-comparison
  return err instanceof ServerError && err.code === WireErrorCode.LlmCredentialMissing;
}

/**
 * Whether the failure is a transient BYOK credential-resolution failure
 * (`LlmCredentialUnavailable`, `0x0095`): the sealed credential store could
 * not be read, or opening the sealed secret failed transiently.
 *
 * **Retryable**, unlike {@link isLlmCredentialMissing}. Treating the two the
 * same would either hammer an endpoint that can never succeed, or permanently
 * fail a write whose tenant has a perfectly good key.
 */
export function isLlmCredentialUnavailable(err: unknown): boolean {
  // eslint-disable-next-line @typescript-eslint/no-unsafe-enum-comparison
  return err instanceof ServerError && err.code === WireErrorCode.LlmCredentialUnavailable;
}

/**
 * Whether the shard's write-ahead log has latched into a terminal faulted
 * state (`ShardStorageFaulted`, `0x00A0`, category `OperatorIntervention`).
 *
 * **Terminal, and not transient.** The shard keeps answering this way until
 * its process is restarted, so retrying cannot make progress — only operator
 * action clears it. {@link isRetryable} already returns `false` for it,
 * because that function is an allowlist over `ResourceExhausted` and
 * `Unavailable`.
 *
 * Deliberately distinct from the `Unavailable`-category shard errors
 * (`ShardUnavailable` / `Restarting` / `Maintenance`), which *do* clear on
 * their own. Surface this one to a human as an outage needing attention
 * rather than as a blip, and do not fold it into a generic "server busy" path.
 */
export function isShardStorageFaulted(err: unknown): boolean {
  // eslint-disable-next-line @typescript-eslint/no-unsafe-enum-comparison
  return err instanceof ServerError && err.code === WireErrorCode.ShardStorageFaulted;
}

/**
 * For a validation refusal, the name of the request field the server rejected
 * — `"text"`, `"title"`, and so on — or `null` when this is not an
 * `InvalidArgument` or the server named no field.
 *
 * `InvalidArgument` (`0x0040`) is the only code for a field-level refusal, so
 * branch on the `(code, field)` pair rather than on a dedicated code. Two
 * kinds of refusal name a field in `ErrorDetails`:
 *
 * - a client-supplied input over its byte cap — the input's own name
 *   (`"title"`, `"alias"`, `"reason"`, `"query text"`, `"predicate qname"`,
 *   `"relation_type qname"`, `"schema_document"`, …), with `expected` and
 *   `actual` also set as human strings (`"at most 256 bytes"` / `"300 bytes"`);
 * - a planner parameter out of range — `"text"`, `"kind"`, `"salience_hint"`,
 *   `"edges"`, `"edges[].weight"`, `"request_id"`, `"depth"`,
 *   `"confidence_threshold"`, `"max_inferences"`, `"k"`, `"budget.max_steps"`,
 *   `"budget.max_branches_explored"` — with `expected` and `actual` null.
 *
 * Every other refusal carries no `details` at all, so this returns `null` and
 * the message is the only description of what was wrong. A wrong vector
 * dimension, a non-finite vector element, a vector outside the unit-norm
 * tolerance and a `model_fingerprint` mismatch all arrive that way, and so do
 * the two space refusals, which have their own predicates:
 * {@link isSpaceNotFound} and {@link isUnsupportedOnExactSpace}.
 *
 * Treat the set of field names as open: match the ones you handle and fall
 * back to the message for the rest.
 */
export function invalidField(err: unknown): string | null {
  if (!(err instanceof ServerError)) return null;
  // eslint-disable-next-line @typescript-eslint/no-unsafe-enum-comparison
  if (err.code !== WireErrorCode.InvalidArgument) return null;
  return err.response.details?.field ?? null;
}

/**
 * Whether the failure is an `act_as` authorization denial (`ActAsDenied`,
 * `0x0033`): the connection principal lacks the `canActAs` grant, or the
 * requested `act_as` namespace is outside its allowlist. Never retryable —
 * the fix is a differently-scoped credential, not a repeat. Lets a pooled
 * multi-tenant caller distinguish this from an ordinary permission denial.
 */
export function isActAsDenied(err: unknown): boolean {
  // `code` is deliberately `number`, not `WireErrorCode`: a newer server may
  // send a code this SDK does not declare, and typing the field as the enum
  // would assert otherwise. Comparing the two is the intended use.
  // eslint-disable-next-line @typescript-eslint/no-unsafe-enum-comparison
  return err instanceof ServerError && err.code === WireErrorCode.ActAsDenied;
}

/** Message prefix of the refusal for a space that was never created. */
const SPACE_NOT_FOUND_PREFIX = "space not found";

/** Message fragment of the refusal for a verb an exact space does not allow. */
const UNSUPPORTED_ON_EXACT_SPACE = "not supported on an exact space";

/** The server message of an `InvalidArgument` refusal, or `null` for any other failure. */
function invalidArgumentMessage(err: unknown): string | null {
  if (!(err instanceof ServerError)) return null;
  // eslint-disable-next-line @typescript-eslint/no-unsafe-enum-comparison
  if (err.code !== WireErrorCode.InvalidArgument) return null;
  return err.response.message;
}

/**
 * Whether the request named a space that was never created: an
 * `InvalidArgument` (`0x0040`) whose message starts with `"space not found"`.
 *
 * Every read and write in a space is refused this way until the space exists.
 * **Terminal** for the request as sent — call `createSpace` (SPACE_CREATE)
 * once, then repeat it.
 */
export function isSpaceNotFound(err: unknown): boolean {
  return invalidArgumentMessage(err)?.startsWith(SPACE_NOT_FOUND_PREFIX) ?? false;
}

/**
 * Whether the verb is refused on an exact space: an `InvalidArgument`
 * (`0x0040`) whose message contains `"not supported on an exact space"`.
 *
 * A created space refuses ENTITY_UPDATE, ENTITY_RENAME, ENTITY_MERGE,
 * ENTITY_UNMERGE, ENTITY_TOMBSTONE, RELATION_SUPERSEDE, RELATION_TOMBSTONE,
 * STATEMENT_SUPERSEDE, STATEMENT_TOMBSTONE, STATEMENT_RETRACT, STATEMENT_VOID,
 * STATEMENT_RESOLVE_CONFLICT, STATEMENT_RETIER, and a RELATION_CREATE that
 * carries properties. Its graph is written by extraction, ENTITY_CREATE and
 * RELATION_CREATE; a claim is corrected by writing a new memory or creating a
 * new statement. **Terminal** — no retry or different argument makes the
 * verb succeed on that space.
 */
export function isUnsupportedOnExactSpace(err: unknown): boolean {
  return invalidArgumentMessage(err)?.includes(UNSUPPORTED_ON_EXACT_SPACE) ?? false;
}
