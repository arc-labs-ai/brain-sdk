"""Operator review queues authenticated with an explicit can_admin token."""

from __future__ import annotations

from dataclasses import replace

from brain_db_sdk.aio.mux import AsyncMuxConnection
from brain_db_sdk.client import ClientConfig, ConnectionInfo, tls_context
from brain_db_sdk.operator import OperatorCredentials
from brain_db_sdk.wire.envelope import DEFAULT_CALL_OPTIONS, Answered, CallOptions
from brain_db_sdk.wire.opcode import Opcode
from brain_db_sdk.wire.types import (
    AdminApproveMergeRequest,
    AdminApproveMergeResponse,
    AdminListMergeProposalsRequest,
    AdminListMergeProposalsResponse,
    AdminListPendingContradictionsRequest,
    AdminListPendingContradictionsResponse,
    AdminRejectMergeRequest,
    AdminRejectMergeResponse,
    AuthPayload,
    HelloPayload,
)


class AsyncOperatorClient:
    """A separate connection for operator review queues. Use connect or connect_with.

    Calls act in the operator token's own scope and require can_admin.
    Permission refusals raise AdminPermissionRequired.

    The low-level constructor composes a mux already authenticated with the
    supplied credentials; connect/connect_with open and authenticate it for you.
    """

    __slots__ = ("_conn", "_connection")

    def __init__(
        self, conn: AsyncMuxConnection, connection: ConnectionInfo, credentials: OperatorCredentials
    ) -> None:
        if not isinstance(credentials, OperatorCredentials):
            raise TypeError("operator connection requires OperatorCredentials")
        self._conn = conn
        self._connection = connection

    @classmethod
    async def connect(
        cls, host: str, port: int, credentials: OperatorCredentials
    ) -> AsyncOperatorClient:
        """Connect and authenticate with an explicit operator token."""
        if not isinstance(credentials, OperatorCredentials):
            raise TypeError("operator connection requires OperatorCredentials")
        return await cls.connect_with(
            host, port, ClientConfig(auth=credentials.authentication()), credentials
        )

    @classmethod
    async def connect_with(
        cls, host: str, port: int, config: ClientConfig, credentials: OperatorCredentials
    ) -> AsyncOperatorClient:
        """Connect with transport settings; credentials replaces config.auth."""
        if not isinstance(credentials, OperatorCredentials):
            raise TypeError("operator connection requires OperatorCredentials")
        operator_config = replace(config, auth=credentials.authentication())
        hello = HelloPayload(
            client_id=operator_config.client_id,
            supported_versions=list(operator_config.supported_versions),
            capabilities=operator_config.capabilities,
            client_connection_token=None,
        )
        auth = AuthPayload(
            method=operator_config.auth.method,
            credentials=operator_config.auth.credentials,
        )
        conn, outcome = await AsyncMuxConnection.connect(
            host,
            port,
            hello,
            auth,
            connect_timeout=operator_config.connect_timeout,
            request_timeout=operator_config.request_timeout,
            ssl_context=tls_context(operator_config),
            server_name=operator_config.tls_server_name or host,
        )
        return cls(conn, ConnectionInfo.from_handshake(outcome), credentials)

    @property
    def connection(self) -> ConnectionInfo:
        """The server-granted identity and permissions."""
        return self._connection

    async def list_merge_proposals(
        self, request: AdminListMergeProposalsRequest, options: CallOptions = DEFAULT_CALL_OPTIONS
    ) -> Answered[AdminListMergeProposalsResponse]:
        """List pending merge proposals.

        Requires can_admin; zero limit uses the server default.
        """
        return await self._conn.request_unary(
            Opcode.ADMIN_LIST_MERGE_PROPOSALS_REQ,
            Opcode.ADMIN_LIST_MERGE_PROPOSALS_RESP,
            AdminListMergeProposalsResponse,
            request,
            options,
        )

    async def approve_merge(
        self, request: AdminApproveMergeRequest, options: CallOptions = DEFAULT_CALL_OPTIONS
    ) -> Answered[AdminApproveMergeResponse]:
        """Approve a pending proposal and merge its entities. Requires can_admin.
        Unknown, out-of-scope, or terminal proposals are refused.
        Reuse the call option key when retrying the same approval."""
        return await self._conn.request_unary(
            Opcode.ADMIN_APPROVE_MERGE_REQ,
            Opcode.ADMIN_APPROVE_MERGE_RESP,
            AdminApproveMergeResponse,
            request,
            options,
        )

    async def reject_merge(
        self, request: AdminRejectMergeRequest, options: CallOptions = DEFAULT_CALL_OPTIONS
    ) -> Answered[AdminRejectMergeResponse]:
        """Reject a pending proposal, leaving its entities untouched. Requires can_admin.
        Unknown, out-of-scope, or terminal proposals are refused.
        Reuse the call option key when retrying the same rejection."""
        return await self._conn.request_unary(
            Opcode.ADMIN_REJECT_MERGE_REQ,
            Opcode.ADMIN_REJECT_MERGE_RESP,
            AdminRejectMergeResponse,
            request,
            options,
        )

    async def list_pending_contradictions(
        self,
        request: AdminListPendingContradictionsRequest,
        options: CallOptions = DEFAULT_CALL_OPTIONS,
    ) -> Answered[AdminListPendingContradictionsResponse]:
        """List open Fact-vs-Fact contradictions awaiting reconciliation.
        Requires can_admin; zero limit uses the server default."""
        return await self._conn.request_unary(
            Opcode.ADMIN_LIST_PENDING_CONTRADICTIONS_REQ,
            Opcode.ADMIN_LIST_PENDING_CONTRADICTIONS_RESP,
            AdminListPendingContradictionsResponse,
            request,
            options,
        )

    async def aclose(self) -> None:
        """Send BYE and close the operator connection."""
        try:
            await self._conn.send_bye()
        finally:
            await self._conn.aclose()

    async def __aenter__(self) -> AsyncOperatorClient:
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.aclose()


__all__ = ["AsyncOperatorClient"]
