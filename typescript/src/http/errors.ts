import type { HttpReceipt } from "./types.js";
import { INSECURE_TRANSPORT_MESSAGE } from "../credential-transport.js";

const llmCredentialBaseUrlProblems = [
  "llm_credential.base_url_invalid",
  "llm_credential.base_url_scheme",
  "llm_credential.base_url_userinfo",
  "llm_credential.base_url_fragment",
  "llm_credential.base_url_query",
  "llm_credential.base_url_path",
  "llm_credential.base_url_loopback",
  "llm_credential.base_url_private",
  "llm_credential.base_url_link_local",
  "llm_credential.base_url_cgnat",
  "llm_credential.base_url_multicast",
  "llm_credential.base_url_unspecified",
  "llm_credential.base_url_metadata",
  "llm_credential.base_url_redirect",
  "llm_credential.base_url_key_required",
] as const;

/** Known HTTP problem codes for refused provider endpoints. */
export type LlmCredentialBaseUrlProblem = (typeof llmCredentialBaseUrlProblems)[number];

/**
 * The base error type the HTTP client raises. Mirrors the Rust `BrainHttpError`
 * and the Python `BrainHttpError`: `status` + `code` + `message`.
 */
export class BrainHttpError extends Error {
  /** HTTP status (or `0` for a client-side failure). */
  readonly status: number;
  /** Stable error code from the edge (`"transport"` for network failures). */
  readonly code: string;
  /** Per-field problems on a field-level refusal from either server shape,
   * when the server reports them — e.g. `{ field: "email", message: "must be a
   * valid email" }`. */
  readonly fieldErrors: ReadonlyArray<{ field: string; code?: string; message: string }>;
  /** Engine-specific code from the edge envelope, when present. */
  readonly engineCode?: string | undefined;
  readonly serverRequestId: bigint | undefined;
  readonly receipt: HttpReceipt | undefined;
  readonly expected: unknown;
  readonly actual: unknown;
  /** How long the server asked the caller to wait before retrying, from the
   * response's `Retry-After` header, in milliseconds. */
  readonly retryAfterMs: number | undefined;
  /** The server's id for the failed request (the problem document's
   * `trace_id`): quote it to an operator to find the request in the logs. */
  readonly traceId: string | undefined;

  /** A typed provider URL problem: a known HTTP 422 URL refusal, or the
   * HTTP 409 refusal of a keyless provider or URL change. */
  get llmCredentialBaseUrlProblem(): LlmCredentialBaseUrlProblem | undefined {
    const problem = llmCredentialBaseUrlProblems.find((code) => code === this.code);
    const expected = problem === "llm_credential.base_url_key_required" ? 409 : 422;
    return this.status === expected ? problem : undefined;
  }

  constructor(
    status: number,
    code: string,
    message: string,
    options?: ErrorOptions & {
      fieldErrors?: ReadonlyArray<{ field: string; code?: string; message: string }>;
      engineCode?: string | undefined;
      serverRequestId?: bigint | undefined;
      receipt?: HttpReceipt | undefined;
      expected?: unknown;
      actual?: unknown;
      retryAfterMs?: number | undefined;
      traceId?: string | undefined;
    },
  ) {
    super(message, options);
    this.name = "BrainHttpError";
    this.status = status;
    this.code = code;
    this.fieldErrors = options?.fieldErrors ?? [];
    this.engineCode = options?.engineCode;
    this.serverRequestId = options?.serverRequestId;
    this.receipt = options?.receipt;
    this.expected = options?.expected;
    this.actual = options?.actual;
    this.retryAfterMs = options?.retryAfterMs;
    this.traceId = options?.traceId;
  }
}

/** A provider key was refused before sending because the transport is insecure. */
export class InsecureTransport extends BrainHttpError {
  constructor() {
    super(0, "insecure_transport", INSECURE_TRANSPORT_MESSAGE);
    this.name = "InsecureTransport";
  }
}

/** Message prefix of the refusal for a space that was never created. */
const SPACE_NOT_FOUND_PREFIX = "space not found";

/** The message of an edge `400` carrying Brain's `InvalidArgument`, or `null`. */
function invalidArgumentMessage(err: unknown): string | null {
  if (!(err instanceof BrainHttpError)) return null;
  if (err.status !== 400 || err.engineCode !== "invalid_argument") return null;
  return err.message;
}

/** Whether `err` is the server's `status` refusal with problem `code`. */
function isGatewayRefusal(err: unknown, status: number, code: string): boolean {
  return err instanceof BrainHttpError && err.status === status && err.code === code;
}

/**
 * Whether the request named a space that does not exist: the gateway's
 * `404 space.not_found` for a space the key may not create, or the engine's
 * `400` `invalid_argument` whose message starts with `"space not found"` for a
 * space that was never created.
 *
 * Every read and write in a space is refused this way until the space exists.
 * Terminal for the request as sent — call `createSpace` (`POST /v1/spaces`),
 * or use a namespace key with `space:create`, then repeat it.
 */
export function isSpaceNotFound(err: unknown): boolean {
  return (
    isGatewayRefusal(err, 404, "space.not_found") ||
    (invalidArgumentMessage(err)?.startsWith(SPACE_NOT_FOUND_PREFIX) ?? false)
  );
}

/**
 * Whether a namespace key sent a memory request without `X-Brain-Space`:
 * `400 scope.space_required`. A namespace key has no default space; name one
 * with the `space` option or `withSpace`.
 */
export function isSpaceRequired(err: unknown): boolean {
  return isGatewayRefusal(err, 400, "scope.space_required");
}

/**
 * Whether `X-Brain-Space` is neither a space UUID nor a slug:
 * `400 scope.space_invalid`. The `space` option and `withSpace` refuse such a
 * value before sending, so this comes from a header set outside the SDK.
 */
export function isSpaceInvalid(err: unknown): boolean {
  return isGatewayRefusal(err, 400, "scope.space_invalid");
}

/**
 * Whether a namespace-level route received `X-Brain-Space`:
 * `400 scope.space_not_applicable`. The provider credential and the analytics
 * routes belong to the namespace, not to one space.
 */
export function isSpaceNotApplicable(err: unknown): boolean {
  return isGatewayRefusal(err, 400, "scope.space_not_applicable");
}

/**
 * Whether a space key named a space other than its own:
 * `403 scope.space_forbidden`. A space key addresses only the space it was
 * minted for; no retry succeeds with the same key and space.
 */
export function isSpaceForbidden(err: unknown): boolean {
  return isGatewayRefusal(err, 403, "scope.space_forbidden");
}

/**
 * Whether creating the named space on first use would exceed the namespace's
 * space limit: `403 space.limit_reached`. Address an existing space, or delete
 * one, before naming a new slug.
 */
export function isSpaceLimitReached(err: unknown): boolean {
  return isGatewayRefusal(err, 403, "space.limit_reached");
}

/**
 * Whether an HTTP error carries the engine code `exact_space_unsupported`,
 * indicating the operation is refused on an exact space.
 */
export function isUnsupportedOnExactSpace(err: unknown): boolean {
  return err instanceof BrainHttpError && err.engineCode === "exact_space_unsupported";
}
