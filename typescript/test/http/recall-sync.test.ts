import { describe, expect, it } from "vitest";

import {
  BrainHttpClient,
  type RecallDegraded,
  type VectorPath,
  type VectorRegime,
} from "../../src/http/index.js";

const U32_MAX = 0xffff_ffff;
const U64_MAX = "18446744073709551615";
const U64_OVER = "18446744073709551616";

function plan(overrides: Record<string, unknown> = {}) {
  return {
    path: "exact_bounded",
    regime: "unfiltered",
    ef: null,
    rows: 300,
    estimate_micros: 9000,
    share_micros: null,
    index_wanted: true,
    ...overrides,
  };
}

function spaceRead(overrides: Record<string, unknown> = {}) {
  return {
    space_id: "notes",
    tip: null,
    coverage: "covered",
    strategy: "rescore",
    frames_opened: 2,
    rows_visited: 300,
    rows_scored: 300,
    rows_dropped_dead: 0,
    hits: 5,
    latency_micros: 4100,
    planned: plan(),
    ...overrides,
  };
}

/** A recall body; `raw` replaces JSON text so a u64 past 2^53 reaches the parser. */
function recall(body: Record<string, unknown>, raw: Record<string, string> = {}) {
  let text = JSON.stringify({
    shape: "passages",
    memories: [],
    sets: [],
    paths: [],
    checked_answer: null,
    settled_through_lsn: "0",
    accepted_write_lsn: "0",
    ...body,
  });
  for (const [token, literal] of Object.entries(raw)) text = text.replaceAll(`"${token}"`, literal);
  const client = new BrainHttpClient({
    baseUrl: "https://brain.example.test",
    apiKey: "brain_test-key",
    fetch: async () => new Response(text, { headers: { "content-type": "application/json" } }),
  });
  return client.recall({ query: "Ada" });
}

function traced(reads: unknown[], raw: Record<string, string> = {}) {
  return recall({ trace: { space_reads: reads } }, raw);
}

const refused = /invalid recall field: trace\.space_reads/;

describe("recall degraded markers", () => {
  it.each<RecallDegraded>([
    "semantic_unavailable",
    "graph_walk",
    "semantic_partial",
    "semantic_approximate",
    "slots_partial",
  ])("decodes %s under its own name", async (name) => {
    expect((await recall({ degraded: name })).degraded).toBe(name);
  });

  it("decodes a marker this build lacks as unknown", async () => {
    expect((await recall({ degraded: "lexical_partial" })).degraded).toBe("unknown");
  });

  it("carries no marker for a recall run whole", async () => {
    expect((await recall({})).degraded).toBeUndefined();
  });
});

