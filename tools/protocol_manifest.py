#!/usr/bin/env python3
"""Extract the wire-protocol surface from Rust source into a normalized manifest.

Run against either the server (`brain-protocol`) or the Rust SDK; the two
manifests are directly comparable, and that comparison is the only mechanical
check that the SDK's types match the ones the server actually speaks.

Parsing Rust with a regex is normally a bad idea. It is workable *here* because
the wire types are deliberately plain: `#[derive(Serialize, Deserialize)]`
structs and enums with a closed set of serde attributes and no macros. The
parser refuses to guess — anything it does not recognize is reported as
`unparsed` rather than silently dropped, because a silent drop is exactly the
failure mode this whole exercise exists to eliminate.

Two enum encodings exist and they are not interchangeable:
  * `serde_repr::Serialize_repr` + `#[repr(u8)]` -> a CBOR integer
  * plain `serde::Serialize`                     -> a CBOR string (unit variant)
                                                    or single-key map (payload)

Usage:
    protocol_manifest.py <crate-src-dir-or-file> [more paths...] > manifest.json
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

# --- source cleanup --------------------------------------------------------


def strip_comments(text: str) -> str:
    """Remove line comments outside string literals."""
    return SOURCE_TOKEN.sub(
        lambda match: "" if match.group().startswith("//") else match.group(), text
    )


def block_at(text: str, open_brace: int) -> tuple[str, int]:
    """Return the balanced `{...}` body starting at `open_brace`, and its end."""
    depth = 0
    for j in range(open_brace, len(text)):
        if text[j] == "{":
            depth += 1
        elif text[j] == "}":
            depth -= 1
            if depth == 0:
                return text[open_brace + 1 : j], j
    raise ValueError("unbalanced braces")


# --- attribute + type normalization ---------------------------------------

RAW_STRING = r'r(?P<hashes>\#*)"(?P<raw>.*?)"(?P=hashes)'
QUOTED_STRING = r'"(?P<quoted>(?:[^"\\]|\\.)*)"'
CHAR_LITERAL = r"(?P<char>b?'(?:[^'\\\n\r\t]|\\(?:['\"\\nrt0]|x[0-9a-fA-F]{2}|u\{[0-9a-fA-F_]+\}))')"
LITERAL = rf'{RAW_STRING}|{QUOTED_STRING}|{CHAR_LITERAL}'
SOURCE_TOKEN = re.compile(rf'{LITERAL}|//[^\n]*', re.S)
SERDE_OPEN = "#[serde("
ATTRIBUTE_TOKEN = re.compile(
    rf'{LITERAL}|\#\[serde\(|\)\]|r\#*"|["(),]', re.S
)
DERIVE = re.compile(r"#\[derive\((.*?)\)\]", re.S)
REPR = re.compile(r"#\[repr\((\w+)\)\]")
MULTILINE_ATTR = re.compile(
    rf'^(?P<indent>[ \t]*)(?=#\[)(?:#\[(?:{LITERAL}|'
    rf'(?!r\#*"|^[ \t]*(?:#\[|(?:pub\s+)?(?:struct|enum)\b))[^"\]])*\][ \t]*)*'
    r'(?:#\[serde\([^\n]*(?:\n(?P=indent)(?:[ \t]+(?=[^ \t\n])|(?=\)\]))[^\n]*)*)?',
    re.M | re.S,
)
CONVERSION_KEYS = frozenset({"from", "try_from", "into"})


def attribute_arguments(text: str):
    """Yield arguments at the outer Serde delimiter depth."""
    start = None
    depth = 0
    for match in ATTRIBUTE_TOKEN.finditer(text):
        token = match.group()
        if start is None:
            if token == SERDE_OPEN:
                start = match.end()
            continue
        if match.lastgroup in ("raw", "quoted", "char"):
            continue
        if '"' in token:
            raise ValueError("unterminated serde attribute")
        if token in ("(", SERDE_OPEN):
            depth += 1
        elif token == ")" or (token == ")]" and depth):
            depth -= 1
        elif depth == 0 and token in (",", ")]"):
            yield text[start:match.start()]
            start = match.end() if token == "," else None
    if start is not None:
        raise ValueError("unterminated serde attribute")


def serde_arguments(arguments: str):
    """Yield top-level arguments with literals and nested lists intact."""
    yield from attribute_arguments(f"{SERDE_OPEN}{arguments})]")


def serde_attrs(attr_text: str) -> dict:
    """Normalize the serde attributes that change what goes on the wire."""
    found: dict = {}
    for part in attribute_arguments(attr_text):
        part = part.strip()
        if not part:
            continue
        key, _, value = part.partition("=")
        key = key.strip()
        value = value.strip()
        literal = SOURCE_TOKEN.fullmatch(value)
        if literal and literal.group("raw") is not None:
            value = literal.group("raw")
        elif literal and literal.group("quoted") is not None:
            value = literal.group("quoted")
        if key == "with":
            # Codec module selection. Only the last path segment matters:
            # the SDK and the server reach the same codec by different
            # paths (`crate::wire::cbor::x` vs `crate::codec::cbor::x`).
            found["with"] = value.rsplit("::", 1)[-1]
        elif key in ("default", "skip", "skip_serializing_if", "rename", "rename_all", *CONVERSION_KEYS):
            found[key] = value or True
    return found


def normalize_type(ty: str) -> str:
    """Reduce a Rust type to its wire-relevant shape.

    Paths are dropped (`crate::ops::memory::ActAs` -> `ActAs`) and the SDK's
    local aliases are folded onto the server's names, so the comparison is
    about wire shape rather than where a type happens to live.
    """
    ty = re.sub(r"\s+", " ", ty).strip().rstrip(",")
    ty = re.sub(r"\b[A-Za-z_][A-Za-z0-9_]*::", "", ty)
    aliases = {
        "WireUuid": "[u8; 16]",
        "WireSessionId": "u64",
        "WireMemoryId": "u128",
        "MemoryId": "u128",
        "SpaceId": "[u8; 16]",
        "RequestId": "[u8; 16]",
        "TxnId": "[u8; 16]",
    }
    for src, dst in aliases.items():
        ty = re.sub(rf"\b{src}\b", dst, ty)
    return re.sub(r"\s+", " ", ty).replace("[u8 ; 16]", "[u8; 16]").strip()


# --- item parsing ----------------------------------------------------------

FIELD = re.compile(r"^\s*pub\s+(\w+)\s*:\s*(.+?),?\s*$")
CONVERSION_FIELD = re.compile(r"^\s*(?:pub\s+)?(\w+)\s*:\s*(.+?),?\s*$")


def attribute_lines(text: str):
    """Keep wrapped standalone attributes together, including literal newlines."""
    start = 0
    for match in MULTILINE_ATTR.finditer(text):
        if "\n" not in match.group():
            continue
        yield from text[start:match.start()].splitlines()
        end = text.find("\n", match.end())
        if end < 0:
            end = len(text)
        yield text[match.start():end]
        start = end + 1
    yield from text[start:].splitlines()


def parse_struct_body(body: str, *, conversion: bool = False) -> tuple[list, list]:
    """`(fields, unparsed_lines)` for a struct body."""
    field_pattern = CONVERSION_FIELD if conversion else FIELD
    fields: list = []
    unparsed: list = []
    pending: list[str] = []
    depth = 0
    buffer = ""
    for raw in attribute_lines(body):
        line = raw.strip()
        if not line:
            continue
        if line.startswith("#["):
            pending.append(line)
            continue
        buffer = (buffer + " " + line).strip() if buffer else line
        depth += line.count("<") - line.count(">")
        depth += line.count("(") - line.count(")")
        if depth > 0:
            continue
        m = field_pattern.match(buffer)
        if m:
            fields.append(
                {
                    "name": m.group(1),
                    "type": normalize_type(m.group(2)),
                    "serde": serde_attrs("\n".join(pending)),
                }
            )
        elif buffer not in ("", "}"):
            unparsed.append(buffer)
        pending = []
        buffer = ""
    if buffer:
        unparsed.append(buffer)
    return fields, unparsed


def parse_enum_body(body: str) -> tuple[list, list]:
    """`(variants, unparsed_lines)` for an enum body."""
    variants: list = []
    unparsed: list = []
    depth = 0
    buffer = ""
    for raw in attribute_lines(body):
        line = raw.strip()
        if not line or line.startswith("#["):
            continue
        buffer = (buffer + " " + line).strip() if buffer else line
        depth += buffer.count("(") - buffer.count(")")
        depth += buffer.count("{") - buffer.count("}")
        if depth > 0:
            continue
        item = buffer.rstrip(",").strip()
        buffer = ""
        if not item:
            continue
        m = re.match(r"^(\w+)\s*=\s*(-?\w+)$", item)
        if m:
            variants.append({"name": m.group(1), "discriminant": int(m.group(2), 0)})
            continue
        m = re.match(r"^(\w+)\s*\((.+)\)$", item)
        if m:
            variants.append({"name": m.group(1), "payload": normalize_type(m.group(2))})
            continue
        m = re.match(r"^(\w+)\s*\{(.+)\}$", item)
        if m:
            inner, _ = parse_struct_body(
                "\n".join("pub " + p.strip() + "," for p in m.group(2).split(",") if p.strip())
            )
            variants.append({"name": m.group(1), "struct": inner})
            continue
        if re.match(r"^\w+$", item):
            variants.append({"name": item})
            continue
        unparsed.append(item)
    return variants, unparsed


ITEM = re.compile(r"pub\s+(struct|enum)\s+(\w+)\s*(?:<[^>]*>)?\s*\{")


def attrs_before(text: str, item_start: int) -> str:
    """Collect attached attributes across whitespace up to the preceding item."""
    head = text[:item_start]
    lines = list(attribute_lines(head[:head.rfind("\n") + 1]))
    collected: list[str] = []
    for line in reversed(lines):
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.startswith("#[") or stripped.startswith("///") or stripped.startswith("//!"):
            collected.append(stripped)
            continue
        break
    return "\n".join(reversed(collected))


def conversion_struct(
    text: str, public_name: str, container: dict
) -> tuple[str, dict]:
    if "from" in container:
        raise ValueError("unsupported serde from on public struct")
    target = container.get("into")
    if (
        not isinstance(target, str)
        or not re.fullmatch(r"\w+", target)
        or target == public_name
        or container.get("try_from") != target
    ):
        raise ValueError("serde try_from and into must name the same local struct")
    matches = list(
        re.finditer(rf"^[ \t]*(?:pub[ \t]+)?struct[ \t]+{target}[ \t]*\{{", text, re.M)
    )
    if len(matches) != 1:
        raise ValueError(f"cannot resolve serde conversion struct {target}")
    match = matches[0]
    serde = serde_attrs(attrs_before(text, match.start()))
    if any(key in serde for key in CONVERSION_KEYS):
        raise ValueError(f"serde conversion struct {target} has its own conversion")
    body, _ = block_at(text, match.end() - 1)
    return body, serde


def parse_source(text: str) -> dict:
    text = strip_comments(text)
    structs: dict = {}
    enums: dict = {}
    unparsed: list = []

    for m in ITEM.finditer(text):
        kind, name = m.group(1), m.group(2)
        brace = text.index("{", m.end() - 1)
        try:
            body, _ = block_at(text, brace)
            head = attrs_before(text, m.start())
            container = serde_attrs(head)
            if kind == "struct":
                conversion = any(key in container for key in CONVERSION_KEYS)
                if conversion:
                    body, container = conversion_struct(text, name, container)
                fields, bad = parse_struct_body(body, conversion=conversion)
                structs[name] = {"fields": fields, "serde": container}
            else:
                derives = " ".join(d.group(1) for d in DERIVE.finditer(head))
                repr_m = list(REPR.finditer(head))
                variants, bad = parse_enum_body(body)
                enums[name] = {
                    "variants": variants,
                    # The distinction that decides integer-vs-string on the wire.
                    "repr": repr_m[-1].group(1) if repr_m else None,
                    "encoding": "int" if "Serialize_repr" in derives else "tagged",
                    "serde": container,
                }
        except ValueError as exc:
            unparsed.append(f"{kind} {name}: {exc}")
            continue
        unparsed += [f"{kind} {name}: {b}" for b in bad]

    return {"structs": structs, "enums": enums, "unparsed": unparsed}


def parse_opcodes(text: str) -> dict:
    """The `Opcode` enum's `Name = 0x....` variants."""
    text = strip_comments(text)
    m = re.search(r"pub\s+enum\s+Opcode\s*\{", text)
    if not m:
        return {}
    body, _ = block_at(text, text.index("{", m.end() - 1))
    return {
        name: int(value, 16)
        for name, value in re.findall(r"(\w+)\s*=\s*(0x[0-9A-Fa-f]+)", body)
    }


def collect(paths: list[str]) -> dict:
    manifest = {"structs": {}, "enums": {}, "opcodes": {}, "unparsed": []}
    files: list[Path] = []
    for p in paths:
        path = Path(p).expanduser()
        files += sorted(path.rglob("*.rs")) if path.is_dir() else [path]
    for f in files:
        text = f.read_text()
        parsed = parse_source(text)
        for name, value in parsed["structs"].items():
            manifest["structs"].setdefault(name, value)
        for name, value in parsed["enums"].items():
            manifest["enums"].setdefault(name, value)
        manifest["unparsed"] += [f"{f.name}: {u}" for u in parsed["unparsed"]]
        manifest["opcodes"].update(parse_opcodes(text))
    return manifest


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    print(json.dumps(collect(sys.argv[1:]), indent=1, sort_keys=True))
