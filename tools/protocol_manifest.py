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
from typing import NamedTuple
from pathlib import Path

# --- source cleanup --------------------------------------------------------


TOKEN_START = re.compile(
    r"""//|/\*|(?<!\w)(?:br|cr|r)\#*"|(?<!\w)[bc]"|"|(?<!\w)b'|'|\#\s*\[|[][(),]"""
)
BLOCK_DELIMITER = re.compile(r"/\*|\*/")
COOKED_DELIMITER = re.compile(r'["\\]')
LIFETIME = re.compile(r"[^\W\d]\w*")
SERDE_HEAD = re.compile(r"\s*serde\s*\(")


class Token(NamedTuple):
    kind: str
    start: int
    end: int
    value: str | None = None


def scan(text: str):
    """Yield comment, literal and delimiter spans in source order.

    Comments retain token separation and line boundaries when blanked.
    Literals retain their spelling, including escapes and raw delimiters.
    An unfinished literal in a Serde attribute ends recovery at its opening
    line so the item parser can diagnose the owning item. Other unfinished
    lexical spans reject the entire file, including its opcodes.
    """
    pos = 0
    attribute_depth = 0
    head_start = None
    head_parts: list[str] = []
    serde = False
    while match := TOKEN_START.search(text, pos):
        start, pos = match.span()
        opener = match.group()
        if opener == "//":
            newline = text.find("\n", pos)
            pos = len(text) if newline == -1 else newline
        elif opener == "/*":
            depth = 1
            for delimiter in BLOCK_DELIMITER.finditer(text, pos):
                depth += 1 if delimiter.group() == "/*" else -1
                if depth == 0:
                    pos = delimiter.end()
                    break
            if depth:
                yield Token("unterminated block comment", start, len(text))
                return
        if opener in ("//", "/*"):
            if head_start is not None:
                head_parts.extend((text[head_start:start], " "))
                head_start = pos
            yield Token("comment", start, pos)
            continue
        if head_start is not None:
            head_parts.append(text[head_start:start])
            serde = opener == "(" and "".join(head_parts).strip() == "serde"
            head_parts.clear()
            head_start = None

        if opener.endswith('"'):
            if "r" in opener:
                closing = '"' + opener[opener.index("r") + 1:-1]
                end = text.find(closing, pos)
            else:
                closing = '"'
                end = -1
                cursor = pos
                while delimiter := COOKED_DELIMITER.search(text, cursor):
                    if delimiter.group() == '"':
                        end = delimiter.start()
                        break
                    cursor = delimiter.end() + 1
        elif opener.endswith("'"):
            closing = "'"
            end = pos + 1
            if text.startswith("\\u{", pos):
                brace = text.find("}", pos + 3)
                end = brace + 1 if brace != -1 else len(text)
            elif text.startswith("\\x", pos):
                end = pos + 4
            elif text.startswith("\\", pos):
                end = pos + 2
            if not text.startswith("'", end):
                lifetime = LIFETIME.match(text, pos)
                if opener == "'" and lifetime and not text.startswith("'", lifetime.end()):
                    pos = lifetime.end()
                    continue
                end = -1
        else:
            if opener.startswith("#"):
                if not attribute_depth:
                    head_start = pos
                attribute_depth += 1
            elif attribute_depth:
                if opener == "[":
                    attribute_depth += 1
                elif opener == "]":
                    attribute_depth -= 1
                    if not attribute_depth:
                        serde = False
            yield Token("#[" if opener.startswith("#") else opener, start, pos)
            continue

        if end != -1:
            value = text[pos:end] if closing.startswith('"') and opener.startswith(('"', 'r')) else None
            pos = end + len(closing)
            yield Token("literal", start, pos, value)
        elif serde:
            newline = text.find("\n", pos)
            pos = len(text) if newline == -1 else newline
            yield Token("unterminated serde attribute", start, pos)
            attribute_depth = 0
            serde = False
        else:
            yield Token("unterminated literal", start, len(text))
            return


def blank_span(text: str) -> str:
    return re.sub(r"[^\r\n]", " ", text)


def source_views(text: str) -> tuple[str, str]:
    """Return comment-cleaned text and the same text with literals blanked."""
    cleaned = []
    syntax = []
    start = 0
    for token in scan(text):
        if token.kind in ("unterminated block comment", "unterminated literal"):
            line = text.count("\n", 0, token.start) + 1
            raise ValueError(f"line {line}: {token.kind}")
        if token.kind not in ("comment", "literal", "unterminated serde attribute"):
            continue
        gap = text[start:token.start]
        spelling = text[token.start:token.end]
        blank = blank_span(spelling)
        cleaned.extend((gap, blank if token.kind == "comment" else spelling))
        syntax.extend((gap, blank))
        start = token.end
    return "".join(cleaned) + text[start:], "".join(syntax) + text[start:]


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

SERDE_OPEN = "#[serde("
DERIVE = re.compile(r"#\[derive\((.*?)\)\]", re.S)
REPR = re.compile(r"#\[repr\((\w+)\)\]")
CONVERSION_KEYS = frozenset({"from", "try_from", "into"})


