"""Project Rust declarations and serde adapters to their native wire shapes."""

from __future__ import annotations

import re
from copy import deepcopy

from .binding_sources import is_validated_string


def type_parts(text: str) -> list[str]:
    """Split Rust generic arguments or tuple members at their outer commas."""
    parts = []
    opening = []
    start = 0
    pairs = {">": "<", "]": "[", ")": "("}
    for index, char in enumerate(text):
        if char in pairs.values():
            opening.append(char)
        elif char in pairs:
            if not opening or opening.pop() != pairs[char]:
                raise ValueError(f"unbalanced type: {text}")
        elif char == "," and not opening:
            parts.append(text[start:index].strip())
            start = index + 1
    if opening:
        raise ValueError(f"unbalanced type: {text}")
    if tail := text[start:].strip():
        parts.append(tail)
    return parts


def encoded_type(ty: str, aliases: dict | None = None, resolving: frozenset = frozenset()) -> str:
    """Project owned strings and bounded sequences to their encoded types."""
    ty = ty.strip()
    if aliases and ty in aliases:
        if ty in resolving:
            raise ValueError(f"cyclic type alias: {ty}")
        return encoded_type(aliases[ty], aliases, resolving | {ty})
    if match := re.fullmatch(r"(\w+)\s*<(.*)>", ty):
        wrapper, body = match.groups()
        args = type_parts(body)
        if wrapper == "Box" and len(args) == 1:
            return encoded_type(args[0], aliases, resolving)
        if wrapper == "BoundedRows" and len(args) == 2:
            wrapper, args = "Vec", args[:1]
        projected = (encoded_type(arg, aliases, resolving) for arg in args)
        return f"{wrapper}<{', '.join(projected)}>"
    if ty == "str":
        return "String"
    if match := re.fullmatch(r"\[\s*(\w+)\s*;\s*(\d+)\s*\]", ty):
        return f"[{match[1]}; {match[2]}]"
    return ty


def _wire_member(ty: str, serde: dict, names: set[str], aliases: dict) -> str:
    declared = ty.strip()
    ty = encoded_type(ty, aliases)
    serializer = serde.pop("serialize_with", None)
    adapter = serde.get("with")
    if serializer in ("schema_generation_id::serialize", "crate::wire::types::schema_generation_id::serialize"):
        adapter = serde["with"] = "schema_generation_id"
    if serializer == "crate::wire::opt_byte_array16::serialize" and ty == "Option<[u8; 16]>":
        adapter = serde["with"] = "opt_strict_byte_array16"
    widths = {"entity_id": 16, "schema_generation_id": 32, "byte_array16": 16, "byte_array32": 32}
    if adapter in widths:
        array = f"[u8; {widths[adapter]}]"
        core_type = {"entity_id": "EntityId", "schema_generation_id": "SchemaGenerationId"}.get(adapter)
        if ty == array or ty == core_type:
            serde["with"] = "byte_string"
            return array
    if adapter == "serde_bytes" and re.fullmatch(r"\[u8; \d+\]", ty):
        serde["with"] = "byte_string"
    if adapter == "opt_strict_byte_array16" and ty == "Option<[u8; 16]>":
        serde["with"] = "optional_byte_string"
    if (
        ty in names and adapter in (f"{ty}Codec", f"{declared}Codec")
        or (ty, adapter) in {
            ("AssertionId", "assertion_id"),
            ("Option<AssertionId>", "optional"),
            ("Option<Polarity>", "optional_polarity"),
            ("Option<Modality>", "optional_modality"),
            ("Option<Recurrence>", "optional_recurrence"),
        }
    ):
        del serde["with"]
    return ty


def tuple_member(member: str) -> tuple[str, dict]:
    """A tuple member's type and its serde codec arguments."""
    match = re.fullmatch(r'#\[serde\(\s*((?:\w+\s*=\s*"[^"]*"\s*,?\s*)+)\)\]\s*(.+)', member)
    if not match:
        return member, {}
    return match[2], dict(re.findall(r'(\w+)\s*=\s*"([^"]*)"', match[1]))


def _wire_fields(fields: list[dict], names: set[str], aliases: dict, *, keep_skipped: bool = False) -> list[dict]:
    projected = []
    for field in fields:
        serde = field["serde"]
        if serde.get("skip") and not keep_skipped:
            continue
        name = serde.pop("rename", field["name"])
        projected.append({
            "name": name,
            "type": _wire_member(field["type"], serde, names, aliases),
            "serde": serde,
        })
    if len({field["name"] for field in projected}) != len(projected):
        raise ValueError(f"duplicate encoded fields: {projected}")
    return projected


