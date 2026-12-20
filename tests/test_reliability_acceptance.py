"""Independent integration challenges across retention, updates and recall."""
from triage_test_support import GitVaultTestCase
from second_brain_mcp.vault import Vault
from second_brain_mcp.frontmatter import parse_frontmatter


class ReliabilityAcceptanceTests(GitVaultTestCase):
    def test_conflicting_assistant_reports_remain_reports_after_restart(self):
        originals = []
        for statement in ('open', 'closed'):
            receipt = self.vault.capture_memory(
                content=f'The Zephyr intake was {statement}; this is an unverified report.',
                purpose='record', speaker='Analysis assistant', speaker_role='assistant',
                scope='facility:zephyr')
            self.assertFalse(receipt['review_required'])
            originals.append(receipt['path'])
        vault = Vault(self.root, write_enabled=True)
        recalled = vault.recall_context('Zephyr intake', scope='facility:zephyr')
        reports = recalled['attributed_context']
        self.assertEqual({r['path'] for r in reports}, set(originals))
        for report in reports:
            self.assertFalse(report['verified'])
            self.assertFalse(report['eligible_for_verification'])
            self.assertEqual(report['provenance']['speaker_role'], 'assistant')
        self.assertFalse(recalled['attributed_context_status']['comparison_performed'])
        self.assertEqual(vault.triage_status()['pending_verification'], 0)
        self.assertEqual(vault.triage_status()['review_inventory']['unresolved_inbox_entries'], 0)

    def test_recording_quoted_request_does_not_create_work_but_explicit_review_does(self):
        self.vault.capture_memory(content='A vendor wrote: please repair the cobalt pump.',
                                  purpose='record', speaker_role='external')
        self.assertEqual(self.vault.triage_status()['review_inventory']['unresolved_inbox_entries'], 0)
        result = self.vault.capture_memory(content='Review whether the cobalt report is supported.',
                                           purpose='request_review', speaker_role='owner')
        self.assertTrue(result['review_required'])
        self.assertEqual(self.vault.triage_status()['review_inventory']['unresolved_inbox_entries'], 1)

    def test_updating_source_does_not_turn_it_into_canonical_recall(self):
        path = 'wiki/sources/report.md'
        self.write(path, '---\ntitle: Fern anomaly report\ntype: source\nstatus: draft\n'
                   'trust_zone: untrusted\nprivacy: personal\nconfidence: low\n'
                   'speaker: External observer\nspeaker_role: external\nscope: fern\n'
                   'observed_at: \n---\nFern anomaly cause remains unknown.\n')
        self.git('add', '.'); self.git('commit', '-qm', 'source report')
        receipt = self.vault.update_memory(operation_id='clarify-fern', previous_paths=[path],
            expected_hashes={path:self.hash(path)}, title='Fern anomaly clarification',
            content='Fern anomaly remains unresolved; the earlier report did not establish its cause.',
            reason='Preserve uncertainty', scope='fern', effective_at='2026-10-24')
        metadata = parse_frontmatter((self.root / receipt['path']).read_text())
        self.assertEqual(metadata['speaker_role'], 'external')
        self.assertEqual(metadata['trust_zone'], 'untrusted')
        self.assertEqual(metadata['status'], 'draft')
        recalled = Vault(self.root).recall_context('Fern anomaly', scope='fern', as_of='2026-10-25')
        self.assertNotIn(receipt['path'], [r['path'] for r in recalled['recommended_context']])
        sources = recalled['attributed_source_context']
        self.assertEqual([r['path'] for r in sources], [receipt['path']])
        self.assertFalse(sources[0]['verified'])
