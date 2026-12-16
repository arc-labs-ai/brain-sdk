"""Errors raised by the HTTP client."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from enum import Enum
from typing import Optional

from brain_db_sdk.errors import (
    INSECURE_TRANSPORT_MESSAGE,
    SPACE_NOT_FOUND_PREFIX,
)
from brain_db_sdk.errors import InsecureTransport as _InsecureTransport

from .metadata import HttpReceipt

#: The engine-code slug the edge sends for wire ``InvalidArgument`` (``0x0040``).
ENGINE_INVALID_ARGUMENT = "invalid_argument"


class LlmCredentialBaseUrlProblem(str, Enum):
    """Known HTTP problems for a refused provider endpoint."""

    INVALID = "llm_credential.base_url_invalid"
    SCHEME = "llm_credential.base_url_scheme"
    USERINFO = "llm_credential.base_url_userinfo"
    FRAGMENT = "llm_credential.base_url_fragment"
    QUERY = "llm_credential.base_url_query"
    PATH = "llm_credential.base_url_path"
    LOOPBACK = "llm_credential.base_url_loopback"
    PRIVATE = "llm_credential.base_url_private"
    LINK_LOCAL = "llm_credential.base_url_link_local"
    CGNAT = "llm_credential.base_url_cgnat"
    MULTICAST = "llm_credential.base_url_multicast"
    UNSPECIFIED = "llm_credential.base_url_unspecified"
    METADATA = "llm_credential.base_url_metadata"
    REDIRECT = "llm_credential.base_url_redirect"
    KEY_REQUIRED = "llm_credential.base_url_key_required"


@dataclass(frozen=True)
class FieldError:
    """One per-field problem from a validation failure.

    The cloud gateway reports these in the ``errors[]`` array of its RFC 9457
    ``application/problem+json`` body.
    """

    field: str
    message: str
    #: A stable per-field code, when the server sends one.
    code: Optional[str] = None


class BrainHttpError(Exception):
    """A Brain HTTP edge failure.

    Mirrors the Rust ``BrainHttpError`` and TypeScript ``BrainHttpError``:
    ``status`` (int, ``0`` for transport failures), ``code`` (str), ``message``.
    """

    def __init__(
        self,
        status: int,
        code: str,
        message: str,
        field_errors: Sequence[FieldError] = (),
        engine_code: Optional[str] = None,
    ) -> None:
        super().__init__(f"[{status} {code}] {message}")
        self.status = status
        self.code = code
        self.message = message
        #: Per-field problems when the server reports them. Both the edge's
        #: ``{"error": {…}}`` envelope and the gateway's problem+json populate
        #: this field; it is empty when the failure is not field-level.
        self.field_errors: tuple[FieldError, ...] = tuple(field_errors)
        #: The engine's own code slug beside the HTTP-level ``code``, present
        #: only when the server sent one.
        self.engine_code = engine_code
        self.server_request_id: int | None = None
        self.receipt: HttpReceipt | None = None
        self.expected: object = None
        self.actual: object = None
        # A server `Retry-After` hint in SECONDS, when the response carried one
        # and it was in the integer form. Declared here rather than attached
        # dynamically at the raise site: the retry scheduler read it back with
        # `getattr(err, "retry_after", None)`, so a rename or a typo on either
        # side would silently fall back to the computed backoff and nothing
        # would fail. Rust and TypeScript spell the same hint `retry_after_ms`
        # in milliseconds; seconds is what `time.sleep` takes.
        self.retry_after: float | None = None


    @property
    def llm_credential_base_url_problem(self) -> LlmCredentialBaseUrlProblem | None:
        """Decode a known provider URL problem: an HTTP 422 URL refusal, or the
        HTTP 409 refusal of a keyless provider or URL change."""
        try:
            problem = LlmCredentialBaseUrlProblem(self.code)
        except ValueError:
            return None
        expected = 409 if problem is LlmCredentialBaseUrlProblem.KEY_REQUIRED else 422
        return problem if self.status == expected else None


class InsecureTransport(_InsecureTransport, BrainHttpError):
    """The HTTP client refused to send a provider key over an insecure transport."""

    def __init__(self) -> None:
        BrainHttpError.__init__(self, 0, "insecure_transport", INSECURE_TRANSPORT_MESSAGE)
        self.args = (self.message,)


def _is_gateway_refusal(err: BaseException, status: int, code: str) -> bool:
    """Whether ``err`` is the server's ``status`` refusal with problem ``code``."""
    return isinstance(err, BrainHttpError) and err.status == status and err.code == code


def is_space_not_found(err: BaseException) -> bool:
    """Whether the request named a space that does not exist: the gateway's
    ``404 space.not_found`` for a space the key may not create, or the engine's
    refusal of a space that was never created (``engine_code``
    ``"invalid_argument"`` and a message starting ``"space not found"``).
    Create the space (:meth:`BrainHttpClient.create_space`), or use a namespace
    key with ``space:create``, before reading or writing in it; a retry without
    that fails the same way.
    """
    return _is_gateway_refusal(err, 404, "space.not_found") or (
        isinstance(err, BrainHttpError)
        and err.engine_code == ENGINE_INVALID_ARGUMENT
        and err.message.startswith(SPACE_NOT_FOUND_PREFIX)
    )


def is_space_required(err: BaseException) -> bool:
    """Whether a namespace key sent a memory request without ``X-Brain-Space``:
    ``400 scope.space_required``. A namespace key has no default space; name
    one with ``space=`` or :meth:`BrainHttpClient.with_space`.
    """
    return _is_gateway_refusal(err, 400, "scope.space_required")


def is_space_invalid(err: BaseException) -> bool:
    """Whether ``X-Brain-Space`` is neither a space UUID nor a slug:
    ``400 scope.space_invalid``. ``space=`` and :meth:`BrainHttpClient.with_space`
    refuse such a value before sending, so this comes from a header set
    outside the SDK.
    """
    return _is_gateway_refusal(err, 400, "scope.space_invalid")


def is_space_not_applicable(err: BaseException) -> bool:
    """Whether a namespace-level route received ``X-Brain-Space``:
    ``400 scope.space_not_applicable``. The provider credential and the
    analytics routes belong to the namespace, not to one space.
    """
    return _is_gateway_refusal(err, 400, "scope.space_not_applicable")


def is_space_forbidden(err: BaseException) -> bool:
    """Whether a space key named a space other than its own:
    ``403 scope.space_forbidden``. A space key addresses only the space it was
    minted for; no retry succeeds with the same key and space.
    """
    return _is_gateway_refusal(err, 403, "scope.space_forbidden")


def is_space_limit_reached(err: BaseException) -> bool:
    """Whether creating the named space on first use would exceed the
    namespace's space limit: ``403 space.limit_reached``. Address an existing
    space, or delete one, before naming a new slug.
    """
    return _is_gateway_refusal(err, 403, "space.limit_reached")


def is_unsupported_on_exact_space(err: BaseException) -> bool:
    """Whether the HTTP error carries engine code ``"exact_space_unsupported"``.

    This refusal is terminal for the requested operation.
    """
    return isinstance(err, BrainHttpError) and err.engine_code == "exact_space_unsupported"
