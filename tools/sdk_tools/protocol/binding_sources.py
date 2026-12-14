"""Extract Python and TypeScript declarations and normalize wire type shapes."""

from __future__ import annotations

import ast
import re


def rust_shape(ty: str) -> str:
    """Reduce a Rust wire type to `opt`/`list`/`scalar` structure."""
    ty = ty.strip()
    m = re.match(r"^Option<(.+)>$", ty)
    if m:
        return f"opt({rust_shape(m.group(1))})"
    m = re.match(r"^BoundedRows<(.+), [A-Z_]+>$", ty)
    if m:
        return f"list({rust_shape(m.group(1))})"
    m = re.match(r"^Vec<(.+)>$", ty)
    if m:
        inner = m.group(1).strip()
        return "blob" if inner == "u8" else f"list({rust_shape(inner)})"
    if ty in {"EventEntityIdWire", "ServerRequestId", "SchemaGenerationId"}:
        return "blob"
    if re.match(r"^\[u8; ?\d+\]$", ty):
        return "blob"
    if ty in ("String", "str", "&str"):
        return "str"
    if ty == "bool":
        return "bool"
    if re.match(r"^[uif]\d+$", ty):
        return "num"
    return "scalar"


def _py_shape(ty: str, strings: set[str]) -> str:
    ty = ty.strip()
    # Strip bracketed arguments before looking for a top-level None arm.
    if ty.endswith(" | None") and _top_level_none(ty):
        return f"opt({_py_shape(ty.removesuffix(' | None'), strings)})"
    m = re.match(r"^Optional\[(.+)\]$", ty)
    if m:
        return f"opt({_py_shape(m.group(1), strings)})"
    m = re.match(r"^(?:list|List)\[(.+)\]$", ty)
    if m:
        return f"list({_py_shape(m.group(1), strings)})"
    if ty in ("bytes", "bytearray"):
        return "blob"
    if ty == "str" or ty in strings or _string_literals(ty):
        return "str"
    if ty == "bool":
        return "bool"
    if ty in ("int", "float"):
        return "num"
    return "scalar"


def _top_level_none(ty: str) -> bool:
    depth = 0
    for index, char in enumerate(ty):
        if char in "[(":
            depth += 1
        elif char in "])":
            depth -= 1
        elif char == "|" and depth == 0 and ty[index + 1:].strip() == "None":
            return True
    return False


def _string_literals(ty: str) -> bool:
    return re.fullmatch(r'Literal\[(?:\s*"[^"]+"\s*,?)+\]', ty) is not None


def _ts_shape(ty: str, aliases: dict[str, str]) -> str:
    ty = ty.strip().rstrip(";")
    seen = 0
    while ty in aliases and seen < 8:
        ty = aliases[ty]
        seen += 1
    # `X | null` is TypeScript's Option.
    parts = [p.strip() for p in re.split(r"\|(?![^<]*>)", ty)]
    if "null" in parts or "undefined" in parts:
        rest = [p for p in parts if p not in ("null", "undefined")]
        if rest:
            return f"opt({_ts_shape(' | '.join(rest), aliases)})"
    if ty == "Uint8Array":
        return "blob"
    m = re.match(r"^(.+)\[\]$", ty)
    if m:
        inner = m.group(1).strip()
        return f"list({_ts_shape(inner, aliases)})"
    m = re.match(r"^(?:Array|ReadonlyArray)<(.+)>$", ty)
    if m:
        return f"list({_ts_shape(m.group(1), aliases)})"
    if ty == "string":
        return "str"
    if ty == "boolean":
        return "bool"
    if ty in ("number", "bigint"):
        return "num"
    return "scalar"


# --- extractors ------------------------------------------------------------


