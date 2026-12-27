"""Tests for the JSON and quote checks. Good answers must pass and bad ones must fail."""

import pytest

from thriftgate.checks.code_check import extract_code
from thriftgate.checks.json_check import check_json
from thriftgate.checks.quote_check import check_quote
from thriftgate.checks.types import CheckUnavailable, JsonTask, QuoteTask

CITY_SCHEMA = {
    "type": "object",
    "properties": {"city": {"type": "string"}},
    "required": ["city"],
}
SOURCE = "The gate opens at nine.\nStaff said: \u201cit\u2019s never late\u201d on Monday."


def json_check(answer, schema=None):
    return check_json(answer, JsonTask(type="json", json_schema=schema))


def quote_check(answer, source=SOURCE, **options):
    return check_quote(answer, QuoteTask(type="quote", source=source, **options))


@pytest.mark.parametrize("answer", ['{"a": 1}', "[]", ' \n{"a": null}\n', '"text"'])
def test_valid_json_passes(answer):
    assert json_check(answer).passed


@pytest.mark.parametrize(
    "answer",
    [
        "",
        "Sure! Here it is: {}",
        '```json\n{"a": 1}\n```',
        "{'a': 1}",
        '{"a": 1,}',
        '{"a": NaN}',
        '{"a": 1',
        "[" * 200_000,
    ],
)
def test_invalid_json_fails(answer):
    assert not json_check(answer).passed


def test_schema_checks_the_shape():
    assert json_check('{"city": "Paris"}', CITY_SCHEMA).passed
    assert "required" in json_check('{"town": "Paris"}', CITY_SCHEMA).reason
    assert "type" in json_check('{"city": 7}', CITY_SCHEMA).reason


def test_reason_does_not_repeat_the_answer():
    schema = {"properties": {"name": {"type": "integer"}}}
    assert "secret-name" not in json_check('{"name": "secret-name"}', schema).reason


def test_schema_cannot_make_us_download_anything():
    with pytest.raises(CheckUnavailable):
        json_check("{}", {"$ref": "https://example.test/schema.json"})


@pytest.mark.parametrize(
    "answer",
    [
        "The gate opens at nine.",
        '"The gate opens at nine."',
        "opens at  nine. Staff said",
        "it's never late",
    ],
)
def test_real_quotes_pass(answer):
    assert quote_check(answer).passed


@pytest.mark.parametrize(
    "answer",
    [
        "",
        "...",
        "The gate",
        "The gate opens at ten.",
        "the gate opens at nine",
        "The source says: The gate opens at nine.",
    ],
)
def test_invented_or_short_quotes_fail(answer):
    assert not quote_check(answer).passed


def test_quote_must_match_whole_words():
    assert not quote_check("art is long", source="He is smart is longer").passed


def test_extract_code_takes_the_first_block_or_everything():
    assert extract_code("Here:\n```python\nx = 1\n```\nUse:\n```\nx = 2\n```") == "x = 1\n"
    assert extract_code("x = 1") == "x = 1"
