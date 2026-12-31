import { expect, it } from "vitest";
import { isUnsupportedOnExactSpace, ServerError } from "../src/errors.js";
import { ErrorCategoryWire, WireErrorCode } from "../src/wire/types.js";

function validationError(code: number, message: string): ServerError {
  return new ServerError({
    code,
    category: ErrorCategoryWire.Validation,
    message,
    details: null,
    retryAfterMs: null,
  });
}

it("recognises the exact-space code with arbitrary message text", () => {
  expect(WireErrorCode.ExactSpaceUnsupported).toBe(0x004e);
  expect(isUnsupportedOnExactSpace(validationError(0x004e, "operation refused"))).toBe(true);
});

it("rejects generic validation carrying exact-space wording", () => {
  const error = validationError(
    WireErrorCode.InvalidArgument,
    "QUERY_TRACE is not supported on an exact space",
  );
  expect(isUnsupportedOnExactSpace(error)).toBe(false);
});

it("distinguishes the missing-space code from the exact-space code", () => {
  expect(WireErrorCode.SpaceRequired).toBe(0x004d);
  expect(isUnsupportedOnExactSpace(validationError(0x004d, "operation refused"))).toBe(false);
});
