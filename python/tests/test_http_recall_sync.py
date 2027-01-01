"""HTTP recall decodes degraded markers, vector plans and executed disk probes."""

from typing import Any, get_args

import pytest
from http_responses import recall_response

from brain_db_sdk.http import (
    RecallDegraded,
    RecallTraceDiskIvf,
    RecallTraceVectorPlan,
    VectorPath,
    VectorRegime,
)
from brain_db_sdk.http.names import DropReason
from brain_db_sdk.http.types import (
    RecallResult,
    RecallTrace,
    RecallTraceGap,
    RecallTraceSpaceRead,
)

U64_MAX = (1 << 64) - 1
U32_MAX = (1 << 32) - 1


def plan(**overrides: Any) -> dict[str, Any]:
    return {
        "path": "exact_bounded",
        "regime": "unfiltered",
        "ef": None,
        "rows": 300,
        "estimate_micros": 9000,
        "share_micros": None,
        "index_wanted": True,
        **overrides,
    }


def space_read(**overrides: Any) -> dict[str, Any]:
    return {
        "space_id": "notes",
        "tip": None,
        "coverage": "covered",
        "strategy": "rescore",
        "frames_opened": 2,
        "rows_visited": 300,
        "rows_scored": 300,
        "rows_dropped_dead": 0,
        "hits": 5,
        "latency_micros": 4100,
        "planned": plan(),
        **overrides,
    }


def trace(*reads: dict[str, Any]) -> dict[str, Any]:
    return {
        "retrievers": [],
        "space_reads": list(reads),
        "filter_chain": {
            "before": 0,
            "after_salience": 0,
            "after_type": 0,
            "after_temporal": 0,
            "after_confidence": 0,
            "after_tombstone": 0,
            "after_supersession": 0,
            "after_as_of": 0,
            "after_summary": 0,
            "after_limit": 0,
            "dropped_by_salience": [],
            "dropped_by_type": [],
            "dropped_by_summary": [],
        },
        "rerank": None,
        "total_latency_ms": 1.5,
        "fusion": None,
        "occurrence": {
            "seeds": 0,
            "admissions": 0,
            "reached": 0,
            "visited": 0,
            "cap": "peers",
            "hop": {"reads": 0, "hubs_skipped": 0, "steps_rejected_by_witness": 0, "paths": []},
        },
        "diagnostics": {
            "lexical_terms": [],
            "scorer_promotions": [],
            "scores": [],
            "graph_seed_ids": [],
            "graph_peer_ids": [],
            "graph_truncations": 0,
            "omitted_evidence": [],
        },
        "assembly": {
            "graph_only": [],
            "statement_sourced": [],
            "projector_dropped": [],
            "order_into_resolution": [],
        },
        "resolution": {"outcome": "not_declared", "gaps": []},
        "embed": {
            "cue_latency_ms": 0,
            "query_latency_ms": 0,
            "query_reused_cue": False,
            "query_hedge_fired": False,
            "query_hedge_won": False,
            "semantic_unavailable": False,
        },
    }


# ── degraded ────────────────────────────────────────────────────────────────


def test_degraded_declares_every_marker_the_edge_sends() -> None:
    assert set(get_args(RecallDegraded)) == {
        "semantic_unavailable",
        "graph_walk",
        "semantic_partial",
        "semantic_approximate",
        "slots_partial",
        "unknown",
    }


@pytest.mark.parametrize(
    "name",
    [
        "semantic_unavailable",
        "graph_walk",
        "semantic_partial",
        "semantic_approximate",
        "slots_partial",
    ],
)
def test_each_degraded_marker_decodes_under_its_own_name(name: str) -> None:
    assert RecallResult.from_dict(recall_response(degraded=name)).degraded == name


def test_a_degraded_marker_this_build_lacks_is_unknown() -> None:
    assert RecallResult.from_dict(recall_response(degraded="lexical_partial")).degraded == "unknown"


def test_a_recall_run_whole_has_no_degraded_marker() -> None:
    assert RecallResult.from_dict(recall_response(degraded=None)).degraded is None
    assert RecallResult.from_dict(recall_response()).degraded is None


# ── planned space read ──────────────────────────────────────────────────────


def test_vector_path_declares_exactly_the_edge_paths() -> None:
    assert get_args(VectorPath) == ("exact", "ann", "exact_bounded", "ivf")


