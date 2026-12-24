"""``BrainHttpClient`` — the synchronous HTTP tier of the Brain SDK.

Talks JSON to the Brain HTTP edge (``brain-edge`` self-hosted, or the Arc cloud
gateway). Same verb surface and field names as the Rust and TypeScript HTTP
clients. For the native wire protocol (streaming, transactions, typed-graph
management), use :class:`brain_db_sdk.BrainClient` instead.

Zero third-party dependencies — built on :mod:`urllib.request`.
"""

from __future__ import annotations

import copy
import enum
import json
import math
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from collections.abc import Mapping, Sequence
from http.client import HTTPException, IncompleteRead
from typing import TYPE_CHECKING, Any, Literal, Optional

if TYPE_CHECKING:
    from http.client import HTTPMessage
    from typing import IO

    # Type-only. The runtime import stays inside `from_env` so this tier
    # loads without `url`, which carries the connection-string parser.
    from brain_db_sdk.url import BrainUrl

from brain_db_sdk._version import __version__
from brain_db_sdk.otel import current_context
from brain_db_sdk.retry import overload_delay
from brain_db_sdk.wire.types import InspectCollection, RecallTimeWindow

from .errors import BrainHttpError, FieldError, InsecureTransport
from .metadata import REQUEST_ID_HEADER, parse_receipt, parse_request_id
from .names import (
    MemoryKind,
    MemoryListSort,
    MemoryPipelineFilter,
    MemoryStateFilter,
    RetireReason,
    WaitMode,
    Want,
)
from .retry import HttpRetryPolicy
from .sse import Subscription
from .types import (
    Capabilities,
    CreateEntityResult,
    CreateRelationResult,
    CreateStatementResult,
    DropSchemaResult,
    EncodeResult,
    EntityDetail,
    ForgetResult,
    GraphPage,
    LinkResult,
    ListEntitiesResult,
    ListEntityTypesResult,
    ListExtractorsResult,
    ListRelationsResult,
    ListSchemasResult,
    ListSessionsResult,
    ListSpacesResult,
    ListStatementsResult,
    LlmCredential,
    LlmCredentialCheck,
    LlmCredentialDeleted,
    LlmProviderDefaults,
    MaterializeProceduralResult,
    MemoryDetail,
    MemoryFeedbackItem,
    MemoryFeedbackResult,
    MemoryHistoryResult,
    MemoryInspect,
    MemoryListPage,
    MemoryReextractResult,
    MemoryRelatedGroupKind,
    MemoryRelatedResult,
    MemoryRestoreResult,
    MemorySimilarResult,
    MemorySpeakersPage,
    MemorySupersedeResult,
    MergeEntitiesResult,
    PlanResult,
    PutLlmCredentialResult,
    QueryExplainResult,
    QueryTraceResult,
    ReasonResult,
    RecallCell,
    RecallResult,
    RelationDetail,
    ResolveEntityResult,
    RetractStatementResult,
    Schema,
    SchemaReplace,
    SchemaUpload,
    SchemaValidate,
    SessionDetail,
    SessionErased,
    SessionProvision,
    SourceContext,
    SpaceErased,
    SpaceProvision,
    SpaceState,
    SpaceStatus,
    StatementDetail,
    StatementHistoryResult,
    SupersedeRelationResult,
    SupersedeStatementResult,
    TombstoneResult,
    TraverseResult,
    UnlinkResult,
    UnmergeEntityResult,
    Whoami,
    _decimal_out,
)

DEFAULT_BASE_URL = "http://127.0.0.1:8080"

#: The header naming the space a request addresses.
_SPACE_HEADER = "x-brain-space"

#: The header naming the client that sent a request, and this SDK's value for
#: it: ``<client>/<version>``.
_CLIENT_HEADER = "x-brain-client"
_CLIENT = f"brain-sdk-python/{__version__}"


class _RouteLevel(enum.Enum):
    """What a route addresses, which decides the scope headers it carries."""

    #: One space: the request carries ``X-Brain-Space`` when the client names
    #: one.
    SPACE = "space"
    #: The whole namespace (the provider credential): the request never
    #: carries ``X-Brain-Space``, which the gateway refuses there with
    #: ``400 scope.space_not_applicable``.
    NAMESPACE = "namespace"


#: A space slug: lowercase ASCII ``a-z0-9``, ``-``, ``.``, ``_``, 1-63
#: characters, starting with a letter or digit.
_SPACE_SLUG = re.compile(r"[a-z0-9][a-z0-9._-]{0,62}")


def _space_header(space: str) -> str:
    """``space`` as an ``X-Brain-Space`` value: a space UUID or a slug."""
    if isinstance(space, str) and (_SPACE_SLUG.fullmatch(space) or _is_uuid(space)):
        return space
    raise BrainHttpError(
        0,
        "config",
        "space must be a space UUID or a slug: lowercase a-z, 0-9, '-', '.', '_', "
        "1-63 characters, starting with a letter or digit",
    )


def _is_uuid(value: str) -> bool:
    try:
        uuid.UUID(value)
    except ValueError:
        return False
    return True


def _subject_header(subject: str) -> str:
    """``subject`` as an ``X-Brain-Subject`` value: printable ASCII,
    non-empty, with no surrounding whitespace."""
    if (
        isinstance(subject, str)
        and subject
        and subject.strip() == subject
        and all(0x20 <= ord(ch) < 0x7F for ch in subject)
    ):
        return subject
    raise BrainHttpError(
        0, "config", "subject must be non-empty printable ASCII with no surrounding whitespace"
    )


