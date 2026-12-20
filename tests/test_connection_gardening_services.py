"""Standalone services enforce snapshots, policy and recoverable write boundaries."""
from contextlib import contextmanager
import hashlib
from pathlib import Path
import subprocess
import tempfile
import unittest

from second_brain_mcp import vault_connections, vault_gardener
from second_brain_mcp.file_rollback import reject_symlink_path
from second_brain_mcp.mutation_coordinator import MutationCoordinator
from second_brain_mcp.review_pagination import fingerprint_review_queue


class ConnectionGardeningServiceTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.locks = MutationCoordinator(self.root)

    def service_type(self, module, name):
        service = getattr(module, name, None)
        self.assertIsNotNone(service, f'{name} must run independently of Vault')
        return service

    def write(self, path, text):
        target = self.root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)
        return target

    def connection(self, **ports):
        return self.service_type(vault_connections, 'ConnectionService')(
            root=self.root, read_snapshot=ports.get('read_snapshot', self.locks.read_snapshot),
            safe_path=lambda path: reject_symlink_path(self.root, path),
            is_active_canonical_page=ports.get('policy', lambda page: page['status'] == 'active'))

    def seed_connection(self):
        content = 'Atlas migration climate data.'
        digest = hashlib.sha256(content.encode()).hexdigest()
        self.write('raw/sources/atlas.md', '---\ntitle: Atlas source\ntype: raw-source\n'
                   'privacy: personal\nsource_type: note\nsource_uri: https://example.invalid/\n'
                   f'content_hash: sha256:{digest}\n---\n\n# Atlas source\n\n{content}\n')
        self.write('wiki/projects/atlas.md', '---\ntitle: Atlas\ntype: project\nstatus: active\n'
                   'privacy: personal\ntrust_zone: canonical\n---\nAtlas migration climate data.\n')

    def test_connections_use_injected_policy_and_return_exact_citations_without_vault(self):
        self.seed_connection()
        result = self.connection().connect_source_to_projects('raw/sources/atlas.md')
        self.assertEqual(result['status'], 'ok')
        self.assertEqual(len(result['connections']), 1)
        citation = result['connections'][0]['source_citations'][0]
        raw = (self.root / citation['path']).read_text()
        self.assertEqual(raw[citation['char_start']:citation['char_end']], citation['text'])
        denied = self.connection(policy=lambda page: False).connect_source_to_projects('raw/sources/atlas.md')
        self.assertEqual(denied['status'], 'no_projects')
        self.assertEqual(denied['connections'], [])

    def test_connections_reject_generation_or_untracked_byte_changes(self):
        self.seed_connection()
        for generation_change in (True, False):
            with self.subTest(generation_change=generation_change):
                count = 0
                @contextmanager
                def snapshot():
                    nonlocal count
                    count += 1
                    if count == 2:
                        if generation_change:
                            self.locks.increment_generation()
                        else:
                            target = self.root / 'wiki/projects/atlas.md'
                            target.write_text(target.read_text() + '\nChanged evidence.\n')
                    with self.locks.read_snapshot() as generation:
                        yield generation
                result = self.connection(read_snapshot=snapshot).connect_source_to_projects('raw/sources/atlas.md')
                self.assertEqual(result['status'], 'source_changed')
                self.assertEqual(result['connections'], [])

    def gardening(self, mutation=None, read_snapshot=None):
        def reviews(*, status, limit, include_raw, cursor):
            self.assertEqual((status, limit, cursor), ('all', 100, ''))
            return {'status': 'ok', 'items': [], 'next_cursor': '',
                    'queue_fingerprint': fingerprint_review_queue(b'', b'', {'review_id': '', 'status': 'all'})}
        return self.service_type(vault_gardener, 'GardeningService')(
            root=self.root, read_snapshot=read_snapshot or self.locks.read_snapshot,
            mutation_lock=self.locks.mutation,
            safe_path=lambda path, **kwargs: reject_symlink_path(self.root, path),
            list_reviews=reviews, mutation=mutation)

    def seed_garden(self):
        return self.write('wiki/ideas/completed.md', '---\ntype: idea\ntitle: Completed\n'
                          'scope: atlas\nstatus: done\ntrust_zone: canonical\n---\nCompleted detail.\n')

    def test_garden_preview_is_read_only_and_stale_cursor_is_rejected(self):
        target = self.seed_garden()
        before = target.read_bytes()
        service = self.gardening()
        result = service.garden_memory()
        self.assertEqual(result['proposals'][0]['kind'], 'archive_completed')
        self.assertEqual(target.read_bytes(), before)
        cursor = service._encode_garden_cursor(result['snapshot_hash'], '', 0)
        target.write_text(target.read_text() + '\nNew detail.\n')
        stale = service.garden_memory(cursor=cursor)
        self.assertEqual(stale['proposals'], [])
        self.assertIn('stale_cursor', stale['warnings'])

    def test_garden_retries_when_generation_changes_between_snapshots(self):
        self.seed_garden()
        count = 0
        @contextmanager
        def snapshot():
            nonlocal count
            count += 1
            if count == 3:
                self.locks.increment_generation()
            with self.locks.read_snapshot() as generation:
                yield generation
        result = self.gardening(read_snapshot=snapshot).garden_memory()
        self.assertIn('snapshot_retried', result['warnings'])
        self.assertTrue(result['proposals'])

    def test_garden_write_guard_runs_before_validation_and_storage(self):
        self.service_type(vault_gardener, 'GardeningService')
        from second_brain_mcp import gardening_context
        def deny():
            raise ValueError('write disabled')
        context_type = self.service_type(gardening_context, 'GardeningMutationContext')
        context = context_type(root=self.root, require_write=deny,
                               borrow_transaction=self.locks.borrow_canonical_transaction,
                               snapshot=lambda scope: self.fail('snapshot before write guard'),
                               check_proposal=lambda proposal: self.fail('semantic check before write guard'),
                               after_commit=lambda: self.fail('refresh before write guard'))
        with self.assertRaisesRegex(ValueError, 'write disabled'):
            self.gardening(context).apply_gardening(proposals=[], operation_id='')
        self.assertEqual(list(self.root.iterdir()), [])

    def test_garden_transaction_is_idempotent_and_refresh_runs_after_commit(self):
        self.service_type(vault_gardener, 'GardeningService')
        from second_brain_mcp import gardening_context
        context_type = self.service_type(gardening_context, 'GardeningMutationContext')
        target = self.seed_garden()
        def git(*args):
            return subprocess.check_output(['git', '-C', str(self.root), *args], stderr=subprocess.DEVNULL).decode().strip()
        git('init', '-q'); git('config', 'user.email', 'test@example.invalid')
        git('config', 'user.name', 'Test'); git('add', 'wiki'); git('commit', '-qm', 'seed')
        refreshed = []
        service = None
        def refresh():
            with self.locks.read_snapshot():
                refreshed.append((git('rev-parse', 'HEAD'), target.read_text()))
        context = context_type(root=self.root, require_write=lambda: None,
                               borrow_transaction=self.locks.borrow_canonical_transaction,
                               snapshot=lambda scope: service._garden_snapshot(scope),
                               check_proposal=lambda proposal: '', after_commit=refresh)
        service = self.gardening(context)
        proposals = service.garden_memory()['proposals']
        first = service.apply_gardening(proposals=proposals, operation_id='garden')
        second = service.apply_gardening(proposals=proposals, operation_id='garden')
        self.assertEqual(first['items'][0]['outcome'], 'applied')
        self.assertEqual(second['items'][0]['outcome'], 'already_applied')
        self.assertIn('status: archived', target.read_text())
        self.assertEqual(first['items'][0]['commit'], refreshed[0][0])
        self.assertEqual(refreshed[0], refreshed[1])