@pytest.mark.parametrize(("path", "ef"), [("exact", None), ("ann", 64), ("exact_bounded", None)])
def test_a_planned_read_carries_its_path_and_rows_visited(path: str, ef: int | None) -> None:
    read = RecallTraceSpaceRead.from_dict(space_read(planned=plan(path=path, ef=ef)))
    assert read.rows_visited == 300
    assert read.planned == RecallTraceVectorPlan(
        path=path,  # type: ignore[arg-type]
        regime="unfiltered",
        ef=ef,
        rows=300,
        estimate_micros=9000,
        share_micros=None,
        index_wanted=True,
    )


def test_vector_regime_declares_exactly_the_edge_regimes() -> None:
    assert get_args(VectorRegime) == (
        "unfiltered",
        "scan_filtered",
        "over_matches",
        "match_aware",
        "deepened",
    )


@pytest.mark.parametrize("regime", get_args(VectorRegime))
def test_a_planned_read_carries_its_regime(regime: str) -> None:
    read = RecallTraceSpaceRead.from_dict(space_read(planned=plan(regime=regime)))
    assert read.planned is not None
    assert read.planned.regime == regime


@pytest.mark.parametrize("regime", ["unknown", "filtered", "OverMatches", "over-matches", 0, None])
def test_a_regime_the_edge_never_sends_is_refused(regime: object) -> None:
    with pytest.raises(ValueError, match="invalid response name"):
        RecallTraceSpaceRead.from_dict(space_read(planned=plan(regime=regime)))


def test_a_planned_read_reaches_the_recall_trace() -> None:
    body = recall_response(trace=trace(space_read(), space_read(planned=None, rows_visited=None)))
    result = RecallResult.from_dict(body)
    assert result.trace is not None
    first, second = result.trace.space_reads
    assert first.planned is not None
    assert first.planned.path == "exact_bounded"
    assert first.planned.index_wanted is True
    assert (second.rows_visited, second.planned) == (None, None)


