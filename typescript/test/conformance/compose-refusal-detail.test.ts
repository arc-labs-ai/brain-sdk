/**
 * A compose receipt names what an `invalid_reference` refusal refused (a
 * referring role or a fact link) and the referring roles decoded facts kept
 * open. Every field is required, nullable ones as an explicit null; a detail
 * on any other reason, a key without words or malformed words are refused,
 * never repaired.
 */

import { describe, expect, it } from "vitest";

import { designationFailures, isRefusedWords } from "../../src/assertion-receipt.js";
import { fromCbor, toCbor } from "../../src/wire/cbor.js";
import { decodeMemoryInspectResponse, encodeMemoryInspectResponse } from "../../src/wire/types.js";
import { readBin } from "../common/_corpus.js";

type CborMap = Map<string, unknown>;

const entries = (value: Record<string, unknown>): CborMap => new Map(Object.entries(value));

function roleDetail(overrides: Record<string, unknown> = {}): CborMap {
  return entries({
    kind: "role",
    relation: "object",
    slot: "subject",
    label: "named",
    words: "Ilse Varga",
    cause: "uncited",
    ...overrides,
  });
}

function openedRow(overrides: Record<string, unknown> = {}): CborMap {
  return entries({
    ordinal: 0,
    path: "facts[0].roles[0]",
    slot: "subject",
    label: "described",
    key: "description",
    words: "standby generator",
    cause: "no_identity",
    ...overrides,
  });
}

function rejected(reason: string, path: string, detail: unknown): CborMap {
  return entries({
    ordinal: 2,
    outcome: entries({ rejected: entries({ reason, path, detail }) }),
  });
}

function rows(list: unknown[], total = list.length): CborMap {
  return entries({ rows: list, total, returned: list.length });
}

/** `resp_memory_inspect` with its compose stage replaced by one completed
 * stage holding `outcomes` and, unless `null`, `opened`. */
function inspectWith(outcomes: CborMap[], opened: CborMap | null = rows([])): Uint8Array {
  const raw = fromCbor(readBin("resp_memory_inspect"), true) as CborMap;
  const receipt = (raw.get("assertion_inspect") as CborMap).get("receipt") as CborMap;
  const page = (list: unknown[]) => entries({ rows: list, total: list.length });
  const completed = new Map<string, unknown>([
    ["used", page([])],
    ["unused", page([])],
    ["outcomes", page(outcomes)],
  ]);
  if (opened !== null) completed.set("opened", opened);
  receipt.set("compose", entries({ completed }));
  return toCbor(raw);
}

/** Decode a receipt whose one outcome refuses `facts[0].roles[0]` for `reason`. */
function decodeRefusal(reason: string, detail: unknown) {
  return decodeMemoryInspectResponse(inspectWith([rejected(reason, "facts[0].roles[0]", detail)]));
}

function decodeOpened(opened: CborMap | null) {
  return decodeMemoryInspectResponse(inspectWith([], opened));
}

function composeOf(bytes: Uint8Array) {
  const compose = decodeMemoryInspectResponse(bytes).assertionInspect?.receipt?.compose;
  if (compose?.kind !== "completed") throw new Error("expected a completed composition");
  return compose;
}

