"""Parse and safely render Brain connection URLs."""

from __future__ import annotations

import ipaddress
import os
import string
from dataclasses import dataclass, field
from typing import TypedDict
from urllib.parse import urlsplit

from .client import Auth, ClientConfig
from .errors import ConnectionUrlError

_SCHEMES: dict[str, tuple[str, int, int]] = {
    "brain": ("wire", 18080, 18080),
    "brain+https": ("http", 443, 80),
}
_SSL_MODES = {"verify-full", "require", "disable"}
_PARAMS = {"sslmode", "connect_timeout_ms", "request_timeout_ms"}
_UNRESERVED = frozenset(string.ascii_letters + string.digits + "-._~")


def _refuse(code: str, message: str) -> ConnectionUrlError:
    return ConnectionUrlError(code, message)


def _is_loopback(host: str) -> bool:
    if host.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


class _HttpOptionsRequired(TypedDict):
    """Always present: a credential and the edge to send it to."""

    api_key: str
    base_url: str


class HttpOptions(_HttpOptionsRequired, total=False):
    """What `BrainHttpClient` is constructed from.

    `timeout` is absent when the URL names none, so the client keeps its own
    default rather than being handed one the URL never carried. Split across
    two classes because `NotRequired` needs 3.11 and this package supports
    3.10 without `typing_extensions`.
    """

    timeout: float


