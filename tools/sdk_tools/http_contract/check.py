"""Check SDK HTTP routes and fields against the vendored contract."""

from __future__ import annotations

import json
import re
import sys
from collections.abc import Callable
from pathlib import Path

from sdk_tools.protocol.gate import (
    MANIFEST,
    RUST_VALUES,
    RUST_WIRE,
    rust_declarations,
)
from sdk_tools.protocol.process import diagnose
from sdk_tools.protocol.binding_sources import is_validated_string
from sdk_tools.protocol.provenance import read_provenance
from sdk_tools.protocol.wire_projection import encoded_type, tuple_member, type_parts
from sdk_tools.shared import SDK_ROOT, camel_to_snake

from .fields import check_fields
from .routes import CLIENTS, normalize, routes_in


DANGLING = re.compile(r"^(\w+)\.(\w+) references `(.+)`, which has no definition in this manifest$")


def split_borrowed(unparsed: list[str], root: Path) -> tuple[list[str], list[str]]:
    """Identify which extraction failures need a borrowed declaration."""
    declared = set()
    for source in (root / RUST_WIRE / "types.rs", root / RUST_VALUES):
        if source.is_file():
            declared.update(re.findall(r"^pub (?:struct|enum) (\w+)", source.read_text(), re.M))
    failures: list[str] = []
    borrowed: list[str] = []
    for item in unparsed:
        m = DANGLING.match(item)
        names = re.findall(r"\w+", m.group(3)) if m else []
        names = [n for n in names if n != "Box"]
        if m and names and all(n in declared for n in names):
            borrowed += names
        else:
            failures.append(item)
    return failures, borrowed


def _http_shape(ty: str, aliases: dict, parameter: str | None) -> str:
    ty = encoded_type(ty, aliases)
    if ty == "T" and parameter is not None:
        return parameter
    if match := re.fullmatch(r"(\w+)<(.*)>", ty):
        wrapper, body = match.groups()
        args = [_http_shape(arg, aliases, parameter) for arg in type_parts(body)]
        if wrapper in ("Option", "Vec") and len(args) == 1:
            delimiter = "opt" if wrapper == "Option" else "list"
            return f"{delimiter}({args[0]})"
        return f"{wrapper}<{', '.join(args)}>"
    if re.fullmatch(r"[ui](?:8|16|32|64|128|size)", ty):
        return "int"
    if re.fullmatch(r"f(?:32|64)", ty):
        return "float"
    if re.fullmatch(r"\[(\w+); \d+\]", ty):
        return f"list({_http_shape(ty[1:ty.index(';')], aliases, parameter)})"
    return "string" if ty == "String" else ty


def _member_name(member: dict, rename_all: str | None) -> str:
    if name := member.get("serde", {}).get("rename"):
        return name
    name = member["name"]
    if rename_all == "snake_case":
        return camel_to_snake(name)
    if rename_all == "camelCase":
        head, *tail = name.split("_")
        return head[:1].lower() + head[1:] + "".join(n.title() for n in tail)
    if rename_all is not None:
        raise ValueError(f"unsupported Serde naming rule {rename_all!r}")
    return name


def _fields(entry: dict, shape: Callable[[dict], str], rename_all: str | None = None) -> dict:
    fields = {}
    for field in entry.get("fields", []):
        if field.get("serde", {}).get("skip"):
            continue
        name = _member_name(field, rename_all)
        if name in fields:
            raise ValueError(f"duplicate JSON field {name}")
        fields[name] = shape(field)
    return fields


def _variants(entry: dict, sdk_shape: Callable[[str], str] | None = None) -> dict:
    rename_all = entry.get("serde", {}).get("rename_all")
    variants = {}
    for variant in entry["variants"]:
        if variant.get("serde", {}).get("skip"):
            continue
        name = _member_name(variant, rename_all)
        if name in variants:
            raise ValueError(f"duplicate JSON variant {name}")
        if sdk_shape is None:
            shape = (variant.get("value"), variant.get("payload"), _fields(variant, lambda f: f["shape"]))
        else:
            payload = None
            if "payload" in variant:
                args = [sdk_shape(tuple_member(member)[0]) for member in type_parts(variant["payload"])]
                payload = args[0] if len(args) == 1 else f"tuple({', '.join(args)})"
            fields = _fields({"fields": variant.get("struct", [])}, lambda f: sdk_shape(f["type"]))
            # A name-encoded enum carries its variant names on the JSON wire;
            # its Rust discriminants are native storage tags the JSON never sees.
            number = variant.get("discriminant") if entry.get("encoding") == "int" else None
            shape = (number, payload, fields)
        variants[name] = shape
    return variants