describe("compose refusal detail", () => {
  it("a designation refusal names its relation, slot, label, words and cause and re-encodes byte for byte", () => {
    // Probate filing: a named role whose words are cited nowhere.
    const bytes = inspectWith([rejected("invalid_reference", "facts[3].roles[0]", roleDetail())]);
    expect(composeOf(bytes).outcomes.rows[0]?.outcome).toEqual({
      kind: "rejected",
      reason: "invalid_reference",
      path: "facts[3].roles[0]",
      detail: {
        kind: "role",
        relation: "object",
        slot: "subject",
        label: "named",
        words: "Ilse Varga",
        cause: "uncited",
      },
    });
    expect(encodeMemoryInspectResponse(decodeMemoryInspectResponse(bytes))).toEqual(bytes);
  });

  it("uncited is the only designation cause", () => {
    expect(designationFailures).toEqual(["uncited"]);
  });

  it.each(designationFailures)("a designation refusal reads the cause %s", (cause) => {
    // Ops log "pump P-7 lost pressure".
    const detail = roleDetail({ relation: "lose", label: "described", words: "pump P-7", cause });
    const bytes = inspectWith([rejected("invalid_reference", "facts[1].roles[2]", detail)]);
    const outcome = composeOf(bytes).outcomes.rows[0]?.outcome;
    expect(outcome?.kind === "rejected" && outcome.detail).toMatchObject({ cause });
  });

  it("a wordless qualifier refusal keeps its absent relation and words as null", () => {
    const detail = roleDetail({
      relation: null,
      slot: "qualifiers",
      label: "described",
      words: null,
      cause: "uncited",
    });
    const bytes = inspectWith([rejected("invalid_reference", "facts[2].roles[4]", detail)]);
    const outcome = composeOf(bytes).outcomes.rows[0]?.outcome;
    expect(outcome?.kind === "rejected" && outcome.detail).toEqual({
      kind: "role",
      relation: null,
      slot: "qualifiers",
      label: "described",
      words: null,
      cause: "uncited",
    });
    expect(encodeMemoryInspectResponse(decodeMemoryInspectResponse(bytes))).toEqual(bytes);
  });

  it.each(["no_window_fact", "no_prior_fact"])("a link refusal reads the cause %s", (cause) => {
    const detail = entries({ kind: "link", relation: "appeal", cause });
    const bytes = inspectWith([rejected("invalid_reference", "facts[1].links", detail)]);
    const outcome = composeOf(bytes).outcomes.rows[0]?.outcome;
    expect(outcome?.kind === "rejected" && outcome.detail).toEqual({
      kind: "link",
      relation: "appeal",
      cause,
    });
    expect(encodeMemoryInspectResponse(decodeMemoryInspectResponse(bytes))).toEqual(bytes);
  });

  it("a refusal for another reason carries a null detail on the wire", () => {
    const bytes = inspectWith([rejected("quote_not_found", "facts[1].quote", null)]);
    expect(composeOf(bytes).outcomes.rows[0]?.outcome).toEqual({
      kind: "rejected",
      reason: "quote_not_found",
      path: "facts[1].quote",
      detail: null,
    });
    const reencoded = fromCbor(
      encodeMemoryInspectResponse(decodeMemoryInspectResponse(bytes)),
      true,
    ) as CborMap;
    const compose = ((reencoded.get("assertion_inspect") as CborMap).get("receipt") as CborMap).get(
      "compose",
    ) as CborMap;
    const outcomes = (compose.get("completed") as CborMap).get("outcomes") as CborMap;
    const refusal = ((outcomes.get("rows") as CborMap[])[0]!.get("outcome") as CborMap).get(
      "rejected",
    ) as CborMap;
    expect([...refusal.keys()]).toEqual(["reason", "path", "detail"]);
    expect(refusal.get("detail")).toBeNull();
  });

  it("a detail on a reason other than invalid_reference is refused", () => {
    expect(() => decodeRefusal("quote_not_found", roleDetail())).toThrow(
      "a refusal detail belongs exactly to invalid_reference",
    );
  });

  it("an invalid_reference refusal without its detail is refused", () => {
    expect(() => decodeRefusal("invalid_reference", null)).toThrow(
      "a refusal detail belongs exactly to invalid_reference",
    );
  });

  it.each([
    ["leading white space", { words: " Ilse Varga" }],
    ["blank words", { words: "   " }],
    ["empty words", { words: "" }],
    ["words longer than 255 bytes", { words: "x".repeat(256) }],
    ["a next-line padded word", { words: "Ilse\u0085" }],
    ["an empty relation", { relation: "" }],
    ["an unknown cause", { cause: "unknown" }],
    ["a placement cause", { cause: "no_referent" }],
    // A designation the composer can canonicalize is never refused.
    ["the removed cause blank", { cause: "blank" }],
    ["the removed cause named_without_name", { cause: "named_without_name" }],
    ["the removed cause described_with_name", { cause: "described_with_name" }],
    ["the removed cause undesignated", { cause: "undesignated" }],
    ["an unknown slot", { slot: "nowhere" }],
    ["an unknown label", { label: "someone" }],
    ["an unknown kind", { kind: "person" }],
    ["an extra field", { extra: 1 }],
  ])("a role detail with %s is refused", (_label, overrides) => {
    expect(() => decodeRefusal("invalid_reference", roleDetail(overrides))).toThrow(
      "invalid compose refusal detail",
    );
  });

  it.each(["relation", "words", "cause"])("a role detail missing %s is refused", (field) => {
    const detail = roleDetail();
    detail.delete(field);
    expect(() => decodeRefusal("invalid_reference", detail)).toThrow(
      "invalid compose refusal detail",
    );
  });

  it("refusal words trim Brain's white space: a byte-order mark is kept, a next line is not", () => {
    expect(isRefusedWords("\uFEFFIlse")).toBe(true);
    expect(isRefusedWords("Ilse\u0085")).toBe(false);
    expect(isRefusedWords("\u3000Ilse")).toBe(false);
    expect(isRefusedWords("la cliente épuisée")).toBe(true);
    expect(isRefusedWords("é".repeat(127))).toBe(true);
    expect(isRefusedWords("é".repeat(128))).toBe(false);
    const decoded = decodeRefusal("invalid_reference", roleDetail({ words: "\uFEFFIlse Varga" }));
    const compose = decoded.assertionInspect?.receipt?.compose;
    const outcome = compose?.kind === "completed" ? compose.outcomes.rows[0]?.outcome : undefined;
    expect(outcome?.kind === "rejected" && outcome.detail).toMatchObject({
      words: "\uFEFFIlse Varga",
    });
  });
});

