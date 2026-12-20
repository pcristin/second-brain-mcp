"""All Python capture callers use the same explicit-purpose contract as MCP."""
from unittest.mock import Mock, patch
from triage_test_support import GitVaultTestCase
from second_brain_mcp.vault import Vault
from second_brain_mcp.memory_capture import CaptureRequest
from second_brain_mcp.capture_service import capture_memory
from second_brain_mcp.capture_entry import CaptureEntryService


class UnifiedCaptureApiTests(GitVaultTestCase):
    def test_python_omitted_or_empty_purpose_rejects_before_provider_or_persistence(self):
        provider = Mock()
        vault = Vault(self.root, write_enabled=True, openai_enabled=True, openai_client=provider)
        for args in ({}, {'purpose': ''}, {'purpose': None}, {'purpose':'legacy'}, {'purpose':True}, {'purpose':[]}, {'purpose':{}}):
            with self.subTest(args=args):
                before = set(self.root.rglob('capture-*.md'))
                inbox = self.root/'reviews/inbox.md'
                prior_review = inbox.read_bytes() if inbox.exists() else None
                provider.reset_mock()
                result = vault.capture_memory(content='Remember this uncertain observation.', **args)
                self.assertEqual(result['outcome'], 'rejected_validation')
                self.assertEqual(result['field'], 'purpose')
                self.assertEqual(set(self.root.rglob('capture-*.md')), before)
                self.assertEqual(inbox.read_bytes() if inbox.exists() else None, prior_review)
                provider.draft_memory.assert_not_called()

    def test_coordinator_cannot_bypass_purpose_contract(self):
        ports = Mock()
        ports.preserve_source.return_value = {"path":"raw/sources/mock.md"}
        ports.draft.side_effect = RuntimeError("legacy attempt")
        ports.route_review.return_value = {}
        result = capture_memory(CaptureRequest(content='A direct service call.'), ports)
        self.assertEqual(result['outcome'], 'rejected_validation')
        self.assertEqual(result['field'], 'purpose')
        self.assertEqual(ports.mock_calls, [])

    def test_entry_service_rejects_invalid_purpose_before_capture_callbacks(self):
        for purpose in ('', None, [], {}, True, 'legacy'):
            with self.subTest(purpose=purpose):
                context = Mock()
                result = CaptureEntryService(context).capture_memory(
                    content='Direct entry call.', purpose=purpose)
                self.assertEqual(result['outcome'], 'rejected_validation')
                self.assertEqual(result['field'], 'purpose')
                context.require_write.assert_called_once_with()
                context.preserve_source.assert_not_called()
                context.route_review.assert_not_called()
                context.record_source.assert_not_called()

    def test_experimental_flag_cannot_restore_model_driven_capture(self):
        provider = Mock()
        vault = Vault(self.root, write_enabled=True, openai_enabled=True, openai_client=provider)
        with patch.dict('os.environ', {'SECOND_BRAIN_CAPTURE_REVIEW_EVALUATION':'1'}):
            result = vault.capture_memory(content='An uncertain original report.', purpose='record')
        self.assertEqual(result['outcome'], 'recorded_unverified')
        provider.draft_memory.assert_not_called()
        self.assertFalse(result['review_required'])

    def test_python_review_request_is_not_silently_reinterpreted_as_recording(self):
        result = self.vault.capture_memory(content='Please evaluate the uncertain result.', purpose='request_review')
        self.assertEqual(result['requested_action']['status'], 'pending')
        self.assertTrue(result['review_required'])
        self.assertIn(result['path'], (self.root/'reviews/inbox.md').read_text())