def extract_python(text: str) -> dict:
    """`@dataclass` field declarations and int-constant enum classes."""
    structs: dict = {}
    enums: dict = {}
    strings = set()
    for statement in ast.parse(text).body:
        if not isinstance(statement, ast.Assign):
            continue
        if _string_literals(ast.unparse(statement.value).replace("'", '"')):
            strings.update(target.id for target in statement.targets if isinstance(target, ast.Name))
    # Match each class with its preceding decorator.
    starts = [m for m in re.finditer(r"^class (\w+)", text, re.M)]
    for i, m in enumerate(starts):
        name = m.group(1)
        end = starts[i + 1].start() if i + 1 < len(starts) else len(text)
        body = text[m.end() : end]
        # Stop at the first method: everything above is the field list.
        cut = re.search(r"\n    (?:def |@classmethod|@staticmethod)", body)
        decls = body[: cut.start()] if cut else body
        # Drop the docstring: a prose line like "Unlike X: ..." otherwise parses
        # as a field declaration.
        decls = re.sub(r'"""(?:.|\n)*?"""', "", decls)

        # The decorator sits on the line(s) directly above the `class`.
        preceding = text[:  m.start()].rstrip().rsplit("\n", 1)[-1].strip()
        if preceding.startswith("@dataclass") or re.match(r"\(TypedDict[,)]", body):
            fields = []
            for fm in re.finditer(r"^    (\w+)\s*:\s*([^=\n]+?)(?:\s*=.*)?$", decls, re.M):
                fname = fm.group(1)
                fty = fm.group(2).split("#", 1)[0].strip().strip('"')
                if fname.startswith("_"):
                    continue
                has_default = "=" in fm.group(0).split(":", 1)[1]
                fields.append(
                    {"name": fname, "shape": _py_shape(fty, strings), "default": has_default}
                )
            structs[name] = {"fields": fields}
        else:
            variants = [
                {"name": vm.group(1), "discriminant": int(vm.group(2), 0)}
                for vm in re.finditer(r"^    ([A-Z][A-Z0-9_]*)\s*=\s*(-?\w+)\s*$", decls, re.M)
            ]
            if variants:
                enums[name] = {"variants": variants}
    return {"structs": structs, "enums": enums}


def extract_typescript(text: str) -> dict:
    """TypeScript interfaces/object aliases and `as const` enum objects."""
    structs: dict = {}
    enums: dict = {}

    # Resolve aliases declared in this source before shaping fields.
    aliases: dict[str, str] = {}
    for m in re.finditer(r"^export type (\w+) = ([A-Za-z0-9_<>\[\]]+);\s*$", text, re.M):
        aliases[m.group(1)] = m.group(2)
    # A union of string literals is how TypeScript spells a unit-only tagged
    # enum; it is a string on the wire.
    for m in re.finditer(r'^export type (\w+) =((?:\s*\|?\s*"[^"]+")+);', text, re.M):
        aliases[m.group(1)] = "string"

    # A const array of text literals also defines a tagged unit enum.
    text_arrays = set(re.findall(
        r'^(?:export )?const (\w+) = \[(?:\s*"[^"]+"\s*,?)+\s*\] as const;', text, re.M
    ))
    for name, array in re.findall(
        r"^export type (\w+) = \(typeof (\w+)\)\[number\];", text, re.M
    ):
        if array in text_arrays:
            aliases[name] = "string"

    for m in re.finditer(r"export interface (\w+)(?:<[^>]+>)?\s*\{", text):
        name = m.group(1)
        depth = 0
        for j in range(m.end() - 1, len(text)):
            if text[j] == "{":
                depth += 1
            elif text[j] == "}":
                depth -= 1
                if depth == 0:
                    break
        body = text[m.end() : j]
        # Drop comments so a `//` or `/** */` cannot look like a property.
        body = re.sub(r"/\*.*?\*/", "", body, flags=re.S)
        body = re.sub(r"//[^\n]*", "", body)
        fields = []
        for fm in re.finditer(r"^\s{2}(\w+)(\??)\s*:\s*([^;]+);", body, re.M):
            shape = _ts_shape(fm.group(3), aliases)
            if fm.group(2) == "?" and not shape.startswith("opt("):
                shape = f"opt({shape})"
            fields.append({"name": fm.group(1), "shape": shape})
        structs[name] = {"fields": fields}

    # Object-shaped `export type` aliases are equivalent to interfaces.  The
    # SDK uses this form for empty-or-nearly-empty request bodies where an
    # interface would either be too permissive or less idiomatic, e.g.
    # `GetCapabilitiesRequest = { actAs?: ActAs | null }`.
    for m in re.finditer(r"export type (\w+)\s*=\s*\{", text):
        name = m.group(1)
        depth = 0
        for j in range(m.end() - 1, len(text)):
            if text[j] == "{":
                depth += 1
            elif text[j] == "}":
                depth -= 1
                if depth == 0:
                    break
        body = text[m.end() : j]
        body = re.sub(r"/\*.*?\*/", "", body, flags=re.S)
        body = re.sub(r"//[^\n]*", "", body)
        fields = []
        for fm in re.finditer(r"^\s{2}(\w+)(\??)\s*:\s*([^;]+);", body, re.M):
            shape = _ts_shape(fm.group(3), aliases)
            if fm.group(2) == "?" and not shape.startswith("opt("):
                shape = f"opt({shape})"
            fields.append({"name": fm.group(1), "shape": shape})
        structs[name] = {"fields": fields}

    # Record<string, never> represents a request body with no fields.
    for m in re.finditer(
        r"^export type (\w+) = Record<string,\s*never>;\s*$", text, re.M
    ):
        structs[m.group(1)] = {"fields": []}

    for m in re.finditer(r"export enum (\w+)\s*\{", text):
        depth = 0
        for j in range(m.end() - 1, len(text)):
            if text[j] == "{":
                depth += 1
            elif text[j] == "}":
                depth -= 1
                if depth == 0:
                    break
        body = re.sub(r"//[^\n]*", "", text[m.end() : j])
        variants = [
            {"name": vm.group(1), "discriminant": int(vm.group(2), 0)}
            for vm in re.finditer(r"(\w+)\s*=\s*(0x[0-9a-fA-F]+|\d+)", body)
        ]
        if variants:
            enums[m.group(1)] = {"variants": variants}

    for m in re.finditer(r"export const (\w+) = \{(.*?)\}\s*as const;", text, re.S):
        body = re.sub(r"//[^\n]*", "", m.group(2))
        variants = [
            {"name": vm.group(1), "discriminant": int(vm.group(2), 0)}
            for vm in re.finditer(r"(\w+)\s*:\s*(0x[0-9a-fA-F]+|\d+)\s*,", body)
        ]
        if variants:
            enums[m.group(1)] = {"variants": variants}
    return {"structs": structs, "enums": enums}


