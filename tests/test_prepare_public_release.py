"""Exercise release preparation with a tiny local application history."""
from __future__ import annotations

from contextlib import redirect_stderr, redirect_stdout
from hashlib import sha256
from io import StringIO
import json
import os
from pathlib import Path
import subprocess
import tarfile
import tempfile
import unittest
from unittest.mock import patch

from scripts import prepare_public_release as release
from scripts.verify_release_candidate import DEFAULT_GATES


PRIOR = "a" * 40
VERSION = "0.9.0"
ARCHIVE = f"second-brain-mcp-{VERSION}.tar.gz"


class PublicReleaseTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, {
            "HOME": str(self.home), "XDG_CONFIG_HOME": str(self.home / "config"),
            "GIT_CONFIG_GLOBAL": str(self.home / "gitconfig"), "GIT_CONFIG_NOSYSTEM": "1",
        }))
        self.root = self.home / "repo"
        self.root.mkdir()
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.name", "Release fixture")
        self.git("config", "user.email", "fixture@example.invalid")
        self.write("pyproject.toml", '[project]\nname = "second-brain-mcp"\nversion = "0.9.0"\n')
        self.write("CHANGELOG.md", "# Changes\n\n## Unreleased\n\nCheck both sources.\n\n## Older version\n\nEarlier.\n")
        self.write(".gitignore", "/wiki/\n.env*\n*.db\n")
        self.write("README.md", "Moon garden\n")
        self.write("scripts/demo.py", "#!/usr/bin/env python3\n").chmod(0o755)
        self.write("docs/field notes.md", "Garden.\n")
        self.commit()
        self.write(".env", "ignored local settings")
        self.write("wiki/private.md", "ignored vault data")
        self.out = self.home / "release"

    def git(self, *args):
        return subprocess.run(["git", *args], cwd=self.root, capture_output=True, check=True).stdout

    def write(self, path, value):
        dest = self.root / path
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(value)
        return dest

    def commit(self):
        self.git("add", "-A")
        self.git("commit", "-m", "Synthetic example")
        self.sha = self.git("rev-parse", "HEAD").decode().strip()

    def gate_report(self):
        report = {
            "commit": self.sha, "passed": True, "temporary_export_removed": True, "failed_phase": "",
            "duration_ms": 900,
            "gates": [
                {"name": g.name, "passed": True, "exit_code": 0, "timed_out": False, "duration_ms": 1,
                 "stdout": "discard test output", "stderr": "discard local paths"}
                for g in DEFAULT_GATES
            ],
        }
        by_name = {gate["name"]: gate for gate in report["gates"]}
        by_name["unit_tests"]["stderr"] = "discard local paths\nRan 42 tests in 1.234s\n\nOK\n"
        by_name["retrieval_regression"]["stdout"] = json.dumps({
            "passed": True, "answerable": 100, "complete_pages": 83, "complete_excerpts": 83,
            "negative_hits": 20, "negative_questions": 20, "observed": "discard raw output",
        })
        return report

    def prepare(self, out=None):
        with patch.object(release, "verify_release_candidate", return_value=self.gate_report()) as checks, \
                patch.object(release, "rehearse", return_value=PRIOR) as rehearsal:
            release.prepare(self.root, self.sha, out or self.out)
            checks.assert_called_once_with(self.root, revision=self.sha)
            rehearsal.assert_called_once_with(self.root, self.sha)

    def test_private_candidate_contains_only_the_committed_application_in_public_files(self):
        before = self.git("show-ref")
        self.prepare()
        self.assertEqual(before, self.git("show-ref"))
        self.assertFalse(self.git("status", "--porcelain"))
        self.assertEqual({f.name for f in self.out.iterdir()}, {"REVIEW.md", "checks.json", "public"})
        for path in [self.out, *self.out.rglob("*")]:
            self.assertEqual(path.stat().st_mode & 0o777, 0o700 if path.is_dir() else 0o600)
        public = self.out / "public"
        self.assertEqual({f.name for f in public.iterdir()}, {ARCHIVE, "RELEASE.md", "SHA256SUMS"})
        sums = (public / "SHA256SUMS").read_text().splitlines()
        self.assertCountEqual(sums, [f"{sha256((public / name).read_bytes()).hexdigest()}  {name}"
                                     for name in (ARCHIVE, "RELEASE.md")])
        with tarfile.open(public / ARCHIVE) as archive:
            self.assertEqual(archive.pax_headers["comment"], self.sha)
            files = {m.name: m for m in archive if not m.isdir()}
            prefix = f"second-brain-mcp-{VERSION}/"
            self.assertEqual(set(files), {prefix + n for n in self.git("ls-files").decode().splitlines()})
            self.assertEqual(files[prefix + "scripts/demo.py"].mode, 0o755)
            self.assertEqual(archive.extractfile(prefix + "docs/field notes.md").read(), b"Garden.\n")
        review = (self.out / "REVIEW.md").read_text()
        notes = (public / "RELEASE.md").read_text()
        for text in (notes, review):
            self.assertIn(self.sha, text)
            self.assertIn("v0.9.0", text)
        self.assertIn("Check both sources.", notes)
        self.assertIn(f"/blob/{self.sha}/benchmarks/retrieval/README.md)", notes)
        self.assertNotIn("Earlier.", notes)
        self.assertNotIn("checks.json", notes)
        self.assertIn("approval", review.lower())
        raw = (self.out / "checks.json").read_text()
        self.assertNotIn("discard", raw)
        self.assertNotIn(str(self.root), raw)
        evidence = json.loads(raw)
        self.assertEqual(evidence["commit"], self.sha)
        self.assertEqual(evidence["upgrade_from"], PRIOR)
        self.assertTrue(evidence["temporary_export_removed"])
        self.assertEqual(evidence["duration_ms"], 900)
        self.assertEqual([g["name"] for g in evidence["gates"]], [g.name for g in DEFAULT_GATES])
        gates = {g["name"]: g for g in evidence["gates"]}
        self.assertEqual(gates["unit_tests"]["tests"], 42)
        self.assertEqual(gates["retrieval_regression"]["complete_excerpts"], 83)

    def test_rebuild_is_identical_and_retry_never_overwrites_an_existing_draft(self):
        self.prepare()
        second = self.home / "second"
        self.git("config", "tar.umask", "0077")
        self.write(".env", "different ignored settings")
        self.prepare(second)
        for file in (self.out / "public").iterdir():
            self.assertEqual(file.read_bytes(), (second / "public" / file.name).read_bytes())
        retained = self.out / "REVIEW.md"
        retained.write_text("Reviewed locally")
        with self.assertRaises(release.CandidateError):
            self.prepare()
        self.assertEqual(retained.read_text(), "Reviewed locally")

    def test_destination_inside_checkout_or_existing_symlink_stops_before_verification(self):
        (self.home / "link").symlink_to(self.root, target_is_directory=True)
        (self.home / "dangling").symlink_to(self.home / "missing")
        for path in (self.root / "build", self.home / "link/ignored", self.home / "dangling"):
            with self.subTest(path=path.name), patch.object(release, "verify_release_candidate") as verify:
                with self.assertRaises(release.CandidateError):
                    release.prepare(self.root, self.sha, path)
                verify.assert_not_called()
        self.assertFalse((self.home / "missing").exists())

    def test_only_clean_checked_out_full_revision_can_be_prepared(self):
        for value in ("main", "HEAD", self.sha[:12], PRIOR):
            with self.subTest(value=value), self.assertRaises(release.CandidateError):
                release.prepare(self.root, value, self.out)
        self.write("README.md", "Changed after review")
        with self.assertRaises(release.CandidateError):
            self.prepare()
        self.assertFalse(self.out.exists())

    def test_concurrent_retry_preserves_winner_and_interruption_leaves_no_partial_files(self):
        def another_run(root, revision):
            self.out.mkdir()
            (self.out / "notes").write_text("Review in progress")
            return self.gate_report()
        with patch.object(release, "verify_release_candidate", side_effect=another_run), \
                patch.object(release, "rehearse", return_value=PRIOR), self.assertRaises(FileExistsError):
            release.prepare(self.root, self.sha, self.out)
        self.assertEqual((self.out / "notes").read_text(), "Review in progress")
        self.assertFalse((self.out / "public").exists())
        other = self.home / "interrupted"
        with patch.object(Path, "rename", side_effect=OSError), self.assertRaises(OSError):
            self.prepare(other)
        self.assertEqual(list(other.iterdir()), [])
        self.assertEqual(set(self.home.iterdir()), {other, self.out, self.root})

    def test_moving_head_during_verification_invalidates_the_draft(self):
        def moved(root, revision):
            self.write("README.md", "A different commit")
            self.commit()
            return PRIOR
        with patch.object(release, "verify_release_candidate", return_value=self.gate_report()), \
                patch.object(release, "rehearse", side_effect=moved), self.assertRaises(release.CandidateError):
            release.prepare(self.root, self.sha, self.out)
        self.assertFalse(self.out.exists())

    def test_no_fallback_to_older_notes(self):
        for contents in ("# Changes\n", "# Changes\n\n## Unreleased\n## Old\n\nOld notes.\n",
                         "## Unreleased\n\n## Previous\nOld notes.\n", "## Unreleased\nA\n## Unreleased\nB\n"):
            self.write("CHANGELOG.md", contents)
            self.commit()
            with self.subTest(contents=contents), self.assertRaises(release.CandidateError):
                self.prepare()
            self.assertFalse(self.out.exists())

    def test_local_version_edit_requires_a_new_commit(self):
        self.write("pyproject.toml", '[project]\nname = "second-brain-mcp"\nversion = "9.9.9"\n')
        with self.assertRaises(release.CandidateError):
            self.prepare()
        self.assertFalse(self.out.exists())

    def test_committed_version_drives_archive_name_notes_and_review(self):
        self.write("pyproject.toml", '[project]\nname = "second-brain-mcp"\nversion = "9.8.7"\n')
        self.commit()
        self.prepare()
        public = self.out / "public"
        self.assertTrue((public / "second-brain-mcp-9.8.7.tar.gz").is_file())
        self.assertIn("v9.8.7", (public / "RELEASE.md").read_text())
        self.assertIn("v9.8.7", (self.out / "REVIEW.md").read_text())
        self.assertEqual(json.loads((self.out / "checks.json").read_bytes())["proposed_tag"], "v9.8.7")

    def test_invalid_committed_version_blocks_the_draft(self):
        self.write("pyproject.toml", '[project]\nname = "second-brain-mcp"\nversion = "invalid"\n')
        self.commit()
        with self.assertRaisesRegex(release.CandidateError, "version"):
            self.prepare()
        self.assertFalse(self.out.exists())

    def test_no_release_files_survive_a_failed_rehearsal_or_failed_gates(self):
        with patch.object(release, "verify_release_candidate") as verify, \
                patch.object(release, "rehearse", side_effect=release.CandidateError("stopped")), \
                self.assertRaises(release.CandidateError):
            release.prepare(self.root, self.sha, self.out)
        verify.assert_not_called()
        self.assertEqual(list(self.home.iterdir()), [self.root])
        with patch.object(release, "verify_release_candidate", return_value=dict(self.gate_report(), gates=[])), \
                patch.object(release, "rehearse", return_value=PRIOR), self.assertRaises(release.CandidateError):
            release.prepare(self.root, self.sha, self.out)
        self.assertEqual(list(self.home.iterdir()), [self.root])

    def test_bad_evidence_stops_preparation(self):
        good = self.gate_report()
        failures = [
            dict(good, passed=False), dict(good, commit=PRIOR), dict(good, temporary_export_removed=False),
            dict(good, gates=good["gates"][:-1]), dict(good, gates=good["gates"][1:] + good["gates"][1:2]),
        ]
        for bad in ({"passed": False}, {"timed_out": True}, {"exit_code": 1}):
            failures.append(dict(good, gates=[good["gates"][0] | bad, *good["gates"][1:]]))
        for name, bad in (("unit_tests", {"stderr": "Ran 0 tests in 0.001s"}),
                          ("retrieval_regression", {"stdout": '{"passed": false}'})):
            report = self.gate_report()
            next(g for g in report["gates"] if g["name"] == name).update(bad)
            failures.append(report)
        for report in failures:
            with patch.object(release, "verify_release_candidate", return_value=report), \
                    patch.object(release, "rehearse", return_value=PRIOR), self.assertRaises(release.CandidateError):
                release.prepare(self.root, self.sha, self.out)
            self.assertFalse(self.out.exists())

    def test_tracked_file_matching_per_checkout_exclude_stops_release(self):
        (self.root / ".git/info/exclude").write_text("/docs/field notes.md\n")
        with self.assertRaisesRegex(release.CandidateError, "ignored"):
            self.prepare()
        self.assertFalse(self.out.exists())

    def test_tracked_file_matching_global_exclude_stops_release(self):
        ignore = self.home / "excludes"
        ignore.write_text("/docs/field notes.md\n")
        self.git("config", "--file", str(self.home / "gitconfig"), "core.excludesFile", str(ignore))
        with self.assertRaisesRegex(release.CandidateError, "ignored"):
            self.prepare()
        self.assertFalse(self.out.exists())

    def test_hidden_local_paths_and_links_cannot_enter_the_bundle(self):
        for path in ("wiki/private.md", ".env", "docs/settings.db"):
            self.git("add", "--force", str(self.write(path, "synthetic")))
            self.commit()
            with self.subTest(path=path), self.assertRaises(release.CandidateError):
                self.prepare()
            self.git("rm", "--cached", path)
            self.git("commit", "-m", "Untrack fixture")
        (self.root / "docs/link").symlink_to("field notes.md")
        self.commit()
        with self.assertRaises(release.CandidateError):
            self.prepare()
        self.assertFalse(self.out.exists())

    def test_git_export_rules_cannot_drop_or_rewrite_a_file(self):
        for pattern in ("README.md export-ignore", "README.md export-subst"):
            self.write("README.md", "Example $Format:%h$\n")
            (self.root / ".git/info/attributes").write_text(pattern + "\n")
            if pattern.endswith("ignore"):
                self.commit()
            with self.subTest(pattern=pattern), self.assertRaises(release.CandidateError):
                self.prepare()
        self.assertFalse(self.out.exists())

    def test_rehearsal_requires_isolation_success_and_exact_target(self):
        result = subprocess.CompletedProcess([], 0, f"Rehearsing {PRIOR} -> {self.sha}\n"
                                             "Later changes remain on the upgraded copy only.\n", "")
        with patch.object(release.subprocess, "run", return_value=result) as run:
            self.assertEqual(release.rehearse(self.root, self.sha), PRIOR)
            self.assertEqual(run.call_args.args[0][:4], ["unshare", "--user", "--map-root-user", "--net"])
            self.assertNotIn("SECOND_BRAIN_ROOT", run.call_args.kwargs["env"])
            for text in ("", result.stdout.splitlines()[0], result.stdout.replace(self.sha, PRIOR)):
                run.return_value = subprocess.CompletedProcess([], 0, text, "")
                with self.assertRaises(release.CandidateError):
                    release.rehearse(self.root, self.sha)
            run.return_value = subprocess.CompletedProcess([], 1, result.stdout, "")
            with self.assertRaises(release.CandidateError):
                release.rehearse(self.root, self.sha)

    def test_cli_reports_failure_without_reprinting_private_logs(self):
        with patch.object(release, "prepare", side_effect=OSError("private fixture path")), \
                redirect_stderr(StringIO()) as err, redirect_stdout(StringIO()) as out:
            self.assertEqual(release.main(["--revision", self.sha, "--out", str(self.out)]), 1)
        self.assertNotIn("private fixture path", out.getvalue() + err.getvalue())
        self.assertEqual(out.getvalue(), "")