@dataclass(frozen=True)
class BrainUrl:
    """A validated Brain endpoint with redacted debug and display forms."""

    endpoint: str
    host: str
    port: int
    namespace: str | None
    sslmode: str
    connect_timeout_ms: int | None
    request_timeout_ms: int | None
    _credential: str = field(repr=False, compare=False)

    @classmethod
    def parse(cls, value: str) -> BrainUrl:
        """Parse one Brain connection URL."""
        if not isinstance(value, str):
            raise _refuse("unsupported_scheme", "Brain URL must include a brain scheme")

        try:
            parts = urlsplit(value)
        except ValueError as exc:
            raise _refuse("unsupported_scheme", f"invalid Brain URL scheme: {exc}") from exc

        scheme = parts.scheme.lower()
        if scheme not in _SCHEMES:
            raise _refuse("unsupported_scheme", "Brain URL scheme must be brain or brain+https")
        endpoint, default_port, disable_port = _SCHEMES[scheme]
        if parts.fragment:
            raise _refuse("fragment_present", "Brain URLs must not contain a fragment")

        netloc = parts.netloc
        if "@" not in netloc:
            raise _refuse("missing_credential", "Brain URL is missing its credential")
        userinfo, _authority = netloc.rsplit("@", 1)
        if ":" in userinfo:
            raise _refuse("credential_two_slot", "Brain credentials have no username/password slot")
        if not userinfo:
            raise _refuse("missing_credential", "Brain URL is missing its credential")
        if "%" in userinfo:
            raise _refuse(
                "credential_encoding", "Brain credentials must not contain percent encoding"
            )
        if not userinfo.startswith("brain_"):
            raise _refuse("credential_prefix", "Brain credential must start with brain_")
        secret = userinfo[len("brain_") :]
        if len(secret) < 20:
            raise _refuse("credential_too_short", "Brain credential is truncated")
        if any(char not in _UNRESERVED for char in userinfo):
            raise _refuse("credential_encoding", "Brain credentials must use unencoded characters")

        try:
            host = parts.hostname
            explicit_port = parts.port
        except ValueError as exc:
            raise _refuse("invalid_port", "Brain URL port is invalid") from exc
        if not host:
            raise _refuse("missing_host", "Brain URL is missing its host")
        host = host.lower()

        authority = netloc.rsplit("@", 1)[1]
        if authority.endswith(":") or (
            ":" in authority
            and not authority.startswith("[")
            and authority.count(":") == 1
            and explicit_port is None
        ):
            raise _refuse("invalid_port", "Brain URL port is invalid")
        port = default_port if explicit_port is None else explicit_port
        if not 1 <= port <= 65535:
            raise _refuse("invalid_port", "Brain URL port must be between 1 and 65535")

        path = parts.path
        if path in ("", "/"):
            namespace = None
        else:
            if not path.startswith("/") or path.count("/") != 1 or ":" in path:
                raise _refuse("space_in_path", "spaces belong per request, not in a Brain URL path")
            namespace = path[1:]
            if not namespace or any(
                char not in (string.ascii_letters + string.digits + "-_") for char in namespace
            ):
                raise _refuse("invalid_namespace", "Brain URL namespace is invalid")

        query: dict[str, str] = {}
        if parts.query:
            for item in parts.query.split("&"):
                name, separator, current = item.partition("=")
                if not separator:
                    current = ""
                if name in query:
                    raise _refuse("duplicate_param", f"Brain URL parameter {name!r} is duplicated")
                if name not in _PARAMS:
                    if name == "space":
                        raise _refuse(
                            "space_param",
                            "a space is selected per request, not in a connection URL",
                        )
                    if name == "namespace":
                        raise _refuse(
                            "unknown_param",
                            "a namespace belongs in the URL path, not a parameter",
                        )
                    raise _refuse("unknown_param", f"unknown Brain URL parameter {name!r}")
                query[name] = current

        sslmode = query.get("sslmode", "verify-full")
        if sslmode not in _SSL_MODES:
            raise _refuse(
                "sslmode_unsupported", "Brain sslmode must be verify-full, require, or disable"
            )
        if sslmode == "disable" and not _is_loopback(host):
            raise _refuse(
                "plaintext_remote_host", "sslmode=disable is allowed only for a loopback host"
            )
        if sslmode == "disable" and explicit_port is None:
            port = disable_port

        timeouts: dict[str, int | None] = {}
        for name in ("connect_timeout_ms", "request_timeout_ms"):
            raw = query.get(name)
            if raw is None:
                timeouts[name] = None
                continue
            if not raw.isdigit() or int(raw) <= 0:
                raise _refuse(
                    "invalid_timeout", f"{name} must be a positive integer in milliseconds"
                )
            timeouts[name] = int(raw)

        return cls(
            endpoint=endpoint,
            host=host,
            port=port,
            namespace=namespace,
            sslmode=sslmode,
            connect_timeout_ms=timeouts["connect_timeout_ms"],
            request_timeout_ms=timeouts["request_timeout_ms"],
            _credential=userinfo,
        )

    @classmethod
    def from_env(cls) -> BrainUrl:
        """Parse the documented ``BRAIN_URL`` environment variable."""
        value = os.environ.get("BRAIN_URL")
        if value is None:
            raise _refuse("missing_env", "BRAIN_URL is not set")
        return cls.parse(value)

    def to_parts(self) -> tuple[str, int, ClientConfig]:
        """Return the existing client's host, port, and configuration seam."""
        return (
            self.host,
            self.port,
            ClientConfig(
                auth=Auth.token(self._credential.encode("ascii")),
                connect_timeout=None
                if self.connect_timeout_ms is None
                else self.connect_timeout_ms / 1000,
                request_timeout=None
                if self.request_timeout_ms is None
                else self.request_timeout_ms / 1000,
                tls=self.sslmode != "disable",
                tls_server_name=self.host if self.sslmode == "verify-full" else None,
            ),
        )

    def to_http_options(self) -> HttpOptions:
        """Consume this URL's HTTP configuration without exposing a getter."""
        if self.endpoint != "http":
            raise _refuse(
                "unsupported_scheme",
                "the wire scheme addresses the native data plane; brain+https:// addresses the HTTP edge",
            )
        host = f"[{self.host}]" if ":" in self.host else self.host
        options: HttpOptions = {
            "api_key": self._credential,
            "base_url": f"{'http' if self.sslmode == 'disable' else 'https'}://{host}:{self.port}",
        }
        if self.request_timeout_ms is not None:
            options["timeout"] = self.request_timeout_ms / 1000
        return options

    def __str__(self) -> str:
        scheme = "brain" if self.endpoint == "wire" else "brain+https"
        host = f"[{self.host}]" if ":" in self.host else self.host
        path = "" if self.namespace is None else f"/{self.namespace}"
        params = [f"sslmode={self.sslmode}"]
        if self.connect_timeout_ms is not None:
            params.append(f"connect_timeout_ms={self.connect_timeout_ms}")
        if self.request_timeout_ms is not None:
            params.append(f"request_timeout_ms={self.request_timeout_ms}")
        return f"{scheme}://{self._credential[:14]}…@{host}:{self.port}{path}?{'&'.join(params)}"

    def __repr__(self) -> str:
        return f"BrainUrl({str(self)!r})"


__all__ = ["BrainUrl"]
