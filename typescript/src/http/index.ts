/**
 * The HTTP tier of the Brain SDK — {@link BrainHttpClient} + its contract types.
 */
export { BrainHttpClient, DEFAULT_HTTP_RETRY, NO_HTTP_RETRY } from "./client.js";
export type {
  BrainHttpClientOptions,
  HttpRetryPolicy,
  RequestOptions,
  StreamOptions,
} from "./client.js";
export {
  BrainHttpError,
  InsecureTransport,
  isSpaceForbidden,
  isSpaceInvalid,
  isSpaceLimitReached,
  isSpaceNotApplicable,
  isSpaceNotFound,
  isSpaceRequired,
  isUnsupportedOnExactSpace,
} from "./errors.js";
export { receiptStageName } from "./metadata.js";
export * from "./types.js";
