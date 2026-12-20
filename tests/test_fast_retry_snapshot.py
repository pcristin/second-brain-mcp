"""An overlapping correction and a second writer cannot exhaust fast recall."""
from concurrent.futures import ThreadPoolExecutor
import fcntl
import hashlib
from pathlib import Path
import tempfile
from threading import Event
import unittest
from unittest.mock import patch

from scripts.eval_fast_overlap import DECISION, QUERY, SOURCE, page, seed_pages
from second_brain_mcp.memory_operations import FileChange, apply_operation
from second_brain_mcp.query_cache import QueryEmbeddingCache
from second_brain_mcp.vault import Vault
from second_brain_mcp.vault_updates import WIKI_SOURCE_LOCK_REL


class FastRetrySnapshotTests(unittest.TestCase):
    def test_second_write_during_repin_leaves_one_coherent_snapshot(self):
        with tempfile.TemporaryDirectory() as tmp, ThreadPoolExecutor(1) as pool:
            root = Path(tmp)
            self.assertEqual(seed_pages(root)['outcome'], 'applied')
            vault = Vault(root)
            vault.rebuild_retrieval_index()

            def correct(marker):
                changes = [FileChange(path, hashlib.sha256((root/path).read_bytes()).hexdigest(),
                                      page(kind, marker))
                           for path, kind in ((DECISION, 'decision'), (SOURCE, 'source'))]
                self.assertEqual(apply_operation(root, operation_id='write-'+marker, kind='supersede',
                                                 changes=changes, metadata={})['outcome'], 'applied')

            admission = Event()
            def second_writer():
                # Establish whether the second writer can commit before ranking
                # resumes, without timing assumptions about the scheduler.
                with (root / WIKI_SOURCE_LOCK_REL).open('rb') as handle:
                    try:
                        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    except BlockingIOError:
                        admission.set()
                    else:
                        fcntl.flock(handle, fcntl.LOCK_UN)
                try:
                    correct('finalmarker')
                finally:
                    admission.set()

            writes = []
            def cache_get(*args, **kwargs):
                if not writes:
                    writes.append(pool.submit(correct, 'middlemarker'))
                    writes[0].result(timeout=5)
                else:
                    writes.append(pool.submit(second_writer))
                    self.assertTrue(admission.wait(5))
                return None

            with patch.object(QueryEmbeddingCache, 'get', cache_get):
                result = vault.recall_context(QUERY, mode='fast', limit=3)
            self.assertEqual(len(writes), 2)
            writes[1].result(timeout=5)
            self.assertFalse(result['degraded'], result['degraded_reasons'])
            decision = next(item for item in result['recommended_context'] if item['path'] == DECISION)
            source = next(item for item in result['attributed_source_context'] if item['path'] == SOURCE)
            marker = decision['title'].split()[-1]
            self.assertIn(marker, ('middlemarker', 'finalmarker'))
            self.assertEqual(source['content_sha256'], hashlib.sha256(page('source', marker)).hexdigest())
            after = vault.recall_context(QUERY, mode='fast', limit=3)
            self.assertTrue(any(hit['path'] == DECISION and 'finalmarker' in hit['title']
                                for hit in after['recommended_context']))
