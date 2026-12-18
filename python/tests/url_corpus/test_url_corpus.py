"""Conformance tests for the Brain connection URL parser."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from brain_db_sdk import BrainUrl
from brain_db_sdk.errors import ConnectionUrlError

CORPUS = Path(__file__).resolve().parents[3] / "url-conformance" / "corpus.json"


def _corpus() -> dict[str, object]:
    return json.loads(CORPUS.read_text())


def test_every_corpus_case_is_executed() -> None:
    corpus = _corpus()
    valid = corpus["valid"]
    refuse = corpus["refuse"]
    expected = {case["name"] for case in valid + refuse}
    executed: set[str] = set()
    for case in valid:
        parsed = BrainUrl.parse(case["url"])
        assert str(parsed) == case["expect"]["display"]
        executed.add(case["name"])
    for case in refuse:
        with pytest.raises(ConnectionUrlError) as caught:
            BrainUrl.parse(case["url"])
        assert caught.value.code == case["code"]
        executed.add(case["name"])
    assert executed == expected


def test_wire_url_is_refused_by_http_options() -> None:
    with pytest.raises(ConnectionUrlError, match=r"native data plane.*brain\+https://.*HTTP edge"):
        BrainUrl.parse(
            "brain://brain_AAAABBBBCCCCDDDDEEEEFFFFGGGGHHHHIIIIJJJJKKK@brain.acme.example/acme"
        ).to_http_options()


def test_invalid_netloc_does_not_leak_credential() -> None:
    with pytest.raises(ConnectionUrlError) as caught:
        BrainUrl.parse("brain://brain_SECRETSECRETSECRET@ho\uff03st")
    err = caught.value
    assert err.code == "unsupported_scheme"
    assert "SECRETSECRET" not in str(err)
    assert err.__cause__ is None
    assert err.__suppress_context__ is True


@pytest.mark.parametrize("case", _corpus()["valid"], ids=lambda case: case["name"])
def test_valid_case(case: dict[str, object]) -> None:
    url = BrainUrl.parse(case["url"])
    expect = case["expect"]
    assert url.endpoint == expect["endpoint"]
    assert url.host == expect["host"]
    assert url.port == expect["port"]
    assert url.namespace == expect["namespace"]
    assert url.sslmode == expect["sslmode"]
    assert url.connect_timeout_ms == expect["connect_timeout_ms"]
    assert url.request_timeout_ms == expect["request_timeout_ms"]
    assert str(url) == expect["display"]
    assert repr(url) == f"BrainUrl({expect['display']!r})"
    canary = _corpus()["rules"]["secret_canary"]
    for rendered in (str(url), repr(url), format(url), ascii(url)):
        assert canary not in rendered
        assert rendered.split("://", 1)[1].split("@", 1)[0] in (
            "brain_…",
            r"brain_\u2026",
        )
    if "http_options" in expect:
        assert url.to_http_options()["base_url"] == expect["http_options"]["base_url"]


@pytest.mark.parametrize("case", _corpus()["refuse"], ids=lambda case: case["name"])
def test_refusal_case(case: dict[str, object]) -> None:
    with pytest.raises(ConnectionUrlError) as caught:
        BrainUrl.parse(case["url"])
    assert caught.value.code == case["code"]
    assert case["message_must_contain"] in str(caught.value)
