"""Structured output: JSON schema validation and model-driven repair.

The browser provider has no native JSON mode, so structured output is achieved
in three layers:

1. an explicit instruction containing the schema,
2. tolerant extraction of the first JSON value from the reply,
3. validation, followed by a bounded repair loop that shows the model the
   validation errors and asks for a corrected document.

The validator implements the JSON Schema subset that matters in practice. It is
not a full implementation, and it says so rather than silently accepting bad
documents.
"""
from __future__ import annotations

import json
import re
from typing import Any

from .utils import extract_json

_TYPE_MAP = {
    "object": dict,
    "array": list,
    "string": str,
    "number": (int, float),
    "integer": int,
    "boolean": bool,
    "null": type(None),
}


class SchemaError(ValueError):
    def __init__(self, errors: list[str]):
        super().__init__("; ".join(errors[:8]))
        self.errors = errors


def _json_type_name(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int):
        return "integer"
    if isinstance(value, float):
        return "number"
    if isinstance(value, str):
        return "string"
    if isinstance(value, list):
        return "array"
    if isinstance(value, dict):
        return "object"
    return type(value).__name__


def validate(instance: Any, schema: dict[str, Any], path: str = "$", root: dict[str, Any] | None = None) -> list[str]:
    try:
        import jsonschema

        validator = jsonschema.validators.validator_for(schema)
        validator.check_schema(schema)
        standard_errors = [
            f"${'.'.join(str(part) for part in error.absolute_path)}: {error.message}"
            for error in sorted(validator(schema).iter_errors(instance), key=lambda item: list(item.absolute_path))
        ]
        if standard_errors:
            return standard_errors
        return []
    except ImportError:
        pass
    root = root or schema
    errors: list[str] = []

    if not isinstance(schema, dict) or not schema:
        return errors

    if "$ref" in schema:
        ref = schema["$ref"]
        if ref == "#":
            return validate(instance, root or schema, path, root)
        if ref.startswith("#/"):
            target: Any = root
            for encoded in ref[2:].split("/"):
                part = encoded.replace("~1", "/").replace("~0", "~")
                target = target.get(part, {}) if isinstance(target, dict) else {}
            return validate(instance, target, path, root)
        if ref.startswith("#/$defs/"):
            name = ref.rsplit("/", 1)[-1].replace("~1", "/").replace("~0", "~")
            target = (root or {}).get("$defs", {}).get(name, {})
            return validate(instance, target, path, root)
        return []

    if "const" in schema and instance != schema["const"]:
        errors.append(f"{path}: expected constant {schema['const']!r}")

    if "enum" in schema and instance not in schema["enum"]:
        errors.append(f"{path}: expected one of {schema['enum']!r}")

    expected = schema.get("type")
    if expected:
        types = expected if isinstance(expected, list) else [expected]
        ok = False
        for t in types:
            py = _TYPE_MAP.get(t)
            if t == "number" and isinstance(instance, int) and not isinstance(instance, bool):
                ok = True
            elif py is not None and isinstance(instance, py) and not (t != "boolean" and isinstance(instance, bool) and t != "boolean"):
                if t == "integer" and isinstance(instance, bool):
                    continue
                ok = True
        if not ok:
            errors.append(f"{path}: expected {expected}, got {_json_type_name(instance)}")
            return errors

    if isinstance(instance, dict):
        for key in schema.get("required", []) or []:
            if key not in instance:
                errors.append(f"{path}: missing required property {key!r}")
        props = schema.get("properties", {}) or {}
        for key, subschema in props.items():
            if key in instance:
                errors.extend(validate(instance[key], subschema, f"{path}.{key}", root))
        additional = schema.get("additionalProperties", True)
        if additional is False:
            for key in instance:
                if key not in props:
                    errors.append(f"{path}: unexpected property {key!r}")
        elif isinstance(additional, dict):
            for key, value in instance.items():
                if key not in props:
                    errors.extend(validate(value, additional, f"{path}.{key}", root))

    if isinstance(instance, list):
        items = schema.get("items")
        if isinstance(items, dict):
            for i, value in enumerate(instance):
                errors.extend(validate(value, items, f"{path}[{i}]", root))
        if "minItems" in schema and len(instance) < schema["minItems"]:
            errors.append(f"{path}: expected at least {schema['minItems']} items")
        if "maxItems" in schema and len(instance) > schema["maxItems"]:
            errors.append(f"{path}: expected at most {schema['maxItems']} items")
        if schema.get("uniqueItems"):
            seen = set()
            for value in instance:
                marker = json.dumps(value, sort_keys=True, default=str)
                if marker in seen:
                    errors.append(f"{path}: items must be unique")
                    break
                seen.add(marker)

    if isinstance(instance, str):
        if "minLength" in schema and len(instance) < schema["minLength"]:
            errors.append(f"{path}: shorter than {schema['minLength']} characters")
        if "maxLength" in schema and len(instance) > schema["maxLength"]:
            errors.append(f"{path}: longer than {schema['maxLength']} characters")
        if "pattern" in schema:
            try:
                if re.search(schema["pattern"], instance) is None:
                    errors.append(f"{path}: does not match pattern {schema['pattern']!r}")
            except re.error:
                pass

    if isinstance(instance, (int, float)) and not isinstance(instance, bool):
        if "minimum" in schema and instance < schema["minimum"]:
            errors.append(f"{path}: below minimum {schema['minimum']}")
        if "maximum" in schema and instance > schema["maximum"]:
            errors.append(f"{path}: above maximum {schema['maximum']}")
        if "exclusiveMinimum" in schema and instance <= schema["exclusiveMinimum"]:
            errors.append(f"{path}: must be > {schema['exclusiveMinimum']}")
        if "exclusiveMaximum" in schema and instance >= schema["exclusiveMaximum"]:
            errors.append(f"{path}: must be < {schema['exclusiveMaximum']}")
        if "multipleOf" in schema:
            try:
                if abs(instance / schema["multipleOf"] - round(instance / schema["multipleOf"])) > 1e-9:
                    errors.append(f"{path}: not a multiple of {schema['multipleOf']}")
            except ZeroDivisionError:
                pass

    if "anyOf" in schema:
        if not any(not validate(instance, s, path, root) for s in schema["anyOf"]):
            errors.append(f"{path}: does not match any allowed schema")
    if "oneOf" in schema:
        matches = sum(1 for s in schema["oneOf"] if not validate(instance, s, path, root))
        if matches != 1:
            errors.append(f"{path}: matches {matches} schemas, expected exactly 1")
    if "allOf" in schema:
        for s in schema["allOf"]:
            errors.extend(validate(instance, s, path, root))
    if "not" in schema:
        if not validate(instance, schema["not"], path, root):
            errors.append(f"{path}: matches a forbidden schema")

    return errors