describe("recall trace planned space reads", () => {
  it.each<[VectorPath, number | null]>([
    ["exact", null],
    ["ann", 64],
    ["exact_bounded", null],
    ["ivf", null],
  ])("carries a %s plan and rows_visited", async (path, ef) => {
    const out = await traced([spaceRead({ planned: plan({ path, ef }) })]);
    const read = out.trace?.spaceReads[0];
    expect(read?.rowsVisited).toBe(300);
    expect(read?.planned).toEqual({
      path,
      regime: "unfiltered",
      ef,
      rows: 300,
      estimateMicros: 9000,
      shareMicros: null,
      indexWanted: true,
    });
  });

  it("keeps the edge's field order", async () => {
    const read = (await traced([spaceRead()])).trace?.spaceReads[0];
    expect(Object.keys(read ?? {})).toEqual([
      "spaceId",
      "tip",
      "coverage",
      "strategy",
      "framesOpened",
      "rowsVisited",
      "rowsScored",
      "rowsDroppedDead",
      "hits",
      "latencyMicros",
      "planned",
    ]);
    expect(Object.keys(read?.planned ?? {})).toEqual([
      "path",
      "regime",
      "ef",
      "rows",
      "estimateMicros",
      "shareMicros",
      "indexWanted",
    ]);
  });

  it("reads a null or absent rows_visited and planned as null", async () => {
    const { rows_visited: _rows, planned: _plan, ...bare } = spaceRead();
    const out = await traced([spaceRead({ rows_visited: null, planned: null }), bare]);
    for (const read of out.trace?.spaceReads ?? []) {
      expect([read.rowsVisited, read.planned]).toEqual([null, null]);
    }
    expect(out.trace?.spaceReads).toHaveLength(2);
  });

  it("takes every counter at its full width", async () => {
    const out = await traced(
      [
        spaceRead({
          rows_visited: "@max",
          planned: plan({
            path: "ann",
            ef: U32_MAX,
            rows: "@max",
            estimate_micros: "@max",
            share_micros: "@max",
          }),
        }),
      ],
      { "@max": U64_MAX },
    );
    const read = out.trace?.spaceReads[0];
    expect(read?.rowsVisited).toBe(BigInt(U64_MAX));
    expect(read?.planned?.ef).toBe(U32_MAX);
    expect(read?.planned?.rows).toBe(BigInt(U64_MAX));
    expect(read?.planned?.estimateMicros).toBe(BigInt(U64_MAX));
    expect(read?.planned?.shareMicros).toBe(BigInt(U64_MAX));
  });

  it.each(["unknown", "hnsw", "Exact", 0, null])(
    "refuses the path %s, which the edge never sends",
    async (path) => {
      await expect(traced([spaceRead({ planned: plan({ path }) })])).rejects.toThrow(
        /trace\.space_reads\.planned\.path$/,
      );
    },
  );

  it.each<VectorRegime>(["unfiltered", "scan_filtered", "over_matches", "match_aware", "deepened"])(
    "carries a plan in regime %s",
    async (regime) => {
      const out = await traced([spaceRead({ planned: plan({ regime }) })]);
      expect(out.trace?.spaceReads[0]?.planned?.regime).toBe(regime);
    },
  );

  it.each(["unknown", "filtered", "OverMatches", "over-matches", 0, null])(
    "refuses the regime %s, which the edge never sends",
    async (regime) => {
      await expect(traced([spaceRead({ planned: plan({ regime }) })])).rejects.toThrow(
        /trace\.space_reads\.planned\.regime$/,
      );
    },
  );

  it.each(["path", "regime", "index_wanted"])("refuses a plan without %s", async (missing) => {
    const body: Record<string, unknown> = plan();
    delete body[missing];
    await expect(traced([spaceRead({ planned: body })])).rejects.toThrow(
      new RegExp(`trace\\.space_reads\\.planned\\.${missing}$`),
    );
  });

  it.each([[[]], ["exact"], [1], [true]])("refuses %j as a plan", async (planned) => {
    await expect(traced([spaceRead({ planned })])).rejects.toThrow(/trace\.space_reads\.planned$/);
  });

  it.each([1, 0, "true", null])("refuses %j as index_wanted", async (indexWanted) => {
    await expect(
      traced([spaceRead({ planned: plan({ index_wanted: indexWanted }) })]),
    ).rejects.toThrow(/planned\.index_wanted$/);
  });

  it.each([U32_MAX + 1, -1, 1.5, true, "64"])("refuses %j as ef", async (ef) => {
    await expect(traced([spaceRead({ planned: plan({ path: "ann", ef }) })])).rejects.toThrow(
      /planned\.ef$/,
    );
  });

  describe.each([
    ["rows", "rows"],
    ["estimate_micros", "estimate_micros"],
    ["share_micros", "share_micros"],
  ])("plan %s", (field, name) => {
    it.each([-1, 2.5, true, "300"])("refuses %j", async (value) => {
      await expect(traced([spaceRead({ planned: plan({ [field]: value }) })])).rejects.toThrow(
        new RegExp(`planned\\.${name}$`),
      );
    });

    it("refuses a value past u64", async () => {
      await expect(
        traced([spaceRead({ planned: plan({ [field]: "@over" }) })], { "@over": U64_OVER }),
      ).rejects.toThrow(new RegExp(`planned\\.${name}$`));
    });
  });

  it.each([-1, 300.5, false, "300"])("refuses %j as rows_visited", async (value) => {
    await expect(traced([spaceRead({ rows_visited: value })])).rejects.toThrow(
      /trace\.space_reads\.rows_visited$/,
    );
  });

  it("refuses a rows_visited past u64", async () => {
    await expect(
      traced([spaceRead({ rows_visited: "@over" })], { "@over": U64_OVER }),
    ).rejects.toThrow(/trace\.space_reads\.rows_visited$/);
  });

  it.each(["rows", "estimate_micros", "share_micros"])(
    "reads a missing plan %s as null",
    async (missing) => {
      const body: Record<string, unknown> = plan();
      delete body[missing];
      const planned = (await traced([spaceRead({ planned: body })])).trace?.spaceReads[0]?.planned;
      const key = missing.replace(/_(\w)/g, (_, c: string) => c.toUpperCase());
      expect(planned).toBeTruthy();
      expect((planned as unknown as Record<string, unknown>)[key]).toBeNull();
    },
  );

  it.each(["exact", "exact_bounded"])("reads a missing ef on a %s plan as null", async (path) => {
    const body: Record<string, unknown> = plan({ path });
    delete body.ef;
    const planned = (await traced([spaceRead({ planned: body })])).trace?.spaceReads[0]?.planned;
    expect(planned?.ef).toBeNull();
  });

  it.each([
    ["exact", 0],
    ["exact", 64],
    ["exact_bounded", 0],
    ["exact_bounded", 64],
  ])("refuses a %s plan with ef %j", async (path, ef) => {
    await expect(traced([spaceRead({ planned: plan({ path, ef }) })])).rejects.toThrow(
      /planned\.ef$/,
    );
  });

  it.each([null, 0, "absent"])("refuses an ann plan with ef %j", async (ef) => {
    const body: Record<string, unknown> = plan({ path: "ann", ef });
    if (ef === "absent") delete body.ef;
    await expect(traced([spaceRead({ planned: body })])).rejects.toThrow(/planned\.ef$/);
  });

  it("refuses a space read that is not an object", async () => {
    await expect(traced([[]])).rejects.toThrow(refused);
  });
});

