/**
 * Feature: SPACE registry CRUD — create → list (present) → delete → list (gone),
 * plus the idempotent-replay and not-found edges (integration, real server).
 *
 * Gated on `BRAIN_SDK_IT_DATA` (see `scripts/it-server.sh`); skips offline. Each
 * test mints a fresh, isolated agent, so the space it provisions is its own.
 * The registry tests connect with `{ createSpace: false }`: they own the
 * space's creation, and the never-created state is part of what they check.
 *
 * Membership note: the harness binds a fresh key to a *raw* 16-byte space id
 * (`newId()`), which has no structured `"namespace:space"` string form, so the
 * server echoes an empty `space_id` string for it — and every fresh agent shares
 * the same `namespace`, so `list_spaces` returns every agent's row. We therefore
 * cannot single out our row by its string id. Instead the round-trip pins the
 * "gone after delete" contract behaviorally: a create after a delete reports
 * `created = true` (a still-present row would replay as `created = false`, which
 * the idempotent-replay test below confirms).
 */

import { describe, expect, it } from "vitest";

import { newId } from "../../src/client.js";
import type { BrainClient } from "../../src/client.js";
import { ServerError, isSpaceNotFound } from "../../src/errors.js";
import { EncodeBuilder } from "../../src/verbs.js";
import {
  ErrorCategoryWire,
  type MemoryListRequest,
  MemoryListDir,
  MemoryListSort,
  MemoryListTimeAxis,
} from "../../src/wire/types.js";
import { connectFresh, itTarget, rejectionOf } from "../common/harness.js";

const T = itTarget();

async function listSpaces(client: BrainClient): Promise<number> {
  const listed = await client.listSpaces({ limit: 0, actAs: null });
  expect(typeof listed.crossShardComplete).toBe("boolean");
  return listed.spaces.length;
}

/** A plain enumeration of the caller's space, newest first. */
function listRequest(): MemoryListRequest {
  return {
    sort: MemoryListSort.Created,
    dir: MemoryListDir.Desc,
    limit: 100,
    cursor: new Uint8Array(),
    kinds: [],
    includeTombstoned: false,
    timeAxis: MemoryListTimeAxis.Created,
    fromUnixNanos: 0n,
    toUnixNanos: 0n,
    salienceMin: 0,
    salienceMax: 1,
    textContains: "",
    actAs: null,
  };
}

/** Connect without running SPACE_CREATE, leaving the space never-created. */
const UNCREATED = { createSpace: false } as const;

describe.skipIf(T === null)("space (integration)", () => {
  const t = T!;

  it("crud round-trip: create → list → delete → re-create (proves gone)", async () => {
    const { client } = await connectFresh(t, t.namespace, UNCREATED);
    try {
      const created = await client.createSpace({ metadata: null, requestId: newId(), actAs: null });
      // A never-before-provisioned effective space is genuinely new.
      expect(created.created).toBe(true);

      // list_spaces surfaces at least the space we just provisioned.
      expect(await listSpaces(client)).toBeGreaterThanOrEqual(1);

      const deleted = await client.deleteSpace({ requestId: newId(), actAs: null });
      expect(deleted.existed).toBe(true);
      expect(deleted.space).toBe(created.space);

      // The registry row is genuinely gone: re-creating provisions afresh
      // (created = true), where a surviving row would replay as created = false.
      const recreated = await client.createSpace({
        metadata: null,
        requestId: newId(),
        actAs: null,
      });
      expect(recreated.created).toBe(true);
    } finally {
      await client.close();
    }
  });

  it("create is idempotent", async () => {
    const { client } = await connectFresh(t, t.namespace, UNCREATED);
    try {
      const first = await client.createSpace({ metadata: null, requestId: newId(), actAs: null });
      expect(first.created).toBe(true);

      // A create for an existing space returns the existing row, created=false.
      const second = await client.createSpace({ metadata: null, requestId: newId(), actAs: null });
      expect(second.created).toBe(false);
      expect(second.space).toBe(first.space);
    } finally {
      await client.close();
    }
  });

  it("delete of a never-provisioned space reports absent", async () => {
    const { client } = await connectFresh(t, t.namespace, UNCREATED);
    try {
      // Fresh agent that never provisioned or wrote: no registry row.
      const deleted = await client.deleteSpace({ requestId: newId(), actAs: null });
      expect(deleted.existed).toBe(false);
      expect(deleted.memoriesForgotten).toBe(0n);
    } finally {
      await client.close();
    }
  });

  it("a never-created space refuses reads and writes until SPACE_CREATE", async () => {
    const { client } = await connectFresh(t, t.namespace, UNCREATED);
    try {
      const write = await rejectionOf(
        client.encode(new EncodeBuilder("written too early").build()),
      );
      expect(isSpaceNotFound(write), String(write)).toBe(true);

      const read = await rejectionOf(client.memoryList(listRequest()));
      expect(isSpaceNotFound(read), String(read)).toBe(true);

      await client.createSpace({ metadata: null, requestId: newId(), actAs: null });
      const stored = await client.encode(new EncodeBuilder("written after create").build());
      expect(stored.lsn > 0n).toBe(true);
    } finally {
      await client.close();
    }
  });

  it("one space cannot see another space's memory", async () => {
    // Isolation is a property of a pair of connections. An id from another
    // space reads as absent, not forbidden, so the verb is no existence oracle.
    const first = await connectFresh(t);
    const second = await connectFresh(t);
    try {
      const written = await first.client.encode(new EncodeBuilder("a private matter").build());
      const own = await first.client.memoryInspect({ memoryId: written.memoryId, actAs: null });
      expect(own.memoryId).toBe(written.memoryId);

      const foreign = await rejectionOf(
        second.client.memoryInspect({ memoryId: written.memoryId, actAs: null }),
      );
      expect(foreign).toBeInstanceOf(ServerError);
      expect((foreign as ServerError).category).toBe(ErrorCategoryWire.NotFound);

      const listed = await second.client.memoryList(listRequest());
      expect(listed.map((i) => i.memoryId)).not.toContain(written.memoryId);
    } finally {
      await first.client.close();
      await second.client.close();
    }
  });
});
