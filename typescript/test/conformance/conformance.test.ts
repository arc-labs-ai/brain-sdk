/**
 * Conformance corpus: the cross-language wire drift guard.
 *
 * For each vendored case the test decodes the golden `.bin`, re-encodes the
 * typed value, and asserts the bytes match. The re-encode == bytes assertion is
 * the load-bearing check: it proves the TS codec puts identical bytes on the
 * wire as the Rust SDK and the server. The cases are driven from `index.json`
 * so a corpus addition that lacks a TS handler surfaces as a failure rather
 * than being silently skipped.
 *
 * `frame_*` cases carry a full 31-byte BRNF header + payload; all other cases
 * are payload-only (CBOR map + any trailing raw-vector section).
 *
 * What this file does NOT prove: that decoded values land in the right
 * properties. Both of its assertions run through the encoder, so inverting a
 * field pair in a decoder and its encoder together passes every check here —
 * verified by injecting exactly that swap into the Python SDK, where the whole
 * suite stayed green. Catching it is `field-names.test.ts`'s job.
 */

import { readFileSync } from "node:fs";
import { join } from "node:path";
import { describe, it, expect } from "vitest";

import {
  decodeRequest,
  decodeResponse,
  encodeRequest,
  encodeResponse,
} from "../../src/wire/envelope.js";
import { Opcode } from "../../src/wire/opcode.js";
import { crc32c } from "../../src/wire/frame.js";
import {
  decodeAdminApproveMerge,
  decodeAdminApproveMergeResponse,
  decodeAdminListMergeProposals,
  decodeAdminListMergeProposalsResponse,
  decodeAdminListPendingContradictions,
  decodeAdminListPendingContradictionsResponse,
  decodeAdminRejectMerge,
  decodeAdminRejectMergeResponse,
  decodeError,
  decodeMemoryInspectResponse,
  decodeSchemaValidate,
  decodeSubscribe,
  decodeUnsubscribeResponse,
  encodeAdminApproveMerge,
  encodeAdminApproveMergeResponse,
  encodeAdminListMergeProposals,
  encodeAdminListMergeProposalsResponse,
  encodeAdminListPendingContradictions,
  encodeAdminListPendingContradictionsResponse,
  encodeAdminRejectMerge,
  encodeAdminRejectMergeResponse,
  encodeError,
  encodeMemoryInspectResponse,
  encodeSchemaValidate,
  WireErrorCode,
} from "../../src/wire/types.js";
import { codecs, corpusDir, corpusIndex, readBin, reencode } from "../common/_corpus.js";

codecs.resp_memory_inspect_truncated = {
  decode: decodeMemoryInspectResponse,
  encode: (value: never) => encodeMemoryInspectResponse(value),
};
codecs.resp_error_operator_intervention = {
  decode: decodeError,
  encode: (value: never) => encodeError(value),
};
codecs.req_admin_list_merge_proposals = {
  decode: decodeAdminListMergeProposals,
  encode: (value: never) => encodeAdminListMergeProposals(value),
};
codecs.resp_admin_list_merge_proposals = {
  decode: decodeAdminListMergeProposalsResponse,
  encode: (value: never) => encodeAdminListMergeProposalsResponse(value),
};
codecs.req_admin_approve_merge = {
  decode: decodeAdminApproveMerge,
  encode: (value: never) => encodeAdminApproveMerge(value),
};
codecs.resp_admin_approve_merge = {
  decode: decodeAdminApproveMergeResponse,
  encode: (value: never) => encodeAdminApproveMergeResponse(value),
};
codecs.req_admin_reject_merge = {
  decode: decodeAdminRejectMerge,
  encode: (value: never) => encodeAdminRejectMerge(value),
};
codecs.resp_admin_reject_merge = {
  decode: decodeAdminRejectMergeResponse,
  encode: (value: never) => encodeAdminRejectMergeResponse(value),
};
codecs.req_admin_list_pending_contradictions = {
  decode: decodeAdminListPendingContradictions,
  encode: (value: never) => encodeAdminListPendingContradictions(value),
};
codecs.resp_admin_list_pending_contradictions = {
  decode: decodeAdminListPendingContradictionsResponse,
  encode: (value: never) => encodeAdminListPendingContradictionsResponse(value),
};

