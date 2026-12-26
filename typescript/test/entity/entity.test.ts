/**
 * Feature: typed-graph ENTITY verbs on a created space — create converges on
 * a same-name entity, and ENTITY_UPDATE, RENAME, MERGE, UNMERGE and TOMBSTONE
 * commit in the space (integration, real server).
 *
 * Gated on `BRAIN_SDK_IT_DATA` (see `scripts/it-server.sh`); skips offline.
 */

import { describe, expect, it } from "vitest";

import type { BrainClient } from "../../src/client.js";
import { connectFresh, itTarget, uniqueName } from "../common/harness.js";

const T = itTarget();

async function createEntity(client: BrainClient, name: string): Promise<Uint8Array> {
  const r = (
    await client.createEntity({
      entityTypeId: 1,
      canonicalName: name,
      aliases: [],
      attributesBlob: new Uint8Array(),
      sessionId: 0n,
      actAs: null,
    })
  ).value;
  return r.entityId;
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

      const got = (await client.getEntity({ entityId: first, actAs: null })).value;
      expect(got.entity.canonicalName).toBe(name);
    } finally {
      await client.close();
    }
  });

  it("update, rename and tombstone commit in the space", async () => {
    const { client } = await connectFresh(t);
    try {
      const name = uniqueName("Ada");
      const id = await createEntity(client, name);

      const attributes = new TextEncoder().encode("role=mathematician");
      const updated = (
        await client.updateEntity({
          entityId: id,
          canonicalName: name,
          aliases: ["Ada"],
          attributesBlob: attributes,
        })
      ).value.entity;
      expect([...updated.entityId]).toEqual([...id]);
      expect([...updated.attributesBlob]).toEqual([...attributes]);

      const newName = uniqueName("Countess Lovelace");
      const renamed = (await client.renameEntity({ entityId: id, newCanonicalName: newName })).value
        .entity;
      expect([...renamed.entityId]).toEqual([...id]);
      const got = (await client.getEntity({ entityId: id, actAs: null })).value.entity;
      expect(
        got.canonicalName === newName || got.aliases.includes(newName),
        JSON.stringify({ canonicalName: got.canonicalName, aliases: got.aliases }),
      ).toBe(true);

      const tombstoned = (await client.tombstoneEntity({ entityId: id, reason: "test cleanup" }))
        .value;
      expect(tombstoned.tombstonedAtUnixNanos).toBeGreaterThan(0n);
    } finally {
      await client.close();
    }
  });

  it("merge and unmerge commit in the space", async () => {
    const { client } = await connectFresh(t);
    try {
      const survivor = await createEntity(client, uniqueName("NYC"));
      const merged = await createEntity(client, uniqueName("New York City"));

      const merge = (
        await client.mergeEntities({
          survivor,
          merged,
          confidence: 0.95,
          reason: "same city",
        })
      ).value;
      expect(merge.auditId.some((byte) => byte !== 0)).toBe(true);
      expect(merge.gracePeriodSeconds).toBeGreaterThan(0n);

      const restored = (await client.unmergeEntity({ mergedEntity: merged })).value;
      expect([...restored.restoredEntityId]).toEqual([...merged]);
    } finally {
      await client.close();
    }
  });
});
