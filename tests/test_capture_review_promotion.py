"""Capture promotion cannot discard bindings or upgrade source authority."""
from triage_test_support import GitVaultTestCase


class CaptureReviewPromotionTests(GitVaultTestCase):
    def capture(self, **kwargs):
        args = dict(content='An unresolved venue report.', purpose='request_review')
        args.update(kwargs)
        result = self.vault.capture_memory(**args)
        item = next(i for i in self.vault.list_reviews()['items']
                    if i['review_id'] == result['requested_action']['review_id'])
        return args, result, item

    def snapshot(self):
        return {p.relative_to(self.root).as_posix(): p.read_bytes()
                for folder in ('wiki', 'reviews') for p in (self.root/folder).rglob('*.md')}

    def test_malformed_capture_marker_never_falls_back_to_generic_promotion(self):
        _, result, item = self.capture()
        inbox = self.root/'reviews/inbox.md'; original = inbox.read_text()
        for bad in (original.replace('Exact source SHA256:', 'Missing source hash:'),
                    original.replace('Capture payload SHA256:', 'Capture payload SHA256: invalid'),
                    original.replace('Original input and intent: ', 'Original input and intent: ../'),
                    original.replace('  Exact source SHA256:', '  Exact source SHA256: invalid\n  Exact source SHA256:'),
                    original.replace(item['title'], 'Other review title')):
            with self.subTest(bad=bad[:20]):
                inbox.write_text(bad)
                title = 'Other review title' if 'Other review title' in bad else item['title']
                before = self.snapshot()
                with self.assertRaises(ValueError):
                    self.vault.promote_review_to_memory(title=title, content='Approved bounded report.')
                self.assertEqual(self.snapshot(), before)
        inbox.write_text(original)

    def test_private_capture_cannot_be_promoted_to_public(self):
        _, _, item = self.capture(privacy='sensitive')
        before = self.snapshot()
        with self.assertRaises(ValueError):
            self.vault.promote_review_to_memory(title=item['title'], content='Approved report.', privacy='public')
        self.assertEqual(self.snapshot(), before)

    def test_non_owner_trust_and_unknown_time_survive_explicit_promotion(self):
        for zone in ('external', 'untrusted', ''):
            with self.subTest(zone=zone):
                _, _, item = self.capture(content='Report from source '+repr(zone), speaker='Vendor', speaker_role='tool', trust_zone=zone)
                result = self.vault.promote_review_to_memory(title=item['title'], content='Reviewed vendor report.')
                page = (self.root/result['memory_path']).read_text()
                self.assertIn('speaker: Vendor', page)
                self.assertIn('speaker_role: tool', page)
                self.assertIn('trust_zone: '+(zone or 'untrusted'), page)
                self.assertNotIn('observed_at:', page)

    def test_successful_promotion_does_not_break_capture_retry_identity(self):
        args, result, item = self.capture(trust_zone='reviewed')
        self.vault.promote_review_to_memory(title=item['title'], content='Explicitly approved report.')
        before = self.snapshot()
        retry = self.vault.capture_memory(**args)
        self.assertEqual(retry['requested_action']['review_id'], result['requested_action']['review_id'])
        self.assertEqual(retry['requested_action']['status'], 'resolved')
        self.assertEqual(self.snapshot(), before)

    def test_source_page_promotion_does_not_upgrade_external_capture_trust(self):
        _, _, item = self.capture(trust_zone='external', source_paths=['wiki/sources/vendor.md'])
        result = self.vault.promote_review_to_memory(title=item['title'], content='Approved attributed report.', page_type='source')
        page = (self.root/result['memory_path']).read_text()
        self.assertIn('trust_zone: external', page)
        self.assertIn('wiki/sources/vendor.md', page)

    def test_rebound_file_hash_does_not_allow_modified_source_projection(self):
        import hashlib
        _, result, item = self.capture()
        source = self.root/result['path']; source.write_bytes(source.read_bytes()+b'\n')
        inbox = self.root/'reviews/inbox.md'
        inbox.write_text(inbox.read_text().replace(result['capture_evidence']['content_sha256'], hashlib.sha256(source.read_bytes()).hexdigest()))
        before = self.snapshot()
        with self.assertRaises(ValueError):
            self.vault.promote_review_to_memory(title=item['title'], content='Approved report.')
        self.assertEqual(self.snapshot(), before)

    def test_symlink_original_is_rejected_even_with_matching_bytes(self):
        _, result, item = self.capture()
        source = self.root/result['path']; other = self.root/'original-copy.md'
        other.write_bytes(source.read_bytes()); source.unlink(); source.symlink_to(other)
        before = self.snapshot()
        with self.assertRaises(ValueError):
            self.vault.promote_review_to_memory(title=item['title'], content='Approved report.')
        self.assertEqual(self.snapshot(), before)

    def test_generic_review_obligation_is_not_a_capture_binding(self):
        self.vault.append_review(title='Maintenance planning', content='Review obligation: choose a maintenance window.')
        result = self.vault.promote_review_to_memory(title='Maintenance planning', content='The owner approved a Saturday maintenance window.')
        page = (self.root/result['memory_path']).read_text()
        self.assertIn('The owner approved a Saturday maintenance window.', page)
        item = next(i for i in self.vault.list_reviews(status='resolved')['items'] if i['title'] == 'Maintenance planning')
        self.assertEqual(item['status'], 'resolved')
