"""Shared integration-test harness: attach to a real ``brain-server`` and mint
per-test data-plane keys.

These fixtures back the feature-folder integration suites (``tests/encode/``,
``tests/recall/`` …). They are **gated on the environment** so the default
offline ``pytest`` run (no server) still passes: when ``BRAIN_SDK_IT_DATA`` is
unset, the ``it`` fixture skips the test. Boot a server and export the vars
with ``scripts/it-server.sh up`` (see that script's header), then re-run.

Auth is mandatory and the credential is the whole identity: every test mints a
fresh ``brain_`` token bound to ``(namespace, space_id)`` via the admin plane
(``POST /v1/api-keys``) and connects with it, so isolation is real — two tests
never share an agent unless they mint the same id on purpose.

Brain serves no read or write in a space before SPACE_CREATE, so connecting
creates the space unless the caller passes ``create=False`` to test the space
lifecycle or the never-created refusal itself.
"""

from __future__ import annotations

import asyncio
import http.client
import json
import os
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from typing import Optional

import pytest

from brain_db_sdk import Auth, BrainClient, RecallAnswer
from brain_db_sdk.aio import AsyncBrainClient
from brain_db_sdk.wire.types import RecallRequest, SpaceCreateRequest

# How long ``recall_until`` polls before giving up. ENCODE is durable on ack
# and already in the semantic index, but the lexical entry commits later and
# until it does RRF fusion can rank the new memory out of the result set.
VISIBILITY_TIMEOUT_S = 5.0


@dataclass
class It:
    """A configured integration target: the data plane to speak the wire to,
    plus the admin plane used to mint keys."""

    data_host: str
    data_port: int
    admin_host: str
    admin_port: int
    admin_secret: str
    namespace: str

    @staticmethod
    def from_env() -> Optional[It]:
        data = os.environ.get("BRAIN_SDK_IT_DATA")
        if not data:
            return None
        data_host, data_port = _split_hostport(data)
        admin = os.environ.get("BRAIN_SDK_IT_ADMIN", "127.0.0.1:19092")
        admin_host, admin_port = _split_hostport(admin)
        return It(
            data_host=data_host,
            data_port=data_port,
            admin_host=admin_host,
            admin_port=admin_port,
            admin_secret=os.environ.get("BRAIN_SDK_IT_ADMIN_SECRET", "sdk-it-admin-secret"),
            namespace=os.environ.get("BRAIN_SDK_IT_NAMESPACE", "sdk-it"),
        )

    def mint(
        self,
        space_id: bytes,
        namespace: Optional[str] = None,
        *,
        permissions: tuple[str, ...] = ("FULL",),
    ) -> str:
        """Mint a data-plane token bound to ``(namespace, space_id)`` and
        return its secret string.

        ``namespace`` is optional so existing integration tests keep using the
        configured shared namespace, while tests that mutate tenant state can
        provision an isolated throwaway namespace.
        """
        body = json.dumps(
            {
                "space_id_hex": space_id.hex(),
                "namespace": self.namespace if namespace is None else namespace,
                "permissions": permissions,
            }
        )
        conn = http.client.HTTPConnection(self.admin_host, self.admin_port, timeout=10)
        try:
            conn.request(
                "POST",
                "/v1/api-keys",
                body,
                {
                    "Authorization": f"Bearer {self.admin_secret}",
                    "Content-Type": "application/json",
                },
            )
            resp = conn.getresponse()
            text = resp.read().decode()
            assert resp.status == 201, f"admin mint failed ({resp.status}): {text}"
            secret = json.loads(text).get("secret")
            assert secret, f"mint response carries no secret: {text}"
            return secret
        finally:
            conn.close()

    def connect_as(
        self,
        space_id: bytes,
        namespace: Optional[str] = None,
        *,
        create: bool = True,
        permissions: tuple[str, ...] = ("FULL",),
    ) -> BrainClient:
        """Mint + connect as ``space_id``; with ``create`` the space is created
        (SPACE_CREATE, idempotent) before the client is returned."""
        token = self.mint(space_id, namespace, permissions=permissions)
        client = BrainClient.connect(self.data_host, self.data_port, Auth.token(token.encode()))
        if create:
            try:
                client.create_space(SpaceCreateRequest())
            except BaseException:
                client.close()
                raise
        return client

    def connect_fresh(self, *, create: bool = True) -> tuple[BrainClient, bytes]:
        """Mint + connect as a brand-new random agent; returns ``(client, space_id)``.
        The agent's space is created once unless ``create`` is False."""
        agent = uuid.uuid4().bytes
        return self.connect_as(agent, create=create), agent

    async def connect_as_async(
        self,
        space_id: bytes,
        namespace: Optional[str] = None,
        *,
        create: bool = True,
        permissions: tuple[str, ...] = ("FULL",),
    ) -> AsyncBrainClient:
        """The asyncio twin of :meth:`connect_as`.

        Minting is a blocking HTTP call on the admin plane, so it runs on a
        worker thread rather than stalling the loop the test is driving — the
        same thing a real caller would have to do with any synchronous
        provisioning step.
        """
        token = await asyncio.to_thread(self.mint, space_id, namespace, permissions=permissions)
        client = await AsyncBrainClient.connect(
            self.data_host, self.data_port, Auth.token(token.encode())
        )
        if create:
            try:
                await client.create_space(SpaceCreateRequest())
            except BaseException:
                await client.aclose()
                raise
        return client

    async def connect_fresh_async(self, *, create: bool = True) -> tuple[AsyncBrainClient, bytes]:
        """Mint + connect as a brand-new random agent, asynchronously. The
        agent's space is created once unless ``create`` is False."""
        agent = uuid.uuid4().bytes
        return await self.connect_as_async(agent, create=create), agent


