"""Full-context integration retains every source and all existing gates."""
import copy
import json
import os
from unittest.mock import patch
from dataclasses import replace
import test_project_state as fixtures
from second_brain_mcp.project_full_context import request, MAX_BYTES, MAX_DOCUMENTS
from second_brain_mcp.project_state_store import ProjectStateStore
from second_brain_mcp.typesafe_client import TypeSafeHttpClient, TypeSafeError


class FullContextTests(fixtures.ProjectVerificationChecks, fixtures.GitVaultTestCase):
    def setUp(self):
        super().setUp()
        env=patch.dict(os.environ, {'SECOND_BRAIN_JEV_PROJECT_FULL_CONTEXT':'1'})
        env.start(); self.addCleanup(env.stop)
        object.__setattr__(self.vault,'triage_config',replace(self.vault.triage_config,model='jev-1.14.0'))
        original=self.client.evaluate
        def evaluate(state,questions):
            if isinstance(state, str):
                from test_project_context_table import restore
                state = restore(state)
            return {**original(state,questions),'model':'jev-1.14.0'}
        self.client.evaluate=evaluate

    def test_whole_project_claim_is_one_complete_request(self):
        self.assertFalse(self.view()['current_decisions'])
        self.drain(1)
        final=self.view()
        self.assertEqual(len(self.client.calls),1)
        state,questions=self.client.calls[0]
        self.assertEqual({d['path'] for d in state['sources']},set(self.paths))
        self.assertEqual(set(questions),{'claim_0','citation_0'})
        self.assertTrue(final['current_decisions'])
        self.assertTrue(final['verification']['coverage']['complete'])
        self.assertEqual(final['verification']['coverage']['examined_sources'],20)
        self.assertTrue(all(s['judgment']=='unchecked' and not s['usable'] for s in final['verification']['sources']))

    def test_changed_membership_rechecks_whole_context_without_reusing_batches(self):
        self.view(); self.drain(1)
        self.paths.append('wiki/late.md');self.write(self.paths[-1],'Late contradictory policy.')
        self.assertFalse(self.view()['current_decisions'])
        self.drain(1)
        self.assertEqual(len(self.client.calls),2)
        self.assertEqual(len(self.client.calls[-1][0]['sources']),21)

    def test_low_score_is_final_and_no_batched_fallback_is_attempted(self):
        original=self.client.evaluate
        def evaluate(state,questions):
            result=original(state,questions);result['answers']['claim_0']['confidence']=.94;return result
        self.client.evaluate=evaluate
        self.view();self.drain(8);final=self.view();self.drain(8)
        self.assertFalse(final['current_decisions'])
        self.assertTrue(final['verification']['coverage']['complete'])
        self.assertEqual(len(self.client.calls),1)

    def test_changed_source_during_call_never_exposes_accepted_claim(self):
        self.client.change=lambda:self.write(self.paths[-1],'A correction arrived during verification.')
        self.view();self.drain(1)
        self.assertFalse(self.view()['current_decisions'])

    def test_full_context_questions_and_citation_first_order_match_evaluation(self):
        from second_brain_mcp.read_verification import snapshot,questions_for
        _,docs,_=snapshot(self.vault,self.paths)
        claim={'text':'Policy assertion','citation_paths':[self.paths[-1]]}
        state,questions,_=request(docs,claim,'What policy?','2026-10-20','jev-1.14.0')
        expected=questions_for(docs,[claim])
        self.assertEqual(questions,{k:expected[k] for k in ('claim_0','citation_0')})
        self.assertEqual(state['sources'][0]['path'],self.paths[-1])
        self.assertEqual({d['path'] for d in state['sources']},set(self.paths))
        with self.assertRaises(ValueError):
            request(docs*30,claim,'What policy?','2026-10-20','jev-1.14.0')

    def test_request_lease_covers_the_long_provider_timeout(self):
        from second_brain_mcp.triage_store import TriageStore
        import time
        original=self.client.evaluate
        leases=[]
        def evaluate(state,questions):
            with TriageStore(self.root).connection() as db:
                rows=db.execute("SELECT value FROM state WHERE key GLOB 'project_full_verify:*'").fetchall()
            leases.extend(json.loads(r[0])['expires']-time.time() for r in rows)
            return original(state,questions)
        self.client.evaluate=evaluate
        self.view();self.drain(1)
        self.assertEqual(len(leases),1)
        self.assertGreater(leases[0],60)

    def test_source_change_after_stale_provider_failure_retains_retry_state(self):
        self.client.fail=TypeSafeError('transient')
        self.view();self.drain(1)
        store=ProjectStateStore(self.root).store
        with store.transaction() as db:
            row=db.execute("SELECT key,value FROM state WHERE key GLOB 'project_state:*'").fetchone()
            record=json.loads(row['value']);record['status']='stale'
            db.execute('UPDATE state SET value=? WHERE key=?',(json.dumps(record),row['key']))
        self.write(self.paths[-1],'Changed context after failure.')
        rebuilt=self.view()['verification']
        self.assertEqual(rebuilt['progress']['state'],'retry_wait')
        self.drain(1)
        self.assertEqual(len(self.client.calls),1)

    def test_invalid_answer_attempts_survive_membership_change(self):
        self.client.fail=TypeSafeError('invalid_response',detail='answer_contract')
        self.view();self.drain(1)
        self.paths.append('wiki/added.md');self.write(self.paths[-1],'Unrelated daily note.')
        rebuilt=self.view()['verification']
        self.assertEqual(rebuilt['diagnostics']['claims'][0]['failed_batches'][0]['attempts'],1)
        self.drain(1)
        self.assertEqual(len(self.client.calls),1)

    def test_oversized_project_is_withheld_without_provider_call(self):
        self.paths=[f'wiki/large-{i}.md' for i in range(120)]+['wiki/new.md']
        for path in self.paths[:-1]:self.write(path,'---\nprivacy: personal\n---\n'+'ordinary text '*700)
        self.view();self.drain()
        self.assertFalse(self.view()['current_decisions'])
        self.assertFalse(self.client.calls)
        self.assertIn('full_context_request_too_large',self.view()['verification']['diagnostics']['claims'][0]['warnings'])

    def assert_long_context_coverage(self):
        note = 'Routine observation. ' * 3500 + 'Last observation.'
        self.write(self.paths[-1], note)
        self.assertFalse(self.view()['current_decisions'])
        self.drain()
        self.assertTrue(self.view()['current_decisions'])
        self.assertEqual(len(self.client.calls), 1)
        sent = self.client.calls[0][0]['sources']
        self.assertEqual([source['path'] for source in sent], self.paths)
        self.assertEqual(sent[-1]['text'], note)

    def test_one_long_source_uses_whole_project_request_budget(self):
        self.assert_long_context_coverage()

    def test_encoded_overflow_keeps_full_context_blocked_without_fallback(self):
        self.write(self.paths[-1], '"' * (MAX_BYTES // 2))
        result = self.view()
        self.drain()
        self.assertFalse(result['current_decisions'])
        self.assertFalse(self.client.calls)
        self.assertIn('full_context_request_too_large',
                      result['verification']['diagnostics']['claims'][0]['warnings'])

    def test_few_sources_can_still_need_long_context(self):
        self.paths = self.paths[:2]
        self.assert_long_context_coverage()

    def test_worker_rechecks_full_digests_after_compacting_large_evidence(self):
        from datetime import datetime, timezone
        from second_brain_mcp.project_catalog import canonical_json, sha256
        from second_brain_mcp.project_full_context import project_snapshot, STRATEGY
        from second_brain_mcp.read_verification import POLICY, questions_for
        from second_brain_mcp.triage_store import TriageStore

        # This fixture crosses the outbound cap before packing. Give the fake
        # verifier a matching local reservation budget in the disposable vault.
        TriageStore(self.root).configure_budget(2_000_000, datetime.now(timezone.utc))
        self.paths.extend(f'wiki/plot-{i}.md' for i in range(80))
        for path in self.paths:
            self.write(path, '---\nprivacy: personal\ntrust_zone: canonical\n'
                       'retention: permanent\ntriage_category: project_context\n'
                       'triage_decision_id: ' + 'a' * 64 + '\ntriage_operation_id: triage-' +
                       'b' * 40 + '\n---\n' + 'Observed. ' * 1060 + 'Atlas was deployed successfully.')
        _, docs, warnings = project_snapshot(self.vault.verification, self.paths, STRATEGY)
        self.assertFalse(warnings)
        self.assertGreater(len(canonical_json(docs).encode()), MAX_BYTES)
        self.view()
        self.drain(1)
        result = self.view()
        self.assertTrue(result['current_decisions'])
        self.assertEqual(result['verification']['coverage']['examined_sources'], len(self.paths))
        claim = {'text': 'Atlas was deployed successfully.', 'citation_paths': self.paths[:1]}
        original = {
            'state': {'policy_version': POLICY, 'query': 'State of Atlas', 'sources': docs,
                      'claims': [claim], 'requested_as_of': result['verification']['verified_as_of']},
            'questions': questions_for([], [claim]), 'model': self.vault.triage_config.model,
        }
        state = self.client.calls[0][0]
        self.assertEqual(state['unpacked_request_sha256'], sha256(canonical_json(original).encode()))
        self.assertEqual([(d['path'], d['text']) for d in state['sources']],
                         [(d['path'], d['text']) for d in docs])
        self.assertEqual(result['verification']['sources'][0]['content_sha256'], self.hash(self.paths[0]))
        self.write(self.paths[-1], 'Late correction.')
        self.assertFalse(self.view()['current_decisions'])

    def test_repeated_metadata_can_exceed_twice_the_cap_before_packing(self):
        for path in self.paths:
            self.write(path, '---\nprivacy: personal\ntaxonomy_version: ' + 'a' * 120000 +
                       '\n---\nAtlas was deployed successfully.')
        self.assertGreater(sum((self.root / p).stat().st_size for p in self.paths), 2 * MAX_BYTES)
        self.view()
        self.drain(1)
        self.assertTrue(self.view()['current_decisions'])
        state = self.client.calls[0][0]
        self.assertEqual(len(state['sources']), len(self.paths))
        self.assertEqual(len(state['shared_metadata']), 1)
        self.assertEqual(state['shared_metadata'][0]['taxonomy_version'], 'a' * 120000)

    def test_inline_metadata_still_counts_against_the_request_budget(self):
        for path in self.paths:
            self.write(path, '---\ncustom: ' + 'a' * 60000 + '\n---\nAtlas was deployed successfully.')
        result = self.view()
        self.drain()
        self.assertFalse(self.client.calls)
        self.assertIn('full_context_request_too_large', result['verification']['warnings'])

    def test_source_count_limit_is_reported_without_planning_a_partial_request(self):
        self.paths += [f'wiki/extra-{i}.md' for i in range(MAX_DOCUMENTS)]
        result = self.view()
        self.assertEqual(result['verification']['progress']['state'], 'blocked')
        self.assertIn('full_context_source_limit', result['verification']['warnings'])
        self.assertFalse(self.client.calls)

    def test_provider_context_rejection_withholds_and_backs_off(self):
        self.client.fail=TypeSafeError('invalid_response',detail='http_status_413')
        self.view();self.drain();self.drain()
        self.assertFalse(self.view()['current_decisions'])
        self.assertEqual(len(self.client.calls),1)
        self.assertIn('provider_http_status_413', self.view()['verification']['warnings'])

    def test_unrecognized_http_detail_never_reaches_the_briefing(self):
        self.client.fail = TypeSafeError('invalid_response', detail='http_status_413 untrusted-text')
        self.view()
        self.drain()
        result = self.view()
        self.assertIn('provider_invalid_response', result['verification']['warnings'])
        self.assertNotIn('untrusted-text', json.dumps(result))

    def test_schema_and_restart_accept_unchecked_but_hash_bound_sources(self):
        import jsonschema
        from second_brain_mcp.tool_contracts_updates import PROJECT_BRIEFING_SCHEMA
        self.view();self.drain(1)
        result=self.view()['verification']
        schema=PROJECT_BRIEFING_SCHEMA['properties']['verification']
        jsonschema.validate(result,schema)
        with ProjectStateStore(self.root).store.connection() as db:
            row=db.execute("SELECT value FROM state WHERE key GLOB 'project_state:*'").fetchone()
        from second_brain_mcp.project_state_store import _decode_record
        self.assertIsNotNone(_decode_record(row[0]))
        record=json.loads(row[0]);record['tasks'][0]['paths'].pop()
        self.assertIsNone(_decode_record(json.dumps(record)))

    def test_strategy_change_cannot_reuse_completed_batched_record(self):
        with patch.dict(os.environ,{'SECOND_BRAIN_JEV_PROJECT_FULL_CONTEXT':'0'}):
            self.view();self.drain(10)
            self.assertTrue(self.view()['current_decisions'])
        before=len(self.client.calls)
        self.assertFalse(self.view()['current_decisions'])
        self.drain(1)
        self.assertEqual(len(self.client.calls),before+1)
        self.assertEqual(len(self.client.calls[-1][0]['sources']),20)

    def test_transport_header_is_only_enabled_for_explicit_long_context(self):
        state={'sources':[],'claims':[]};questions={'q':{'type':'choice','criteria':{'yes':'Y','no':'N'}}}
        sent=[]
        def transport(url,body,headers,timeout):
            sent.append(headers)
            result={'model':'jev-1.14.0','usage':{'input_tokens':1},'answers':{'q':{
                'type':'choice','choice':'yes','confidence':1,'probabilities':{'yes':1,'no':0}}}}
            return 200,{},json.dumps(result).encode()
        for long in (False,True):
            TypeSafeHttpClient(api_key='test',model='jev-1.14.0',transport=transport,long_context=long).evaluate(state,questions)
        self.assertNotIn('TypeSafe-Danger-Zone-Long-Context',sent[0])
        self.assertEqual(sent[1]['TypeSafe-Danger-Zone-Long-Context'],'true')
