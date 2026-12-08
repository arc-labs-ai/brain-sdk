/**
 * Feature: typed-graph STATEMENT verbs on a created space — create → history,
 * with supersede, tombstone and retract refused (integration, real server).
 *
 * STATEMENT_SUPERSEDE, STATEMENT_TOMBSTONE and STATEMENT_RETRACT are refused
 * there with `InvalidArgument` and "is not supported on an exact space"; a
 * claim is corrected by writing a new memory or creating a new statement.
 *
 * Gated on `BRAIN_SDK_IT_DATA` (see `scripts/it-server.sh`); skips offline.
 * Predicates must be namespaced ("namespace:name"); tombstone/retract reason
 * codes are 1..=4.
 */

import { describe, expect, it } from "vitest";

import { newId } from "../../src/client.js";
import type { BrainClient } from "../../src/client.js";
import { isUnsupportedOnExactSpace } from "../../src/errors.js";
import type { StatementCreateRequest } from "../../src/wire/types.js";
import { connectFresh, itTarget, rejectionOf, uniqueName } from "../common/harness.js";

const T = itTarget();

async function subject(client: BrainClient): Promise<Uint8Array> {
  const r = await client.createEntity({
    entityTypeId: 1,
    canonicalName: uniqueName("Ada"),
    aliases: [],
    attributesBlob: new Uint8Array(),
    sessionId: 0n,
    requestId: newId(),
    actAs: null,
  });
  return r.entityId;
}

function fact(subj: Uint8Array, obj: string): StatementCreateRequest {
  return {
    kind: "Fact",
    subject: subj,
    predicate: "org:works_on",
    object: { kind: "Value", value: { kind: "Text", value: obj } },
    confidence: 0.9,
    evidence: { kind: "Inline", ids: [] },
    extractorId: 0,
    validFromUnixNanos: 0n,
    validToUnixNanos: 0xffffffffffffffffn,
    eventAtUnixNanos: 0n,
    schemaVersion: 1,
    sessionId: 0n,
    requestId: newId(),
    actAs: null,
  };
}

describe.skipIf(T === null)("statement (integration)", () => {
  const t = T!;

  it("create starts a history chain; supersede is refused", async () => {
    const { client } = await connectFresh(t);
    try {
      const subj = await subject(client);
      const first = await client.createStatement(fact(subj, "brain"));

      const superseded = await rejectionOf(
        client.supersedeStatement({
          oldStatementId: first.statementId,
          newStatement: fact(subj, "brain-db"),
          requestId: newId(),
        }),
      );
      expect(isUnsupportedOnExactSpace(superseded), String(superseded)).toBe(true);

      const history = await client.statementHistory({
        anchorId: first.statementId,
        includeTombstoned: true,
        // `0` is rejected by the server ("limit must be in 1..=1000");
        // 100 matches the Python SDK's default.
        limit: 100,
        cursor: new Uint8Array(),
      });
      expect(history.length).toBeGreaterThanOrEqual(1);
    } finally {
      await client.close();
    }
  });

  it("tombstone and retract are refused", async () => {
    const { client } = await connectFresh(t);
    try {
      const subj = await subject(client);

      const a = await client.createStatement(fact(subj, "one"));
      const ts = await rejectionOf(
        client.tombstoneStatement({
          statementId: a.statementId,
          reason: 1,
          reasonMessage: "superseded by hand",
          requestId: newId(),
        }),
      );
      expect(isUnsupportedOnExactSpace(ts), String(ts)).toBe(true);

      const rt = await rejectionOf(
        client.retractStatement({
          statementId: a.statementId,
          reason: 1,
          reasonMessage: "was wrong",
          requestId: newId(),
        }),
      );
      expect(isUnsupportedOnExactSpace(rt), String(rt)).toBe(true);
    } finally {
      await client.close();
    }
  });
});
