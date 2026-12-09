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


def print_discrepancies(found: list[str]) -> int:
    print(f"discrepancies: {len(found)}\n")
    for problem in found:
        print(f"  {problem}")
    return int(bool(found))
