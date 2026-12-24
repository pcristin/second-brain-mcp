"""The browser catalog uses one verified snapshot of the owner's selected scopes."""
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from second_brain_mcp import viewer_index, wiki_reader
from second_brain_mcp.viewer_browse import _highlight
from second_brain_mcp.viewer_index import ViewerIndex
from second_brain_mcp.wiki_reader import WikiReader


class ViewerIndexTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (self.root / "wiki").mkdir()
        self.index = ViewerIndex(self.root, ("garden", "global"))

    def write(self, name, title, body="", *, kind="decision", scope="garden", privacy="personal", created=None):
        page = self.root / "wiki" / name
        page.parent.mkdir(parents=True, exist_ok=True)
        scope_line = f"scope: {scope}\n" if scope is not None else ""
        date_line = f"created: {created}\n" if created is not None else ""
        page.write_text(f"---\ntitle: {title}\ntype: {kind}\nprivacy: {privacy}\n{scope_line}{date_line}"
                        f"status: active\n---\n# {title}\n\n{body}\n", encoding="utf-8")
        return hashlib.sha256(page.read_bytes()).hexdigest()

    def open(self, name, digest):
        return self.index.open_page("wiki/" + name, expected_content_sha256=digest)

    def test_scope_is_an_exact_owner_allowlist(self):
        self.assertEqual(self.index.scopes, ("garden", "global"))
        for bad in ((), ("",), ("  ",), ("garden", "garden"), ("garden", None), "garden"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                ViewerIndex(self.root, bad)
        self.write("legacy.md", "Yesterday", "> Old samples.", scope=None)
        self.write("new.md", "An observation", kind="concept")
        self.write("hidden.md", "Hidden", kind="idea", scope="Garden")
        with patch.object(wiki_reader, "_scan", wraps=wiki_reader._scan) as scan:
            result = self.index.search()
            scan.assert_called_once()
        self.assertEqual([row["scope"] for row in result["items"]], ["global", "garden"])
        self.assertEqual(result["items"][0]["snippet"], "Old samples.")
        self.assertEqual(result["types"], ["concept", "decision"])
        self.assertEqual(self.index.search(scope="global", kind="concept")["total"], 0)
        self.assertEqual(self.index.search(scope="garden", kind="concept")["total"], 1)
        with self.assertRaises(ValueError):
            self.index.search(scope="Garden")
        for value in (0, -1, True, "1"):
            with self.assertRaises(ValueError):
                self.index.search(page=value)

    def test_search_uses_projected_body_and_unicode_title_priority(self):
        self.write("body.md", "An observation", "ß" * 450 + " Straße\n\t am   See.")
        self.write("match.md", "Straße am See", "Familiar landmarks.")
        self.write("title.md", "Die Straße am See", "Wegweiser.")
        result = self.index.search("  STRASSE    am see \n")
        self.assertEqual([i["path"] for i in result["items"]],
                         ["wiki/match.md", "wiki/title.md", "wiki/body.md"])
        self.assertEqual(result["items"][0]["snippet"], "Familiar landmarks.")
        snippet = result["items"][-1]["snippet"]
        self.assertIn("Straße am See", snippet)
        self.assertLessEqual(len(snippet), 200)
        self.write("guide.md", "Лунный сад", "Вечерние цветы")
        self.write("link.md", "Walk", "See [[guide|private caption]].")
        self.assertEqual(self.index.search("ЛУННЫЙ САД")["total"], 2)
        self.assertEqual(self.index.search("private caption")["total"], 0)

    def test_browse_counts_exact_subtrees_and_only_eligible_dates(self):
        empty = self.index.search(browse=True)
        self.assertEqual(empty["folders"], {(): 0})
        self.assertEqual(empty["periods"], {"": 0})
        self.write("readme.md", "Read me")
        self.write("beds/plot.md", "Plot", created="2024-02-29")
        self.write("beds/夏/2025-08-03-sow.md", "Sow")
        self.write("bedsides/plot.md", "Different folder", created="2025-02-29")
        self.write("Beds/plot.md", "Different case", created="2025-13-01")
        self.write("private/only.md", "Hidden", privacy="sensitive", created="1990-01-01")
        self.write("beds/draft/x.md", "Outside", scope="elsewhere", created="1991-01-01")
        self.write("generated/index.md", "Index", created="1992-01-01")
        result = self.index.search(browse=True)
        self.assertEqual(result["folders"], {(): 5, ("beds",): 2, ("beds", "夏"): 1,
                                             ("bedsides",): 1, ("Beds",): 1})
        self.assertEqual(result["periods"], {"": 5, "undated": 3, "2024": 1, "2024-02": 1,
                                             "2025": 1, "2025-08": 1})
        self.assertEqual(self.index.search(folder=("beds",))["total"], 2)
        self.assertEqual(self.index.search(folder=("beds", "夏"))["items"][0]["title"], "Sow")
        self.assertEqual(self.index.search(period="undated")["total"], 3)
        for name in ("private", "missing"):
            result = self.index.search(folder=(name,), browse=True)
            self.assertEqual(result["total"], 0)
            self.assertNotIn((name,), result["folders"])
            self.assertFalse(any(result["periods"].values()))

    def test_each_count_preserves_the_other_selected_filters(self):
        self.write("a/one.md", "Gloves", created="2024-03-16")
        self.write("a/bed/two.md", "Field tests", "We used gloves.", created="2024-03-02")
        self.write("a/three.md", "Gloves", created="2024-04-02")
        self.write("a/four.md", "Gloves")
        self.write("b/five.md", "Gloves", created="2024-03-30")
        self.write("c/six.md", "Gloves", created="2024-03-04", scope="global")
        self.write("d/seven.md", "Gloves", created="2024-03-01", kind="idea")
        self.write("e/eight.md", "Mitts", created="2025-03-01")
        criteria = dict(folder=("a",), kind="decision", scope="garden", browse=True)
        result = self.index.search("gloves", period="2024-03", **criteria)
        self.assertEqual([x["title"] for x in result["items"]], ["Gloves", "Field tests"])
        self.assertEqual(result["folders"], {(): 3, ("a",): 2, ("a", "bed"): 1, ("b",): 1,
                                             ("c",): 0, ("d",): 0, ("e",): 0})
        self.assertEqual(result["periods"], {"": 4, "undated": 1, "2024": 3, "2024-03": 2,
                                             "2024-04": 1, "2025": 0, "2025-03": 0})
        self.assertEqual(self.index.search("gloves", period="2024", **criteria)["total"], 3)
        none = self.index.search("gloves", period="2025", **criteria)
        self.assertEqual(none["total"], 0)
        self.assertFalse(any(none["folders"].values()))
        self.assertEqual(none["periods"], result["periods"])

    def test_browse_filters_reject_malformed_components_before_reading(self):
        with patch.object(viewer_index, "_snapshot") as read:
            with self.assertRaises(ValueError):
                self.index.search(browse="false")
            for folder in ("beds", ["beds"], (None,), ("",), ("..",), (".",), ("a/b",), ("a\\b",), ("a\n",)):
                with self.subTest(folder=folder), self.assertRaises(ValueError):
                    self.index.search(folder=folder)
            for period in (None, 2025, "0", "0000", "2025-1", "2025-13", "2025-00", "2025-01-01"):
                with self.subTest(period=period), self.assertRaises(ValueError):
                    self.index.search(period=period)
            read.assert_not_called()

    def test_snapshot_rechecks_pages_used_only_for_counts(self):
        self.write("visible/show.md", "Show")
        self.write("other/hide.md", "Hide", created="1999-11-07")

        def hide(*args):
            self.write("other/hide.md", "Hide", privacy="sensitive", created="1999-11-07")
            return ""

        with patch.object(viewer_index, "_body", hide), self.assertRaisesRegex(ValueError, "page_unavailable"):
            self.index.search(folder=("visible",), browse=True)
        fresh = self.index.search(browse=True)
        self.assertEqual(fresh["folders"], {(): 1, ("visible",): 1})
        self.assertEqual(fresh["periods"], {"": 1, "undated": 1})

    def test_large_browse_builds_counts_in_one_scan_and_projects_only_visible_snippets(self):
        for i in range(3012):
            folder = "queries" if i < 3000 else f"projects/plot-{i}"
            self.write(f"{folder}/{i:04d}.md", f"Note {i}", created="2025-04-01", kind="query")
        with patch.object(wiki_reader, "_scan", wraps=wiki_reader._scan) as scan, \
                patch.object(viewer_index, "_body", wraps=viewer_index._body) as body:
            result = self.index.search(folder=("queries",), period="2025-04", browse=True, page=500)
            scan.assert_called_once()
            self.assertEqual(body.call_count, 6)
        self.assertEqual(result["folders"][()], 3012)
        self.assertEqual(result["folders"][("projects",)], 12)
        self.assertEqual(result["periods"], {"": 3000, "2025": 3000, "2025-04": 3000})
        self.assertEqual((result["page"], result["pages"]), (500, 500))
        self.assertEqual([item["title"] for item in result["items"]], [f"Note {i}" for i in range(2994, 3000)])

    def test_search_keeps_code_literals_and_drops_only_structural_markers(self):
        self.write("code.md", "Reading", """## Steps
1. Collect samples
- Label plants
> Take notes
~~~text
# Heading in code
- Keep this bullet
> Literal quote
1. Numeric label
~~~
""")
        row, = self.index.search("# Heading in code")["items"]
        self.assertEqual(row["snippet"], "Steps Collect samples Label plants Take notes "
                         "# Heading in code - Keep this bullet > Literal quote 1. Numeric label")
        self.assertEqual(self.index.search("- keep this bullet")["total"], 1)
        self.assertEqual(self.index.search("- label plants")["total"], 0)

    def test_phrases_cross_inline_formatting_and_preserve_literal_code_and_link_titles(self):
        self.write("guide.md", "Bed guide", """Use **triangular** markers for _moonflowers_.
Track `blue stakes` and `**literal** text` near [[beds]].
~~~
**fenced** letters
~~~""")
        self.write("beds.md", "North **bed**")
        for phrase in ("triangular markers", "markers for moonflowers", "track blue stakes",
                       "**literal** text", "near North **bed**", "**fenced** letters"):
            with self.subTest(phrase=phrase):
                row, = self.index.search(phrase)["items"]
                self.assertIn(phrase.casefold(), row["snippet"].casefold())
        for phrase in ("triangular** markers", "use **triangular", "track `blue", "literal text"):
            self.assertEqual(self.index.search(phrase)["total"], 0)

    def test_highlight_matches_normalized_search_and_escapes_the_original_letters(self):
        self.write("street.md", "Straße am See", "Straße\u00a0am    See & <Cafe\u0301>")
        query = " STRASSE   AM\u00a0SEE "
        row, = self.index.search(query)["items"]
        self.assertEqual(_highlight(row["title"], query), "<mark>Straße am See</mark>")
        self.assertEqual(_highlight(row["snippet"], query),
                         "<mark>Straße am See</mark> &amp; &lt;Café&gt;")
        self.assertEqual(_highlight("ß <Café> & <CAFE\u0301>", "<cafe\u0301>"),
                         "ß <mark>&lt;Café&gt;</mark> &amp; <mark>&lt;CAFÉ&gt;</mark>")
        self.assertEqual(_highlight("ß", "s"), "<mark>ß</mark>")
        self.assertEqual(_highlight("<link>", "  "), "&lt;link&gt;")

    def test_deterministic_pagination_rechecks_eligibility_and_clamps_after_removal(self):
        self.assertEqual(self.index.search(page=9),
                         {"items": [], "total": 0, "page": 1, "pages": 1, "types": [],
                          "revision": hashlib.sha256(b"").hexdigest()})
        names = [f"{n:02}.md" for n in range(13)]
        for name in reversed(names):
            self.write(name, "Same title")
        rows, revisions, counts = [], set(), []
        for n in (1, 2, 3):
            result = self.index.search(page=n)
            self.assertEqual((result["page"], result["pages"], result["total"]), (n, 3, len(names)))
            counts.append(len(result["items"]))
            revisions.add(result["revision"])
            rows += [row["path"] for row in result["items"]]
        self.assertEqual(counts, [6, 6, 1])
        self.assertEqual(rows, ["wiki/" + name for name in names])
        self.assertEqual(revisions, {hashlib.sha256("\0".join(rows).encode()).hexdigest()})
        self.write(names[-1], "Same title", "New body")
        self.assertIn(self.index.search()["revision"], revisions)
        self.write(names[-1], "Hidden", privacy="sensitive")
        result = self.index.search(page=3)
        self.assertNotIn(result["revision"], revisions)
        self.assertEqual((result["page"], result["pages"], result["total"]), (2, 2, 12))
        self.assertNotIn("Hidden", str(result))

    def test_unique_links_and_backlinks_across_scopes_keep_their_own_pins(self):
        a = self.write("a.md", "Garden decision", "[[b]] [[wiki/b.md|caption]] [label](b.md)")
        b = self.write("b.md", "B", "[[a#Section]]", scope=None)
        page = self.open("a.md", a)
        self.assertEqual(page["scope"], "garden")
        self.assertEqual(page["links"], page["backlinks"])
        ref, = page["links"]
        self.assertEqual((ref["scope"], ref["path"], ref["content_sha256"]), ("global", "wiki/b.md", b))
        self.assertEqual((page["choices"], page["unresolved"]), ([], 0))
        self.write("b.md", "A changed page", scope=None)
        with self.assertRaisesRegex(ValueError, "^source_changed$"):
            self.index.open_page(ref["path"], expected_content_sha256=ref["content_sha256"])
        self.write("b.md", "Hidden", privacy="sensitive")
        with self.assertRaisesRegex(ValueError, "^page_unavailable$"):
            self.open("b.md", b)
        for pin in ("", "malformed", None):
            with self.assertRaises(ValueError):
                self.open("a.md", pin)

    def test_ambiguous_or_hidden_targets_never_become_links_or_backlinks(self):
        source = self.write("a.md", "Start", "[[Map|SecretLabel]] [[map]] "
                            "[[SecretLabel]] [SecretLabel](wiki/other.md)")
        first = self.write("north/map.md", "Map")
        second = self.write("south/map.md", "Map", scope="global")
        private = self.write("other.md", "SecretLabel", "[[a]]", scope="unselected")
        self.write("unseen.md", "SecretLabel", "[[a]]", privacy="sensitive")
        page = self.open("a.md", source)
        self.assertEqual(page["links"], [])
        self.assertEqual(page["backlinks"], [])
        self.assertEqual(page["unresolved"], 2)
        self.assertIn("Unavailable link", page["content"])
        choices, = page["choices"]
        self.assertEqual([(item["path"], item["scope"], item["content_sha256"]) for item in choices],
                         [("wiki/north/map.md", "garden", first), ("wiki/south/map.md", "global", second)])
        self.assertEqual(self.open("north/map.md", first)["backlinks"], [])
        self.assertEqual(self.index.search("SecretLabel")["total"], 0)
        self.assertNotIn("SecretLabel", json.dumps([page, self.index.search()]))
        with self.assertRaisesRegex(ValueError, "^page_unavailable$"):
            self.open("other.md", private)
        # The original reader still opens only one scope and omits unknown targets.
        pinned = WikiReader(self.root, scope="garden").open_page("wiki/a.md", expected_content_sha256=source)
        self.assertEqual([i["path"] for i in pinned["links"]], ["wiki/north/map.md"])
        self.assertNotIn("scope", pinned)
        self.assertNotIn("Unavailable link", pinned["content"])

    def test_changes_during_projection_cannot_escape_the_snapshot(self):
        pin = self.write("start.md", "Entry", "[[link]]")
        project = wiki_reader._project
        for module, operation in ((viewer_index, self.index.search),
                                  (wiki_reader, lambda: self.open("start.md", pin))):
            self.write("link.md", "Reference", scope="global")

            def hide(source, *args, **kwargs):
                projection = project(source, *args, **kwargs)
                if source.reference["path"] == "wiki/start.md":
                    self.assertIn("Reference", projection.content)
                    self.write("link.md", "No longer visible", privacy="sensitive")
                return projection

            with patch.object(module, "_project", hide), self.assertRaisesRegex(ValueError, "page_unavailable"):
                operation()

    def test_canonically_equivalent_titles_require_a_choice(self):
        start = self.write("start.md", "Entry", "[[Café]] and [[STRASSE]]")
        first = self.write("first.md", "Café")
        self.write("second.md", "Cafe\u0301")
        street = self.write("third.md", "Straße")
        page = self.open("start.md", start)
        self.assertEqual(len(page["choices"][0]), 2)
        self.assertEqual(self.open("first.md", first)["backlinks"], [])
        self.assertEqual(self.open("third.md", street)["backlinks"][0]["title"], "Entry")
