"""Exercise extracted storage against real files and Git, without a Vault."""
from pathlib import Path
import subprocess
import tempfile
import unittest


class StorageServicesTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def git(self, *args):
        return subprocess.check_output(['git', *args], cwd=self.root,
                                       stderr=subprocess.PIPE).decode().strip()

    def test_safe_paths_reject_escape_and_hidden_history_even_through_symlinks(self):
        from second_brain_mcp.memory_storage import PathAccess
        access = PathAccess(self.root)
        (self.root / 'wiki').mkdir()
        (self.root / 'wiki/page.md').write_text('# Page\n')
        (self.root / 'wiki/out').symlink_to(self.root.parent, target_is_directory=True)
        (self.root / 'wiki/secret').symlink_to(self.root / 'raw/private', target_is_directory=True)
        for path in ['', '/etc/passwd', '../outside', 'wiki/out/secret',
                     'wiki/secret/note', 'raw/memory-operations/op/before.bin', '.git/config']:
            with self.subTest(path=path), self.assertRaises(ValueError):
                access.safe_path(path, must_exist=False)
        self.assertEqual(access.safe_path('wiki/page.md'), self.root / 'wiki/page.md')
        self.assertEqual(access.safe_path('wiki/new.md', False), self.root / 'wiki/new.md')
        with self.assertRaises(ValueError):
            access.safe_path('wiki/missing.md')

    def test_metadata_and_index_links_use_explicit_hooks(self):
        from second_brain_mcp.memory_storage import (
            PathAccess, MetadataContext, PageMetadataService,
            MarkdownStorageContext, MarkdownStorageService,
        )
        page = self.root / 'wiki/decisions/2026-10-19-one.md'
        page.parent.mkdir(parents=True)
        page.write_text('# One\nBody\n')
        metadata = PageMetadataService(MetadataContext(PathAccess(self.root).safe_path,
                                        title=lambda lines, path: 'Hook title'))
        result = metadata.metadata('wiki/decisions/2026-10-19-one.md')
        self.assertEqual((result['title'], result['page_type'], result['created']),
                         ('Hook title', 'decision', '2026-10-19'))
        self.assertEqual(result['privacy'], 'personal')
        storage = MarkdownStorageService(MarkdownStorageContext(
            self.root, wikilink=lambda path, title: '[[custom|' + title + ']]'))
        self.assertEqual(storage.update_indexes('decision', 'One', 'wiki/decisions/one.md'),
                         ['wiki/index.md', 'wiki/decisions/index.md'])
        self.assertEqual(storage.update_indexes('decision', 'One', 'wiki/decisions/one.md'), [])
        self.assertEqual((self.root / 'wiki/index.md').read_text().count('[[custom|One]]'), 1)
        log = storage.append_log('memory', 'One', ['wiki/decisions/one.md'])
        self.assertIn('- Updated: `wiki/decisions/one.md`', (self.root / log).read_text())

    def test_review_lookup_requires_identity_for_ambiguous_titles(self):
        from second_brain_mcp.memory_storage import ReviewBlockStore
        inbox = self.root / 'reviews/inbox.md'
        inbox.parent.mkdir()
        inbox.write_text('# Inbox\n\n## Same\n- Review ID: aaaaaaaaaaaaaaaa\n'
                         '- Status: unresolved\n\n## Same\n'
                         '- Review ID: bbbbbbbbbbbbbbbb\n- Status: unresolved\n')
        store = ReviewBlockStore(self.root)
        with self.assertRaisesRegex(ValueError, 'ambiguous'):
            store.find('Same')
        result = store.find('Same', 'bbbbbbbbbbbbbbbb')
        self.assertIn('bbbbbbbbbbbbbbbb', result['text'])
        with self.assertRaisesRegex(ValueError, 'does not match'):
            store.find('Same', 'cccccccccccccccc')

    def test_commit_preserves_unrelated_staging_and_filters_ignored_paths(self):
        from second_brain_mcp.memory_commit import GitCommitService
        service = GitCommitService(self.root)
        self.assertFalse(service.commit(['wiki/new.md'], 'no repository')['committed'])
        self.git('init', '-q', '--initial-branch=main')
        self.git('config', 'user.name', 'Test')
        self.git('config', 'user.email', 'test@example.invalid')
        (self.root / '.gitignore').write_text('ignored/\n')
        self.git('add', '.gitignore'); self.git('commit', '-qm', 'seed')
        (self.root / 'unrelated').write_text('draft'); self.git('add', 'unrelated')
        (self.root / 'ignored').mkdir(); (self.root / 'ignored/private').write_text('fixture')
        (self.root / 'page.md').write_text('# Committed\n')
        result = service.commit(['page.md', 'page.md', 'ignored/private'], 'new page')
        self.assertTrue(result['committed'])
        self.assertEqual(self.git('diff-tree', '--no-commit-id', '--name-only', '-r', 'HEAD'), 'page.md')
        self.assertEqual(self.git('diff', '--cached', '--name-only'), 'unrelated')
        self.assertEqual(service.commit(['ignored/private'], 'ignored')['ignored'], ['ignored/private'])

    def test_commit_context_queues_only_persisted_content(self):
        from second_brain_mcp.memory_commit import CommitContext, GitCommitService, MemoryCommitService
        from second_brain_mcp.triage_config import TriageConfig
        from second_brain_mcp.triage_store import TriageStore
        self.git('init', '-q', '--initial-branch=main')
        self.git('config', 'user.name', 'Test'); self.git('config', 'user.email', 'test@example.invalid')
        self.git('commit', '--allow-empty', '-qm', 'seed')
        (self.root / 'wiki').mkdir()
        (self.root / 'wiki/one.md').write_text('---\ntitle: One\nprivacy: personal\n---\nUse SQLite.\n')
        context = CommitContext(self.root, TriageConfig(enabled=True), GitCommitService(self.root).commit)
        receipt = MemoryCommitService(context).commit(['wiki/one.md'], 'add one')
        self.assertTrue(receipt['committed'])
        self.assertEqual(receipt.classification['status'], 'queued')
        ready = TriageStore(self.root).jobs(['ready'])
        self.assertEqual([job['path'] for job in ready], ['wiki/one.md'])
        self.assertEqual(self.git('show', 'HEAD:wiki/one.md'), (self.root / 'wiki/one.md').read_text().strip())