def wire_projection(manifest: dict, views: dict, *, keep_skipped: bool = False) -> dict:
    result = deepcopy(manifest)
    structs, enums = result["structs"], result["enums"]
    aliases = {**result.get("aliases", {}), **views}
    for entries in (structs, enums):
        for name, entry in list(entries.items()):
            remote = entry["serde"].pop("remote", None)
            if remote is not None:
                entries.pop(name)
                entries[remote] = entry
        for name in list(entries):
            target = views.get(name, name)
            if target == name:
                continue
            if target in entries:
                raise ValueError(f"both {name} and {target} declare the same wire type")
            entries[target] = entries.pop(name)
    names = structs.keys() | enums.keys()
    for entry in structs.values():
        entry["fields"] = _wire_fields(entry["fields"], names, aliases, keep_skipped=keep_skipped)
        if "newtype" in entry:
            entry["newtype"] = encoded_type(entry["newtype"], aliases)
        elif is_validated_string(entry):
            entry["newtype"] = "String"
    for entry in enums.values():
        variants = []
        rename_all = entry["serde"].pop("rename_all", None)
        if rename_all not in (None, "snake_case", "lowercase"):
            raise ValueError(f"unsupported enum variant spelling: {rename_all}")
        for variant in entry["variants"]:
            serde = variant.get("serde", {})
            if serde.get("skip") and not keep_skipped:
                continue
            name = variant["name"]
            if rename_all == "snake_case":
                name = re.sub(r"(?<!^)(?=[A-Z])", "_", name).lower()
            elif rename_all == "lowercase":
                name = name.lower()
            variant["name"] = serde.get("rename", name)
            if "payload" in variant:
                members = []
                for member in type_parts(variant["payload"]):
                    ty, serde = tuple_member(member)
                    members.append((_wire_member(ty, serde, names, aliases), serde))
                variant["payload"] = members
            elif "struct" in variant:
                variant["payload"] = _wire_fields(variant["struct"], names, aliases)
            variants.append(variant)
        entry["variants"] = variants
    return result


def view_names(declared: dict, counterpart: dict) -> dict:
    return {
        name: name.removesuffix("View")
        for name in declared
        if name.endswith("View")
        and name not in counterpart
        and name.removesuffix("View") in counterpart
        and name.removesuffix("View") not in declared
    }


def _string_newtype(entry: dict) -> str:
    """The encoded type of a newtype; a validated String newtype is a String."""
    if is_validated_string(entry):
        return "String"
    return entry["newtype"]


def server_wire_projection(server: dict, sdk: dict) -> dict:
    manifest = deepcopy(server)
    structs, enums = manifest["structs"], manifest["enums"]
    manifest["aliases"] = {
        "SourceIdentity": _string_newtype(structs["SourceIdentity"]),
        # brain-core's StatedTime serializes by hand as its ISO 8601 / EDTF text.
        "StatedTime": "String",
        "PredicateId": "u32",
    }
    for kind in ("Polarity", "Modality"):
        # Direct relation trace values come from the stored relation model.
        # The assertion projection of the same Rust names uses remote codecs.
        enums[f"Trace{kind}"] = enums.pop(kind)
        for owner in ("EncodeTraceRelation", "EncodeGraphEdgeFields", "EnrichedRelation"):
            for field in structs[owner]["fields"]:
                field["type"] = re.sub(rf"\b{kind}\b", f"Trace{kind}", field["type"])

    sdk_names = sdk["structs"].keys() | sdk["enums"].keys()
    views = view_names(structs | enums, sdk_names)
    views["AdmissionDiagnosticView"] = "AdmissionDiagnostic"
    # The two server zone declarations serialize identically. Compare each
    # declaration before sharing the SDK's Zone type.
    projected = wire_projection(manifest, views)
    if projected["enums"]["CreatedAtZoneView"] != projected["enums"]["Zone"]:
        raise ValueError("creation time and assertion time zone encodings differ")
    views["CreatedAtZoneView"] = "Zone"
    del enums["CreatedAtZoneView"]
    for kind, codec, remote in remote_view_twins(manifest, projected, sdk_names):
        del manifest[kind][codec]
        views[remote] = f"{remote}View"
    return wire_projection(manifest, views)


def remote_view_twins(manifest: dict, projected: dict, sdk_names) -> list[tuple[str, str, str]]:
    """Remote codecs that encode exactly as the declared `View` of their type.

    A remote codec for `T` and a declared `TView` with the same projected
    encoding are one wire type. When the SDK declares `TView` and not `T`,
    each `(kind, codec, T)` names a codec whose fields read as `TView`.
    """
    twins = []
    for kind in ("structs", "enums"):
        for codec, entry in manifest[kind].items():
            remote = entry["serde"].get("remote")
            if remote is None or remote in sdk_names:
                continue
            twin = f"{remote}View"
            if twin in sdk_names and twin in manifest[kind] and projected[kind][remote] == projected[kind][twin]:
                twins.append((kind, codec, remote))
    return twins
