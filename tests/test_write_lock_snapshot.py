"""Compatibility of the file-version scan used during canonical writes."""
import os
from pathlib import Path
import tempfile
import unittest

from second_brain_mcp.memory_operation_validation import validate_page_content
from second_brain_mcp.triage_snapshot import wiki_metadata


class WriteLockSnapshotTests(unittest.TestCase):
    def test_out_of_band_replacement_and_links_in_warm_snapshot(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            self.assertEqual(wiki_metadata(root), {})
            folder = root / "wiki/topic"
            folder.mkdir(parents=True)
            page = folder / "first.md"
            page.write_text("---\ntitle: Alpha\n---\nBody")
            key = "wiki/topic/first.md"
            first = wiki_metadata(root)[key]
            replacement = root / "next"
            replacement.write_text("---\ntitle: Bravo\n---\nBody")
            os.utime(replacement, ns=(page.stat().st_atime_ns, page.stat().st_mtime_ns))
            replacement.replace(page)
            updated = wiki_metadata(root)[key]
            self.assertNotEqual(first["sha256"], updated["sha256"])
            self.assertEqual(updated["metadata"]["title"], "Bravo")
            outside = root / "outside"
            folder.rename(outside)
            folder.symlink_to(outside, target_is_directory=True)
            (root / "wiki/linked.md").symlink_to(outside / "first.md")
            self.assertEqual(wiki_metadata(root), {})
            folder.unlink()
            outside.rename(folder)
            self.assertEqual(wiki_metadata(root)[key]["sha256"], updated["sha256"])
            real_wiki = root / "moved-wiki"
            (root / "wiki").rename(real_wiki)
            (root / "wiki").symlink_to(real_wiki, target_is_directory=True)
            self.assertEqual(wiki_metadata(root), {})

    def test_large_benign_page_skips_assignment_scan(self):
        from unittest.mock import patch
        from second_brain_mcp.sensitive_material import ASSIGNMENT_RE, SENSITIVE_RE
        text = 'Task-assignments list password and token fields in the handbook.\n' * 180
        with patch.object(ASSIGNMENT_RE, 'search', wraps=ASSIGNMENT_RE.search) as scan:
            self.assertIsNone(SENSITIVE_RE.search(text))
            self.assertEqual(scan.call_count, 0)

    def test_large_page_matches_exact_screening_policy(self):
        from second_brain_mcp.sensitive_material import ASSIGNMENT_RE, PRIVATE_KEY_RE, TOKEN_RE, SENSITIVE_RE
        left = 'Ordinary task-index heading.\n' * 180
        for value in (
            'password="dummy"', 'api-key = "fixture-not-placeholder"', "'authToken'\u2003: value",
            'api_Key = synthetic', 'pAſſword: fixture', 'toKen="fixture"',
            'aKıa' + '0' * 16, 'aKİa' + 'A' * 16, 'ſK-' + 'x' * 20,
            'sk-' + 'x' * 20, 'task-' + 'x' * 20, 'éSK-' + 'a' * 20,
            'BeGiN PRIVATE KEY', 'BEGIN PRıVATE KEy', 'delete token: parameter from output',
            'password: example\nsk-' + 'a' * 20, 'SK-' + 'z' * 21 + '\npassword: fixture',
        ):
            text = left + value + '\nFinal text.'
            with self.subTest(value=value):
                matches = (p.search(text) for p in (PRIVATE_KEY_RE, TOKEN_RE, ASSIGNMENT_RE))
                expected = min((m for m in matches if m), key=lambda m: m.start(), default=None)
                observed = SENSITIVE_RE.search(text)
                self.assertEqual(observed.span() if observed else None, expected.span() if expected else None)

    def test_full_shared_page_still_screened(self):
        path = "wiki/log.md"
        for value in ("api_key=real_fixture_value", "sk-" + "x" * 32,
                      "-----BEGIN PRIVATE KEY-----"):
            with self.subTest(value=value):
                with self.assertRaisesRegex(ValueError, "sensitive material"):
                    validate_page_content(path, ("# Log\n" + value + "\nSafe append.").encode())
        validate_page_content(path, b"# Log\napi_key=example\nSafe append.")
