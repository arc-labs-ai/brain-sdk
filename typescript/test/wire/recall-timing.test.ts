import { expect, it } from "vitest";

import { fromCbor, toCbor } from "../../src/wire/cbor.js";
import { decodeRecallResponse, encodeRecallResponse } from "../../src/wire/types.js";
import { readBin } from "../common/_corpus.js";

it("encodes present planning and binding timings and omits absent timings", () => {
  const raw = fromCbor(readBin("resp_recall_trace_space_reads"), true) as Map<string, unknown>;
  const trace = raw.get("trace") as Map<string, unknown>;
  trace.set("plan_micros", 57);
  trace.set("plan_stats_micros", 23);
  trace.set("bind_micros", 0);
  const frame = decodeRecallResponse(toCbor(raw));
  expect(frame.trace).toMatchObject({ planMicros: 57n, planStatsMicros: 23n, bindMicros: 0n });
  const encoded = fromCbor(encodeRecallResponse(frame), true) as Map<string, unknown>;
  const timings = encoded.get("trace") as Map<string, unknown>;
  expect(timings.get("plan_micros")).toBe(57);
  expect(timings.get("plan_stats_micros")).toBe(23);
  expect(timings.get("bind_micros")).toBe(0);
  expect(timings.has("plan_bind_micros")).toBe(false);

  trace.delete("plan_micros");
  trace.delete("plan_stats_micros");
  trace.delete("bind_micros");
  const absent = decodeRecallResponse(toCbor(raw));
  expect(absent.trace).not.toHaveProperty("bindMicros");
  const absentEncoding = fromCbor(encodeRecallResponse(absent), true) as Map<string, unknown>;
  const absentTrace = absentEncoding.get("trace") as Map<string, unknown>;
  for (const name of ["plan_micros", "plan_stats_micros", "bind_micros"]) {
    expect(absentTrace.has(name)).toBe(false);
  }
});
