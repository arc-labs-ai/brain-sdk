"""Read route literals and normalize parameterized paths."""

from __future__ import annotations

import re
from pathlib import Path


# Where each SDK's HTTP client lives, and how a route literal appears in it.
# Only path string literals are parsed — the most reliable thing in any of the
# three languages — and the method is read from the surrounding call.
CLIENTS = {
    "rust": Path("rust/src/http/client.rs"),
    "python": Path("python/src/brain_db_sdk/http/client.py"),
    "typescript": Path("typescript/src/http/client.ts"),
}

# Where each SDK declares the request/response types those clients name. The
# field check reads these; the route check does not need them.
TYPES = {
    "rust": Path("rust/src/http/types.rs"),
    "python": Path("python/src/brain_db_sdk/http/types.py"),
    "typescript": Path("typescript/src/http/types.ts"),
}
TS_JSON = Path("typescript/src/http/json.ts")

# All three clients pass the method and the path as adjacent arguments to one
# call:
#     rust    self.request(Method::POST, "/v1/memories", Some(input), true)
#     python  self._request("POST", "/v1/memories", body, idempotent=True)
#     ts      this.request("POST", "/v1/memories", input)
ROUTE_CALL = re.compile(
    r"""(?:Method::)?["']?\b(GET|POST|PUT|DELETE|PATCH)\b["']?\s*,\s*"""
    # A string prefix or wrapper may sit between the comma and the quote:
    #   python  f"/v1/entities/{id}"        f-string
    #   rust    format!("/v1/entities/{}")  macro
    #   rust    &format!(...)               borrowed
    r"""(?:&?\s*format!\(\s*)?[a-zA-Z]{0,2}["'`](/v1/[^"'`]*)["'`]""",
    re.I,
)


def normalize(path: str) -> str:
    """Collapse every interpolation form to the manifest's `{id}` placeholder."""
    path = re.sub(r"\$\{[^}]*\}", "{id}", path)  # TS template
    path = re.sub(r"\{[^}]*\}", "{id}", path)  # Rust/Python format braces
    path = path.replace("{}", "{id}")  # bare Rust positional
    return path.rstrip("/") or "/"


def routes_in(source: str) -> set[tuple[str, str]]:
    """`(METHOD, path)` pairs a client source declares."""
    return {
        (meth.upper(), normalize(path)) for meth, path in ROUTE_CALL.findall(source)
    }
