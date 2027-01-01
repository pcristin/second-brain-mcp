from __future__ import annotations

import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

from scripts.verify_release_candidate import (
    Gate,
    export_commit,
    resolve_commit,
    verify_release_candidate,
)


class ReleaseIntegrityTests(unittest.TestCase):
    def make_repo(self) -> Path:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        subprocess.run(
            ["git", "init", "-b", "main"],
            cwd=root,
            check=True,
            capture_output=True,
        )
        subprocess.run(
            ["git", "config", "user.email", "tests@example.invalid"],
            cwd=root,
            check=True,
        )
        subprocess.run(
            ["git", "config", "user.name", "Release Tests"],
            cwd=root,
            check=True,
        )
        (root / "tracked.txt").write_text("committed\n", encoding="utf-8")
        subprocess.run(["git", "add", "tracked.txt"], cwd=root, check=True)
        subprocess.run(
            ["git", "commit", "-m", "fixture"],
            cwd=root,
            check=True,
            capture_output=True,
        )
        return root

    def test_export_uses_committed_content_and_excludes_untracked_files(
        self,
    ) -> None:
        root = self.make_repo()
        (root / "tracked.txt").write_text("dirty\n", encoding="utf-8")
        (root / "untracked.txt").write_text("not released\n", encoding="utf-8")
        destination = root / "candidate"

        commit = resolve_commit(root, "HEAD")
        export_commit(root, commit, destination)

        self.assertEqual(
            (destination / "tracked.txt").read_text(encoding="utf-8"),
            "committed\n",
        )
        self.assertFalse((destination / "untracked.txt").exists())
        self.assertEqual(len(commit), 40)

    def test_export_writes_exact_tracked_file_manifest(self) -> None:
        root = self.make_repo()
        (root / "untracked.py").write_text(
            "print('not released')\n",
            encoding="utf-8",
        )
        destination = root / "candidate"

        export_commit(root, resolve_commit(root, "HEAD"), destination)

        manifest = json.loads(
            (destination / ".release-tracked-files.json").read_text(
                encoding="utf-8"
            )
        )
        self.assertIn("tracked.txt", manifest)
        self.assertNotIn("untracked.py", manifest)

    def test_export_memory_does_not_scale_with_archive_payload(self):
        import tracemalloc
        root=self.make_repo()
        size=8*1024*1024
        with (root/'large.bin').open('wb') as handle:
            for _ in range(128):handle.write(b'x'*65536)
        subprocess.run(['git','add','large.bin'],cwd=root,check=True)
        subprocess.run(['git','commit','-m','large fixture'],cwd=root,check=True,capture_output=True)
        destination=root/'candidate'
        tracemalloc.start()
        try:
            export_commit(root,resolve_commit(root,'HEAD'),destination)
            _,peak=tracemalloc.get_traced_memory()
        finally:tracemalloc.stop()
        self.assertEqual((destination/'large.bin').stat().st_size,size)
        self.assertLess(peak,4*1024*1024)

    def commit_scripts(self, root: Path) -> None:
        (root / "pass_gate.py").write_text(
            "import json, os\n"
            "print(json.dumps({'bytecode': "
            "os.getenv('PYTHONDONTWRITEBYTECODE'), "
            "'secret': os.getenv('OPENAI_API_KEY')}))\n",
            encoding="utf-8",
        )
        (root / "fail_gate.py").write_text(
            "import sys\n"
            "print('gate failed', file=sys.stderr)\n"
            "raise SystemExit(7)\n",
            encoding="utf-8",
        )
        (root / "never_gate.py").write_text(
            "from pathlib import Path\n"
            "Path('never-ran').write_text('bad')\n",
            encoding="utf-8",
        )
        subprocess.run(["git", "add", "."], cwd=root, check=True)
        subprocess.run(
            ["git", "commit", "-m", "gates"],
            cwd=root,
            check=True,
            capture_output=True,
        )

    def test_verifier_stops_on_first_failed_gate_and_removes_export(
        self,
    ) -> None:
        root = self.make_repo()
        self.commit_scripts(root)
        temp_parent = root / "verification-temp"
        temp_parent.mkdir()

        report = verify_release_candidate(
            root,
            gates=(
                Gate("fail", (sys.executable, "fail_gate.py")),
                Gate("never", (sys.executable, "never_gate.py")),
            ),
            temp_parent=temp_parent,
        )

        self.assertFalse(report["passed"])
        self.assertEqual(report["failed_phase"], "fail")
        self.assertEqual(
            [gate["name"] for gate in report["gates"]],
            ["fail"],
        )
        self.assertEqual(report["gates"][0]["exit_code"], 7)
        self.assertIn("gate failed", report["gates"][0]["stderr"])
        self.assertTrue(report["temporary_export_removed"])
        self.assertEqual(list(temp_parent.iterdir()), [])

    def test_verifier_passes_safe_environment_without_secret_values(
        self,
    ) -> None:
        root = self.make_repo()
        self.commit_scripts(root)
        with unittest.mock.patch.dict(
            os.environ,
            {"OPENAI_API_KEY": "must-not-pass"},
        ):
            report = verify_release_candidate(
                root,
                gates=(Gate("pass", (sys.executable, "pass_gate.py")),),
            )

        payload = json.loads(report["gates"][0]["stdout"])
        self.assertTrue(report["passed"])
        self.assertEqual(payload["bytecode"], "1")
        self.assertIsNone(payload["secret"])

    def test_invalid_revision_reports_resolution_failure(self) -> None:
        report = verify_release_candidate(
            self.make_repo(),
            revision="missing",
        )

        self.assertFalse(report["passed"])
        self.assertEqual(report["failed_phase"], "resolve_revision")
        self.assertEqual(report["commit"], "")
        self.assertEqual(report["gates"], [])
        self.assertTrue(report["temporary_export_removed"])

    def test_missing_gate_command_is_reported_as_a_failed_gate(self) -> None:
        report = verify_release_candidate(
            self.make_repo(),
            gates=(Gate("missing", ("/definitely/missing-command",)),),
        )

        self.assertFalse(report["passed"])
        self.assertEqual(report["failed_phase"], "missing")
        self.assertIsNone(report["gates"][0]["exit_code"])
        self.assertIn("missing-command", report["gates"][0]["stderr"])

    def test_main_prints_json_and_maps_pass_status_to_exit_code(
        self,
    ) -> None:
        from scripts import verify_release_candidate as verifier

        expected = {
            "revision": "HEAD",
            "commit": "a" * 40,
            "passed": True,
            "failed_phase": "",
            "gates": [],
            "duration_ms": 1,
            "temporary_export_removed": True,
        }
        output = io.StringIO()
        with unittest.mock.patch.object(
            verifier,
            "verify_release_candidate",
            return_value=expected,
        ) as verify:
            with contextlib.redirect_stdout(output):
                exit_code = verifier.main(
                    [
                        "--root",
                        "/tmp/repo",
                        "--revision",
                        "HEAD",
                        "--timeout-seconds",
                        "12",
                    ]
                )

        self.assertEqual(exit_code, 0)
        self.assertEqual(json.loads(output.getvalue()), expected)
        verify.assert_called_once_with(
            Path("/tmp/repo"),
            revision="HEAD",
            timeout_seconds=12.0,
        )

    def test_default_gate_names_include_semantic_and_slo_policy_evals(
        self,
    ) -> None:
        from scripts.verify_release_candidate import DEFAULT_GATES

        names = [gate.name for gate in DEFAULT_GATES]
        commands = [" ".join(gate.command) for gate in DEFAULT_GATES]
        self.assertEqual(
            names,
            [
                "unit_tests",
                "memory_p1",
                "capture",
                "attributed_capture",
                "recall",
                "retrieval_regression",
                "mixed_recall",
                "russian_reminders",
                "postwrite_rerank",
                "fast_overlap",
                "canonical_write_lock",
                "worker_refresh",
                "recall_metrics_overlap",
                "balanced_deadline",
                "recall_recovery",
                "answer_context",
                "semantic_fixture",
                "source_size",
                "slo_policy",
            ],
        )
        self.assertIn(
            "eval_semantic.py --mode fixture",
            " ".join(commands),
        )
        self.assertEqual(
            commands[names.index("retrieval_regression")],
            "{python} scripts/eval_retrieval_regression.py",
        )
        self.assertIn(
            "eval_slo_policy.py",
            " ".join(commands),
        )
        self.assertTrue(
            all(gate.command[0] == "{python}" for gate in DEFAULT_GATES)
        )

    def test_verifier_materializes_locked_runtime_for_tokenized_gate(
        self,
    ) -> None:
        root = self.make_repo()
        (root / "pyproject.toml").write_text(
            "[project]\nname = 'fixture'\nversion = '0.0.0'\n",
            encoding="utf-8",
        )
        (root / "uv.lock").write_text("version = 1\n", encoding="utf-8")
        (root / "pass_gate.py").write_text(
            "import os\n"
            "if os.getenv('LOCKED_RUNTIME') != '1':\n"
            "    raise SystemExit('locked runtime was not used')\n"
            "print('locked-runtime')\n",
            encoding="utf-8",
        )
        subprocess.run(
            ["git", "add", "pyproject.toml", "uv.lock", "pass_gate.py"],
            cwd=root,
            check=True,
        )
        subprocess.run(
            ["git", "commit", "-m", "locked runtime"],
            cwd=root,
            check=True,
            capture_output=True,
        )

        fake_uv_dir = root / "fake-bin"
        fake_uv_dir.mkdir()
        recorded_args = root / "fake-uv-args.txt"
        fake_uv = fake_uv_dir / "uv"
        fake_uv.write_text(
            "#!" + sys.executable + "\n"
            "import os\n"
            "import sys\n"
            "from pathlib import Path\n"
            f"Path({str(recorded_args)!r}).write_text(' '.join(sys.argv[1:]))\n"
            "runtime = Path.cwd() / '.venv' / 'bin' / 'python'\n"
            "runtime.parent.mkdir(parents=True)\n"
            "runtime.write_text(\n"
            f"    '#!{sys.executable}\\n'\n"
            "    'import os, sys\\n'\n"
            "    \"os.environ['LOCKED_RUNTIME'] = '1'\\n\"\n"
            f"    \"os.execv({sys.executable!r}, [{sys.executable!r}, *sys.argv[1:]])\\n\"\n"
            ")\n"
            "runtime.chmod(0o755)\n",
            encoding="utf-8",
        )
        fake_uv.chmod(0o755)

        with unittest.mock.patch.dict(
            os.environ,
            {"PATH": str(fake_uv_dir) + os.pathsep + os.environ["PATH"]},
        ):
            report = verify_release_candidate(
                root,
                gates=(Gate("pass", ("{python}", "pass_gate.py")),),
            )

        self.assertTrue(report["passed"])
        self.assertEqual(
            recorded_args.read_text(encoding="utf-8"),
            "sync --locked --no-install-project",
        )
        self.assertNotEqual(report["gates"][0]["command"][0], sys.executable)
        self.assertTrue(
            report["gates"][0]["command"][0].endswith(".venv/bin/python")
        )
        self.assertEqual(report["gates"][0]["stdout"], "locked-runtime\n")

    def test_verifier_reports_runtime_preparation_when_sync_creates_no_python(
        self,
    ) -> None:
        root = self.make_repo()
        (root / "pyproject.toml").write_text(
            "[project]\nname = 'fixture'\nversion = '0.0.0'\n",
            encoding="utf-8",
        )
        (root / "uv.lock").write_text("version = 1\n", encoding="utf-8")
        subprocess.run(
            ["git", "add", "pyproject.toml", "uv.lock"],
            cwd=root,
            check=True,
        )
        subprocess.run(
            ["git", "commit", "-m", "missing runtime"],
            cwd=root,
            check=True,
            capture_output=True,
        )

        fake_uv_dir = root / "fake-bin"
        fake_uv_dir.mkdir()
        fake_uv = fake_uv_dir / "uv"
        fake_uv.write_text(
            "#!" + sys.executable + "\n"
            "raise SystemExit(0)\n",
            encoding="utf-8",
        )
        fake_uv.chmod(0o755)

        with unittest.mock.patch.dict(
            os.environ,
            {"PATH": str(fake_uv_dir) + os.pathsep + os.environ["PATH"]},
        ):
            report = verify_release_candidate(
                root,
                gates=(Gate("must_not_run", ("{python}", "-c", "")),),
            )

        self.assertFalse(report["passed"])
        self.assertEqual(report["failed_phase"], "prepare_runtime")
        self.assertEqual(report["gates"], [])

    def test_release_docs_cover_the_isolated_release_workflow(self) -> None:
        root = Path(__file__).resolve().parents[1]
        readme = (root / "README.md").read_text(encoding="utf-8")
        for name in ("SECOND_BRAIN_ROOT", "scripts/verify_release_candidate.py",
                     "scripts/smoke_production_mcp.py", "uv sync --locked"):
            self.assertIn(name, readme)
        for script in ("verify_release_candidate.py", "smoke_production_mcp.py"):
            self.assertTrue((root / "scripts" / script).is_file())
