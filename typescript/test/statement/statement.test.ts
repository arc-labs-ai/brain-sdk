/**
 * Feature: typed-graph STATEMENT verbs on a created space — supersede extends
 * a claim's history chain and tombstone withdraws it (integration, real
 * server). A space statement cites 1 to 8 memories active in the space.
 *
 * Gated on `BRAIN_SDK_IT_DATA` (see `scripts/it-server.sh`); skips offline.
 * Predicates must be namespaced ("namespace:name"); tombstone/retract reason
 * codes are 1..=4.
 */

import { describe, expect, it } from "vitest";

import type { BrainClient } from "../../src/client.js";
import { memoryIdBytes } from "../../src/memory-id.js";
import { EncodeBuilder } from "../../src/verbs.js";
import type { StatementCreateRequest, WireUuid } from "../../src/wire/types.js";
import { connectFresh, itTarget, uniqueName } from "../common/harness.js";

const T = itTarget();

async function subject(client: BrainClient): Promise<Uint8Array> {
  const r = (
    await client.createEntity({
      entityTypeId: 1,
      canonicalName: uniqueName("Ada"),
      aliases: [],
      attributesBlob: new Uint8Array(),
      sessionId: 0n,
      actAs: null,
    })
  ).value;
  return r.entityId;
}

/** Encode one memory and return its id in evidence form. */
async function evidence(client: BrainClient): Promise<WireUuid> {
  const text = `Ada works on the engine (${uniqueName("note")}).`;
  const stored = (await client.encode(new EncodeBuilder(text).build())).value;
  return memoryIdBytes(stored.memoryId);
}

function fact(subj: Uint8Array, obj: string, evidenceId: WireUuid): StatementCreateRequest {
  return {
    kind: "Fact",
    subject: subj,
    predicate: "org:works_on",
    object: { kind: "Value", value: { kind: "Text", value: obj } },
    confidence: 0.9,
    evidence: { kind: "Inline", ids: [evidenceId] },
    extractorId: 0,
    validFromUnixNanos: 0n,
    validToUnixNanos: 0xffffffffffffffffn,
    eventAtUnixNanos: 0n,
    schemaVersion: 1,
    sessionId: 0n,
    actAs: null,
  };
}

describe.skipIf(T === null)("statement (integration)", () => {
  const t = T!;

  it("supersede extends the history chain", async () => {
    const { client } = await connectFresh(t);
    try {
      const subj = await subject(client);
      const ev = await evidence(client);
      const first = (await client.createStatement(fact(subj, "brain", ev))).value;

      const superseded = (
        await client.supersedeStatement({
          oldStatementId: first.statementId,
          newStatement: fact(subj, "brain-db", ev),
        })
      ).value;
      expect([...superseded.newStatementId]).not.toEqual([...first.statementId]);
      expect(superseded.version).toBe(2);
      expect([...superseded.chainRoot]).toEqual([...first.chainRoot]);

      const history = (
        await client.statementHistory({
          anchorId: first.statementId,
          includeTombstoned: true,
          // `0` is rejected by the server ("limit must be in 1..=1000");
          // 100 matches the Python SDK's default.
          limit: 100,
          cursor: new Uint8Array(),
        })
      ).value;
      expect(history.length).toBe(2);
    } finally {
      await client.close();
    }
  });

  it("tombstone withdraws the claim", async () => {
    const { client } = await connectFresh(t);
    try {
      const subj = await subject(client);
      const claim = (await client.createStatement(fact(subj, "one", await evidence(client)))).value;

      const tombstoned = (
        await client.tombstoneStatement({
          statementId: claim.statementId,
          reason: 1,
          reasonMessage: "superseded by hand",
        })
      ).value;
      expect(tombstoned.tombstonedAtUnixNanos).toBeGreaterThan(0n);

      const withdrawn = (
        await client.getStatement({
          statementId: claim.statementId,
          followSupersession: false,
          actAs: null,
        })
      ).value.statement;
      expect(withdrawn.tombstoned).toBe(true);
    } finally {
      await client.close();
    }
  });
});
