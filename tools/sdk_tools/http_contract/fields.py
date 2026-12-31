"""Compare top-level contract DTO fields with route-bound SDK fields."""

from __future__ import annotations

import re
import sys
from pathlib import Path

from .bindings import (
    py_bindings,
    py_types,
    rust_bindings,
    rust_types,
    strip_comments,
    ts_bindings,
    ts_decimal_keys,
    ts_types,
)
from .bodies import ALWAYS, MAYBE, NEVER
from .routes import CLIENTS, TS_JSON, TYPES, normalize


# Accepted differences are keyed by (route, language, wire name).
ALLOWED: set[tuple[str, str, str]] = set()

# Response fields every edge JSON response carries outside its DTO: the
# edge's `ReceiptJson` wraps each body with `receipt` (and `trace_id` when
# tracing is on), and the server request id travels in the
# `brain-server-request-id` header, which an SDK may surface as a field. The
# manifest records the DTO only, so these are not drift on any route.
RESPONSE_ENVELOPE = frozenset({"receipt", "trace_id", "server_request_id"})

# SDKs whose every route response is a struct the parser reads. A response
# type it cannot read there is a finding: its fields were never compared.
DECLARES_EVERY_RESPONSE = frozenset({"rust"})

# A field comparison fails if the parser binds too few routes.
MIN_BOUND_FRACTION = 0.8


def contract_kind(shape: str) -> str:
    """The manifest's shape grammar, reduced to what can be compared."""
    while True:
        m = re.fullmatch(r"(opt|list)\((.*)\)", shape)
        if not m:
            break
        if m.group(1) == "list":
            return "list"
        shape = m.group(2)
    return {"string": "string", "int": "int", "float": "float", "bool": "bool"}.get(
        shape, "?"
    )


def contract_fields(
    dtos: dict, name: str, seen: frozenset[str] = frozenset()
) -> dict[str, tuple[str, set[str]]]:
    """`{wire_name: (kind, spellings)}` for a DTO, flattened fields expanded.

    `spellings` is every name that satisfies the field — the declared one, its
    `serde(rename)`, and its `serde(alias)`. They have to travel together: the
    edge accepts `cue` for `RecallBody::query` and `type` for
    `ListRelationsQuery::relation_type`, and an SDK spelling either one is
    correct, not missing.

    `serde(flatten)` fields have no name on the wire at all — the inner DTO's
    fields appear in their place — so they are expanded rather than compared.
    `SupersedeStatementBody` is nothing but a flattened `CreateStatementBody`,
    so without this the whole body reads as missing from all three SDKs.
    """
    if name in seen or name not in dtos:
        return {}
    seen = seen | {name}
    out: dict[str, tuple[str, set[str]]] = {}
    for field in dtos[name]["fields"]:
        serde = field.get("serde") or {}
        if serde.get("flatten"):
            shape = field["shape"]
            optional = re.fullmatch(r"opt\((.*)\)", shape)
            out.update(contract_fields(dtos, optional[1] if optional else shape, seen))
            continue
        wire = serde.get("rename") or field["name"]
        spellings = {field["name"], wire}
        if serde.get("alias"):
            spellings.add(serde["alias"])
        out[wire] = (contract_kind(field["shape"]), spellings)
    return out


def kinds_agree(contract: str, sdk: str) -> bool:
    """Only an unambiguous disagreement counts.

    `?` on either side means one of them is a nested DTO, a map or a union this
    does not model — not evidence of anything. TypeScript's `number` is both
    `int` and `float`, so it satisfies either.

    `bigint` is the TypeScript SDK's 64-bit integer — the `*_unix_nanos`
    timestamps and the session ids, which a `number` rounds. It is an `int` and
    only an `int`: against a `float` it is a real disagreement, not an
    unmodelled type, so it must not fall through to `?` and be waved past.
    """
    if contract == "?" or sdk == "?":
        return True
    if sdk == "number":
        return contract in ("int", "float")
    if sdk == "bigint":
        return contract == "int"
    return contract == sdk


class Report:
    def __init__(self) -> None:
        self.findings: dict[str, list[str]] = {}
        self.advisory: list[str] = []
        self.bound: dict[str, int] = {}
        self.fields: dict[str, int] = {}

    def finding(self, lang: str, kind: str, label: str, where: str, detail: str) -> None:
        self.findings.setdefault(lang, []).append(
            f"{kind:11} {label:40} {where:8} {detail}"
        )


