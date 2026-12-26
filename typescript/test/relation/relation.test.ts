/**
 * Feature: typed-graph RELATION verbs on a created space — create → get →
 * traverse, the evidence rule, supersede and tombstone (integration, real
 * server).
 *
 * RELATION_CREATE needs 1 to 8 active evidence memories in the caller's space.
 * A create carrying properties is refused with `ExactSpaceUnsupported`.
 *
 * None of these verbs has a conformance vector, so before this suite existed a
 * real server had never seen what TypeScript puts on the wire for any of them.
 * Gated on `BRAIN_SDK_IT_DATA` (see `scripts/it-server.sh`); skips offline.
 */

import { describe, expect, it } from "vitest";

import type { BrainClient } from "../../src/client.js";
import { isUnsupportedOnExactSpace } from "../../src/errors.js";
import { EncodeBuilder } from "../../src/verbs.js";
import type { RelationCreateRequest, WireUuid } from "../../src/wire/types.js";
import { memoryIdBytes } from "../../src/memory-id.js";
import { connectFresh, itTarget, rejectionOf, uniqueName } from "../common/harness.js";

const T = itTarget();

/** 2^64 - 1: "no end", the open upper bound of a bitemporal validity range. */
const FOREVER = (1n << 64n) - 1n;

async function entity(client: BrainClient, name: string): Promise<WireUuid> {
  const resp = (
    await client.createEntity({
      entityTypeId: 1,
      canonicalName: uniqueName(name),
      aliases: [],
      attributesBlob: new Uint8Array(0),
      sessionId: 0n,
      actAs: null,
    })
  ).value;
  return resp.entityId;
}

/** Encode `count` memories and return their ids in evidence form. */
async function evidence(client: BrainClient, count: number): Promise<WireUuid[]> {
  const ids: WireUuid[] = [];
  for (let i = 0; i < count; i++) {
    const text = `Ada and Babbage worked on the Analytical Engine (${uniqueName("note")}).`;
    const stored = (await client.encode(new EncodeBuilder(text).build())).value;
    ids.push(memoryIdBytes(stored.memoryId));
  }
  return ids;
}

function relation(from: WireUuid, to: WireUuid, ids: WireUuid[]): RelationCreateRequest {
  return {
    relationType: "org:collaborated_with",
    fromEntity: from,
    toEntity: to,
    propertiesBlob: new Uint8Array(0),
    evidence: { kind: "Inline", ids },
    extractorId: 0,
    confidence: 0.8,
    validFromUnixNanos: 0n,
    validToUnixNanos: FOREVER,
    sessionId: 0n,
    actAs: null,
  };
}

describe.skipIf(T === null)("relation (integration)", () => {
  const t = T!;

  it("create → get, then supersede extends the chain", async () => {
    const { client } = await connectFresh(t);
    try {
      const a = await entity(client, "Ada");
      const b = await entity(client, "Babbage");
      const ids = await evidence(client, 2);

      const created = (await client.createRelation(relation(a, b, ids))).value;

      const got = (
        await client.getRelation({
          relationId: created.relationId,
          followSupersession: false,
          actAs: null,
        })
      ).value;
      expect(got.relation).toMatchObject({
        identity: { relationId: created.relationId, relationType: "org:collaborated_with" },
        fromEntity: a,
        toEntity: b,
      });

      const superseded = (
        await client.supersedeRelation({
          oldRelationId: created.relationId,
          newRelation: relation(a, b, ids),
        })
      ).value;
      expect([...superseded.newRelationId]).not.toEqual([...created.relationId]);
      expect(superseded.version).toBe(2);
    } finally {
      await client.close();
    }
  });

  it("tombstone retires the relation", async () => {
    const { client } = await connectFresh(t);
    try {
      const a = await entity(client, "Ada");
      const b = await entity(client, "Babbage");
      const created = (await client.createRelation(relation(a, b, await evidence(client, 1))))
        .value;

      const tombstoned = (
        await client.tombstoneRelation({
          relationId: created.relationId,
          // 2 = UserRequest; free text goes in `reasonMessage`.
          reason: 2,
          reasonMessage: "merged duplicate",
        })
      ).value;
      const retired = (
        await client.getRelation({
          relationId: created.relationId,
          followSupersession: false,
          actAs: null,
        })
      ).value.relation;
      expect(retired.tombstoned).toBe(true);
      expect(retired.tombstonedAtUnixNanos).toBe(tombstoned.tombstonedAtUnixNanos);
    } finally {
      await client.close();
    }
  });

  it("create needs 1 to 8 evidence memories and no properties", async () => {
    const { client } = await connectFresh(t);
    try {
      const a = await entity(client, "Ada");
      const b = await entity(client, "Babbage");
      const ids = await evidence(client, 1);

      await expect(client.createRelation(relation(a, b, []))).rejects.toThrow();

      const nine = [
        ...ids,
        ...Array.from({ length: 8 }, () => crypto.getRandomValues(new Uint8Array(16))),
      ];
      await expect(client.createRelation(relation(a, b, nine))).rejects.toThrow();

      const withProperties = relation(a, b, ids);
      withProperties.propertiesBlob = new TextEncoder().encode("since=1833");
      const refused = await rejectionOf(client.createRelation(withProperties));
      expect(isUnsupportedOnExactSpace(refused), String(refused)).toBe(true);

      const created = (await client.createRelation(relation(a, b, ids))).value;
      expect(created.relationId.length).toBe(16);
    } finally {
      await client.close();
    }
  });

  it("traverses from an anchor entity to the relation it created", async () => {
    const { client } = await connectFresh(t);
    try {
      const a = await entity(client, "Ada");
      const b = await entity(client, "Babbage");
      const created = (await client.createRelation(relation(a, b, await evidence(client, 1))))
        .value;

      const paths = (
        await client.traverseRelations({
          startEntity: a,
          relationTypes: ["org:collaborated_with"],
          direction: 0, // outgoing
          maxDepth: 2,
          maxNodes: 100,
          labels: [],
          validity: "any",
          includeSuperseded: false,
          includeQualified: false,
          actAs: null,
        })
      ).value;

      for (const path of paths) {
        expect(path.steps.length, "a returned path carries at least one hop").toBeGreaterThan(0);
        path.steps.forEach((step, i) => {
          expect(step.depth, "hops are depth-ordered from the anchor").toBe(i + 1);
          expect(step.identity).toMatchObject({ relationType: "org:collaborated_with" });
        });
      }
      const firstHops = paths.map((p) => p.steps[0]!);
      expect(
        firstHops.some((s) => [...s.identity.relationId].join() === [...created.relationId].join()),
        "the walk from the anchor reaches the relation created in this space",
      ).toBe(true);
    } finally {
      await client.close();
    }
  });
});
