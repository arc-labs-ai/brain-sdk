"""Ergonomic request builders for the v1 verbs.

The wire dataclasses in :mod:`brain_db_sdk.wire.types` mirror the protocol
exactly — every field present, in wire order. That is what the codec needs but
a poor calling convention: most fields have an obvious default and only a few
matter per call. These builders fill the defaults, mint a ``request_id``, and
expose just the knobs a caller tunes. The verbs on
:class:`~brain_db_sdk.client.BrainClient` accept either a builder (via
``.build()``) or a hand-built wire dataclass.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

from .client import new_id
from .wire.types import (
    ActAs,
    EncodeRequest,
    ForgetMode,
    ForgetRequest,
    Permissions,
    RecallRequest,
    RecallScope,
    ResolvedCell,
    WaitMode,
)


@dataclass
class EncodeBuilder:
    """Builder for an ENCODE request. Stores one text memory in session 0;
    the server owns the embedding, kind classification, salience, and edges.
    ``occurred_at`` optionally records when the event the text describes
    happened (distinct from the ingest time)."""

    text: str
    session_id: int = 0
    occurred_at_unix_nanos: Optional[int] = None
    act_as_identity: Optional[ActAs] = None
    wait_mode: int = WaitMode.ACK
    allow_dups: bool = False

    def session(self, session_id: int) -> EncodeBuilder:
        """Store the memory under a specific session id instead of the default 0."""
        self.session_id = session_id
        return self

    def occurred_at(self, occurred_at_unix_nanos: Optional[int]) -> EncodeBuilder:
        """Record when the event the text describes happened (event time),
        distinct from the server's ingest time."""
        self.occurred_at_unix_nanos = occurred_at_unix_nanos
        return self

    def wait(self, mode: int = WaitMode.ACK) -> EncodeBuilder:
        """Set the write-completion mode. ``WaitMode.ACK`` (the default)
        returns as soon as the write is durable and the async derivation
        stages run in the background; ``WaitMode.DERIVED`` blocks until they
        complete and the :class:`EncodeResponse` carries a populated ``trace``
        describing the write timeline and the artifacts it produced."""
        self.wait_mode = mode
        return self

    def derived(self) -> EncodeBuilder:
        """Convenience for ``wait(WaitMode.DERIVED)``: block until async
        derivation completes and return the full synchronous write trace."""
        self.wait_mode = WaitMode.DERIVED
        return self

    def act_as(self, namespace: str, space: str) -> EncodeBuilder:
        """Run this encode as the effective identity ``(namespace, space)``
        on behalf of the connection principal. ``space`` is the human-readable
        structured space string (empty selects the key-bound space). Requires the
        connection's key to hold ``can_act_as``; otherwise the server rejects with
        ``ActAsDenied``. Per-request, so one pooled client can serve many tenants.

        The grant carries :attr:`~brain_db_sdk.wire.types.Permissions.ENCODE` and
        nothing else, because a delegated identity receives exactly
        ``grant & delegator & DELEGABLE`` and there is no floor: a delegation
        that names no bit is refused every capability, including the one this
        verb needs. The bit is still bounded by the principal's own — naming it
        here can never widen what the connection may do. A delegation that needs
        a different set builds :class:`~brain_db_sdk.wire.types.ActAs` directly.

        The op's rows name no subject, so nothing can later erase them by end
        user; use :meth:`act_as_for_subject` when the rows belong to one."""
        self.act_as_identity = ActAs(
            namespace=namespace, space=space, subject="", grant=Permissions.ENCODE
        )
        return self

    def act_as_for_subject(self, namespace: str, space: str, subject: str) -> EncodeBuilder:
        """Run this encode as ``(namespace, space)`` for one named end user
        within that space.

        The subject is opaque and is interpreted only inside the effective
        space, so it need only be unique among that space's own end users. Its
        rows are sealed beneath that subject's own data key, which is what makes
        erasing the subject reach them.

        The grant carries :attr:`~brain_db_sdk.wire.types.Permissions.ENCODE`, on
        the same terms as :meth:`act_as`. A subject is a partitioning claim and
        never an authority one: it chooses the sealing key and widens no
        capability."""
        self.act_as_identity = ActAs(
            namespace=namespace, space=space, subject=subject, grant=Permissions.ENCODE
        )
        return self

    def allow_duplicates(self, allow: bool = True) -> EncodeBuilder:
        """Opt out of content dedup and force a distinct memory. By default
        Brain dedupes byte-identical text on ``(space_id, session_id,
        BLAKE3(text))`` and returns the existing memory (``was_deduplicated =
        True``) without writing. Call this when the same text is a genuinely
        distinct observation that must coexist (e.g. the same fact re-stated at
        a different ``occurred_at``)."""
        self.allow_dups = allow
        return self

    def build(self) -> EncodeRequest:
        """Finish into a wire :class:`EncodeRequest`, minting a fresh id."""
        return EncodeRequest(
            text=self.text,
            session_id=self.session_id,
            request_id=new_id(),
            txn_id=None,
            occurred_at_unix_nanos=self.occurred_at_unix_nanos,
            act_as=self.act_as_identity,
            wait=self.wait_mode,
            allow_duplicates=self.allow_dups,
        )


