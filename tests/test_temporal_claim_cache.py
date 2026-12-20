"""Cached extraction cannot cache source authority or temporal selection."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import FrozenInstanceError
import importlib.util
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from second_brain_mcp import recall_temporal
from second_brain_mcp.claim_extraction import extract_page_claims, extract_page_intelligence
from second_brain_mcp.vault import Vault


PAGE = ('---\ntitle: Atlas policy\ntype: decision\nstatus: active\nscope: atlas\n'
        'valid_from: 2026-01-01\nvalid_until: 2026-06-01\n---\nThe user uses Atlas.\n')


class TemporalClaimCacheTests(unittest.TestCase):
    def cache(self, **kwargs):
        self.assertIsNotNone(importlib.util.find_spec('second_brain_mcp.temporal_claim_cache'),
                             'Repeated extraction needs a bounded immutable cache')
        from second_brain_mcp.temporal_claim_cache import TemporalClaimCache
        return TemporalClaimCache(**kwargs)

    def test_identical_content_reuses_immutable_claims_but_edits_and_paths_do_not(self):
        cache = self.cache()
        with patch('second_brain_mcp.temporal_claim_cache.extract_page_claims',
                   wraps=extract_page_claims) as extract:
            first = cache.claims('wiki/a.md', PAGE)
            self.assertEqual(cache.claims('wiki/a.md', PAGE), first)
            self.assertEqual(extract.call_count, 1)
            changed = cache.claims('wiki/a.md', PAGE.replace('Atlas.', 'Orion.'))
            relocated = cache.claims('wiki/b.md', PAGE)
            self.assertEqual(extract.call_count, 3)
        self.assertEqual(changed[0].value, 'Orion')
        self.assertNotEqual(first[0].claim_id, relocated[0].claim_id)
        with self.assertRaises(FrozenInstanceError):
            first[0].value = 'tampered'

    def test_cache_respects_entry_and_byte_bounds(self):
        for kwargs in ({'max_entries': 1}, {'max_bytes': 1}):
            with self.subTest(kwargs=kwargs):
                cache = self.cache(**kwargs)
                with patch('second_brain_mcp.temporal_claim_cache.extract_page_claims',
                           wraps=extract_page_claims) as extract:
                    cache.claims('wiki/a.md', PAGE)
                    cache.claims('wiki/b.md', PAGE)
                    cache.claims('wiki/a.md', PAGE)
                    self.assertEqual(extract.call_count, 3)

    def test_parallel_cached_results_remain_immutable_and_equivalent(self):
        cache = self.cache(max_entries=2)
        expected = extract_page_intelligence('wiki/a.md', PAGE).claims
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(lambda _: cache.claims('wiki/a.md', PAGE), range(12)))
        self.assertTrue(all(result == expected for result in results))

    def test_selection_rereads_bytes_and_rechecks_time_retraction_and_deletion(self):
        cache = self.cache()
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        page = root/'wiki/a.md'
        page.parent.mkdir()
        page.write_text(PAGE)
        vault = Vault(root)
        context = vault.recall_ranking.context
        from second_brain_mcp.recall_request import RecallRequest
        def select(date):
            return recall_temporal.prepare_temporal_candidates(
                context, ['wiki/a.md'], RecallRequest(query='Atlas', scope='atlas', as_of=date))
        with patch('second_brain_mcp.recall_temporal.TEMPORAL_CLAIMS', cache):
            self.assertEqual(len(select('2026-02-01')['selection']['current']), 1)
            self.assertEqual(select('2026-07-01')['selection']['current'], [])
            page.write_text(PAGE.replace('2026-06-01', '2026-12-01'))
            self.assertEqual(len(select('2026-07-01')['selection']['current']), 1)
            page.write_text(PAGE.replace('status: active', 'status: active\nretracted_at: 2026-02-02'))
            self.assertEqual(select('2026-02-01')['selection']['current'], [])
            page.unlink()
            self.assertEqual(select('2026-02-01')['selection']['current'], [])


if __name__ == '__main__':
    unittest.main()