def compare_route(rep: Report, route: dict, dtos: dict, sdks: dict) -> None:
    """One route, three SDKs, both directions, against the manifest."""
    key = (route["method"], normalize(route["path"]))
    label = f"{route['method']} {normalize(route['path'])}"

    expected_req: dict[str, tuple[str, set[str]]] = {}
    # Query and body are one request as far as a caller is concerned, so they
    # are compared as one set. Query values travel as text, so only body
    # shapes are compared.
    body_shapes: set[str] = set()
    for part in ("query", "request_body"):
        dto = route.get(part)
        if dto and dto in dtos:
            fields = contract_fields(dtos, dto)
            expected_req.update(fields)
            if part == "request_body":
                body_shapes |= set(fields)
    expected_resp = (
        contract_fields(dtos, route["response"])
        if route.get("response") in dtos
        else {}
    )

    for lang, sdk in sdks.items():
        bindings = sdk["bindings"].get(key, [])
        if not bindings:
            rep.advisory.append(f"{label:40} {lang:11} no client method takes this route")
            continue
        rep.bound[lang] = rep.bound.get(lang, 0) + 1
        for bind in bindings:
            check_body_mode(rep, lang, label, bind, route.get("request_body_mode"))
            compare_binding(
                rep, lang, label, bind, sdk["types"], sdk.get("request_types", sdk["types"]),
                expected_req, body_shapes,
                expected_resp, route.get("streaming"),
            )


def check_body_mode(rep: Report, lang: str, label: str, bind: dict, mode: str | None) -> None:
    """Hold one client method to the route's `request_body_mode`.

    A `refused` route answers 400 to any non-empty body, so a method that may
    send one fails; a `required` route refuses a missing body, so a method that
    never sends one fails. An `optional` body may be sent or omitted, and an
    `ignored` one is discarded unread.
    """
    sends = bind.get("body")
    if mode == "refused" and sends in (ALWAYS, MAYBE):
        rep.finding(lang, "body", label, "request", f"{bind['method']} sends a body; the edge refuses one")
    elif mode == "required" and sends == NEVER:
        rep.finding(lang, "body", label, "request", f"{bind['method']} sends no body; the edge requires one")
    elif mode in ("refused", "required") and sends is None:
        rep.advisory.append(
            f"{label:40} {lang:11} {bind['method']} does not call a transport helper "
            f"the gate reads, so its body is not held to `{mode}`"
        )


def compare_binding(
    rep: Report, lang: str, label: str, bind: dict, declared: dict, request_types: dict,
    expected_req: dict[str, tuple[str, set[str]]], body_shapes: set[str],
    expected_resp: dict[str, tuple[str, set[str]]], streaming: str | None,
) -> None:
    declares_request = bool(expected_req)
    # --- request -------------------------------------------------------
    if lang == "python":
        sdk_req: dict[str, str] | None = {k: "?" for k in bind["sent"]}
        sends_something = bool(bind["sent"])
    else:
        sdk_req = {}
        for name in bind["req"]:
            sdk_req.update(request_types.get(name, {}))
        sends_something = bool(bind["req"])
        if not sends_something:
            sdk_req = None

    if sdk_req is not None and declares_request:
        for name, kind in sdk_req.items():
            match = next(
                (w for w, (_, sp) in expected_req.items() if name in sp), None
            )
            if match is None:
                if (label, lang, name) not in ALLOWED:
                    rep.finding(lang, "sdk-only", label, "request", name)
            elif match in body_shapes and not kinds_agree(
                expected_req[match][0], kind
            ):
                rep.finding(
                    lang,
                    "shape",
                    label,
                    "request",
                    f"{match}: edge {expected_req[match][0]} / sdk {kind}",
                )
            rep.fields[lang] = rep.fields.get(lang, 0) + 1
        for wire, (_, spellings) in expected_req.items():
            if not (spellings & set(sdk_req)) and (label, lang, wire) not in ALLOWED:
                rep.finding(lang, "edge-only", label, "request", wire)
    elif sends_something and not declares_request:
        # The manifest is generated; a handler taking its body through an
        # extractor the generator does not model would look exactly like
        # this. Too close to call from here, so it is said out loud and
        # left to a human rather than failing the build.
        rep.advisory.append(
            f"{label:40} {lang:11} sends a request body; the manifest "
            "declares no request DTO for this route"
        )

    # --- response ------------------------------------------------------
    resp_type = bind["resp"]
    if streaming == "sse" and resp_type == "Subscription":
        resp_type = "SubscriptionEvent"
    if resp_type not in declared:
        if expected_resp and lang in DECLARES_EVERY_RESPONSE:
            rep.finding(lang, "undeclared", label, "response", str(resp_type))
        elif expected_resp:
            rep.advisory.append(
                f"{label:40} {lang:11} returns {resp_type}, which is not a "
                "declared type — fields not compared"
            )
        return
    sdk_resp = declared[resp_type]
    for wire, (kind, spellings) in expected_resp.items():
        hit = sorted(spellings & set(sdk_resp))
        if not hit:
            if (label, lang, wire) not in ALLOWED:
                rep.finding(lang, "edge-only", label, "response", wire)
        elif not kinds_agree(kind, sdk_resp[hit[0]]):
            rep.finding(
                lang,
                "shape",
                label,
                "response",
                f"{wire}: edge {kind} / sdk {sdk_resp[hit[0]]}",
            )
        rep.fields[lang] = rep.fields.get(lang, 0) + 1
    if expected_resp:
        every_spelling = {s for _, sp in expected_resp.values() for s in sp}
        for name in sdk_resp:
            if name in RESPONSE_ENVELOPE:
                continue
            if name not in every_spelling and (label, lang, name) not in ALLOWED:
                rep.finding(lang, "sdk-only", label, "response", name)


