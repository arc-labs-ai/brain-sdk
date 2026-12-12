/**
 * Offline fixtures for the native and HTTP space refusal predicates.
 * Never-created space uses the space-not-found message with a validation code.
 * An unsupported operation on exact space has its own discriminator on each tier.
 */

import { describe, expect, it } from "vitest";

import {
  BrainError,
  ServerError,
  invalidField,
  isRetryable,
  isSpaceNotFound,
  isUnsupportedOnExactSpace,
} from "../../src/errors.js";
import {
  BrainHttpError,
  isSpaceNotFound as isHttpSpaceNotFound,
  isUnsupportedOnExactSpace as isHttpUnsupportedOnExactSpace,
} from "../../src/http/index.js";
import { ErrorCategoryWire, WireErrorCode } from "../../src/wire/types.js";

function server(code: WireErrorCode, message: string): ServerError {
  return new ServerError({
    code,
    category: ErrorCategoryWire.Validation,
    message,
    details: null,
    retryAfterMs: null,
  });
}

const NEVER_CREATED =
  "space not found: this space was never created; create it with SPACE_CREATE first";

const EXACT_SPACE_REFUSALS = [
  "ENTITY_MERGE is not supported on an exact space: its graph is written by extraction, ENTITY_CREATE and RELATION_CREATE",
  "STATEMENT_SUPERSEDE is not supported on an exact space: its claims are read through STATEMENT_GET, STATEMENT_LIST, STATEMENT_HISTORY and RECALL",
  "RELATION_CREATE properties are not supported on an exact space",
  "Choose a different operation",
];

describe("space refusal predicates", () => {
  it("a never-created space is space-not-found, terminal, and names no field", () => {
    const err = server(WireErrorCode.InvalidArgument, NEVER_CREATED);
    expect(isSpaceNotFound(err)).toBe(true);
    expect(isUnsupportedOnExactSpace(err)).toBe(false);
    expect(isRetryable(err)).toBe(false);
    expect(invalidField(err)).toBeNull();
  });

  it.each(EXACT_SPACE_REFUSALS)("recognises the exact-space refusal %#", (message) => {
    const err = server(WireErrorCode.ExactSpaceUnsupported, message);
    expect(isUnsupportedOnExactSpace(err)).toBe(true);
    expect(isSpaceNotFound(err)).toBe(false);
    expect(isRetryable(err)).toBe(false);
    expect(isUnsupportedOnExactSpace(server(WireErrorCode.InvalidArgument, message))).toBe(false);
  });

  it("needs InvalidArgument, not just the message", () => {
    expect(isSpaceNotFound(server(WireErrorCode.PermissionDenied, NEVER_CREATED))).toBe(false);
    expect(
      isUnsupportedOnExactSpace(server(WireErrorCode.PermissionDenied, EXACT_SPACE_REFUSALS[0]!)),
    ).toBe(false);
  });

  it("matches space-not-found only as a message prefix", () => {
    const embedded = server(WireErrorCode.InvalidArgument, "lookup failed: space not found");
    expect(isSpaceNotFound(embedded)).toBe(false);
  });

  it("is false for any other refusal or failure", () => {
    const other = server(WireErrorCode.InvalidArgument, "text must not be empty");
    expect(isSpaceNotFound(other)).toBe(false);
    expect(isUnsupportedOnExactSpace(other)).toBe(false);
    expect(isSpaceNotFound(new BrainError(NEVER_CREATED))).toBe(false);
    expect(isUnsupportedOnExactSpace(new Error(EXACT_SPACE_REFUSALS[0]))).toBe(false);
    expect(isSpaceNotFound(null)).toBe(false);
  });
});

function edge(status: number, engineCode: string | undefined, message: string): BrainHttpError {
  return new BrainHttpError(status, "request.invalid", message, { engineCode });
}

describe("space refusal predicates (HTTP tier)", () => {
  it("a never-created space is space-not-found", () => {
    const err = edge(400, "invalid_argument", NEVER_CREATED);
    expect(isHttpSpaceNotFound(err)).toBe(true);
    expect(isHttpUnsupportedOnExactSpace(err)).toBe(false);
  });

  it.each(EXACT_SPACE_REFUSALS)("recognises the exact-space refusal %#", (message) => {
    const err = edge(400, "exact_space_unsupported", message);
    expect(isHttpUnsupportedOnExactSpace(err)).toBe(true);
    expect(isHttpSpaceNotFound(err)).toBe(false);
    expect(isHttpUnsupportedOnExactSpace(edge(400, "invalid_argument", message))).toBe(false);
  });

  it("needs a 400 carrying invalid_argument, not just the message", () => {
    expect(isHttpSpaceNotFound(edge(404, "invalid_argument", NEVER_CREATED))).toBe(false);
    expect(isHttpSpaceNotFound(edge(400, undefined, NEVER_CREATED))).toBe(false);
    expect(
      isHttpUnsupportedOnExactSpace(edge(400, "permission_denied", EXACT_SPACE_REFUSALS[0]!)),
    ).toBe(false);
    expect(isHttpSpaceNotFound(server(WireErrorCode.InvalidArgument, NEVER_CREATED))).toBe(false);
    expect(isSpaceNotFound(edge(400, "invalid_argument", NEVER_CREATED))).toBe(false);
  });
});
