"""Compare SDK binding declarations with the Rust SDK wire manifest."""

from __future__ import annotations

import re

from sdk_tools.shared import camel_to_snake

from .binding_sources import (
    enum_aware_shape,
    extract_python,
    extract_typescript,
    is_validated_string,
    leaf_agnostic,
    shapes_compatible,
)
from .rust_compare import ENVELOPE_TYPES

# Python renames fields that collide with keywords.
PY_ALIASES = {"from_": "from", "class_": "class"}

# A binding can reuse a differently named type when its field names match.
# The comparison checks each equivalence on every run.
EQUIVALENT_TYPES: dict[str, dict[str, str]] = {
    "typescript": {
        # The list codec uses the unwrapped response as its payload type.
        "MemoryListResponseFrame": "MemoryListResponse",
        # One shared response/request type where the server names two.
        "EntityUpdateResponse": "EntityViewResponse",
        "EntityRenameResponse": "EntityViewResponse",
        "StatementTombstoneRequest": "StatementReasonRequest",
        "StatementRetractRequest": "StatementReasonRequest",
        "AdmissionDiagnostic": "AdmissionDiagnosticView",
        "AttributionView": "AssertionAttribution",
        "Audience": "AudienceMember",
        "QuantityView": "AssertionQuantity",
    },
    "python": {
        "AdmissionDiagnostic": "AdmissionDiagnosticView",
        "AttributionView": "AssertionAttribution",
        "Attachment": "SourceAttachment",
        "Audience": "AudienceMember",
        "QuantityView": "AssertionQuantity",
        "SegmentSource": "SourceSegment",
    },
}

# Types a binding legitimately does not name at all.
UNNAMED_TYPES: dict[str, dict[str, str]] = {
    "typescript": {
        "MtlsClaim": "inlined into the AuthCredentials union variant "
        "`{ kind: 'Mtls'; certFingerprint; assertedSubject }` — same wire shape, no separate name",
        "Frame": "SDK-local decoded frame, never CBOR-encoded; the corpus frame_* cases pin the bytes",
        **ENVELOPE_TYPES,
    },
    "python": {"Frame": "SDK-local decoded frame, never CBOR-encoded", **ENVELOPE_TYPES},
}

# Enums a binding satisfies with an identical one under another name.
EQUIVALENT_ENUMS: dict[str, dict[str, str]] = {
    "typescript": {
        "ErrorCodeWire": "WireErrorCode",
        # Byte-identical to RankedItemKindWire (Memory/Statement/Entity/Relation
        # = 0..3); the bindings name it once rather than twice.
        "RecallCandidateKind": "RankedItemKindWire",
        # A string on the wire, so TypeScript spells it as a string-literal
        # union rather than a numeric enum.
        "RetrieverWire": None,
        # A string on the wire; its discriminants are the stored slot tags.
        "GenericRelationSlot": None,
    },
    "python": {
        "RecallCandidateKind": "RankedItemKindWire",
        # Modelled as the `Retriever` string-constant class, not an int enum.
        "RetrieverWire": None,
        # A string on the wire; its discriminants are the stored slot tags.
        "GenericRelationSlot": None,
    },
}


def with_flatten_metadata(ref: dict, source: str) -> dict:
    """Read the flatten and internal tag attributes omitted by the manifest."""
    structs = ref["structs"].copy()
    enums = ref["enums"].copy()
    for match in re.finditer(
        r"^pub struct (\w+)[^\n]* \{\n(.*?)^}", source, re.M | re.S
    ):
        name, body = match.groups()
        flattened = set(
            re.findall(r"^    #\[serde\(flatten\)\]\n    pub (\w+):", body, re.M)
        )
        if flattened and name in structs:
            record = structs[name]
            structs[name] = {
                **record,
                "fields": [
                    {**field, "serde": {**field.get("serde", {}), "flatten": True}}
                    if field["name"] in flattened
                    else field
                    for field in record["fields"]
                ],
            }
    for match in re.finditer(
        r'^#\[serde\(tag = "(\w+)"(?:, rename_all = "[^"]+")?\)\]\n'
        r"pub enum (\w+) \{",
        source,
        re.M,
    ):
        tag, name = match.groups()
        if name in enums:
            enums[name] = {
                **enums[name],
                "serde": {**enums[name].get("serde", {}), "tag": tag},
            }
    return {**ref, "structs": structs, "enums": enums}


def _wire_fields(record: dict, ref: dict) -> list[dict]:
    fields = []
    for field in record["fields"]:
        enum = ref["enums"].get(field["type"], {})
        tag = enum.get("serde", {}).get("tag")
        variants = enum.get("variants", [])
        if not (
            field.get("serde", {}).get("flatten")
            and tag
            and variants
            and not any("payload" in variant and "struct" not in variant for variant in variants)
        ):
            fields.append(field)
            continue

        fields.append({"name": tag, "type": "String", "flattened": True})
        payloads: dict[str, list[dict]] = {}
        for variant in variants:
            for payload in variant.get("struct", []):
                name = payload.get("serde", {}).get("rename", payload["name"])
                payloads.setdefault(name, []).append(payload)
        for name, payload in payloads.items():
            shapes = sorted({enum_aware_shape(item["type"], ref) for item in payload})
            shape = shapes[0] if len(shapes) == 1 else f"union({','.join(shapes)})"
            conditional = len(payload) < len(variants)
            if conditional and not shape.startswith("opt("):
                shape = f"opt({shape})"
            fields.append(
                {
                    **payload[0],
                    "name": name,
                    "shape": shape,
                    "flattened": True,
                    "conditional": conditional,
                }
            )
    return fields


