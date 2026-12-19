"""The asyncio client: connect, handshake, and serve the cognitive and
typed-graph verbs over a multiplexed asyncio connection.

:meth:`AsyncBrainClient.connect` opens a TCP connection, runs the handshake,
and returns a client bound to the session the server granted. The client sits
on an :class:`~brain_db_sdk.aio.mux.AsyncMuxConnection`, so every verb shares
one socket and many requests run in flight at once from many tasks. To add
retry, wrap a verb call in :func:`brain_db_sdk.aio.retry.with_retry`; forward the same call options on each attempt.

The verb surface is identical to :class:`~brain_db_sdk.client.BrainClient`'s,
method for method and signature for signature, with every verb a coroutine —
``tests/aio_parity`` fails the build if the two ever drift. The configuration
types are not copies either: :class:`~brain_db_sdk.client.Auth`,
:class:`~brain_db_sdk.client.ClientConfig` and
:class:`~brain_db_sdk.client.ConnectionInfo` carry no transport and are
imported from the synchronous module, so a credential or a connect timeout
means the same thing on both.

One connection belongs to one event loop. The loop is captured when the socket
opens and every later call checks it, because the failure mode otherwise is a
hang rather than an error — see
:meth:`~brain_db_sdk.aio.mux.AsyncMuxConnection._check_loop`.
"""

from __future__ import annotations

import asyncio
import time
from typing import TypeVar

from brain_db_sdk.client import (
    DEFAULT_DERIVED_WRITE_TIMEOUT,
    Auth,
    ClientConfig,
    ConnectionInfo,
    _decode_space_status,
    _SettlementWait,
    decode_pong,
    tls_context,
)
from brain_db_sdk.errors import BrainTimeout, ProtocolError
from brain_db_sdk.inspect_paging import InspectRead, InspectReadState
from brain_db_sdk.wire.envelope import (
    DEFAULT_CALL_OPTIONS,
    Answered,
    CallOptions,
    decode_response,
    encode_request,
)
from brain_db_sdk.wire.opcode import Opcode
from brain_db_sdk.wire.types import (
    AnswerShapeWire,
    AuthPayload,
    CancelStreamAck,
    CancelStreamRequest,
    ClaimView,
    EmbedCredentialDeleteRequest,
    EmbedCredentialDeleteResponse,
    EmbedCredentialGetRequest,
    EmbedCredentialGetResponse,
    EmbedCredentialPutRequest,
    EmbedCredentialPutResponse,
    EncodeRequest,
    EncodeResponse,
    EncodeVectorDirectRequest,
    EntityCreateRequest,
    EntityCreateResponse,
    EntityGetRequest,
    EntityGetResponse,
    EntityListItem,
    EntityListRequest,
    EntityListResponseFrame,
    EntityMergeRequest,
    EntityMergeResponse,
    EntityRenameRequest,
    EntityRenameResponse,
    EntityResolveRequest,
    EntityResolveResponse,
    EntityTombstoneRequest,
    EntityTombstoneResponse,
    EntityTypeListRequest,
    EntityTypeListResponseFrame,
    EntityUnmergeRequest,
    EntityUnmergeResponse,
    EntityUpdateRequest,
    EntityUpdateResponse,
    ExtractorListRequest,
    ExtractorListResponseFrame,
    ForgetRequest,
    ForgetResponse,
    GetCapabilitiesRequest,
    GetCapabilitiesResponse,
    GraphEdge,
    GraphFetchRequest,
    GraphFetchResponseFrame,
    GraphNode,
    HelloPayload,
    InferenceStep,
    InspectCollection,
    LinkRequest,
    LinkResponse,
    LlmCredentialDeleteRequest,
    LlmCredentialDeleteResponse,
    LlmCredentialGetRequest,
    LlmCredentialGetResponse,
    LlmCredentialPutRequest,
    LlmCredentialPutResponse,
    LlmCredentialVerifyRequest,
    LlmCredentialVerifyResponse,
    MaterializeProceduralRequest,
    MaterializeProceduralResponse,
    MemoryGetRequest,
    MemoryGetResponse,
    MemoryHistoryRequest,
    MemoryHistoryResponse,
    MemoryInspectRequest,
    MemoryInspectResponse,
    MemoryListRequest,
    MemoryListResponseFrame,
    MemoryRelatedRequest,
    MemoryRelatedResponse,
    MemoryResult,
    MemorySimilarRequest,
    MemorySimilarResponse,
    MemorySupersedeRequest,
    MemorySupersedeResponse,
    PingRequest,
    PlanRequest,
    PlanResponseFrame,
    PlanStep,
    PongResponse,
    QueryExplainRequest,
    QueryExplainResponse,
    QueryTraceRequest,
    QueryTraceResponse,
    ReasonRequest,
    ReasonResponseFrame,
    RecallAnswer,
    RecallRequest,
    RecallResponseFrame,
    ReceiptLookupRequest,
    ReceiptLookupResponse,
    ReextractRequest,
    ReextractResponse,
    RelationCreateRequest,
    RelationCreateResponse,
    RelationGetRequest,
    RelationGetResponse,
    RelationListFromRequest,
    RelationListFromResponseFrame,
    RelationListToRequest,
    RelationListToResponseFrame,
    RelationSupersedeRequest,
    RelationSupersedeResponse,
    RelationTombstoneRequest,
    RelationTombstoneResponse,
    RelationTraverseRequest,
    RelationTraverseResponseFrame,
    RelationView,
    RestoreRequest,
    RestoreResponse,
    SchemaDropRequest,
    SchemaDropResponse,
    SchemaGetRequest,
    SchemaGetResponse,
    SchemaListItem,
    SchemaListRequest,
    SchemaListResponseFrame,
    SchemaReplaceRequest,
    SchemaReplaceResponse,
    SchemaUploadRequest,
    SchemaUploadResponse,
    SchemaValidateRequest,
    SchemaValidateResponse,
    SessionCreateRequest,
    SessionCreateResponse,
    SessionDeleteRequest,
    SessionDeleteResponse,
    SessionGetRequest,
    SessionListRequest,
    SessionListResponse,
    SessionView,
    SpaceCreateRequest,
    SpaceCreateResponse,
    SpaceDeleteRequest,
    SpaceDeleteResponse,
    SpaceListRequest,
    SpaceListResponse,
    SpaceStateRequest,
    SpaceStateResponse,
    SpaceStatusRequest,
    SpaceStatusResponse,
    StatementCreateRequest,
    StatementCreateResponse,
    StatementGetRequest,
    StatementGetResponse,
    StatementHistoryRequest,
    StatementHistoryResponseFrame,
    StatementListRequest,
    StatementListResponseFrame,
    StatementResolveConflictRequest,
    StatementResolveConflictResponse,
    StatementRetierRequest,
    StatementRetierResponse,
    StatementRetractRequest,
    StatementRetractResponse,
    StatementSupersedeRequest,
    StatementSupersedeResponse,
    StatementTombstoneRequest,
    StatementTombstoneResponse,
    StatementView,
    StatementVoidRequest,
    StatementVoidResponse,
    SubscribeRequest,
    TraversalPathWire,
    TxnAbortRequest,
    TxnAbortResponse,
    TxnBeginRequest,
    TxnBeginResponse,
    TxnCommitRequest,
    TxnCommitResponse,
    UnlinkRequest,
    UnlinkResponse,
    WaitMode,
    _WirePayload,
    decode_payload,
    encode_payload,
)

from .mux import AsyncMuxConnection, AsyncSubscription

# `type[_T]` on the decode helpers below: the response type a caller passes in
# is the type that comes back, which an un-annotated parameter could not say.
_T = TypeVar("_T")
# Stands in for `typing.Self`, which is 3.11+; requires-python here is >=3.10.
_SelfAsyncClient = TypeVar("_SelfAsyncClient", bound="AsyncBrainClient")


