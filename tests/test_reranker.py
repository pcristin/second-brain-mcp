import json
import unittest
from unittest import mock

from second_brain_mcp.embeddings import OpenAIHttpClient
from second_brain_mcp.reranker import (
    RerankResult,
    rerank_schema,
    run_reranker,
    validate_rerank_rows,
)


class _Response:
    status = 200

    def __init__(self, payload):
        self.payload = payload

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def read(self):
        return json.dumps(self.payload).encode("utf-8")


class RerankerTests(unittest.TestCase):
    def setUp(self):
        self.candidates = [
            {"path": "wiki/a.md", "title": "A", "snippet": "alpha"},
            {"path": "wiki/b.md", "title": "B", "snippet": "beta"},
        ]

    def test_schema_requires_exact_candidate_ids_and_numeric_scores(self):
        schema = rerank_schema(2)

        self.assertFalse(schema["additionalProperties"])
        self.assertEqual(schema["required"], ["1","2"])
        self.assertEqual(set(schema["properties"]),{"1","2"})
        for score in schema["properties"].values():
            self.assertEqual(score,{"type":"number","minimum":0,"maximum":1})

    def test_openai_reranker_uses_strict_json_schema(self):
        payload = {
            "choices": [
                {
                    "message": {
                        "content": json.dumps(
                            {
                                "2": 0.1, "1": 0.9
                            }
                        )
                    }
                }
            ]
        }
        with mock.patch(
            "urllib.request.urlopen",
            return_value=_Response(payload),
        ) as urlopen:
            rows = OpenAIHttpClient("test-key").rerank_results(
                "alpha",
                self.candidates,
                "gpt-test",
                timeout_seconds=2.5,
            )

        request = urlopen.call_args.args[0]
        request_payload = json.loads(request.data.decode("utf-8"))
        response_format = request_payload["response_format"]
        self.assertEqual(response_format["type"], "json_schema")
        self.assertTrue(response_format["json_schema"]["strict"])
        self.assertNotIn("wiki/",json.dumps(request_payload))
        self.assertEqual(response_format["json_schema"]["schema"]["required"],["1","2"])
        self.assertEqual(rows,[{"path":"wiki/a.md","score":0.9},{"path":"wiki/b.md","score":0.1}])
        self.assertEqual(urlopen.call_args.kwargs["timeout"], 2.5)

    def test_openai_reranker_compacts_candidate_snippets(self):
        payload = {
            "choices": [
                {
                    "message": {
                        "content": json.dumps(
                            {
                                "1": 0.9, "2": 0.1
                            }
                        )
                    }
                }
            ]
        }
        candidates = [
            {**candidate, "snippet": "x" * 1000}
            for candidate in self.candidates
        ]

        with mock.patch(
            "urllib.request.urlopen",
            return_value=_Response(payload),
        ) as urlopen:
            OpenAIHttpClient("test-key").rerank_results(
                "alpha",
                candidates,
                "gpt-test",
            )

        request = urlopen.call_args.args[0]
        request_payload = json.loads(request.data.decode("utf-8"))
        user_payload = json.loads(request_payload["messages"][1]["content"])
        self.assertEqual(
            [len(item["snippet"]) for item in user_payload["candidates"]],
            [420, 420],
        )

    def test_numbered_rerank_rejects_unknown_and_duplicate_ids(self):
        client=OpenAIHttpClient("test")
        for raw in ('{"0":0.1}', '{"3":0.9}', '{"1":0.9,"1":0.1}', '{"1":true}', '{"1":-1}', '{"1":NaN}'):
            payload={"choices":[{"message":{"content":raw}}]}
            with self.subTest(raw=raw),mock.patch.object(client,"_post_json",return_value=payload):
                with self.assertRaises(ValueError):
                    client.rerank_results("example",self.candidates,"fixture")

    def test_partial_response_is_retried_only_for_missing_paths(self):
        calls = []

        def rerank(_query, candidates, _model, timeout_seconds=None):
            calls.append(([item["path"] for item in candidates], timeout_seconds))
            if len(calls) == 1:
                return [{"path": "wiki/a.md", "score": 0.8}]
            return [{"path": "wiki/b.md", "score": 0.7}]

        result = run_reranker(
            rerank,
            "alpha",
            self.candidates,
            ["gpt-test"],
            deadline_seconds=2.0,
        )

        self.assertIsInstance(result, RerankResult)
        self.assertEqual(result.status, "partial_recovered")
        self.assertEqual(result.failure_code, "")
        self.assertEqual(result.scores, {"wiki/a.md": 0.8, "wiki/b.md": 0.7})
        self.assertEqual(calls[1][0], ["wiki/b.md"])

    def test_unrecovered_partial_scores_remain_usable_and_neutral(self):
        def rerank(_query, _candidates, _model, timeout_seconds=None):
            return [{"path": "wiki/a.md", "score": 0.8}]

        result = run_reranker(
            rerank,
            "alpha",
            self.candidates,
            ["gpt-test"],
            deadline_seconds=2.0,
        )

        self.assertEqual(result.status, "partial")
        self.assertEqual(result.failure_code, "incomplete_scores")
        self.assertEqual(result.scores, {"wiki/a.md": 0.8})

    def test_invalid_rows_return_private_safe_failure_code(self):
        result = run_reranker(
            lambda *_args, **_kwargs: [{"path": "wiki/a.md", "score": "secret"}],
            "alpha",
            self.candidates,
            ["gpt-test"],
            deadline_seconds=2.0,
        )

        self.assertEqual(result.status, "degraded")
        self.assertEqual(result.failure_code, "invalid_schema")
        self.assertEqual(result.scores, {})
        self.assertNotIn("secret", repr(result))

    def test_validator_rejects_out_of_bounds_unknown_and_extra_rows(self):
        scores, missing, failure = validate_rerank_rows(
            [
                {"path": "wiki/a.md", "score": 2.0},
                {"path": "wiki/unknown.md", "score": 0.5},
                {"path": "wiki/b.md", "score": 0.5, "reason": "private"},
            ],
            {"wiki/a.md", "wiki/b.md"},
        )

        self.assertEqual(scores, {})
        self.assertEqual(missing, {"wiki/a.md", "wiki/b.md"})
        self.assertEqual(failure, "invalid_schema")

    def test_validator_rejects_duplicate_and_non_finite_scores(self):
        for rows in (
            [
                {"path": "wiki/a.md", "score": 0.8},
                {"path": "wiki/a.md", "score": 0.7},
                {"path": "wiki/b.md", "score": 0.6},
            ],
            [
                {"path": "wiki/a.md", "score": float("nan")},
                {"path": "wiki/b.md", "score": 0.6},
            ],
        ):
            with self.subTest(rows=rows):
                scores, missing, failure = validate_rerank_rows(
                    rows,
                    {"wiki/a.md", "wiki/b.md"},
                )
                self.assertEqual(scores, {})
                self.assertEqual(missing, {"wiki/a.md", "wiki/b.md"})
                self.assertEqual(failure, "invalid_schema")


if __name__ == "__main__":
    unittest.main()
