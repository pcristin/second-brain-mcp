"""Original input must survive lossy drafting and partial capture failures."""
import json
from unittest.mock import patch
try:
    from .second_brain_test_support import VaultTestCase, FakeOpenAIClient, LowConfidenceOpenAIClient
except ImportError:
    from second_brain_test_support import VaultTestCase, FakeOpenAIClient, LowConfidenceOpenAIClient
from second_brain_mcp.vault import Vault
from second_brain_mcp.source_connections import parse_raw_source


class CaptureEvidenceTests(VaultTestCase):
    def make_vault(self, client=None, *, git=False):
        _, root = self.make_root()
        if git:
            import subprocess
            for args in (('init','-q'),('config','user.name','Test'),('config','user.email','test@example.invalid'),('add','wiki'),('commit','-qm','seed')):
                subprocess.run(['git','-C',str(root),*args],check=True,capture_output=True)
        return root, Vault(root, write_enabled=True, openai_enabled=True,
                           openai_client=client or FakeOpenAIClient())

    def retained(self, root, result):
        path = result['capture_evidence']['path']
        source = parse_raw_source(path, path, (root/path).read_bytes())
        self.assertIsNotNone(source)
        return path, json.loads(source.content)

    def test_original_conditions_and_context_survive_lossy_draft(self):
        root, vault = self.make_vault()
        content = 'Do not deploy Alpha. Staging only; Friday is a proposal, not a deadline.'
        result = vault.capture_memory(content=content, intent='retain exact qualifications',
                                      scope='alpha/staging', speaker='Dana', speaker_role='owner', purpose='record')
        path, record = self.retained(root, result)
        self.assertEqual(record['input']['content'], content)
        self.assertEqual(record['input']['intent'], 'retain exact qualifications')
        self.assertEqual(record['caller_context']['scope'], 'alpha/staging')
        self.assertEqual(record['caller_context']['valid_from'], '')
        self.assertEqual(path,result['path'])
        self.assertFalse(result['capture_evidence']['verified'])
        self.assertFalse((root/'reviews/inbox.md').exists())

    def test_original_recording_does_not_invoke_drafting(self):
        root, vault = self.make_vault()
        with patch.object(Vault, '_draft_memory_with_retry', side_effect=AssertionError('no drafting')) as draft:
            result = vault.capture_memory(content='Alpha approved for staging only.', purpose='record')
        self.retained(root,result)
        draft.assert_not_called()
        self.assertEqual(result['recording']['status'],'complete')

    def test_requested_review_retains_intent_without_provider(self):
        root, vault = self.make_vault(git=True)
        with patch.object(Vault, '_draft_memory_with_retry', side_effect=RuntimeError('offline')) as draft:
            result = vault.capture_memory(content='Alpha condition.', intent='This is only a proposal.',purpose='request_review')
        path, record = self.retained(root,result)
        self.assertEqual(result['action'],'review')
        self.assertEqual(record['input']['intent'],'This is only a proposal.')
        self.assertIn(path,(root/'reviews/inbox.md').read_text())
        draft.assert_not_called()

    def test_explicit_review_links_original(self):
        root,vault=self.make_vault(LowConfidenceOpenAIClient(),git=True)
        result=vault.capture_memory(content='Alpha original uncertain context.',purpose='request_review')
        path,_=self.retained(root,result)
        self.assertIn(path,(root/'reviews/inbox.md').read_text())
        self.assertEqual(result['requested_action']['status'],'pending')

    def test_identical_input_reuses_source_without_rewriting_it(self):
        root, vault = self.make_vault()
        first = vault.capture_memory(content='Alpha original.', purpose='record')
        path, _ = self.retained(root, first); before = (root/path).stat().st_mtime_ns
        second = vault.capture_memory(content='Alpha original.', purpose='record')
        self.assertEqual(second['capture_evidence']['path'], path)
        self.assertEqual((root/path).stat().st_mtime_ns, before)
        self.assertEqual(second['action'], 'recorded')
        changed = vault.capture_memory(content='Alpha original.', scope='staging', purpose='record')
        self.assertNotEqual(changed['capture_evidence']['path'], path)

    def test_changed_existing_evidence_fails_before_drafting(self):
        root, vault = self.make_vault()
        first = vault.capture_memory(content='Alpha immutable input.', purpose='record')
        path, _ = self.retained(root, first)
        (root/path).write_text('Changed original evidence.')
        with patch.object(Vault, '_draft_memory_with_retry') as drafting:
            with self.assertRaises(ValueError):vault.capture_memory(content='Alpha immutable input.', purpose='record')
        drafting.assert_not_called()

    def test_sensitive_text_is_not_copied_into_raw_evidence(self):
        root, vault = self.make_vault()
        result = vault.capture_memory(content='Service credential api_key=abc123 should be rotated.', purpose='record')
        self.assertEqual(result['action'], 'review')
        self.assertNotIn('capture_evidence', result)
        self.assertFalse(list((root/'raw').rglob('capture-*.md')))

    def test_context_secrets_fail_before_raw_write_or_provider(self):
        root, vault = self.make_vault()
        with patch.object(Vault, '_draft_memory_with_retry') as drafting:
            with self.assertRaises(ValueError):
                vault.capture_memory(content='Alpha context.', scope='api_key=abc123', purpose='record')
        drafting.assert_not_called()
        self.assertFalse(list((root/'raw').rglob('capture-*.md')))

    def test_later_persistence_failure_does_not_destroy_original(self):
        root,vault=self.make_vault()
        with patch('second_brain_mcp.attributed_capture_store.register_record',side_effect=RuntimeError('registry failed')):
            with self.assertRaises(RuntimeError):vault.capture_memory(content='Alpha original input.',purpose='record')
        files=list((root/'raw/sources').glob('capture-*.md'))
        self.assertEqual(len(files),1)
        self.assertIn('Alpha original input.',files[0].read_text())

    def test_mcp_result_exposes_source_without_claiming_verification(self):
        from second_brain_mcp.tool_executor import ToolExecutor
        root, vault = self.make_vault()
        result = ToolExecutor(vault).execute('capture_memory', {'content': 'Alpha original source.', 'purpose': 'record'})
        self.assertFalse(result.is_error)
        self.retained(root, result.structured_content)
        self.assertIs(result.structured_content['capture_evidence']['verified'], False)

    def test_escaped_context_secrets_fail_before_raw_write_or_provider(self):
        root, vault = self.make_vault()
        with patch.object(Vault, '_draft_memory_with_retry') as drafting:
            with self.assertRaises(ValueError):
                vault.capture_memory(content='Alpha context.', scope='{"api_key":"abc123"}', purpose='record')
        drafting.assert_not_called()
        self.assertFalse(list((root/'raw').rglob('capture-*.md')))

    def test_documentation_placeholders_remain_allowed_after_json_encoding(self):
        root, vault = self.make_vault()
        for text in ('Use api_key="example" in the documentation.',
                     'Use password="<redacted>" in the documentation.'):
            with self.subTest(text=text):
                result = vault.capture_memory(content=text, purpose='record')
                _, record = self.retained(root, result)
                self.assertEqual(record['input']['content'], text)

    def test_all_retained_metadata_is_checked_on_reuse_without_git(self):
        root, vault = self.make_vault()
        result = vault.capture_memory(content='Alpha original input.', purpose='record')
        path = root/result['capture_evidence']['path']; original = path.read_text()
        for before, after in [('trust_zone: external', 'trust_zone: canonical'),
                              ('scope: global', 'scope: altered'),
                              ('retention: standard', 'retention: permanent'),
                              ('source_type: capture-input', 'valid_from: 2020-01-01\nsource_type: capture-input'),
                              ('first_retained_at:', 'invalid_timestamp:')]:
            with self.subTest(before=before):
                path.write_text(original.replace(before, after))
                with self.assertRaisesRegex(ValueError, 'evidence changed'):
                    vault.capture_memory(content='Alpha original input.', purpose='record')
                path.write_text(original)

    def test_receipt_can_pin_read_page_and_separates_payload_hash(self):
        root, vault = self.make_vault()
        result = vault.capture_memory(content='Alpha exact input with conditions.', purpose='record')
        receipt = result['capture_evidence']
        page = vault.read_page_snapshot(receipt['path'], include_spans=True,
                                       expected_content_sha256=receipt['content_sha256'])
        self.assertEqual(page['content_sha256'], receipt['content_sha256'])
        source = parse_raw_source(receipt['path'], receipt['path'], (root/receipt['path']).read_bytes())
        self.assertEqual(source.content_sha256, receipt['payload_sha256'])
        self.assertNotEqual(receipt['payload_sha256'], receipt['content_sha256'])

    def test_distinct_originals_are_not_merged_by_identical_lossy_drafts(self):
        root, vault = self.make_vault()
        first = vault.capture_memory(content='Deploy Alpha only to staging.', purpose='record')
        second = vault.capture_memory(content='Deploy Alpha only to production.', purpose='record')
        self.assertNotEqual(first['path'], second['path'])
        self.assertNotEqual(first['capture_evidence']['path'], second['capture_evidence']['path'])
        for result in (first, second):
            self.assertEqual(result['capture_evidence']['path'],result['path'])

    def test_raw_capture_is_inspectable_but_does_not_gain_verification_trust(self):
        from second_brain_mcp.read_verification import validate_inputs
        from second_brain_mcp.trust_policy import trust_zone_for_path, can_influence_default_recall
        root, vault = self.make_vault()
        result = vault.capture_memory(content='Original qualifier quuxorbital.', purpose='record')
        path = result['capture_evidence']['path']
        self.assertIn(path, [entry['path'] for entry in vault.search_sources('quuxorbital')])
        self.assertNotIn(path, [entry['path'] for entry in vault.search_wiki('quuxorbital')])
        self.assertFalse(can_influence_default_recall(trust_zone_for_path(path, {'trust_zone': 'canonical'})))
        with self.assertRaisesRegex(ValueError, 'invalid_verification_sources'):
            validate_inputs('What did the source record?', [path], [], '')

    def test_decoded_source_and_context_screening_keeps_placeholder_distinction(self):
        import copy
        import hashlib
        from types import SimpleNamespace
        from second_brain_mcp.attributed_capture_recall import _payload
        from second_brain_mcp.capture_evidence import _page
        from second_brain_mcp.frontmatter import yaml_scalar
        root,vault=self.make_vault()
        result=vault.capture_memory(content='Documentation sample.',purpose='record')
        source=parse_raw_source(result['path'],result['path'],(root/result['path']).read_bytes())
        template=json.loads(source.content)
        for group,field,text,allowed in (
                ('input','content','Use api_key="example" in documentation.',True),
                ('input','intent','Use password="<redacted>" in documentation.',True),
                ('caller_context','scope','api_key="example"',True),
                ('input','content','api_key="abc123"',False),
                ('input','intent','password="actual-private-value"',False),
                ('caller_context','scope','{"api_key":"abc123"}',False)):
            with self.subTest(group=group,field=field,allowed=allowed):
                value=copy.deepcopy(template);value[group][field]=text
                body=json.dumps(value,ensure_ascii=False,sort_keys=True,indent=2)
                digest=hashlib.sha256(body.encode()).hexdigest()
                path='raw/sources/capture-'+digest+'.md'
                raw=_page(SimpleNamespace(**value['caller_context']),body,digest,source.metadata['first_retained_at'],yaml_scalar).encode()
                candidate=parse_raw_source(path,path,raw)
                if allowed:self.assertEqual(_payload(candidate,path)[group][field],text)
                else:
                    with self.assertRaises(ValueError):_payload(candidate,path)