def leaf_agnostic(shape: str) -> str:
    """Collapse leaf distinctions the bindings cannot express.

    A repr enum is `MemoryKindWire` in Rust and a plain `int`/`number`
    elsewhere; a byte blob is `bytes`/`Uint8Array` whether the wire carries a
    CBOR byte string or an array of integers. Neither distinction survives into
    a Python annotation or a TS type, so comparing them here produces noise
    rather than signal. Both are pinned by the corpus, which compares bytes.
    """
    for leaf in ("scalar", "num"):
        shape = re.sub(rf"\b{leaf}\b", "leaf", shape)
    return shape


def enum_aware_shape(ty: str, ref: dict) -> str:
    """Shape a Rust type, resolving tagged enums to their binding-side form.

    A tagged enum with only unit variants encodes as a bare CBOR string, and the
    bindings model it as `str` / a string-literal union — correctly. One with a
    payload variant encodes as a single-key map for that variant, so a binding
    typing it `str` alone cannot express it.
    """
    ty = ty.strip()
    wrapped = re.fullmatch(r"(Option|Vec)<(.+)>", ty)
    if wrapped:
        outer, inner = wrapped.groups()
        if ty != "Vec<u8>":
            shape = enum_aware_shape(inner, ref)
            return f"{'opt' if outer == 'Option' else 'list'}({shape})"
    e = ref["enums"].get(ty)
    if e and e["encoding"] == "tagged":
        has_payload = any("payload" in v or "struct" in v for v in e["variants"])
        return "str_or_map" if has_payload else "str"
    newtype = ref["structs"].get(ty, {}).get("newtype")
    return enum_aware_shape(newtype, ref) if newtype else rust_shape(ty)


def shapes_compatible(want: str, got: str) -> bool:
    """Whether two collapsed shapes describe the same wire value.

    `blob` and `list(leaf)` are interchangeable: Rust's `Vec<u8>` encodes as a
    CBOR array of integers and `[u8; N]` as a byte string, but Python annotates
    both `bytes` and TypeScript both `Uint8Array`, and some fields are annotated
    `list[int]` instead. The distinction is real and is pinned by the corpus;
    it simply is not visible in a type annotation.
    """
    if want == got:
        return True
    blobbish = {"blob", "list(leaf)"}
    if want in blobbish and got in blobbish:
        return True
    # A tagged enum with a payload variant needs a union on the binding side;
    # `scalar` is what a union shapes to. A bare `str` is too narrow.
    if want == "str_or_map" and got in ("leaf", "scalar"):
        return True
    for container in ("opt", "list"):
        prefix = container + "("
        if want.startswith(prefix) and got.startswith(prefix):
            return shapes_compatible(want[len(prefix):-1], got[len(prefix):-1])
    return False
