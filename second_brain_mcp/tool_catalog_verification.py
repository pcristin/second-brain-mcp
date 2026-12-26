"""Read-only source verification contract, independent of canonical write access."""

from .judgment_contracts import LUNA_ANSWER_SCHEMA, VERIFICATION_OUTPUT_SCHEMA
from .taxonomy_filters import FILTER_PROPERTIES

LOCAL_REVIEW_SCHEMA = {
    "type": "object",
    "properties": {
        "tool": {"type": "string", "enum": ["recall_context"]},
        "arguments": {
            "type": "object",
            "properties": {
                **FILTER_PROPERTIES,
                "scope": {"type":"string"},
                "project": {"type":"string"},
                "query": {"type": "string"},
                "as_of": {"type": "string"},
                "page_types": {"type": "array", "items": {"type": "string"}},
                "mode": {"type": "string", "enum": ["fast"]},
                "compact": {"type": "boolean", "enum": [True]},
                "include_recent": {"type": "boolean", "enum": [False]},
                "limit": {"type": "integer", "enum": [5]},
            },
            "required": ["query", "mode", "compact", "include_recent", "limit"],
            "additionalProperties": False,
        },
    },
    "required": ["tool", "arguments"],
    "additionalProperties": False,
}

LOCAL_SELECTION_SCHEMA = {
    "type": "object",
    "properties": {
        "considered": {"type": "integer", "minimum": 4, "maximum": 8},
        "retained": {"type": "integer", "minimum": 1, "maximum": 7},
    },
    "required": ["considered", "retained"],
    "additionalProperties": False,
}

# Keep the source/claim schema unchanged on recall and existing Jev callers.
VERIFY_TOOL_SCHEMA = {
    "type": "object",
    "properties": {k: {} for k in VERIFICATION_OUTPUT_SCHEMA["properties"]},
    "required": VERIFICATION_OUTPUT_SCHEMA["required"],
    "additionalProperties": False,
    "anyOf": [VERIFICATION_OUTPUT_SCHEMA, LUNA_ANSWER_SCHEMA],
}


def verification_tool(annotations):
    paths = {
        "type": "array",
        "minItems": 1,
        "maxItems": 8,
        "uniqueItems": True,
        "items": {
            "type": "string",
            "minLength": 1,
            "maxLength": 512,
            "pattern": "^wiki/",
        },
    }
    claim = {
        "type": "object",
        "properties": {
            "text": {"type": "string", "minLength": 1, "maxLength": 1200},
            "citation_paths": paths,
        },
        "required": ["text", "citation_paths"],
        "additionalProperties": False,
    }
    return {
        "name": "verify_answer",
        "title": "Verify Answer Evidence",
        "description": "For a finished answer use complete_answer=true with exactly one claim containing the whole draft and its citations. The configured answer provider checks every part against all supplied records. Require verified status and a usable claim. Otherwise Jev checks source applicability and up to six individual claims with score diagnostics. Do not send secrets.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "minLength": 1, "maxLength": 1000},
                "evidence_paths": paths,
                "claims": {"type": "array", "maxItems": 6, "items": claim},
                "as_of": {"type": "string", "maxLength": 40},
                "complete_answer": {"type": "boolean", "default": False},
            },
            "required": ["query", "evidence_paths"],
            "additionalProperties": False,
        },
        "outputSchema": VERIFY_TOOL_SCHEMA,
        "annotations": annotations(read_only=True, open_world=True),
    }
