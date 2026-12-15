"""Read declared SDK types and bind them to HTTP client routes."""

from __future__ import annotations

import ast
import re

from sdk_tools.shared import camel_to_snake

from .routes import ROUTE_CALL, normalize


def strip_comments(text: str, backtick: bool = False) -> str:
    """Blank out `//` and `/* */` comments without touching string literals.

    Blanking preserves source offsets and leaves URLs in strings intact.
    """
    out = list(text)
    i, n = 0, len(text)
    quotes = "\"'" + ("`" if backtick else "")
    while i < n:
        c = text[i]
        if c in quotes:
            q = c
            i += 1
            while i < n and text[i] != q:
                i += 2 if text[i] == "\\" else 1
            i += 1
        elif c == "/" and i + 1 < n and text[i + 1] == "/":
            while i < n and text[i] != "\n":
                out[i] = " "
                i += 1
        elif c == "/" and i + 1 < n and text[i + 1] == "*":
            while i < n and not (text[i] == "*" and i + 1 < n and text[i + 1] == "/"):
                if text[i] != "\n":
                    out[i] = " "
                i += 1
            out[i : i + 2] = "  "
            i += 2
        else:
            i += 1
    return "".join(out)


def _match(text: str, start: int, opener: str, closer: str) -> int:
    """Index of the delimiter closing the one at `start`, or `len(text)`."""
    depth = 0
    for i in range(start, len(text)):
        if text[i] == opener:
            depth += 1
        elif text[i] == closer:
            depth -= 1
            if depth == 0:
                return i
    return len(text)


def _blocks(text: str, head: re.Pattern[str]) -> list[tuple[str, str, str]]:
    """`(name, signature, body)` for each `head` match, delimited by braces.

    The closing brace ends the body before any prose for the next method.
    """
    out = []
    for m in head.finditer(text):
        args_open = text.index("(", m.end() - 1)
        args_close = _match(text, args_open, "(", ")")
        brace = text.find("{", args_close)
        if brace < 0:
            continue
        end = _match(text, brace, "{", "}")
        out.append((m.group(1), text[m.start() : brace], text[brace : end + 1]))
    return out


def rust_kind(ty: str) -> str:
    ty = ty.strip().rstrip(",").strip()
    m = re.fullmatch(r"Option<(.*)>", ty)
    if m:
        return rust_kind(m.group(1))
    if re.fullmatch(r"Vec<.*>", ty):
        return "list"
    if ty in ("String", "&str"):
        return "string"
    if re.fullmatch(r"[iu](8|16|32|64|128)|usize|isize", ty):
        return "int"
    if ty in ("f32", "f64"):
        return "float"
    if ty == "bool":
        return "bool"
    return "?"  # a nested DTO, a map, a serde_json::Value — not comparable


def rust_types(text: str) -> dict[str, dict[str, str]]:
    """`{struct: {wire_name: kind}}` from the SDK's own `types.rs`."""
    out: dict[str, dict[str, str]] = {}
    for m in re.finditer(r"pub struct (\w+)\s*\{(.*?)\n\}", text, re.DOTALL):
        fields: dict[str, str] = {}
        for fm in re.finditer(
            r"^[ \t]*((?:#\[serde\([^\]]*\)\]\s*)*)"
            r"(?:pub(?:\([^\n)]*\))?[ \t]+)?(\w+):\s*(.+?),?\s*$",
            m.group(2),
            re.MULTILINE,
        ):
            attrs, name, ty = fm.group(1), fm.group(2), fm.group(3)
            if re.search(r"\bskip\b(?!_serializing_if)", attrs):
                continue  # never reaches the wire, so the edge cannot declare it
            rename = re.search(r'rename\s*=\s*"([^"]+)"', attrs)
            decimal = re.search(
                r'\b(?:deserialize_with\s*=\s*"decimal_u64|'
                r'serialize_with\s*=\s*"as_decimal)((?:_\w+)?)"',
                attrs,
            )
            kind = rust_kind(ty)
            if decimal:
                kind = "list" if "vec" in decimal.group(1).split("_") else "string"
            fields[rename.group(1) if rename else name] = kind
        out[m.group(1)] = fields
    return out


def ts_kind(ty: str) -> str:
    ty = re.sub(r"\s*\|\s*(null|undefined)\b", "", ty.strip().rstrip(";")).strip()
    if ty.endswith("[]") or re.fullmatch(r"(Readonly)?Array<.*>", ty):
        return "list"
    if ty == "string":
        return "string"
    if ty == "number":
        return "number"  # TypeScript cannot tell int from float; see kinds_agree
    if ty == "bigint":
        return "bigint"  # unlike `number`, this one says "integer" and nothing else
    if ty == "boolean":
        return "bool"
    return "?"