def _split_hostport(s: str) -> tuple[str, int]:
    host, _, port = s.rpartition(":")
    return host, int(port)


def _poll_recall(
    client: BrainClient,
    req: RecallRequest,
    pred: Callable[[RecallAnswer], bool],
    timeout_s: float = VISIBILITY_TIMEOUT_S,
) -> RecallAnswer:
    """Poll RECALL until ``pred`` holds or ``timeout_s`` elapses.

    ENCODE is durable the instant it acks and the memory is already in the
    semantic index, but the lexical entry commits later and until it does RRF
    fusion can rank the new memory out of the result set. Read-your-writes
    against the retrieval path therefore needs a short poll — this centralizes
    it so a visibility lag never shows up as a flaky assertion.
    """
    deadline = time.monotonic() + timeout_s
    while True:
        answer = client.recall(req).value
        if pred(answer) or time.monotonic() >= deadline:
            return answer
        time.sleep(0.15)


@pytest.fixture
def it() -> It:
    """The integration target, or ``pytest.skip`` when it is not configured.

    ``BRAIN_SDK_IT_REQUIRED=1`` turns the skip into a failure. A skipped
    integration suite and a passing one look nearly identical in CI output, so
    a misconfigured server would otherwise read as green; CI sets the flag
    wherever a server is supposed to be reachable, while the default keeps
    ``pytest`` working offline.
    """
    target = It.from_env()
    if target is None:
        if os.environ.get("BRAIN_SDK_IT_REQUIRED") == "1":
            pytest.fail(
                "BRAIN_SDK_IT_REQUIRED=1 but BRAIN_SDK_IT_DATA is unset — the "
                "integration server was expected to be reachable. Unset the flag to "
                "allow skipping, or boot one with scripts/it-server.sh.",
                pytrace=False,
            )
        pytest.skip(
            "integration server not configured (set BRAIN_SDK_IT_DATA; see scripts/it-server.sh)"
        )
    return target


@pytest.fixture
def byok_it(it: It) -> It:
    """The integration target when the runner shares the engine's network namespace.

    Registering a provider key is permitted only over TLS, mTLS, or a genuine
    loopback connection. A published container port is not loopback from the
    server's perspective, so this live suite requires an explicit opt-in from
    a runner colocated with the engine, typically via its network namespace.
    """
    if os.environ.get("BRAIN_SDK_IT_LOOPBACK") != "1":
        pytest.skip(
            "live BYOK credential tests require a TLS, mTLS, or loopback connection; "
            "the runner must be colocated with the engine in its network namespace "
            "(set BRAIN_SDK_IT_LOOPBACK=1)"
        )
    return it


@pytest.fixture
def recall_until():
    """The RECALL visibility-poll helper, injected so feature suites don't need
    a fragile cross-package import of a conftest module function."""
    return _poll_recall