def _compare_borrowed(manifest: dict, sdk: dict, pinned: dict) -> tuple[int, list[str]]:
    checked = 0
    findings = []
    aliases = {
        **sdk.get("aliases", {}),
        **{name: entry["newtype"] for name, entry in sdk["structs"].items() if "newtype" in entry},
        # A validated String newtype is a JSON string.
        **{name: "String" for name, entry in sdk["structs"].items() if is_validated_string(entry)},
    }
    names = sdk["structs"].keys() | sdk["enums"].keys()
    names |= pinned.get("structs", {}).keys() | pinned.get("enums", {}).keys()
    for group, declarations in (("dtos", "structs"), ("enums", "enums")):
        sdk_entries = sdk[declarations]
        for concrete, edge in manifest.get(group, {}).items():
            name, generic, arguments = concrete.partition("<")
            if name not in names and f"{name}Codec" not in names:
                continue
            if name not in sdk_entries:
                findings.append(f"{concrete}: missing Rust SDK {declarations[:-1]} declaration")
                continue
            own = sdk_entries[name]
            checked += 1
            try:
                parameter = None
                if generic:
                    args = type_parts(arguments.removesuffix(">"))
                    if len(args) != 1 or not arguments.endswith(">"):
                        raise ValueError(f"unsupported borrowed specialization {concrete}")
                    parameter = args[0]

                def sdk_shape(ty: str) -> str:
                    return _http_shape(ty, aliases, parameter)

                if group == "dtos":
                    expected = _fields(edge, lambda field: field["shape"], edge.get("serde", {}).get("rename_all"))
                    actual = _fields(own, lambda field: sdk_shape(field["type"]), own["serde"].get("rename_all"))
                else:
                    expected, actual = _variants(edge), _variants(own, sdk_shape)
                    if (edge.get("shape") == "int") != (own["encoding"] == "int"):
                        findings.append(f"{concrete}: JSON enum encoding differs")
                    for attr in ("tag", "content", "untagged"):
                        if edge.get("serde", {}).get(attr) != own["serde"].get(attr):
                            findings.append(f"{concrete}: JSON enum serde({attr}) differs")
                for member in sorted(expected.keys() | actual.keys()):
                    if expected.get(member) != actual.get(member):
                        findings.append(
                            f"{concrete}.{member}: edge={expected.get(member)!r} sdk={actual.get(member)!r}"
                        )
            except (AttributeError, LookupError, TypeError, ValueError) as error:
                findings.append(f"{concrete}: {error}")
    return checked, findings


def _check_borrowed(manifest: dict, root: Path) -> int:
    pin = root / MANIFEST
    if not ((root / RUST_WIRE).exists() or (root / RUST_VALUES).exists() or pin.exists()):
        return 0
    status, sdk = rust_declarations(root)
    if status:
        return status
    pinned = json.loads(pin.read_bytes()) if pin.is_file() else {}
    checked, findings = _compare_borrowed(manifest, sdk, pinned)
    print(f"   {checked} borrowed Rust declaration(s) compared")
    for finding in findings:
        print(f"HTTP borrowed declaration drift: {finding}", file=sys.stderr)
    return int(bool(findings))


