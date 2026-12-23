"""Compare public method names and DTO field names across the three SDKs.

Compare names after normalizing them to snake_case.
"""

from __future__ import annotations

import ast
import keyword
import re
import sys

from sdk_tools.shared import SDK_ROOT as ROOT, camel_to_snake

# Methods that exist for language reasons rather than protocol reasons, and so
# are not expected to appear in all three.
LANGUAGE_LOCAL = {
    # Rust splits borrow/own and sync/async where the others do not.
    "connect_with",
    "clone",
    "fmt",
    "drop",
    "default",
    "new",
    "from",
    "into",
    # `BrainHttpClient` configuration. Rust takes it through a builder
    # (`localhost`, `with_timeout`, `with_retry_policy`) because its `new`
    # requires base_url positionally; Python takes the same three as keyword
    # arguments with defaults, and TypeScript as fields on an options object.
    # Every setting is reachable in all three — only the spelling differs.
    "localhost",
    # Rust-only, and for a language reason: Python's constructor raises and
    # TypeScript's throws, so both validate the api_key and base_url from the
    # one constructor they have. Rust's `new` returns `Self` and cannot report
    # anything, and changing that signature is a breaking change — so the
    # validation lives in a second constructor until it can move. Same checks,
    # one extra name.
    "try_new",
    "with_timeout",
    "with_retry_policy",
    # `BrainHttpClient` construction from a parsed connection URL. Rust and
    # Python carry it on the class, as `from_url` / `from_env`. TypeScript
    # carries it in `src/url.ts`, as `brainHttpClientFromUrl` /
    # `brainHttpClientFromEnv`, because the `./http` subpath export must stay
    # loadable where `node:` does not exist: nothing reachable from
    # `src/http/index.ts` may name a Node builtin, not even type-only, and
    # `url.ts` reaches the wire tier's types. The dependency therefore points
    # inward — `url.ts` imports `http/`, never the reverse — which
    # `typescript/test/http-standalone/http-standalone.test.ts` enforces.
    # Both are reachable in all three SDKs; only the spelling and the module
    # differ. Neither name appears on the wire `BrainClient` surface in any
    # language, so this entry masks nothing there.
    "from_env",
    "from_url",
    # Rust takes a cancellation token here; Python uses task cancellation and TypeScript uses AbortSignal.
    "wait_settled_cancellable",
    # Rust uses a resume method; Python and TypeScript take the last event ID on subscribe.
    "subscribe_resuming",
    # Context-manager / disposal protocols, spelled differently per language.
    "enter",
    "exit",
    "aenter",
    "aexit",
    "dispose",
    "symbol_dispose",
    "iter",
    "next",
    "anext",
    "aiter",
    "return",
    "throw",
}


def rust_impl_body(text: str, impl_for: str) -> str:
    """Body of the inherent impl for a Rust type.

    The impl block is found by brace balance rather than a non-greedy match: a
    lookahead to the next `impl` runs past the closing brace on any block that
    contains a nested one, which silently merges two types' surfaces.
    """
    m = re.search(rf"^impl {re.escape(impl_for)}\s*\{{", text, re.M)
    if m is None:
        return ""
    depth = 0
    for j in range(m.end() - 1, len(text)):
        if text[j] == "{":
            depth += 1
        elif text[j] == "}":
            depth -= 1
            if depth == 0:
                break
    return text[m.end() : j]


def rust_methods(text: str, impl_for: str) -> set[str]:
    return set(re.findall(r"\bpub (?:async )?fn (\w+)", rust_impl_body(text, impl_for)))


def python_methods(text: str, cls: str) -> set[str]:
    """`def` / `async def` at one indent level inside `class <cls>`."""
    m = re.search(rf"^class {re.escape(cls)}[:(]", text, re.M)
    if m is None:
        return set()
    rest = text[m.end() :]
    end = re.search(r"^class \w", rest, re.M)
    body = rest[: end.start()] if end else rest
    return {
        n
        for n in re.findall(r"^    (?:async )?def (\w+)\(", body, re.M)
        if not n.startswith("_")
    }