def parse_and_validate(text: str, schema: dict[str, Any] | None) -> Any:
    """Extract JSON from text and validate it. Raises ``SchemaError``."""
    try:
        value = extract_json(text)
    except ValueError as exc:
        raise SchemaError([f"$: response is not valid JSON ({exc})"]) from exc
    if schema:
        errors = validate(value, schema)
        if errors:
            raise SchemaError(errors)
    return value


def schema_instruction(schema: dict[str, Any] | None, name: str | None = None, strict: bool = True) -> str:
    label = name or "response"
    body = json.dumps(schema or {"type": "object"}, indent=2, ensure_ascii=False)
    return (
        "You must respond with a single valid JSON document and nothing else.\n"
        f"The document must conform to this JSON Schema (named {label!r}):\n"
        f"```json\n{body}\n```\n"
        "Do not wrap the JSON in prose or markdown fences. Use double quotes for all "
        "strings. Do not emit trailing commas, comments, NaN or Infinity. "
        + ("All required properties must be present." if strict else "")
    )


def repair_instruction(errors: list[str], previous: str) -> str:
    bullets = "\n".join(f"- {e}" for e in errors[:12])
    return (
        "The previous response was rejected by JSON Schema validation.\n"
        f"Validation errors:\n{bullets}\n\n"
        "Here is the previous response:\n"
        "<<<PREVIOUS\n" + previous[:6000] + "\nPREVIOUS>>>\n\n"
        "Return a corrected JSON document only. Keep every valid part unchanged."
    )
