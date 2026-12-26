"""Read complete collections from traced MEMORY_INSPECT pages."""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any, TypedDict, cast

from .errors import ProtocolError
from .wire.types import (
    AdmissionDiagnosticView,
    AdmitReceiptRowView,
    AssertionInspectRow,
    AssertionInspectView,
    ComposeReceiptRowView,
    DetectedSpanView,
    InspectCollection,
    InspectPage,
    MemoryInspectRequest,
    MemoryInspectResponse,
    SlotDowngradeView,
)


class InspectRows(TypedDict, total=False):
    """Complete row lists, keyed by the collections requested by the caller."""

    assertions: list[AssertionInspectRow]
    detect_findings: list[DetectedSpanView]
    compose_used: list[int]
    compose_unused: list[int]
    compose_outcomes: list[ComposeReceiptRowView]
    admit_outcomes: list[AdmitReceiptRowView]
    admit_downgrades: list[SlotDowngradeView]
    admit_diagnostics: list[AdmissionDiagnosticView]


@dataclass(frozen=True)
class InspectRead:
    """First-page metadata and complete rows for each requested collection."""

    first_page: MemoryInspectResponse
    rows: InspectRows


def _page(
    view: AssertionInspectView | None, collection: InspectCollection
) -> InspectPage[Any] | None:
    if view is None:
        return None
    if collection == "assertions":
        return view.assertions
    receipt = view.receipt
    if receipt is None:
        return None
    stage, section = collection.split("_", 1)
    selected = {"detect": receipt.detect, "compose": receipt.compose, "admit": receipt.admit}[stage]
    return (
        selected["completed"][section]
        if isinstance(selected, dict) and "completed" in selected
        else None
    )


class InspectReadState:
    """Pages selected inspect collections to completion, refusing pages that make no progress."""

    def __init__(
        self, request: MemoryInspectRequest, collections: tuple[InspectCollection, ...]
    ) -> None:
        if request.cursors:
            raise ValueError("inspect read-all requires the first page")
        self.request = replace(request, trace=True)
        self._rows: dict[InspectCollection, list[object]] = {
            collection: [] for collection in collections
        }
        self._seen: dict[InspectCollection, set[bytes]] = {
            collection: set() for collection in collections
        }
        self._totals: dict[InspectCollection, int] = {}
        self._pending: tuple[InspectCollection, ...] = tuple(self._rows)
        self._first: MemoryInspectResponse | None = None

    def accept(self, response: MemoryInspectResponse) -> MemoryInspectRequest | None:
        """Take one response; return the next page's request, or None when every collection is complete."""
        if response.memory_id != self.request.memory_id:
            raise ProtocolError("inspect returned another memory")
        if self._first is None:
            self._first = response
        cursors: dict[InspectCollection, bytes] = {}
        for key in self._pending:
            page = _page(response.assertion_inspect, key)
            if page is None:
                if key in self._totals:
                    raise ProtocolError(f"inspect collection {key} disappeared during paging")
                continue
            rows, next_cursor = page.rows, page.next
            total = self._totals.setdefault(key, page.total)
            count = len(self._rows[key]) + len(rows)
            complete = next_cursor is None
            if (
                page.total != total
                or (complete and count != total)
                or (not complete and (not rows or count >= total or next_cursor in self._seen[key]))
            ):
                raise ProtocolError(
                    f"inspect collection {key} made no progress or changed its total"
                )
            if next_cursor is not None:
                self._seen[key].add(next_cursor)
                cursors[key] = next_cursor
            self._rows[key].extend(rows)
        self._pending = tuple(cursors)
        return replace(self.request, cursors=cursors) if cursors else None

    def result(self) -> InspectRead:
        """The first page and every collection's complete rows, once paging has finished."""
        if self._first is None or self._pending:
            raise RuntimeError("inspect read-all result requested before paging finished")
        return InspectRead(self._first, cast("InspectRows", self._rows))