@dataclass
class RecallBuilder:
    """Builder for a RECALL request. Returns up to 10 of the space's own
    memories with text and edges included; the server runs one unified recall
    path. ``subject`` names the entity a fact lookup is about; ``as_of``
    queries the graph as it stood at a record time (bi-temporal travel)."""

    cue_text: str
    subject_name: str = ""
    max_results: int = 10
    confidence_threshold: float = 0.0
    session_filter: Optional[list[int]] = None
    age_bound_unix_nanos: Optional[int] = None
    as_of_record_time_unix_nanos: Optional[int] = None
    kind_filter: Optional[list[int]] = None
    salience_floor: float = 0.0
    include_edges: bool = True
    include_graph: bool = False
    include_text: bool = True
    trace_enabled: bool = False
    act_as_identity: Optional[ActAs] = None
    scope_selector: str = RecallScope.SPACE
    want_shape: Optional[int] = None
    resolved_cell: Optional[ResolvedCell] = None
    claims_cursor: list[int] = field(default_factory=list)

    def want(self, want: int) -> RecallBuilder:
        """Ask the answer to take a particular shape (a ``WantWire``
        discriminant).

        Honoured, refused, or displaced by the truth state with that state
        named — never approximated. Left unset the answer is ``PASSAGES``, and
        the response reports that as not-declared rather than as something the
        engine worked out about the cue.

        ``WantWire.SINGULAR`` and ``WantWire.SET`` name a claim in a cell, so
        they also need :meth:`cell`; asked for without one they are refused
        rather than approximated with ``PASSAGES``."""
        self.want_shape = want
        return self

    def cell(self, subject: bytes, predicate: str) -> RecallBuilder:
        """Declare the ``(subject, predicate)`` cell the question is about.

        This is the truth-side address — the pair names the claim whose value
        is the answer — and is distinct from :meth:`subject`, which only seeds
        a rank lane. Both halves or neither: a pair missing either half
        addresses nothing."""
        self.resolved_cell = ResolvedCell(subject=subject, predicate=predicate)
        return self

    def claims_page(self, cursor: list[int]) -> RecallBuilder:
        """Resume a ``WantWire.SET`` answer from the ``claims_next_cursor``
        the previous response carried. A set is complete and paged, never cut
        by a candidate bound, and :meth:`limit` bounds the page."""
        self.claims_cursor = list(cursor)
        return self

    def subject(self, subject_name: str) -> RecallBuilder:
        """Name the entity a fact lookup is about, so recall resolves the
        subject before matching the cue."""
        self.subject_name = subject_name
        return self

    def limit(self, max_results: int) -> RecallBuilder:
        """Cap how many memories recall returns."""
        self.max_results = max_results
        return self

    def as_of(self, as_of_record_time_unix_nanos: Optional[int]) -> RecallBuilder:
        """Query the graph as it stood at a record time (bi-temporal travel)."""
        self.as_of_record_time_unix_nanos = as_of_record_time_unix_nanos
        return self

    def confidence(self, threshold: float) -> RecallBuilder:
        """Drop memories whose salience falls below this floor."""
        self.confidence_threshold = threshold
        return self

    def sessions(self, sessions: list[int]) -> RecallBuilder:
        """Restrict recall to memories in these session ids."""
        self.session_filter = list(sessions)
        return self

    def kinds(self, kinds: list[int]) -> RecallBuilder:
        """Restrict recall to these memory kinds (integer discriminants)."""
        self.kind_filter = list(kinds)
        return self

    def salience(self, floor: float) -> RecallBuilder:
        """Drop memories below this salience floor."""
        self.salience_floor = floor
        return self

    def edges(self, include: bool) -> RecallBuilder:
        """Include (or omit) each memory's outgoing edges in the response."""
        self.include_edges = include
        return self

    def graph(self, include: bool) -> RecallBuilder:
        """Include (or omit) the resolved entity/statement/relation graph
        enrichment alongside the memories."""
        self.include_graph = include
        return self

    def text(self, include: bool) -> RecallBuilder:
        """Include (or omit) the stored memory text in the response."""
        self.include_text = include
        return self

    def trace(self, trace: bool = True) -> RecallBuilder:
        """Ask for the per-stage read-pipeline trace on the final frame
        (``RecallResponseFrame.trace``). Off by default; costs nothing when
        off."""
        self.trace_enabled = trace
        return self

    def scope(self, scope: str) -> RecallBuilder:
        """Set the recall scope. ``RecallScope.SPACE`` (default) searches the
        caller's own space; ``RecallScope.NAMESPACE`` fans out across every
        space in the caller's namespace (never crossing namespaces)."""
        self.scope_selector = scope
        return self

    def act_as(self, namespace: str, space: str) -> RecallBuilder:
        """Run this recall as the effective identity ``(namespace, space)``
        on behalf of the connection principal. ``space`` is the human-readable
        structured space string (empty selects the key-bound space). Requires the
        connection's key to hold ``can_act_as``; otherwise the server rejects with
        ``ActAsDenied``. Per-request, so one pooled client can serve many tenants.

        The grant carries :attr:`~brain_db_sdk.wire.types.Permissions.RECALL` and
        nothing else, because a delegated identity receives exactly
        ``grant & delegator & DELEGABLE`` and there is no floor: a delegation
        that names no bit is refused every capability, including the one this
        verb needs. The bit is still bounded by the principal's own — naming it
        here can never widen what the connection may do. A delegation that needs
        a different set builds :class:`~brain_db_sdk.wire.types.ActAs` directly.

        The op's rows name no subject, so nothing can later erase them by end
        user; use :meth:`act_as_for_subject` when the rows belong to one."""
        self.act_as_identity = ActAs(
            namespace=namespace, space=space, subject="", grant=Permissions.RECALL
        )
        return self

    def act_as_for_subject(self, namespace: str, space: str, subject: str) -> RecallBuilder:
        """Run this recall as ``(namespace, space)`` for one named end user
        within that space.

        The subject is opaque and is interpreted only inside the effective
        space, so it need only be unique among that space's own end users. Its
        rows are sealed beneath that subject's own data key, which is what makes
        erasing the subject reach them.

        The grant carries :attr:`~brain_db_sdk.wire.types.Permissions.RECALL`, on
        the same terms as :meth:`act_as`. A subject is a partitioning claim and
        never an authority one: it chooses the sealing key and widens no
        capability."""
        self.act_as_identity = ActAs(
            namespace=namespace, space=space, subject=subject, grant=Permissions.RECALL
        )
        return self

    def build(self) -> RecallRequest:
        """Finish into a wire :class:`RecallRequest`, minting a fresh id."""
        return RecallRequest(
            cue_text=self.cue_text,
            subject_name=self.subject_name,
            max_results=self.max_results,
            confidence_threshold=self.confidence_threshold,
            session_filter=self.session_filter,
            age_bound_unix_nanos=self.age_bound_unix_nanos,
            as_of_record_time_unix_nanos=self.as_of_record_time_unix_nanos,
            kind_filter=self.kind_filter,
            salience_floor=self.salience_floor,
            include_edges=self.include_edges,
            include_graph=self.include_graph,
            include_text=self.include_text,
            request_id=new_id(),
            txn_id=None,
            trace=self.trace_enabled,
            act_as=self.act_as_identity,
            scope=self.scope_selector,
            want=self.want_shape,
            resolved_cell=self.resolved_cell,
            claims_cursor=list(self.claims_cursor),
        )


