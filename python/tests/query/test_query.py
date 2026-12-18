"""Live QUERY introspection on an exact space."""

from __future__ import annotations

import pytest

from brain_db_sdk import EncodeBuilder
from brain_db_sdk.errors import ServerError
from brain_db_sdk.wire.types import (
    QueryExplainRequest,
    QueryRequest,
    QueryTraceRequest,
    Retriever,
    RetrieverSelection,
)


def _query(text: str, *, retrievers: RetrieverSelection) -> QueryRequest:
    return QueryRequest(
        text=text,
        entity_anchor=None,
        kind_filter=[],
        predicate_filter=[],
        session_filter=None,
        time_filter=None,
        as_of_record_time_unix_nanos=None,
        confidence_min=None,
        include_tombstoned=False,
        include_superseded=False,
        limit=10,
        retrievers=retrievers,
        fusion_config=None,
    )


def test_explain_returns_a_plan_with_auto_retrievers(it):
    client, _space = it.connect_fresh()
    try:
        resp = client.query_explain(
            QueryExplainRequest(
                _query(
                    "coffee",
                    retrievers=RetrieverSelection.auto(),
                )
            )
        ).value
        assert resp.plan_text, "explain returns a non-empty plan"
        assert resp.estimated_cost_ms >= 0.0
    finally:
        client.close()


def test_query_trace_with_explicit_retrievers_is_refused(it):
    client, _space = it.connect_fresh()
    try:
        client.encode(EncodeBuilder("Espresso is a concentrated coffee.").build())

        with pytest.raises(ServerError, match="QUERY_TRACE") as excinfo:
            client.query_trace(
                QueryTraceRequest(
                    _query(
                        "coffee",
                        retrievers=RetrieverSelection.explicit([Retriever.LEXICAL]),
                    )
                )
            )
        assert excinfo.value.code == 0x004E
    finally:
        client.close()


@pytest.mark.parametrize("retriever", [Retriever.SEMANTIC, Retriever.LEXICAL, Retriever.GRAPH])
def test_explain_refuses_explicit_retrievers(it, retriever):
    client, _space = it.connect_fresh()
    try:
        with pytest.raises(
            ServerError, match="QUERY_EXPLAIN requires Auto retriever selection"
        ) as excinfo:
            client.query_explain(
                QueryExplainRequest(
                    _query("anything", retrievers=RetrieverSelection.explicit([retriever]))
                )
            )
        assert excinfo.value.code == 0x0040
    finally:
        client.close()
