"""Errors raised by the HTTP client."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Optional

from brain_db_sdk.errors import INSECURE_TRANSPORT_MESSAGE
from brain_db_sdk.errors import InsecureTransport as _InsecureTransport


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
        # A server `Retry-After` hint in SECONDS, when the response carried one
        # and it was in the integer form. Declared here rather than attached
        # dynamically at the raise site: the retry scheduler read it back with
        # `getattr(err, "retry_after", None)`, so a rename or a typo on either
        # side would silently fall back to the computed backoff and nothing
        # would fail. Rust and TypeScript spell the same hint `retry_after_ms`
        # in milliseconds; seconds is what `time.sleep` takes.
        self.retry_after: float | None = None


class InsecureTransport(_InsecureTransport, BrainHttpError):
    """The HTTP client refused to send a provider key over an insecure transport."""

    def __init__(self) -> None:
        BrainHttpError.__init__(self, 0, "insecure_transport", INSECURE_TRANSPORT_MESSAGE)
        self.args = (self.message,)