class AsyncBrainClient:
    """A connected, handshaken Brain client over a multiplexed asyncio
    connection.

    Verbs are served on an :class:`~brain_db_sdk.aio.mux.AsyncMuxConnection`,
    whose background reader task demultiplexes responses by ``stream_id`` — so
    a single client serves many requests in flight at once from many tasks on
    one socket. Issue them with ``asyncio.gather`` or independent tasks; there
    is no pool to size and no thread to block.

    The client is bound to the event loop it was opened on. Sharing one across
    loops is refused rather than silently hung; see
    :meth:`~brain_db_sdk.aio.mux.AsyncMuxConnection._check_loop`.
    """

    def __init__(
        self,
        conn: AsyncMuxConnection,
        connection: ConnectionInfo,
        derived_write_timeout: float | None = DEFAULT_DERIVED_WRITE_TIMEOUT,
    ) -> None:
        self._conn = conn
        self._connection = connection
        self._derived_write_timeout = derived_write_timeout

    @classmethod
    async def connect(
        cls,
        host: str,
        port: int,
        auth: Auth,
    ) -> AsyncBrainClient:
        """Connect to ``host:port`` with the given credential and default
        transport settings, run the handshake, and return the bound client. The
        credential is mandatory — the server resolves the connection's identity
        from it. For full control over the configuration, use
        :meth:`connect_with`."""
        return await cls.connect_with(host, port, ClientConfig(auth=auth))

    @classmethod
    async def connect_with(
        cls,
        host: str,
        port: int,
        config: ClientConfig,
    ) -> AsyncBrainClient:
        """Connect to ``host:port`` with an explicit configuration, run the
        handshake, and return the bound client."""
        hello = HelloPayload(
            client_id=config.client_id,
            protocol_version=1,
            capabilities=config.capabilities,
        )
        auth = AuthPayload(
            method=config.auth.method,
            credentials=config.auth.credentials,
        )
        conn, outcome = await AsyncMuxConnection.connect(
            host,
            port,
            hello,
            auth,
            connect_timeout=config.connect_timeout,
            request_timeout=config.request_timeout,
            retry=config.retry,
            ssl_context=tls_context(config),
            server_name=config.tls_server_name or host,
        )
        connection = ConnectionInfo.from_handshake(outcome)
        return cls(conn, connection, config.derived_write_timeout)

    @property
    def connection(self) -> ConnectionInfo:
        """The negotiated connection."""
        return self._connection

    @property
    def space_id(self) -> bytes:
        """The space id (derived 16-byte storage id) this connection acts as."""
        return self._connection.space_id

    @property
    def namespace(self) -> str:
        """The owning tenant the server bound this connection to (server-derived
        from auth). Empty when the connection resolves to the reserved ``brain``
        system namespace. Read-only — the client never sends a namespace."""
        return self._connection.namespace

    @property
    def is_closed(self) -> bool:
        """Whether this connection is dead and should be replaced."""
        return self._conn.is_closed()

    async def encode(
        self, request: EncodeRequest, options: CallOptions = DEFAULT_CALL_OPTIONS
    ) -> Answered[EncodeResponse]:
        """Store an utterance and its optional structured source context (ENCODE).
        The server owns the embedding, kind classification, salience, and edge extraction.
        The receipt value carries the Brain-assigned ``ingested_at`` clock.

        The acknowledgement means the write is durable and its memory is readable
        by text at once. Its meaning (vector similarity), similarity and temporal
        links, and extracted facts follow: ``pending_stages`` lists that work and
        ``processing_lag`` counts the space's memories still queued for it. To read
        the write fully settled, send it with ``WaitMode.DERIVED``, wait until
        SPACE_STATUS ``settled_through_lsn`` reaches the acknowledged ``lsn``
        (``wait_settled``), or follow its stages on SUBSCRIBE.

        A space whose processing lag stays above its budget refuses the write with
        ``Overloaded`` and ``retry_after_ms``. A write carrying an idempotency key
        is retried no sooner than that hint, within the retry budget.

        A request built with ``WaitMode.DERIVED`` blocks on the asynchronous
        half of the write and runs under ``derived_write_timeout`` instead of
        the flat ``request_timeout``; see :meth:`_encode_timeout`."""
        return await self._conn.request_unary(
            Opcode.ENCODE_REQ,
            Opcode.ENCODE_RESP,
            EncodeResponse,
            request,
            options,
            timeout=self._encode_timeout(request),
        )

    async def encode_vector_direct(
        self, request: EncodeVectorDirectRequest, options: CallOptions = DEFAULT_CALL_OPTIONS
    ) -> Answered[EncodeResponse]:
        """Write a pre-computed embedding with optional structured source context.
        ENCODE_VECTOR_DIRECT carries the vector in the trailing f32 section.
        The receipt value carries the Brain-assigned ``ingested_at`` clock."""
        return await self._unary(
            Opcode.ENCODE_VECTOR_DIRECT_REQ,
            Opcode.ENCODE_VECTOR_DIRECT_RESP,
            EncodeResponse,
            request,
            options,
        )

    async def recall(
        self, request: RecallRequest, options: CallOptions = DEFAULT_CALL_OPTIONS
    ) -> Answered[RecallAnswer]:
        """Retrieve the memory for a cue. RECALL streams one or more
        ``RECALL_RESP`` frames terminated by EOS; this drains them into one
        :class:`RecallAnswer`.

        The shape and the claims are decided by a cell-index lookup before
        retrieval runs, so every frame of one recall carries them identically
        and taking the last frame's is taking them all. ``memories`` is
        concatenated across every frame in order. Each hit carries its
        ``ingested_at`` clock and may carry source ``created_at`` and a
        ``promoted_assertion`` with time. Use :meth:`recall_frames`
        for the raw streamed frames (cumulative counts,
        ``estimated_remaining``, the empty reason).
        """
        answer = await self.recall_frames(request, options)
        frames = answer.value
        memories: list[MemoryResult] = []
        # A server that sent nothing said nothing about the shape, and
        # ``PASSAGES`` is what an undeclared want resolves to.
        shape = AnswerShapeWire.PASSAGES
        claims: list[ClaimView] = []
        for frame in frames:
            shape = frame.shape
            claims = frame.claims
            memories.extend(frame.memories)
        return answer.with_value(
            RecallAnswer(
                shape=shape,
                claims=claims,
                memories=memories,
                event_result=frames[-1].event_result if frames else None,
                settled_through_lsn=frames[-1].settled_through_lsn if frames else 0,
                accepted_write_lsn=frames[-1].accepted_write_lsn if frames else 0,
                premise=next(
                    (frame.premise for frame in reversed(frames) if frame.premise is not None), None
                ),
            )
        )

    async def recall_frames(
        self, request: RecallRequest, options: CallOptions = DEFAULT_CALL_OPTIONS
    ) -> Answered[list[RecallResponseFrame]]:
        """Retrieve memories by cue, returning each decoded ``RECALL_RESP``
        frame as streamed (preserving ``is_final`` / ``cumulative_count`` /
        ``estimated_remaining``). The last frame carries the EOS flag."""
        return await self._streamed(
            Opcode.RECALL_REQ, Opcode.RECALL_RESP, RecallResponseFrame, request, options
        )

    async def forget(
        self, request: ForgetRequest, options: CallOptions = DEFAULT_CALL_OPTIONS
    ) -> Answered[ForgetResponse]:
        """Forget a memory (soft tombstone or hard zeroing, per the request)."""
        return await self._conn.request_unary(
            Opcode.FORGET_REQ, Opcode.FORGET_RESP, ForgetResponse, request, options
        )

    async def memory_list(
        self, request: MemoryListRequest, options: CallOptions = DEFAULT_CALL_OPTIONS
    ) -> Answered[MemoryListResponseFrame]:
        """Read one page with MEMORY_LIST.

        Pass the returned ``next_cursor`` with the same filters to continue.
        A nonempty cursor can accompany an empty page.
        """
        return await self._unary(
            Opcode.MEMORY_LIST_REQ,
            Opcode.MEMORY_LIST_RESP,
            MemoryListResponseFrame,
            request,
            options,
        )

    async def memory_get(
        self, request: MemoryGetRequest, options: CallOptions = DEFAULT_CALL_OPTIONS
    ) -> Answered[MemoryGetResponse]:
        """Read canonical memory detail and its durable pipeline."""
        return await self._unary(
            Opcode.MEMORY_GET_REQ, Opcode.MEMORY_GET_RESP, MemoryGetResponse, request, options
        )

    async def memory_inspect(
        self, request: MemoryInspectRequest, options: CallOptions = DEFAULT_CALL_OPTIONS
    ) -> Answered[MemoryInspectResponse]:
        """Inspect one memory (MEMORY_INSPECT): its text, the per-stage record
        of what the write built, and bounded anatomy sections — links,
        statements, entities, relations, questions, keywords, indexing and
        exchange. Set ``request.trace`` to request source context, bounded
        assertion rows, and their receipt.

        An id that does not exist under the caller's scope is refused with
        ``MemoryNotFound`` in the ``NotFound`` category, like every other read
        — not reported as a success carrying a flag. A memory that exists but
        whose bundle has not been written yet is a different answer and stays
        one: a normal response with an empty ``artifact``."""
        return await self._unary(
            Opcode.MEMORY_INSPECT_REQ,
            Opcode.MEMORY_INSPECT_RESP,
            MemoryInspectResponse,
            request,
            options,
        )

    async def memory_inspect_all(
        self,
        request: MemoryInspectRequest,
        options: CallOptions = DEFAULT_CALL_OPTIONS,
        *,
        collections: tuple[InspectCollection, ...] = ("assertions",),
    ) -> InspectRead:
        """Read all rows of the selected collections from their first pages."""
        read = InspectReadState(request, collections)
        page = read.request
        while page is not None:
            page = read.accept((await self.memory_inspect(page, options)).value)
        return read.result()

    async def memory_similar(
        self, request: MemorySimilarRequest, options: CallOptions = DEFAULT_CALL_OPTIONS
    ) -> Answered[MemorySimilarResponse]:
        """Search for similar memories using a stored embedding."""
        return await self._unary(
            Opcode.MEMORY_SIMILAR_REQ,
            Opcode.MEMORY_SIMILAR_RESP,
            MemorySimilarResponse,
            request,
            options,
        )

    async def memory_history(
        self, request: MemoryHistoryRequest, options: CallOptions = DEFAULT_CALL_OPTIONS
    ) -> Answered[MemoryHistoryResponse]:
        """Read a page of durable memory history."""
        return await self._unary(
            Opcode.MEMORY_HISTORY_REQ,
            Opcode.MEMORY_HISTORY_RESP,
            MemoryHistoryResponse,
            request,
            options,
        )

    async def memory_related(
        self, request: MemoryRelatedRequest, options: CallOptions = DEFAULT_CALL_OPTIONS
    ) -> Answered[MemoryRelatedResponse]:
        """Read grouped related memories."""
        return await self._unary(
            Opcode.MEMORY_RELATED_REQ,
            Opcode.MEMORY_RELATED_RESP,
            MemoryRelatedResponse,
            request,
            options,
        )

    async def memory_supersede(
        self, request: MemorySupersedeRequest, options: CallOptions = DEFAULT_CALL_OPTIONS
    ) -> Answered[MemorySupersedeResponse]:
        """Replace a memory and mark it superseded."""
        return await self._unary(
            Opcode.MEMORY_SUPERSEDE_REQ,
            Opcode.MEMORY_SUPERSEDE_RESP,
            MemorySupersedeResponse,
            request,
            options,
        )

    async def restore(
        self, request: RestoreRequest, options: CallOptions = DEFAULT_CALL_OPTIONS
    ) -> Answered[RestoreResponse]:
        """Restore a soft-forgotten memory."""
        return await self._unary(
            Opcode.RESTORE_REQ,
            Opcode.RESTORE_RESP,
            RestoreResponse,
            request,
            options,
        )

    async def reextract(
        self, request: ReextractRequest, options: CallOptions = DEFAULT_CALL_OPTIONS
    ) -> Answered[ReextractResponse]:
        """Queue extraction for one memory."""
        return await self._unary(
            Opcode.REEXTRACT_REQ,
            Opcode.REEXTRACT_RESP,
            ReextractResponse,
            request,
            options,
        )

    async def graph_fetch(
        self, request: GraphFetchRequest, options: CallOptions = DEFAULT_CALL_OPTIONS
    ) -> Answered[tuple[list[GraphNode], list[GraphEdge]]]:
        """Export the caller's typed graph (GRAPH_FETCH), flattening every
        streamed frame's nodes + edges into two ordered lists. Nodes/edges may
        repeat across pages (completeness, not disjointness) — dedup by id if
        needed. For the raw streamed frames (cursors, ``is_final``), use
        :meth:`graph_fetch_frames`."""
        nodes: list[GraphNode] = []
        edges: list[GraphEdge] = []
        answer = await self.graph_fetch_frames(request, options)
        for frame in answer.value:
            nodes.extend(frame.nodes)
            edges.extend(frame.edges)
        return answer.with_value((nodes, edges))

    async def graph_fetch_frames(
        self, request: GraphFetchRequest, options: CallOptions = DEFAULT_CALL_OPTIONS
    ) -> Answered[list[GraphFetchResponseFrame]]:
        """Export the typed graph, returning each decoded GRAPH_FETCH_RESP frame
        as streamed (preserving ``next_cursor`` / ``is_final``)."""
        return await self._streamed(
            Opcode.GRAPH_FETCH_REQ,
            Opcode.GRAPH_FETCH_RESP,
            GraphFetchResponseFrame,
            request,
            options,
        )

    async def create_entity(
        self, request: EntityCreateRequest, options: CallOptions = DEFAULT_CALL_OPTIONS
    ) -> Answered[EntityCreateResponse]:
        """Create a typed entity (ENTITY_CREATE).

        Idempotent by name: creating an entity whose name matches an existing
        one returns the existing ``entity_id`` rather than a conflict. The
        space must have been created with :meth:`create_space` first."""
        return await self._unary(
            Opcode.ENTITY_CREATE_REQ,
            Opcode.ENTITY_CREATE_RESP,
            EntityCreateResponse,
            request,
            options,
        )

    async def create_statement(
        self, request: StatementCreateRequest, options: CallOptions = DEFAULT_CALL_OPTIONS
    ) -> Answered[StatementCreateResponse]:
        """Create a statement (STATEMENT_CREATE). The response reports any
        auto-superseded prior statement and the supersession chain root.

        On a created space the statement is a claim: its ``evidence`` names 1-8
        distinct memory ids active in the caller's space."""
        return await self._unary(
            Opcode.STATEMENT_CREATE_REQ,
            Opcode.STATEMENT_CREATE_RESP,
            StatementCreateResponse,
            request,
            options,
        )

    async def update_entity(
        self, request: EntityUpdateRequest, options: CallOptions = DEFAULT_CALL_OPTIONS
    ) -> Answered[EntityUpdateResponse]:
        """Replace an entity's name, aliases, and attributes (ENTITY_UPDATE).

        A created space refuses this operation with ``EXACT_SPACE_UNSUPPORTED``
        (``0x004E``). See
        :func:`~brain_db_sdk.errors.is_unsupported_on_exact_space`."""
        return await self._unary(
            Opcode.ENTITY_UPDATE_REQ,
            Opcode.ENTITY_UPDATE_RESP,
            EntityUpdateResponse,
            request,
            options,
        )

    async def rename_entity(
        self, request: EntityRenameRequest, options: CallOptions = DEFAULT_CALL_OPTIONS
    ) -> Answered[EntityRenameResponse]:
        """Rename an entity, optionally keeping the old name as an alias
        (ENTITY_RENAME).

        A created space refuses this operation with ``EXACT_SPACE_UNSUPPORTED``
        (``0x004E``). See
        :func:`~brain_db_sdk.errors.is_unsupported_on_exact_space`."""
        return await self._unary(
            Opcode.ENTITY_RENAME_REQ,
            Opcode.ENTITY_RENAME_RESP,
            EntityRenameResponse,
            request,
            options,
        )

    async def merge_entities(
        self, request: EntityMergeRequest, options: CallOptions = DEFAULT_CALL_OPTIONS
    ) -> Answered[EntityMergeResponse]:
        """Merge two entities that are the same real-world thing (ENTITY_MERGE).
        Reversible within the returned grace window via :meth:`unmerge_entity`.

        A created space refuses this operation with ``EXACT_SPACE_UNSUPPORTED``
        (``0x004E``). See
        :func:`~brain_db_sdk.errors.is_unsupported_on_exact_space`."""
        return await self._unary(
            Opcode.ENTITY_MERGE_REQ, Opcode.ENTITY_MERGE_RESP, EntityMergeResponse, request, options
        )

    async def unmerge_entity(
        self, request: EntityUnmergeRequest, options: CallOptions = DEFAULT_CALL_OPTIONS
    ) -> Answered[EntityUnmergeResponse]:
        """Undo a merge within its grace window (ENTITY_UNMERGE).

        A created space refuses this operation with ``EXACT_SPACE_UNSUPPORTED``
        (``0x004E``). See
        :func:`~brain_db_sdk.errors.is_unsupported_on_exact_space`."""
        return await self._unary(
            Opcode.ENTITY_UNMERGE_REQ,
            Opcode.ENTITY_UNMERGE_RESP,
            EntityUnmergeResponse,
            request,
            options,
        )

    async def tombstone_entity(
        self, request: EntityTombstoneRequest, options: CallOptions = DEFAULT_CALL_OPTIONS
    ) -> Answered[EntityTombstoneResponse]:
        """Retire an entity with an audit reason (ENTITY_TOMBSTONE). Soft: the
        row survives but drops out of resolution and traversal.

        A created space refuses this operation with ``EXACT_SPACE_UNSUPPORTED``
        (``0x004E``). See
        :func:`~brain_db_sdk.errors.is_unsupported_on_exact_space`."""
        return await self._unary(
            Opcode.ENTITY_TOMBSTONE_REQ,
            Opcode.ENTITY_TOMBSTONE_RESP,
            EntityTombstoneResponse,
            request,
            options,
        )

    async def supersede_statement(
        self, request: StatementSupersedeRequest, options: CallOptions = DEFAULT_CALL_OPTIONS
    ) -> Answered[StatementSupersedeResponse]:
        """Replace a statement with a revised one (STATEMENT_SUPERSEDE), keeping
        both on the same chain so history is preserved.

        A created space refuses this operation with ``EXACT_SPACE_UNSUPPORTED``
        (``0x004E``). See
        :func:`~brain_db_sdk.errors.is_unsupported_on_exact_space`."""
        return await self._unary(
            Opcode.STATEMENT_SUPERSEDE_REQ,
            Opcode.STATEMENT_SUPERSEDE_RESP,
            StatementSupersedeResponse,
            request,
            options,
        )

    async def tombstone_statement(
        self, request: StatementTombstoneRequest, options: CallOptions = DEFAULT_CALL_OPTIONS
    ) -> Answered[StatementTombstoneResponse]:
        """Retire a statement with a coded reason (STATEMENT_TOMBSTONE). Soft and
        recoverable.

        A created space refuses this operation with ``EXACT_SPACE_UNSUPPORTED``
        (``0x004E``). See
        :func:`~brain_db_sdk.errors.is_unsupported_on_exact_space`."""
        return await self._unary(
            Opcode.STATEMENT_TOMBSTONE_REQ,
            Opcode.STATEMENT_TOMBSTONE_RESP,
            StatementTombstoneResponse,
            request,
            options,
        )

    async def retract_statement(
        self, request: StatementRetractRequest, options: CallOptions = DEFAULT_CALL_OPTIONS
    ) -> Answered[StatementRetractResponse]:
        """Assert a statement was wrong (STATEMENT_RETRACT). Unlike a tombstone,
        retraction schedules a hard-zero so a genuine mistake gets scrubbed.

        A created space refuses this operation with ``EXACT_SPACE_UNSUPPORTED``
        (``0x004E``). See
        :func:`~brain_db_sdk.errors.is_unsupported_on_exact_space`. To correct a
        claim on a space, write a new memory or create a new statement."""
        return await self._unary(
            Opcode.STATEMENT_RETRACT_REQ,
            Opcode.STATEMENT_RETRACT_RESP,
            StatementRetractResponse,
            request,
            options,
        )

    async def resolve_statement_conflict(
        self, request: StatementResolveConflictRequest, options: CallOptions = DEFAULT_CALL_OPTIONS
    ) -> Answered[StatementResolveConflictResponse]:
        """Close a contested cell in favour of one claim
        (STATEMENT_RESOLVE_CONFLICT). Every other claim contesting the cell is
        superseded by the survivor and the survivor returns to current; the
        cell is read from the survivor's own row, so naming a claim in one
        cell cannot close another. Requires ``RESOLVE`` and a trust tier at
        least the highest present in the contest — defeating a Curated claim
        needs Curated, whichever side of the contest it sits on.

        A created space refuses this operation with ``EXACT_SPACE_UNSUPPORTED``
        (``0x004E``). See
        :func:`~brain_db_sdk.errors.is_unsupported_on_exact_space`. To correct a
        claim on a space, write a new memory or create a new statement."""
        return await self._unary(
            Opcode.STATEMENT_RESOLVE_CONFLICT_REQ,
            Opcode.STATEMENT_RESOLVE_CONFLICT_RESP,
            StatementResolveConflictResponse,
            request,
            options,
        )

    async def void_statement(
        self, request: StatementVoidRequest, options: CallOptions = DEFAULT_CALL_OPTIONS
    ) -> Answered[StatementVoidResponse]:
        """Record that a claim's interval was never valid (STATEMENT_VOID).
        "Was never true", not "stopped being true": the interval is excluded
        from every world-time read rather than ended, and every ``valid_to``
        the voided claim set is handed back to the rows it displaced. Strictly
        more destructive than a supersede, so it carries the same gate —
        ``RESOLVE`` plus the highest tier in the cell, the displaced claims
        included.

        A created space refuses this operation with ``EXACT_SPACE_UNSUPPORTED``
        (``0x004E``). See
        :func:`~brain_db_sdk.errors.is_unsupported_on_exact_space`. To correct a
        claim on a space, write a new memory or create a new statement."""
        return await self._unary(
            Opcode.STATEMENT_VOID_REQ,
            Opcode.STATEMENT_VOID_RESP,
            StatementVoidResponse,
            request,
            options,
        )

    async def retier_statement(
        self, request: StatementRetierRequest, options: CallOptions = DEFAULT_CALL_OPTIONS
    ) -> Answered[StatementRetierResponse]:
        """Change a claim's provenance tier (STATEMENT_RETIER). A tier is
        immutable after write, so this is the only way one moves — otherwise a
        later write becomes an upgrade path. A writer may lower a tier and
        never raise one above its own ceiling, and the gate is ``RESOLVE``
        rather than ``ADMIN``: a key that mints keys is not the same authority
        as one that may defeat a curated claim.

        A created space refuses this operation with ``EXACT_SPACE_UNSUPPORTED``
        (``0x004E``). See
        :func:`~brain_db_sdk.errors.is_unsupported_on_exact_space`. To correct a
        claim on a space, write a new memory or create a new statement."""
        return await self._unary(
            Opcode.STATEMENT_RETIER_REQ,
            Opcode.STATEMENT_RETIER_RESP,
            StatementRetierResponse,
            request,
            options,
        )

    async def statement_history(
        self, request: StatementHistoryRequest, options: CallOptions = DEFAULT_CALL_OPTIONS
    ) -> Answered[list[StatementView]]:
        """Walk a claim's full version chain (STATEMENT_HISTORY), flattening
        every streamed frame's ``items``. For the raw frames, use
        :meth:`statement_history_frames`."""
        items: list[StatementView] = []
        answer = await self.statement_history_frames(request, options)
        for frame in answer.value:
            items.extend(frame.items)
        return answer.with_value(items)

    async def statement_history_frames(
        self, request: StatementHistoryRequest, options: CallOptions = DEFAULT_CALL_OPTIONS
    ) -> Answered[list[StatementHistoryResponseFrame]]:
        """Walk a claim's version chain, returning each decoded STATEMENT_HISTORY
        frame (with ``total_versions`` / ``is_final``)."""
        return await self._streamed(
            Opcode.STATEMENT_HISTORY_REQ,
            Opcode.STATEMENT_HISTORY_RESP,
            StatementHistoryResponseFrame,
            request,
            options,
        )

    async def create_relation(
        self, request: RelationCreateRequest, options: CallOptions = DEFAULT_CALL_OPTIONS
    ) -> Answered[RelationCreateResponse]:
        """Create a relation between two entities (RELATION_CREATE).

        ``evidence`` must name 1-8 memory ids active in the caller's space
        (``EvidenceRef.inline`` of :func:`~brain_db_sdk.memory_id_bytes` ids).
        A non-empty ``properties_blob`` on a created space returns
        ``EXACT_SPACE_UNSUPPORTED`` (``0x004E``)."""
        return await self._unary(
            Opcode.RELATION_CREATE_REQ,
            Opcode.RELATION_CREATE_RESP,
            RelationCreateResponse,
            request,
            options,
        )

    async def get_relation(
        self, request: RelationGetRequest, options: CallOptions = DEFAULT_CALL_OPTIONS
    ) -> Answered[RelationGetResponse]:
        """Fetch one relation by id (RELATION_GET). ``follow_supersession``
        returns the current chain head when the id has been superseded."""
        return await self._unary(
            Opcode.RELATION_GET_REQ, Opcode.RELATION_GET_RESP, RelationGetResponse, request, options
        )

    async def supersede_relation(
        self, request: RelationSupersedeRequest, options: CallOptions = DEFAULT_CALL_OPTIONS
    ) -> Answered[RelationSupersedeResponse]:
        """Revise a relation, keeping both on one chain (RELATION_SUPERSEDE).

        A created space refuses this operation with ``EXACT_SPACE_UNSUPPORTED``
        (``0x004E``). See
        :func:`~brain_db_sdk.errors.is_unsupported_on_exact_space`."""
        return await self._unary(
            Opcode.RELATION_SUPERSEDE_REQ,
            Opcode.RELATION_SUPERSEDE_RESP,
            RelationSupersedeResponse,
            request,
            options,
        )

    async def tombstone_relation(
        self, request: RelationTombstoneRequest, options: CallOptions = DEFAULT_CALL_OPTIONS
    ) -> Answered[RelationTombstoneResponse]:
        """Soft-retire a relation with a reason (RELATION_TOMBSTONE).

        A created space refuses this operation with ``EXACT_SPACE_UNSUPPORTED``
        (``0x004E``). See
        :func:`~brain_db_sdk.errors.is_unsupported_on_exact_space`."""
        return await self._unary(
            Opcode.RELATION_TOMBSTONE_REQ,
            Opcode.RELATION_TOMBSTONE_RESP,
            RelationTombstoneResponse,
            request,
            options,
        )

    async def traverse_relations(
        self, request: RelationTraverseRequest, options: CallOptions = DEFAULT_CALL_OPTIONS
    ) -> Answered[list[TraversalPathWire]]:
        """Multi-hop walk of the relation graph from an entity
        (RELATION_TRAVERSE), flattening every streamed frame's ``paths`` into
        one ordered list. For the raw frames (with ``truncated`` /
        ``total_paths``), use :meth:`traverse_relations_frames`."""
        paths: list[TraversalPathWire] = []
        answer = await self.traverse_relations_frames(request, options)
        for frame in answer.value:
            paths.extend(frame.paths)
        return answer.with_value(paths)

    async def traverse_relations_frames(
        self, request: RelationTraverseRequest, options: CallOptions = DEFAULT_CALL_OPTIONS
    ) -> Answered[list[RelationTraverseResponseFrame]]:
        """Traverse the relation graph, returning each decoded
        RELATION_TRAVERSE_RESP frame."""
        return await self._streamed(
            Opcode.RELATION_TRAVERSE_REQ,
            Opcode.RELATION_TRAVERSE_RESP,
            RelationTraverseResponseFrame,
            request,
            options,
        )

    async def upload_schema(
        self, request: SchemaUploadRequest, options: CallOptions = DEFAULT_CALL_OPTIONS
    ) -> Answered[SchemaUploadResponse]:
        """Upload a schema document (SCHEMA_UPLOAD). With ``dry_run`` set the
        server validates without applying; the response carries any validation
        errors."""
        return await self._unary(
            Opcode.SCHEMA_UPLOAD_REQ,
            Opcode.SCHEMA_UPLOAD_RESP,
            SchemaUploadResponse,
            request,
            options,
        )

    async def query_explain(
        self, request: QueryExplainRequest, options: CallOptions = DEFAULT_CALL_OPTIONS
    ) -> Answered[QueryExplainResponse]:
        """Return a query's plan without running it (QUERY_EXPLAIN)."""
        return await self._unary(
            Opcode.QUERY_EXPLAIN_REQ,
            Opcode.QUERY_EXPLAIN_RESP,
            QueryExplainResponse,
            request,
            options,
        )

    async def query_trace(
        self, request: QueryTraceRequest, options: CallOptions = DEFAULT_CALL_OPTIONS
    ) -> Answered[QueryTraceResponse]:
        """Run a query and return its per-stage execution trace (QUERY_TRACE)."""
        return await self._unary(
            Opcode.QUERY_TRACE_REQ, Opcode.QUERY_TRACE_RESP, QueryTraceResponse, request, options
        )

    async def materialize_procedural(
        self, request: MaterializeProceduralRequest, options: CallOptions = DEFAULT_CALL_OPTIONS
    ) -> Answered[MaterializeProceduralResponse]:
        """Materialize a procedural-memory system block (MATERIALIZE_PROCEDURAL)."""
        return await self._unary(
            Opcode.MATERIALIZE_PROCEDURAL_REQ,
            Opcode.MATERIALIZE_PROCEDURAL_RESP,
            MaterializeProceduralResponse,
            request,
            options,
        )

    async def create_space(
        self, request: SpaceCreateRequest, options: CallOptions = DEFAULT_CALL_OPTIONS
    ) -> Answered[SpaceCreateResponse]:
        """Create the caller's effective space (SPACE_CREATE), and its
        namespace when that is new. Every read and write in a space requires
        this first: a space that was never created is refused with
        InvalidArgument (``0x0040``) "space not found"; see
        :func:`~brain_db_sdk.errors.is_space_not_found`. Idempotent: a create
        for an existing space returns the existing row with
        ``created=False``."""
        return await self._unary(
            Opcode.SPACE_CREATE_REQ, Opcode.SPACE_CREATE_RESP, SpaceCreateResponse, request, options
        )

    async def list_spaces(
        self, request: SpaceListRequest, options: CallOptions = DEFAULT_CALL_OPTIONS
    ) -> Answered[SpaceListResponse]:
        """List the caller's namespace's spaces (SPACE_LIST). ``limit == 0``
        means no cap; ``cross_shard_complete`` is False when the listing covers
        only the caller-shard's spaces."""
        return await self._unary(
            Opcode.SPACE_LIST_REQ, Opcode.SPACE_LIST_RESP, SpaceListResponse, request, options
        )

    async def delete_space(
        self, request: SpaceDeleteRequest, options: CallOptions = DEFAULT_CALL_OPTIONS
    ) -> Answered[SpaceDeleteResponse]:
        """GDPR-erase the caller's effective space (SPACE_DELETE): every row
        under ``(namespace, space)``, hard and immediate."""
        return await self._unary(
            Opcode.SPACE_DELETE_REQ, Opcode.SPACE_DELETE_RESP, SpaceDeleteResponse, request, options
        )

    async def space_state(
        self, request: SpaceStateRequest, options: CallOptions = DEFAULT_CALL_OPTIONS
    ) -> Answered[SpaceStateResponse]:
        """Read the caller's effective space's live counts and stored bytes
        (SPACE_STATE); a statistic the engine cannot report exactly is unknown
        with a reason, never zero."""
        return await self._unary(
            Opcode.SPACE_STATE_REQ, Opcode.SPACE_STATE_RESP, SpaceStateResponse, request, options
        )

    async def space_status(
        self, request: SpaceStatusRequest, options: CallOptions = DEFAULT_CALL_OPTIONS
    ) -> Answered[SpaceStatusResponse]:
        """Read write settlement and schema re-derivation progress for the exact space."""
        payload = encode_request(Opcode.SPACE_STATUS_REQ, encode_payload(request), options)
        return _decode_space_status(await self._conn.request(Opcode.SPACE_STATUS_REQ, payload))

    async def wait_settled(
        self,
        request: SpaceStatusRequest,
        timeout: float,
        options: CallOptions = DEFAULT_CALL_OPTIONS,
        *,
        target_lsn: int | None = None,
    ) -> Answered[SpaceStatusResponse]:
        """Wait for the target write LSN, or use the accepted LSN of the first successful poll.

        Returns the snapshot once ``settled_through_lsn`` reaches the target. A write
        whose derivation failed terminally is settled with its failure, so a failure
        never ends the wait: read ``failed_writes``, ``first_failure`` and
        ``latest_failure`` on the returned snapshot."""
        wait = _SettlementWait(asyncio.get_running_loop().time, timeout, target_lsn)
        payload = encode_request(Opcode.SPACE_STATUS_REQ, encode_payload(request), options)
        while True:
            remaining = wait.remaining()
            try:
                frames = await asyncio.wait_for(
                    self._conn._request_attempt(  # noqa: SLF001
                        Opcode.SPACE_STATUS_REQ, payload, remaining
                    ),
                    timeout=remaining,
                )
                answer = _decode_space_status(frames)
            except asyncio.TimeoutError as exc:
                raise BrainTimeout(timeout) from exc
            except Exception as exc:
                if not wait.retry(exc):
                    raise
            else:
                if wait.reached(answer.value):
                    return answer
            await asyncio.sleep(wait.delay())

    async def receipt_lookup(
        self, request: ReceiptLookupRequest, options: CallOptions = DEFAULT_CALL_OPTIONS
    ) -> Answered[ReceiptLookupResponse]:
        """Recover an operation's receipt by idempotency key or server request
        id (RECEIPT_LOOKUP)."""
        return await self._unary(
            Opcode.RECEIPT_LOOKUP_REQ,
            Opcode.RECEIPT_LOOKUP_RESP,
            ReceiptLookupResponse,
            request,
            options,
        )

    async def create_session(
        self, request: SessionCreateRequest, options: CallOptions = DEFAULT_CALL_OPTIONS
    ) -> Answered[SessionCreateResponse]:
        """Provision a session under the caller's effective space
        (SESSION_CREATE). Idempotent."""
        return await self._unary(
            Opcode.SESSION_CREATE_REQ,
            Opcode.SESSION_CREATE_RESP,
            SessionCreateResponse,
            request,
            options,
        )

    async def list_sessions(
        self, request: SessionListRequest, options: CallOptions = DEFAULT_CALL_OPTIONS
    ) -> Answered[SessionListResponse]:
        """List one space's sessions newest-first (SESSION_LIST). ``limit == 0``
        means no cap. A first-class end-user feature for enumerating a space's
        conversation/run groupings."""
        return await self._unary(
            Opcode.SESSION_LIST_REQ, Opcode.SESSION_LIST_RESP, SessionListResponse, request, options
        )

    async def session_get(
        self, request: SessionGetRequest, options: CallOptions = DEFAULT_CALL_OPTIONS
    ) -> Answered[SessionView]:
        """Read one session in the effective space."""
        return await self._unary(
            Opcode.SESSION_GET_REQ, Opcode.SESSION_GET_RESP, SessionView, request, options
        )

    async def delete_session(
        self, request: SessionDeleteRequest, options: CallOptions = DEFAULT_CALL_OPTIONS
    ) -> Answered[SessionDeleteResponse]:
        """Delete a session's memories + graph rows (SESSION_DELETE). Soft
        (7-day grace) by default; ``hard=True`` zeroes immediately. The default
        session (``session_id = 0``) is non-deletable."""
        return await self._unary(
            Opcode.SESSION_DELETE_REQ,
            Opcode.SESSION_DELETE_RESP,
            SessionDeleteResponse,
            request,
            options,
        )

    async def link(
        self, request: LinkRequest, options: CallOptions = DEFAULT_CALL_OPTIONS
    ) -> Answered[LinkResponse]:
        """Create or reweight an edge between two memories (LINK). Returns
        whether the edge already existed (LINK overwrote its weight)."""
        return await self._unary(Opcode.LINK_REQ, Opcode.LINK_RESP, LinkResponse, request, options)

    async def unlink(
        self, request: UnlinkRequest, options: CallOptions = DEFAULT_CALL_OPTIONS
    ) -> Answered[UnlinkResponse]:
        """Remove an edge identified by ``(source, kind, target)`` (UNLINK).
        Idempotent: removing a non-existent edge succeeds with ``removed=False``.
        """
        return await self._unary(
            Opcode.UNLINK_REQ, Opcode.UNLINK_RESP, UnlinkResponse, request, options
        )

    async def capabilities(
        self,
        request: GetCapabilitiesRequest | None = None,
        options: CallOptions = DEFAULT_CALL_OPTIONS,
    ) -> Answered[GetCapabilitiesResponse]:
        """Introspect the connected shard's live capabilities (GET_CAPABILITIES):
        whether the reranker is loaded, which extractor tiers are enabled, the
        active user schema namespaces, and the embedding dimensionality."""
        request = request or GetCapabilitiesRequest()
        return await self._unary(
            Opcode.GET_CAPABILITIES_REQ,
            Opcode.GET_CAPABILITIES_RESP,
            GetCapabilitiesResponse,
            request,
            options,
        )

    async def ping(self, client_timestamp_unix_nanos: int | None = None) -> PongResponse:
        """Probe the connection round-trip (PING → PONG).

        A client-initiated liveness/RTT check: sends PING carrying a client
        timestamp and awaits the server's PONG, which echoes that timestamp
        alongside the server's own. Distinct from the server's idle-timer
        heartbeat (SERVER_PING), which the mux answers automatically. Defaults
        the timestamp to the current wall clock when the caller omits it.
        """
        ts = (
            client_timestamp_unix_nanos
            if client_timestamp_unix_nanos is not None
            else time.time_ns()
        )
        return decode_pong(
            await self._conn.request_on_connection(
                Opcode.PING, encode_payload(PingRequest(client_timestamp_unix_nanos=ts))
            )
        )

    async def entity_type_list(
        self,
        request: EntityTypeListRequest | None = None,
        options: CallOptions = DEFAULT_CALL_OPTIONS,
    ) -> Answered[EntityTypeListResponseFrame]:
        """List the entity types the caller's scope resolves
        (ENTITY_TYPE_LIST): the built-ins, the tenant's declared types, and
        any the extractor coined — each with the ``entity_type_id`` that
        ENTITY_CREATE and ENTITY_LIST take."""
        request = request or EntityTypeListRequest()
        return await self._unary(
            Opcode.ENTITY_TYPE_LIST_REQ,
            Opcode.ENTITY_TYPE_LIST_RESP,
            EntityTypeListResponseFrame,
            request,
            options,
        )

    async def extractor_list(
        self,
        request: ExtractorListRequest | None = None,
        options: CallOptions = DEFAULT_CALL_OPTIONS,
    ) -> Answered[ExtractorListResponseFrame]:
        """List the connected shard's registered extractors (EXTRACTOR_LIST):
        each extractor's id, namespace, name, tier kind, schema version, and
        creation time. Read-only introspection — extraction is always-on and
        cannot be toggled at runtime."""
        request = request or ExtractorListRequest()
        return await self._unary(
            Opcode.EXTRACTOR_LIST_REQ,
            Opcode.EXTRACTOR_LIST_RESP,
            ExtractorListResponseFrame,
            request,
            options,
        )

    async def get_entity(
        self, request: EntityGetRequest, options: CallOptions = DEFAULT_CALL_OPTIONS
    ) -> Answered[EntityGetResponse]:
        """Fetch one entity by id (ENTITY_GET)."""
        return await self._unary(
            Opcode.ENTITY_GET_REQ, Opcode.ENTITY_GET_RESP, EntityGetResponse, request, options
        )

    async def resolve_entity(
        self, request: EntityResolveRequest, options: CallOptions = DEFAULT_CALL_OPTIONS
    ) -> Answered[EntityResolveResponse]:
        """Resolve a candidate name to an entity (ENTITY_RESOLVE). The server
        currently requires ``entity_type_hint != 0`` and resolves by exact
        canonical name; ``allow_create`` lets it mint a new entity on a miss."""
        return await self._unary(
            Opcode.ENTITY_RESOLVE_REQ,
            Opcode.ENTITY_RESOLVE_RESP,
            EntityResolveResponse,
            request,
            options,
        )

    async def get_statement(
        self, request: StatementGetRequest, options: CallOptions = DEFAULT_CALL_OPTIONS
    ) -> Answered[StatementGetResponse]:
        """Fetch one statement by id (STATEMENT_GET). With ``follow_supersession``
        set, the server may redirect to the current entry in the chain."""
        return await self._unary(
            Opcode.STATEMENT_GET_REQ,
            Opcode.STATEMENT_GET_RESP,
            StatementGetResponse,
            request,
            options,
        )

    async def get_schema(
        self, request: SchemaGetRequest, options: CallOptions = DEFAULT_CALL_OPTIONS
    ) -> Answered[SchemaGetResponse]:
        """Fetch one schema version (SCHEMA_GET). ``version == 0`` selects the
        active version."""
        return await self._unary(
            Opcode.SCHEMA_GET_REQ, Opcode.SCHEMA_GET_RESP, SchemaGetResponse, request, options
        )

    async def validate_schema(
        self, request: SchemaValidateRequest, options: CallOptions = DEFAULT_CALL_OPTIONS
    ) -> Answered[SchemaValidateResponse]:
        """Validate a schema document without persisting it (SCHEMA_VALIDATE)."""
        return await self._unary(
            Opcode.SCHEMA_VALIDATE_REQ,
            Opcode.SCHEMA_VALIDATE_RESP,
            SchemaValidateResponse,
            request,
            options,
        )

    async def replace_schema(
        self, request: SchemaReplaceRequest, options: CallOptions = DEFAULT_CALL_OPTIONS
    ) -> Answered[SchemaReplaceResponse]:
        """Replace a namespace's schema wholesale (SCHEMA_REPLACE).

        DESTRUCTIVE. Every declared row in the namespace is dropped before the
        new document lands; entities whose type disappears survive as orphans,
        readable as plain memories but no longer enriched from the typed-graph
        tables. Use :meth:`upload_schema` for the additive, versioned path —
        this is for when the shape itself is wrong.

        ``request.force_drop_existing`` must be ``True``; the server rejects
        ``False`` with ``InvalidRequest``.
        """
        return await self._unary(
            Opcode.SCHEMA_REPLACE_REQ,
            Opcode.SCHEMA_REPLACE_RESP,
            SchemaReplaceResponse,
            request,
            options,
        )

    async def drop_schema(
        self, request: SchemaDropRequest, options: CallOptions = DEFAULT_CALL_OPTIONS
    ) -> Answered[SchemaDropResponse]:
        """Drop a single declared predicate or relation_type (SCHEMA_DROP).

        The surgical counterpart to :meth:`replace_schema`: it narrows the
        active schema by one type rather than swapping the whole namespace.
        Existing rows on the dropped type survive as orphans, readable as plain
        memories but no longer enriched from the typed-graph tables.

        ``request.force`` is required only when the target still has live rows;
        the server rejects ``False`` in that case with ``Conflict`` and mutates
        nothing.
        """
        return await self._unary(
            Opcode.SCHEMA_DROP_REQ,
            Opcode.SCHEMA_DROP_RESP,
            SchemaDropResponse,
            request,
            options,
        )

    async def put_llm_credential(
        self, request: LlmCredentialPutRequest, options: CallOptions = DEFAULT_CALL_OPTIONS
    ) -> Answered[LlmCredentialPutResponse]:
        """Register (or replace) this namespace's own LLM provider key.

        Brain's extraction stage calls an LLM, and under
        bring-your-own-key that call bills to the key registered here. A
        deployment holds no provider credential of its own, so this is what
        makes that stage able to run -- and until one is registered, ENCODE
        is refused with ``LlmCredentialMissing``.

        With ``api_key`` omitted only the model changes; a keyless request
        that would register a credential or change its dialect, label or
        Base URL raises ``LlmCredentialBaseUrlKeyRequired``.

        The SDK raises ``InsecureTransport`` before sending unless the
        connection uses TLS (including mTLS) or its peer is loopback.
        The key is sealed on arrival and never returned.
        """
        return await self._unary(
            Opcode.LLM_CREDENTIAL_PUT_REQ,
            Opcode.LLM_CREDENTIAL_PUT_RESP,
            LlmCredentialPutResponse,
            request,
            options,
        )

    async def get_llm_credential(
        self, request: LlmCredentialGetRequest, options: CallOptions = DEFAULT_CALL_OPTIONS
    ) -> Answered[LlmCredentialGetResponse]:
        """What this namespace has installed (LLM_CREDENTIAL_GET).

        Answers with the provider, the model and the ``…`` plus the last four
        characters of the provider key. The full key is not returned, but this
        suffix is a small amount of key material and must be treated as
        sensitive rather than as an opaque identifier. ``credential`` is
        ``None`` until the namespace registers one.
        """
        return await self._unary(
            Opcode.LLM_CREDENTIAL_GET_REQ,
            Opcode.LLM_CREDENTIAL_GET_RESP,
            LlmCredentialGetResponse,
            request,
            options,
        )

    async def delete_llm_credential(
        self, request: LlmCredentialDeleteRequest, options: CallOptions = DEFAULT_CALL_OPTIONS
    ) -> Answered[LlmCredentialDeleteResponse]:
        """Revoke this namespace's key (LLM_CREDENTIAL_DELETE).

        Reports whether anything was removed rather than always succeeding, so
        a caller revoking during an incident can tell "revoked" from "there was
        nothing there".
        """
        return await self._unary(
            Opcode.LLM_CREDENTIAL_DELETE_REQ,
            Opcode.LLM_CREDENTIAL_DELETE_RESP,
            LlmCredentialDeleteResponse,
            request,
            options,
        )

    async def verify_llm_credential(
        self, request: LlmCredentialVerifyRequest, options: CallOptions = DEFAULT_CALL_OPTIONS
    ) -> Answered[LlmCredentialVerifyResponse]:
        """Exercise the registered key against its provider.

        Returns an outcome rather than raising: a key the provider rejects is a
        *successful* verification that says the key is bad. Worth calling right
        after registering one -- the alternative first signal of a bad key is
        thin recall, several derivation stages later, where nobody is looking.
        A namespace with no credential raises ``LlmCredentialMissing``.
        """
        return await self._unary(
            Opcode.LLM_CREDENTIAL_VERIFY_REQ,
            Opcode.LLM_CREDENTIAL_VERIFY_RESP,
            LlmCredentialVerifyResponse,
            request,
            options,
        )

    async def put_embed_credential(
        self, request: EmbedCredentialPutRequest, options: CallOptions = DEFAULT_CALL_OPTIONS
    ) -> Answered[EmbedCredentialPutResponse]:
        """Register or replace this namespace's embedding key
        (EMBED_CREDENTIAL_PUT).

        Every write Brain accepts and every semantic read it serves costs one
        embedding call, and under bring-your-own-key that call bills here.

        A tenant brings a key, never a model: ``provider`` names an entry in
        the operator's registry, and that entry fixes the endpoint, the model,
        the width and the vector space. Registration is refused unless the
        named provider's measured vector space is the one this shard's index
        is bound to — a shard's indexes hold vectors from exactly one model
        and are read by every co-tenant, so a foreign space, or one the probe
        could not measure, is refused rather than assumed.

        The SDK raises ``InsecureTransport`` before sending unless the
        connection uses TLS (including mTLS) or its peer is loopback. The
        server refuses keys under 8 characters, keys with surrounding
        whitespace, and keys the provider rejects. The reply's ``probe`` is always ``OK``:
        registration measures the provider's vector space with the key, and a
        provider that could not be reached measures nothing, so the request is
        refused before a response exists. A tenant holding this response holds
        a key the provider has proven."""
        return await self._unary(
            Opcode.EMBED_CREDENTIAL_PUT_REQ,
            Opcode.EMBED_CREDENTIAL_PUT_RESP,
            EmbedCredentialPutResponse,
            request,
            options,
        )

    async def get_embed_credential(
        self,
        request: EmbedCredentialGetRequest | None = None,
        options: CallOptions = DEFAULT_CALL_OPTIONS,
    ) -> Answered[EmbedCredentialGetResponse]:
        """Report the embedding credential this namespace resolves
        (EMBED_CREDENTIAL_GET).

        Carries no key material — the provider, the model, the vector space
        and a display-safe fingerprint. ``credential`` is None until the
        namespace registers one, and ``inherited`` tells an owned credential
        from one resolved from the namespace base, which is what a caller
        needs before deciding whether removing it affects other spaces."""
        request = request or EmbedCredentialGetRequest()
        return await self._unary(
            Opcode.EMBED_CREDENTIAL_GET_REQ,
            Opcode.EMBED_CREDENTIAL_GET_RESP,
            EmbedCredentialGetResponse,
            request,
            options,
        )

    async def delete_embed_credential(
        self, request: EmbedCredentialDeleteRequest, options: CallOptions = DEFAULT_CALL_OPTIONS
    ) -> Answered[EmbedCredentialDeleteResponse]:
        """Revoke this namespace's embedding key (EMBED_CREDENTIAL_DELETE).

        The namespace is the one the connection's key is bound to, so a key
        can only ever revoke its own tenant's credential. ``existed`` is False
        when there was no key installed — reported rather than always
        succeeding, because a caller revoking during an incident needs to tell
        "revoked" from "there was nothing there"."""
        return await self._unary(
            Opcode.EMBED_CREDENTIAL_DELETE_REQ,
            Opcode.EMBED_CREDENTIAL_DELETE_RESP,
            EmbedCredentialDeleteResponse,
            request,
            options,
        )

    async def cancel_stream(
        self, target_stream_id: int, reason: object = "ClientUnneeded"
    ) -> CancelStreamAck:
        """Cancel an in-flight stream (CANCEL_STREAM).

        ``target_stream_id`` is the id of the stream to stop — the ``*_frames``
        methods expose it. The request travels on its OWN stream id, so it does
        not queue behind the frames it is cancelling; the server replies
        CANCEL_STREAM_ACK and stops emitting for the target.

        Without this, a consumer that abandons a streamed ``recall`` leaves the
        server producing frames nobody reads.

        Cancelling a stream that already finished is not an error — the server
        acknowledges regardless, so a racing consumer needn't coordinate with
        the reader loop.
        """
        return await self._conn.request_control(
            Opcode.CANCEL_STREAM,
            Opcode.CANCEL_STREAM_ACK,
            CancelStreamAck,
            CancelStreamRequest(target_stream_id, reason),
        )

    async def txn_begin(
        self, request: TxnBeginRequest, options: CallOptions = DEFAULT_CALL_OPTIONS
    ) -> Answered[TxnBeginResponse]:
        """Begin a transaction (TXN_BEGIN). The client mints ``txn_id``;
        subsequent writes carry it to enroll until commit or abort."""
        return await self._unary(
            Opcode.TXN_BEGIN, Opcode.TXN_BEGIN_RESP, TxnBeginResponse, request, options
        )

    async def txn_commit(
        self, request: TxnCommitRequest, options: CallOptions = DEFAULT_CALL_OPTIONS
    ) -> Answered[TxnCommitResponse]:
        """Commit a transaction (TXN_COMMIT)."""
        return await self._unary(
            Opcode.TXN_COMMIT, Opcode.TXN_COMMIT_RESP, TxnCommitResponse, request, options
        )

    async def txn_abort(
        self, request: TxnAbortRequest, options: CallOptions = DEFAULT_CALL_OPTIONS
    ) -> Answered[TxnAbortResponse]:
        """Abort a transaction (TXN_ABORT), discarding its buffered operations."""
        return await self._unary(
            Opcode.TXN_ABORT, Opcode.TXN_ABORT_RESP, TxnAbortResponse, request, options
        )

    async def plan(
        self, request: PlanRequest, options: CallOptions = DEFAULT_CALL_OPTIONS
    ) -> Answered[list[PlanStep]]:
        """Plan a path from ``start`` to ``goal`` (PLAN), flattening every
        streamed frame's ``steps`` into one ordered list. For the raw frames
        (``is_final``, terminal ``plan_status``), use :meth:`plan_frames`."""
        steps: list[PlanStep] = []
        answer = await self.plan_frames(request, options)
        for frame in answer.value:
            steps.extend(frame.steps)
        return answer.with_value(steps)

    async def plan_frames(
        self, request: PlanRequest, options: CallOptions = DEFAULT_CALL_OPTIONS
    ) -> Answered[list[PlanResponseFrame]]:
        """Plan a path, returning each decoded PLAN_RESP frame as streamed."""
        return await self._streamed(
            Opcode.PLAN_REQ, Opcode.PLAN_RESP, PlanResponseFrame, request, options
        )

    async def reason(
        self, request: ReasonRequest, options: CallOptions = DEFAULT_CALL_OPTIONS
    ) -> Answered[list[InferenceStep]]:
        """Reason about an observation (REASON), flattening every streamed
        frame's ``inferences`` into one ordered list. For the raw frames, use
        :meth:`reason_frames`."""
        inferences: list[InferenceStep] = []
        answer = await self.reason_frames(request, options)
        for frame in answer.value:
            inferences.extend(frame.inferences)
        return answer.with_value(inferences)

    async def reason_frames(
        self, request: ReasonRequest, options: CallOptions = DEFAULT_CALL_OPTIONS
    ) -> Answered[list[ReasonResponseFrame]]:
        """Reason about an observation, returning each decoded REASON_RESP frame."""
        return await self._streamed(
            Opcode.REASON_REQ, Opcode.REASON_RESP, ReasonResponseFrame, request, options
        )

    async def list_entities(
        self, request: EntityListRequest, options: CallOptions = DEFAULT_CALL_OPTIONS
    ) -> Answered[list[EntityListItem]]:
        """List entities (ENTITY_LIST), flattening every streamed frame's
        ``items``. For the raw frames, use :meth:`list_entities_frames`."""
        items: list[EntityListItem] = []
        answer = await self.list_entities_frames(request, options)
        for frame in answer.value:
            items.extend(frame.items)
        return answer.with_value(items)

    async def list_entities_frames(
        self, request: EntityListRequest, options: CallOptions = DEFAULT_CALL_OPTIONS
    ) -> Answered[list[EntityListResponseFrame]]:
        """List entities, returning each decoded ENTITY_LIST_RESP frame."""
        return await self._streamed(
            Opcode.ENTITY_LIST_REQ,
            Opcode.ENTITY_LIST_RESP,
            EntityListResponseFrame,
            request,
            options,
        )

    async def list_statements(
        self, request: StatementListRequest, options: CallOptions = DEFAULT_CALL_OPTIONS
    ) -> Answered[list[StatementView]]:
        """List statements (STATEMENT_LIST), flattening every streamed frame's
        ``items``. For the raw frames, use :meth:`list_statements_frames`."""
        items: list[StatementView] = []
        answer = await self.list_statements_frames(request, options)
        for frame in answer.value:
            items.extend(frame.items)
        return answer.with_value(items)

    async def list_statements_frames(
        self, request: StatementListRequest, options: CallOptions = DEFAULT_CALL_OPTIONS
    ) -> Answered[list[StatementListResponseFrame]]:
        """List statements, returning each decoded STATEMENT_LIST_RESP frame."""
        return await self._streamed(
            Opcode.STATEMENT_LIST_REQ,
            Opcode.STATEMENT_LIST_RESP,
            StatementListResponseFrame,
            request,
            options,
        )

    async def list_relations_from(
        self, request: RelationListFromRequest, options: CallOptions = DEFAULT_CALL_OPTIONS
    ) -> Answered[list[RelationView]]:
        """List relations originating from an entity (RELATION_LIST_FROM),
        flattening every streamed frame's ``items``. For the raw frames, use
        :meth:`list_relations_from_frames`."""
        items: list[RelationView] = []
        answer = await self.list_relations_from_frames(request, options)
        for frame in answer.value:
            items.extend(frame.items)
        return answer.with_value(items)

    async def list_relations_from_frames(
        self, request: RelationListFromRequest, options: CallOptions = DEFAULT_CALL_OPTIONS
    ) -> Answered[list[RelationListFromResponseFrame]]:
        """List relations from an entity, returning each decoded
        RELATION_LIST_FROM_RESP frame."""
        return await self._streamed(
            Opcode.RELATION_LIST_FROM_REQ,
            Opcode.RELATION_LIST_FROM_RESP,
            RelationListFromResponseFrame,
            request,
            options,
        )

    async def list_relations_to(
        self, request: RelationListToRequest, options: CallOptions = DEFAULT_CALL_OPTIONS
    ) -> Answered[list[RelationView]]:
        """List relations pointing to an entity (RELATION_LIST_TO), flattening
        every streamed frame's ``items``. For the raw frames, use
        :meth:`list_relations_to_frames`."""
        items: list[RelationView] = []
        answer = await self.list_relations_to_frames(request, options)
        for frame in answer.value:
            items.extend(frame.items)
        return answer.with_value(items)

    async def list_relations_to_frames(
        self, request: RelationListToRequest, options: CallOptions = DEFAULT_CALL_OPTIONS
    ) -> Answered[list[RelationListToResponseFrame]]:
        """List relations to an entity, returning each decoded
        RELATION_LIST_TO_RESP frame."""
        return await self._streamed(
            Opcode.RELATION_LIST_TO_REQ,
            Opcode.RELATION_LIST_TO_RESP,
            RelationListToResponseFrame,
            request,
            options,
        )

    async def list_schemas(
        self, request: SchemaListRequest, options: CallOptions = DEFAULT_CALL_OPTIONS
    ) -> Answered[list[SchemaListItem]]:
        """List schema versions in a namespace (SCHEMA_LIST), flattening every
        streamed frame's ``items``. For the raw frames, use
        :meth:`list_schemas_frames`."""
        items: list[SchemaListItem] = []
        answer = await self.list_schemas_frames(request, options)
        for frame in answer.value:
            items.extend(frame.items)
        return answer.with_value(items)

    async def list_schemas_frames(
        self, request: SchemaListRequest, options: CallOptions = DEFAULT_CALL_OPTIONS
    ) -> Answered[list[SchemaListResponseFrame]]:
        """List schema versions, returning each decoded SCHEMA_LIST_RESP frame."""
        return await self._streamed(
            Opcode.SCHEMA_LIST_REQ,
            Opcode.SCHEMA_LIST_RESP,
            SchemaListResponseFrame,
            request,
            options,
        )

    async def subscribe(
        self, request: SubscribeRequest, options: CallOptions = DEFAULT_CALL_OPTIONS
    ) -> Answered[AsyncSubscription]:
        """Open a long-lived change-feed subscription (SUBSCRIBE). Returns an
        :class:`~brain_db_sdk.aio.mux.AsyncSubscription` the caller drains with
        ``await next()`` (or with ``async for``); call ``await unsubscribe()``
        for a clean teardown. The server pushes ``SUBSCRIBE_EVENT`` frames
        until the subscription is torn down, so this does not await a single
        response.
        """
        return await self._conn.subscribe(request, options)

    async def _streamed(
        self,
        req_opcode: Opcode,
        resp_opcode: Opcode,
        resp_type: type[_T],
        request: _WirePayload,
        options: CallOptions = DEFAULT_CALL_OPTIONS,
    ) -> Answered[list[_T]]:
        """Send one request and decode every streamed response frame up to and
        including EOS, asserting each frame's opcode. The shape every LIST/streamed
        verb's ``*_frames`` method shares (mirrors :meth:`recall_frames`)."""
        frames = await self._conn.request(
            req_opcode, encode_request(req_opcode, encode_payload(request), options)
        )
        out: list[_T] = []
        envelope, first_body = decode_response(frames[0].payload)
        for index, frame in enumerate(frames):
            if frame.opcode != int(resp_opcode):
                raise ProtocolError(
                    f"expected {resp_opcode.name} ({int(resp_opcode):#06x}), got "
                    f"{frame.opcode:#06x}"
                )
            out.append(
                decode_payload(
                    resp_type, first_body if index == 0 else decode_response(frame.payload)[1]
                )
            )
        return envelope.answer(out)

    def _encode_timeout(self, request: EncodeRequest) -> float | None:
        """The deadline this one ENCODE waits under.

        ``WaitMode.ACK`` returns on durability — milliseconds — and keeps the
        connection default (``None`` defers to it). ``WaitMode.DERIVED`` waits
        out embedding and graph extraction, so it gets
        ``derived_write_timeout``. Reading it off the request is what lets the
        two populations differ without a second parameter on every verb.

        Not a coroutine: it does no I/O, and it is private, so the parity
        suite's "every verb is async" rule does not reach it.
        """
        return self._derived_write_timeout if request.wait == WaitMode.DERIVED else None

    async def _unary(
        self,
        req_opcode: Opcode,
        resp_opcode: Opcode,
        resp_type: type[_T],
        request: _WirePayload,
        options: CallOptions = DEFAULT_CALL_OPTIONS,
    ) -> Answered[_T]:
        """Send one request and decode a single typed response frame, asserting
        the response opcode. The shape every single-shot typed-graph verb shares.
        """
        return await self._conn.request_unary(req_opcode, resp_opcode, resp_type, request, options)

    async def aclose(self) -> None:
        """Send BYE, then close the socket and stop the reader task.

        ``aclose`` rather than ``close`` because it suspends: the BYE has to
        reach the wire and the reader task has to be awaited to completion, or
        the loop reports a pending task at shutdown.
        """
        try:
            await self._conn.send_bye()
        finally:
            await self._conn.aclose()

    async def __aenter__(self: _SelfAsyncClient) -> _SelfAsyncClient:
        """Enter an async context that closes the connection on exit."""
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.aclose()


__all__ = ["AsyncBrainClient"]
