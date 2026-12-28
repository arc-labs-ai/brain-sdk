/**
 * A recall hit carries its claims attributed to a holder, a frame carries
 * per-holder sets, and the trace names the evidence a read fault left out.
 */

import { describe, expect, it } from "vitest";

import { fromCbor, toCbor } from "../../src/wire/cbor.js";
import {
  type EntityRef,
  type HitClaim,
  MAX_HIT_CLAIMS,
  MAX_LISTED_CLAIM_SOURCES,
  PremiseContradictionWire,
  PremiseExtractionWire,
  PremiseStateWire,
  PremiseUnknownWire,
  type PremiseWire,
  decodeRecallResponse,
  encodeRecallResponse,
  recallAnswerFromFrames,
} from "../../src/wire/types.js";
import { readBin } from "../common/_corpus.js";

type CborMap = Map<string, unknown>;

function recallFrame(name = "resp_recall"): CborMap {
  return fromCbor(readBin(name), true) as CborMap;
}

function get(map: CborMap, key: string): unknown {
  expect(map.has(key), key).toBe(true);
  return map.get(key);
}

function hit(frame: CborMap): CborMap {
  return (get(frame, "memories") as CborMap[])[0]!;
}

function hitClaim(frame: CborMap): CborMap {
  return (get(hit(frame), "claims") as CborMap[])[0]!;
}

function firstSet(frame: CborMap): CborMap {
  return (get(frame, "sets") as CborMap[])[0]!;
}

function firstMember(frame: CborMap): CborMap {
  return (get(firstSet(frame), "members") as CborMap[])[0]!;
}

function diagnostics(frame: CborMap): CborMap {
  return get(get(frame, "trace") as CborMap, "diagnostics") as CborMap;
}

function decodes(frame: CborMap) {
  return decodeRecallResponse(toCbor(frame));
}

function decodeError(frame: CborMap): string {
  try {
    decodeRecallResponse(toCbor(frame));
  } catch (error) {
    return (error as Error).message;
  }
  throw new Error("expected the frame to be refused");
}

const ana: EntityRef = { id: new Uint8Array(16).fill(10), name: "Ana", kind: "person" };

