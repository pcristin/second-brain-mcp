"""Capture review append size depends on new data, never accumulated history."""
from triage_test_support import GitVaultTestCase
from second_brain_mcp.tool_executor import ToolExecutor
from second_brain_mcp.vault import Vault


class CaptureLargeHistoryTests(GitVaultTestCase):
    def test_explicit_review_appends_to_large_history_and_restart_retry_is_exact(self):
        inbox = '# Review Inbox\n' + 'Historical benign review notes.\n' * 40000
        log = '# Log\n' + 'Historical audit note.\n' * 20000
        self.write('reviews/inbox.md', inbox)
        self.write('wiki/log.md', log)
        self.git('add', '.')
        self.git('commit', '-qm', 'large retained history')
        self.write('unrelated.txt', 'Operator staging remains untouched.')
        self.git('add', 'unrelated.txt')
        args = dict(content='Please assess this attributed report.', purpose='request_review',
                    speaker='Codex', speaker_role='assistant')
        result = ToolExecutor(self.vault).execute('capture_memory', args)
        self.assertFalse(result.is_error, result.structured_content)
        first = result.structured_content
        self.assertTrue((self.root/'reviews/inbox.md').read_text().startswith(inbox))
        self.assertTrue((self.root/'wiki/log.md').read_text().startswith(log))
        second = Vault(self.root, write_enabled=True).capture_memory(**args)
        self.assertEqual(first['requested_action']['review_id'], second['requested_action']['review_id'])
        self.assertTrue(second['requested_action']['replayed'])
        self.assertEqual(self.git('diff', '--cached', '--name-only'), 'unrelated.txt')
        self.assertEqual((self.root/'reviews/inbox.md').read_text().count('- Review ID:'), 1)

    def test_append_kind_cannot_rewrite_history_or_write_another_page(self):
        from second_brain_mcp.memory_operations import FileChange, apply_operation
        import hashlib
        for path, before, after in [('reviews/inbox.md', b'# Review Inbox\nold\n', b'# Review Inbox\nchanged\n'),
                                    ('wiki/other.md', b'old\n', b'old\nappend\n')]:
            with self.subTest(path=path):
                self.write(path, before)
                self.git('add', path)
                self.git('commit', '-qm', 'history')
                with self.assertRaisesRegex(ValueError, 'capture review.*append'):
                    apply_operation(self.root, operation_id=hashlib.sha256(path.encode()).hexdigest(),
                        kind='capture_review', changes=[FileChange(path, hashlib.sha256(before).hexdigest(), after)],metadata={})
                self.assertEqual((self.root/path).read_bytes(), before)

    def test_append_kind_still_limits_new_bytes(self):
        from second_brain_mcp.memory_operations import FileChange, apply_operation
        from second_brain_mcp.memory_operation_validation import MAX_OPERATION_BYTES
        before = (self.root/'wiki/log.md').read_bytes()
        import hashlib
        with self.assertRaisesRegex(ValueError, '1 MiB'):
            apply_operation(self.root, operation_id='oversize-append',kind='capture_review',
                changes=[FileChange('wiki/log.md', hashlib.sha256(before).hexdigest(), before+b'x'*(MAX_OPERATION_BYTES+1))],metadata={})
        self.assertEqual((self.root/'wiki/log.md').read_bytes(), before)
