import { readFileSync } from "node:fs";
import { format, inspect } from "node:util";
import { describe, expect, it } from "vitest";

import { BrainUrlError, parseBrainUrl } from "../../src/index.js";

interface ValidCase {
  name: string;
  url: string;
  expect: {
    endpoint: "wire" | "http";
    host: string;
    port: number;
    namespace: string | null;
    sslmode: string;
    connect_timeout_ms: number | null;
    request_timeout_ms: number | null;
    display: string;
    http_options?: { base_url: string };
  };
}

interface RefusalCase {
  name: string;
  url: string;
  code: string;
  message_must_contain: string;
}

interface Corpus {
  valid: ValidCase[];
  refuse: RefusalCase[];
  /**
   * The corpus declares more than the two case lists; only what this suite
   * reads is typed here. `secret_canary` is the string every rendering —
   * display, debug, error text — must never contain.
   */
  rules: { secret_canary: string };
}

const corpus = JSON.parse(
  readFileSync(new URL("../../../url-conformance/corpus.json", import.meta.url), "utf8"),
) as Corpus;
const cases = [...corpus.valid, ...corpus.refuse];

describe("connection URL corpus", () => {
  it("refuses a wire URL for the HTTP client", () => {
    expect(() =>
      parseBrainUrl(
        "brain://brain_AAAABBBBCCCCDDDDEEEEFFFFGGGGHHHHIIIIJJJJKKK@brain.acme.example/acme",
      ).toHttpOptions(),
    ).toThrow(/native data plane.*brain\+https:\/\/.*HTTP edge/);
  });

  it("executes every corpus case", () => {
    expect(cases.map((entry) => entry.name)).toHaveLength(48);
    expect(new Set(cases.map((entry) => entry.name)).size).toBe(cases.length);
  });

  for (const entry of corpus.valid) {
    it(`accepts ${entry.name}`, () => {
      const url = parseBrainUrl(entry.url);
      expect({
        endpoint: url.endpoint,
        host: url.host,
        port: url.port,
        namespace: url.namespace,
        sslmode: url.sslmode,
        connect_timeout_ms: url.connectTimeoutMs,
        request_timeout_ms: url.requestTimeoutMs,
      }).toEqual({
        endpoint: entry.expect.endpoint,
        host: entry.expect.host,
        port: entry.expect.port,
        namespace: entry.expect.namespace,
        sslmode: entry.expect.sslmode,
        connect_timeout_ms: entry.expect.connect_timeout_ms,
        request_timeout_ms: entry.expect.request_timeout_ms,
      });
      expect(url.toString()).toBe(entry.expect.display);
      for (const rendering of [
        url.toString(),
        String(url),
        format("%s", url),
        inspect(url, { showHidden: true }),
        JSON.stringify(url),
      ]) {
        expect(rendering).not.toContain(corpus.rules.secret_canary);
      }
      if (entry.expect.http_options) {
        expect(url.toHttpOptions().baseUrl).toBe(entry.expect.http_options.base_url);
      }
    });
  }

  for (const entry of corpus.refuse) {
    it(`refuses ${entry.name}`, () => {
      try {
        parseBrainUrl(entry.url);
        throw new Error(`case ${entry.name} unexpectedly parsed`);
      } catch (error: unknown) {
        expect(error).toBeInstanceOf(BrainUrlError);
        const urlError = error as BrainUrlError;
        expect(urlError.code).toBe(entry.code);
        expect(urlError.message).toContain(entry.message_must_contain);
        expect(inspect(urlError)).not.toContain(corpus.rules.secret_canary);
      }
    });
  }
});