describe("compose opened roles", () => {
  it("an opened role names its key kind, words and placement cause and re-encodes byte for byte", () => {
    // Ops log "the standby generator tripped", no identity declared.
    const bytes = inspectWith([], rows([openedRow()]));
    expect(composeOf(bytes).opened).toEqual({
      rows: [
        {
          ordinal: 0,
          path: "facts[0].roles[0]",
          slot: "subject",
          label: "described",
          key: "description",
          words: "standby generator",
          cause: "no_identity",
        },
      ],
      total: 1,
      returned: 1,
    });
    expect(encodeMemoryInspectResponse(decodeMemoryInspectResponse(bytes))).toEqual(bytes);
  });

  it("a role kept as its words, and one with no words, carry a null key", () => {
    // Chat "They are so cute".
    const they = openedRow({
      ordinal: 2,
      path: "facts[2].roles[0]",
      label: "pro_form",
      key: null,
      words: "They",
      cause: "no_referent",
    });
    const wordless = openedRow({
      ordinal: 1,
      path: "facts[1].roles[2]",
      slot: "participant",
      label: "pro_form",
      key: null,
      words: null,
      cause: "no_members",
    });
    const opened = composeOf(inspectWith([], rows([they, wordless], 5))).opened;
    expect(opened.rows.map((row) => [row.key, row.words])).toEqual([
      [null, "They"],
      [null, null],
    ]);
    expect([opened.total, opened.returned]).toEqual([5, 2]);
  });

  it.each(["no_agent", "no_identity", "contradicted", "no_referent", "no_members"])(
    "an opened role reads the placement cause %s",
    (cause) => {
      const row = openedRow({ slot: "recipient", words: "presiding judge", cause });
      expect(composeOf(inspectWith([], rows([row]))).opened.rows[0]?.cause).toBe(cause);
    },
  );

  it.each([
    ["a key with no words", { words: null }],
    ["untrimmed words", { words: " standby generator" }],
    ["empty words", { words: "" }],
    ["an unknown key", { key: "words" }],
    ["a designation cause", { cause: "uncited" }],
    ["a path outside the fact grammar", { path: "facts[0].nowhere" }],
    ["an unknown label", { label: "someone" }],
    ["an extra field", { extra: true }],
  ])("an opened role with %s is refused", (_label, overrides) => {
    expect(() => decodeOpened(rows([openedRow(overrides)]))).toThrow();
  });

  it.each(["key", "words", "cause", "ordinal", "path"])(
    "an opened role missing %s is refused",
    (field) => {
      const row = openedRow();
      row.delete(field);
      expect(() => decodeOpened(rows([row]))).toThrow();
    },
  );

  it("a completed composition without its opened roles is refused", () => {
    expect(() => decodeOpened(null)).toThrow("missing field: opened");
  });

  it("opened roles keep the receipt row shape and limit on an inspect receipt", () => {
    const inspectPage = entries({ rows: [openedRow()], total: 1 });
    expect(() => decodeOpened(inspectPage)).toThrow();
    const many = Array.from({ length: 65 }, (_, ordinal) => openedRow({ ordinal }));
    expect(() => decodeOpened(rows(many))).toThrow();
    const miscounted = entries({ rows: [openedRow()], total: 0, returned: 1 });
    expect(() => decodeOpened(miscounted)).toThrow();
  });

  it("a receipt with a refusal detail and opened roles round-trips", () => {
    const bytes = inspectWith(
      [
        entries({ ordinal: 1, outcome: "decoded" }),
        rejected("invalid_reference", "facts[1].roles[0]", roleDetail()),
        rejected("malformed_time", "facts[2].time.value", null),
      ],
      rows(
        [
          openedRow({ ordinal: 1 }),
          openedRow({
            ordinal: 3,
            key: "name",
            words: "Schwester Jürgensen",
            cause: "contradicted",
          }),
        ],
        4,
      ),
    );
    const decoded = decodeMemoryInspectResponse(bytes);
    expect(encodeMemoryInspectResponse(decoded)).toEqual(bytes);
    expect(decodeMemoryInspectResponse(encodeMemoryInspectResponse(decoded))).toEqual(decoded);
  });
});
