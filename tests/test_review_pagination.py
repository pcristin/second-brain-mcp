from __future__ import annotations

import base64
import json
import unittest

from second_brain_mcp.review_pagination import paginate_reviews


def _rewrite_cursor(cursor: str, **updates: object) -> str:
    decoded = base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4))
    payload = json.loads(decoded)
    payload.update(updates)
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
    return base64.urlsafe_b64encode(encoded).decode().rstrip("=")


class ReviewPaginationTests(unittest.TestCase):
    def test_all_pages_are_complete(self):
        items = [
            {"review_id": f"{n:016x}", "created_at": "2026-07-01"}
            for n in range(205)
        ]
        cursor, seen = "", []
        while True:
            page = paginate_reviews(
                items,
                limit=100,
                cursor=cursor,
                fingerprint="a" * 64,
                filters={},
            )
            seen.extend(x["review_id"] for x in page["items"])
            cursor = page["next_cursor"]
            if not cursor:
                break
        self.assertEqual(len(seen), 205)
        self.assertEqual(len(set(seen)), 205)

    def test_equal_timestamps_sort_by_review_id(self):
        items = [
            {"review_id": "b" * 16, "created_at": "same"},
            {"review_id": "a" * 16, "created_at": "same"},
        ]

        page = paginate_reviews(
            items,
            limit=100,
            cursor="",
            fingerprint="a" * 64,
            filters={},
        )

        self.assertEqual([item["review_id"] for item in page["items"]], ["a" * 16, "b" * 16])

    def test_filter_change_rejects_cursor(self):
        first = paginate_reviews(
            [
                {"review_id": "a" * 16, "created_at": "one"},
                {"review_id": "b" * 16, "created_at": "two"},
            ],
            limit=1,
            cursor="",
            fingerprint="a" * 64,
            filters={"status": "all"},
        )

        with self.assertRaisesRegex(ValueError, "filter"):
            paginate_reviews(
                [
                    {"review_id": "a" * 16, "created_at": "one"},
                    {"review_id": "b" * 16, "created_at": "two"},
                ],
                limit=1,
                cursor=first["next_cursor"],
                fingerprint="a" * 64,
                filters={"status": "unresolved"},
            )

    def test_changed_fingerprint_returns_stale_empty_page(self):
        items = [
            {"review_id": f"{n:016x}", "created_at": str(n)}
            for n in range(3)
        ]
        first = paginate_reviews(items, limit=1, cursor="", fingerprint="a" * 64, filters={})

        stale = paginate_reviews(
            items,
            limit=1,
            cursor=first["next_cursor"],
            fingerprint="b" * 64,
            filters={},
        )

        self.assertEqual(stale["items"], [])
        self.assertEqual(stale["status"], "stale_cursor")
        self.assertEqual(stale["total"], 3)
        self.assertEqual(stale["next_cursor"], "")

    def test_cursor_offset_beyond_total_is_rejected(self):
        first = paginate_reviews(
            [{"review_id": f"{n:016x}", "created_at": str(n)} for n in range(2)],
            limit=1,
            cursor="",
            fingerprint="a" * 64,
            filters={},
        )
        out_of_bounds = _rewrite_cursor(first["next_cursor"], offset=3)

        with self.assertRaisesRegex(ValueError, "offset"):
            paginate_reviews(
                [{"review_id": f"{n:016x}", "created_at": str(n)} for n in range(2)],
                limit=1,
                cursor=out_of_bounds,
                fingerprint="a" * 64,
                filters={},
            )

    def test_unknown_cursor_version_is_rejected(self):
        first = paginate_reviews(
            [{"review_id": f"{n:016x}", "created_at": str(n)} for n in range(2)],
            limit=1,
            cursor="",
            fingerprint="a" * 64,
            filters={},
        )
        unknown_version = _rewrite_cursor(first["next_cursor"], version=2)

        with self.assertRaisesRegex(ValueError, "version"):
            paginate_reviews(
                [{"review_id": f"{n:016x}", "created_at": str(n)} for n in range(2)],
                limit=1,
                cursor=unknown_version,
                fingerprint="a" * 64,
                filters={},
            )

    def test_malformed_and_oversized_cursors_are_rejected(self):
        for cursor in ("!", "a" * 2049):
            with self.subTest(cursor_length=len(cursor)):
                with self.assertRaisesRegex(ValueError, "cursor"):
                    paginate_reviews(
                        [],
                        limit=100,
                        cursor=cursor,
                        fingerprint="a" * 64,
                        filters={},
                    )

    def test_non_string_cursor_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "cursor"):
            paginate_reviews(
                [],
                limit=100,
                cursor=None,
                fingerprint="a" * 64,
                filters={},
            )

    def test_empty_queue_has_no_continuation(self):
        page = paginate_reviews([], limit=100, cursor="", fingerprint="a" * 64, filters={})

        self.assertEqual(page["items"], [])
        self.assertEqual(page["total"], 0)
        self.assertEqual(page["next_cursor"], "")
        self.assertEqual(page["status"], "ok")

    def test_exact_page_boundary_has_no_empty_followup(self):
        items = [
            {"review_id": f"{n:016x}", "created_at": str(n)}
            for n in range(100)
        ]

        page = paginate_reviews(items, limit=100, cursor="", fingerprint="a" * 64, filters={})

        self.assertEqual(len(page["items"]), 100)
        self.assertEqual(page["total"], 100)
        self.assertEqual(page["next_cursor"], "")


if __name__ == "__main__":
    unittest.main()
