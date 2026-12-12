"""Check SDK HTTP routes and fields against the vendored contract."""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

from sdk_tools.protocol.provenance import read_provenance
from sdk_tools.shared import SDK_ROOT

from .fields import check_fields
from .routes import CLIENTS, normalize, routes_in


# The Rust module the edge imports its borrowed wire types from
# (`brain_db_sdk::wire::types`). The edge's manifest generator reads only the
# edge's own `src/dto`, so a DTO field typed with one of these is reported as a
# reference with no definition.
WIRE_TYPES = Path("rust/src/wire/types.rs")

DANGLING = re.compile(r"^(\w+)\.(\w+) references `(.+)`, which has no definition in this manifest$")


def split_borrowed(unparsed: list[str], root: Path) -> tuple[list[str], list[str]]:
    """Separate references to brain-db-sdk wire types from real parse failures.

    A dangling reference is accepted only when every type it names is declared
    `pub struct` or `pub enum` in {WIRE_TYPES}; anything else stays unparsed
    and fails the gate. Field comparison treats such a field as a nested shape,
    so accepting the reference does not hide a field from the comparison.
    """
    wire = (root / WIRE_TYPES).read_text() if (root / WIRE_TYPES).exists() else ""
    declared = set(re.findall(r"^pub (?:struct|enum) (\w+)", wire, re.M))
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
    manifest = json.loads(manifest_path.read_text())

    unparsed, borrowed = split_borrowed(manifest.get("unparsed", []), root)
    if unparsed:
        print(f"contract manifest has {len(unparsed)} unparsed items — not trustworthy:")
        for u in unparsed[:10]:
            print(f"  ! {u}")
        return 1
    if borrowed:
        names = sorted(set(borrowed))
        print(f"   {len(names)} brain-db-sdk wire type(s) on edge DTO fields, declared in "
              f"{WIRE_TYPES}: {', '.join(names)}")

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
        print("Or the vendored manifest is stale — refresh it per contract/SOURCE.txt.", file=sys.stderr)
        return 1
    print("All three SDKs cover the edge's HTTP surface, field for field.")
    return 0
