import { expect, it } from "vitest";
import { BrainHttpClient, BrainHttpError, isUnsupportedOnExactSpace } from "../src/http/index.js";

it.each([
  {
    engineCode: "exact_space_unsupported",
    message: "Operation refused",
    unsupported: true,
  },
  {
    engineCode: "invalid_argument",
    message: "QUERY_TRACE is not supported on an exact space",
    unsupported: false,
  },
])("classifies a query trace HTTP refusal with $engineCode", async (fixture) => {
  const client = new BrainHttpClient({
    apiKey: "brain_test-key",
    baseUrl: "https://brain.example",
    fetch: async () =>
      Response.json(
        {
          type: "https://errors.arc-labs.ai/request/invalid",
          code: "request.invalid",
          engine_code: fixture.engineCode,
          detail: fixture.message,
        },
        { status: 400 },
      ),
  });

  const error: unknown = await client.queryTrace({ text: "example" }).catch((err: unknown) => err);
  expect(error).toBeInstanceOf(BrainHttpError);
  expect(isUnsupportedOnExactSpace(error)).toBe(fixture.unsupported);
});