@dataclass
class ForgetBuilder:
    """Builder for a FORGET request. Defaults to a soft forget (tombstone
    with a grace period); :meth:`hard` zeroes immediately."""

    memory_id: int
    mode: int = ForgetMode.SOFT
    act_as_identity: Optional[ActAs] = None

    def hard(self) -> ForgetBuilder:
        """Switch to a hard forget: zero the memory immediately, no grace
        period."""
        self.mode = ForgetMode.HARD
        return self

    def with_mode(self, mode: int) -> ForgetBuilder:
        """Set the forget mode explicitly (integer discriminant)."""
        self.mode = mode
        return self

    def act_as(self, namespace: str, space: str) -> ForgetBuilder:
        """Run this forget as the effective identity ``(namespace, space)``
        on behalf of the connection principal. ``space`` is the human-readable
        structured space string (empty selects the key-bound space). Requires the
        connection's key to hold ``can_act_as``; otherwise the server rejects with
        ``ActAsDenied``. Per-request, so one pooled client can serve many tenants.

        The grant carries :attr:`~brain_db_sdk.wire.types.Permissions.FORGET` and
        nothing else, because a delegated identity receives exactly
        ``grant & delegator & DELEGABLE`` and there is no floor: a delegation
        that names no bit is refused every capability, including the one this
        verb needs. The bit is still bounded by the principal's own — naming it
        here can never widen what the connection may do. A delegation that needs
        a different set builds :class:`~brain_db_sdk.wire.types.ActAs` directly.

        The op's rows name no subject, so nothing can later erase them by end
        user; use :meth:`act_as_for_subject` when the rows belong to one."""
        self.act_as_identity = ActAs(
            namespace=namespace, space=space, subject="", grant=Permissions.FORGET
        )
        return self

    def act_as_for_subject(self, namespace: str, space: str, subject: str) -> ForgetBuilder:
        """Run this forget as ``(namespace, space)`` for one named end user
        within that space.

        The subject is opaque and is interpreted only inside the effective
        space, so it need only be unique among that space's own end users. Its
        rows are sealed beneath that subject's own data key, which is what makes
        erasing the subject reach them.

        The grant carries :attr:`~brain_db_sdk.wire.types.Permissions.FORGET`, on
        the same terms as :meth:`act_as`. A subject is a partitioning claim and
        never an authority one: it chooses the sealing key and widens no
        capability."""
        self.act_as_identity = ActAs(
            namespace=namespace, space=space, subject=subject, grant=Permissions.FORGET
        )
        return self

    def build(self) -> ForgetRequest:
        """Finish into a wire :class:`ForgetRequest`, minting a fresh id."""
        return ForgetRequest(
            memory_id=self.memory_id,
            mode=self.mode,
            request_id=new_id(),
            txn_id=None,
            act_as=self.act_as_identity,
        )


__all__ = ["EncodeBuilder", "ForgetBuilder", "RecallBuilder"]
