import { describe, expect, it, vi } from "vitest";

import {
  BrainHttpClient,
  BrainHttpError,
  InsecureTransport as HttpInsecureTransport,
} from "../../src/http/index.js";

const apiKey = "provider-test-key";
const message =
  "refusing to send a provider key over a plaintext connection to a non-loopback host; connect with TLS";

describe.each([
  {
    name: "putLlmCredential",
    method: "PUT",
    path: "/v1/llm-credential",
    call: (client: BrainHttpClient) =>
      client.putLlmCredential({ provider: "openai", model: "model", apiKey }),
  },
  {
    name: "testLlmCredential",
    method: "POST",
    path: "/v1/llm-credential/test",
    call: (client: BrainHttpClient) => client.testLlmCredential({ provider: "openai", apiKey }),
  },
])("HTTP $name", ({ call, method, path }) => {
  it.each(["http://brain.example", "http://localhost@brain.example"])(
    "refuses %s before calling fetch",
    async (baseUrl) => {
      const fetchMock = vi.fn<typeof globalThis.fetch>();
      const client = new BrainHttpClient({ apiKey: "brain_test-key", baseUrl, fetch: fetchMock });
      const result = call(client);
      await expect(result).rejects.toBeInstanceOf(BrainHttpError);
      await expect(result).rejects.toBeInstanceOf(HttpInsecureTransport);
      await expect(result).rejects.toMatchObject({ message });
      expect(fetchMock).not.toHaveBeenCalled();
    },
  );

  it.each([
    "http://localhost:8080",
    "http://127.23.4.5:8080",
    "http://[::1]:8080",
    "https://brain.example",
  ])("sends to %s", async (baseUrl) => {
    const fetchMock = vi.fn<typeof globalThis.fetch>().mockResolvedValue(new Response("{}"));
    const client = new BrainHttpClient({ apiKey: "brain_test-key", baseUrl, fetch: fetchMock });
    await call(client);
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(fetchMock).toHaveBeenCalledWith(
      baseUrl + path,
      expect.objectContaining({ method, redirect: "error" }),
    );
    const body = fetchMock.mock.calls[0]?.[1]?.body;
    if (typeof body !== "string") throw new Error("expected a JSON request body");
    expect(JSON.parse(body)).toMatchObject({ api_key: apiKey });
  });
});