def ts_decimal_keys(text: str, direction: str) -> frozenset[str]:
    """Read a transport key set as snake_case wire names."""
    name = f"DECIMAL_{direction.upper()}_KEYS"
    literal = re.search(
        rf"(?m)^const {name}\s*=\s*new Set\(\s*\[([^\]]*)\]\s*\);",
        text,
    )
    if literal is None:
        raise ValueError(f"missing {name} Set literal")
    keys = ast.literal_eval(f"[{literal.group(1)}]")
    if not all(isinstance(key, str) for key in keys):
        raise ValueError(f"{name} must contain only string literals")
    return frozenset(camel_to_snake(key) for key in keys)


def ts_types(
    text: str, decimal_keys: frozenset[str] = frozenset(), *, response: bool = True
) -> dict[str, dict[str, str]]:
    """`{interface: {wire_name: kind}}`, TypeScript's camelCase undone.

    Only top-level members are taken: a member whose type is an inline object
    contributes itself, not its innards.
    """
    out: dict[str, dict[str, str]] = {}
    decoders = {
        name: body
        for name, _, body in _blocks(text, re.compile(r"export function (decode\w+)\("))
    }
    for m in re.finditer(r"export interface (\w+)(?: extends [\w, ]+)?\s*\{", text):
        open_brace = text.index("{", m.end() - 1)
        body = text[open_brace + 1 : _match(text, open_brace, "{", "}")]
        fields: dict[str, str] = {}
        decoder = decoders.get(f"decode{m.group(1)}", "") if response else ""
        decimal_fields = set(
            re.findall(r"\b(\w+):\s*decimalU64\(\s*\w+\.\1\b", decoder)
        )
        depth = 0
        for line in body.split("\n"):
            fm = re.match(r"\s*(\w+)\??\s*:\s*(.+?);?\s*$", line)
            if fm and depth == 0:
                # HTTP wire names also separate capitals after capitals or underscores.
                member = re.sub(r"(?<=[^a-z0-9])(?=[A-Z])", "_", fm.group(1))
                wire = camel_to_snake(member)
                kind = ts_kind(fm.group(2))
                if fm.group(1) in decimal_fields or (
                    wire in decimal_keys and kind != "list"
                ):
                    kind = "string"
                fields[wire] = kind
            depth += line.count("{") + line.count("[") + line.count("(")
            depth -= line.count("}") + line.count("]") + line.count(")")
        out[m.group(1)] = fields
    return out


def py_kind(annotation: str) -> str:
    annotation = annotation.strip().strip("\"'")
    m = re.fullmatch(r"Optional\[(.*)\]", annotation) or re.fullmatch(
        r"Union\[(.*),\s*None\]", annotation
    )
    if m:
        return py_kind(m.group(1))
    if re.fullmatch(r"(list|List|Sequence|tuple|Tuple)\[.*\]", annotation):
        return "list"
    return {"str": "string", "int": "int", "float": "float", "bool": "bool"}.get(
        annotation, "?"
    )


def py_wire_name(attr: str) -> str:
    """`from_` is `from` on the wire — a Python keyword dodged, not a rename."""
    return attr[:-1] if attr.endswith("_") and not attr.startswith("_") else attr


def py_types(text: str) -> dict[str, dict[str, str]]:
    """`{dataclass: {wire_name: kind}}` from annotated class attributes."""
    out: dict[str, dict[str, str]] = {}
    for node in ast.parse(text).body:
        if isinstance(node, ast.ClassDef):
            fields = {
                py_wire_name(st.target.id): py_kind(ast.unparse(st.annotation))
                for st in node.body
                if isinstance(st, ast.AnnAssign) and isinstance(st.target, ast.Name)
            }
            for method in node.body:
                if (
                    not isinstance(method, ast.FunctionDef)
                    or method.name != "from_dict"
                ):
                    continue
                for assignment in ast.walk(method):
                    match assignment:
                        case ast.keyword(
                            arg=name,
                            value=ast.Call(
                                func=ast.Name(id="_decimal_uint"),
                                args=[
                                    ast.Subscript(slice=ast.Constant(value=wire))
                                    | ast.Call(
                                        func=ast.Attribute(attr="get"),
                                        args=[ast.Constant(value=wire), *_],
                                    ),
                                    *_,
                                ],
                            ),
                        ) if name in fields and name == wire:
                            fields[name] = "string"
            out[node.name] = fields
    return out


