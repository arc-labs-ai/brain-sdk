/**
 * A recall frame carries the graph paths a cue's chain of relations walked: a
 * complete path answers with its last edge's far end, a partial one answers
 * nothing and says why the walk stopped. Decoding refuses a path whose
 * completion disagrees with its edges, answer or order, and every path list is
 * capped.
 */

import { describe, expect, it } from "vitest";

import { fromCbor, toCbor } from "../../src/wire/cbor.js";
import {
  type ClaimValue,
  type EntityRef,
  type GenericRelationSlot,
  MAX_EDGE_MEMORIES,
  MAX_PATHS,
  MAX_PATH_EDGES,
  type PathEdgeWire,
  type PathView,
  PremiseExtractionWire,
  PremiseStateWire,
  PremiseUnknownWire,
  type PremiseWire,
  RecallDegradedWire,
  type RecallResponseFrame,
  type RecallTraceWalk,
  decodeRecallResponse,
  encodeRecallResponse,
  recallAnswerFromFrames,
} from "../../src/wire/types.js";
import { readBin } from "../common/_corpus.js";

type CborMap = Map<string, unknown>;

function entity(byte: number, name: string, kind: string): EntityRef {
  return { id: new Uint8Array(16).fill(byte), name, kind };
}

const maria = entity(1, "Maria", "person");
const brandt = entity(2, "Dr. Lena Brandt", "person");
const apixaban: ClaimValue = {
  kind: "entity",
  entity: entity(3, "apixaban", "drug"),
  classes: [],
};

function edge(from: EntityRef, to: ClaimValue, memoryId: bigint): PathEdgeWire {
  return {
    evidence: { kind: "claim", statementId: new Uint8Array(16).fill(0x5a) },
    relation: { label: "prescribes", class: { kind: "sense" } },
    direction: "forward",
    from,
    to,
    memories: [{ memoryId, quote: "Dr. Lena Brandt prescribes apixaban." }],
  };
}

const seen = edge(maria, { kind: "entity", entity: brandt, classes: [] }, 7n);
const prescribes = edge(brandt, apixaban, 8n);
const anchor = { entity: maria, operand: 0, ambiguous: false };

const complete: PathView = {
  anchor,
  edges: [seen, prescribes],
  answer: apixaban,
  completion: { kind: "complete" },
  score: 0.5,
  truncatedSteps: 0,
};

const partial: PathView = {
  anchor,
  edges: [seen],
  answer: null,
  completion: { kind: "partial", reached: 1, of: 2, stop: "no_edge" },
  score: 0.75,
  truncatedSteps: 1,
};

function frameWith(paths: PathView[]): RecallResponseFrame {
  return { ...decodeRecallResponse(readBin("resp_recall")), paths };
}

function encoded(frame: RecallResponseFrame): CborMap {
  return fromCbor(encodeRecallResponse(frame), true) as CborMap;
}

function pathsOf(frame: CborMap): CborMap[] {
  return frame.get("paths") as CborMap[];
}

function refuses(frame: CborMap): void {
  expect(() => decodeRecallResponse(toCbor(frame))).toThrow();
}