function toHex(b: Uint8Array): string {
  return Buffer.from(b).toString("hex");
}

function expectBytesEqual(actual: Uint8Array, expected: Uint8Array, name: string): void {
  expect(toHex(actual), `re-encode mismatch for ${name}`).toBe(toHex(expected));
}

it("req_schema_validate preserves omitted scope", () => {
  const request = { schemaDocument: "namespace people" };
  expect(decodeSchemaValidate(encodeSchemaValidate(request))).toEqual(request);
});

it("decodes the native subscription resume and final cursors", () => {
  const request = decodeSubscribe(readBin("req_subscribe"));
  const response = decodeUnsubscribeResponse(readBin("resp_unsubscribe"));
  const generation = new Uint8Array(16).fill(1);
  expect(request.fromCursor).toEqual({ generation, position: 4096n });
  expect(response.finalCursor).toEqual({ generation, position: 4211n });
});

it("crc32c check vector pins the polynomial choice", () => {
  expect(crc32c(new TextEncoder().encode("123456789"))).toBe(0xe3069283);
});

it("every corpus case has a TS handler", () => {
  const missing = corpusIndex.map((e) => e.name).filter((n) => !(n in codecs));
  expect(missing, `corpus cases without a handler: ${missing.join(", ")}`).toEqual([]);
});

it.each([
  ["resp_error_space_required", WireErrorCode.SpaceRequired],
  ["resp_error_exact_space_unsupported", WireErrorCode.ExactSpaceUnsupported],
] as const)("%s decodes to its wire error code", (name, code) => {
  expect(decodeError(readBin(name)).code).toBe(code);
});

describe("re-encode == golden bytes (all corpus cases)", () => {
  for (const entry of corpusIndex) {
    it(`${entry.name} (${entry.kind})`, () => {
      const bytes = readBin(entry.name);
      const codec = codecs[entry.name];
      expect(codec, `no handler for ${entry.name}`).toBeDefined();
      expectBytesEqual(reencode(codec!, bytes), bytes, entry.name);
    });
  }
});

const envelopeVectors = JSON.parse(
  readFileSync(join(corpusDir, "..", "c1-envelope-vectors.json"), "utf8"),
) as Record<string, string>;

it("round-trips the C1 request envelope and leaves the body intact", () => {
  const golden = Buffer.from(envelopeVectors.request!, "hex");
  const body = Uint8Array.of(0xa0);
  const { options, body: decoded } = decodeRequest(Buffer.concat([golden, body]));
  expectBytesEqual(decoded, body, "C1 request body");
  expect(options.idempotencyKey).toEqual(Uint8Array.from({ length: 16 }, (_, i) => i));
  expect(options.traceContext?.traceparent).toBe(
    "00-0af7651916cd43dd8448eb211c80319c-b7ad6b7169203331-01",
  );
  expectBytesEqual(
    encodeRequest(Opcode.EncodeReq, body, options),
    Buffer.concat([golden, body]),
    "C1 request",
  );
});

it.each([
  ["success", 32, "ok"],
  ["refusal", 33, "refused"],
] as const)(
  "round-trips the C1 %s response envelope and exposes its receipt",
  (name, op, outcome) => {
    const golden = Buffer.from(envelopeVectors[name]!, "hex");
    const { envelope, body } = decodeResponse(Buffer.concat([golden, Uint8Array.of(0xa0)]));
    expectBytesEqual(body, Uint8Array.of(0xa0), "C1 response body");
    expect(envelope.serverRequestId).toBe(0x5eed000100030000000000000000002an);
    expect(envelope.receipt.serverRequestId).toBe(envelope.serverRequestId);
    expect(envelope.receipt.op).toBe(op);
    expect(envelope.receipt.outcome.kind).toBe(outcome);
    expectBytesEqual(encodeResponse(envelope), golden, `C1 ${name}`);
  },
);