class BrainHttpClient:
    """A synchronous HTTP client for the Brain edge."""

    @classmethod
    def from_url(cls, url: BrainUrl) -> BrainHttpClient:
        """Build a client from an already-parsed connection URL."""
        return cls(**url.to_http_options())

    @classmethod
    def from_env(cls) -> BrainHttpClient:
        """Build a client from the documented ``BRAIN_URL`` environment variable."""
        # Imported here, not at module scope, so this tier loads without `url`
        # and its connection-string parser.
        from brain_db_sdk.url import BrainUrl  # noqa: PLC0415

        return cls.from_url(BrainUrl.from_env())

    def __init__(
        self,
        api_key: str,
        base_url: str = DEFAULT_BASE_URL,
        timeout: float = 30.0,
        retry: Optional[HttpRetryPolicy] = None,
        space: Optional[str] = None,
        subject: Optional[str] = None,
    ) -> None:
        """Authenticate as ``api_key`` against ``base_url``.

        ``space`` is the space every request addresses, sent as
        ``X-Brain-Space``: a space UUID or a slug (lowercase ``a-z0-9``, ``-``,
        ``.``, ``_``, 1-63 characters, starting with a letter or digit). A
        namespace key must name a space on every memory route and may address
        any space in its namespace; a space key accepts only its own space.

        ``subject`` is the end user every request acts for, sent as
        ``X-Brain-Subject``, so extraction attributes memories to one stable
        person: printable ASCII, non-empty, with no surrounding whitespace.

        Raises :class:`BrainHttpError` with ``status`` ``0`` and ``code``
        ``"config"`` for a value that breaks these rules.
        """
        if not api_key:
            raise BrainHttpError(0, "config", "api_key is required")
        # A credential read from an env file with a trailing newline is the
        # ordinary way a control character gets into a bearer token. This used
        # to be the one place the three SDKs disagreed: reqwest and `fetch`
        # refuse to build the request, while `urllib` sent a NUL straight
        # inside the Authorization header, where a proxy may truncate the
        # value. CR and LF were already refused by `http.client`, but only at
        # request time and as a bare ValueError.
        #
        # HTAB is deliberately allowed: RFC 7230 permits it in a field value
        # and all three transports send it, so rejecting it here would make
        # this constructor stricter than the request path it guards. The range
        # stops below 0x80 so a key carrying a non-ASCII letter still works.
        if any((ord(ch) < 0x20 and ch != "\t") or ord(ch) == 0x7F for ch in api_key):
            # The message names no part of the key, because it is a credential.
            raise BrainHttpError(0, "config", "api_key must not contain control characters")
        # A urllib opener honours every scheme urllib supports, so a `file://` or
        # `ftp://` base_url would turn an SDK call into a local file read.
        # base_url routinely comes from config or an environment variable, so
        # it is checked here, where it enters, rather than at each call site.
        parsed_base = urllib.parse.urlparse(base_url)
        scheme = parsed_base.scheme.lower()
        if scheme not in ("http", "https"):
            raise BrainHttpError(
                0,
                "config",
                f"base_url must be http:// or https://, got {scheme or 'no'} scheme",
            )
        from brain_db_sdk.url import _is_loopback  # noqa: PLC0415

        self._allows_provider_keys = scheme == "https" or _is_loopback(parsed_base.hostname or "")
        # A request carrying a provider key never follows a redirect: a 3xx surfaces as a
        # BrainHttpError with that status, and nothing is sent to the Location target.
        # A plaintext loopback one also ignores HTTP(S)_PROXY from the environment, so it
        # reaches the local server itself; an HTTPS one honours HTTPS_PROXY and NO_PROXY through a
        # CONNECT tunnel.
        key_handlers: list[urllib.request.BaseHandler] = [_RefuseRedirect()]
        if scheme == "http":
            key_handlers.append(urllib.request.ProxyHandler({}))
        self._key_opener = urllib.request.build_opener(*key_handlers)
        # Every other request follows redirects and honours environment proxies, but sends
        # its Authorization header only to the origin (scheme, host, port) that was asked
        # for: a redirect to any other origin, an https -> http downgrade included, goes
        # without it.
        self._opener = urllib.request.build_opener(_SameOriginAuthRedirect())
        self._base = base_url.rstrip("/")
        self._api_key = api_key
        self._timeout = timeout
        self._retry = retry if retry is not None else HttpRetryPolicy()
        self._idempotency_key: str | None = None
        self._scope_headers: dict[str, str] = {_CLIENT_HEADER: _CLIENT}
        if space is not None:
            self._scope_headers[_SPACE_HEADER] = _space_header(space)
        if subject is not None:
            self._scope_headers["x-brain-subject"] = _subject_header(subject)

    def with_space(self, space: str) -> BrainHttpClient:
        """A client that names ``space`` in ``X-Brain-Space`` on every
        request, with this client's other settings. Use it per request to
        address one space for that request only; this client is unchanged.

        Raises :class:`BrainHttpError` with ``status`` ``0`` and ``code``
        ``"config"`` for a value that is neither a space UUID nor a slug.
        """
        return self._with_scope_header(_SPACE_HEADER, _space_header(space))

    def with_subject(self, subject: str) -> BrainHttpClient:
        """A client that names ``subject`` in ``X-Brain-Subject`` on every
        request, with this client's other settings; this client is unchanged.

        Raises :class:`BrainHttpError` with ``status`` ``0`` and ``code``
        ``"config"`` for an empty value, one with surrounding whitespace, or
        one outside printable ASCII.
        """
        return self._with_scope_header("x-brain-subject", _subject_header(subject))

    def with_idempotency_key(self, key: str) -> BrainHttpClient:
        """Return a client scoped to retries of one logical write."""
        if re.fullmatch(r"[!-~]{1,255}", key) is None:
            raise BrainHttpError(
                0, "config", "idempotency key must be 1 to 255 visible ASCII characters"
            )
        client = copy.copy(self)
        client._idempotency_key = key  # noqa: SLF001 - scoped clone
        return client

    def _scope_for(self, level: _RouteLevel) -> dict[str, str]:
        """The client's scope headers a route at ``level`` carries."""
        if level is _RouteLevel.NAMESPACE:
            return {k: v for k, v in self._scope_headers.items() if k != _SPACE_HEADER}
        return self._scope_headers

    def _with_scope_header(self, name: str, value: str) -> BrainHttpClient:
        scoped = copy.copy(self)
        scoped._scope_headers = {**self._scope_headers, name: value}  # noqa: SLF001
        return scoped

    # --- verbs ------------------------------------------------------------

    def encode(
        self,
        text: str,
        session: Optional[int] = None,
        source_context: SourceContext | None = None,
        wait: Optional[WaitMode] = None,
        allow_duplicates: Optional[bool] = None,
        *,
        client_request_id: str | None = None,
    ) -> EncodeResult:
        """Store an utterance with optional structured source metadata.

        Supply the source's creation time in ``source_context.created_at``.
        Brain assigns :attr:`EncodeResult.ingested_at` when it stores the memory.

        ``wait`` is ``"ack"`` (the edge's default), which returns once the write
        is durable, or ``"derived"``, which blocks until derivation completes
        and returns its :attr:`EncodeResult.trace`.

        An ``"ack"`` write is readable by text at once. Its meaning (vector
        similarity), similarity and temporal links, and extracted facts follow:
        ``pending_stages`` lists that work and ``processing_lag`` counts the
        space's memories still queued for it. To read the write fully settled,
        pass ``wait="derived"``, call :meth:`wait_settled` with the returned
        ``lsn`` (SPACE_STATUS ``settled_through_lsn`` reaches it), or follow
        its lifecycle events on the subscription feed.

        A space whose processing lag stays above its budget answers 503
        ``overloaded`` with ``Retry-After``; the client retries no sooner than
        that hint, within its retry budget.

        ``allow_duplicates=True`` stores the text even when the same text is
        already stored in the space. Otherwise a repeat returns the stored
        memory with ``was_deduplicated`` set.
        """
        body = _compact(
            {
                "text": text,
                "session": None if session is None else _decimal_out(session, "session"),
                "source_context": None if source_context is None else source_context.to_dict(),
                "wait": wait,
                "allow_duplicates": allow_duplicates,
                "client_request_id": client_request_id,
            }
        )
        return EncodeResult.from_dict(self._request("POST", "/v1/memories", body, idempotent=True))

    def recall(
        self,
        query: str,
        max_results: Optional[int] = None,
        subject: Optional[str] = None,
        include_trace: Optional[bool] = None,
        include_graph: Optional[bool] = None,
        *,
        include_edges: Optional[bool] = None,
        include_text: Optional[bool] = None,
        want: Optional[Want] = None,
        resolved_cell: Optional[RecallCell] = None,
        claims_cursor: Optional[str] = None,
        confidence_threshold: Optional[float] = None,
        session_filter: Optional[Sequence[int]] = None,
        age_bound_unix_nanos: Optional[int] = None,
        as_of_record_time_unix_nanos: Optional[int] = None,
        kinds: Sequence[MemoryKind] | None = None,
        speaker: str | None = None,
        entity: str | None = None,
        state: MemoryStateFilter | None = None,
        salience_floor: Optional[float] = None,
        time_window: RecallTimeWindow | None = None,
    ) -> RecallResult:
        """Recall memories for a cue.

        ``include_trace`` returns Brain's read pipeline alongside the hits as
        :attr:`RecallResult.trace` — which retrievers ran, how they were
        fused, what the filter chain dropped, what the reranker did. It is
        several KB per call, so leave it off in hot paths and switch it on
        when chasing a bad answer. The cloud gateway serves it; a server that
        does not support it ignores the field and returns no trace.

        The trace is large and does NOT scale with ``max_results``: it reports
        every candidate each lane considered, so it grows with the size of the
        space. A three-hit recall over ~700 memories measured 121 KB. Leave it
        off in hot paths; it costs nothing when off.

        ``include_edges`` attaches each hit's memory-to-memory links as
        :attr:`MemoryResult.edges`; ``include_text=False`` returns ids and scores
        without the text.

        ``want`` is the answer shape asked for: ``"singular"``, ``"set"``,
        ``"scalar"`` or ``"passages"``.
        ``resolved_cell`` declares the ``(subject, predicate)`` cell the
        question is about; a claim shape is reachable only with one.
        ``claims_cursor`` is a previous answer's
        :attr:`RecallResult.claims_next_cursor`, sent back verbatim.

        Filters: ``confidence_threshold`` is the floor a claim's confidence
        must clear; ``session_filter`` keeps memories written in those
        sessions; ``age_bound_unix_nanos`` keeps memories newer than that
        instant; ``as_of_record_time_unix_nanos`` reads the space as recorded
        at that instant; ``kinds`` keeps those memory kinds when nonempty;
        ``speaker``, ``entity``, and ``state`` narrow the recall to matching memories;
        ``salience_floor`` is the floor a memory's salience must clear.

        ``time_window`` says when the asked-about memories were said: a
        range or the instant the question is asked at. Memories said inside
        rank higher; none is removed. A window naming neither form, both, or
        an empty range is refused with 400.
        """
        body = _compact(
            {
                "query": query,
                "max_results": max_results,
                "subject": subject,
                "include_trace": include_trace,
                "include_graph": include_graph,
                "include_edges": include_edges,
                "include_text": include_text,
                "want": want,
                "resolved_cell": None if resolved_cell is None else resolved_cell.to_dict(),
                "claims_cursor": claims_cursor,
                "confidence_threshold": confidence_threshold,
                "session_filter": (
                    None
                    if session_filter is None
                    else [_decimal_out(s, "session_filter") for s in session_filter]
                ),
                "age_bound_unix_nanos": age_bound_unix_nanos,
                "as_of_record_time_unix_nanos": as_of_record_time_unix_nanos,
                "kinds": list(kinds) if kinds else None,
                "speaker": speaker,
                "entity": entity,
                "state": state,
                "salience_floor": salience_floor,
                "time_window": None if time_window is None else time_window.to_map(),
            }
        )
        return RecallResult.from_dict(self._request("POST", "/v1/recall", body, idempotent=True))

    def forget(self, memory_id: str, hard: bool = False) -> ForgetResult:
        """Forget a memory."""
        return ForgetResult.from_dict(
            self._request(
                "DELETE",
                "/v1/memories",
                {"memory_id": memory_id, "hard": hard},
                idempotent=True,
            )
        )

    def link(
        self,
        source: str,
        target: str,
        kind: str,
        weight: Optional[float] = None,
    ) -> LinkResult:
        """Create/overwrite a directed edge between two memories."""
        body = _compact({"source": source, "target": target, "kind": kind, "weight": weight})
        return LinkResult.from_dict(self._request("POST", "/v1/links", body))

    def unlink(self, source: str, target: str, kind: str) -> UnlinkResult:
        """Remove a directed edge (idempotent)."""
        body = {"source": source, "target": target, "kind": kind}
        return UnlinkResult.from_dict(self._request("DELETE", "/v1/links", body, idempotent=True))

    def plan(
        self,
        start: Mapping[str, str],
        goal: Mapping[str, str],
        max_steps: Optional[int] = None,
        max_wall_time_ms: Optional[int] = None,
        max_branches: Optional[int] = None,
        strategy: Optional[str] = None,
        include_trace: Optional[bool] = None,
    ) -> PlanResult:
        """Plan a path from a start state to a goal state.

        ``start`` / ``goal`` are ``{"text": ...}`` or ``{"memory_id": ...}``.
        ``strategy`` is ``"auto"`` (the default), ``"a_star"``, ``"mcts"`` or
        ``"attractor_rollout"``.
        """
        body = _compact(
            {
                "start": dict(start),
                "goal": dict(goal),
                "max_steps": max_steps,
                "max_wall_time_ms": max_wall_time_ms,
                "max_branches": max_branches,
                "strategy": strategy,
                "include_trace": include_trace,
            }
        )
        return PlanResult.from_dict(self._request("POST", "/v1/plan", body, idempotent=True))

    def reason(
        self,
        observation: Mapping[str, str],
        depth: Optional[int] = None,
        confidence_threshold: Optional[float] = None,
        max_inferences: Optional[int] = None,
        budget_wall_time_ms: Optional[int] = None,
        include_trace: Optional[bool] = None,
    ) -> ReasonResult:
        """Infer over the graph from an observation.

        ``observation`` is ``{"text": ...}`` or ``{"memory_id": ...}``.
        """
        body = _compact(
            {
                "observation": dict(observation),
                "depth": depth,
                "confidence_threshold": confidence_threshold,
                "max_inferences": max_inferences,
                "budget_wall_time_ms": budget_wall_time_ms,
                "include_trace": include_trace,
            }
        )
        return ReasonResult.from_dict(self._request("POST", "/v1/reason", body, idempotent=True))

    def whoami(self) -> Whoami:
        """The identity Brain resolves from the credential."""
        return Whoami.from_dict(self._request("GET", "/v1/whoami", idempotent=True))

    def capabilities(self) -> Capabilities:
        """What the connected shard supports."""
        return Capabilities.from_dict(self._request("GET", "/v1/capabilities", idempotent=True))

    # --- memories ---------------------------------------------------------

    def memory_list(
        self,
        limit: Optional[int] = None,
        cursor: Optional[str] = None,
        dir: Optional[str] = None,  # noqa: A002 - the edge's query param is `dir`
        *,
        sort: Optional[MemoryListSort] = None,
        q: str | None = None,
        kinds: Optional[Sequence[MemoryKind]] = None,
        state: MemoryStateFilter | None = None,
        pipeline: MemoryPipelineFilter | None = None,
        speaker: str | None = None,
        entity: str | None = None,
        session: int | None = None,
        ids: Sequence[str] | None = None,
        ingested_from: int | None = None,
        ingested_to: int | None = None,
    ) -> MemoryListPage:
        """A page of stored memories, newest first by default.

        ``cursor`` is the previous page's ``next_cursor``; ``dir`` is ``desc``
        (the default) or ``asc``.

        ``sort`` accepts ``"created"``. An empty ``kinds`` filter keeps every kind.
        ``ids`` accepts up to 100 decimal memory IDs.
        ``ingested_from`` and ``ingested_to`` bound ingestion time in Unix nanoseconds.
        """
        if ids is not None and len(ids) > 100:
            raise BrainHttpError(0, "config", "ids must contain at most 100 memory IDs")
        for field, value in (("ingested_from", ingested_from), ("ingested_to", ingested_to)):
            if value is not None and (type(value) is not int or not 0 <= value < 1 << 64):
                raise BrainHttpError(0, "config", f"{field} must be an unsigned 64-bit integer")

        query = _compact(
            {
                "limit": limit,
                "cursor": cursor,
                "dir": dir,
                "sort": sort,
                "q": q,
                "kinds": ",".join(kinds) if kinds else None,
                "state": state,
                "pipeline": pipeline,
                "speaker": speaker,
                "entity": entity,
                "session": None if session is None else _decimal_out(session, "session"),
                "ids": ",".join(ids) if ids else None,
                "ingested_from": ingested_from,
                "ingested_to": ingested_to,
            }
        )
        return MemoryListPage.from_dict(
            self._request("GET", "/v1/memories", query=query, idempotent=True)
        )

    def memory_inspect(
        self,
        memory_id: str,
        *,
        section_limit: int | None = None,
        include: Literal["vector"] | None = None,
        as_of: int | None = None,
        trace: bool = False,
        limit: int | None = None,
        cursors: Mapping[InspectCollection, str] | None = None,
    ) -> MemoryInspect:
        """Read one memory's anatomy sections, write artifacts and optional
        assertion and receipt pages.

        ``section_limit`` caps rows per section and link direction (1 to 200).
        Pass ``include="vector"`` to request the stored vector.
        ``as_of`` selects a record time in Unix nanoseconds. ``trace`` adds the
        source context and the assertion and receipt pages, ``limit`` sizes
        those pages and ``cursors`` resumes them by collection.
        """
        if section_limit is not None and (
            isinstance(section_limit, bool)
            or not isinstance(section_limit, int)
            or not 1 <= section_limit <= 200
        ):
            raise BrainHttpError(0, "config", "section_limit must be an integer from 1 to 200")
        cursors = cursors or {}
        query = _compact(
            {
                "section_limit": section_limit,
                "include": include,
                "as_of": as_of,
                "assertions": cursors.get("assertions"),
                "detect_findings": cursors.get("detect_findings"),
                "compose_used": cursors.get("compose_used"),
                "compose_unused": cursors.get("compose_unused"),
                "compose_outcomes": cursors.get("compose_outcomes"),
                "admit_outcomes": cursors.get("admit_outcomes"),
                "admit_downgrades": cursors.get("admit_downgrades"),
                "admit_diagnostics": cursors.get("admit_diagnostics"),
                "trace": True if trace else None,
                "limit": limit,
            }
        )
        return MemoryInspect.from_dict(
            self._request(
                "GET", f"/v1/memories/{_seg(memory_id)}/inspect", query=query, idempotent=True
            )
        )

    def memory_get(self, memory_id: str) -> MemoryDetail:
        """Read one memory in the caller's space."""
        return MemoryDetail.from_dict(
            self._request("GET", f"/v1/memories/{_seg(memory_id)}", idempotent=True)
        )

    def memory_reextract(self, memory_id: str) -> MemoryReextractResult:
        """Queue extraction for a memory that still needs it."""
        return MemoryReextractResult.from_dict(
            self._request("POST", f"/v1/memories/{_seg(memory_id)}/reextract", idempotent=True)
        )

    def memory_restore(self, memory_id: str) -> MemoryRestoreResult:
        """Restore a forgotten memory in the caller's space."""
        return MemoryRestoreResult.from_dict(
            self._request("POST", f"/v1/memories/{_seg(memory_id)}/restore", idempotent=True)
        )

    def memory_feedback(self, items: Sequence[MemoryFeedbackItem]) -> MemoryFeedbackResult:
        """Record the caller's verdicts on memories a recall returned.

        ``items`` holds 1 to 64 verdicts, each on a distinct memory; the edge
        refuses any other count, or a memory named twice, with ``400`` naming
        ``items``. Retried: every attempt carries one idempotency key, so a
        repeat counts once.
        """
        body = {"items": [item.to_dict() for item in items]}
        return MemoryFeedbackResult.from_dict(
            self._request("POST", "/v1/memories/feedback", body, idempotent=True)
        )

    def list_memory_speakers(
        self, limit: int | None = None, cursor: str | None = None
    ) -> MemorySpeakersPage:
        """Read a page of the speakers the selected space's current memories name.

        ``limit`` is 1 to 100 (the edge defaults to 50); ``cursor`` is the
        previous page's ``next_cursor``.
        """
        return MemorySpeakersPage.from_dict(
            self._request(
                "GET",
                "/v1/memories/speakers",
                query=_compact({"limit": limit, "cursor": cursor}),
                idempotent=True,
            )
        )

    def memory_supersede(
        self,
        memory_id: str,
        text: str,
        session: int | None = None,
        source_context: SourceContext | None = None,
        client_request_id: str | None = None,
    ) -> MemorySupersedeResult:
        """Replace a memory with newly supplied text.

        The replacement's source metadata, including its creation time, goes
        in ``source_context``.
        """
        body = _compact(
            {
                "text": text,
                "session": None if session is None else _decimal_out(session, "session"),
                "source_context": None if source_context is None else source_context.to_dict(),
                "client_request_id": client_request_id,
            }
        )
        return MemorySupersedeResult.from_dict(
            self._request(
                "POST", f"/v1/memories/{_seg(memory_id)}/supersede", body, idempotent=True
            )
        )

    def memory_similar(
        self,
        memory_id: str,
        limit: int | None = None,
        min_score: float | None = None,
        same_speaker: bool | None = None,
    ) -> MemorySimilarResult:
        """Read memories ranked by similarity to one memory."""
        return MemorySimilarResult.from_dict(
            self._request(
                "GET",
                f"/v1/memories/{_seg(memory_id)}/similar",
                query=_compact(
                    {"limit": limit, "min_score": min_score, "same_speaker": same_speaker}
                ),
                idempotent=True,
            )
        )

    def memory_history(
        self, memory_id: str, limit: int | None = None, cursor: str | None = None
    ) -> MemoryHistoryResult:
        """Read a page of one memory's history."""
        return MemoryHistoryResult.from_dict(
            self._request(
                "GET",
                f"/v1/memories/{_seg(memory_id)}/history",
                query=_compact({"limit": limit, "cursor": cursor}),
                idempotent=True,
            )
        )

    def memory_related(
        self,
        memory_id: str,
        group: MemoryRelatedGroupKind | str | None = None,
        limit: int | None = None,
        cursor: str | None = None,
    ) -> MemoryRelatedResult:
        """Read related memories grouped by how they are connected."""
        return MemoryRelatedResult.from_dict(
            self._request(
                "GET",
                f"/v1/memories/{_seg(memory_id)}/related",
                query=_compact(
                    {
                        "group": group.value
                        if isinstance(group, MemoryRelatedGroupKind)
                        else group,
                        "limit": limit,
                        "cursor": cursor,
                    }
                ),
                idempotent=True,
            )
        )

    # --- entities ---------------------------------------------------------

    def list_entities(
        self,
        type_id: Optional[int] = None,
        prefix: Optional[str] = None,
        kind: Optional[str] = None,
        mention_count_min: Optional[int] = None,
        include_tombstoned: Optional[bool] = None,
        include_merged: Optional[bool] = None,
        limit: Optional[int] = None,
        cursor: Optional[str] = None,
    ) -> ListEntitiesResult:
        """Entities in the space, filtered.

        ``type_id`` is the entity type to list, sent as the ``type_id`` query
        parameter: an :attr:`EntityType.entity_type_id`. Omitted, every type
        of the space is listed.

        ``kind`` keeps entities of one open kind (``person``,
        ``organization``, … or a detection label, with or without its schema
        namespace); an entity created without labelled evidence has no kind
        and is listed only without this filter.

        ``cursor`` resumes after a previous page's ``next_cursor``; keep the
        other filters identical across pages, because the cursor is bound to
        them.
        """
        query = _compact(
            {
                "type_id": type_id,
                "prefix": prefix,
                "kind": kind,
                "mention_count_min": mention_count_min,
                "include_tombstoned": include_tombstoned,
                "include_merged": include_merged,
                "limit": limit,
                "cursor": cursor,
            }
        )
        return ListEntitiesResult.from_dict(
            self._request("GET", "/v1/entities", query=query, idempotent=True)
        )

    def get_entity(self, entity_id: str) -> EntityDetail:
        """One entity by id."""
        return EntityDetail.from_dict(
            self._request("GET", f"/v1/entities/{_seg(entity_id)}", idempotent=True)
        )

    def create_entity(
        self,
        entity_type_id: int,
        canonical_name: str,
        aliases: Optional[Sequence[str]] = None,
    ) -> CreateEntityResult:
        """Create an entity outright, without resolution.

        Needs no subject: without one the entity is owned by the tenant and
        starts with ``mention_count`` 0. ``aliases`` holds at most 8 names,
        each non-blank and at most 256 bytes; Brain deduplicates them after
        normalising. A breach raises a 400 :class:`BrainHttpError` whose
        ``field_errors`` name ``aliases``.
        """
        body = _compact(
            {
                "entity_type_id": entity_type_id,
                "canonical_name": canonical_name,
                "aliases": list(aliases) if aliases is not None else None,
            }
        )
        return CreateEntityResult.from_dict(self._request("POST", "/v1/entities", body))

    def resolve_entity(
        self,
        candidate_name: str,
        resolution_context: Optional[str] = None,
        type_hint: Optional[int] = None,
        allow_create: Optional[bool] = None,
    ) -> ResolveEntityResult:
        """Resolve a surface name to an existing entity, or (with
        ``allow_create``) mint one."""
        body = _compact(
            {
                "candidate_name": candidate_name,
                "resolution_context": resolution_context,
                "type_hint": type_hint,
                "allow_create": allow_create,
            }
        )
        return ResolveEntityResult.from_dict(self._request("POST", "/v1/entities/resolve", body))

    def traverse_relations(
        self,
        entity_id: str,
        direction: Optional[str] = None,
        relation_types: Optional[Sequence[str]] = None,
        labels: Optional[Sequence[str]] = None,
        max_depth: Optional[int] = None,
        max_nodes: Optional[int] = None,
        as_of_unix_nanos: Optional[int] = None,
        valid_from_unix_nanos: Optional[int] = None,
        valid_to_unix_nanos: Optional[int] = None,
        include_superseded: Optional[bool] = None,
        include_qualified: Optional[bool] = None,
    ) -> TraverseResult:
        """Walk the relation graph outward from one entity.

        ``direction`` is ``"outgoing"`` (the default), ``"incoming"`` or
        ``"both"``. ``relation_types`` and ``labels`` (open labels) each admit
        a relation matching one entry; empty or omitted admits any.

        ``as_of_unix_nanos`` keeps relations valid at that instant;
        ``valid_from_unix_nanos`` / ``valid_to_unix_nanos`` keep relations
        whose validity overlaps ``[valid_from, valid_to)``, either bound
        optional. ``as_of_unix_nanos`` and a window are exclusive. A relation
        with no recorded validity passes every filter.

        Without ``include_qualified`` the walk follows affirmed actual or
        habitual relations, and affirmed intended or scheduled ones whose
        ``valid_from`` has come by ``as_of_unix_nanos`` when given, else by the
        time of the read; with it, every relation whatever its polarity and
        modality. Each step reports the relation's polarity and modality.
        """
        body = _compact(
            {
                "direction": direction,
                "relation_types": (list(relation_types) if relation_types is not None else None),
                "labels": list(labels) if labels is not None else None,
                "max_depth": max_depth,
                "max_nodes": max_nodes,
                "as_of_unix_nanos": as_of_unix_nanos,
                "valid_from_unix_nanos": valid_from_unix_nanos,
                "valid_to_unix_nanos": valid_to_unix_nanos,
                "include_superseded": include_superseded,
                "include_qualified": include_qualified,
            }
        )
        return TraverseResult.from_dict(
            self._request(
                "POST",
                f"/v1/entities/{_seg(entity_id)}/traverse",
                body,
                idempotent=True,
            )
        )

    # --- relations --------------------------------------------------------

    def list_relations(
        self,
        entity_id: str,
        direction: Optional[str] = None,
        relation_type: Optional[str] = None,
        label: Optional[str] = None,
        as_of_unix_nanos: Optional[int] = None,
        valid_from_unix_nanos: Optional[int] = None,
        valid_to_unix_nanos: Optional[int] = None,
        include_superseded: Optional[bool] = None,
        include_tombstoned: Optional[bool] = None,
        limit: Optional[int] = None,
        cursor: Optional[str] = None,
    ) -> ListRelationsResult:
        """Relations touching one entity.

        ``direction`` is ``"from"`` (the default: relations the entity is the
        source of) or ``"to"``.

        ``relation_type`` goes on the wire as ``type`` — the edge's query struct
        renames it, because ``type`` is a Rust keyword there just as it is a
        builtin here. ``label`` keeps relations whose open label has the same
        canonical form.

        ``as_of_unix_nanos`` keeps relations valid at that instant;
        ``valid_from_unix_nanos`` / ``valid_to_unix_nanos`` keep relations
        whose validity overlaps ``[valid_from, valid_to)``, either bound
        optional. ``as_of_unix_nanos`` and a window are exclusive. A relation
        with no recorded validity passes every filter.

        ``cursor`` resumes after a previous page's ``next_cursor``; keep the
        other filters identical across pages, because the cursor is bound to
        them.
        """
        query = _compact(
            {
                "direction": direction,
                "type": relation_type,
                "label": label,
                "as_of_unix_nanos": as_of_unix_nanos,
                "valid_from_unix_nanos": valid_from_unix_nanos,
                "valid_to_unix_nanos": valid_to_unix_nanos,
                "include_superseded": include_superseded,
                "include_tombstoned": include_tombstoned,
                "limit": limit,
                "cursor": cursor,
            }
        )
        return ListRelationsResult.from_dict(
            self._request(
                "GET",
                f"/v1/entities/{_seg(entity_id)}/relations",
                query=query,
                idempotent=True,
            )
        )

    def get_relation(
        self,
        relation_id: str,
        follow_supersession: Optional[bool] = None,
    ) -> RelationDetail:
        """One relation by id."""
        query = _compact({"follow_supersession": follow_supersession})
        return RelationDetail.from_dict(
            self._request("GET", f"/v1/relations/{_seg(relation_id)}", query=query, idempotent=True)
        )

    # --- statements -------------------------------------------------------

    def list_statements(
        self,
        subject: Optional[str] = None,
        predicate: Optional[str] = None,
        kind: Optional[str] = None,
        min_confidence: Optional[float] = None,
        only_current: Optional[bool] = None,
        include_tombstoned: Optional[bool] = None,
        limit: Optional[int] = None,
        cursor: Optional[str] = None,
    ) -> ListStatementsResult:
        """Statements in the space, optionally filtered.
        ``cursor`` resumes after a previous page's ``next_cursor``; keep the
        other filters identical across pages, because the cursor is bound to
        them.
        """
        query = _compact(
            {
                "subject": subject,
                "predicate": predicate,
                "kind": kind,
                "min_confidence": min_confidence,
                "only_current": only_current,
                "include_tombstoned": include_tombstoned,
                "limit": limit,
                "cursor": cursor,
            }
        )
        return ListStatementsResult.from_dict(
            self._request("GET", "/v1/statements", query=query, idempotent=True)
        )

    def get_statement(
        self,
        statement_id: str,
        follow_supersession: Optional[bool] = None,
    ) -> StatementDetail:
        """One statement by id."""
        query = _compact({"follow_supersession": follow_supersession})
        return StatementDetail.from_dict(
            self._request(
                "GET",
                f"/v1/statements/{_seg(statement_id)}",
                query=query,
                idempotent=True,
            )
        )

    # --- graph ------------------------------------------------------------

    def graph_fetch(
        self,
        limit: Optional[int] = None,
        cursor: Optional[str] = None,
        include_statements: Optional[bool] = None,
        include_memories: Optional[bool] = None,
        include_memory_edges: Optional[bool] = None,
        include_tombstoned: Optional[bool] = None,
        as_of_unix_nanos: Optional[int] = None,
        valid_from_unix_nanos: Optional[int] = None,
        valid_to_unix_nanos: Optional[int] = None,
    ) -> GraphPage:
        """A page of the typed graph: at most ``limit`` rows (nodes plus
        edges), each on exactly one page, and a cursor.

        The validity filters keep only relations and statements; entity and
        memory nodes are not filtered.
        ``as_of_unix_nanos`` keeps rows valid at that instant;
        ``valid_from_unix_nanos`` / ``valid_to_unix_nanos`` keep rows
        whose validity overlaps ``[valid_from, valid_to)``, either bound
        optional. ``as_of_unix_nanos`` and a window are exclusive. A relation
        with no recorded validity passes every filter.
        """
        query = _compact(
            {
                "limit": limit,
                "cursor": cursor,
                "include_statements": include_statements,
                "include_memories": include_memories,
                "include_memory_edges": include_memory_edges,
                "include_tombstoned": include_tombstoned,
                "as_of_unix_nanos": as_of_unix_nanos,
                "valid_from_unix_nanos": valid_from_unix_nanos,
                "valid_to_unix_nanos": valid_to_unix_nanos,
            }
        )
        return GraphPage.from_dict(self._request("GET", "/v1/graph", query=query, idempotent=True))

    # --- schema -----------------------------------------------------------

    def get_schema(
        self,
        namespace: Optional[str] = None,
        version: Optional[int] = None,
    ) -> Schema:
        """The active schema document, or a specific ``version`` of it."""
        query = _compact({"namespace": namespace, "version": version})
        return Schema.from_dict(self._request("GET", "/v1/schema", query=query, idempotent=True))

    def upload_schema(
        self,
        schema_document: str,
        dry_run: Optional[bool] = None,
        scope: Optional[str] = None,
    ) -> SchemaUpload:
        """Register a new schema version.

        Not retried: an upload that times out may still have landed, and a
        second attempt would mint a second version.

        ``scope`` says where the document declares: ``"namespace"`` (the
        default -- the tenant's base, which every space resolves) or
        ``"space"`` (an overlay at the caller's effective space, which only
        that space resolves). Anything else the edge refuses
        rather than narrowing to the base. ``None`` omits the field, which the
        edge reads as the namespace base -- it is NOT inferred from the
        effective space, which almost every request names.
        """
        body = _compact(
            {
                "schema_document": schema_document,
                "dry_run": dry_run,
                "scope": scope,
            }
        )
        return SchemaUpload.from_dict(self._request("POST", "/v1/schema", body))

    def validate_schema(self, schema_document: str, scope: Optional[str] = None) -> SchemaValidate:
        """Check a schema document without registering it.

        A pure dry run — nothing on the edge changes — so this one POST is safe
        to retry.
        """
        return SchemaValidate.from_dict(
            self._request(
                "POST",
                "/v1/schema/validate",
                _compact({"schema_document": schema_document, "scope": scope}),
                idempotent=True,
            )
        )

    def replace_schema(
        self,
        schema_document: str,
        force_drop_existing: bool = False,
        scope: Optional[str] = None,
    ) -> SchemaReplace:
        """Replace the schema wholesale.

        Destructive: with ``force_drop_existing`` the edge drops data that no
        longer validates. Never retried — a replace that appears to have failed
        may have succeeded, and re-running it would drop a second time against
        a graph that has already moved.
        """
        return SchemaReplace.from_dict(
            self._request(
                "PUT",
                "/v1/schema",
                _compact(
                    {
                        "schema_document": schema_document,
                        "force_drop_existing": force_drop_existing,
                        "scope": scope,
                    }
                ),
            )
        )

    # --- space lifecycle --------------------------------------------------
    #
    # All three act on the request's space: the one ``X-Brain-Space`` names
    # (``space=`` or :meth:`with_space`), or a space key's own space when it
    # names none.

    def create_space(self, metadata: Optional[str] = None) -> SpaceProvision:
        """Provision the caller's space.

        Idempotent — read :attr:`SpaceProvision.created` to tell whether this
        call made it. ``metadata`` is write-only: no op returns it.
        """
        return SpaceProvision.from_dict(
            self._request("POST", "/v1/spaces", _compact({"metadata": metadata}), idempotent=True)
        )

    def list_spaces(
        self,
        limit: int | None = None,
        cursor: str | None = None,
        *,
        ids: Sequence[str] | None = None,
    ) -> ListSpacesResult:
        """Read a page of the spaces in the caller's namespace.

        ``limit`` is 1 to 1000 (the edge defaults to 50); ``cursor`` is the
        previous page's ``meta.next_cursor``. Page until it is absent: a page
        can be short, even empty, and still carry one.

        ``ids`` lists only these spaces: 1 to 200 distinct ``space_id``s; ones
        not in the caller's namespace are absent from the page. An empty
        ``ids`` sends no filter.

        Check :attr:`ListSpacesMeta.cross_shard_complete`: ``False`` means
        the listing covered one shard, and treating a partial listing as
        complete is how a caller concludes a space is gone.
        """
        if ids is not None and len(ids) > 200:
            raise BrainHttpError(0, "config", "ids must contain at most 200 space IDs")
        query = _compact({"limit": limit, "cursor": cursor, "ids": ",".join(ids) if ids else None})
        return ListSpacesResult.from_dict(
            self._request("GET", "/v1/spaces", query=query, idempotent=True)
        )

    def space_state(self, space: str) -> SpaceState:
        """The current counts, logical bytes and statistics epoch of a space.

        ``space`` must name the request's own space — the one ``X-Brain-Space``
        names, or a space key's own space — by its slug or Brain's storage id.
        Any other space answers 404.
        """
        return SpaceState.from_dict(
            self._request("GET", f"/v1/spaces/{_seg(space)}/state", idempotent=True)
        )

    def space_status(self, space: str) -> SpaceStatus:
        """Read the settlement snapshot for the addressed space."""
        return self._read_space_status("GET", f"/v1/spaces/{_seg(space)}/status")

    def _read_space_status(
        self, method: str, path: str, *, timeout: float | None = None
    ) -> SpaceStatus:
        try:
            payload = self._request_once(
                method, path, None, trace_headers=_trace_headers(), timeout=timeout
            )
            return SpaceStatus.from_dict(payload)
        except (KeyError, TypeError, ValueError) as exc:
            raise BrainHttpError(0, "protocol", "invalid space status response") from exc

    def wait_settled(
        self, space: str, timeout: float, *, target_lsn: int | None = None
    ) -> SpaceStatus:
        """Wait for a target LSN or the accepted watermark of the first successful poll.

        Returns the snapshot once ``settled_through_lsn`` reaches the target. A write
        whose derivation failed terminally is settled with its failure, so a failure
        never ends the wait: read ``failed_writes``, ``first_failure`` and
        ``latest_failure`` on the returned snapshot."""
        if not math.isfinite(timeout) or timeout < 0:
            raise ValueError("timeout must be finite and nonnegative")
        if target_lsn is not None and (
            type(target_lsn) is not int or not 0 <= target_lsn < 1 << 64
        ):
            raise ValueError("target_lsn must be an unsigned 64-bit integer")

        deadline = time.monotonic() + timeout
        path = f"/v1/spaces/{_seg(space)}/status"
        backoff = 0.025
        transient_failures = 0

        def remaining() -> float:
            left = deadline - time.monotonic()
            if left <= 0:
                raise BrainHttpError(0, "timeout", f"settlement wait expired after {timeout}s")
            return left

        while True:
            request_timeout = min(self._timeout, remaining())
            try:
                status = self._read_space_status("GET", path, timeout=request_timeout)
            except BrainHttpError as exc:
                remaining()
                transient = (exc.status, exc.code) == (0, "transport") or (
                    exc.status == 503 and exc.engine_code == "overloaded"
                )
                if not transient or transient_failures == 3:
                    raise
                transient_failures += 1
            else:
                remaining()
                transient_failures = 0
                if target_lsn is None:
                    target_lsn = status.accepted_write_lsn
                if status.settled_through_lsn >= target_lsn:
                    return status

            time.sleep(min(backoff, remaining()))
            backoff = min(backoff * 2, 1.0)

    def delete_space(self) -> SpaceErased:
        """Erase the caller's space and everything under it. Hard, immediate."""
        # Retryable: a repeat reaches the same end state and answers
        # `existed: False`, which the result models.
        return SpaceErased.from_dict(self._request("DELETE", "/v1/spaces", idempotent=True))

    # --- session lifecycle ------------------------------------------------

    def create_session(self, session_id: int, title: Optional[str] = None) -> SessionProvision:
        """Provision a session in the caller's space.

        The id is client-chosen, so a caller's own conversation id can BE the
        session id rather than needing a mapping. Idempotent on it.
        """
        return SessionProvision.from_dict(
            self._request(
                "POST",
                "/v1/sessions",
                _compact({"session_id": _decimal_out(session_id, "session_id"), "title": title}),
                idempotent=True,
            )
        )

    def list_sessions(
        self, limit: int | None = None, cursor: str | None = None
    ) -> ListSessionsResult:
        """Read a page of the caller's space's sessions, most recently active first.

        ``limit`` is 1 to 1000 (the edge defaults to 50); ``cursor`` is the
        previous page's ``meta.next_cursor``. Page until it is absent: a page
        can be short, even empty, and still carry one.
        """
        return ListSessionsResult.from_dict(
            self._request(
                "GET",
                "/v1/sessions",
                query=_compact({"limit": limit, "cursor": cursor}),
                idempotent=True,
            )
        )

    def get_session(self, session_id: int) -> SessionDetail:
        """Read one session in the caller's space."""
        return SessionDetail.from_dict(
            self._request("GET", f"/v1/sessions/{_seg(str(session_id))}", idempotent=True)
        )

    def delete_session(self, session_id: int, hard: bool = False) -> SessionErased:
        """Erase a session. Soft unless ``hard`` is asked for by name."""
        return SessionErased.from_dict(
            self._request(
                "DELETE",
                f"/v1/sessions/{_seg(str(session_id))}",
                query=_compact({"hard": hard or None}),
                idempotent=True,
            )
        )

    # --- entity authoring -------------------------------------------------

    def update_entity(
        self,
        entity_id: str,
        canonical_name: str,
        aliases: Optional[Sequence[str]] = None,
        attributes: Optional[str] = None,
    ) -> EntityDetail:
        """Replace an entity's name, aliases and attribute blob.

        A REPLACE, not a patch: an omitted ``aliases`` or ``attributes``
        CLEARS it. :meth:`get_entity` returns both, so a read-modify-write
        round-trips.
        """
        return EntityDetail.from_dict(
            self._request(
                "PUT",
                f"/v1/entities/{_seg(entity_id)}",
                _compact(
                    {
                        "canonical_name": canonical_name,
                        "aliases": list(aliases) if aliases else None,
                        "attributes": attributes,
                    }
                ),
                idempotent=True,
            )
        )

    def rename_entity(self, entity_id: str, new_canonical_name: str) -> EntityDetail:
        """Change the canonical name and retain the replaced spelling as an alias."""
        return EntityDetail.from_dict(
            self._request(
                "POST",
                f"/v1/entities/{_seg(entity_id)}/rename",
                {"new_canonical_name": new_canonical_name},
                idempotent=True,
            )
        )

    def merge_entities(
        self,
        survivor_id: str,
        merged: str,
        confidence: float = 1.0,
        reason: str = "",
    ) -> MergeEntitiesResult:
        """Fold another entity into this one. ``survivor_id`` is what remains.

        Reversible for :attr:`MergeEntitiesResult.grace_period_seconds`, which
        the result carries so a caller need not know the deployment's config.
        """
        # Single-shot: a merge writes an audit record, and a retried one
        # writes a second.
        return MergeEntitiesResult.from_dict(
            self._request(
                "POST",
                f"/v1/entities/{_seg(survivor_id)}/merge",
                _compact({"merged": merged, "confidence": confidence, "reason": reason or None}),
            )
        )

    def unmerge_entity(self, merged_entity_id: str) -> UnmergeEntityResult:
        """Undo a merge. The id is the entity that was merged away."""
        return UnmergeEntityResult.from_dict(
            self._request("POST", f"/v1/entities/{_seg(merged_entity_id)}/unmerge")
        )

    def tombstone_entity(self, entity_id: str, reason: Optional[str] = None) -> TombstoneResult:
        """Tombstone an entity.

        The row stays and reads stop resolving to it, which is what keeps
        statements that referenced it interpretable.
        """
        return TombstoneResult.from_dict(
            self._request(
                "DELETE",
                f"/v1/entities/{_seg(entity_id)}",
                query=_compact({"reason": reason}),
                idempotent=True,
            )
        )

    # --- statement authoring ----------------------------------------------

    def create_statement(
        self,
        kind: str,
        subject: str,
        predicate: str,
        obj: Mapping[str, Any],
        confidence: float = 1.0,
        event_at_unix_nanos: Optional[int] = None,
        valid_from_unix_nanos: Optional[int] = None,
        valid_to_unix_nanos: Optional[int] = None,
        extractor_id: Optional[int] = None,
        schema_version: Optional[int] = None,
        session_id: Optional[int] = None,
        evidence: Optional[Sequence[str]] = None,
    ) -> CreateStatementResult:
        """Assert a claim.

        ``obj`` is the tagged object a read returns, e.g.
        ``{"kind": "value", "value": {"type": "text", "value": "Arc"}}``; a
        memory object's id is a 128-bit decimal string, not a UUID.

        ``event_at`` is when the thing HAPPENED; ``valid_from``/``valid_to``
        are when the claim is held to be true. A meeting that happened Monday
        and is believed from Tuesday has different values for the two.

        Brain may recognise the claim as a revision of an existing one and
        supersede it; :attr:`CreateStatementResult.auto_superseded` says when
        it did.
        """
        return CreateStatementResult.from_dict(
            self._request(
                "POST",
                "/v1/statements",
                self._statement_body(
                    kind,
                    subject,
                    predicate,
                    obj,
                    confidence,
                    event_at_unix_nanos,
                    valid_from_unix_nanos,
                    valid_to_unix_nanos,
                    extractor_id,
                    schema_version,
                    session_id,
                    evidence,
                ),
            )
        )

    def supersede_statement(
        self,
        statement_id: str,
        kind: str,
        subject: str,
        predicate: str,
        obj: Mapping[str, Any],
        confidence: float = 1.0,
        event_at_unix_nanos: Optional[int] = None,
        valid_from_unix_nanos: Optional[int] = None,
        valid_to_unix_nanos: Optional[int] = None,
        extractor_id: Optional[int] = None,
        schema_version: Optional[int] = None,
        session_id: Optional[int] = None,
        evidence: Optional[Sequence[str]] = None,
    ) -> SupersedeStatementResult:
        """Replace a claim with a revised one, keeping both and the link.

        The replacement is a whole statement rather than a patch: a revision
        that changed only the confidence and one that changed the object are
        the same operation to the chain.
        """
        return SupersedeStatementResult.from_dict(
            self._request(
                "POST",
                f"/v1/statements/{_seg(statement_id)}/supersede",
                self._statement_body(
                    kind,
                    subject,
                    predicate,
                    obj,
                    confidence,
                    event_at_unix_nanos,
                    valid_from_unix_nanos,
                    valid_to_unix_nanos,
                    extractor_id,
                    schema_version,
                    session_id,
                    evidence,
                ),
            )
        )

    def tombstone_statement(
        self,
        statement_id: str,
        reason: Optional[RetireReason] = None,
        message: Optional[str] = None,
    ) -> TombstoneResult:
        """Retire a claim. The row stays; reads stop returning it.

        ``reason`` is the audit reason; omitted, the edge records
        ``"user_request"``.
        """
        return TombstoneResult.from_dict(
            self._request(
                "DELETE",
                f"/v1/statements/{_seg(statement_id)}",
                query=_compact({"reason": reason, "message": message}),
                idempotent=True,
            )
        )

    def retract_statement(
        self,
        statement_id: str,
        reason: Optional[RetireReason] = None,
        message: Optional[str] = None,
    ) -> RetractStatementResult:
        """Withdraw a claim.

        Stronger than :meth:`tombstone_statement`: the content itself is
        scheduled to be zeroed, and the result says when.
        """
        return RetractStatementResult.from_dict(
            self._request(
                "POST",
                f"/v1/statements/{_seg(statement_id)}/retract",
                query=_compact({"reason": reason, "message": message}),
                idempotent=True,
            )
        )

    def statement_history(
        self,
        statement_id: str,
        include_tombstoned: bool = False,
        limit: Optional[int] = None,
        cursor: Optional[str] = None,
    ) -> StatementHistoryResult:
        """Every version of one claim, oldest first."""
        return StatementHistoryResult.from_dict(
            self._request(
                "GET",
                f"/v1/statements/{_seg(statement_id)}/history",
                query=_compact(
                    {
                        "include_tombstoned": include_tombstoned or None,
                        "limit": limit,
                        "cursor": cursor,
                    }
                ),
                idempotent=True,
            )
        )

    # --- relation authoring -----------------------------------------------

    def create_relation(
        self,
        relation_type: str,
        from_entity: str,
        to_entity: str,
        confidence: float = 1.0,
        valid_from_unix_nanos: Optional[int] = None,
        valid_to_unix_nanos: Optional[int] = None,
        extractor_id: Optional[int] = None,
        session_id: Optional[int] = None,
        evidence: Optional[Sequence[str]] = None,
        properties: Optional[str] = None,
        definition: Optional[str] = None,
    ) -> CreateRelationResult:
        """Assert a declared or open relation between two entities.

        Pass open relation wording as ``relation_type`` with its ``definition``.
        Unmatched wording is stored on a ``brain:related_to`` relation.
        """
        return CreateRelationResult.from_dict(
            self._request(
                "POST",
                "/v1/relations",
                self._relation_body(
                    relation_type,
                    from_entity,
                    to_entity,
                    confidence,
                    valid_from_unix_nanos,
                    valid_to_unix_nanos,
                    extractor_id,
                    session_id,
                    evidence,
                    properties,
                    definition,
                ),
            )
        )

    def supersede_relation(
        self,
        relation_id: str,
        relation_type: str,
        from_entity: str,
        to_entity: str,
        confidence: float = 1.0,
        valid_from_unix_nanos: Optional[int] = None,
        valid_to_unix_nanos: Optional[int] = None,
        extractor_id: Optional[int] = None,
        session_id: Optional[int] = None,
        evidence: Optional[Sequence[str]] = None,
        properties: Optional[str] = None,
        definition: Optional[str] = None,
    ) -> SupersedeRelationResult:
        """Replace an edge with a revised one.

        The replacement REPLACES the property blob, which is why
        :meth:`get_relation` returns ``properties`` — a revision that only
        meant to change validity can carry the old ones back.
        """
        return SupersedeRelationResult.from_dict(
            self._request(
                "POST",
                f"/v1/relations/{_seg(relation_id)}/supersede",
                self._relation_body(
                    relation_type,
                    from_entity,
                    to_entity,
                    confidence,
                    valid_from_unix_nanos,
                    valid_to_unix_nanos,
                    extractor_id,
                    session_id,
                    evidence,
                    properties,
                    definition,
                ),
            )
        )

    def tombstone_relation(
        self,
        relation_id: str,
        reason: Optional[RetireReason] = None,
        message: Optional[str] = None,
    ) -> TombstoneResult:
        """Retire an edge.

        ``reason`` is the same audit reason :meth:`tombstone_statement` takes;
        omitted, the edge records ``"user_request"``.
        """
        return TombstoneResult.from_dict(
            self._request(
                "DELETE",
                f"/v1/relations/{_seg(relation_id)}",
                query=_compact({"reason": reason, "message": message}),
                idempotent=True,
            )
        )

    # --- schema introspection + drop --------------------------------------

    def list_schemas(
        self, limit: Optional[int] = None, cursor: Optional[str] = None
    ) -> ListSchemasResult:
        """The namespace's schema version history.

        Distinct from :meth:`get_schema`, which returns one document: this is
        what a caller about to upload needs to see what it is adding to.
        """
        return ListSchemasResult.from_dict(
            self._request(
                "GET",
                "/v1/schemas",
                query=_compact({"limit": limit, "cursor": cursor}),
                idempotent=True,
            )
        )

    def list_entity_types(
        self, limit: int | None = None, cursor: str | None = None
    ) -> ListEntityTypesResult:
        """Read a page of the entity types this caller can use, with their ids, by type name.

        ``limit`` is 1 to 1000 (the edge defaults to 50); ``cursor`` is the
        previous page's ``meta.next_cursor``. Page until it is absent: a page
        can be short, even empty, and still carry one.

        The id is a number the registry assigns. Nothing else reports it: a
        schema document names its types without ids, and a type the extractor
        coined is in no document at all. Read this to turn a ``type_qname``
        seen on a recalled memory into the id :meth:`create_entity` takes as
        ``entity_type_id`` and :meth:`list_entities` takes as ``type_id``.
        """
        return ListEntityTypesResult.from_dict(
            self._request(
                "GET",
                "/v1/entity-types",
                query=_compact({"limit": limit, "cursor": cursor}),
                idempotent=True,
            )
        )

    def list_extractors(
        self, limit: int | None = None, cursor: str | None = None
    ) -> ListExtractorsResult:
        """Read a page of the extractors the caller's scope resolves, by qualified name.

        ``limit`` is 1 to 1000 (the edge defaults to 50); ``cursor`` is the
        previous page's ``meta.next_cursor``. Page until it is absent: a page
        can be short, even empty, and still carry one.

        Read-only: extraction is always-on and cannot be toggled. Here so a
        caller reading ``extractor_id`` on a statement can find out what
        produced it.
        """
        return ListExtractorsResult.from_dict(
            self._request(
                "GET",
                "/v1/extractors",
                query=_compact({"limit": limit, "cursor": cursor}),
                idempotent=True,
            )
        )

    def drop_schema(
        self, kind: str, name: str, force: bool = False, scope: Optional[str] = None
    ) -> DropSchemaResult:
        """Drop one declared predicate or relation type.

        ``kind`` is ``predicate`` or ``relation_type``. Entity types are not
        droppable: they are global in the storage model, so dropping one
        would race rows in other namespaces.

        ``force`` is consent to orphan live rows — they survive as plain
        memories no longer enriched from the typed-graph tables. A type
        nothing uses drops without it.
        """
        return DropSchemaResult.from_dict(
            self._request(
                "DELETE",
                f"/v1/schema/{_seg(kind)}/{_seg(name)}",
                query=_compact({"force": force or None, "scope": scope}),
            )
        )

    # --- memory extras ----------------------------------------------------

    def encode_vector(
        self,
        text: str,
        vector: Sequence[float],
        model_fingerprint: str,
        session: Optional[int] = None,
        kind: Optional[MemoryKind] = None,
        salience_hint: Optional[float] = None,
        deduplicate: bool = True,
        *,
        source_context: SourceContext | None = None,
    ) -> EncodeResult:
        """Store a memory with a caller-supplied embedding.

        ``source_context`` carries the utterance's provenance and source clock.
        The result carries Brain's ingestion clock.

        ``model_fingerprint`` (16 bytes as 32 hex characters) is required:
        vectors from different models are not comparable, so a recall that
        mixed them would rank nonsense confidently.

        Retried under the policy, and safe to retry: Brain dedupes on
        ``(space_id, session_id, BLAKE3(text))``, so a repeat after an
        ambiguous failure returns the first attempt's ``memory_id`` with
        ``was_deduplicated`` set rather than storing a second memory. Pass
        ``deduplicate=False`` when the same text is a genuinely distinct
        observation that must coexist, and two memories are the intended
        outcome.

        The flag is always on the wire. The edge dedupes a body that omits
        the field, so only an explicit ``False`` expresses the opt-out.
        """
        body = _compact(
            {
                "text": text,
                "vector": list(vector),
                "model_fingerprint": model_fingerprint,
                "session": None if session is None else _decimal_out(session, "session"),
                "kind": kind,
                "salience_hint": salience_hint,
                "deduplicate": deduplicate,
                "source_context": None if source_context is None else source_context.to_dict(),
            }
        )
        result = self._request("POST", "/v1/memories/vector", body, idempotent=True)
        return EncodeResult.from_dict(result)

    def materialize_procedural(
        self,
        sessions: Optional[Sequence[int]] = None,
        top_k: Optional[int] = None,
        min_confidence: float = 0.0,
        categories: Optional[Sequence[str]] = None,
    ) -> MaterializeProceduralResult:
        """Render the caller's remembered directives into a system-prompt block.

        Check :attr:`MaterializeProceduralResult.trimmed_by_budget`: ``True``
        means directives did not make it in, so the block is not the whole set.
        """
        return MaterializeProceduralResult.from_dict(
            self._request(
                "POST",
                "/v1/procedural/materialize",
                _compact(
                    {
                        "sessions": [_decimal_out(s, "sessions") for s in sessions]
                        if sessions
                        else None,
                        "top_k": top_k,
                        "min_confidence": min_confidence,
                        "categories": list(categories) if categories else None,
                    }
                ),
                idempotent=True,
            )
        )

    # --- query introspection ----------------------------------------------

    def query_explain(
        self,
        text: str,
        entity_anchor: Optional[str] = None,
        kinds: Optional[Sequence[str]] = None,
        predicates: Optional[Sequence[str]] = None,
        sessions: Optional[Sequence[int]] = None,
        time_range: Optional[Mapping[str, int]] = None,
        as_of_record_time_unix_nanos: Optional[int] = None,
        confidence_min: Optional[float] = None,
        include_tombstoned: bool = False,
        include_superseded: bool = False,
        limit: Optional[int] = None,
        retrievers: Optional[Sequence[str]] = None,
        fusion: Optional[Mapping[str, float]] = None,
    ) -> QueryExplainResult:
        """The plan Brain would run, and its estimated cost. Does NOT run it.

        ``time_range`` is when the content was true; ``as_of_record_time``
        is what was BELIEVED at a point in time. They are different axes, and
        collapsing them is how bi-temporal data stops being bi-temporal.

        Pin ``retrievers`` (``semantic`` / ``lexical`` / ``graph``) to answer
        "what would THIS plan cost"; leaving it to ``auto`` answers "what
        would the router pick today".
        """
        return QueryExplainResult.from_dict(
            self._request(
                "POST",
                "/v1/query/explain",
                self._query_body(
                    text,
                    entity_anchor,
                    kinds,
                    predicates,
                    sessions,
                    time_range,
                    as_of_record_time_unix_nanos,
                    confidence_min,
                    include_tombstoned,
                    include_superseded,
                    limit,
                    retrievers,
                    fusion,
                ),
                idempotent=True,
            )
        )

    def query_trace(
        self,
        text: str,
        entity_anchor: Optional[str] = None,
        kinds: Optional[Sequence[str]] = None,
        predicates: Optional[Sequence[str]] = None,
        sessions: Optional[Sequence[int]] = None,
        time_range: Optional[Mapping[str, int]] = None,
        as_of_record_time_unix_nanos: Optional[int] = None,
        confidence_min: Optional[float] = None,
        include_tombstoned: bool = False,
        include_superseded: bool = False,
        limit: Optional[int] = None,
        retrievers: Optional[Sequence[str]] = None,
        fusion: Optional[Mapping[str, float]] = None,
    ) -> QueryTraceResult:
        """Run the query and report what happened, with the measured latency.

        Unlike :meth:`query_explain`, this costs what the query costs.
        """
        return QueryTraceResult.from_dict(
            self._request(
                "POST",
                "/v1/query/trace",
                self._query_body(
                    text,
                    entity_anchor,
                    kinds,
                    predicates,
                    sessions,
                    time_range,
                    as_of_record_time_unix_nanos,
                    confidence_min,
                    include_tombstoned,
                    include_superseded,
                    limit,
                    retrievers,
                    fusion,
                ),
                idempotent=True,
            )
        )

    # --- BYOK provider credentials ----------------------------------------
    #
    # The provider credential belongs to the namespace: these calls never send
    # ``X-Brain-Space``, even from a client with a space.

    def put_llm_credential(
        self,
        provider: str,
        api_key: str | None = None,
        model: str | None = None,
        *,
        base_url: str | None = None,
    ) -> PutLlmCredentialResult:
        """Register (or replace) this tenant's provider key.

        ``model`` overrides the model writes use; omitted, the deployment's
        model for the provider applies. The built-ins are ``gpt-6.2-sol`` for
        OpenAI and ``claude-haiku-4-5`` for Anthropic. Deployments can
        override either default. Read the resolved values with
        ``GET /v1/llm-credential/defaults``. ``base_url`` selects the provider
        API prefix. A new key with no URL uses the official provider endpoint.
        Registration and provider or endpoint changes require a fresh key;
        omit ``api_key`` to change only the model of the installed credential.
        A keyless change of provider or endpoint is refused with
        ``409 llm_credential.base_url_key_required``. The SDK raises
        ``InsecureTransport`` unless the connection to Brain uses HTTPS or loopback.
        """
        if not self._allows_provider_keys:
            raise InsecureTransport
        return PutLlmCredentialResult.from_dict(
            self._namespace_request(
                "PUT",
                "/v1/llm-credential",
                _compact(
                    {
                        "provider": provider,
                        "model": model,
                        "api_key": api_key,
                        "base_url": base_url,
                    }
                ),
                carries_key=True,
            )
        )

    def get_llm_credential(self) -> LlmCredential:
        """What is installed for this tenant.

        The fingerprint is the provider key's last four characters, verbatim,
        so it is a small amount of real key material and must be treated as
        sensitive rather than as an opaque identifier.
        """
        return LlmCredential.from_dict(
            self._namespace_request("GET", "/v1/llm-credential", idempotent=True)
        )

    def get_llm_credential_defaults(self) -> LlmProviderDefaults:
        """Read the deployment's default model for each provider before registering a key."""
        return LlmProviderDefaults.from_dict(
            self._namespace_request("GET", "/v1/llm-credential/defaults", idempotent=True)
        )

    def delete_llm_credential(self) -> LlmCredentialDeleted:
        """Remove this tenant's provider key.

        ``deleted: False`` means there was nothing there — which matters when
        the call is part of an incident response.
        """
        return LlmCredentialDeleted.from_dict(
            self._namespace_request("DELETE", "/v1/llm-credential", idempotent=True)
        )

    def verify_llm_credential(self) -> LlmCredentialCheck:
        """Re-check the key already stored.

        A key that worked at registration can be revoked or run out of credit
        later, where the first sign is otherwise an opaque upstream 401 on a
        write.
        """
        return LlmCredentialCheck.from_dict(
            self._namespace_request("POST", "/v1/llm-credential/verify", idempotent=True)
        )

    # --- change feed ------------------------------------------------------

    def subscribe(
        self,
        sessions: Optional[Sequence[int]] = None,
        kinds: Optional[Sequence[MemoryKind]] = None,
        memories: Optional[Sequence[str]] = None,
        include_history: bool = False,
        from_cursor: str | None = None,
        max_inflight: Optional[int] = None,
        *,
        last_event_id: str | None = None,
    ) -> Subscription:
        """Open the caller's change feed.

        Returns a :class:`Subscription` you iterate::

            with client.subscribe() as feed:
                for item in feed:
                    ...

        Unsubscribing is closing it — the edge tears the Brain-side
        subscription down when the response closes — so the context manager
        is the whole teardown, including on an exception.

        Pass the opaque :attr:`Subscription.last_event_id` as
        ``last_event_id`` when reconnecting. It takes precedence over the
        initial ``from_cursor``. The caller controls reconnects.
        """
        query = _compact(
            {
                # Comma-separated on the wire, so a feed subscription is one
                # readable URL that survives being pasted into a shell.
                "sessions": ",".join(str(s) for s in sessions) if sessions else None,
                "kinds": ",".join(kinds) if kinds else None,
                "memories": ",".join(memories) if memories else None,
                "include_history": include_history or None,
                "from_cursor": from_cursor,
                "max_inflight": max_inflight,
            }
        )
        return self._open_stream("GET", "/v1/subscribe", query, last_event_id=last_event_id)

    def _open_stream(
        self,
        method: str,
        path: str,
        query: Optional[Mapping[str, Any]],
        *,
        last_event_id: str | None = None,
    ) -> Subscription:
        """Open a streaming response rather than reading a body to completion.

        Separate from :meth:`_request_once` because the two differ in every
        way that matters: no retry, no body read, and no response timeout —
        a subscription is long-lived by definition, and its liveness signal
        is the edge's keep-alive comment rather than a deadline.
        """
        url = self._base + path + _query_string(query)
        headers = {
            **self._scope_headers,
            **_trace_headers(),
            "authorization": f"Bearer {self._api_key}",
            "accept": "text/event-stream",
        }
        if last_event_id is not None:
            headers["Last-Event-ID"] = last_event_id
        req = urllib.request.Request(url, method=method, headers=headers)  # noqa: S310
        try:
            resp = self._opener.open(req)
        except urllib.error.HTTPError as e:
            raise self._error_from(e) from None
        except urllib.error.URLError as e:
            raise BrainHttpError(0, "transport", f"subscribe to {url} failed: {e.reason}") from None
        except (TimeoutError, OSError) as e:
            raise BrainHttpError(0, "transport", f"subscribe to {url} failed: {e}") from None
        except ValueError as e:
            # `http.client` raises a bare `ValueError` for a header value
            # holding CR or LF, and it is not an `OSError`, so it slipped past
            # every arm above and reached the caller as a stdlib exception. An
            # api_key read from an env file with a trailing newline is the
            # ordinary way in. The Rust and TypeScript clients both surface
            # this condition as their own error type; this is the one path
            # where the documented "every failure is a BrainHttpError"
            # contract did not hold.
            raise BrainHttpError(0, "transport", f"subscribe to {url} failed: {e}") from None
        return Subscription(resp)

    # --- shared body builders ---------------------------------------------
    #
    # `create` and `supersede` send the same shape for statements and for
    # relations — a supersede IS a create, under an old id — so the body is
    # built once rather than twice in each pair.

    @staticmethod
    def _query_body(
        text: str,
        entity_anchor: Optional[str],
        kinds: Optional[Sequence[str]],
        predicates: Optional[Sequence[str]],
        sessions: Optional[Sequence[int]],
        time_range: Optional[Mapping[str, int]],
        as_of_record_time_unix_nanos: Optional[int],
        confidence_min: Optional[float],
        include_tombstoned: bool,
        include_superseded: bool,
        limit: Optional[int],
        retrievers: Optional[Sequence[str]],
        fusion: Optional[Mapping[str, float]],
    ) -> dict[str, Any]:
        return _compact(
            {
                "text": text,
                "entity_anchor": entity_anchor,
                "kinds": list(kinds) if kinds else None,
                "predicates": list(predicates) if predicates else None,
                "sessions": [_decimal_out(s, "sessions") for s in sessions] if sessions else None,
                "time_range": dict(time_range) if time_range else None,
                "as_of_record_time_unix_nanos": as_of_record_time_unix_nanos,
                "confidence_min": confidence_min,
                "include_tombstoned": include_tombstoned or None,
                "include_superseded": include_superseded or None,
                "limit": limit,
                "retrievers": list(retrievers) if retrievers else None,
                "fusion": dict(fusion) if fusion else None,
            }
        )

    @staticmethod
    def _statement_body(
        kind: str,
        subject: str,
        predicate: str,
        obj: Mapping[str, Any],
        confidence: float,
        event_at_unix_nanos: Optional[int],
        valid_from_unix_nanos: Optional[int],
        valid_to_unix_nanos: Optional[int],
        extractor_id: Optional[int],
        schema_version: Optional[int],
        session_id: Optional[int],
        evidence: Optional[Sequence[str]],
    ) -> dict[str, Any]:
        return _compact(
            {
                "kind": kind,
                "subject": subject,
                "predicate": predicate,
                "object": dict(obj),
                "confidence": confidence,
                "event_at_unix_nanos": event_at_unix_nanos,
                "valid_from_unix_nanos": valid_from_unix_nanos,
                "valid_to_unix_nanos": valid_to_unix_nanos,
                "extractor_id": extractor_id,
                "schema_version": schema_version,
                "session_id": None
                if session_id is None
                else _decimal_out(session_id, "session_id"),
                "evidence": list(evidence) if evidence else None,
            }
        )

    @staticmethod
    def _relation_body(
        relation_type: str,
        from_entity: str,
        to_entity: str,
        confidence: float,
        valid_from_unix_nanos: Optional[int],
        valid_to_unix_nanos: Optional[int],
        extractor_id: Optional[int],
        session_id: Optional[int],
        evidence: Optional[Sequence[str]],
        properties: Optional[str],
        definition: Optional[str],
    ) -> dict[str, Any]:
        return _compact(
            {
                "relation_type": relation_type,
                "definition": definition,
                "from_entity": from_entity,
                "to_entity": to_entity,
                "confidence": confidence,
                "valid_from_unix_nanos": valid_from_unix_nanos,
                "valid_to_unix_nanos": valid_to_unix_nanos,
                "extractor_id": extractor_id,
                "session_id": None
                if session_id is None
                else _decimal_out(session_id, "session_id"),
                "evidence": list(evidence) if evidence else None,
                "properties": properties,
            }
        )

    # --- transport --------------------------------------------------------

    def _namespace_request(
        self,
        method: str,
        path: str,
        body: Optional[dict[str, Any]] = None,
        idempotent: bool = False,
        *,
        carries_key: bool = False,
    ) -> dict[str, Any]:
        """:meth:`_request` for a namespace-level route: no ``X-Brain-Space``,
        whatever space the client names."""
        return self._request(
            method,
            path,
            body,
            idempotent,
            carries_key=carries_key,
            level=_RouteLevel.NAMESPACE,
        )

    def _request(
        self,
        method: str,
        path: str,
        body: Optional[dict[str, Any]] = None,
        idempotent: bool = False,
        query: Optional[Mapping[str, Any]] = None,
        *,
        carries_key: bool = False,
        level: _RouteLevel = _RouteLevel.SPACE,
    ) -> dict[str, Any]:
        """Retry overload and rate-limit refusals, and transient failures on idempotent verbs."""
        key = self._idempotency_key
        write = _http_write(method, path, body)
        if key is None and write:
            key = os.urandom(16).hex()
        trace_headers = _trace_headers()
        attempt = 1
        remaining = self._retry.max_total_wait
        while True:
            try:
                return self._request_once(
                    method,
                    path,
                    body,
                    query,
                    carries_key=carries_key,
                    level=level,
                    idempotency_key=key,
                    trace_headers=trace_headers,
                )
            except BrainHttpError as err:
                refused_before_execution = err.status == 429 or (
                    err.status == 503 and err.engine_code == "overloaded"
                )
                if (
                    (write and not key)
                    or not (idempotent or refused_before_execution)
                    or not self._retry.should_retry(attempt, err)
                ):
                    raise
                if refused_before_execution:
                    floor = err.retry_after
                    if floor is None:
                        floor = self._retry.backoff(attempt, None)
                    delay = overload_delay(floor, remaining)
                else:
                    delay = self._retry.sleep_delay(attempt, err.retry_after)
                if delay is None or delay > remaining:
                    raise
                remaining -= delay
                time.sleep(delay)
                attempt += 1

    def _request_once(
        self,
        method: str,
        path: str,
        body: Optional[dict[str, Any]],
        query: Optional[Mapping[str, Any]] = None,
        *,
        carries_key: bool = False,
        idempotency_key: str | None = None,
        trace_headers: dict[str, str] | None = None,
        level: _RouteLevel = _RouteLevel.SPACE,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        url = self._base + path + _query_string(query)
        data = json.dumps(body).encode() if body is not None else None
        headers = {**self._scope_for(level), "authorization": f"Bearer {self._api_key}"}
        if trace_headers is not None:
            headers.update(trace_headers)
        if idempotency_key is not None:
            headers["idempotency-key"] = idempotency_key
        if data is not None:
            headers["content-type"] = "application/json"
        # `__init__` rejects every scheme but http/https, which ruff cannot
        # see from this call site — hence the S310 suppression on the Request.
        req = urllib.request.Request(url, data=data, method=method, headers=headers)  # noqa: S310

        try:
            open_ = self._key_opener.open if carries_key else self._opener.open
            request_timeout = self._timeout if timeout is None else timeout
            with open_(req, timeout=request_timeout) as resp:
                response_data = resp.read()
                request_id = parse_request_id(resp.headers.get(REQUEST_ID_HEADER))
        except urllib.error.HTTPError as e:
            raise self._error_from(e) from None
        except urllib.error.URLError as e:
            raise BrainHttpError(0, "transport", f"request to {url} failed: {e.reason}") from None
        except (IncompleteRead, OSError) as e:
            # A body-read timeout (past the connect handled by URLError above) or
            # a low-level socket error surfaces as transport, never a native raise.
            raise BrainHttpError(0, "transport", f"request to {url} failed: {e}") from None
        except HTTPException as e:
            raise BrainHttpError(0, "protocol", f"invalid response from {url}: {e}") from e
        except ValueError as e:
            # `http.client` raises a bare `ValueError` for a header value
            # holding CR or LF, and it is not an `OSError`, so it slipped past
            # every arm above and reached the caller as a stdlib exception. An
            # api_key read from an env file with a trailing newline is the
            # ordinary way in. The Rust and TypeScript clients both surface
            # this condition as their own error type; this is the one path
            # where the documented "every failure is a BrainHttpError"
            # contract did not hold.
            raise BrainHttpError(0, "transport", f"request to {url} failed: {e}") from None

        payload = json.loads(response_data.decode()) if response_data else {}
        if not isinstance(payload, dict):
            raise TypeError("expected a JSON response object")
        if request_id is not None:
            payload["server_request_id"] = request_id
        return payload

    @staticmethod
    def _error_from(e: urllib.error.HTTPError) -> BrainHttpError:
        code, message = "http_error", f"HTTP {e.code}"
        field_errors: list[FieldError] = []
        engine_code: str | None = None
        payload = None
        try:
            payload = json.loads(e.read().decode())
            if isinstance(payload, dict):
                # The cloud gateway's RFC 9457 `application/problem+json`.
                problem_type = payload.get("type")
                code = payload.get("code") or (
                    problem_type.rsplit("/", 1)[-1] if isinstance(problem_type, str) else code
                )
                raw_engine_code = payload.get("engine_code")
                engine_code = raw_engine_code if isinstance(raw_engine_code, str) else None
                for key in ("detail", "title"):
                    if isinstance(payload.get(key), str):
                        message = payload[key]
                        break
                field_errors = _field_errors(payload.get("errors"))
                if field_errors:
                    # "one or more fields are invalid" says nothing; name the
                    # fields. Without this the same 422 that tells a TypeScript
                    # caller `email: must be valid` tells a Python one nothing.
                    message = "; ".join(f"{f.field}: {f.message}" for f in field_errors)
        except Exception:  # noqa: BLE001 - best-effort error body parse
            pass
        out = BrainHttpError(e.code, code, message, field_errors, engine_code)
        out.server_request_id = parse_request_id(e.headers.get(REQUEST_ID_HEADER))
        if isinstance(payload, dict):
            out.expected = payload.get("expected")
            out.actual = payload.get("actual")
            if "receipt" in payload:
                out.receipt = parse_receipt(payload["receipt"])
        # Attach a server Retry-After hint (integer seconds) for the retry
        # scheduler. Not part of the public {status, code, message} shape.
        out.retry_after = _parse_retry_after(e)
        return out


def _http_write(method: str, path: str, body: dict[str, Any] | None) -> bool:
    if method in ("GET", "HEAD"):
        return False
    if path == "/v1/entities/resolve":
        return body is not None and body.get("allow_create") is True
    return path not in {
        "/v1/recall",
        "/v1/plan",
        "/v1/reason",
        "/v1/schema/validate",
        "/v1/query/explain",
        "/v1/query/trace",
        "/v1/llm-credential/verify",
    } and not path.endswith("/traverse")


def _trace_headers() -> dict[str, str]:
    trace = current_context()
    if trace is None:
        return {}
    headers = {"traceparent": trace.traceparent}
    if trace.tracestate is not None:
        headers["tracestate"] = trace.tracestate
    return headers


class _RefuseRedirect(urllib.request.HTTPRedirectHandler):
    """Leaves every 3xx unfollowed, so it is raised as an ``HTTPError`` with its own status."""

    def redirect_request(self, *_args: object, **_kwargs: object) -> None:
        return None


class _SameOriginAuthRedirect(urllib.request.HTTPRedirectHandler):
    """Follows an http(s) redirect as urllib does, minus ``Authorization`` once the origin
    changes. A redirect to any other scheme is not followed: its 3xx is raised as an
    ``HTTPError`` with its own status."""

    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: IO[bytes],
        code: int,
        msg: str,
        headers: HTTPMessage,
        newurl: str,
    ) -> urllib.request.Request | None:
        if urllib.parse.urlsplit(newurl).scheme.lower() not in ("http", "https"):
            return None
        new = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new is not None:
            target = _origin(new.full_url)
            if target is None or target != _origin(req.full_url):
                new.remove_header("Authorization")
        return new


