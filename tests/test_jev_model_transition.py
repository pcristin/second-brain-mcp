"""A model upgrade must invalidate old judgments, not relabel them."""
import os
from dataclasses import replace
from unittest.mock import patch
from triage_test_support import GitVaultTestCase
from second_brain_mcp.vault import Vault
from second_brain_mcp.triage_config import TriageConfig
from second_brain_mcp.triage_evidence import build_triage_bundle
from second_brain_mcp.triage_policy import evaluate_eligibility
from second_brain_mcp.read_verification import verify
from second_brain_mcp.project_state import indexed_verification
from test_read_verification import ChoiceClient


class ModelTransitionTests(GitVaultTestCase):
    def setUp(self):
        super().setUp()
        self.write('wiki/note.md', '---\ntitle: Policy\nprivacy: personal\ntype: decision\n---\nRetain records for thirty days.\n')
        self.config = TriageConfig(enabled=True, credential_fingerprint='old')
        self.client = ChoiceClient()
        self.vault = Vault(self.root, triage_config=self.config, typesafe_client=self.client)
        env = patch.dict(os.environ, {'SECOND_BRAIN_JEV_READ_VERIFICATION':'1'})
        env.start(); self.addCleanup(env.stop)

    def upgrade(self):
        object.__setattr__(self.vault, 'triage_config', replace(self.config, model='jev-1.14.0', credential_fingerprint='new'))

    def test_bundle_and_passage_identity_follow_configured_model(self):
        before = build_triage_bundle(self.vault, 'wiki/note.md')
        self.upgrade()
        after = build_triage_bundle(self.vault, 'wiki/note.md')
        self.assertEqual(after['model'], 'jev-1.14.0')
        self.assertEqual(before['source_hashes'], after['source_hashes'])
        self.assertNotEqual(before['requests'][0]['request_key'], after['requests'][0]['request_key'])

    def test_old_read_cache_and_wrong_model_response_cannot_pass(self):
        args = dict(query='What is the retention policy?', evidence_paths=['wiki/note.md'],
                    claims=[{'text':'Retain records for thirty days.', 'citation_paths':['wiki/note.md']}])
        self.assertTrue(verify(self.vault, **args)['claims'][0]['usable'])
        self.upgrade()
        pending = verify(self.vault, **args, allow_provider=False)
        self.assertEqual(pending['model'], 'jev-1.14.0')
        self.assertEqual(pending['status'], 'unchecked')
        self.assertFalse(pending['claims'][0]['usable'])
        rejected = verify(self.vault, **args)
        self.assertEqual(len(self.client.calls), 2)
        self.assertFalse(rejected['claims'][0]['usable'])
        self.assertEqual(rejected['model'], 'jev-1.14.0')

    def test_project_cache_identity_changes_but_evidence_does_not(self):
        args = dict(query='Policy?', as_of='2026-10-20', paths=['wiki/note.md'],
                    claims=[{'text':'Retain records for thirty days.', 'citation_paths':['wiki/note.md']}])
        before = indexed_verification(self.vault, **args)
        self.upgrade()
        after = indexed_verification(self.vault, **args)
        self.assertNotEqual(before['request_sha256'], after['request_sha256'])
        self.assertEqual(after['model'], 'jev-1.14.0')
        self.assertFalse(after['claims'][0]['usable'])
        self.assertEqual(before['coverage'], after['coverage'])

    def test_old_validation_profile_cannot_authorize_new_model_actions(self):
        from second_brain_mcp.triage_policy import classify_bundle
        from test_triage_policy import ChoiceFixture
        class NewModelClient(ChoiceFixture):
            def evaluate(self, state, questions):
                return {**super().evaluate(state, questions), 'model':'jev-1.14.0'}
        self.upgrade()
        bundle = build_triage_bundle(self.vault, 'wiki/note.md')
        decision = classify_bundle(NewModelClient(), bundle, reserve_request=lambda *a:True,
                                   settle_request=lambda *a:None, max_requests=100)['decision']
        old = dict(valid=True, model='jev-1.13.0', policy_version='jev-project-v2',
                   cases=50, eligible=20, incorrect_auto=0)
        rejected = evaluate_eligibility(decision, bundle, old)
        self.assertFalse(any(a['eligible'] for a in rejected['actions']))
        self.assertIn('evaluation_unvalidated', rejected['actions'][0]['reasons'])
        new = evaluate_eligibility(decision, bundle, {**old, 'model':'jev-1.14.0'})
        self.assertTrue(new['actions'][0]['eligible'])
        mismatched = evaluate_eligibility({**decision, 'model':'jev-1.13.0'}, bundle, old)
        self.assertFalse(any(a['eligible'] for a in mismatched['actions']))
        self.assertIn('stale_policy', mismatched['reasons'])

    def test_model_allowlist_is_explicit_and_fingerprinted(self):
        fingerprints = []
        for model in ('jev-1.13.0', 'jev-1.14.0', 'jev-preview', 'jev-1.15.0'):
            with patch.dict(os.environ, {'SECOND_BRAIN_TRIAGE_MODEL':model,
                       'SECOND_BRAIN_TRIAGE_ENABLED':'1','TYPESAFE_API_KEY':'test'}):
                config = TriageConfig.from_environment()
            self.assertEqual(config.enabled, model in {'jev-1.13.0','jev-1.14.0'})
            fingerprints.append(config.credential_fingerprint)
        self.assertNotEqual(fingerprints[0], fingerprints[1])

    def test_worker_entrypoint_uses_configured_model_on_startup(self):
        from scripts import run_triage_worker as entry
        self.upgrade()
        with patch.object(entry, 'load_env_file'), patch.object(entry, 'Vault', return_value=self.vault), \
                patch.object(entry, 'TriageStore'), patch.object(entry, 'TypeSafeHttpClient') as client, \
                patch.object(entry, 'TriageWorker') as worker:
            worker.return_value.run_once.return_value = {'state':'idle'}
            self.assertEqual(entry.main(['--once']), 0)
            client.assert_called_once_with(model='jev-1.14.0')
