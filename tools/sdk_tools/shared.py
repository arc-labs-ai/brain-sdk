"""Input and reporting shared by the SDK checks."""

import json
import re
from pathlib import Path

SDK_ROOT = Path(__file__).resolve().parents[2]


def load_manifest(path: Path) -> dict:
    with path.open() as source:
        return json.load(source)


def camel_to_snake(name: str) -> str:
    return re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", name).lower()


# A struct's body runs to the first line holding only `}` at the indentation
# of its `struct` line, so a struct wrapped in `http_object! { … }` reads the
# same as one at column 0. Generic structs are not matched.
RUST_STRUCT = re.compile(r"^([ \t]*)(?:pub )?struct (\w+)\s*\{(.*?)\n\1\}", re.M | re.S)


def rust_struct_bodies(text: str) -> dict[str, str]:
    """`{struct: body}` for every braced Rust struct, plain or macro-wrapped."""
    return {m[2]: m[3] for m in RUST_STRUCT.finditer(text)}


def print_discrepancies(found: list[str]) -> int:
    print(f"discrepancies: {len(found)}\n")
    for problem in found:
        print(f"  {problem}")
    return int(bool(found))
