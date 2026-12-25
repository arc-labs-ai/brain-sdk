from pathlib import Path

import cbor2
import pytest
from corpus_fixtures import read_body_fixture

from brain_db_sdk.errors import ProtocolError
from brain_db_sdk.wire.cbor import CborError
from brain_db_sdk.wire.types import (
    EntityGetResponse,
    MemoryListRequest,
    RecallResponseFrame,
    RelationCreateRequest,
    StatementCreateRequest,
    decode_payload,
)

CORPUS = Path(__file__).resolve().parents[3] / "conformance/corpus"
ID = b"0123456789abcdef"
HEAD = b"\x50" + ID
FORMS = [
    pytest.param(HEAD, True, id="definite"),
    pytest.param(b"\x5f\x48" + ID[:8] + b"\x48" + ID[8:] + b"\xff", True, id="chunked"),
    pytest.param(b"\x4f" + ID[:15], False, id="short"),
    pytest.param(b"\x51" + ID + b"x", False, id="long"),
    pytest.param(b"\x70" + ID, False, id="text"),
    pytest.param(cbor2.dumps(list(ID)), False, id="array"),
    pytest.param(b"\xd9\x03\xe8" + HEAD, False, id="tagged"),
    pytest.param(b"\xd9\xd9\xf7" + HEAD, False, id="self-described"),
    pytest.param(b"\xd8\x1c" + HEAD, False, id="shareable"),
    pytest.param(b"\xd9\x01\x00" + HEAD, False, id="string-reference-namespace"),
    pytest.param(b"\x5f\x4f" + ID[:15] + b"\xff", False, id="short-chunked"),
]


def raw_case(name: str) -> dict:
    return cbor2.loads(read_body_fixture(CORPUS, name))


def nested_cases():
    merge = raw_case("resp_entity_get")
    merge["resolved_from"] = [bytes(16), ID]
    listing = raw_case("req_memory_list")
    listing["entity"] = ID
    trace = raw_case("resp_recall_trace_space_reads")
    trace["trace"]["occurrence"]["hop"]["paths"] = [
        {
            "seed": 1,
            "r1": None,
            "entity": ID,
            "r2": None,
            "target": 2,
            "path_score": 0.5,
            "depth": 2,
            "admitted": True,
        }
    ]
    reads = raw_case("resp_recall_trace_space_reads")
    reads["trace"]["space_reads"][0]["space"] = ID
    statement = raw_case("req_statement_create")
    statement["evidence"]["Inline"] = [bytes(16), ID]
    relation = raw_case("req_relation_create")
    relation["evidence"]["Inline"] = [bytes(16), ID]
    return {
        "merge trail": (EntityGetResponse, merge, lambda v: v.resolved_from[1]),
        "entity filter": (MemoryListRequest, listing, lambda v: v.entity),
        "hop path": (RecallResponseFrame, trace, lambda v: v.trace.occurrence.hop.paths[0].entity),
        "space read": (RecallResponseFrame, reads, lambda v: v.trace.space_reads[0].space),
        "statement evidence": (StatementCreateRequest, statement, lambda v: v.evidence.value[1]),
        "relation evidence": (RelationCreateRequest, relation, lambda v: v.evidence.value[1]),
    }


@pytest.mark.parametrize(
    "site",
    [
        "merge trail",
        "entity filter",
        "hop path",
        "space read",
        "statement evidence",
        "relation evidence",
    ],
)
@pytest.mark.parametrize(("form", "accepted"), FORMS)
def test_nested_identifier_requires_an_untagged_sixteen_byte_string(
    site: str,
    form: bytes,
    accepted: bool,
) -> None:
    typ, raw, read_id = nested_cases()[site]
    body = cbor2.dumps(raw)
    assert body.count(HEAD) == 1
    wire = body.replace(HEAD, form)
    if accepted:
        assert read_id(decode_payload(typ, wire)) == ID
    else:
        with pytest.raises((ProtocolError, CborError, ValueError)):
            decode_payload(typ, wire)


@pytest.mark.parametrize(
    ("name", "typ"),
    [
        ("req_statement_create", StatementCreateRequest),
        ("req_relation_create", RelationCreateRequest),
    ],
)
def test_empty_inline_evidence_is_a_present_empty_array(name: str, typ: type) -> None:
    raw = raw_case(name)
    raw["evidence"] = {"Inline": []}
    assert decode_payload(typ, cbor2.dumps(raw)).evidence.value == []
