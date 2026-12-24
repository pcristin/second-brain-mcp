"""The owner's local reader must work without an MCP runtime or writable vault."""
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from scripts.init_vault import initialize
from second_brain_mcp import wiki_reader
from second_brain_mcp.wiki_reader import WikiReader


DECISION = "wiki/decisions/markers.md"
GUIDE = "wiki/guide.md"
HIDDEN = "VioletCanary"


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def snapshot(root):
    """Include Git internals and ignored state, as well as the Markdown."""
    result = {}
    for path in [root, *root.rglob("*")]:
        info = path.stat()
        result[path.relative_to(root)] = (
            info.st_ino, info.st_mode, info.st_mtime_ns, info.st_ctime_ns,
            digest(path) if path.is_file() else None,
        )
    return result


@contextmanager
def read_only(root):
    directories = [root, *(p for p in root.rglob("*") if p.is_dir())]
    for path in root.rglob("*"):
        if path.is_file():
            path.chmod(0o400)
    for path in directories:
        path.chmod(0o500)
    try:
        yield
    finally:
        for path in directories:
            path.chmod(0o700)


class WikiReaderTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = initialize(Path(temp.name) / "Jardín lunar")
        self.reader = WikiReader(self.root, scope="garden")

    def write(self, name, content):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content.encode())
        return path

    def note(self, name=DECISION, title="Moon markers", body="Identify triangles by touch.", **fields):
        meta = {"title": title, "type": "decision", "privacy": "personal",
                "scope": "garden", "status": "active", **fields}
        header = "".join(f"{k}: {v}\n" for k, v in meta.items() if v is not None)
        return self.write(name, f"---\n{header}---\n# {title}\n\n{body}\n")

    def open(self, name=DECISION, expected=None):
        return self.reader.open_page(
            name, expected_content_sha256=expected or digest(self.root / name))

    def test_one_filter_controls_search_links_counts_and_opens_on_read_only_vault(self):
        self.note(body=f"Identify triangles by touch. [[guide|Guide]] [[{HIDDEN}]] "
                       f"[[decisions/hidden|{HIDDEN}]] [[Wiki Index]] "
                       f"[{HIDDEN}](wiki/decisions/hidden.md) ![{HIDDEN}](../raw/source.md)",
                  sources=HIDDEN)
        self.note(GUIDE, "Garden guide", "[[decisions/markers|Markers]]", privacy="public")
        hidden = ["wiki/index.md", "wiki/decisions/index.md", "wiki/log.md",
                  "raw/sources/example.md", "reviews/inbox.md", "wiki/sources/external.md",
                  "wiki/.internal/note.md", "wiki/memo.txt"]
        for name in hidden:
            self.note(name, HIDDEN, f"[[markers]] {HIDDEN}")
        for label, metadata in {
            "hidden": {"privacy": "sensitive"},
            "other": {"scope": "another"},
            "retracted": {"retracted_at": "2025-01-01"},
            "unreviewed": {"review_required": "true"},
            "untrusted": {"trust_zone": "untrusted"},
            "unknown": {"trust_zone": "misspelled"},
            "external": {"trust_zone": "external"},
            "unclassified": {"privacy": None},
            "source": {"type": "source", "trust_zone": "canonical"},
            "protected": {"trust_zone": "protected"},
        }.items():
            name = f"wiki/decisions/{label}.md"
            self.note(name, HIDDEN, "[[markers]]", **metadata)
            hidden.append(name)
        for name in (".second-brain-state/triage.sqlite3", ".second-brain-cache/retrieval.sqlite3",
                     ".second-brain-cache/metrics.jsonl", "raw/memory-operations/pending.json"):
            self.write(name, HIDDEN)

        with read_only(self.root):
            before = snapshot(self.root)
            listing = self.reader.search()
            self.assertEqual([p["path"] for p in listing["items"]], [DECISION, GUIDE])
            self.assertEqual(listing["total"], 2)
            self.assertEqual(self.reader.search("TOUCH")["items"], listing["items"][:1])
            self.assertEqual(self.reader.search(HIDDEN), {"items": [], "total": 0})
            page = self.open()
            self.assertEqual(page["links"], listing["items"][1:])
            self.assertEqual(page["backlinks"], listing["items"][1:])
            self.assertIn("triangles by touch", page["content"])
            self.assertNotIn(HIDDEN, json.dumps([listing, page, self.open(GUIDE)]))
            for name in hidden:
                with self.subTest(name=name), self.assertRaisesRegex(ValueError, "^page_unavailable$"):
                    self.open(name)
            self.assertEqual(before, snapshot(self.root))

    def test_managed_navigation_cannot_expose_hidden_titles_in_the_global_scope(self):
        reader = WikiReader(self.root)
        for name, fields in (
            ("wiki/journal/2025-04-index.md", {"storage_managed": "journal-index-v1"}),
            ("wiki/projects/state-example.md", {"storage_managed": "project-hub-v1"}),
            ("wiki/catalog.md", {"storage_catalog_split": "index"}),
        ):
            page = self.note(name, "Overview", f"See {HIDDEN}", type="overview", scope=None, **fields)
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, "^page_unavailable$"):
                reader.open_page(name, expected_content_sha256=digest(page))
        self.assertEqual(reader.search(HIDDEN)["total"], 0)

    def test_exact_scope_and_reviewed_source(self):
        self.note(scope=None)
        self.note("wiki/sources/guide.md", "Лунный сад", type="source",
                  trust_zone="reviewed", review_required="false")
        self.note("wiki/sources/draft.md", HIDDEN, type="source", trust_zone="reviewed",
                  review_required="true")
        self.assertEqual(self.reader.search("ЛУННЫЙ")["total"], 1)
        self.assertEqual(self.reader.search()["total"], 1)
        self.assertEqual(self.open("wiki/sources/guide.md")["title"], "Лунный сад")
        self.assertEqual([p["path"] for p in WikiReader(self.root).search()["items"]], [DECISION])
        with self.assertRaises(ValueError):
            WikiReader(self.root, scope=" ")

    def test_opens_the_source_once_with_read_only_flags_and_no_service_calls(self):
        pin = digest(self.note())
        real_open = os.open
        reads = []

        def checked_open(path, flags, *args, **kwargs):
            self.assertEqual(flags & (os.O_ACCMODE | os.O_CREAT | os.O_TRUNC | os.O_APPEND), 0)
            if str(path).endswith(".md"):
                reads.append(path)
                self.assertTrue(flags & os.O_NOFOLLOW)
            return real_open(path, flags, *args, **kwargs)

        with patch("os.open", checked_open), patch("socket.socket", side_effect=AssertionError), \
                patch("subprocess.Popen", side_effect=AssertionError):
            self.assertIn("triangles", self.open(expected=pin)["content"])
        self.assertEqual(reads, ["markers.md"])

    def test_pin_covers_original_bytes_and_newly_hidden_pages_disappear(self):
        page = self.note()
        original = page.read_bytes()
        page.write_bytes(original.replace(b"\n", b"\r\n"))
        pin = self.reader.search()["items"][0]["content_sha256"]
        self.assertEqual(pin, digest(page))
        self.assertEqual(self.open(expected=pin)["content_sha256"], pin)
        page.write_bytes(original)
        with self.assertRaisesRegex(ValueError, "^source_changed$"):
            self.open(expected=pin)
        for bad in ("", "invalid", None):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.reader.open_page(DECISION, expected_content_sha256=bad)
        self.note(GUIDE, "Guide", f"[[markers|{HIDDEN}]]")
        pin = digest(page)
        self.assertEqual(len(self.open(GUIDE)["links"]), 1)
        self.note(privacy="sensitive")
        for expected in (pin, digest(page)):
            with self.assertRaisesRegex(ValueError, "^page_unavailable$"):
                self.open(expected=expected)
        self.assertEqual(self.open(GUIDE)["links"], [])
        self.assertNotIn(HIDDEN, self.open(GUIDE)["content"])
        self.assertEqual(self.reader.search("triangles")["total"], 0)

    def test_aliases_traversal_nonregular_files_and_symlinks_are_never_pages(self):
        pin = digest(self.note())
        outside = self.note("raw/outside.md", HIDDEN)
        (self.root / "wiki/file.md").symlink_to(outside)
        (self.root / "wiki/folder").symlink_to(outside.parent)
        (self.root / "wiki/alias.md").symlink_to(self.root / DECISION)
        (self.root / "wiki/hard.md").hardlink_to(outside)
        os.mkfifo(self.root / "wiki/pipe.md")
        self.assertEqual(self.reader.search()["total"], 1)
        for name in ("wiki/alias.md", "wiki/file.md", "wiki/folder/outside.md", "wiki/hard.md",
                     "wiki/../raw/outside.md", "wiki/./decisions/markers.md", "wiki//decisions/markers.md",
                     str(self.root / DECISION), "wiki\\decisions\\markers.md", "wiki/pipe.md"):
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, "^page_unavailable$"):
                self.open(name, pin)
        alias = self.root.parent / "alias"
        alias.symlink_to(self.root)
        with self.assertRaises(ValueError):
            WikiReader(alias, scope="garden").search()
        (self.root / "wiki").rename(self.root / "saved")
        (self.root / "wiki").symlink_to(self.root / "saved")
        with self.assertRaises(ValueError):
            self.open(expected=pin)

    def test_replaced_file_or_parent_is_rejected_even_after_reading_the_old_bytes(self):
        pin = digest(self.note())
        original = wiki_reader._read

        def swap(directory, path, scope):
            page = original(directory, path, scope)
            if path.as_posix() == DECISION:
                target = self.root / path
                if change == "file":
                    self.note("replacement.md", HIDDEN, privacy="sensitive").replace(target)
                else:
                    moved = self.root / "moved"
                    target.parent.rename(moved)
                    target.parent.symlink_to(moved)
            return page

        for change in ("file", "directory"):
            self.note()
            with self.subTest(change=change), patch.object(wiki_reader, "_read", swap):
                with self.assertRaisesRegex(ValueError, "^page_unavailable$"):
                    self.open(expected=pin)

    def test_ambiguous_title_never_chooses_a_target_or_creates_a_backlink(self):
        self.note()
        self.note("wiki/second.md", "Moon markers")
        self.note(GUIDE, "Guide", "[[Moon markers]]")
        self.assertEqual(self.open(GUIDE)["links"], [])
        self.assertEqual(self.open()["backlinks"], [])
        self.note(GUIDE, "Guide", "[[wiki/decisions/markers.md]]")
        self.assertEqual([link["path"] for link in self.open(GUIDE)["links"]], [DECISION])

    def test_link_target_hidden_during_projection_cannot_escape_in_response(self):
        self.note()
        self.note(GUIDE, "Guide", "[[markers]]")
        project = wiki_reader._project

        def hide(*args):
            result = project(*args)
            self.note(privacy="sensitive")
            return result

        with patch.object(wiki_reader, "_project", hide), self.assertRaises(ValueError):
            self.open(GUIDE)

    def test_invalid_or_oversized_pages_are_skipped(self):
        self.write("wiki/bare.md", f"# {HIDDEN}\n")
        self.note("wiki/big.md", HIDDEN, "x" * wiki_reader.MAX_PAGE_BYTES)
        self.write("wiki/binary.md", "").write_bytes(b"\xff")
        self.note("wiki/secret.md", HIDDEN, "password=" + HIDDEN)
        self.note("wiki/nested.md", HIDDEN, "privacy: sensitive")
        self.note("wiki/duplicate.md", HIDDEN, scope="other\nscope: garden")
        self.assertEqual(self.reader.search(), {"items": [], "total": 0})

    def test_credential_shaped_text_and_filenames_are_not_visible(self):
        marker = "github_" + "pat_" + "x" * 80
        self.note(body=marker)
        self.note(f"wiki/{marker}.md")
        self.assertEqual(self.reader.search()["total"], 0)
        with self.assertRaisesRegex(ValueError, "^page_unavailable$"):
            self.open()

    def test_nested_fields_cannot_grant_access_but_source_lists_still_work(self):
        self.write(DECISION, "---\nscope: garden\nextra:\n  privacy: personal\n---\nHidden\n")
        self.note(GUIDE, "Guide", sources="\n  - https://example.test/guide")
        self.assertEqual([p["path"] for p in self.reader.search()["items"]], [GUIDE])

    def test_link_count_rechecked_even_when_stat_timestamps_do_not_advance(self):
        page = self.note()
        pin = digest(page)
        project = wiki_reader._project

        def link_after_read(*args):
            (self.root / "extra").hardlink_to(page)
            return project(*args)

        # Simulate a filesystem where two operations share a timestamp.
        with patch.object(wiki_reader, "_fingerprint", return_value=wiki_reader._fingerprint(page.stat())), \
                patch.object(wiki_reader, "_project", link_after_read), \
                self.assertRaisesRegex(ValueError, "^page_unavailable$"):
            self.open(expected=pin)

    def test_privacy_and_trust_labels_are_case_insensitive(self):
        self.note(privacy="PERSONAL")
        self.note("wiki/sources/example.md", type="source", privacy="PUBLIC", trust_zone="REVIEWED")
        self.note("wiki/hidden.md", privacy="SENSITIVE")
        self.note("wiki/draft.md", trust_zone="EXTERNAL")
        self.assertEqual([p["path"] for p in self.reader.search()["items"]],
                         [DECISION, "wiki/sources/example.md"])

    def cli(self, *options):
        return subprocess.run(
            [sys.executable, "-I", str(Path(__file__).resolve().parents[1] / "scripts/read_wiki.py"),
             "--vault", str(self.root), "--scope", "garden", *options],
            cwd=self.root.parent, capture_output=True, text=True, timeout=10,
            env={"PATH": os.environ["PATH"], "LANG": "C.UTF-8", "HOME": str(self.root.parent),
                 "SECOND_BRAIN_ROOT": str(self.root / "unused"),
                 "SECOND_BRAIN_MCP_ENABLE_WRITE": "1", "SECOND_BRAIN_MCP_ENABLE_OPENAI": "1"},
        )

    def test_offline_cli_reads_a_pinned_citation_and_keeps_errors_private(self):
        page = self.note(body="By touch after dark.\x1b]8;;file:///ignored\x07")
        pin = digest(page)
        self.note(f"wiki/{HIDDEN}.md", HIDDEN, privacy="sensitive")
        with read_only(self.root):
            before = snapshot(self.root)
            listing = self.cli("--search", "Moon")
            self.assertEqual(listing.returncode, 0, listing.stderr)
            self.assertIn(DECISION, listing.stdout)
            self.assertIn(pin, listing.stdout)
            opened = self.cli("--open", DECISION, "--sha256", pin)
            self.assertEqual(opened.returncode, 0, opened.stderr)
            self.assertIn("By touch after dark.", opened.stdout)
            self.assertNotIn("\x1b", opened.stdout)
            for options in (("--open", f"wiki/{HIDDEN}.md", "--sha256", pin),
                            ("--open", DECISION), ("--open", DECISION, "--sha256", "0" * 64)):
                error = self.cli(*options)
                self.assertNotEqual(error.returncode, 0)
                self.assertEqual(error.stdout, "")
                self.assertNotIn(HIDDEN, error.stderr)
                self.assertNotIn(str(self.root), error.stderr)
            self.assertEqual(before, snapshot(self.root))