def test_recall_trace_decodes_relevance_and_multihop_evidence_with_decimal_ids() -> None:
    memory = str((1 << 128) - 1)
    anchor = "7"
    entity = "06060606-0606-0606-0606-060606060606"

    def section(row: dict[str, Any]) -> dict[str, Any]:
        return {"observed": 2, "rows": [row], "truncated": True}

    traced = trace()
    traced["diagnostics"]["relevance"] = {
        "verdict": "no_match",
        "memory_scale": {"answering": 7, "other": 13, "floor": 0.75},
        "question_scale": {"answering": 5, "other": 11, "floor": None},
        "statement_scale": None,
        "hits": [
            {
                "memory_id": memory,
                "cosine": 0.5,
                "memory": 0.125,
                "question_cosine": 0.25,
                "question": 0.125,
                "statement_cosine": -0.25,
                "statement": 0.0,
                "terms": 0.0,
                "structured": False,
                "confidence": 0.125,
            },
            {
                "memory_id": anchor,
                "cosine": None,
                "memory": None,
                "question_cosine": None,
                "question": None,
                "statement_cosine": None,
                "statement": None,
                "terms": None,
                "structured": False,
                "confidence": 0.25,
            },
        ],
    }
    traced["diagnostics"]["multihop"] = {
        "identity": {
            "build_id": "revision",
            "query_id": "00000000000000000000000000000001",
            "namespace_id": "02020202-0202-0202-0202-020202020202",
            "space_id": "03030303-0303-0303-0303-030303030303",
            "generation_id": "04040404-0404-0404-0404-040404040404",
            "records_frontier": 12,
            "overlay": {"transaction_id": "05050505-0505-0505-0505-050505050505", "frontier": 14},
        },
        "slots": section(
            {
                "kind": "subject",
                "operand": 0,
                "direction": 1,
                "resolution": {"status": "resolved", "value": entity},
            }
        ),
        "clauses": section(
            {
                "lane": "hype",
                "field": "question",
                "occurrence": "optional",
                "kind": {"kind": "term"},
                "label": "warfarin",
            }
        ),
        "lanes": section({"lane": "hype", "work": "candidates", "ceiling": 48, "consumed": 12}),
        "ranks": section({"memory_id": memory, "weighted_rank": 1}),
        "dispositions": section(
            {
                "lane": "hype",
                "admission": {"status": "admitted"},
                "count": 1,
                "source_memory_id": memory,
                "evidence": {"memory": anchor},
            }
        ),
        "coverage": section(
            {
                "memory_id": memory,
                "window_anchor_id": anchor,
                "decision": "adds_evidence",
                "new_evidence": section({"memory": memory}),
            }
        ),
        "hydration": section(
            {
                "window_anchor_id": anchor,
                "outcome": "returned",
                "tokens_used": 15,
                "witnesses": section({"memory_id": memory, "span": {"start": 1, "end": 7}}),
            }
        ),
    }
    result = RecallResult.from_dict(recall_response(trace=traced))
    assert result.trace is not None
    diagnostics = result.trace.diagnostics
    relevance = diagnostics.relevance
    assert relevance is not None and relevance.verdict == "no_match"
    assert relevance.memory_scale is not None
    assert (relevance.memory_scale.answering, relevance.memory_scale.other) == (7, 13)
    assert relevance.memory_scale.floor == 0.75
    assert relevance.question_scale is not None and relevance.question_scale.floor is None
    assert relevance.statement_scale is None
    assert [hit.memory_id for hit in relevance.hits] == [memory, anchor]
    assert relevance.hits[0].statement_cosine == -0.25
    assert relevance.hits[1].confidence == 0.25

    multihop = diagnostics.multihop
    assert multihop is not None
    assert multihop.identity.overlay is not None and multihop.identity.overlay.frontier == 14
    assert multihop.slots is not None
    resolution = multihop.slots.rows[0]["resolution"]
    assert resolution.status == "resolved" and resolution.value == entity
    assert multihop.clauses is not None and multihop.clauses.rows[0].label == "warfarin"
    assert multihop.lanes is not None and multihop.lanes.rows[0].ceiling == 48
    assert multihop.ranks is not None
    assert multihop.ranks.observed == 2 and multihop.ranks.truncated
    assert (multihop.ranks.rows[0].memory_id, multihop.ranks.rows[0].weighted_rank) == (memory, 1)
    assert multihop.dispositions is not None
    disposition = multihop.dispositions.rows[0]
    assert disposition.source_memory_id == memory and disposition.evidence == {"memory": anchor}
    assert multihop.coverage is not None
    coverage = multihop.coverage.rows[0]
    assert coverage.window_anchor_id == anchor and coverage.new_evidence is not None
    assert coverage.new_evidence.rows == [{"memory": memory}]
    assert multihop.hydration is not None and multihop.hydration.rows[0].witnesses is not None
    witness = multihop.hydration.rows[0].witnesses.rows[0]
    assert (witness.memory_id, witness.span.start, witness.span.end) == (memory, 1, 7)


def test_recall_trace_leaves_unreported_relevance_and_multihop_empty() -> None:
    result = RecallResult.from_dict(recall_response(trace=trace()))
    assert result.trace is not None
    assert result.trace.diagnostics.relevance is None
    assert result.trace.diagnostics.multihop is None


def test_space_read_fields_follow_the_edge_order() -> None:
    names = list(RecallTraceSpaceRead.__dataclass_fields__)
    assert names == [
        "space_id",
        "tip",
        "coverage",
        "strategy",
        "frames_opened",
        "rows_visited",
        "rows_scored",
        "rows_dropped_dead",
        "hits",
        "latency_micros",
        "planned",
        "disk_ivf",
    ]
    assert list(RecallTraceVectorPlan.__dataclass_fields__) == [
        "path",
        "regime",
        "ef",
        "rows",
        "estimate_micros",
        "share_micros",
        "index_wanted",
    ]


def test_null_and_absent_plan_counters_decode_to_none() -> None:
    read = RecallTraceSpaceRead.from_dict(
        space_read(planned=plan(rows=None, estimate_micros=None, share_micros=None))
    )
    assert read.planned is not None
    assert (read.planned.rows, read.planned.estimate_micros, read.planned.share_micros) == (
        None,
        None,
        None,
    )
    bare = space_read()
    del bare["rows_visited"], bare["planned"]
    read = RecallTraceSpaceRead.from_dict(bare)
    assert (read.rows_visited, read.planned) == (None, None)


