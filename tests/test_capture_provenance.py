"""Caller provenance survives recording without becoming authoritative claims."""
import json
from triage_test_support import GitVaultTestCase
from second_brain_mcp.source_connections import parse_raw_source


class CaptureProvenanceTests(GitVaultTestCase):
    def original(self,result):
        path=result['capture_evidence']['path']
        return json.loads(parse_raw_source(path,path,(self.root/path).read_bytes()).content)

    def test_owner_provenance_is_retained_and_attributed_not_claimed(self):
        result=self.vault.capture_memory(content='I prefer concise written updates.',purpose='record',
            speaker='Synthetic owner',speaker_role='owner',scope='communication',
            observed_at='2026-07-19T10:00:00+00:00',valid_from='2026-07-19',
            trust_zone='reviewed',retention='permanent',source_uris=['https://example.invalid/conversation/42'])
        original=self.original(result);context=original['caller_context']
        self.assertEqual(context['speaker'],'Synthetic owner')
        self.assertEqual(context['scope'],'communication');self.assertEqual(context['valid_from'],'2026-07-19')
        self.assertEqual(original['provenance']['uris'],['https://example.invalid/conversation/42'])
        recall=self.vault.recall_context('concise',scope='communication',include_semantic=False)
        item=recall['attributed_context'][0]
        self.assertEqual(item['provenance'],context);self.assertFalse(item['verified'])
        self.assertEqual(self.vault.query_memory_graph(path=result['path'])['claims'],[])

    def test_request_review_keeps_original_provenance_and_hash_bound_obligation(self):
        result=self.vault.capture_memory(content='Choice remains undecided.',purpose='request_review',
            speaker='Synthetic owner',scope='communication',observed_at='2026-07-19',
            source_uris=['https://example.invalid/conversation/review'])
        original=self.original(result)
        self.assertEqual(original['caller_context']['scope'],'communication')
        self.assertEqual(original['caller_context']['purpose'],'request_review')
        self.assertEqual(original['provenance']['uris'],['https://example.invalid/conversation/review'])
        item=next(i for i in self.vault.list_reviews()['items'] if i['review_id']==result['requested_action']['review_id'])
        self.assertIn(result['capture_evidence']['content_sha256'],item['context'])
        self.assertIn(result['path'],item['context'])
        self.assertEqual(item['status'],'unresolved')

    def test_tracking_obligation_cannot_be_promoted_as_reviewed_owner_claim(self):
        result=self.vault.capture_memory(content='I have not chosen a venue.',purpose='request_review',scope='events')
        item=next(i for i in self.vault.list_reviews()['items'] if i['review_id']==result['requested_action']['review_id'])
        before={p.relative_to(self.root).as_posix():p.read_bytes() for folder in ('wiki','reviews','raw') for p in (self.root/folder).rglob('*.md')}
        with self.assertRaises(ValueError):self.vault.promote_review_to_memory(title=item['title'],page_type='concept')
        after={p.relative_to(self.root).as_posix():p.read_bytes() for folder in ('wiki','reviews','raw') for p in (self.root/folder).rglob('*.md')}
        self.assertEqual(before,after)
        self.assertEqual(self.vault.list_reviews()['items'][0]['status'],'unresolved')
        self.assertEqual(self.original(result)['input']['content'],'I have not chosen a venue.')

    def test_same_text_with_distinct_provenance_creates_separate_original(self):
        first=self.vault.capture_memory(content='Prefer concise updates.',purpose='record')
        second=self.vault.capture_memory(content='Prefer concise updates.',purpose='record',speaker='Synthetic owner',
            observed_at='2026-07-19T11:00:00+00:00',source_uris=['https://example.invalid/conversation/second'])
        self.assertEqual(first['action'],'recorded');self.assertEqual(second['action'],'recorded')
        self.assertNotEqual(first['path'],second['path'])
        self.assertEqual(self.original(second)['caller_context']['speaker'],'Synthetic owner')
        self.assertEqual(self.original(second)['provenance']['uris'],['https://example.invalid/conversation/second'])

    def test_explicit_approved_promotion_preserves_bound_original_provenance(self):
        result=self.vault.capture_memory(content='Venue choice is pending.',purpose='request_review',
            speaker='Synthetic owner',speaker_role='owner',scope='events',observed_at='2026-07-19',
            valid_from='2026-07-19',retention='permanent',trust_zone='reviewed',
            source_uris=['https://example.invalid/owner-discussion'])
        item=next(i for i in self.vault.list_reviews()['items'] if i['review_id']==result['requested_action']['review_id'])
        original=(self.root/result['path']).read_bytes()
        approved='Owner explicitly selected the library hall after review.'
        promoted=self.vault.promote_review_to_memory(title=item['title'],content=approved,page_type='decision')
        page=(self.root/promoted['memory_path']).read_text()
        self.assertIn(approved,page)
        self.assertNotIn('Review obligation:',page)
        self.assertNotIn('Recording is complete;',page)
        self.assertIn('speaker: Synthetic owner',page)
        self.assertIn('scope: events',page)
        self.assertIn('observed_at: 2026-07-19',page)
        self.assertIn('valid_from: 2026-07-19',page)
        self.assertIn('retention: permanent',page)
        self.assertIn(result['path'],page)
        self.assertIn('https://example.invalid/owner-discussion',page)
        self.assertEqual((self.root/result['path']).read_bytes(),original)
        self.assertEqual(self.vault.list_reviews(status='resolved')['items'][0]['review_id'],result['requested_action']['review_id'])

    def test_capture_promotion_rejects_missing_or_changed_bound_original_before_writes(self):
        for mode in ('changed','missing'):
            with self.subTest(mode=mode):
                result=self.vault.capture_memory(content='A pending '+mode+' choice.',purpose='request_review')
                item=next(i for i in self.vault.list_reviews()['items'] if i['review_id']==result['requested_action']['review_id'])
                source=self.root/result['path']
                if mode=='changed':source.write_bytes(source.read_bytes()+b'tamper')
                else:source.unlink()
                before={p.relative_to(self.root).as_posix():p.read_bytes() for folder in ('wiki','reviews') for p in (self.root/folder).rglob('*.md')}
                with self.assertRaises(ValueError):
                    self.vault.promote_review_to_memory(title=item['title'],content='Owner approved this bounded conclusion.',page_type='decision')
                after={p.relative_to(self.root).as_posix():p.read_bytes() for folder in ('wiki','reviews') for p in (self.root/folder).rglob('*.md')}
                self.assertEqual(before,after)
