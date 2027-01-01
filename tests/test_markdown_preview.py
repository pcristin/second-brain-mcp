"""Local estimates for untrusted Markdown folders, without a destination or provider."""

from contextlib import chdir
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from second_brain_mcp import markdown_preview as preview


FIXTURE = Path(__file__).resolve().parent / "fixtures" / "markdown-preview"
SCRIPT = FIXTURE.parents[2] / "scripts" / "preview_markdown.py"


def snapshot(root):
    state = {}
    for path in root.rglob("*"):
        info = path.lstat()
        state[path.relative_to(root)] = (info.st_mode, info.st_mtime_ns,
                                         path.read_bytes() if stat.S_ISREG(info.st_mode) else None)
    return state


class MarkdownPreviewTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.folder = self.root / "PrivateFolderCanary"
        self.folder.mkdir()
        self.dest = self.root / "DestinationCanary"
        self.dest.mkdir()
        (self.dest / "untouched.md").write_text("DestinationBodyCanary.\n")

    def write(self, name, data):
        path = self.folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data.encode() if isinstance(data, str) else data)
        return path

    def cli(self, *args, code=0, folder=None):
        command = [sys.executable, "-I", "-B", str(SCRIPT), "--folder",
                   str(self.folder if folder is None else folder), *args]
        result = subprocess.run(command, cwd=self.root, timeout=15, capture_output=True, text=True,
                                env={"SECOND_BRAIN_ROOT": str(self.dest), "OPENAI_API_KEY": "UnusedCanary"})
        self.assertEqual(result.returncode, code)
        self.assertEqual(result.stderr, "")
        self.assertNotIn(str(self.root), result.stdout)
        self.assertNotIn("canary", result.stdout.casefold())
        return json.loads(result.stdout)

    def test_invented_projects_estimate_source_review_without_merging_duplicate_titles(self):
        shutil.copytree(FIXTURE, self.folder, dirs_exist_ok=True)
        before = snapshot(self.root)
        summary = self.cli()
        self.assertEqual(set(summary), {"counts", "mapping", "review", "skipped"})
        self.assertTrue(all(type(n) is int for section in summary.values() for n in section.values()))
        self.assertEqual(summary["counts"], {
            "eligible_markdown": 3, "attachments": 1, "unsupported_frontmatter": 1,
            "invalid_source": 0, "invalid_text": 0, "too_large": 0,
            "duplicate_titles": 1, "duplicate_contents": 0,
            "ambiguous_links": 1, "unresolved_links": 1, "attachment_links": 1, "resolved_links": 2,
        })
        self.assertEqual(summary["review"], {"source_reviews": 3, "notes_with_issues": 3, "manual_review": 1})
        self.assertEqual(summary["mapping"], {"raw_sources": 2, "raw_inbox": 1, "source_summaries": 3})
        self.assertFalse(any(summary["skipped"].values()))
        result = self.cli("--details")
        self.assertEqual(result, preview.preview_folder(FIXTURE, details=True))
        notes = result.pop("notes")
        self.assertEqual(result.pop("manual_review"), [
            {"source_path": "tide-lab/tags.md", "reason": "unsupported_frontmatter"}])
        self.assertEqual(summary, result)
        garden, rounds, tide = notes
        self.assertEqual(garden["source_type"], "field note")
        self.assertEqual(garden["raw_path"], "raw/sources/YYYY-MM-DD-marker-plan.md")
        self.assertEqual(tide["raw_path"], "raw/inbox/YYYY-MM-DD-marker-plan.md")
        self.assertEqual(tide["summary_path"], "wiki/sources/YYYY-MM-DD-marker-plan-2.md")
        self.assertEqual(garden["title"], tide["title"])
        self.assertEqual(garden["issues"], tide["issues"])
        self.assertIn("duplicate_title", garden["issues"])
        self.assertEqual(rounds["link_issues"], [{"line": 3, "kind": "ambiguous"},
                                                 {"line": 3, "kind": "unresolved"}])
        for body in ("silver labels", "gauge in blue", "Missing plot", "height_cm"):
            self.assertNotIn(body, json.dumps(notes))
        self.assertEqual(snapshot(self.root), before)

    def test_markdown_links_aliases_fragments_code_and_ambiguous_stems(self):
        self.write("one/report.MD", "# First\n\n[[#Local]] and [[../two/report|second]].")
        self.write("two/report.md", "# Second\n\n[[./report.md]] and [[first#Intro|First]].")
        self.write("links.md", "# Links\n[[report]] [[REPORT.md#Section|title]] [[missing]]\n"
                   "~~~md\n[[ignored]]\n~~~\n" + chr(96) + "[[ignored]]" + chr(96) + "\n"
                   "\\[[escaped]] [[https://example.test]]")
        counts = self.cli()["counts"]
        self.assertEqual(counts["duplicate_titles"], 0)
        self.assertEqual(counts["resolved_links"], 4)
        self.assertEqual(counts["ambiguous_links"], 2)
        self.assertEqual(counts["unresolved_links"], 2)

    def test_fenced_example_headings_do_not_become_titles_or_destinations(self):
        self.write("trial.md", "~~~markdown\n# BodyCanary\n~~~\n# Meadow\n")
        self.assertEqual(self.cli("--details")["notes"][0]["title"], "Meadow")

    def test_attachment_stems_resolve_by_name_and_path_without_overriding_other_files(self):
        self.write("notes.md", "# Notes\n[[photo]] ![[images/photo]] [[./images/photo.png]]")
        self.write("images/photo.png", b"AttachmentCanary")
        counts = self.cli()["counts"]
        self.assertEqual(counts["attachment_links"], 3)
        self.assertEqual(counts["unresolved_links"], 0)
        self.write("photo.md", "# Garden photo\n\nAn observation.")
        self.write("images/photo.jpg", b"AnotherCanary")
        updated = self.cli()["counts"]
        self.assertEqual(updated["attachment_links"], 1)
        self.assertEqual(updated["ambiguous_links"], 2)
        self.assertEqual(updated["unresolved_links"], 0)

    def test_local_source_paths_with_colons_follow_ingestion_validation(self):
        from second_brain_mcp.memory_validation import clean_sources
        name = "trial: evening.md"
        self.write(name, "# Evening trial\nOriginal BodyCanary.")
        self.write("index.md", "# Map\n[[trial: evening]]")
        result = self.cli("--details")
        self.assertEqual(result["counts"]["eligible_markdown"], 2)
        self.assertEqual(result["counts"]["invalid_source"], 0)
        self.assertEqual(result["notes"][1]["source_path"], clean_sources([name])[0])
        self.assertEqual(result["counts"]["resolved_links"], 1)

    def test_flat_metadata_and_collisions_use_ingestion_rules(self):
        self.write("a.md", b'\xef\xbb\xbf---\r\ntitle: "A  Trial"\r\nprivacy: PUBLIC\r\n---\r\nBodyCanary.\r\n')
        self.write("b.md", "---\ntitle: a trial\n---\nBodyCanary.\n")
        self.write("c.md", "# A trial 2\n\nAnother observation.")
        self.write("sort-me.markdown", "BodyCanary.\n")
        self.write("bad.md", "# " + "x"*121 + "\nToo long.")
        self.write("empty.md", "  \n")
        result = self.cli("--details")
        self.assertEqual(result["counts"]["duplicate_titles"], 1)
        self.assertEqual(result["counts"]["duplicate_contents"], 1)
        self.assertEqual(result["counts"]["invalid_source"], 2)
        notes = result["notes"]
        self.assertEqual(notes[0]["privacy"], "public")
        self.assertEqual(notes[-1]["title"], "Sort Me")
        self.assertIn("duplicate_content", notes[-1]["issues"])
        for field in ("summary_path", "raw_path"):
            self.assertEqual(len({note[field] for note in notes}), 4)

    def test_unsupported_headers_are_held_for_manual_review(self):
        headers = ("tags: [one, two]", "title: [a]", "title: {alias: a}", "title: One\ntitle: Two",
                   "title: Hello\n  nested: text", "title: |\n  Text", "title: 'Unclosed",
                   "privacy: private", "trust_zone: canonical", "title: !custom title",
                   "title: hi\n- item", "title: >\n  Long", 'title: "Unclosed')
        for i, header in enumerate(headers):
            self.write(f"header-{i}.md", f"---\n{header}\n---\nBodyCanary.\n")
        self.write("broken.md", "---\ntitle: Unclosed\nBodyCanary.\n")
        self.write("config.md", "+++\ntitle = 'Trial'\n+++\nBodyCanary.")
        result = self.cli("--details")
        self.assertEqual(result["counts"]["unsupported_frontmatter"], len(headers)+2)
        self.assertEqual(result["notes"], [])
        self.assertEqual(len(result["manual_review"]), len(headers)+2)

    def test_credentials_and_private_names_are_absent_from_both_reports(self):
        for path in ("credentials/Canary.md", "Client-Secrets.Canary.json", "keys/Canary.md",
                     "Canary.private-key.md", "token-Canary.md", "id_ed25519", "Canary.p12"):
            self.write(path, "PrivateBodyCanary.")
        self.write(".git/Canary.md", "PrivateBodyCanary.")
        self.write(".env", "PrivateBodyCanary.")
        self.write("hidden/.Canary.md", "PrivateBodyCanary.")
        self.write("Canary-one.md", "password" + ": UnsharedCanary")
        self.write("Canary-two.md", "Authorization: " + "Bearer " + "SecretCanary")
        self.write("Canary-three.md", "client_secret" + " = HiddenCanary")
        self.write("Canary-four.md", "ghp" + "_" + "G"*33)
        self.write("visible.md", "Standalone BodyCanary.")
        for flags in ([], ["--details"]):
            result = self.cli(*flags)
            self.assertEqual(result["counts"]["eligible_markdown"], 1)
            self.assertEqual(result["skipped"]["hidden"], 3)
            self.assertEqual(result["skipped"]["credentials"], 11)

    def test_limits_special_files_symlinks_and_invalid_text(self):
        self.write("ok.md", "Plain source.")
        self.write("invalid.md", b"\x00not text")
        self.write("binary.md", b"\xff")
        self.write("large.md", b"x" * (preview.MAX_FILE_BYTES + 1))
        self.write("long.md", b"x" * (preview.MAX_SOURCE_CHARACTERS + 1))
        (self.folder / "escape.md").symlink_to(self.dest / "untouched.md")
        (self.folder / "subdir").symlink_to(self.dest, target_is_directory=True)
        os.link(self.dest / "untouched.md", self.folder / "hardlink.md")
        os.mkfifo(self.folder / "pipe.md")
        before = snapshot(self.root)
        result = self.cli("--details")
        self.assertEqual(result["counts"]["eligible_markdown"], 1)
        self.assertEqual(result["counts"]["too_large"], 2)
        self.assertEqual(result["counts"]["invalid_text"], 2)
        self.assertEqual(result["skipped"]["symlinks"], 2)
        self.assertEqual(result["skipped"]["special"], 2)
        self.assertEqual(snapshot(self.root), before)

    def test_bad_root_or_unknown_flags_never_echo_input(self):
        link = self.root / "LinkCanary"
        link.symlink_to(self.folder, target_is_directory=True)
        for name in (link, link / ".." / self.folder.name, self.root / "MissingCanary", "",
                     self.write(".hidden/Canary.md", "Hidden").parent,
                     self.write("credentials/Canary.md", "Secret").parent):
            self.assertIn("error", self.cli(folder=name, code=1 if name else 2))
        self.assertIn("error", self.cli("--apply", "PrivateCanary", code=2))
        self.assertIn("error", self.cli("--det", code=2))
        with chdir(self.dest):
            self.assertEqual(preview.preview_folder(Path("..") / self.folder.name), self.cli())

    def test_scan_limits_never_present_an_incomplete_result_as_complete(self):
        self.write("first.md", "[[one]] [[two]]")
        self.write("nested/second.md", "# Two\nText.")
        for field in ("MAX_ENTRIES", "MAX_TOTAL_BYTES", "MAX_LINKS", "MAX_DEPTH"):
            with patch.object(preview, field, 0), self.assertRaises(preview.PreviewLimit):
                preview.preview_folder(self.folder)

    def test_audited_cli_opens_no_destination_attachment_or_provider_and_never_writes(self):
        self.write("note.md", "# Sample\nBodyCanary.\n")
        self.write("unused.bin", "AttachmentCanary")
        self.write("credentials.json", "PrivateCanary")
        self.write(".hidden/ignored.md", "HiddenCanary")
        before = snapshot(self.root)
        audit = """
import os, runpy, sys
def guard(event, args):
    if event == "open":
        path, _, flags = args
        if flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND):
            os._exit(71)
        if not isinstance(path, int):
            path = os.fsdecode(path)
            if os.environ["SECOND_BRAIN_ROOT"] in path or os.path.basename(path) in (
                "unused.bin", "credentials.json", ".hidden", "ignored.md"
            ):
                os._exit(72)
    if event.startswith(("socket.", "subprocess.", "sqlite3.connect", "urllib.")) or event in (
        "os.remove", "os.rename", "os.mkdir", "os.rmdir", "os.chmod", "os.utime", "os.system"
    ):
        os._exit(73)
sys.argv = sys.argv[1:]
sys.addaudithook(guard)
runpy.run_path(sys.argv[0], run_name="__main__")
"""
        for flags in ([], ["--details"]):
            result = subprocess.run(
                [sys.executable, "-I", "-B", "-c", audit, SCRIPT, "--folder", self.folder, *flags],
                env={"SECOND_BRAIN_ROOT": str(self.dest), "OPENAI_API_KEY": "UnusedCanary"},
                text=True, capture_output=True, cwd=self.root, timeout=20,
            )
            self.assertEqual(result.returncode, 0)
            self.assertEqual(result.stderr, "")
            self.assertNotIn("Canary", result.stdout)
            self.assertEqual(json.loads(result.stdout)["counts"]["eligible_markdown"], 1)
        self.assertEqual(before, snapshot(self.root))

    def test_explicit_relative_links_ignore_unrelated_stems_and_do_not_escape_root(self):
        self.write("note.md", "# First\n[[./note]] [[../First]]")
        self.write("child/note.md", "# Second\n[[../note.md]]")
        self.write("else.md", "# ../First\nBodyCanary.")
        counts = self.cli()["counts"]
        self.assertEqual(counts["resolved_links"], 2)
        self.assertEqual(counts["unresolved_links"], 1)
        self.assertEqual(counts["ambiguous_links"], 0)

    def test_decoded_header_values_are_screened_before_returning_details(self):
        self.write("private.md", '---\ntitle: "' + r'\u0067hp_' + 'G'*36 + '"\n---\nBodyCanary.')
        self.write("custom.md", '---\nsource_type: "' + r'\u0042earer HiddenCanary' + '"\n---\nBodyCanary.')
        result = self.cli("--details")
        self.assertEqual(result["skipped"]["credentials"], 2)
        self.assertEqual(result["notes"], [])

    def test_file_replaced_after_stat_is_never_read_or_included(self):
        from contextlib import contextmanager
        page = self.write("swapped.md", "Original.")
        real_open = preview._regular_file

        @contextmanager
        def redirect(fd, name):
            page.unlink()
            page.symlink_to(self.dest / "untouched.md")
            with real_open(fd, name) as handle:
                yield handle

        with patch.object(preview, "_regular_file", redirect):
            result = preview.preview_folder(self.folder, details=True)
        self.assertEqual(result["skipped"]["unreadable"], 1)
        self.assertEqual(result["notes"], [])

    def test_proposals_match_the_existing_projector_in_a_separate_scratch_vault(self):
        from second_brain_mcp.frontmatter import strip_frontmatter
        from second_brain_mcp.source_projection import write_source_projection
        from second_brain_mcp.vault import Vault

        with patch("second_brain_mcp.source_ingestion.SourceIngestionService.ingest_source") as ingest:
            plan = preview.preview_folder(FIXTURE, details=True)
            ingest.assert_not_called()

        # Only the test writes, after the preview has exited, to an independent empty directory.
        with TemporaryDirectory() as tmp:
            vault = Vault(Path(tmp), write_enabled=True, openai_enabled=False)
            for note in plan["notes"]:
                relative = note["source_path"]
                result = write_source_projection(
                    vault, title=note["title"], privacy=note["privacy"], source_type=note["source_type"],
                    content=strip_frontmatter((FIXTURE / relative).read_text()).strip(),
                    source_path=relative, source_uri=relative, notes="", projection_date="2026-06-01",
                )
                for key in ("raw_path", "summary_path"):
                    self.assertEqual(result[key], note[key].replace("YYYY-MM-DD", "2026-06-01"))
                self.assertTrue(result["review_required"])
                self.assertEqual(result["review"]["reason"], "source_ingest_requires_review")
                self.assertIn("trust_zone: external", (vault.root / result["summary_path"]).read_text())

    def test_local_paths_and_limits_are_deterministic_for_unicode_and_slug_collisions(self):
        for i, title in enumerate(("雨", "風", "Memory 2", "Memory")):
            self.write(f"{i}.md", f"# {title}\n\n[[雨]]")
        first = self.cli("--details")
        self.assertEqual(first, self.cli("--details"))
        self.assertEqual(first["counts"]["resolved_links"], 4)
        self.assertEqual(first["counts"]["duplicate_titles"], 0)
        self.assertEqual(len({n["summary_path"] for n in first["notes"]}), 4)
        paths = preview.Destinations()
        self.assertEqual(len({paths.reserve("wiki/sources", "雨") for _ in range(999)}), 999)
        with self.assertRaises(preview.PreviewLimit):
            paths.reserve("wiki/sources", "風")