# Client method signatures identify the request and response types for each route.
def rust_bindings(client: str, declared: dict) -> dict:
    out: dict[tuple[str, str], list[dict]] = {}
    for name, sig, body in _blocks(client, re.compile(r"\n    pub async fn (\w+)\(")):
        call = ROUTE_CALL.search(body)
        if not call:
            continue
        key = (call.group(1).upper(), normalize(call.group(2)))
        req = [
            t for _, t in re.findall(r"(\w+)\s*:\s*&?\s*(\w+)", sig) if t in declared
        ]
        resp = re.search(r"->\s*Result<\s*(\w+)", sig)
        out.setdefault(key, []).append(
            {"method": name, "req": req, "resp": resp.group(1) if resp else None}
        )
    return out


def ts_bindings(client: str, declared: dict) -> dict:
    out: dict[tuple[str, str], list[dict]] = {}
    head = re.compile(r"\n  (?:async )?(\w+)(?:<[^>\n]*>)?\(")
    for name, sig, body in _blocks(client, head):
        call = ROUTE_CALL.search(body)
        if not call:
            continue
        key = (call.group(1).upper(), normalize(call.group(2)))
        req = [t for _, t in re.findall(r"(\w+)\??\s*:\s*(\w+)", sig) if t in declared]
        resp = re.search(r"Promise<\s*(\w+)", sig)
        out.setdefault(key, []).append(
            {"method": name, "req": req, "resp": resp.group(1) if resp else None}
        )
    return out


def py_bindings(client: str) -> dict:
    """Python has no request TYPES — filters are keyword arguments — so the
    request side is the set of KEYS the method puts on the wire.

    Reading the keyword names instead would report `entity_id` as a field the
    edge never declares on every parameterized route: it is a path segment, not
    a body key. The dict literal the method builds is what is actually sent, so
    it is compared directly, with one hop into the `_*_body` helpers that
    `create_statement` and `create_relation` share with their supersede twins.
    The transport itself is not followed — its header dict would contribute
    `authorization` to all 57 routes.
    """
    tree = ast.parse(client)
    cls = next(
        (
            n
            for n in ast.walk(tree)
            if isinstance(n, ast.ClassDef) and n.name == "BrainHttpClient"
        ),
        None,
    )
    if cls is None:
        return {}
    helpers = {
        fn.name: fn
        for fn in cls.body
        if isinstance(fn, ast.FunctionDef) and fn.name.startswith("_")
    }

    def sent_keys(fn: ast.FunctionDef, depth: int = 0) -> set[str]:
        keys: set[str] = set()
        for node in ast.walk(fn):
            if isinstance(node, ast.Dict):
                keys |= {
                    k.value
                    for k in node.keys
                    if isinstance(k, ast.Constant) and isinstance(k.value, str)
                }
            if (
                depth == 0
                and isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and isinstance(node.func.value, ast.Name)
                and node.func.value.id == "self"
                and node.func.attr.endswith(("_body", "_query"))
                and node.func.attr in helpers
            ):
                keys |= sent_keys(helpers[node.func.attr], depth + 1)
        return keys

    def route_of(fn: ast.FunctionDef) -> tuple[str, str] | None:
        # Read from the transport CALL, not from the function's source text:
        # several docstrings quote a `/v1/...` path in prose.
        for node in ast.walk(fn):
            if not (isinstance(node, ast.Call) and len(node.args) >= 2):
                continue
            meth, path = node.args[0], node.args[1]
            if not (isinstance(meth, ast.Constant) and isinstance(meth.value, str)):
                continue
            if isinstance(path, ast.Constant) and isinstance(path.value, str):
                literal = path.value
            elif isinstance(path, ast.JoinedStr):
                literal = "".join(
                    p.value if isinstance(p, ast.Constant) else "{id}"
                    for p in path.values
                )
            else:
                continue
            if literal.startswith("/v1/"):
                return meth.value.upper(), normalize(literal)
        return None

    out: dict[tuple[str, str], list[dict]] = {}
    for fn in cls.body:
        if not isinstance(fn, ast.FunctionDef) or fn.name.startswith("_"):
            continue
        key = route_of(fn)
        if key is None:
            continue
        out.setdefault(key, []).append(
            {
                "method": fn.name,
                "sent": sent_keys(fn),
                "resp": ast.unparse(fn.returns).strip() if fn.returns else None,
            }
        )
    return out
