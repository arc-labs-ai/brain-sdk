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
    if ty in {"EventEntityIdWire", "InspectCursor", "ServerRequestId", "SchemaGenerationId"}:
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
    statements = ast.parse(text).body
    strings = set()
    for statement in statements:
        if not isinstance(statement, ast.Assign):
            continue
        value = statement.value
        if _string_literals(ast.unparse(value).replace("'", '"')) or (
            isinstance(value, ast.Call)
            and isinstance(value.func, ast.Name) and value.func.id == "NewType"
            and len(value.args) == 2 and isinstance(value.args[1], ast.Name)
            and value.args[1].id == "str"
        ):
            strings.update(target.id for target in statement.targets if isinstance(target, ast.Name))
    typed_dicts: dict[str, list[dict]] = {}
    for cls in statements:
        if not isinstance(cls, ast.ClassDef):
            continue
        bases = [base.id for base in cls.bases if isinstance(base, ast.Name)]
        is_typed_dict = "TypedDict" in bases or any(base in typed_dicts for base in bases)
        is_dataclass = any(
            ast.unparse(decorator).split("(", 1)[0] == "dataclass"
            for decorator in cls.decorator_list
        )
        if is_typed_dict or is_dataclass:
            fields = [field for base in bases if base in typed_dicts for field in typed_dicts[base]]
            total = not any(
                keyword.arg == "total" and isinstance(keyword.value, ast.Constant)
                and keyword.value.value is False for keyword in cls.keywords
            )
            for field in cls.body:
                if not isinstance(field, ast.AnnAssign) or not isinstance(field.target, ast.Name):
                    continue
                if field.target.id.startswith("_"):
                    continue
                annotation = field.annotation
                if isinstance(annotation, ast.Constant) and isinstance(annotation.value, str):
                    annotation = ast.parse(annotation.value, mode="eval").body
                optional = is_typed_dict and not total
                if (
                    isinstance(annotation, ast.Subscript)
                    and isinstance(annotation.value, ast.Name)
                    and annotation.value.id in {"NotRequired", "Required"}
                ):
                    optional = annotation.value.id == "NotRequired"
                    annotation = annotation.slice
                shape = _py_shape(ast.unparse(annotation), strings)
                if optional and not shape.startswith("opt("):
                    shape = f"opt({shape})"
                fields.append({"name": field.target.id, "shape": shape,
                               "default": optional or field.value is not None})
            structs[cls.name] = {"fields": fields}
            if is_typed_dict:
                typed_dicts[cls.name] = fields
        else:
            variants = []
            for field in cls.body:
                if not isinstance(field, ast.Assign) or len(field.targets) != 1:
                    continue
                target = field.targets[0]
                if isinstance(target, ast.Name) and re.fullmatch(r"[A-Z][A-Z0-9_]*", target.id):
                    literal = field.value
                    sign = 1
                    if isinstance(literal, ast.UnaryOp) and isinstance(literal.op, ast.USub):
                        literal, sign = literal.operand, -1
                    if isinstance(literal, ast.Constant) and type(literal.value) is int:
                        value = sign * literal.value
                        variants.append({"name": target.id, "discriminant": value})
            if variants:
                enums[cls.name] = {"variants": variants}
    return {"structs": structs, "enums": enums}


def extract_typescript(text: str) -> dict:
    """TypeScript interfaces/object aliases and `as const` enum objects."""
    structs: dict = {}
    enums: dict = {}

    # Resolve aliases declared in this source before shaping fields.
    aliases: dict[str, str] = {}
    for m in re.finditer(r"^export type (\w+) = ([A-Za-z0-9_<>\[\]]+);\s*$", text, re.MULTILINE):
        aliases[m.group(1)] = m.group(2)
    # A union of string literals is how TypeScript spells a unit-only tagged
    # enum; it is a string on the wire.
    for m in re.finditer(r'^export type (\w+) =((?:\s*\|?\s*"[^"]+")+);', text, re.MULTILINE):
        aliases[m.group(1)] = "string"
    for name in re.findall(r"^export type (\w+) = `[^`\n]*`;", text, re.MULTILINE):
        aliases[name] = "string"

    # A const array of text literals also defines a tagged unit enum.
    text_arrays = set()
    element = r'"[^"]*"|\.\.\.\w+'
    literal_array = rf"\s*(?:(?:{element})\s*,\s*)*(?:{element})?\s*"
    for name, body in re.findall(
        r"^(?:export )?const (\w+) = \[([^;]*?)\] as const;", text, re.MULTILINE
    ):
        if not body.strip() or not re.fullmatch(literal_array, body):
            continue
        spreads = [value[3:] for value in re.findall(element, body) if value.startswith("...")]
        if all(array in text_arrays for array in spreads):
            text_arrays.add(name)
            aliases[f"(typeof {name})[number]"] = "string"
    for name, array in re.findall(
        r"^(?:export )?type (\w+) = \(typeof (\w+)\)\[number\];", text, re.MULTILINE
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
        body = re.sub(r"/\*.*?\*/", "", body, flags=re.DOTALL)
        body = re.sub(r"//[^\n]*", "", body)
        fields = []
        for fm in re.finditer(r"^\s{2}(\w+)(\??)\s*:\s*([^;]+);", body, re.MULTILINE):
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
        body = re.sub(r"/\*.*?\*/", "", body, flags=re.DOTALL)
        body = re.sub(r"//[^\n]*", "", body)
        fields = []
        for fm in re.finditer(r"^\s{2}(\w+)(\??)\s*:\s*([^;]+);", body, re.MULTILINE):
            shape = _ts_shape(fm.group(3), aliases)
            if fm.group(2) == "?" and not shape.startswith("opt("):
                shape = f"opt({shape})"
            fields.append({"name": fm.group(1), "shape": shape})
        structs[name] = {"fields": fields}

    # Record<string, never> represents a request body with no fields.
    for m in re.finditer(
        r"^export type (\w+) = Record<string,\s*never>;\s*$", text, re.MULTILINE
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

    for m in re.finditer(r"export const (\w+) = \{(.*?)\}\s*as const;", text, re.DOTALL):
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
    wrapped = re.fullmatch(r"(Option|Vec|Box)<(.+)>", ty)
    if wrapped:
        outer, inner = wrapped.groups()
        if ty != "Vec<u8>":
            shape = enum_aware_shape(inner, ref)
            if outer == "Box":
                return shape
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
