import { expect, it } from "vitest";

import { Subscription } from "../../src/http/sse.js";

const u64Max = (1n << 64n) - 1n;

function feed(payload: unknown, id = "journal:44"): Subscription {
  const bytes = new TextEncoder().encode(
    `event: live_lagged\nid: ${id}\ndata: ${JSON.stringify(payload)}\n\n`,
  );
  return new Subscription(
    new ReadableStream({
      start(controller) {
        controller.enqueue(bytes);
        controller.close();
      },
    }),
  );
}

it.each([0n, u64Max])(
  "keeps the exact SSE live loss count %s and ignores extra data",
  async (missed) => {
    const subscription = feed({ missed: String(missed), extra: { cursor: "other" } });
    const items = [];
    for await (const item of subscription) items.push(item);
    expect(items).toEqual([{ kind: "live_lagged", event: { cursor: "journal:44", missed } }]);
    expect(subscription.lastEventId).toBe("journal:44");
  },
);

it.each([undefined, null, 0, "", "-1", String(u64Max + 1n)])(
  "refuses an invalid SSE live loss count %s",
  async (missed) => {
    const subscription = feed({ missed });
    await expect(subscription[Symbol.asyncIterator]().next()).rejects.toThrow(/missed/);
    expect(subscription.lastEventId).toBeUndefined();
  },
);

it("refuses an SSE live loss notice without a cursor", async () => {
  await expect(feed({ missed: "0" }, "")[Symbol.asyncIterator]().next()).rejects.toThrow(/cursor/);
});
