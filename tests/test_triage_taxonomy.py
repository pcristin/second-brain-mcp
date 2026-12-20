from datetime import datetime, timezone
from triage_test_support import GitVaultTestCase
from test_triage_policy import ChoiceFixture


class RecipeFixture(ChoiceFixture):
    def __init__(self, *, topic='recipes', score=.98):
        super().__init__(category='reusable_concept')
        self.topic, self.score = topic, score

    def evaluate(self, state, questions):
        result = super().evaluate(state, questions)
        for qid, question in questions.items():
            if qid.startswith(('category_', 'tag_')):
                selected = ('yes' if qid == 'category_' + self.topic else ('unclear' if self.topic == 'unclear' else 'no')) if qid.startswith('category_') else 'yes'
                score = self.score
                result['answers'][qid] = {'type': 'choice', 'choice': selected, 'confidence': score,
                    'probabilities': {k: score if k == selected else (1-score)/(len(question['criteria'])-1)
                                      for k in question['criteria']}}
        return result


class TriageTaxonomyTests(GitVaultTestCase):
    def setUp(self):
        super().setUp()
        from second_brain_mcp.vault import Vault
        from second_brain_mcp.triage_config import TriageConfig
        self.vault = Vault(self.root, write_enabled=True, triage_config=TriageConfig(enabled=True, mode='automatic'))
        self.path = 'wiki/recipe.md'
        self.write(self.path, '---\ntitle: Домашние кебабы\ntype: log\nprivacy: personal\ntrust_zone: canonical\n---\nФарш баранины. Запекать в духовке.\n')
        self.git('add', self.path); self.git('commit', '-qm', 'recipe')
        self.profile = {'model': 'jev-1.13.0', 'policy_version': 'jev-project-v2', 'cases': 50,
                        'eligible': 20, 'incorrect_auto': 0, 'valid': True, 'complete': True}

    def decision(self, client=None):
        from second_brain_mcp.triage_evidence import build_triage_bundle
        from second_brain_mcp.triage_policy import classify_bundle
        bundle = build_triage_bundle(self.vault, self.path)
        decision = classify_bundle(client or RecipeFixture(), bundle, reserve_request=lambda *a: True,
                                   settle_request=lambda *a: None, max_requests=100)['decision']
        return bundle, decision

    def validated(self):
        from second_brain_mcp.memory_taxonomy import TAXONOMY_VERSION
        return {**self.profile, 'taxonomy': {'model': 'jev-1.13.0', 'version': TAXONOMY_VERSION,
                'cases': 50, 'eligible': 20, 'incorrect_auto': 0, 'valid': True, 'complete': True}}

    def test_old_role_evaluation_cannot_authorize_new_subject_labels(self):
        from second_brain_mcp.triage_policy import evaluate_eligibility
        bundle, decision = self.decision()
        self.assertIn('category_recipes', bundle['questions'])
        action = next(a for a in evaluate_eligibility(decision, bundle, self.profile)['actions'] if a['action'] == 'taxonomy')
        self.assertFalse(action['eligible'])
        self.assertIn('taxonomy_evaluation_unvalidated', action['reasons'])

    def test_validated_labels_apply_reversibly_preserving_recipe(self):
        from second_brain_mcp.frontmatter import parse_frontmatter, strip_frontmatter
        from second_brain_mcp.triage_store import TriageStore
        from second_brain_mcp.triage_policy import evaluate_eligibility, build_proposals
        from second_brain_mcp.triage_apply import apply_triage_proposals
        original = (self.root/self.path).read_bytes()
        bundle, decision = self.decision()
        store = TriageStore(self.root); store.set_state('validation', self.validated())
        job = store.prepare(bundle, self.git('rev-parse', 'HEAD'))
        store.activate(job['job_id'], self.git('rev-parse', 'HEAD'))
        job = store.lease(now=datetime.now(timezone.utc), worker_id='taxonomy', limit=1)[0]
        proposals = [p for p in build_proposals(job, bundle, decision, evaluate_eligibility(decision, bundle, self.validated())) if p['action'] == 'taxonomy']
        self.assertEqual(len(proposals), 1)
        self.assertTrue(proposals[0]['eligible'])
        ids = store.put_proposals(job['job_id'], job['lease_token'], proposals)
        apply_triage_proposals(self.vault, ids, 'recipe-taxonomy', mode='automatic')
        updated = (self.root/self.path).read_text(); meta = parse_frontmatter(updated)
        self.assertEqual(meta['categories_json'], '["recipes"]')
        self.assertIn('lamb', meta['tags_json']); self.assertIn('kebab', meta['tags_json'])
        self.assertEqual(strip_frontmatter(updated), strip_frontmatter(original.decode()))
        self.vault.undo_memory_operation(operation_id='recipe-taxonomy', undo_id='undo-recipe-taxonomy', reason='test')
        self.assertEqual((self.root/self.path).read_bytes(), original)

    def test_low_confidence_abstention_and_manual_metadata_are_preserved(self):
        from second_brain_mcp.triage_policy import evaluate_eligibility
        for client in (RecipeFixture(score=.74), RecipeFixture(topic='unclear')):
            bundle, decision = self.decision(client)
            self.assertFalse(any(a['eligible'] for a in evaluate_eligibility(decision, bundle, self.validated())['actions'] if a['action'] == 'taxonomy'))
        text = (self.root/self.path).read_text().replace('type: log', 'type: log\ncategories_json: \'["personal"]\'')
        self.write(self.path, text)
        bundle, decision = self.decision()
        self.assertFalse(any(a['eligible'] for a in evaluate_eligibility(decision, bundle, self.validated())['actions'] if a['action'] == 'taxonomy'))

    def test_committed_save_is_labelled_by_queued_worker(self):
        from second_brain_mcp.triage_store import TriageStore
        from second_brain_mcp.triage_worker import TriageWorker
        from second_brain_mcp.frontmatter import parse_frontmatter
        store = TriageStore(self.root); store.set_state('validation', self.validated())
        saved = self.vault.save_memory(title='Кебабы', content='Фарш баранины запекать в духовке.', page_type='log')
        worker = TriageWorker(self.vault, store, RecipeFixture(), self.vault.triage_config)
        worker.run_once()
        meta = parse_frontmatter((self.root/saved['path']).read_text())
        self.assertEqual(meta['categories_json'], '["recipes"]')
        self.assertIn('lamb', meta['tags_json'])
        job = next(j for j in store.jobs() if j['job_id'] == saved['classification']['job_id'])
        self.assertEqual(job['state'], 'completed')

    def test_tags_supported_in_one_passage_survive_absence_in_another(self):
        from second_brain_mcp.triage_policy import evaluate_eligibility
        class PassageFixture(RecipeFixture):
            def evaluate(inner, state, questions):
                result = super().evaluate(state, questions)
                for qid in questions:
                    if qid.startswith('tag_') and 'баранины' not in state['evidence']:
                        result['answers'][qid] = {'type': 'choice', 'choice': 'no', 'confidence': .98,
                                                 'probabilities': {'yes': .01, 'no': .98, 'unclear': .01}}
                return result
        original = (self.root/self.path).read_text()
        self.write(self.path, original + '\nПриготовление блюда. ' * 500)
        bundle, decision = self.decision(PassageFixture())
        self.assertGreater(len(bundle['passages']), 1)
        action = next(a for a in evaluate_eligibility(decision, bundle, self.validated())['actions'] if a['action'] == 'taxonomy')
        self.assertIn('lamb', action['tags'])

    def test_explicit_taxonomy_revision_requeues_only_completed_target(self):
        from second_brain_mcp.triage_save_events import stage_saved_inputs, activate_saved_inputs
        from second_brain_mcp.triage_store import TriageStore
        from second_brain_mcp.triage_worker import TriageWorker
        from second_brain_mcp.memory_taxonomy import TAXONOMY_VERSION
        store=TriageStore(self.root);store.set_state('validation',self.validated())
        worker=TriageWorker(self.vault,store,ChoiceFixture(),self.vault.triage_config)
        saved=self.vault.save_memory(title='Кебабы',content='Фарш баранины запекать в духовке.',page_type='log')
        worker.run_once()
        previous=next(j for j in store.jobs() if j['job_id']==saved['classification']['job_id'])
        self.assertEqual(previous['state'],'completed')
        revision=self.git('rev-parse','HEAD')
        intents=stage_saved_inputs(self.vault,[saved['path']],baseline_rev=revision,classification_revision=TAXONOMY_VERSION)
        queued=activate_saved_inputs(self.vault,intents,{'committed':True,'rev':revision})
        self.assertNotEqual(queued['job_id'],previous['job_id'])
        replay=stage_saved_inputs(self.vault,[saved['path']],baseline_rev=revision,classification_revision=TAXONOMY_VERSION)
        self.assertEqual(replay[0]['job_id'],queued['job_id'])
        worker.client=RecipeFixture();worker.run_once()
        from second_brain_mcp.frontmatter import parse_frontmatter
        self.assertEqual(parse_frontmatter((self.root/saved['path']).read_text())['categories_json'],'["recipes"]')

    def test_independent_categories_survive_disjoint_passages_and_complete_coverage(self):
        from second_brain_mcp.triage_policy import evaluate_eligibility, classify_bundle
        class IndependentFixture(RecipeFixture):
            def evaluate(inner, state, questions):
                inner.topic = 'finance' if 'FINANCE_PASSAGE' in state['evidence'] else 'work'
                return super().evaluate(state, questions)
        self.write(self.path, '---\ntitle: Analyst\ntype: log\nprivacy: personal\ntrust_zone: canonical\n---\nFINANCE_PASSAGE Due diligence. ' + 'Evidence. ' * 600)
        bundle, decision = self.decision(IndependentFixture())
        action = next(a for a in evaluate_eligibility(decision, bundle, self.validated())['actions'] if a['action'] == 'taxonomy')
        self.assertEqual(action['categories'], ['finance', 'work'])
        self.assertTrue(action['eligible'])
        partial = classify_bundle(IndependentFixture(), bundle, reserve_request=lambda *a: True,
                                  settle_request=lambda *a: None, max_requests=1)
        self.assertFalse(partial['complete'])
        self.assertIsNone(partial['decision'])
        self.assertLessEqual(max(len(r['questions']) for r in bundle['requests']), 20)

    def test_question_injected_tag_and_stale_validation_are_rejected(self):
        from second_brain_mcp.triage_policy import evaluate_eligibility
        bundle, decision = self.decision()
        tag_qid = next(q for q in bundle['questions'] if q.startswith('tag_'))
        bundle['questions'][tag_qid]['instructions']['tag'] = 'injected-customer'
        action = next(a for a in evaluate_eligibility(decision, bundle, self.validated())['actions'] if a['action'] == 'taxonomy')
        self.assertFalse(action['eligible'])
        self.assertNotIn('injected-customer', action['tags'])
        validation = self.validated(); validation['taxonomy']['version'] = 'subject-v1-old'
        action = next(a for a in evaluate_eligibility(decision, bundle, validation)['actions'] if a['action'] == 'taxonomy')
        self.assertIn('taxonomy_evaluation_unvalidated', action['reasons'])

    def test_ideas_fallback_is_removed_from_wiki_actions_with_specific_subject(self):
        from second_brain_mcp.triage_policy import evaluate_eligibility
        bundle, decision = self.decision()
        decision['answers']['category_ideas'] = dict(decision['answers']['category_recipes'])
        action = next(a for a in evaluate_eligibility(decision, bundle, self.validated())['actions'] if a['action'] == 'taxonomy')
        self.assertEqual(action['categories'], ['recipes'])

    def test_profile_missing_explicit_complete_coverage_cannot_authorize_subjects(self):
        from second_brain_mcp.triage_policy import evaluate_eligibility
        bundle,decision=self.decision();profile=self.validated();del profile['taxonomy']['complete']
        action=next(a for a in evaluate_eligibility(decision,bundle,profile)['actions'] if a['action']=='taxonomy')
        self.assertFalse(action['eligible']);self.assertIn('taxonomy_evaluation_unvalidated',action['reasons'])
