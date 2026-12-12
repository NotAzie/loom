from __future__ import annotations

import json

import pytest

from loom_api import structured
from loom_api.tools import parse_tool_calls, safe_eval
from loom_api.utils import estimate_tokens, extract_json


def test_extract_json_from_prose():
    assert extract_json('here you go:\n```json\n{"a": 1}\n```\ndone') == {"a": 1}
    assert extract_json('prefix {"a": [1, 2, {"b": true}]} suffix') == {"a": [1, 2, {"b": True}]}
    with pytest.raises(ValueError):
        extract_json("no json here")


def test_parse_tool_calls_shapes():
    calls = parse_tool_calls('{"tool_calls":[{"name":"calc","arguments":{"x":1}}]}')
    assert calls == [{"name": "calc", "arguments": {"x": 1}}]
    calls = parse_tool_calls('{"function":{"name":"calc","arguments":"{\\"x\\": 2}"}}')
    assert calls[0]["name"] == "calc"
    assert calls[0]["arguments"] == {"x": 2}
    assert parse_tool_calls("just prose") == []


def test_json_schema_validation():
    schema = {
        "type": "object",
        "properties": {
            "name": {"type": "string", "minLength": 2},
            "age": {"type": "integer", "minimum": 0},
            "tags": {"type": "array", "items": {"type": "string"}, "uniqueItems": True},
        },
        "required": ["name", "age"],
        "additionalProperties": False,
    }
    assert structured.validate({"name": "Al", "age": 3, "tags": ["a"]}, schema) == []
    errors = structured.validate({"name": "A", "age": -1, "extra": True, "tags": ["a", "a"]}, schema)
    assert len(errors) >= 3
    with pytest.raises(structured.SchemaError):
        structured.parse_and_validate('{"name": 5}', schema)


def test_safe_eval():
    assert safe_eval("2 + 3 * 4") == 14
    assert round(safe_eval("sqrt(16) + 1"), 5) == 5
    with pytest.raises(ValueError):
        safe_eval("__import__('os').system('echo hi')")


def test_estimate_tokens():
    assert estimate_tokens("") == 0
    assert estimate_tokens("hello world") >= 2


def test_schema_ref_and_combinators():
    schema = {
        "definitions": {"item": {"type": "string"}},
        "type": "object",
        "properties": {
            "x": {"$ref": "#/definitions/item"},
            "y": {"anyOf": [{"type": "integer"}, {"type": "string"}]},
        },
        "required": ["x"],
    }
    assert structured.validate({"x": "ok", "y": 3}, schema) == []
    assert structured.validate({"x": 3}, schema)


def test_schema_defs_and_pointer_escape():
    schema = {
        "$defs": {"code/name": {"type": "string", "pattern": "^[A-Z]+$"}},
        "type": "object",
        "properties": {"code": {"$ref": "#/$defs/code~1name"}},
        "required": ["code"],
    }
    assert structured.validate({"code": "ABC"}, schema) == []
    assert structured.validate({"code": "abc"}, schema)
