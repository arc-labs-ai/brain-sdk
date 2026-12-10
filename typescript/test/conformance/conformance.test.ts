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
 * `frame_*` cases carry a full 32-byte BRN0 header + payload; all other cases
 * are payload-only (CBOR map + any trailing raw-vector section).
 *
 * What this file does NOT prove: that decoded values land in the right
 * properties. Both of its assertions run through the encoder, so inverting a
 * field pair in a decoder and its encoder together passes every check here —
 * verified by injecting exactly that swap into the Python SDK, where the whole
 * suite stayed green. Catching it is `field-names.test.ts`'s job.
 */

import { describe, it, expect } from "vitest";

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
  WireErrorCode,
} from "../../src/wire/types.js";
import { codecs, corpusIndex, readBin, reencode } from "../common/_corpus.js";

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