def _origin(url: str) -> tuple[str, str, int] | None:
    """``(scheme, host, port)`` with the scheme's default port filled in; ``None`` when the
    URL has no readable port, which is then treated as a different origin."""
    parsed = urllib.parse.urlsplit(url)
    scheme = parsed.scheme.lower()
    try:
        port = parsed.port
    except ValueError:
        return None
    if port is None:
        port = {"http": 80, "https": 443}.get(scheme, 0)
    return scheme, parsed.hostname or "", port


def _compact(d: dict[str, Any]) -> dict[str, Any]:
    """Drop ``None`` values so optional fields are omitted from the body."""
    return {k: v for k, v in d.items() if v is not None}


def _seg(value: str) -> str:
    """One path segment, percent-encoded.

    ``safe=""`` so that a ``/`` inside an id cannot open a second segment and
    silently address a different route.
    """
    return urllib.parse.quote(str(value), safe="")


def _query_string(query: Optional[Mapping[str, Any]]) -> str:
    """``?a=1&b=true`` for a filled query, else the empty string.

    ``None`` values are dropped rather than sent: every optional field on the
    edge's query structs is ``#[serde(default)]``, so an omitted param takes the
    edge's default while an explicit ``none`` would be a parse error. Booleans
    are lowercased — Python's ``True`` is not what serde reads back as ``bool``.
    """
    if not query:
        return ""
    pairs = [
        (k, "true" if v is True else "false" if v is False else str(v))
        for k, v in query.items()
        if v is not None
    ]
    return "?" + urllib.parse.urlencode(pairs) if pairs else ""


def _field_errors(raw: object) -> list[FieldError]:
    """The well-formed entries of an RFC 9457 ``errors[]``.

    An entry missing ``field`` or ``message`` is dropped rather than rendered
    as a half-empty ``": "`` line in the joined message.
    """
    if not isinstance(raw, list):
        return []
    out: list[FieldError] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        field, message = item.get("field"), item.get("message")
        if isinstance(field, str) and isinstance(message, str):
            code = item.get("code")
            out.append(FieldError(field, message, code if isinstance(code, str) else None))
    return out


def _parse_retry_after(e: urllib.error.HTTPError) -> Optional[float]:
    """A ``Retry-After`` header expressed as integer seconds, else ``None``
    (HTTP-date form is ignored, leaving the computed backoff in force)."""
    try:
        raw = e.headers.get("Retry-After") if e.headers is not None else None
        if raw is not None:
            return float(int(raw.strip()))
    except (ValueError, AttributeError):
        pass
    return None