describe("recall paths", () => {
  it("round trips, and a complete path's answer is its last edge's far end", () => {
    const frame = frameWith([complete, partial]);
    const raw = encoded(frame);
    expect(pathsOf(raw)[0]!.get("completion")).toBe("complete");
    expect(pathsOf(raw)[1]!.has("answer")).toBe(false);
    const partialCompletion = pathsOf(raw)[1]!.get("completion") as CborMap;
    expect([...partialCompletion.keys()]).toEqual(["partial"]);
    const decoded = decodeRecallResponse(encodeRecallResponse(frame));
    expect(decoded.paths).toEqual([complete, partial]);
    expect(recallAnswerFromFrames([decoded]).paths).toEqual(decoded.paths);
  });

  it("a frame without paths omits the key and reads as empty", () => {
    const frame = decodeRecallResponse(readBin("resp_recall"));
    expect(frame.paths).toEqual([]);
    expect(encoded(frame).has("paths")).toBe(false);
    expect(recallAnswerFromFrames([frame]).paths).toEqual([]);
  });

  it("every direction and stop round trips, and kind_mismatch may reach every relation", () => {
    const backward: PathEdgeWire = {
      ...seen,
      direction: "backward",
      memories: [{ memoryId: (1n << 128n) - 1n, quote: null }],
    };
    for (const stop of ["deadline", "rows", "no_edge"] as const) {
      const path: PathView = {
        ...partial,
        edges: [backward],
        completion: { kind: "partial", reached: 1, of: 3, stop },
        truncatedSteps: 0,
      };
      expect(decodeRecallResponse(encodeRecallResponse(frameWith([path]))).paths).toEqual([path]);
    }
    const kindMismatch: PathView = {
      ...partial,
      anchor: { ...anchor, operand: 1, ambiguous: true },
      completion: { kind: "partial", reached: 1, of: 1, stop: "kind_mismatch" },
    };
    expect(decodeRecallResponse(encodeRecallResponse(frameWith([kindMismatch]))).paths).toEqual([
      kindMismatch,
    ]);
  });

  it("refuses a path whose completion disagrees with its edges or answer", () => {
    const shapes: PathView[] = [
      { ...complete, answer: null },
      { ...complete, answer: { kind: "literal", text: "warfarin" } },
      { ...complete, edges: [] },
      { ...partial, answer: apixaban },
      {
        ...partial,
        completion: { kind: "partial", reached: 1, of: 3, stop: "deadline" },
        edges: [seen, seen],
      },
      { ...partial, completion: { kind: "partial", reached: 1, of: 1, stop: "no_edge" } },
      { ...complete, truncatedSteps: 3 },
    ];
    for (const shape of shapes) {
      // The encoder writes what it is given; the decoder is the gate.
      refuses(encoded(frameWith([shape])));
    }
  });

  it("refuses a partial path ahead of a complete one", () => {
    const raw = encoded(frameWith([complete, partial]));
    raw.set("paths", [...pathsOf(raw)].reverse());
    refuses(raw);
  });

  it("caps paths per frame, edges per path and memories per edge", () => {
    const overPaths = encoded(frameWith([complete]));
    const one = pathsOf(overPaths)[0]!;
    overPaths.set(
      "paths",
      Array.from({ length: MAX_PATHS + 1 }, () => one),
    );
    refuses(overPaths);

    const longPath: PathView = {
      ...partial,
      edges: Array.from({ length: MAX_PATH_EDGES + 1 }, () => seen),
      completion: { kind: "partial", reached: MAX_PATH_EDGES + 1, of: 10, stop: "rows" },
      truncatedSteps: 0,
    };
    refuses(encoded(frameWith([longPath])));

    const crowdedEdge: PathEdgeWire = {
      ...seen,
      memories: Array.from({ length: MAX_EDGE_MEMORIES + 1 }, () => seen.memories[0]!),
    };
    refuses(encoded(frameWith([{ ...partial, edges: [crowdedEdge] }])));

    const unknownKey = encoded(frameWith([complete]));
    pathsOf(unknownKey)[0]!.set("weight", 1);
    refuses(unknownKey);
  });

  it("a traced recall records its graph walk and a deadline stop degrades it", () => {
    const walk: RecallTraceWalk = {
      depths: [{ rowsAllowed: 64, rowsRead: 12, statesExpanded: 3, pruned: 1, truncated: 0 }],
      refused: {
        superseded: 1,
        denied: 2,
        modality: 3,
        unbound: 4,
        notAdmitted: 5,
        outOfWindow: 6,
      },
      cyclesSkipped: 1,
      witnessRejects: 2,
      stop: { reason: "deadline", depth: 2 },
      reads: 9,
      elapsedUs: 1250n,
      slowestReadUs: 400n,
      paths: [
        { complete: true, reserved: 2 },
        { complete: false, reserved: 0 },
      ],
    };
    const traced = decodeRecallResponse(readBin("resp_recall_trace"));
    expect(traced.trace!.walk).toBeUndefined();
    expect((encoded(traced).get("trace") as CborMap).has("walk")).toBe(false);
    const frame: RecallResponseFrame = {
      ...traced,
      trace: { ...traced.trace!, walk },
      degraded: RecallDegradedWire.GraphWalk,
    };
    const decoded = decodeRecallResponse(encodeRecallResponse(frame));
    expect(decoded.trace!.walk).toEqual(walk);
    expect(decoded.degraded).toBe(RecallDegradedWire.GraphWalk);
    expect(encoded(frame).get("degraded")).toBe(1);
  });

  it("a premise held only by another subject is unknown with other_holder", () => {
    const premise: PremiseWire = {
      state: PremiseStateWire.Unknown,
      asked: [entity(4, "Bob", "person").id],
      found: [maria.id],
      unknown: PremiseUnknownWire.OtherHolder,
      claims: [
        {
          statement: new Uint8Array(16).fill(0x5a),
          memory: 7n,
          subject: maria.id,
          basis: { basis: "declared", agent: "segment_creator" },
        },
      ],
      memories: [{ memory: 7n, extraction: PremiseExtractionWire.Settled, unresolved: 0 }],
    };
    const frame = { ...decodeRecallResponse(readBin("resp_recall")), premise };
    const written = encoded(frame).get("premise") as CborMap;
    expect(written.get("unknown")).toBe(5);
    expect(decodeRecallResponse(encodeRecallResponse(frame)).premise).toEqual(premise);
  });
  it("a path edge names the claim or the projected relation it crossed", () => {
    const role = (slot: string): CborMap => new Map([["slot", slot]]);
    const relation = new Map([
      [
        "assertion_relation",
        new Map<string, unknown>([
          ["relation_id", new Uint8Array(16).fill(0x3c)],
          ["from_role", role("subject")],
          ["to_role", role("object")],
          ["time", new Map([["unknown", new Map([["axis", "occurred"]])]])],
        ]),
      ],
    ]);
    const frame = encoded(frameWith([complete]));
    const edges = pathsOf(frame)[0]!.get("edges") as CborMap[];
    edges[0]!.set("evidence", relation);
    const decoded = decodeRecallResponse(toCbor(frame));
    const projected = decoded.paths[0]!.edges[0]!.evidence;
    expect(projected).toEqual({
      kind: "assertion_relation",
      relationId: new Uint8Array(16).fill(0x3c),
      fromRole: { slot: "subject" },
      toRole: { slot: "object" },
      time: { kind: "unknown", axis: "occurred" },
    });
    expect(decoded.paths[0]!.edges[1]!.evidence).toEqual({
      kind: "claim",
      statementId: new Uint8Array(16).fill(0x5a),
    });
    expect(encodeRecallResponse(decoded)).toEqual(toCbor(frame));
  });

  it("a path edge with a bare statement instead of evidence is refused", () => {
    const frame = encoded(frameWith([complete]));
    const edge0 = (pathsOf(frame)[0]!.get("edges") as CborMap[])[0]!;
    const claim = (edge0.get("evidence") as CborMap).get("claim") as CborMap;
    edge0.delete("evidence");
    edge0.set("statement", claim.get("statement_id"));
    expect(() => decodeRecallResponse(toCbor(frame))).toThrow(/statement/);
  });

  const projectedSlots: GenericRelationSlot[] = [
    "object",
    "recipient",
    "participant",
    "destination",
    "location",
    "origin",
    "subject",
    "content",
    "about",
    "time",
    "reason",
    "manner",
    "condition",
    "quantity",
  ];
  it.each(projectedSlots)("a projected relation end decodes the %s slot", (slot) => {
    const stated = new Map([
      [
        "stated",
        new Map<string, unknown>([
          ["axis", "valid"],
          [
            "bounds",
            new Map<string, unknown>([
              ["start", new Map([["known", new Map([["Instant", 10]])]])],
              ["end", "open"],
            ]),
          ],
          ["precision", "Day"],
          ["approximate", true],
          ["anchor", new Map([["source_recorded", null]])],
        ]),
      ],
    ]);
    const frame = encoded(frameWith([complete]));
    const edges = pathsOf(frame)[0]!.get("edges") as CborMap[];
    edges[0]!.set(
      "evidence",
      new Map([
        [
          "assertion_relation",
          new Map<string, unknown>([
            ["relation_id", new Uint8Array(16).fill(0x3c)],
            ["from_role", new Map([["slot", slot]])],
            [
              "to_role",
              new Map([
                ["slot", "qualifier"],
                ["name", "dosage"],
              ]),
            ],
            ["time", stated],
          ]),
        ],
      ]),
    );
    const decoded = decodeRecallResponse(toCbor(frame));
    expect(decoded.paths[0]!.edges[0]!.evidence).toEqual({
      kind: "assertion_relation",
      relationId: new Uint8Array(16).fill(0x3c),
      fromRole: { slot },
      toRole: { slot: "qualifier", name: "dosage" },
      time: {
        kind: "stated",
        axis: "valid",
        bounds: {
          start: { kind: "known", point: { kind: "instant", nanos: 10n } },
          end: { kind: "open" },
        },
        precision: "Day",
        approximate: true,
        anchor: { kind: "source_recorded", point: null },
      },
    });
    expect(encodeRecallResponse(decoded)).toEqual(toCbor(frame));
  });

  it("an unknown relation slot is refused", () => {
    const frame = encoded(frameWith([complete]));
    const edges = pathsOf(frame)[0]!.get("edges") as CborMap[];
    edges[0]!.set(
      "evidence",
      new Map([
        [
          "assertion_relation",
          new Map<string, unknown>([
            ["relation_id", new Uint8Array(16).fill(0x3c)],
            ["from_role", new Map([["slot", "instrument"]])],
            ["to_role", new Map([["slot", "object"]])],
            ["time", new Map([["unknown", new Map([["axis", "occurred"]])]])],
          ]),
        ],
      ]),
    );
    refuses(frame);
  });
});
