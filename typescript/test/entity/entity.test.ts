/**
 * Feature: typed-graph ENTITY verbs on a created space — create converges on
 * a same-name entity, and the editing verbs are refused (integration, real
 * server).
 *
 * A space's graph is written by extraction, ENTITY_CREATE and RELATION_CREATE.
 * ENTITY_UPDATE, RENAME, MERGE, UNMERGE and TOMBSTONE are refused there with
 * `InvalidArgument` and "is not supported on an exact space".
 *
 * Gated on `BRAIN_SDK_IT_DATA` (see `scripts/it-server.sh`); skips offline.
 */

import { describe, expect, it } from "vitest";

import { newId } from "../../src/client.js";
import type { BrainClient } from "../../src/client.js";
import { isUnsupportedOnExactSpace } from "../../src/errors.js";
import { connectFresh, itTarget, rejectionOf, uniqueName } from "../common/harness.js";

const T = itTarget();

async function createEntity(client: BrainClient, name: string): Promise<Uint8Array> {
  const r = await client.createEntity({
    entityTypeId: 1,
    canonicalName: name,
    aliases: [],
    attributesBlob: new Uint8Array(),
    sessionId: 0n,
    requestId: newId(),
    actAs: null,
  });
  return r.entityId;
}

/** Assert `call` is refused as not supported on an exact space. */
async function expectRefused(call: Promise<unknown>): Promise<void> {
  const err = await rejectionOf(call);
  expect(isUnsupportedOnExactSpace(err), String(err)).toBe(true);
}

describe.skipIf(T === null)("entity (integration)", () => {
  const t = T!;

  it("create returns the existing id for a same-name entity", async () => {
    const { client } = await connectFresh(t);
    try {
      const name = uniqueName("Ada");
      const first = await createEntity(client, name);
      const second = await createEntity(client, name);
      expect([...second]).toEqual([...first]);

      const got = await client.getEntity({ entityId: first, actAs: null });
      expect(got.entity.canonicalName).toBe(name);
    } finally {
      await client.close();
    }
  });

  it("update, rename and tombstone are refused", async () => {
    const { client } = await connectFresh(t);
    try {
      const id = await createEntity(client, uniqueName("Ada"));

      await expectRefused(
        client.updateEntity({
          entityId: id,
          canonicalName: uniqueName("Ada Lovelace"),
          aliases: ["Ada"],
          attributesBlob: new TextEncoder().encode("role=mathematician"),
          requestId: newId(),
        }),
      );
      await expectRefused(
        client.renameEntity({
          entityId: id,
          newCanonicalName: uniqueName("Countess Lovelace"),
          moveToAlias: true,
          requestId: newId(),
        }),
      );
      await expectRefused(
        client.tombstoneEntity({ entityId: id, reason: "test cleanup", requestId: newId() }),
      );
    } finally {
      await client.close();
    }
  });

  it("merge and unmerge are refused", async () => {
    const { client } = await connectFresh(t);
    try {
      const survivor = await createEntity(client, uniqueName("NYC"));
      const merged = await createEntity(client, uniqueName("New York City"));

      await expectRefused(
        client.mergeEntities({
          survivor,
          merged,
          confidence: 0.95,
          reason: "same city",
          requestId: newId(),
        }),
      );
      await expectRefused(client.unmergeEntity({ mergedEntity: merged, requestId: newId() }));
    } finally {
      await client.close();
    }
  });
});