def ts_methods(text: str, cls: str) -> set[str]:
    """Methods at one indent level inside `export class <cls>`."""
    m = re.search(rf"^export class {re.escape(cls)}[\s{{]", text, re.M)
    if m is None:
        return set()
    brace = text.index("{", m.start())
    depth = 0
    for j in range(brace, len(text)):
        if text[j] == "{":
            depth += 1
        elif text[j] == "}":
            depth -= 1
            if depth == 0:
                break
    body = text[brace + 1 : j]
    body = re.sub(r"/\*.*?\*/", "", body, flags=re.S)
    body = re.sub(r"//[^\n]*", "", body)
    out: set[str] = set()
    for name in re.findall(r"^  (?:static |async |get |readonly )*([a-zA-Z_]\w*)\s*[(<]", body, re.M):
        if name in ("constructor", "if", "for", "while", "switch", "return", "catch"):
            continue
        if name.startswith("_"):
            continue
        out.add(name)
    # TypeScript constructor parameter properties (`public readonly x: T`) are
    # public surface, and the other two SDKs expose the same thing as an
    # accessor. Reading only method position reported `connection` as missing
    # from TypeScript when it is a field there -- a difference in language
    # idiom, not in API.
    out |= set(re.findall(r"\bpublic (?:readonly )?([a-zA-Z_]\w*)\s*:", body))
    return out


SURFACES = [
    (
        "BrainClient (wire)",
        lambda: rust_methods((ROOT / "rust/src/client.rs").read_text(), "BrainClient"),
        lambda: python_methods(
            (ROOT / "python/src/brain_db_sdk/client.py").read_text(), "BrainClient"
        ),
        lambda: ts_methods((ROOT / "typescript/src/client.ts").read_text(), "BrainClient"),
    ),
    (
        "BrainHttpClient (HTTP)",
        lambda: rust_methods((ROOT / "rust/src/http/client.rs").read_text(), "BrainHttpClient"),
        lambda: python_methods(
            (ROOT / "python/src/brain_db_sdk/http/client.py").read_text(), "BrainHttpClient"
        ),
        lambda: ts_methods(
            (ROOT / "typescript/src/http/client.ts").read_text(), "BrainHttpClient"
        ),
    ),
]

# A floor per surface. An extractor that silently matches nothing reports "no
# differences", which reads exactly like success -- the failure mode that let
# the HTTP manifest drop every enum DTO without a trace.
MINIMUM = {"BrainClient (wire)": 40, "BrainHttpClient (HTTP)": 15}


# ── Field-level parity for the HTTP DTOs ────────────────────────────────────
#
# WHY A SECOND CHECK. The verb check above compares METHOD NAMES, and it has
# been green while three real gaps sat in the types those methods take and
# return: `include_trace` on recall, and `cursor` / `next_cursor` on the
# entity, relation and statement list endpoints — all present in TypeScript,
# all absent from Python and Rust. Every one of them is a feature the cloud
# gateway serves that two of the three SDKs could not ask for. "Same verbs"
# was never the claim worth making; "same arguments and same results" is.
#
# This parses the declared fields of every DTO that all three SDKs name, and
# compares them snake-cased. It is deliberately dumb about types — a field
# that exists in one language and not another is the drift that has actually
# happened here; a `u32` against a `number` is not.

FIELD_SOURCES = {
    "rust": "rust/src/http/types.rs",
    "python": "python/src/brain_db_sdk/http/types.py",
    "typescript": "typescript/src/http/types.ts",
}

# Differences that are correct. Keep the reason with the entry.
FIELD_LOCAL = {
    ("ForgottenEvent", "cursor"),  # Rust offers cursor(); Python and TypeScript expose a field.
    ("LaggedEvent", "cursor"),  # Rust offers cursor(); Python and TypeScript expose a field.
    ("LifecycleEvent", "cursor"),  # Rust offers cursor(); Python and TypeScript expose a field.
    ("RestoredEvent", "cursor"),  # Rust offers cursor(); Python and TypeScript expose a field.
    ("SupersededEvent", "cursor"),  # Rust offers cursor(); Python and TypeScript expose a field.
}

# A floor, for the same reason MINIMUM exists above: an extractor that matches
# nothing reports "no differences", which reads exactly like success.
MINIMUM_SHARED_DTOS = 25


def rust_struct_fields(text: str) -> dict[str, set[str]]:
    fields = {}
    getter = r"\bpub (?:const )?fn (\w+)\(&self\)\s*->[^{}]+\{\s*&?self\.\1(?:\.as_(?:ref|deref)\(\))?\s*\}"
    for name, body in re.findall(r"pub struct (\w+)\s*\{(.*?)\n\}", text, re.S):
        public = set(re.findall(r"^\s*pub (\w+):", body, re.M))
        private = set(re.findall(r"^\s*(\w+):", body, re.M))
        getters = set(re.findall(getter, rust_impl_body(text, name)))
        fields[name] = public | (private & getters)
    return fields


