from __future__ import annotations

import unittest

from second_brain_mcp.schema_validation import (
    SchemaValidationError,
    validate_schema,
)


class SchemaValidationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.schema = {
            "type": "object",
            "properties": {
                "name": {
                    "type": "string",
                    "minLength": 2,
                    "maxLength": 8,
                },
                "count": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 3,
                },
                "mode": {
                    "type": "string",
                    "enum": ["fast", "balanced"],
                },
                "tags": {
                    "type": "array",
                    "items": {"type": "string"},
                    "minItems": 1,
                    "maxItems": 2,
                },
                "when": {"type": "string", "format": "date"},
                "source": {"type": "string", "format": "uri"},
            },
            "required": ["name", "count"],
            "additionalProperties": False,
        }

    def test_accepts_valid_nested_payload(self) -> None:
        validate_schema(
            {
                "name": "memory",
                "count": 2,
                "mode": "fast",
                "tags": ["mcp", "wiki"],
                "when": "2026-07-20",
                "source": "https://example.com/source",
            },
            self.schema,
        )

    def test_reports_missing_required_field_with_path(self) -> None:
        with self.assertRaisesRegex(
            SchemaValidationError,
            r"\$\.count: required property is missing",
        ):
            validate_schema({"name": "memory"}, self.schema)

    def test_rejects_unexpected_property_with_path(self) -> None:
        with self.assertRaisesRegex(
            SchemaValidationError,
            r"\$\.extra: additional property is not allowed",
        ):
            validate_schema(
                {"name": "memory", "count": 1, "extra": True},
                self.schema,
            )

    def test_rejects_boolean_as_integer(self) -> None:
        with self.assertRaisesRegex(
            SchemaValidationError,
            r"\$\.count: expected integer",
        ):
            validate_schema(
                {"name": "memory", "count": True},
                self.schema,
            )

    def test_rejects_enum_and_bounds(self) -> None:
        cases = [
            (
                {"name": "memory", "count": 1, "mode": "slow"},
                r"\$\.mode: value is not in enum",
            ),
            (
                {"name": "x", "count": 1},
                r"\$\.name: string is shorter than 2",
            ),
            (
                {"name": "memory", "count": 4},
                r"\$\.count: value is greater than 3",
            ),
            (
                {"name": "memory", "count": 1, "tags": []},
                r"\$\.tags: array has fewer than 1 items",
            ),
        ]
        for payload, pattern in cases:
            with self.subTest(payload=payload):
                with self.assertRaisesRegex(
                    SchemaValidationError,
                    pattern,
                ):
                    validate_schema(payload, self.schema)

    def test_rejects_invalid_date_and_uri_formats(self) -> None:
        cases = [
            (
                {"name": "memory", "count": 1, "when": "20-07-2026"},
                r"\$\.when: expected ISO date",
            ),
            (
                {"name": "memory", "count": 1, "source": "not a uri"},
                r"\$\.source: expected absolute URI",
            ),
        ]
        for payload, pattern in cases:
            with self.subTest(payload=payload):
                with self.assertRaisesRegex(
                    SchemaValidationError,
                    pattern,
                ):
                    validate_schema(payload, self.schema)

    def test_any_of_accepts_one_matching_branch(self) -> None:
        schema = {
            "anyOf": [
                {"type": "string"},
                {"type": "null"},
            ]
        }

        validate_schema(None, schema)
        validate_schema("memory", schema)
        with self.assertRaisesRegex(
            SchemaValidationError,
            r"\$: value does not match anyOf",
        ):
            validate_schema(1, schema)


if __name__ == "__main__":
    unittest.main()
