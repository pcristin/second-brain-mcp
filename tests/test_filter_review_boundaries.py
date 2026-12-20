"""Cross-stage isolation of optional taxonomy filters."""
import json
import os
from unittest.mock import patch
from triage_test_support import GitVaultTestCase
from tests.second_brain_test_support import FakeOpenAIClient
from test_read_verification import ChoiceClient
from second_brain_mcp.attributed_source_recall import attributed_source_context
from second_brain_mcp.triage_config import TriageConfig
from second_brain_mcp.vault import Vault


class FilterBoundaryTests(GitVaultTestCase):
    def page(self, name, tag='lamb', *, extra='', body='needle supporting evidence.', kind='concept', privacy='personal'):
        return self.write(f'wiki/{name}.md',
            f'---\ntitle: {name}\ntype: {kind}\nprivacy: {privacy}\ntags_json: ["{tag}"]\n'
            f'{extra}---\n{body}\n')

    def test_external_links_in_both_directions_never_enter_canonical_lanes(self):
        source = 'wiki/sources/external.md'
        for outbound in (False, True):
            with self.subTest(outbound=outbound):
                self.page('old', extra=f'superseded_by: ["{source}"]\n' if outbound else '')
                self.page('sources/external', kind='source', body='needle private_marker.',
                          extra='' if outbound else 'supersedes: ["wiki/old.md"]\n')
                result = self.vault.recall_context('needle', tags=['lamb'], include_semantic=False)
                for key in ('recommended_context', 'related_context', 'recent_context',
                            'temporal_warnings', 'conflicts', 'verification'):
                    self.assertNotIn(source, str(result.get(key)))
                self.assertNotIn(source, str(self.vault.answer_context('needle', tags=['lamb'])))

    def test_truncated_forward_and_reverse_successors_do_not_resurrect_predecessor(self):
        for i in range(80):
            self.page(f'm{i:02}', body='needle' if i < 49 else 'unrelated')
        for outbound in (False, True):
            with self.subTest(outbound=outbound):
                self.page('a-old', extra='valid_from: 2025-01-01\n' +
                          ('superseded_by: ["wiki/z.md"]\n' if outbound else ''))
                self.page('z', tag='beef', extra='valid_from: 2025-02-01\n' +
                          ('' if outbound else 'supersedes: ["wiki/a-old.md"]\n'))
                result = self.vault.recall_context('needle', tags=['lamb'], limit=50, include_semantic=False)
                self.assertIn('supersession_traversal_limit:64', result['temporal_warnings'])
                self.assertNotIn('wiki/a-old.md', [i['path'] for i in result['recommended_context']])

    def test_stored_source_candidate_budget_counts_matching_headers(self):
        texts = {}
        for name, tag in [('a', 'beef'), ('b', 'beef'), ('z', 'lamb')]:
            path = self.page(f'sources/{name}', tag, kind='source')
            texts[path.relative_to(self.root).as_posix()] = path.read_text()
        from second_brain_mcp import attributed_source_recall as stored
        for snapshot in (None, texts):
            with self.subTest(snapshot=bool(snapshot)), patch.object(stored, 'MAX_PAGES', 1):
                reports, status = attributed_source_context(self.root, 'needle', tags=['lamb'], page_texts=snapshot)
                self.assertEqual([i['path'] for i in reports], ['wiki/sources/z.md'])
                self.assertTrue(status['discovery_complete'])

    def test_stored_source_combines_explicit_type_and_labels(self):
        self.page('sources/match', kind='source')
        for kind, count in [('source', 1), ('decision', 0)]:
            result = self.vault.recall_context('needle', tags=['lamb'], page_types=[kind], include_semantic=False)
            self.assertEqual(len(result['attributed_source_context']), count)

    def semantic_vault(self):
        return Vault(self.root, openai_enabled=True, openai_client=FakeOpenAIClient(),
                     embedding_model='fixture', embedding_dimensions=3)

    def test_filtered_embedding_does_not_alias_literal_serialized_query(self):
        self.page('match')
        vault = self.semantic_vault()
        vault.reindex_embeddings()
        vault.recall_context('needle', tags=['lamb'], mode='balanced')
        literal = json.dumps(['needle', {'category': None, 'tags': ['lamb'], 'tag_match': 'and'}], sort_keys=True)
        self.assertEqual(vault.recall_context(literal)['cache_status'], 'miss')

    def test_reclassification_between_discovery_and_semantic_or_hybrid_search(self):
        vault = self.semantic_vault()
        for tool in ('semantic_search_wiki', 'hybrid_search_wiki'):
            with self.subTest(tool=tool):
                self.page('match')
                vault.reindex_embeddings()
                embed = vault._embed_text
                def reclassify(*args):
                    with vault._canonical_mutation_lock():
                        self.page('match', 'beef', body='needle reclassified.')
                    return embed(*args)
                with patch.object(Vault, '_embed_text', side_effect=reclassify):
                    result = getattr(vault, tool)('needle', tags=['lamb'])
                rows = result if isinstance(result, list) else result['results']
                self.assertEqual(rows, [])

    def test_answer_reread_and_verification_exclude_reclassified_page(self):
        client = ChoiceClient()
        vault = Vault(self.root, triage_config=TriageConfig(enabled=True), typesafe_client=client)
        for verified in ('0', '1'):
            with self.subTest(verified=verified), patch.dict(os.environ, SECOND_BRAIN_JEV_READ_VERIFICATION=verified):
                self.page('match')
                recall = vault.recall_context
                def reclassify(*args, **kwargs):
                    result = recall(*args, **kwargs)
                    self.page('match', 'beef', body='needle reclassified evidence.')
                    return result
                with patch.object(Vault, 'recall_context', side_effect=reclassify):
                    result = vault.answer_context('needle', tags=['lamb'])
                self.assertEqual(result['status'], 'missing_context')
                self.assertNotIn('wiki/match.md', str(result))
                self.assertFalse(client.calls)

    def test_recall_does_not_rank_ineligible_index_bytes_after_live_relabeling(self):
        self.page('match', 'beef', body='needle stale rejected bytes.')
        vault = self.semantic_vault()
        vault.reindex_embeddings()
        self.page('match', body='needle matching bytes.')
        self.assertEqual(vault._semantic_results_for_embedding(
            [1., 0., 0.], 5, query='needle', refresh_index=False, tags=['lamb']), [])

    def test_rerank_write_completes_and_invalidates_pinned_hits(self):
        self.page('match')
        vault = self.semantic_vault()
        vault.reindex_embeddings()
        def rerank(query, rows, limit):
            self.assertTrue(rows)
            with vault._canonical_mutation_lock():
                self.page('match', 'beef')
            return rows
        with patch.object(Vault, '_maybe_rerank_results', side_effect=rerank):
            self.assertEqual(vault.semantic_search_wiki('needle', tags=['lamb']), [])

    def test_verified_provider_can_write_and_invalidate_filtered_evidence(self):
        self.page('match')
        client = ChoiceClient()
        vault = Vault(self.root, triage_config=TriageConfig(enabled=True), typesafe_client=client)
        def change():
            with vault._canonical_mutation_lock():
                self.page('match', 'beef')
        client.change = change
        with patch.dict(os.environ, SECOND_BRAIN_JEV_READ_VERIFICATION='1'):
            result = vault.answer_context('needle', tags=['lamb'])
        self.assertTrue(client.calls)
        self.assertEqual(result['status'], 'missing_context')
        self.assertFalse(result['citations'])
        self.assertNotIn('wiki/match.md', str(result))

    def test_verifier_rechecks_source_hash_between_citation_and_provider(self):
        from second_brain_mcp import read_verification as verification
        self.page('match')
        client = ChoiceClient()
        vault = Vault(self.root, triage_config=TriageConfig(enabled=True), typesafe_client=client)
        def change_before_verify(*args, **kwargs):
            if kwargs.get('claims'):
                self.page('match', 'beef', body='needle changed before verifier snapshot.')
            return verification.verify(*args, **kwargs)
        with patch.dict(os.environ, SECOND_BRAIN_JEV_READ_VERIFICATION='1'), patch(
                'second_brain_mcp.read_verification_views.verify', side_effect=change_before_verify):
            result = vault.answer_context('needle', tags=['lamb'])
        self.assertEqual(result['status'], 'missing_context')
        self.assertNotIn('wiki/match.md', str(result))
        self.assertFalse(client.calls)

    def test_sensitive_canonical_successor_preserves_selection_and_verifier_privacy(self):
        client = ChoiceClient()
        vault = Vault(self.root, triage_config=TriageConfig(enabled=True), typesafe_client=client)
        for outbound in (False, True):
            for tag in ('lamb', 'beef'):
                self.page('old', extra='valid_from: 2025-01-01\n' +
                          ('superseded_by: ["wiki/new.md"]\n' if outbound else ''))
                self.page('new', tag, privacy='sensitive', extra='valid_from: 2025-02-01\n' +
                          ('' if outbound else 'supersedes: ["wiki/old.md"]\n'))
                expected = ['wiki/new.md'] if tag == 'lamb' else []
                with self.subTest(outbound=outbound, tag=tag, lane='recall'):
                    recall = vault.recall_context('needle', tags=['lamb'], include_semantic=False)
                    self.assertEqual([row['path'] for row in recall['recommended_context']], expected)
                with self.subTest(outbound=outbound, tag=tag, lane='canonical'), patch.dict(
                        os.environ, SECOND_BRAIN_JEV_READ_VERIFICATION='0'):
                    answer = vault.answer_context('needle', tags=['lamb'])
                    self.assertEqual([c['path'] for c in answer['citations']], expected)
                    self.assertEqual(answer['status'], 'answered' if expected else 'missing_context')
                with self.subTest(outbound=outbound, tag=tag, lane='verified'), patch.dict(
                        os.environ, SECOND_BRAIN_JEV_READ_VERIFICATION='1'):
                    result = vault.answer_context('needle', tags=['lamb'])
                    self.assertEqual(result['status'], 'missing_context')
                    self.assertEqual(result['citations'], [])
                    self.assertFalse(client.calls)