def compare(ref: dict, other: dict, lang: str) -> tuple[list[str], int]:
    problems: list[str] = []
    key = (lambda n: PY_ALIASES.get(n, n)) if lang == "python" else camel_to_snake
    compared = 0

    def counterpart(n: str, pool: dict) -> str | None:
        # Rust suffixes wire-domain types with `Wire`; Python and TypeScript
        # drop it. A naming convention, not a discrepancy.
        for candidate in (n, n[:-4] if n.endswith("Wire") else None):
            if candidate and candidate in pool:
                return candidate
        return None

    # An equivalence is a claim that two differently-named types have the same
    # wire shape. Re-checked here every run, so an entry cannot decay into a
    # blanket skip if either side changes.
    for rust_name, other_name in EQUIVALENT_TYPES.get(lang, {}).items():
        if rust_name not in ref["structs"] or other_name not in other["structs"]:
            problems.append(
                f"EQUIVALENCE {rust_name} == {other_name}: one side no longer exists"
            )
            continue

    for name, r_def in sorted(ref["structs"].items()):
        if is_validated_string(r_def) or name in UNNAMED_TYPES.get(lang, {}) or "newtype" in r_def:
            continue
        name = EQUIVALENT_TYPES.get(lang, {}).get(name, name)
        name = counterpart(name, other["structs"]) or name
        if name not in other["structs"]:
            # Not every Rust type needs a named counterpart — some are inlined
            # into a parent. Reported so the omission is a decision.
            problems.append(f"MISSING TYPE {name}: no {lang} declaration")
            continue
        compared += 1
        r_fields = _wire_fields(r_def, ref)
        o_fields = other["structs"][name]["fields"]

        r_names = [f["name"] for f in r_fields]
        o_names = [key(f["name"]) for f in o_fields]

        missing = [n for n in r_names if n not in o_names]
        extra = [n for n in o_names if n not in r_names]
        if missing:
            problems.append(f"{name}: MISSING fields {missing}")
        if extra:
            problems.append(f"{name}: EXTRA fields {extra}")

        unordered = {f["name"] for f in r_fields if f.get("conditional")}
        flattened = {f["name"] for f in r_fields if f.get("flattened")}
        unordered.update(
            key(f["name"])
            for f in o_fields
            if f.get("unordered") and key(f["name"]) in flattened
        )
        shared_r = [n for n in r_names if n in o_names and n not in unordered]
        shared_o = [n for n in o_names if n in r_names and n not in unordered]
        if shared_r != shared_o:
            defaulted = {
                key(f["name"]) for f in o_fields if f.get("default")
            }
            # Drop the defaulted fields from both sides: if what remains agrees,
            # the only difference is where the language forced them to sit.
            if [n for n in shared_r if n not in defaulted] != [
                n for n in shared_o if n not in defaulted
            ] or not defaulted:
                problems.append(
                    f"{name}: field ORDER differs\n      rust: {shared_r}\n"
                    f"      {lang}: {shared_o}"
                )

        o_by = {key(f["name"]): f for f in o_fields}
        for f in r_fields:
            g = o_by.get(f["name"])
            if not g:
                continue
            want = leaf_agnostic(f.get("shape") or enum_aware_shape(f["type"], ref))
            got = leaf_agnostic(g["shape"])
            # Optional keys can express encoder input defaults as well as
            # wire omissions. A decode default allows an omitted key but
            # does not make an explicit null a valid wire value.
            serde = f.get("serde", {})
            defaulted_key = serde.get("default") and g.get("optional_key")
            if (
                (
                    serde.get("skip_serializing_if")
                    or defaulted_key
                    or (lang == "typescript" and name == "SourceContext"
                        and f["name"] in {"audience", "attachments", "segments"})
                )
                and not want.startswith("opt(")
                and got.startswith("opt(")
            ):
                got = got[4:-1]
            if not shapes_compatible(want, got):
                wire_shape = f.get("shape") or enum_aware_shape(f["type"], ref)
                problems.append(
                    f"{name}.{f['name']}: SHAPE rust={wire_shape} {lang}={g['shape']}"
                )

    for name, r_def in sorted(ref["enums"].items()):
        r_variants = {v["name"]: v.get("discriminant") for v in r_def["variants"]}
        if not any(d is not None for d in r_variants.values()):
            continue  # tagged enum: no discriminants to compare
        if name in EQUIVALENT_ENUMS.get(lang, {}):
            alias = EQUIVALENT_ENUMS[lang][name]
            if alias is None:
                continue  # not an int enum in this binding
            name = alias
        name = counterpart(name, other["enums"]) or name
        if name not in other["enums"]:
            problems.append(f"MISSING ENUM {name}: no {lang} declaration")
            continue
        compared += 1
        o_variants = {}
        for v in other["enums"][name]["variants"]:
            o_variants[camel_to_snake(v["name"]).replace("_", "").lower()] = v["discriminant"]
        for vn, disc in r_variants.items():
            got = o_variants.get(vn.lower().replace("_", ""))
            if got is None:
                problems.append(f"ENUM {name}::{vn}: missing from {lang}")
            elif got != disc:
                problems.append(f"ENUM {name}::{vn}: DISCRIMINANT rust={disc} {lang}={got}")

    return problems, compared
