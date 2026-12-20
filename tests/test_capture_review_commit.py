"""Original durability and explicit review obligations share exact source identity."""
from unittest.mock import patch
from triage_test_support import GitVaultTestCase
from second_brain_mcp.vault import Vault


class CaptureReviewCommitTests(GitVaultTestCase):
    def test_requested_review_replay_creates_one_hash_bound_obligation(self):
        first=self.vault.capture_memory(content='Owner choice is still pending.',purpose='request_review')
        second=self.vault.capture_memory(content='Owner choice is still pending.',purpose='request_review')
        self.assertEqual(first['path'],second['path'])
        self.assertEqual(first['requested_action']['review_id'],second['requested_action']['review_id'])
        self.assertTrue(second['requested_action']['replayed'])
        items=self.vault.list_reviews()['items'];self.assertEqual(len(items),1)
        self.assertIn(first['capture_evidence']['content_sha256'],items[0]['context'])

    def test_registry_failure_keeps_original_without_fabricating_success(self):
        with patch('second_brain_mcp.attributed_capture_store.register_record',side_effect=OSError('ledger unavailable')):
            with self.assertRaises(OSError):self.vault.capture_memory(content='Original remains durable.',purpose='record')
        files=list((self.root/'raw/sources').glob('capture-*.md'))
        self.assertEqual(len(files),1)
        self.assertEqual(self.git('show','HEAD:'+files[0].relative_to(self.root).as_posix()),files[0].read_text().strip())
        retry=self.vault.capture_memory(content='Original remains durable.',purpose='record')
        self.assertEqual(retry['recording']['status'],'complete')

    def test_tampered_review_obligation_cannot_be_silently_reused(self):
        r=self.vault.capture_memory(content='Review this bounded report.',purpose='request_review')
        inbox=self.root/'reviews/inbox.md';inbox.write_text(inbox.read_text().replace(r['capture_evidence']['content_sha256'],'0'*64))
        with self.assertRaises(ValueError):self.vault.capture_memory(content='Review this bounded report.',purpose='request_review')

    def test_ignored_original_review_is_bound_without_forcing_git(self):
        self.write('.gitignore','raw/sources/**\n.second-brain-state/**\n')
        self.git('add','.gitignore');self.git('commit','-qm','ignore private originals')
        r=self.vault.capture_memory(content='Original requires owner review.',purpose='request_review')
        self.assertFalse(r['capture_evidence']['commit']['committed'])
        self.assertEqual(r['recording']['status'],'complete')
        self.assertTrue(r['requested_action']['commit']['committed'])
        self.assertEqual(self.git('ls-files',r['path']),'')

    def test_unrelated_staged_work_survives_original_and_review_commits(self):
        self.write('unrelated.txt','operator work');self.git('add','unrelated.txt')
        self.vault.capture_memory(content='Please review this original.',purpose='request_review')
        self.assertEqual(self.git('diff','--cached','--name-only'),'unrelated.txt')
        self.assertNotIn('unrelated.txt',self.git('ls-tree','-r','--name-only','HEAD'))
