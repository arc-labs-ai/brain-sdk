/**
 * BYOK credential error contract.
 *
 * The wire codes and their retry classification are a cross-SDK contract: all
 * three SDKs must agree, and the classification is what decides whether a
 * client hammers an endpoint that can never succeed. These tests pin it on the
 * TypeScript side; `rust/src/wire/types.rs` and
 * `python/tests/test_byok_credentials.py` pin the same facts.
 */
import { describe, it, expect } from "vitest";

import {
  ServerError,
  isLlmCredentialBaseUrlKeyRequired,
  isLlmCredentialMissing,
  isLlmCredentialUnavailable,
  isRetryable,
} from "../../src/errors.js";
import { fromCbor } from "../../src/wire/cbor.js";
import {
  ErrorCategoryWire,
  type VerifyOutcome,
  WireErrorCode,
  decodeLlmCredentialPut,
  decodeLlmCredentialVerifyResponse,
  encodeLlmCredentialPut,
  encodeLlmCredentialVerifyResponse,
} from "../../src/wire/types.js";

function serverError(code: number, category: ErrorCategoryWire): ServerError {
  return new ServerError({
    code,
    category,
    message: "test",
    details: null,
    retryAfterMs: null,
  });
}

describe("BYOK credential errors", () => {
  it("pins the wire code values", () => {
    // The numeric block assigns the category, so moving one silently changes
    // whether clients retry it.
    expect(WireErrorCode.LlmCredentialMissing).toBe(0x0066);
    expect(WireErrorCode.LlmCredentialBaseUrlKeyRequired).toBe(0x0068);
    expect(WireErrorCode.LlmCredentialUnavailable).toBe(0x0095);
  });

  it("identifies a missing provider credential", () => {
    const err = serverError(WireErrorCode.LlmCredentialMissing, ErrorCategoryWire.Conflict);
    expect(isLlmCredentialMissing(err)).toBe(true);
    expect(isLlmCredentialUnavailable(err)).toBe(false);
  });

  it("identifies a transient credential-resolution failure", () => {
    const err = serverError(WireErrorCode.LlmCredentialUnavailable, ErrorCategoryWire.Unavailable);
    expect(isLlmCredentialUnavailable(err)).toBe(true);
    expect(isLlmCredentialMissing(err)).toBe(false);
  });

  it("treats missing as terminal and unavailable as retryable", () => {
    // The whole reason the two codes exist separately. Collapsing them either
    // retries a condition that cannot self-heal, or permanently fails a write
    // whose tenant has a perfectly good key.
    const missing = serverError(WireErrorCode.LlmCredentialMissing, ErrorCategoryWire.Conflict);
    const unavailable = serverError(
      WireErrorCode.LlmCredentialUnavailable,
      ErrorCategoryWire.Unavailable,
    );
    expect(isRetryable(missing)).toBe(false);
    expect(isRetryable(unavailable)).toBe(true);
  });

  it("treats a keyless provider or URL change as terminal until a key is supplied", () => {
    const err = serverError(
      WireErrorCode.LlmCredentialBaseUrlKeyRequired,
      ErrorCategoryWire.Conflict,
    );
    expect(isLlmCredentialBaseUrlKeyRequired(err)).toBe(true);
    expect(isLlmCredentialMissing(err)).toBe(false);
    expect(isRetryable(err)).toBe(false);
  });

  it("does not misidentify an unrelated error", () => {
    const other = serverError(WireErrorCode.ActAsDenied, ErrorCategoryWire.Authorization);
    expect(isLlmCredentialMissing(other)).toBe(false);
    expect(isLlmCredentialUnavailable(other)).toBe(false);
    expect(isLlmCredentialBaseUrlKeyRequired(other)).toBe(false);
  });
});

describe("BYOK credential wire shapes", () => {
  it("sends no api_key field on a model-only update", () => {
    const bytes = encodeLlmCredentialPut({
      kind: "openai",
      provider: "acme-public",
      baseUrl: "https://api.openai.com/v1",
      model: "gpt-updated",
    });
    expect([...(fromCbor(bytes, true) as Map<string, unknown>).keys()]).toEqual([
      "kind",
      "provider",
      "base_url",
      "model",
    ]);
    expect(decodeLlmCredentialPut(bytes).apiKey).toBeNull();
  });

  it("round-trips every verify outcome with its provider and model", () => {
    const outcomes: VerifyOutcome[] = [
      "ok",
      "unauthorized",
      "not_found",
      "unreachable",
      "refused_by_policy",
      "tls_error",
      "timeout",
      "rate_limited",
    ];
    for (const outcome of outcomes) {
      const response = { outcome, provider: "openai", model: "gpt-4.1-mini", detail: null };
      expect(
        decodeLlmCredentialVerifyResponse(encodeLlmCredentialVerifyResponse(response)),
      ).toEqual(response);
    }
  });

  it("refuses a retired verify outcome", () => {
    for (const retired of ["no_credential", "model_unavailable"]) {
      const bytes = encodeLlmCredentialVerifyResponse({
        outcome: retired as VerifyOutcome,
        provider: "openai",
        model: "gpt-4.1-mini",
      });
      expect(() => decodeLlmCredentialVerifyResponse(bytes)).toThrow();
    }
  });
});