describe("recall evidence", () => {
  it("a recall hit carries its claims attributed to a holder", () => {
    const frame = decodeRecallResponse(readBin("resp_recall"));
    expect(frame.memories).toHaveLength(1);
    const [memory] = frame.memories;
    expect(memory!.claims).toHaveLength(1);
    const claim = memory!.claims[0]!;
    expect(claim.holder).toEqual(ana);
    expect(claim.subjectText).toBe("Ana");
    expect(claim.relation).toEqual({
      label: "likes",
      class: { kind: "property", cardinality: "many" },
    });
    expect(claim.value).toEqual({ kind: "literal", text: "coffee" });
    expect(claim.polarity).toBe("negative");
    expect(claim.modality).toBe("actual");
    expect(claim.kind).toBe("state");
    expect(claim.eventAtUnixNanos).toBe(7n);
    expect(claim.currency).toBe("current");
    expect(claim.sources).toEqual({
      count: 1,
      first: [{ memoryId: memory!.memoryId, sessionOrdinal: null }],
    });
  });

  it("a recall frame carries a holder set with its readings and member evidence", () => {
    const frame = decodeRecallResponse(readBin("resp_recall"));
    expect(frame.sets).toHaveLength(1);
    const set = frame.sets[0]!;
    expect(set.holder).toEqual(ana);
    expect(set.spans).toEqual([{ readings: [{ label: "drink", kind: "class" }], relaxed: false }]);
    expect([set.total, set.truncation]).toEqual([3, "budget"]);
    expect(set.members).toHaveLength(1);
    const member = set.members[0]!;
    const claim = member.claim;
    expect(claim.relation.class).toEqual({ kind: "holding" });
    expect(claim.value).toEqual({
      kind: "entity",
      entity: { id: new Uint8Array(16).fill(11), name: "coffee", kind: "thing" },
      classes: ["drink"],
    });
    expect(claim.modality).toBe("intended");
    expect(claim.currency).toBe("ended");
    expect(claim.eventAtUnixNanos).toBeNull();
    expect(claim.sources.count).toBe(4);
    expect(claim.sources.first.map((s) => [s.memoryId, s.sessionOrdinal])).toEqual([
      [11n, 2n],
      [12n, 2n],
      [13n, 2n],
    ]);
    expect(member.occurrences).toHaveLength(1);
    const occurrence = member.occurrences[0]!;
    expect(occurrence.sessionOrdinal).toBe(2n);
    expect(occurrence.atUnixNanos).toBe(1_700_000_000_123_000_000n);
    expect(member.role).toBe("object");
    expect(member.occurrenceTotal).toBe(2);
    expect(member.evidence).toEqual({
      kind: "quote",
      memoryId: occurrence.memoryId,
      text: "Ana likes coffee",
    });
    expect(encodeRecallResponse(frame)).toEqual(readBin("resp_recall"));

    expect(recallAnswerFromFrames([frame]).sets).toEqual(frame.sets);
  });

  it("a frame without sets omits the key and reads as empty", () => {
    const frame = decodeRecallResponse(readBin("resp_recall_trace"));
    expect(frame.sets).toEqual([]);
    const encoded = fromCbor(encodeRecallResponse(frame), true) as CborMap;
    expect(encoded.has("sets")).toBe(false);
    expect(recallAnswerFromFrames([frame]).sets).toEqual([]);
  });

  it("the aggregated answer carries the final frame's sets", () => {
    const withSets = decodeRecallResponse(readBin("resp_recall"));
    const withoutSets = decodeRecallResponse(readBin("resp_recall_trace"));
    expect(recallAnswerFromFrames([withoutSets, withSets]).sets).toEqual(withSets.sets);
    expect(recallAnswerFromFrames([withSets, withoutSets]).sets).toEqual([]);
    expect(recallAnswerFromFrames([]).sets).toEqual([]);
  });

  it("every claim value and relation class round-trips", () => {
    const base = decodeRecallResponse(readBin("resp_recall"));
    const claim = (
      relation: HitClaim["relation"]["class"],
      value: HitClaim["value"],
    ): HitClaim => ({
      holder: null,
      subjectText: "the team",
      relation: { label: "rel", class: relation },
      value,
      polarity: "positive",
      modality: "possible",
      kind: "event",
      eventAtUnixNanos: null,
      currency: "superseded",
      sources: { count: 1, first: [{ memoryId: 5n, sessionOrdinal: 1n }] },
    });
    const claims = [
      claim(
        { kind: "property", cardinality: "one" },
        { kind: "quantity", value: "2.5", high: "3", unit: "km" },
      ),
      claim({ kind: "sense" }, { kind: "time", stated: "2026-05" }),
      claim({ kind: "declared" }, { kind: "quantity", value: "4", high: null, unit: null }),
    ];
    const frame = { ...base, memories: [{ ...base.memories[0]!, claims }] };
    const bytes = encodeRecallResponse(frame);
    const rows = get(hit(fromCbor(bytes, true) as CborMap), "claims") as CborMap[];
    const relationClass = (row: CborMap) => get(get(row, "relation") as CborMap, "class");
    expect(relationClass(rows[0]!)).toEqual(new Map([["property", "one"]]));
    expect(get(get(rows[1]!, "value") as CborMap, "time")).toEqual(
      new Map([["stated", "2026-05"]]),
    );
    expect(relationClass(rows[1]!)).toBe("sense");
    expect(relationClass(rows[2]!)).toBe("declared");
    expect(get(rows[0]!, "currency")).toBe("superseded");
    expect(get(rows[0]!, "modality")).toBe("possible");
    expect(decodeRecallResponse(bytes).memories[0]!.claims).toEqual(claims);
  });

  it("a hit without claims is refused and an unknown key is named", () => {
    const frame = recallFrame();
    const memory = hit(frame);
    memory.delete("claims");
    expect(decodeError(frame)).toContain("missing field: claims");
    memory.set("unknown_evidence", []);
    expect(decodeError(frame)).toContain("unknown_evidence");
  });

  it("a hit over six claims is refused", () => {
    const frame = recallFrame();
    const claim = hitClaim(frame);
    hit(frame).set("claims", Array(MAX_HIT_CLAIMS).fill(claim));
    expect(decodes(frame).memories[0]!.claims).toHaveLength(MAX_HIT_CLAIMS);
    hit(frame).set("claims", Array(MAX_HIT_CLAIMS + 1).fill(claim));
    expect(decodeError(frame)).toContain("at most 6");
  });

  it("claim sources list exactly the first three citing memories", () => {
    const withSources = (count: number, listed: number) => {
      const frame = recallFrame();
      const claim = new Map(hitClaim(frame));
      claim.set(
        "sources",
        new Map<string, unknown>([
          ["count", count],
          [
            "first",
            Array.from(
              { length: listed },
              (_, id) =>
                new Map<string, unknown>([
                  ["memory_id", id],
                  ["session_ordinal", null],
                ]),
            ),
          ],
        ]),
      );
      hit(frame).set("claims", [claim]);
      return frame;
    };

    const many = decodes(withSources(9, 3)).memories[0]!.claims[0]!.sources;
    expect([many.count, many.first.length]).toEqual([9, 3]);
    for (const [count, listed, refusal] of [
      [9, 4, "at most 3"],
      [9, 2, "do not match a count of 9"],
      [1, 0, "do not match a count of 1"],
      [0, 1, "do not match a count of 0"],
    ] as const) {
      expect(decodeError(withSources(count, listed)), `${count}/${listed}`).toContain(refusal);
    }
  });

  it("an entity value over two classes is refused", () => {
    const withClasses = (classes: string[]) => {
      const frame = recallFrame();
      const value = get(get(firstMember(frame), "claim") as CborMap, "value") as CborMap;
      (get(value, "entity") as CborMap).set("classes", classes);
      return frame;
    };
    expect(decodes(withClasses(["drink", "food"])).sets[0]!.members[0]!.claim.value).toMatchObject({
      kind: "entity",
      classes: ["drink", "food"],
    });
    expect(decodeError(withClasses(["drink", "food", "gift"]))).toContain("at most 2");
  });

  it("round-trips sets, members and occurrences without fixed count limits", () => {
    const frame = recallFrame();
    const set = firstSet(frame);
    const member = firstMember(frame);
    const occurrence = (get(member, "occurrences") as CborMap[])[0]!;

    const withOccurrences = (count: number) =>
      new Map(member)
        .set(
          "occurrences",
          Array.from({ length: count }, (_, index) =>
            new Map(occurrence).set("at_unix_nanos", BigInt(index + 1) * 86_400_000_000_000n),
          ),
        )
        .set("occurrence_total", count);
    const setWithThirtyThreeMembers = new Map(set)
      .set("members", [withOccurrences(9), ...Array(32).fill(member)])
      .set("total", 33)
      .set("truncation", null);
    const setWithFourOccurrences = new Map(set)
      .set("members", [withOccurrences(4)])
      .set("total", 1)
      .set("truncation", null);
    frame.set("sets", [setWithThirtyThreeMembers, ...Array(6).fill(setWithFourOccurrences)]);

    const decoded = decodes(frame);
    expect(decoded.sets).toHaveLength(7);
    expect(decoded.sets[0]!.members).toHaveLength(33);
    expect(decoded.sets[0]!.members[0]!.occurrences).toHaveLength(9);
    expect(decoded.sets[0]!.members[0]!.occurrenceTotal).toBe(9);
    const occurrenceCount = decoded.sets
      .flatMap(({ members }) => members)
      .reduce((total, row) => total + row.occurrences.length, 0);
    expect(occurrenceCount).toBe(65);
    expect(decodeRecallResponse(encodeRecallResponse(decoded))).toEqual(decoded);
  });

  it("a quote over 160 UTF-8 bytes is refused", () => {
    const withQuote = (quote: string) => {
      const frame = recallFrame();
      const evidence = get(firstMember(frame), "evidence") as CborMap;
      (get(evidence, "quote") as CborMap).set("text", quote);
      return frame;
    };
    const exact = "é".repeat(80);
    expect(decodes(withQuote(exact)).sets[0]!.members[0]!.evidence).toMatchObject({ text: exact });
    expect(decodeError(withQuote(`${exact}a`))).toContain("161-byte quote exceeds 160 bytes");
  });

  it("a set total must agree with its members", () => {
    const withTotal = (total: number, truncation: string | null) => {
      const frame = recallFrame();
      const set = firstSet(frame);
      set.set("total", total);
      set.set("truncation", truncation);
      return frame;
    };
    expect(decodes(withTotal(1, null)).sets[0]!.total).toBe(1);
    expect(decodes(withTotal(1, "deadline")).sets[0]!.total).toBe(1);
    for (const [total, truncation] of [
      [3, null],
      [0, null],
      [0, "budget"],
    ] as const) {
      expect(decodeError(withTotal(total, truncation)), `${total}/${truncation}`).toContain(
        `a set total of ${total} disagrees`,
      );
    }
  });

  it("member evidence can cite a hit and a span can summarize occurrences", () => {
    const frame = recallFrame();
    const set = firstSet(frame);
    const span = (get(set, "spans") as CborMap[])[0]!;
    const reading = (get(span, "readings") as CborMap[])[0]!;
    reading.set("kind", "relation_of");
    span.set(
      "occurrences",
      new Map([
        ["occurrences", 3],
        ["open_ended", 2],
        ["possibly_restated", 1],
      ]),
    );
    const member = firstMember(frame);
    member.set("role", "subject");
    member.set("evidence", new Map([["hit", new Map([["rank", 0]])]]));

    const decoded = decodes(frame);
    expect(decoded.sets[0]!.spans[0]).toEqual({
      readings: [{ label: "drink", kind: "relation_of" }],
      relaxed: false,
      occurrences: { occurrences: 3, openEnded: 2, possiblyRestated: 1 },
    });
    expect(decoded.sets[0]!.members[0]).toMatchObject({
      role: "subject",
      evidence: { kind: "hit", rank: 0 },
    });
    const encoded = fromCbor(encodeRecallResponse(decoded), true) as CborMap;
    expect(get(encoded, "sets")).toEqual(get(frame, "sets"));
  });

  it("a member total cannot be smaller than its occurrence list", () => {
    const frame = recallFrame();
    firstMember(frame).set("occurrence_total", 0);
    expect(decodeError(frame)).toContain("an occurrence total of 0 is less than 1 listed");
  });

  it("a member quote must cite a listed occurrence", () => {
    const frame = recallFrame();
    const evidence = get(firstMember(frame), "evidence") as CborMap;
    (get(evidence, "quote") as CborMap).set("memory_id", 22n);
    expect(decodeError(frame)).toContain("quote source is absent");
  });

  it("an evidence map refuses a key the server does not send", () => {
    const frame = recallFrame();
    hitClaim(frame).set("confidence", 1);
    expect(decodeError(frame)).toContain("unknown field: confidence");
  });

  it("a recall trace names the evidence a read fault left out", () => {
    const frame = recallFrame("resp_recall_trace");
    const decoded = decodes(frame);
    expect(decoded.trace!.diagnostics.omittedEvidence).toEqual([]);
    const encoded = fromCbor(encodeRecallResponse(decoded), true) as CborMap;
    expect(diagnostics(encoded).has("omitted_evidence")).toBe(false);

    diagnostics(frame).set("omitted_evidence", ["claims", "sets"]);
    const faulted = decodes(frame);
    expect(faulted.trace!.diagnostics.omittedEvidence).toEqual(["claims", "sets"]);
    const reencoded = fromCbor(encodeRecallResponse(faulted), true) as CborMap;
    expect([...diagnostics(reencoded).entries()].at(-1)).toEqual([
      "omitted_evidence",
      ["claims", "sets"],
    ]);
    expect(decodeRecallResponse(encodeRecallResponse(faulted))).toEqual(faulted);

    diagnostics(frame).set("omitted_evidence", ["statements"]);
    expect(decodeError(frame)).toContain("unknown text enum variant");
  });

  it("a hit without its exchange is refused", () => {
    const frame = recallFrame();
    hit(frame).delete("exchange");
    expect(decodeError(frame)).toContain("missing field: exchange");
  });

  it("an occurrence with no known date decodes as null and round-trips", () => {
    const frame = recallFrame();
    const occurrence = (get(firstMember(frame), "occurrences") as CborMap[])[0]!;
    occurrence.set("at_unix_nanos", null);
    const decoded = decodes(frame);
    expect(decoded.sets[0]!.members[0]!.occurrences[0]!.atUnixNanos).toBeNull();
    const encoded = fromCbor(encodeRecallResponse(decoded), true) as CborMap;
    const written = (get(firstMember(encoded), "occurrences") as CborMap[])[0]!;
    expect(written.has("at_unix_nanos")).toBe(true);
    expect(written.get("at_unix_nanos")).toBeNull();
    expect(decodeRecallResponse(encodeRecallResponse(decoded))).toEqual(decoded);
  });

  describe("premise", () => {
    const asked = new Uint8Array(16).fill(0x11);
    const other = new Uint8Array(16).fill(0x22);
    const statement = new Uint8Array(16).fill(0x33);

    function withPremise(entries: [string, unknown][]): CborMap {
      const frame = recallFrame();
      frame.set("premise", new Map<string, unknown>(entries));
      return frame;
    }

    function memoryRow(memory: bigint, extraction: number, unresolved: number): CborMap {
      return new Map<string, unknown>([
        ["memory", memory],
        ["extraction", extraction],
        ["unresolved", unresolved],
      ]);
    }

    it("an unknown premise is state five with its reason and the memories read", () => {
      const premise = decodes(
        withPremise([
          ["state", 5],
          ["asked", [asked]],
          ["found", []],
          ["unknown", 1],
          ["claims", []],
          ["memories", [memoryRow(7n, 1, 2), memoryRow(9n, 2, 0)]],
        ]),
      ).premise!;
      expect(premise.state).toBe(PremiseStateWire.Unknown);
      expect(premise.unknown).toBe(PremiseUnknownWire.Unresolved);
      expect("contradiction" in premise).toBe(false);
      expect(premise.claims).toEqual([]);
      expect(premise.memories).toEqual([
        { memory: 7n, extraction: PremiseExtractionWire.Settled, unresolved: 2 },
        { memory: 9n, extraction: PremiseExtractionWire.Pending, unresolved: 0 },
      ]);
    });

    it("every unknown reason and extraction outcome decodes", () => {
      for (const reason of [1, 2, 3, 4]) {
        const premise = decodes(
          withPremise([
            ["state", 5],
            ["asked", []],
            ["found", []],
            ["unknown", reason],
            ["claims", []],
            ["memories", [memoryRow(1n, reason, 0)]],
          ]),
        ).premise!;
        expect(premise.unknown).toBe(reason);
        expect(premise.memories[0]!.extraction).toBe(reason);
      }
    });

    it("a contradicted premise names a value conflict and its claims' subject basis", () => {
      const claim = (memory: bigint, basis: CborMap) =>
        new Map<string, unknown>([
          ["statement", statement],
          ["memory", memory],
          ["subject", asked],
          ["basis", basis],
        ]);
      const premise = decodes(
        withPremise([
          ["state", 2],
          ["asked", [asked]],
          ["found", []],
          ["contradiction", 2],
          [
            "claims",
            [
              claim(
                3n,
                new Map([
                  ["basis", "declared"],
                  ["agent", "creator"],
                ]),
              ),
              claim(
                4n,
                new Map<string, unknown>([
                  ["basis", "composer"],
                  ["label", "pro_form"],
                ]),
              ),
              claim(
                5n,
                new Map<string, unknown>([
                  ["basis", "composer"],
                  ["label", null],
                ]),
              ),
              claim(6n, new Map([["basis", "unrecorded"]])),
            ],
          ],
          ["memories", [memoryRow(3n, 1, 0)]],
        ]),
      ).premise!;
      expect(premise.state).toBe(PremiseStateWire.Contradicted);
      expect(premise.contradiction).toBe(PremiseContradictionWire.Value);
      expect("unknown" in premise).toBe(false);
      expect(premise.claims.map((c) => [c.memory, c.basis])).toEqual([
        [3n, { basis: "declared", agent: "creator" }],
        [4n, { basis: "composer", label: "pro_form" }],
        [5n, { basis: "composer", label: null }],
        [6n, { basis: "unrecorded" }],
      ]);
      expect(premise.claims[0]!.statement).toEqual(statement);
      expect(premise.claims[0]!.subject).toEqual(asked);
    });

    it("a premise reason must match its state", () => {
      const premise = (state: number, extra: [string, unknown][]) =>
        withPremise([
          ["state", state],
          ["asked", []],
          ["found", []],
          ...extra,
          ["claims", []],
          ["memories", []],
        ]);
      expect(decodeError(premise(2, []))).toContain("contradiction exactly when");
      expect(decodeError(premise(1, [["contradiction", 1]]))).toContain(
        "contradiction exactly when",
      );
      expect(decodeError(premise(5, []))).toContain("unknown reason exactly when");
      expect(decodeError(premise(3, [["unknown", 1]]))).toContain("unknown reason exactly when");
    });

    it("a premise refuses a missing claims list, an unknown basis and an unknown reason", () => {
      expect(
        decodeError(
          withPremise([
            ["state", 3],
            ["asked", []],
            ["found", []],
            ["memories", []],
          ]),
        ),
      ).toContain("missing field: claims");
      expect(
        decodeError(
          withPremise([
            ["state", 1],
            ["asked", [asked]],
            ["found", [asked]],
            [
              "claims",
              [
                new Map<string, unknown>([
                  ["statement", statement],
                  ["memory", 1n],
                  ["subject", asked],
                  ["basis", new Map([["basis", "guessed"]])],
                ]),
              ],
            ],
            ["memories", []],
          ]),
        ),
      ).toContain("unknown premise basis");
      expect(
        decodeError(
          withPremise([
            ["state", 5],
            ["asked", []],
            ["found", []],
            ["unknown", 9],
            ["claims", []],
            ["memories", []],
          ]),
        ),
      ).toContain("unknown enum discriminant: 9");
    });

    it("a premise round-trips and omits the reason fields its state lacks", () => {
      const base = decodes(recallFrame());
      const premises: PremiseWire[] = [
        {
          state: PremiseStateWire.Contradicted,
          asked: [asked],
          found: [other],
          contradiction: PremiseContradictionWire.OtherSubject,
          claims: [
            {
              statement,
              memory: 12n,
              subject: other,
              basis: { basis: "declared", agent: "segment_creator" },
            },
          ],
          memories: [{ memory: 12n, extraction: PremiseExtractionWire.Settled, unresolved: 0 }],
        },
        {
          state: PremiseStateWire.Unknown,
          asked: [asked],
          found: [],
          unknown: PremiseUnknownWire.ReadFault,
          claims: [],
          memories: [{ memory: 13n, extraction: PremiseExtractionWire.ReadFault, unresolved: 1 }],
        },
        {
          state: PremiseStateWire.NoEvidence,
          asked: [asked],
          found: [],
          claims: [],
          memories: [],
        },
      ];
      for (const premise of premises) {
        const bytes = encodeRecallResponse({ ...base, premise });
        const written = get(fromCbor(bytes, true) as CborMap, "premise") as CborMap;
        expect(written.has("contradiction")).toBe(premise.contradiction !== undefined);
        expect(written.has("unknown")).toBe(premise.unknown !== undefined);
        expect(written.has("claims")).toBe(true);
        expect(written.has("memories")).toBe(true);
        expect(decodeRecallResponse(bytes).premise).toEqual(premise);
      }
    });
  });

  it("a hit naming an unfamiliar retriever is refused", () => {
    const frame = recallFrame();
    hit(frame).set("contributing_retrievers", [0, 42]);
    expect(decodeError(frame)).toContain("unknown enum discriminant: 42");
  });
  it("a hit claim carries the cited times of its supporting assertions", () => {
    const assertionId = (ordinal: number): CborMap =>
      new Map<string, unknown>([
        ["memory_id", 1 << 16],
        ["generation", 2],
        ["ordinal", ordinal],
      ]);
    const stated = new Map([
      [
        "stated",
        new Map<string, unknown>([
          ["axis", "occurred"],
          [
            "bounds",
            new Map<string, unknown>([
              ["start", new Map([["known", new Map([["Instant", 10]])]])],
              ["end", "open"],
            ]),
          ],
          ["precision", "Day"],
          ["approximate", false],
          [
            "anchor",
            new Map([
              [
                "assertion",
                new Map<string, unknown>([
                  ["ordinal", 0],
                  ["relation", "after"],
                ]),
              ],
            ]),
          ],
        ]),
      ],
    ]);
    const unknown = new Map([["unknown", new Map([["axis", "valid"]])]]);
    const cited = (ordinal: number, time: CborMap): CborMap =>
      new Map<string, unknown>([
        ["assertion_id", assertionId(ordinal)],
        [
          "citation",
          new Map([
            ["start", 0],
            ["end", 12],
          ]),
        ],
        ["time", time],
        ["recorded_at_unix_nanos", 99],
      ]);
    const frame = recallFrame();
    hitClaim(frame).set("assertion_times", [cited(1, stated), cited(2, unknown)]);
    const decoded = decodes(frame);
    const times = decoded.memories[0]!.claims[0]!.assertionTimes;
    expect(times).toHaveLength(2);
    expect(times![0]!.assertionId.ordinal).toBe(1);
    expect(times![0]!.citation).toEqual({ start: 0, end: 12 });
    expect(times![0]!.recordedAtUnixNanos).toBe(99n);
    expect(times![0]!.time).toEqual({
      kind: "stated",
      axis: "occurred",
      bounds: {
        start: { kind: "known", point: { kind: "instant", nanos: 10n } },
        end: { kind: "open" },
      },
      precision: "Day",
      approximate: false,
      anchor: { kind: "assertion", ordinal: 0, relation: "after" },
    });
    expect(times![1]!.time).toEqual({ kind: "unknown", axis: "valid" });
    const back = fromCbor(encodeRecallResponse(decoded), true) as CborMap;
    expect(toCbor(get(hitClaim(back), "assertion_times"))).toEqual(
      toCbor(get(hitClaim(frame), "assertion_times")),
    );
  });

  it("a hit claim without assertion times omits the key", () => {
    const frame = recallFrame();
    expect(hitClaim(frame).has("assertion_times")).toBe(false);
    const decoded = decodes(frame);
    expect(decoded.memories[0]!.claims[0]!).not.toHaveProperty("assertionTimes");
    const back = fromCbor(encodeRecallResponse(decoded), true) as CborMap;
    expect(hitClaim(back).has("assertion_times")).toBe(false);
  });

  it.each([
    ["absolute", "absolute"],
    ["source_created unknown", new Map([["source_created", null]])],
    ["source_created known", new Map([["source_created", new Map([["Instant", -5]])]])],
    ["source_recorded known", new Map([["source_recorded", new Map([["Instant", 3]])]])],
  ])("a projected time anchored %s round trips", (_name, anchor) => {
    const frame = recallFrame();
    hitClaim(frame).set("assertion_times", [
      new Map<string, unknown>([
        [
          "assertion_id",
          new Map<string, unknown>([
            ["memory_id", 1 << 16],
            ["generation", 2],
            ["ordinal", 0],
          ]),
        ],
        [
          "citation",
          new Map([
            ["start", 0],
            ["end", 4],
          ]),
        ],
        [
          "time",
          new Map([
            [
              "stated",
              new Map<string, unknown>([
                ["axis", "recorded"],
                [
                  "bounds",
                  new Map<string, unknown>([
                    ["start", "unknown"],
                    ["end", new Map([["uncertain", new Map([["Instant", 20]])]])],
                  ]),
                ],
                ["precision", "Hour"],
                ["approximate", true],
                ["anchor", anchor],
              ]),
            ],
          ]),
        ],
        ["recorded_at_unix_nanos", 1],
      ]),
    ]);
    const decoded = decodes(frame);
    const back = fromCbor(encodeRecallResponse(decoded), true) as CborMap;
    expect(toCbor(get(hitClaim(back), "assertion_times"))).toEqual(
      toCbor(get(hitClaim(frame), "assertion_times")),
    );
  });

  it("assertion times over the listed-source cap or with an unknown axis are refused", () => {
    const row = (axis: string): CborMap =>
      new Map<string, unknown>([
        [
          "assertion_id",
          new Map<string, unknown>([
            ["memory_id", 1 << 16],
            ["generation", 2],
            ["ordinal", 0],
          ]),
        ],
        [
          "citation",
          new Map([
            ["start", 0],
            ["end", 4],
          ]),
        ],
        ["time", new Map([["unknown", new Map([["axis", axis]])]])],
        ["recorded_at_unix_nanos", 1],
      ]);
    const crowded = recallFrame();
    hitClaim(crowded).set(
      "assertion_times",
      Array.from({ length: MAX_LISTED_CLAIM_SOURCES + 1 }, () => row("valid")),
    );
    expect(decodeError(crowded)).toContain("at most");
    const unknownAxis = recallFrame();
    hitClaim(unknownAxis).set("assertion_times", [row("imagined")]);
    expect(decodeError(unknownAxis)).toContain("unknown text enum variant");
  });
});
