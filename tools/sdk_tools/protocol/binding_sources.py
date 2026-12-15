"""Extract Python and TypeScript declarations and normalize wire type shapes."""

from __future__ import annotations

import re


def is_validated_string(definition: dict) -> bool:
    return (
        definition.get("kind") == "validated_string_newtype"
        and definition.get("serde", {}).get("try_from") == "String"
    )


def rust_shape(ty: str, ref: dict) -> str:
    """Reduce a Rust wire type to `opt`/`list`/`scalar` structure."""
    ty = ty.strip()
    m = re.match(r"^Option<(.+)>$", ty)
    if m:
        return f"opt({rust_shape(m.group(1), ref)})"
    m = re.match(r"^Vec<(.+)>$", ty)
    if m:
        inner = m.group(1).strip()
        return "blob" if inner == "u8" else f"list({rust_shape(inner, ref)})"
    if re.match(r"^\[u8; ?\d+\]$", ty):
        return "blob"
    if ty in ("String", "str", "&str") or is_validated_string(
        ref["structs"].get(ty, {})
    ):
        return "str"
    if ty == "bool":
        return "bool"
    if re.match(r"^[uif]\d+$", ty):
        return "num"
    return "scalar"


def _py_shape(ty: str, string_enums: set[str]) -> str:
    ty = ty.strip()
    m = re.fullmatch(r"Optional\[(.+)\]|(.+)\|\s*None|None\s*\|\s*(.+)", ty)
    if m:
        return f"opt({_py_shape(m.group(m.lastindex), string_enums)})"
    m = re.match(r"^(?:list|List)\[(.+)\]$", ty)
    if m:
        return f"list({_py_shape(m.group(1), string_enums)})"
    if ty in ("bytes", "bytearray"):
        return "blob"
    if ty == "str" or ty in string_enums:
        return "str"
    if ty == "bool":
        return "bool"
    if ty in ("int", "float"):
        return "num"
    return "scalar"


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
        return "blob" if inner == "Uint8Array" else f"list({_ts_shape(inner, aliases)})"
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
    string_enums = set(re.findall(r"^class (\w+)\(str,\s*Enum\):", text, re.M))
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
        if preceding.startswith("@dataclass"):
            fields = []
            for fm in re.finditer(r"^    (\w+)\s*:\s*([^=\n]+?)(?:\s*=.*)?$", decls, re.M):
                fname = fm.group(1)
                fty = fm.group(2).split("#", 1)[0].strip().strip('"')
                if fname.startswith("_") or re.match(
                    r"(?:typing\.)?ClassVar\s*\[", fty
                ):
                    continue
                has_default = "=" in fm.group(0).split(":", 1)[1]
                fields.append(
                    {
                        "name": fname,
                        "shape": _py_shape(fty, string_enums),
                        "default": has_default,
                    }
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


def _ts_fields(body: str, aliases: dict[str, str]) -> list[dict]:
    fields = []
    for match in re.finditer(r"^\s{2}(\w+)(\??)\s*:\s*([^;]+);", body, re.M):
        name, optional, annotation = match.groups()
        shape = _ts_shape(annotation, aliases)
        field = {"name": name, "shape": shape}
        if optional and not shape.startswith("opt("):
            field.update(shape=f"opt({shape})", optional_key=True)
        fields.append(field)
    return fields


def _ts_variant_fields(body: str, aliases: dict[str, str]) -> list[dict]:
    """Project the keys of an intersection's inline object union."""
    variants = re.findall(r"\|\s*\{([^{}]*)\}", body)
    if not variants or re.sub(r"\|\s*\{[^{}]*\}", "", body).strip():
        return []
    by_key: dict[str, list[str]] = {}
    for variant in variants:
        for declaration in variant.strip().split(";"):
            if not declaration.strip():
                continue
            match = re.fullmatch(r"\s*(\w+)(\??)\s*:\s*(.+?)\s*", declaration)
            if not match:
                return []
            name, optional, annotation = match.groups()
            if re.fullmatch(r'"[^"]+"(?:\s*\|\s*"[^"]+")*', annotation):
                annotation = "string"
            shape = _ts_shape(annotation, aliases)
            if optional and not shape.startswith("opt("):
                shape = f"opt({shape})"
            by_key.setdefault(name, []).append(shape)

    fields = []
    for name, shapes in by_key.items():
        shape = (
            shapes[0] if len(set(shapes)) == 1 else "union(" + ",".join(shapes) + ")"
        )
        if len(shapes) < len(variants) and not shape.startswith("opt("):
            shape = f"opt({shape})"
        fields.append({"name": name, "shape": shape, "unordered": True})
    return fields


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

    for m in re.finditer(r"^export interface (\w+)(?:<[\w, ]+>)?\s*\{", text, re.M):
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
        fields = _ts_fields(body, aliases)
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
        fields = _ts_fields(body, aliases)
        variants = re.match(r"\s*&\s*\(([^()]*)\);", text[j + 1 :])
        if variants:
            fields.extend(_ts_variant_fields(variants.group(1), aliases))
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
    inner = re.sub(r"^(?:Option|Vec)<(.+)>$", r"\1", ty.strip())
    e = ref["enums"].get(inner)
    if e and e["encoding"] == "tagged":
        has_payload = any("payload" in v or "struct" in v for v in e["variants"])
        leaf = "str_or_map" if has_payload else "str"
        return rust_shape(ty, ref).replace("scalar", leaf)
    return rust_shape(ty, ref)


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
    if want.startswith("opt(") and got.startswith("opt("):
        return shapes_compatible(want[4:-1], got[4:-1])
    return False