def main(argv: list[str]) -> int:
    root = SDK_ROOT
    args = []
    strict_provenance = False
    for i, arg in enumerate(argv):
        if arg == "--root":
            if i + 1 >= len(argv):
                print("--root needs a directory", file=sys.stderr)
                return 2
            root = Path(argv[i + 1])
        elif i and argv[i - 1] == "--root":
            continue
        elif arg == "--strict-provenance":
            strict_provenance = True
        else:
            args.append(arg)

    manifest_path = Path(args[0]) if args else root / "contract" / "http-routes.json"
    source_path = root / "contract" / "SOURCE.txt"
    provenance = read_provenance(source_path)
    print("── Vendored HTTP contract baseline")
    print(f"   provenance: {provenance.summary(source_path)}")
    if provenance.status == "uncommitted":
        print("   !!! This gate compares SDKs with an uncommitted baseline, not a deployed edge.")
    if strict_provenance and not provenance.is_safe:
        print("error: --strict-provenance requires a committed baseline.", file=sys.stderr)
        return 2
    try:
        manifest = json.loads(manifest_path.read_bytes())
        if unparsed := manifest.get("unparsed", []):
            print(f"contract manifest has {len(unparsed)} unparsed items:", file=sys.stderr)
            for item in unparsed:
                print(f"  ! {item}", file=sys.stderr)
            _, borrowed = split_borrowed(unparsed, root)
            if borrowed:
                print(f"Re-extract the borrowed definitions: {', '.join(sorted(set(borrowed)))}", file=sys.stderr)
            return 1
        borrowed_status = _check_borrowed(manifest, root)
    except (AttributeError, LookupError, OSError, TypeError, ValueError, RecursionError) as error:
        return diagnose(f"http-contract: {manifest_path}", error)

    # Every route in the manifest is a tenant route the SDKs must implement.
    expected = {(r["method"], normalize(r["path"])) for r in manifest["routes"]}
    print(f"brain-edge exposes {len(expected)} tenant method+path combos "
          f"across {len({p for _, p in expected})} paths\n")

    failed = False
    for lang, rel in CLIENTS.items():
        path = root / rel
        if not path.exists():
            print(f"{lang:11} SOURCE NOT FOUND: {path}")
            failed = True
            continue
        have = routes_in(path.read_text())
        missing = sorted(expected - have)
        # A client route the edge does not serve is a 404 waiting to happen.
        extra = sorted({r for r in have if r[1].startswith("/v1/")} - expected)

        status = "ok" if not missing and not extra else "FAIL"
        print(f"{lang:11} {len(expected) - len(missing):2}/{len(expected)} routes   [{status}]")
        for meth, p in missing:
            print(f"              missing  {meth:6} {p}")
        for meth, p in extra:
            print(f"              not on the edge  {meth:6} {p}")
        if missing or extra:
            failed = True

    print()
    if failed:
        # The field check reads the same client methods this one just failed to
        # recognise, so running it now would report nonsense on top of a real
        # finding. Fix the routes first.
        print("HTTP contract drift. Either the SDK is missing a route the edge serves,", file=sys.stderr)
        print("or the vendored manifest is stale — refresh it per contract/SOURCE.txt.", file=sys.stderr)
        return 1

    rep, broken = check_fields(manifest, root, expected)
    drift = any(rep.findings.values())

    if rep.advisory:
        print(f"\nadvisory — {len(rep.advisory)} thing(s) this gate will not decide:")
        for row in sorted(set(rep.advisory)):
            print(f"  {row}")

    print()
    if broken:
        return 1
    if drift:
        total = sum(len(v) for v in rep.findings.values())
        print(f"{total} field(s) adrift between the SDKs and the edge:", file=sys.stderr)
        print("  sdk-only   the SDK sends or reads it and no edge DTO declares it —", file=sys.stderr)
        print("             it does nothing. Drop it, or add it to the edge.", file=sys.stderr)
        print("  edge-only  the edge declares it and no SDK user can reach it.", file=sys.stderr)
        print("  shape      both sides have it and disagree on the type.", file=sys.stderr)
        print("  body       the method sends a body the route's request_body_mode", file=sys.stderr)
        print("             refuses, or omits one it requires.", file=sys.stderr)
        print("  undeclared the route's response type is not a struct the gate can read,", file=sys.stderr)
        print("             so none of its fields were compared.", file=sys.stderr)
        print("Or the vendored manifest is stale — refresh it per contract/SOURCE.txt.", file=sys.stderr)
        return 1
    if borrowed_status:
        return borrowed_status
    print("All three SDKs cover the edge's HTTP surface, field for field.")
    return 0
