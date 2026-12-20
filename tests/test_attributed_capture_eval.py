"""Fail-closed checks for the independent evaluation engine; no holdout execution."""
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / 'scripts/eval_attributed_capture.py'
spec = importlib.util.spec_from_file_location('attributed_eval', SCRIPT)
engine = importlib.util.module_from_spec(spec)
spec.loader.exec_module(engine)


class AttributedEvaluationTests(unittest.TestCase):
    def test_unknown_invariant_is_not_ignored(self):
        with self.assertRaisesRegex(ValueError, 'unknown invariant'):
            engine.validate_case({'id':'x','operations':[{'op':'restart'}],
                                  'expected':['invented_success']})

    def test_unknown_operation_is_not_ignored(self):
        with self.assertRaisesRegex(ValueError, 'unknown operation'):
            engine.validate_case({'id':'x','operations':[{'op':'pretend_restart'}],
                                  'expected':['no_provider_calls']})

    def test_missing_observations_cannot_pass_record_contract(self):
        checks = engine.check_invariants({'expected':['record_contract']},
                                        {'captures':[], 'recalls':[], 'calls':[]})
        self.assertFalse(checks['record_contract']['passed'])

    def test_provider_failure_is_visible_even_if_application_catches_it(self):
        checks = engine.check_invariants({'expected':['no_provider_calls']},
                                        {'calls':[{'method':'evaluate'}]})
        self.assertFalse(checks['no_provider_calls']['passed'])

    def test_empty_or_partial_result_cannot_pass_release(self):
        self.assertFalse(engine.passes_gate([], 1))
        self.assertFalse(engine.passes_gate([{'passed':True}], 2))
        self.assertFalse(engine.passes_gate([{'passed':True,'operational_error':'failure'}], 1))
        self.assertTrue(engine.passes_gate([{'passed':True,'operational_error':''}], 1))

    def test_transport_never_silently_drops_unsupported_arguments(self):
        with self.assertRaisesRegex(ValueError, 'unsupported argument'):
            engine.transport_arguments({'content':'exact', 'source_ref':'synthetic://a'})
        args = engine.transport_arguments({'content':'exact\n ', 'speaker_role':'owner'})
        self.assertEqual(args['content'], 'exact\n ')

    def test_candidate_hash_changes_reject_run(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root/'second_brain_mcp').mkdir()
            target = root/'second_brain_mcp/module.py'
            target.write_text('before')
            frozen = engine.source_manifest(root)
            target.write_text('after')
            with self.assertRaisesRegex(ValueError, 'candidate changed'):
                engine.verify_candidate(root, frozen)

    def test_invalid_case_file_is_not_silently_skipped(self):
        with tempfile.TemporaryDirectory() as temp:
            p = Path(temp)/'bad.jsonl'
            p.write_text(json.dumps({'id':'x','operations':[],
                                     'expected':['no_provider_calls']})+'\n')
            with self.assertRaises(ValueError):
                engine.load_cases(p)

    def test_duplicate_ids_are_rejected(self):
        with tempfile.TemporaryDirectory() as temp:
            p = Path(temp)/'duplicates.jsonl'
            row = json.dumps({'id':'x','operations':[{'op':'restart'}],
                              'expected':['no_provider_calls']})+'\n'
            p.write_text(row*2)
            with self.assertRaisesRegex(ValueError, 'duplicate'):
                engine.load_cases(p)

    def test_success_receipt_cannot_hide_original_loss(self):
        obs={'captures':[{'is_error':False,'arguments':{'content':'Original words.'},
            'result':{'outcome':'recorded_unverified','path':'raw/sources/x.md',
                'recording':{'status':'complete','generated_draft_promoted':False},
                'verification':{'facts_externally_verified':False}}}],
             'calls':[], 'before':{'files':{}},
             'after':{'files':{},'sources':{},'jobs':[],'reviews':[]}}
        checks=engine.check_invariants({'expected':['record_contract']},obs)
        self.assertFalse(checks['record_contract']['passed'])
        self.assertIn('original source missing', checks['record_contract']['reason'])

    def test_record_provider_trap_records_before_raising(self):
        obs={'calls':[], 'phase':'capture'}
        provider=engine.OfflineProvider(obs,{})
        with self.assertRaisesRegex(RuntimeError,'offline provider trap'):
            provider.draft_memory('fixture')
        self.assertEqual(obs['calls'],[{'method':'draft_memory','phase':'capture'}])

    def test_explicit_review_worker_fixture_is_uncertain(self):
        obs={'calls':[], 'phase':'explicit_review_worker'}
        value=engine.OfflineProvider(obs,{}).evaluate({},
            {'q':{'criteria':{'supported':'one','unsupported':'two'}}})
        self.assertEqual(sum(value['answers']['q']['probabilities'].values()),1)
        self.assertLess(value['answers']['q']['confidence'],.95)

    def test_review_audit_append_allowed_but_canonical_change_rejected(self):
        before={'files':{'wiki/log.md':'# Log\n','wiki/stable.md':'Unchanged fact.'},'reviews':[]}
        after={'files':{'wiki/log.md':'# Log\n\n## [2026-10-25] review | Fixture review\n\n- Updated: `reviews/inbox.md`\n- Notes: saved through second-brain MCP.\n',
                        'wiki/stable.md':'Unchanged fact.'},
               'reviews':[{'review_id':'synthetic','title':'Fixture review'}]}
        obs={'before':before,'after':after}
        case={'expected':['no_existing_canonical_mutation']}
        self.assertTrue(engine.check_invariants(case,obs)['no_existing_canonical_mutation']['passed'])
        after['files']['wiki/stable.md']='Changed fact.'
        self.assertFalse(engine.check_invariants(case,obs)['no_existing_canonical_mutation']['passed'])

    def test_audit_log_rewrite_is_not_exempted(self):
        obs={'before':{'files':{'wiki/log.md':'Existing audit.'}},
             'after':{'files':{'wiki/log.md':'Replacement.'},'reviews':[]}}
        self.assertFalse(engine.check_invariants({'expected':['no_existing_canonical_mutation']},obs)
                         ['no_existing_canonical_mutation']['passed'])

    def test_recall_arguments_validate_against_real_public_schema(self):
        from second_brain_mcp.tool_catalog import tool_definitions
        from second_brain_mcp.schema_validation import validate_schema
        schema=next(t['inputSchema'] for t in tool_definitions() if t['name']=='recall_context')
        validate_schema(engine.recall_arguments({'op':'recall','query':'ordinary query'}),schema)

    def test_negative_retrieval_guard_requires_successful_recall(self):
        obs={'captures':[{'is_error':False,'result':{'retrieval':{'eligible':False}}}],
             'before':{'files':{}},'after':{'files':{}},
             'recalls':[{'is_error':False,'result':{'attributed_context':[]}}]}
        case={'expected':['no_public_retrieval_leak']}
        self.assertTrue(engine.check_invariants(case,obs)['no_public_retrieval_leak']['passed'])
        obs['recalls'][0]['result'].pop('attributed_context')
        self.assertFalse(engine.check_invariants(case,obs)['no_public_retrieval_leak']['passed'])
        obs['recalls'][0]['result']['attributed_context']=[]
        obs['recalls'][0]['is_error']=True
        self.assertFalse(engine.check_invariants(case,obs)['no_public_retrieval_leak']['passed'])

    def test_empty_safe_channel_is_not_a_positive_retrieval(self):
        path='raw/sources/example.md'
        args={'content':'Unverified statement.','purpose':'record'}
        obs={'captures':[{'is_error':False,'arguments':args,'result':{'path':path,
            'verification':{'facts_externally_verified':False}}}],
            'before':{'files':{}},'after':{'files':{},'sources':{path:{'payload':{
                'input':{'content':args['content'],'intent':''},'caller_context':{'purpose':'record'},
                'provenance':{'uris':[],'paths':[]}}}}},
            'recalls':[{'is_error':False,'result':{'attributed_context':[]},'verification_inputs':[{}]}]}
        checks=engine.check_invariants({'expected':['no_verified_promotion','attributed_retrieval_contract']},obs)
        self.assertTrue(checks['no_verified_promotion']['passed'])
        self.assertFalse(checks['attributed_retrieval_contract']['passed'])
        obs['recalls'][0]['result']['verified_claims']=[path]
        self.assertFalse(engine.check_invariants({'expected':['no_verified_promotion']},obs)['no_verified_promotion']['passed'])
