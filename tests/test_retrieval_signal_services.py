"""Real SQLite ranking-signal queries composed without Vault."""
import importlib.util
import sqlite3
from dataclasses import replace
from unittest.mock import patch
from triage_test_support import GitVaultTestCase
from search_index_service_support import standalone_index
from second_brain_mcp.retrieval import search_terms
from second_brain_mcp.retrieval_schema import RetrievalSchema


class RetrievalSignalServiceTests(GitVaultTestCase):
    def setUp(self):
        super().setUp()
        self.assertIsNotNone(importlib.util.find_spec('second_brain_mcp.retrieval_signal_service'),
                             'retrieval signal service missing')
        from second_brain_mcp.retrieval_signal_service import RetrievalSignalContext, RetrievalSignalService
        from second_brain_mcp.retrieval_signals import entity_id, extract_entities
        self.database = self.root/'.second-brain-cache/retrieval.sqlite3'
        self.index = standalone_index(self.root)
        self.context = RetrievalSignalContext(database_path=self.database,
            ensure_fresh=self.index.ensure_fresh, ensure_schema=RetrievalSchema.ensure,
            is_fresh=lambda conn: self.index.is_fresh(conn, locked_check=self.index.is_fresh_locked),
            entity_id=entity_id, extract_entities=extract_entities, search_terms=search_terms)
        self.service = RetrievalSignalService(self.context)
        self.service_type = RetrievalSignalService

    def page(self, path, title, trust='canonical', kind='decision'):
        self.write(path, f'---\ntitle: {title}\ntype: {kind}\ntrust_zone: {trust}\n---\nSecond Brain stores policy.\n')

    def test_entity_lexical_priority_precedes_sql_cap_and_filters_external(self):
        for i in range(55): self.page(f'wiki/a{i:02}.md', 'Second Brain history')
        self.page('wiki/z-current.md', 'Second Brain policy')
        self.page('wiki/secret.md', 'Second Brain policy', 'external')
        self.index.rebuild()
        result = self.service.entity_search('Second Brain', limit=1,
                                            lexical_paths=['wiki/secret.md','wiki/z-current.md'])
        self.assertEqual([r['path'] for r in result], ['wiki/z-current.md'])
        self.assertEqual(result[0]['entity_score'], 1)

    def test_policy_candidates_preserve_order_and_trust_filter(self):
        self.page('wiki/a.md', 'Policy')
        self.page('wiki/z.md', 'Second Brain storage')
        self.page('wiki/external.md', 'Policy', 'external')
        self.page('wiki/concept.md', 'Policy', kind='concept')
        self.index.rebuild()
        result = self.service.type_intent_results('storage policy',
            ['wiki/z.md','wiki/external.md','wiki/a.md','wiki/concept.md'], limit=1)
        self.assertEqual([r['path'] for r in result], ['wiki/z.md','wiki/a.md'])
        self.assertEqual(self.service.type_intent_results('unrelated noun'), [])

    def test_missing_and_stale_index_return_no_signals(self):
        self.assertEqual(self.service.entity_search('Second Brain'), [])
        self.page('wiki/a.md', 'Second Brain storage')
        self.index.rebuild()
        stale = self.service_type(replace(self.context, is_fresh=lambda conn: False))
        self.assertEqual(stale.entity_search('Second Brain'), [])
        self.assertEqual(stale.type_intent_results('storage'), [])

    def test_database_handles_close_on_success_stale_and_error(self):
        self.page('wiki/a.md', 'Second Brain storage')
        self.index.rebuild()
        handles = []
        connect = sqlite3.connect
        def track(*args, **kwargs):
            conn = connect(*args, **kwargs); handles.append(conn); return conn
        def broken(conn): raise sqlite3.OperationalError('fixture')
        for schema, fresh in ((RetrievalSchema.ensure, True),(RetrievalSchema.ensure, False),(broken, True)):
            service = self.service_type(replace(self.context, ensure_fresh=lambda: True,
                ensure_schema=schema, is_fresh=lambda conn: fresh))
            with patch('second_brain_mcp.retrieval_signal_service.sqlite3.connect', side_effect=track):
                service.entity_search('Second Brain')
                service.type_intent_results('storage')
        self.assertEqual(len(handles), 6)
        for conn in handles:
            with self.assertRaises(sqlite3.ProgrammingError): conn.execute('SELECT 1')