function diskIvfWork(overrides: Record<string, unknown> = {}) {
  return {
    planned_lists: 4,
    lists_read: 3,
    chunks_opened: 6,
    chunks_erased: 1,
    codes_scored: 42,
    rows_opened: 10,
    rows_reranked: 12,
    bytes_read: "@wide",
    cache_hits: 0,
    cache_temperature: "cold",
    io_wait_us: "@max",
    hop_us: 7,
    complete: true,
    ...overrides,
  };
}

const wideCounters = { "@wide": "9007199254740993", "@max": U64_MAX };

function diskIvfRead(work: unknown) {
  return spaceRead({ strategy: "disk_ivf", planned: plan({ path: "ivf" }), disk_ivf: work });
}

describe("recall trace disk IVF work", () => {
  it("preserves measured work and the plan for every cache temperature", async () => {
    for (const [cacheTemperature, complete] of [
      ["unobserved", false],
      ["cold", true],
      ["mixed", false],
      ["warm", true],
    ] as const) {
      const result = await traced(
        [diskIvfRead(diskIvfWork({ cache_temperature: cacheTemperature, complete }))],
        wideCounters,
      );
      const read = result.trace?.spaceReads[0];
      expect(read?.strategy).toBe("disk_ivf");
      expect(read?.planned).toMatchObject({ path: "ivf", ef: null });
      expect(read?.diskIvf).toEqual({
        plannedLists: 4,
        listsRead: 3,
        chunksOpened: 6,
        chunksErased: 1,
        codesScored: 42,
        rowsOpened: 10,
        rowsReranked: 12,
        bytesRead: 9_007_199_254_740_993n,
        cacheHits: 0,
        cacheTemperature,
        ioWaitUs: BigInt(U64_MAX),
        hopUs: 7,
        complete,
      });
    }
  });

  it("requires work exactly on disk execution regardless of the plan", async () => {
    await expect(traced([diskIvfRead(undefined)])).rejects.toThrow(/\.disk_ivf$/);
    for (const [strategy, path, ef] of [
      ["rescore", "exact", null],
      ["resident_hnsw", "ann", 64],
      ["rescore", "ivf", null],
    ] as const) {
      const read = spaceRead({ strategy, planned: plan({ path, ef }) });
      expect((await traced([read])).trace?.spaceReads[0]).not.toHaveProperty("diskIvf");
      for (const work of [null, diskIvfWork()]) {
        await expect(traced([{ ...read, disk_ivf: work }], wideCounters)).rejects.toThrow(
          /\.disk_ivf$/,
        );
      }
    }

    await expect(
      traced(
        [{ ...diskIvfRead(diskIvfWork()), planned: plan({ path: "ivf", ef: 64 }) }],
        wideCounters,
      ),
    ).rejects.toThrow(/planned\.ef$/);
  });

  it("refuses malformed counters and probe metadata", async () => {
    for (const malformed of [null, [], "cold"]) {
      await expect(traced([diskIvfRead(malformed)])).rejects.toThrow(/\.disk_ivf$/);
    }

    const work: Record<string, unknown> = diskIvfWork();
    for (const field of Object.keys(work)) {
      const invalidMetadata: Record<string, unknown[]> = {
        cache_temperature: ["unknown", 0, null],
        complete: ["true", 1, null],
      };
      const invalid = invalidMetadata[field] ?? [-1, 0.5, true, "1", null, "@over"];
      for (const value of [undefined, ...invalid]) {
        await expect(
          traced([diskIvfRead({ ...work, [field]: value })], {
            ...wideCounters,
            "@over": U64_OVER,
          }),
        ).rejects.toThrow(new RegExp(String.raw`\.disk_ivf\.${field}$`));
      }
    }
  });
});
