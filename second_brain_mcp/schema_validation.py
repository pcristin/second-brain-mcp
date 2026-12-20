"""Dependency-free validation for the JSON Schema subset used by MCP tools."""

from __future__ import annotations

from datetime import date, datetime
import math
import re
from typing import Any
from urllib.parse import urlparse


class SchemaValidationError(ValueError):
    """Raised when a value does not conform to a tool schema."""


def _fail(path: str, message: str) -> None:
    raise SchemaValidationError(f"{path}: {message}")


def _matches_type(value: Any, expected: str) -> bool:
    if expected == "object":
        return isinstance(value, dict)
    if expected == "array":
        return isinstance(value, list)
    if expected == "string":
        return isinstance(value, str)
    if expected == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if expected == "number":
        return (
            isinstance(value, (int, float))
            and not isinstance(value, bool)
        )
    if expected == "boolean":
        return isinstance(value, bool)
    if expected == "null":
        return value is None
    raise ValueError(f"unsupported schema type: {expected}")


def validate_schema(
    value: Any,
    schema: dict[str, Any],
    *,
    path: str = "$",
) -> None:
    """Validate a value against the bounded schema subset used by the catalog."""

    branches = schema.get("anyOf")
    if branches is not None:
        for branch in branches:
            try:
                validate_schema(value, branch, path=path)
            except SchemaValidationError:
                continue
            return
        _fail(path, "value does not match anyOf")

    expected = schema.get("type")
    if expected is not None:
        if isinstance(expected, list):
            if not any(_matches_type(value, item) for item in expected):
                _fail(path, f"expected one of {', '.join(expected)}")
        elif not _matches_type(value, expected):
            _fail(path, f"expected {expected}")

    if "enum" in schema and value not in schema["enum"]:
        _fail(path, "value is not in enum")

    if isinstance(value, dict):
        properties = schema.get("properties", {})
        minimum = schema.get("minProperties")
        maximum = schema.get("maxProperties")
        if minimum is not None and len(value) < minimum:
            _fail(path, f"object has fewer than {minimum} properties")
        if maximum is not None and len(value) > maximum:
            _fail(path, f"object has more than {maximum} properties")
        property_names = schema.get("propertyNames")
        if property_names is not None:
            for key in value:
                validate_schema(
                    key,
                    property_names,
                    path=f"{path}.<property>",
                )
        for required in schema.get("required", []):
            if required not in value:
                _fail(f"{path}.{required}", "required property is missing")

        additional = schema.get("additionalProperties", True)
        for key, item in value.items():
            child_path = f"{path}.{key}"
            if key in properties:
                validate_schema(item, properties[key], path=child_path)
            elif additional is False:
                _fail(child_path, "additional property is not allowed")
            elif isinstance(additional, dict):
                validate_schema(item, additional, path=child_path)

    if isinstance(value, list):
        minimum = schema.get("minItems")
        maximum = schema.get("maxItems")
        if minimum is not None and len(value) < minimum:
            _fail(path, f"array has fewer than {minimum} items")
        if maximum is not None and len(value) > maximum:
            _fail(path, f"array has more than {maximum} items")
        item_schema = schema.get("items")
        if item_schema is not None:
            for index, item in enumerate(value):
                validate_schema(
                    item,
                    item_schema,
                    path=f"{path}[{index}]",
                )

    if isinstance(value, str):
        minimum = schema.get("minLength")
        maximum = schema.get("maxLength")
        if minimum is not None and len(value) < minimum:
            _fail(path, f"string is shorter than {minimum}")
        if maximum is not None and len(value) > maximum:
            _fail(path, f"string is longer than {maximum}")
        pattern = schema.get("pattern")
        if pattern is not None and re.search(pattern, value) is None:
            _fail(path, "string does not match pattern")
        format_name = schema.get("format")
        if format_name == "date":
            try:
                date.fromisoformat(value)
            except ValueError:
                _fail(path, "expected ISO date")
        elif format_name == "uri":
            parsed = urlparse(value)
            if not parsed.scheme:
                _fail(path, "expected absolute URI")
        elif format_name == "date-time":
            try:
                parsed = datetime.fromisoformat(
                    value.replace("Z", "+00:00")
                )
                if parsed.tzinfo is None:
                    raise ValueError
            except ValueError:
                _fail(path, "expected RFC3339 date-time")

    if (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
    ):
        if not math.isfinite(value):
            _fail(path, "number must be finite")
        minimum = schema.get("minimum")
        maximum = schema.get("maximum")
        if minimum is not None and value < minimum:
            _fail(path, f"value is less than {minimum}")
        if maximum is not None and value > maximum:
            _fail(path, f"value is greater than {maximum}")