def check_fields(manifest: dict, root: Path, expected: set) -> tuple[Report, bool]:
    dtos = manifest["dtos"]
    sdks: dict[str, dict] = {}
    unusable: dict[str, str] = {}
    for lang in CLIENTS:
        client = strip_comments(
            (root / CLIENTS[lang]).read_text(), backtick=(lang == "typescript")
        )
        types_src = (root / TYPES[lang]).read_text()
        if lang == "rust":
            declared = rust_types(strip_comments(types_src))
            bindings = rust_bindings(client, declared)
        elif lang == "typescript":
            codecs, request_keys, response_keys = "", frozenset(), frozenset()
            if (root / TS_JSON).is_file():
                try:
                    codecs = strip_comments((root / TS_JSON).read_text(), backtick=True)
                    request_keys = ts_decimal_keys(codecs, "request")
                    response_keys = ts_decimal_keys(codecs, "response")
                except (OSError, SyntaxError, ValueError) as exc:
                    unusable[lang] = str(exc)
                    continue
            metadata_path = (root / TYPES[lang]).with_name("metadata.ts")
            if metadata_path.is_file():
                types_src += "\n" + metadata_path.read_text()
            types_src = strip_comments(types_src, backtick=True)
            declared = ts_types(types_src, codecs, response_keys)
            sdks[lang] = {
                "types": declared,
                "request_types": ts_types(types_src, codecs, request_keys, response=False),
                "bindings": ts_bindings(client, declared),
            }
            continue
        else:
            declared = py_types(types_src)
            bindings = py_bindings((root / CLIENTS[lang]).read_text())
        sdks[lang] = {"types": declared, "bindings": bindings}

    rep = Report()
    for route in manifest["routes"]:
        compare_route(rep, route, dtos, sdks)

    # Say how much of the manifest never came under the comparison at all, so
    # the number of findings is read against the size of the blind spot rather
    # than against the manifest's DTO count. A nested DTO is only reached when
    # it is also a top-level shape for a route.
    top_level = {
        route[part]
        for route in manifest["routes"]
        for part in ("query", "request_body", "response")
        if route.get(part)
    }
    nested_only = sorted(set(dtos) - top_level)
    if nested_only:
        rep.advisory.append(
            f"{len(nested_only)} DTO(s) appear only nested inside another and are "
            f"compared as a shape, not field by field: {', '.join(nested_only[:6])}"
            + (" …" if len(nested_only) > 6 else "")
        )

    floor = int(len(expected) * MIN_BOUND_FRACTION)
    broken = False
    print(f"field comparison, against {len(dtos)} edge DTOs\n")
    for lang in CLIENTS:
        bound, fields = rep.bound.get(lang, 0), rep.fields.get(lang, 0)
        rows = rep.findings.get(lang, [])
        status = "ok" if not rows else "FAIL"
        if lang in unusable or bound < floor:
            status = "UNUSABLE"
            broken = True
        print(
            f"{lang:11} {bound:2}/{len(expected)} routes   "
            f"{fields:4} fields   [{status}]"
        )
        for row in sorted(rows):
            print(f"              {row}")
        if lang in unusable:
            print(f"              {TS_JSON}: {unusable[lang]}", file=sys.stderr)
        elif bound < floor:
            print(
                f"              only {bound} of {len(expected)} routes bound to a "
                f"client method (floor {floor}) — the parser has lost touch with "
                "the source; this result means nothing",
                file=sys.stderr,
            )
    return rep, broken
