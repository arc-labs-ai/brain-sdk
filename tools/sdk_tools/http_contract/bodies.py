"""Decide whether a client method puts a request body on the wire.

Every client routes its calls through private transport helpers. A helper's
own signature names the `path` parameter and either a `body` parameter (the
body itself) or a `request` parameter (TypeScript's request shape, whose
`body` key is the body). The argument in that position at a route's call site
says whether the call sends a body:

    always  a body is sent on every call
    maybe   whether one is sent depends on the caller
    never   no body is sent
    None    the call does not go through a helper this module can read
"""

from __future__ import annotations

import ast
import re

ALWAYS, MAYBE, NEVER = "always", "maybe", "never"

# A helper's request position, relative to its `path` parameter.
#   ("body", n)     the argument n places after the path is the body
#   ("request", n)  the argument n places after the path is a request shape
#   None            the helper takes no body at all
Helper = tuple[str, int] | None

_HELPER_HEAD = {
    "rust": re.compile(r"\bfn (\w+)(?:<[^>{]*>)?\("),
    "typescript": re.compile(r"^  (?:private |protected )?(?:async )?(\w+)(?:<[^>\n]*>)?\(", re.M),
}
_CALLEE = re.compile(r"self\.(\w+)(?:::<.*?>)?\s*$|this\.(\w+)(?:<.*?>)?\s*$")


def _closing(text: str, start: int) -> int:
    depth = 0
    for i in range(start, len(text)):
        if text[i] in "([{":
            depth += 1
        elif text[i] in ")]}":
            depth -= 1
            if depth == 0:
                return i
    return len(text)


def _split_args(text: str) -> list[tuple[int, int]]:
    """`(start, end)` of each top-level comma-separated argument in `text`."""
    spans, depth, start, quote = [], 0, 0, ""
    i = 0
    while i < len(text):
        c = text[i]
        if quote:
            if c == "\\":
                i += 1
            elif c == quote:
                quote = ""
        elif c in "\"'`":
            quote = c
        elif c in "([{<" and not (c == "<" and depth == 0 and text[i - 1 : i] == " "):
            depth += 1
        elif c in ")]}>" and not (c == ">" and text[i - 1 : i] in ("=", "-")):
            depth -= 1
        elif c == "," and depth == 0:
            spans.append((start, i))
            start = i + 1
        i += 1
    if text[start:].strip():
        spans.append((start, len(text)))
    return spans


def helper_positions(client: str, lang: str) -> dict[str, Helper]:
    """Each Rust or TypeScript helper taking a `path`, and where its body goes."""
    out: dict[str, Helper] = {}
    for m in _HELPER_HEAD[lang].finditer(client):
        open_paren = m.end() - 1
        params = client[open_paren + 1 : _closing(client, open_paren)]
        names = []
        for start, end in _split_args(params):
            name = re.match(r"\s*(?:mut\s+)?(\w+)\??\s*:", params[start:end])
            if name:
                names.append(name.group(1))
        if "path" not in names:
            continue
        path = names.index("path")
        if "body" in names:
            out[m.group(1)] = ("body", names.index("body") - path)
        elif "request" in names:
            out[m.group(1)] = ("request", names.index("request") - path)
        else:
            out[m.group(1)] = None
    return out


def _expression(arg: str, lang: str) -> str:
    """`always`, `maybe` or `never` for a body argument's source text."""
    arg = arg.strip()
    if re.fullmatch(r"None(?:::<.*>)?|undefined", arg, re.S):
        return NEVER
    if lang == "rust":
        return ALWAYS if arg.startswith("Some(") else MAYBE
    if "??" in arg or arg.startswith(("{", "[")):
        return ALWAYS
    return MAYBE


def _request_shape(arg: str) -> str:
    """A TypeScript request shape sends a body only through its `body` key."""
    arg = arg.strip()
    if not arg.startswith("{"):
        return MAYBE
    inner = arg[1 : _closing(arg, 0)]
    spread = False
    for start, end in _split_args(inner):
        member = inner[start:end].strip()
        if member.startswith("..."):
            spread = True
        elif member == "body":
            return MAYBE
        elif key := re.match(r"body\s*:\s*", member):
            return _expression(member[key.end():], "typescript")
    return MAYBE if spread else NEVER


def call_body(body: str, call_start: int, helpers: dict[str, Helper], lang: str) -> str | None:
    """Classify the body sent by the helper call holding the method at `call_start`."""
    depth = 0
    for open_paren in range(call_start - 1, -1, -1):
        c = body[open_paren]
        if c in ")]}":
            depth += 1
        elif c in "([{":
            if depth == 0:
                break
            depth -= 1
    else:
        return None
    callee = _CALLEE.search(body[:open_paren])
    name = callee and (callee.group(1) or callee.group(2))
    if not name or name not in helpers:
        return None
    helper = helpers[name]
    if helper is None:
        return NEVER
    kind, offset = helper
    args_text = body[open_paren + 1 : _closing(body, open_paren)]
    spans = _split_args(args_text)
    rel = call_start - open_paren - 1
    method = next((i for i, (s, e) in enumerate(spans) if s <= rel < e), None)
    if method is None:
        return None
    index = method + 1 + offset
    if index >= len(spans):
        return NEVER
    arg = args_text[slice(*spans[index])]
    return _request_shape(arg) if kind == "request" else _expression(arg, lang)


def _py_expression(node: ast.expr | None) -> str:
    if node is None or (isinstance(node, ast.Constant) and node.value is None):
        return NEVER
    if isinstance(node, ast.IfExp):
        branches = {_py_expression(node.body), _py_expression(node.orelse)}
        return branches.pop() if len(branches) == 1 else MAYBE
    if isinstance(node, (ast.Name, ast.Attribute, ast.Subscript)):
        return MAYBE
    return ALWAYS


def py_call_body(call: ast.Call, helpers: dict[str, ast.FunctionDef]) -> str | None:
    """Classify the body a Python transport call sends."""
    func = call.func
    if not (
        isinstance(func, ast.Attribute)
        and isinstance(func.value, ast.Name)
        and func.value.id == "self"
        and func.attr in helpers
    ):
        return None
    params = helpers[func.attr].args
    names = [a.arg for a in params.args][1:]
    if "body" not in names:
        return NEVER
    index = names.index("body")
    if index < len(call.args):
        return _py_expression(call.args[index])
    keyword = next((k.value for k in call.keywords if k.arg == "body"), None)
    if keyword is not None:
        return _py_expression(keyword)
    defaults = params.defaults
    first_default = len(params.args) - len(defaults)
    default = index + 1 - first_default
    return _py_expression(defaults[default] if default >= 0 else None)
