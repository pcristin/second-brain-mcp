"""Standalone review writes and queue snapshots use real Git and lock owners."""
from dataclasses import replace
from capture_review_service_support import CaptureReviewServicesCase


class ReviewServicesTests(CaptureReviewServicesCase):
    def test_guarded_resolution_preserves_private_source_and_rejects_stale_content(self):
        import hashlib
        from second_brain_mcp.tool_executor import ToolExecutor
        from second_brain_mcp.vault import Vault
        tool = ToolExecutor(Vault(self.root, write_enabled=True))
        r = self.review.append_review("PrivateTopic", "Original context.", privacy="sensitive")
        self.assertNotIn("PrivateTopic", (self.root / "wiki/log.md").read_text())
        request = dict(review_id=r["review_id"], title="PrivateTopic", resolution="PrivateReason")
        def digest():
            item = tool.execute("list_reviews", {"review_id": r["review_id"]}).structured_content["items"][0]
            return item["review_sha256"]
        inbox = self.root / "reviews/inbox.md"
        before = digest()
        block = inbox.read_text().split("## ", 1)[1]
        self.assertEqual(before, hashlib.sha256(("## " + block).encode()).hexdigest())
        inbox.write_text(inbox.read_text().replace("Original context.", "Changed context."))
        snapshot = self.contents()
        request["expected_review_sha256"] = before
        stale = tool.execute("resolve_review", request)
        self.assertTrue(stale.is_error)
        self.assertIn("stale_review", stale.content[0]["text"])
        self.assertEqual(self.contents(), snapshot)
        request["expected_review_sha256"] = digest()
        result = tool.execute("resolve_review", request)
        self.assertFalse(result.is_error, result.content)
        self.assertIn("Changed context.", inbox.read_text())
        self.assertIn("PrivateReason", inbox.read_text())
        self.assertIn("- Status: resolved", inbox.read_text())
        for path in ("wiki/log.md", "reviews/resolved.md"):
            appended = (self.root / path).read_bytes()[len(snapshot.get(path,b"")):].decode()
            self.assertNotIn("PrivateTopic", appended)
            self.assertNotIn("PrivateReason", appended)
        self.assertIn(r["review_id"], (self.root / "reviews/resolved.md").read_text())

    def test_resolution_cannot_create_another_review_heading(self):
        r = self.review.append_review("Audit", "Historical capture")
        self.review.resolve_review("Audit", "Evidence retained.\n## Copied heading\n- Status: unresolved", review_id=r["review_id"])
        rows = self.reader.list_reviews(status="all")["items"]
        self.assertEqual([(row["review_id"], row["status"]) for row in rows], [(r["review_id"], "resolved")])

    def test_source_promotion_requires_derivative_and_preserves_identity(self):
        source = self.ingest.ingest_source('Imported', 'External source evidence.', source_uri='https://example.invalid/source')
        args = dict(title='Imported', page_type='source', review_id=source['review']['review_id'])
        before = self.contents()
        with self.assertRaisesRegex(ValueError, 'content is required'):
            self.review.promote_review_to_memory(**args)
        self.assertEqual(self.contents(), before)
        result = self.review.promote_review_to_memory(**args, content='Owner-approved derivative.')
        page = (self.root / result['memory_path']).read_text()
        self.assertIn('trust_zone: reviewed', page)
        self.assertIn('Owner-approved derivative.', page)
        from second_brain_mcp.frontmatter import parse_frontmatter
        self.assertEqual(parse_frontmatter(page)['source_uri'], 'https://example.invalid/source')
        self.assertEqual((self.root / source['raw_path']).read_bytes(), before[source['raw_path']])
        self.assertEqual(self.reader.list_reviews()['items'], [])
        self.assertEqual(self.reader.list_reviews(status='resolved')['items'][0]['review_id'], args['review_id'])
        self.assertEqual(result['memory_commit'], result['review_commit'])

    def test_resolution_failure_restores_inbox_and_log_and_can_retry(self):
        review = self.review.append_review('Pending', 'Evidence to review.')
        before = self.contents()
        failing = type(self.review)(replace(self.review.context, commit=lambda paths, msg: {'committed': False}))
        with self.assertRaisesRegex(RuntimeError, 'resolution commit failed'):
            failing.resolve_review('Pending', 'Resolved.', review_id=review['review_id'])
        self.assertEqual(self.contents(), before)
        self.review.resolve_review('Pending', 'Resolved.', review_id=review['review_id'])
        self.assertEqual(self.reader.list_reviews()['items'], [])

    def test_promotion_failure_restores_memory_indexes_and_review(self):
        review = self.review.append_review('Pending', 'Durable review evidence.')
        before = self.contents()
        failing = type(self.review)(replace(self.review.context, commit=lambda paths, msg: {'committed': False}))
        with self.assertRaisesRegex(RuntimeError, 'promotion commit failed'):
            failing.promote_review_to_memory('Pending', review_id=review['review_id'])
        self.assertEqual(self.contents(), before)
        self.assertEqual(self.reader.list_reviews()['items'][0]['review_id'], review['review_id'])

    def test_queue_rejects_ambiguous_identity_and_stale_cursor(self):
        first = self.review.append_review('Same', 'First evidence.')
        self.review.append_review('Same', 'Second evidence.')
        page = self.reader.list_reviews(limit=1)
        self.assertTrue(page['next_cursor'])
        self.assertEqual(page['inbox'], '')
        with self.assertRaisesRegex(ValueError, 'ambiguous'):
            self.review.resolve_review('Same', 'Done.')
        generation = self.locks.read_generation()
        self.reader.list_reviews(include_raw=True)
        self.assertEqual(self.locks.read_generation(), generation)
        self.review.resolve_review('Same', 'Done.', review_id=first['review_id'])
        stale = self.reader.list_reviews(limit=1, cursor=page['next_cursor'])
        self.assertEqual(stale['status'], 'stale_cursor')
        self.assertEqual(stale['items'], [])
        self.assertEqual(stale['next_cursor'], '')

    def test_lint_reports_source_reference_and_broken_link_without_writing(self):
        self.write('wiki/sources/missing.md', '---\ntitle: Missing\ntype: source\n---\n[[Absent]]\n')
        before = self.contents()
        issues = self.lint.lint_vault()
        codes = {item['code'] for item in issues if item['path'] == 'wiki/sources/missing.md'}
        self.assertTrue({'source_missing_reference', 'broken_wikilink', 'orphan_page'} <= codes)
        self.assertEqual(self.contents(), before)
