import { expect, it } from "vitest";

import { fromCbor, toCbor } from "../../src/wire/cbor.js";
import { decodeSubscriptionEvent, encodeSubscriptionEvent } from "../../src/wire/types.js";
import { readBin } from "../common/_corpus.js";

type Fields = Map<string, unknown>;
const u64Max = (1n << 64n) - 1n;

function liveNotice() {
  const raw = fromCbor(readBin("resp_memory_live_lagged_event"), true) as Fields;
  const journal = raw.get("journal") as Fields;
  return { raw, data: journal.get("data") as Fields };
}

it.each([0n, u64Max])("preserves native live loss count %s with additional data", (missed) => {
  const { raw, data } = liveNotice();
  data.set("missed", missed);
  data.set("extra", new Map([["position", 0]]));
  const event = decodeSubscriptionEvent(toCbor(raw));
  expect(event.memoryId).toBeUndefined();
  expect(event.journal?.type).toBe("live_lagged");
  if (event.journal?.type !== "live_lagged") throw new Error("expected live loss");
  expect(event.journal.data.missed).toBe(missed);
  expect(event.journal.data.cursor.position).toBe(
    BigInt((data.get("cursor") as Map<string, number | bigint>).get("position")!),
  );
});

it.each([undefined, null, -1, u64Max + 1n])(
  "refuses an invalid native live loss count %s",
  (missed) => {
    const { raw, data } = liveNotice();
    if (missed === undefined) data.delete("missed");
    else data.set("missed", missed);
    expect(() => decodeSubscriptionEvent(toCbor(raw))).toThrow();
  },
);

it("refuses the retired StageCompleted discriminant in a native subscription event", () => {
  const { raw } = liveNotice();
  raw.delete("journal");
  raw.set("event_type", 27);
  raw.set("stage_kind", 0);
  raw.set("stage_outcome", 0);
  raw.set("stage_payload", null);
  expect(() => decodeSubscriptionEvent(toCbor(raw))).toThrow(/discriminant: 27/);
});

it("emits only the engine fields for a native subscription event", () => {
  const bytes = readBin("resp_subscribe_event");
  expect(encodeSubscriptionEvent(decodeSubscriptionEvent(bytes))).toEqual(bytes);
});

it("refuses unknown fields inside a native live loss cursor", () => {
  const { raw, data } = liveNotice();
  (data.get("cursor") as Fields).set("extra", null);
  expect(() => decodeSubscriptionEvent(toCbor(raw))).toThrow(/unknown field/);
});
