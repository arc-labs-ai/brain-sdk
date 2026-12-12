/**
 * Feature: RECALL — read episodic memory (integration, real server).
 *
 * Gated on `BRAIN_SDK_IT_DATA` (see `scripts/it-server.sh`); skips offline.
 * ENCODE is durable on ack and already in the semantic index, but the lexical
 * entry commits later and until it does RRF fusion can rank the new memory out
 * of the result set, so these use `recallUntil` to poll for read-your-writes
 * visibility.
 */

import { describe, expect, it } from "vitest";

import { EncodeBuilder, RecallBuilder } from "../../src/verbs.js";
import { isExplicitlyEmpty } from "../../src/wire/types.js";
import { connectFresh, itTarget, recallUntil } from "../common/harness.js";

const T = itTarget();

describe.skipIf(T === null)("recall (integration)", () => {
  const t = T!;

  it("finds what was encoded", async () => {
    const { client } = await connectFresh(t);
    try {
      const stored = (
        await client.encode(new EncodeBuilder("My favorite programming language is Rust.").build())
      ).value.memoryId;

      const req = new RecallBuilder("What language do I like?").maxResults(10).text(true).build();
      const answer = await recallUntil(client, req, (a) =>
        a.memories.some((m) => m.memoryId === stored),
      );
      // An undeclared cue answers `Passages`; `Empty` would mean the engine
      // read a cell and found no current claim, which this recall never asks.
      expect(isExplicitlyEmpty(answer)).toBe(false);
      expect(answer.memories.some((m) => m.memoryId === stored)).toBe(true);
    } finally {
      await client.close();
    }
  });

  it("respects the maxResults cap", async () => {
    const { client } = await connectFresh(t);
    try {
      for (let i = 0; i < 8; i++) {
        (await client.encode(new EncodeBuilder(`Fact number ${i} about coffee brewing.`).build()))
          .value;
      }
      const req = new RecallBuilder("coffee").maxResults(3).text(true).build();
      const answer = await recallUntil(client, req, (a) => a.memories.length > 0);
      expect(answer.memories.length).toBeGreaterThan(0);
      expect(answer.memories.length).toBeLessThanOrEqual(3);
    } finally {
      await client.close();
    }
  });

  it("accepts a confidence threshold", async () => {
    const { client } = await connectFresh(t);
    try {
      (await client.encode(new EncodeBuilder("The capital of Japan is Tokyo.").build())).value;
      const req = new RecallBuilder("capital of Japan").confidence(0).text(true).build();
      const answer = await recallUntil(client, req, (a) => a.memories.length > 0);
      expect(answer.memories.length).toBeGreaterThan(0);
    } finally {
      await client.close();
    }
  });
});