def python_wire_name(name: str) -> str:
    """A field named after a Python keyword carries a trailing `_`; its wire name drops it."""
    return name[:-1] if name.endswith("_") and keyword.iskeyword(name[:-1]) else name


def python_dataclass_fields(text: str) -> dict[str, set[str]]:
    return {
        node.name: {
            python_wire_name(field.target.id)
            for field in node.body
            if isinstance(field, ast.AnnAssign)
            and field.simple
            and isinstance(field.target, ast.Name)
        }
        for node in ast.parse(text).body
        if isinstance(node, ast.ClassDef) and not (node.bases or node.keywords)
    }


def ts_interface_fields(text: str) -> dict[str, set[str]]:
    return {
        m.group(1): {camel_to_snake(f) for f in re.findall(r"^\s*(\w+)\??:", m.group(2), re.M)}
        for m in re.finditer(r"export interface (\w+)\s*\{(.*?)\n\}", text, re.S)
    }


def compare_fields() -> bool:
    """True on drift."""
    per_lang = {
        "rust": rust_struct_fields((ROOT / FIELD_SOURCES["rust"]).read_text()),
        "python": python_dataclass_fields((ROOT / FIELD_SOURCES["python"]).read_text()),
        "typescript": ts_interface_fields((ROOT / FIELD_SOURCES["typescript"]).read_text()),
    }
    shared = sorted(set.intersection(*(set(d) for d in per_lang.values())))

    print("── HTTP DTO fields")
    print(f"   {len(shared)} type(s) declared in all three")
    if len(shared) < MINIMUM_SHARED_DTOS:
        print(
            f"   ! only {len(shared)} shared types (< {MINIMUM_SHARED_DTOS}); the parser "
            "is not seeing these files — treat the result as unusable",
            file=sys.stderr,
        )
        return True

    drifted = 0
    for name in shared:
        sets = {lang: per_lang[lang][name] for lang in per_lang}
        everywhere = set.intersection(*sets.values())
        anywhere = set.union(*sets.values())
        missing = sorted(f for f in anywhere - everywhere if (name, f) not in FIELD_LOCAL)
        if not missing:
            continue
        drifted += 1
        print(f"   {name}:")
        for field in missing:
            have = sorted(l for l, f in sets.items() if field in f)
            lack = sorted(l for l, f in sets.items() if field not in f)
            print(f"     {field:28} in {'+'.join(have):24} missing from {'+'.join(lack)}")
    if drifted:
        print(f"   {drifted} type(s) with field drift")
    else:
        print("   every shared type declares the same fields in all three")
    print()
    return drifted > 0


def main() -> int:
    failed = False
    for label, get_rust, get_py, get_ts in SURFACES:
        langs = {
            "rust": {camel_to_snake(n) for n in get_rust()},
            "python": {camel_to_snake(n) for n in get_py()},
            "typescript": {camel_to_snake(n) for n in get_ts()},
        }
        for name in langs:
            langs[name] -= LANGUAGE_LOCAL

        print(f"── {label}")
        for name, methods in langs.items():
            print(f"   {name:11} {len(methods):3} methods")
            floor = MINIMUM[label]
            if len(methods) < floor:
                print(
                    f"   ! {name} extracted only {len(methods)} (< {floor}); the parser "
                    "is not seeing this surface — treat the result as unusable",
                    file=sys.stderr,
                )
                failed = True

        everywhere = set.intersection(*langs.values())
        anywhere = set.union(*langs.values())
        missing = sorted(anywhere - everywhere)
        if missing:
            failed = True
            print(f"   {len(missing)} verb(s) not present in all three:")
            for verb in missing:
                have = sorted(n for n, m in langs.items() if verb in m)
                lack = sorted(n for n, m in langs.items() if verb not in m)
                print(f"     {verb:34} in {'+'.join(have):24} missing from {'+'.join(lack)}")
        else:
            print(f"   all {len(everywhere)} verbs present in all three")
        print()

    if compare_fields():
        failed = True

    if failed:
        print(
            "API surface drift: something reachable from one SDK is not reachable from\n"
            "another. Either add it, or -- if it is genuinely language-local --\n"
            "add the name to LANGUAGE_LOCAL / FIELD_LOCAL with a reason.",
            file=sys.stderr,
        )
        return 1
    print("All three SDKs expose the same public API surface.")
    return 0
