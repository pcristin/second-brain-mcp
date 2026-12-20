import os
import tempfile
import unittest
from pathlib import Path


class StorageHelpersTests(unittest.TestCase):
    def test_links_accept_all_canonical_spellings(self):
        from second_brain_mcp.memory_paths import wikilink_targets
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);page=root/'wiki/projects/one.md';page.parent.mkdir(parents=True)
            page.write_text('# One\n')
            targets=wikilink_targets(root,[page])
            for name in ['projects/one','projects/one.md','wiki/projects/one','wiki/projects/one.md','one']:
                self.assertEqual(targets[name],'wiki/projects/one.md')

    def test_compaction_preserves_different_versions_and_is_idempotent(self):
        from second_brain_mcp.storage_reviews import compact_reviews
        block='## Item\n\n- Review ID: aaaaaaaaaaaaaaaa\n- Status: resolved\n- Context: original evidence\n'
        unresolved='## Pending\n\n- Status: unresolved\n- Context: retain\n'
        archived='## Receipt\n\n- Review ID: aaaaaaaaaaaaaaaa\n- Resolution: different receipt\n'
        inbox,archive,stats=compact_reviews('# Inbox\n\n'+block+unresolved,'# Resolved\n\n'+archived)
        self.assertNotIn(block,inbox);self.assertIn(unresolved,inbox)
        self.assertIn(block,archive);self.assertIn(archived,archive)
        self.assertEqual(stats['moved'],1)
        self.assertEqual(compact_reviews(inbox,archive)[:2],(inbox,archive))

    def test_hardlink_dedup_preserves_every_path_and_hash(self):
        from second_brain_mcp.storage_history import deduplicate_history
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)
            paths=[root/'raw/memory-operations'/str(i)/'before.bin' for i in range(3)]
            for p in paths:p.parent.mkdir(parents=True);p.write_bytes(b'same'*10000);p.chmod(0o600)
            result=deduplicate_history(root)
            self.assertEqual(result['linked'],2)
            self.assertEqual(len({p.stat().st_ino for p in paths}),1)
            for p in paths:self.assertEqual(p.read_bytes(),b'same'*10000)
            self.assertEqual(deduplicate_history(root)['linked'],0)
            paths[0].unlink();self.assertEqual(paths[1].read_bytes(),b'same'*10000)

    def test_project_reference_is_an_inbound_link(self):
        from second_brain_mcp.memory_paths import project_reference_targets
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);folder=root/'wiki';folder.mkdir()
            definition=folder/'project.md';definition.write_text('---\ntitle: Project\nentity_kind: project_definition\nproject_id: abc\n---\n')
            from second_brain_mcp.frontmatter import yaml_scalar
            member=folder/'member.md';member.write_text('---\ntitle: Member\nproject_memberships_json: '+yaml_scalar('[{"project_id":"abc","citations":[]}]')+'\n---\n')
            self.assertEqual(project_reference_targets(root,[definition,member])['wiki/member.md'],['wiki/project.md'])
