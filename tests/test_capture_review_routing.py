"""Review obligations depend on explicit purpose or policy, never draft confidence."""
import json
from triage_test_support import GitVaultTestCase
from second_brain_mcp.source_connections import parse_raw_source
from second_brain_mcp.triage_store import TriageStore
from second_brain_mcp.vault import Vault


class CaptureReviewRoutingTests(GitVaultTestCase):
    def test_completed_report_with_open_deployment_is_recorded_without_review(self):
        r=self.vault.capture_memory(content='Review complete; deployment remains unapproved.',purpose='record')
        self.assertEqual(r['action'],'recorded');self.assertFalse(r['review_required'])
        self.assertFalse((self.root/'reviews/inbox.md').exists())

    def test_explicit_review_preserves_unresolved_choice_and_obligation(self):
        r=self.vault.capture_memory(content='Choose between CSV and JSON; neither selected.',purpose='request_review')
        self.assertEqual(r['action'],'review');self.assertTrue(r['review_required'])
        self.assertEqual(r['requested_action']['status'],'pending')
        self.assertEqual(r['verification']['status'],'unchecked')
        self.assertIn(r['path'],(self.root/'reviews/inbox.md').read_text())

    def test_restricted_trust_and_protected_types_retain_policy_review(self):
        for context in ({'trust_zone':'external'},{'trust_zone':'untrusted'},{'trust_zone':'protected'},{'page_type':'person'},{'page_type':'goal'},{'speaker_role':'guest','trust_zone':'external'}):
            with self.subTest(context=context):
                r=self.vault.capture_memory(content='A bounded source report.',purpose='record',**context)
                self.assertEqual(r['action'],'review');self.assertFalse(r['retrieval']['eligible'])
                self.assertTrue(r['review_required'])
                self.assertFalse(r['verification']['eligible_for_verification'])

    def test_guest_role_preserves_attribution_without_implicit_review_or_verification(self):
        result = self.vault.capture_memory(
            content='A guest reports an uncertain observation.',
            purpose='record', speaker='Visitor', speaker_role='guest',
        )
        self.assertEqual(result['action'], 'recorded')
        self.assertEqual(result['outcome'], 'recorded_unverified')
        self.assertFalse(result['review_required'])
        self.assertEqual(result['verification']['status'], 'unchecked')
        self.assertFalse(result['verification']['eligible_for_verification'])
        self.assertFalse(result['verification']['facts_externally_verified'])
        raw = (self.root / result['path']).read_bytes()
        document = parse_raw_source(result['path'], result['path'], raw)
        context = json.loads(document.content)['caller_context']
        self.assertEqual(context['speaker_role'], 'guest')
        self.assertEqual(context['speaker'], 'Visitor')
        self.assertFalse((self.root / 'reviews/inbox.md').exists())
        self.assertEqual(TriageStore(self.root).jobs(), [])

    def test_capture_never_calls_drafter_or_semantic_assessor(self):
        class Forbidden:
            def draft_memory(self,*args,**kwargs):raise AssertionError('draft forbidden')
            def evaluate(self,*args,**kwargs):raise AssertionError('assessment forbidden')
        vault=Vault(self.root,write_enabled=True,openai_enabled=True,openai_client=Forbidden(),typesafe_client=Forbidden())
        for purpose in ('record','request_review'):
            r=vault.capture_memory(content='An unresolved source claim.',purpose=purpose)
            self.assertEqual(r['verification']['status'],'unchecked')

    def test_sensitive_text_redacted_before_original_retention(self):
        r=self.vault.capture_memory(content='api_key=abc123',purpose='record')
        self.assertEqual(r['action'],'review')
        self.assertNotIn('abc123',(self.root/'reviews/inbox.md').read_text())
        self.assertFalse(list((self.root/'raw').rglob('capture-*.md')))