def attribute_arguments(text: str):
    """Yield arguments at the outer Serde delimiter depth."""
    start = None
    depth = 0
    closing = False
    for token in scan(text):
        if not depth:
            if closing:
                if token.kind != "]" or text[start:token.start].strip():
                    raise ValueError("unterminated serde attribute")
                closing = False
                start = None
            elif token.kind == "#[" and (head := SERDE_HEAD.match(text, token.end)):
                start = head.end()
                depth = 1
            continue
        if token.start < start:
            continue
        if token.kind.startswith("unterminated"):
            raise ValueError("unterminated serde attribute")
        if token.kind == "(":
            depth += 1
        elif token.kind == ")":
            depth -= 1
            if not depth:
                yield text[start:token.start]
                start = token.end
                closing = True
        elif token.kind == "," and depth == 1:
            yield text[start:token.start]
            start = token.end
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
        literal = next(scan(value), None)
        if (
            literal and literal.kind == "literal" and literal.start == 0
            and literal.end == len(value) and literal.value is not None
        ):
            value = literal.value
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
    depth = 0
    attr_start = 0
    attr_end = None
    previous_end = None
    for token in scan(text):
        if attr_end is not None and token.start > attr_end:
            yield from text[start:attr_start].splitlines()
            yield text[attr_start:attr_end]
            start = attr_end + 1
            attr_end = None
        if token.kind == "#[" and not depth:
            line_start = max(start, text.rfind("\n", start, token.start) + 1)
            adjacent = (
                previous_end is not None
                and line_start <= previous_end <= token.start
                and not text[previous_end:token.start].strip()
            )
            if adjacent or not text[line_start:token.start].strip():
                if not adjacent:
                    attr_start = line_start
                depth = 1
                attr_end = None
            continue
        if not depth:
            continue
        if token.kind in ("#[", "["):
            depth += 1
        elif token.kind == "]":
            depth -= 1
        elif token.kind == "unterminated serde attribute":
            depth = 0
        if not depth:
            previous_end = token.end
            if "\n" in text[attr_start:token.end]:
                newline = text.find("\n", token.end)
                attr_end = len(text) if newline == -1 else newline
    if attr_end is not None:
        yield from text[start:attr_start].splitlines()
        yield text[attr_start:attr_end]
        start = attr_end + 1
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
        if stripped.startswith("#["):
            collected.append(stripped)
            continue
        break
    return "\n".join(reversed(collected))


def conversion_struct(
    text: str, syntax: str, public_name: str, container: dict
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
        re.finditer(rf"^[ \t]*(?:pub[ \t]+)?struct[ \t]+{target}[ \t]*\{{", syntax, re.M)
    )
    if len(matches) != 1:
        raise ValueError(f"cannot resolve serde conversion struct {target}")
    match = matches[0]
    serde = serde_attrs(attrs_before(text, match.start()))
    if any(key in serde for key in CONVERSION_KEYS):
        raise ValueError(f"serde conversion struct {target} has its own conversion")
    _, end = block_at(syntax, match.end() - 1)
    return text[match.end():end], serde


def parse_source(text: str) -> dict:
    return parse_file(text, include_opcodes=False)


def parse_file(text: str, *, include_opcodes: bool) -> dict:
    try:
        text, syntax = source_views(text)
    except ValueError as exc:
        parsed = {"structs": {}, "enums": {}, "unparsed": [str(exc)]}
        if include_opcodes:
            parsed["opcodes"] = {}
        return parsed
    structs: dict = {}
    enums: dict = {}
    unparsed: list = []

    for m in ITEM.finditer(syntax):
        kind, name = m.group(1), m.group(2)
        brace = m.end() - 1
        try:
            _, end = block_at(syntax, brace)
            body = text[brace + 1:end]
            head = attrs_before(text, m.start())
            container = serde_attrs(head)
            if kind == "struct":
                conversion = any(key in container for key in CONVERSION_KEYS)
                if conversion:
                    body, container = conversion_struct(text, syntax, name, container)
                fields, bad = parse_struct_body(body, conversion=conversion)
                structs[name] = {"fields": fields, "serde": container}
            else:
                _, head_syntax = source_views(head)
                derives = " ".join(d.group(1) for d in DERIVE.finditer(head_syntax))
                repr_m = list(REPR.finditer(head_syntax))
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

    parsed = {"structs": structs, "enums": enums, "unparsed": unparsed}
    if include_opcodes:
        parsed["opcodes"] = parse_opcodes(syntax)
    return parsed


def parse_opcodes(text: str) -> dict:
    """The `Opcode` enum's `Name = 0x....` variants."""
    m = re.search(r"pub\s+enum\s+Opcode\s*\{", text)
    if not m:
        return {}
    body, _ = block_at(text, m.end() - 1)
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
        parsed = parse_file(text, include_opcodes=True)
        for name, value in parsed["structs"].items():
            manifest["structs"].setdefault(name, value)
        for name, value in parsed["enums"].items():
            manifest["enums"].setdefault(name, value)
        manifest["unparsed"] += [f"{f.name}: {u}" for u in parsed["unparsed"]]
        manifest["opcodes"].update(parsed["opcodes"])
    return manifest


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    print(json.dumps(collect(sys.argv[1:]), indent=1, sort_keys=True))