def test_plan_counters_take_their_full_width() -> None:
    read = RecallTraceSpaceRead.from_dict(
        space_read(
            rows_visited=U64_MAX,
            planned=plan(
                path="ann",
                ef=U32_MAX,
                rows=U64_MAX,
                estimate_micros=U64_MAX,
                share_micros=U64_MAX,
            ),
        )
    )
    assert read.rows_visited == U64_MAX
    assert read.planned is not None
    assert (read.planned.ef, read.planned.rows, read.planned.share_micros) == (
        U32_MAX,
        U64_MAX,
        U64_MAX,
    )


@pytest.mark.parametrize("path", ["unknown", "hnsw", "Exact", 0, None])
def test_a_path_the_edge_never_sends_is_refused(path: object) -> None:
    with pytest.raises(ValueError, match="invalid response name"):
        RecallTraceSpaceRead.from_dict(space_read(planned=plan(path=path)))


@pytest.mark.parametrize("missing", ["path", "regime", "index_wanted"])
def test_a_plan_without_its_required_fields_is_refused(missing: str) -> None:
    body = plan()
    del body[missing]
    with pytest.raises(KeyError):
        RecallTraceSpaceRead.from_dict(space_read(planned=body))


@pytest.mark.parametrize("planned", [[], "exact", 1, True])
def test_a_plan_that_is_not_an_object_is_refused(planned: object) -> None:
    with pytest.raises(ValueError, match="space read planned must be an object"):
        RecallTraceSpaceRead.from_dict(space_read(planned=planned))


@pytest.mark.parametrize("index_wanted", [1, 0, "true", None])
def test_index_wanted_must_be_a_boolean(index_wanted: object) -> None:
    with pytest.raises(ValueError, match="planned index_wanted must be a boolean"):
        RecallTraceSpaceRead.from_dict(space_read(planned=plan(index_wanted=index_wanted)))


@pytest.mark.parametrize("ef", [U32_MAX + 1, -1, 1.0, True, "64"])
def test_ef_must_be_an_unsigned_32_bit_integer(ef: object) -> None:
    with pytest.raises(ValueError, match="planned ef must be an unsigned 32-bit integer"):
        RecallTraceSpaceRead.from_dict(space_read(planned=plan(path="ann", ef=ef)))


@pytest.mark.parametrize("field", ["rows", "estimate_micros", "share_micros"])
@pytest.mark.parametrize("value", [U64_MAX + 1, -1, 2.0, True, "300"])
def test_plan_counters_must_be_unsigned_64_bit_integers(field: str, value: object) -> None:
    with pytest.raises(ValueError, match=f"planned {field} must be an unsigned 64-bit integer"):
        RecallTraceSpaceRead.from_dict(space_read(planned=plan(**{field: value})))


@pytest.mark.parametrize("value", [U64_MAX + 1, -1, 300.0, False, "300"])
def test_rows_visited_must_be_an_unsigned_64_bit_integer(value: object) -> None:
    with pytest.raises(
        ValueError, match="space read rows_visited must be an unsigned 64-bit integer"
    ):
        RecallTrace.from_dict(trace(space_read(rows_visited=value)))


# ── plan presence: brain-edge writes every plan key, `null` when unknown ─────


@pytest.mark.parametrize("missing", ["rows", "estimate_micros", "share_micros"])
def test_a_missing_plan_counter_reads_as_none(missing: str) -> None:
    body = plan()
    del body[missing]
    read = RecallTraceSpaceRead.from_dict(space_read(planned=body))
    assert read.planned is not None
    assert getattr(read.planned, missing) is None


@pytest.mark.parametrize("path", ["exact", "exact_bounded"])
def test_a_missing_ef_on_an_exact_plan_reads_as_none(path: str) -> None:
    body = plan(path=path)
    del body["ef"]
    read = RecallTraceSpaceRead.from_dict(space_read(planned=body))
    assert read.planned is not None
    assert read.planned.ef is None


@pytest.mark.parametrize("path", ["exact", "exact_bounded"])
@pytest.mark.parametrize("ef", [0, 64])
def test_an_exact_plan_with_an_ef_is_refused(path: str, ef: int) -> None:
    with pytest.raises(ValueError, match=f"planned ef must be null on an {path} path"):
        RecallTraceSpaceRead.from_dict(space_read(planned=plan(path=path, ef=ef)))


@pytest.mark.parametrize("ef", [None, 0, "absent"])
def test_an_ann_plan_without_a_nonzero_ef_is_refused(ef: object) -> None:
    body = plan(path="ann", ef=ef)
    if ef == "absent":
        del body["ef"]
    with pytest.raises(ValueError, match="planned ef must be a nonzero u32 on an ann path"):
        RecallTraceSpaceRead.from_dict(space_read(planned=body))


def disk_ivf_work(**overrides: Any) -> dict[str, Any]:
    return {
        "planned_lists": 4,
        "lists_read": 3,
        "chunks_opened": 6,
        "chunks_erased": 1,
        "codes_scored": 42,
        "rows_opened": 10,
        "rows_reranked": 12,
        "bytes_read": (1 << 53) + 1,
        "cache_hits": 0,
        "cache_temperature": "cold",
        "io_wait_us": U64_MAX,
        "hop_us": 7,
        "complete": True,
        **overrides,
    }


def test_disk_ivf_read_preserves_measured_work_and_its_plan() -> None:
    for temperature, complete in (
        ("unobserved", False),
        ("cold", True),
        ("mixed", False),
        ("warm", True),
    ):
        work = disk_ivf_work(cache_temperature=temperature, complete=complete)
        result = RecallResult.from_dict(
            recall_response(
                trace=trace(
                    space_read(strategy="disk_ivf", planned=plan(path="ivf"), disk_ivf=work)
                )
            )
        )
        assert result.trace is not None
        read = result.trace.space_reads[0]
        assert read.strategy == "disk_ivf"
        assert read.planned is not None
        assert (read.planned.path, read.planned.ef) == ("ivf", None)
        assert read.disk_ivf == RecallTraceDiskIvf(**work)


def test_disk_ivf_work_requires_disk_execution_independent_of_the_plan() -> None:
    with pytest.raises(ValueError, match="disk_ivf"):
        RecallTraceSpaceRead.from_dict(space_read(strategy="disk_ivf", planned=plan(path="ivf")))

    for strategy, path, ef in (
        ("rescore", "exact", None),
        ("resident_hnsw", "ann", 64),
        ("rescore", "ivf", None),
    ):
        read = space_read(strategy=strategy, planned=plan(path=path, ef=ef))
        assert RecallTraceSpaceRead.from_dict(read).disk_ivf is None
        for unexpected in (None, disk_ivf_work()):
            with pytest.raises(ValueError, match="disk_ivf"):
                RecallTraceSpaceRead.from_dict({**read, "disk_ivf": unexpected})

    with pytest.raises(ValueError, match="planned ef"):
        RecallTraceSpaceRead.from_dict(
            space_read(
                strategy="disk_ivf", disk_ivf=disk_ivf_work(), planned=plan(path="ivf", ef=64)
            )
        )


def test_disk_ivf_work_refuses_malformed_counters_and_probe_metadata() -> None:
    read = space_read(strategy="disk_ivf", planned=plan(path="ivf"))
    for malformed in (None, [], "cold"):
        with pytest.raises(ValueError, match="disk_ivf"):
            RecallTraceSpaceRead.from_dict({**read, "disk_ivf": malformed})

    work = disk_ivf_work()
    for field in work:
        missing = {key: value for key, value in work.items() if key != field}
        with pytest.raises(KeyError, match=field):
            RecallTraceSpaceRead.from_dict({**read, "disk_ivf": missing})

        invalid_values = {
            "cache_temperature": ("unknown", 0, None),
            "complete": ("true", 1, None),
        }.get(field, (-1, 0.5, True, "1", None, U64_MAX + 1))
        for invalid in invalid_values:
            with pytest.raises(ValueError, match=r"disk_ivf|invalid response name"):
                RecallTraceSpaceRead.from_dict({**read, "disk_ivf": {**work, field: invalid}})


def test_drop_reason_declares_an_incomplete_set() -> None:
    assert "set_incomplete" in get_args(DropReason)


def test_an_incomplete_set_gap_names_the_sets_holder_entity() -> None:
    holder = "11111111-1111-1111-1111-111111111111"
    gap = RecallTraceGap.from_dict(
        {"item": {"kind": "entity", "id": holder}, "reason": "set_incomplete"}
    )
    assert gap.reason == "set_incomplete"
    assert gap.item.kind == "entity"
    assert gap.item.id == holder
