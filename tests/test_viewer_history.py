"""Decision dates and paragraph pins only use this request's visible wiki."""

from hashlib import sha256
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from unittest import TestCase

from second_brain_mcp.viewer_index import ViewerIndex
from second_brain_mcp.viewer_page import citation
from second_brain_mcp.wiki_reader import WikiReader
from tests import test_browse_viewer as browse


OLD = "wiki/decisions/paint.md"
NEW = "wiki/decisions/shape.md"


class DecisionTests(TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        (self.root / "wiki/decisions").mkdir(parents=True)
        self.index = ViewerIndex(self.root, ("global", "garden"))

    def write(self, path, title, body, *, newline="\n", **fields):
        meta = dict(title=title, type="decision", scope="global", privacy="personal",
                    status="active", created="2020-01-01")
        meta.update(fields)
        header = "".join(f"{key}: {value}\n" for key, value in meta.items())
        data = f"---\n{header}---\n# {title}\n\n{body}\n".replace("\n", newline).encode()
        (self.root / path).write_bytes(data)
        return sha256(data).hexdigest()

    def pair(self, **overrides):
        old = self.write(OLD, "Paint", "Use **blue** paint.", valid_from="2020-02-01",
                         valid_until="2020-03-01", superseded_by=json.dumps([NEW]))
        new = self.write(NEW, "Shape", "> Feel the three corners.\n\nSecond paragraph.",
                         valid_from="2020-03-01", supersedes=OLD, newline="\r\n", **overrides)
        return old, new

    def history(self, path=OLD, day="", **options):
        digest = sha256((self.root / path).read_bytes()).hexdigest()
        page = self.index.open_page(path, expected_content_sha256=digest, as_of=day, **options)
        return page["decision"]

    def test_choice_is_half_open_separate_from_the_cited_page_and_pins_exact_bytes(self):
        old, new = self.pair()
        before = self.history(NEW, "2020-02-29")
        self.assertEqual(before["status"], "current")
        self.assertEqual(before["choice"]["content_sha256"], old)
        self.assertEqual(before["excerpt"], "Use blue paint.")
        self.assertEqual(before["previous"]["path"], OLD)
        for day in ("2020-03-01", ""):
            after = self.history(OLD, day)
            self.assertEqual(after["status"], "superseded")
            self.assertEqual(after["choice"]["path"], NEW)
            self.assertEqual(after["choice"]["content_sha256"], new)
            self.assertEqual(after["excerpt"], "Feel the three corners.")
            self.assertEqual(after["next"]["path"], NEW)
            self.assertEqual(after["valid_until"], "2020-03-01")
        self.assertEqual(self.history(OLD, "2020-01-31")["problem"], "gap")
        self.assertEqual(self.history(OLD, "2020-02-01")["choice"]["path"], OLD)
        self.assertEqual(self.history()["revision"], before["revision"])
        direct = WikiReader(self.root).open_page(OLD, expected_content_sha256=old)
        self.assertNotIn("decision", direct)
        self.assertEqual(direct["validity"], {"status": "past", "valid_from": "2020-02-01",
                                              "valid_until": "2020-03-01"})
        self.assertNotIn(NEW, json.dumps(direct))

    def test_reverse_only_link_and_timestamp_offset_infer_end_without_editing(self):
        self.write(OLD, "Paint", "Blue.", valid_from="2020-01-01")
        self.write(NEW, "Shape", "Triangle.", supersedes=f"\n  - {OLD}",
                   valid_from="2020-03-01T01:30:00+01:00")
        files = {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()}
        self.assertEqual(self.history(day="2020-03-01")["choice"]["path"], OLD)
        self.assertEqual(self.history(day="2020-03-02")["choice"]["path"], NEW)
        self.assertEqual(self.history()["valid_until"], "2020-03-01T00:30:00Z")
        pinned = WikiReader(self.root).open_page(
            OLD, expected_content_sha256=sha256(files[self.root / OLD]).hexdigest())
        self.assertEqual(pinned["validity"]["valid_until"], "")
        self.assertNotIn(NEW, json.dumps(pinned))
        self.assertEqual(files, {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()})

    def test_inactive_citations_keep_explicit_dates_and_never_borrow_replacement_dates(self):
        self.write(NEW, "NewCanary", "Unrelated.", valid_from="2020-05-01", supersedes=OLD)
        for state in ("archived", "draft", "paused", "resolved"):
            for until in ("", "2020-03-01"):
                digest = self.write(OLD, "Paint", "Old.", status=state, valid_from="2020-01-31",
                                    valid_until=until, superseded_by=NEW)
                direct = WikiReader(self.root).open_page(OLD, expected_content_sha256=digest)
                self.assertEqual(direct["validity"], dict(status=state, valid_from="2020-01-31",
                                                          valid_until=until))
                html = citation(direct)
                self.assertIn("January 31, 2020", html)
                self.assertEqual("March 1, 2020" in html, bool(until))
                self.assertNotIn("NewCanary", html)
                self.assertNotIn("May 1, 2020", html)
                history = self.history()
                self.assertEqual(history["valid_from"], "2020-01-31")
                self.assertEqual(history["valid_until"], until)
                self.assertEqual(history["problem"], "inactive")
                self.assertIsNone(history["next"])

    def test_never_infer_dates_from_creation_or_print_unparsed_values(self):
        self.write(OLD, "Paint", "Blue.", superseded_by=NEW)
        self.write(NEW, "Shape", "Triangle.")
        self.assertEqual(self.history()["problem"], "missing")
        self.assertIsNone(self.history()["choice"])
        for value in ("InvalidCanary", "2020-02-30", "0001-01-01T00:00:00+10:00", "2020-05-01"):
            self.write(NEW, "Shape", "Triangle.", valid_from=value, valid_until="2020-03-01")
            history = self.history()
            self.assertEqual(history["problem"], "invalid")
            self.assertNotIn("InvalidCanary", json.dumps(history))
            self.assertIsNone(history["choice"])

    def test_branches_cycles_and_oversize_histories_never_pick_by_recency(self):
        self.pair()
        third = "wiki/decisions/third.md"
        self.write(third, "Other", "Other.", valid_from="2020-04-01", supersedes=OLD)
        for path in (OLD, NEW, third):
            history = self.history(path)
            self.assertEqual(history["problem"], "ambiguous")
            self.assertIsNone(history["choice"])
            self.assertIsNone(history["next"])
        self.write(third, "Other", "Other.", supersedes=NEW, superseded_by=OLD)
        self.assertEqual(self.history()["problem"], "cycle")
        self.assertIsNone(self.history()["choice"])
        for i in range(65):
            self.write(f"wiki/decisions/{i}.md", "Other", "Other.", supersedes=OLD)
        self.assertEqual(self.history()["problem"], "limit")

    def test_hidden_or_unrelated_targets_cannot_contribute_metadata(self):
        for fields in ({"privacy": "sensitive"}, {"retracted_at": "2020-03-15"},
                       {"scope": "other"}, {"review_required": "true"},
                       {"trust_zone": "untrusted"}):
            _, digest = self.pair(**fields)
            history = self.history()
            self.assertIsNone(history["choice"])
            self.assertIsNone(history["next"])
            search = self.index.search(browse=True)
            self.assertEqual(search["total"], 1)
            for needle in (NEW, digest, "Shape", "corners", "2020-03-15"):
                self.assertNotIn(needle, json.dumps([history, search["items"]]))
        for fields in ({"scope": "garden"}, {"type": "idea"}, {"status": "archived"},
                       {"status": "draft"}):
            self.pair(**fields)
            self.assertIsNone(self.history()["next"])

    def test_changed_member_invalidates_the_old_view_even_when_cited_bytes_match(self):
        self.pair()
        version = self.history()["revision"]
        self.write(NEW, "Shape", "Revised.", valid_from="2020-03-01")
        with self.assertRaisesRegex(ValueError, "source_changed"):
            self.history(day="2020-03-05", expected_revision=version)
        self.assertEqual(self.history()["excerpt"], "Revised.")
        (self.root / NEW).unlink()
        self.assertIsNone(self.history()["next"])

    def test_only_exact_calendar_dates(self):
        self.pair()
        for day in ("2020-02-30", "2020-01-01T00:00:00", "20200601", " 2020-06-01", None):
            with self.assertRaisesRegex(ValueError, "invalid_date"):
                self.history(day=day)

    def test_irregular_or_incomplete_links_cannot_break_other_decisions(self):
        self.pair()
        self.write("wiki/decisions/unrelated.md", "Other", "Other.",
                   supersedes="[" * 1500 + "]" * 1500)
        self.assertEqual(self.history()["choice"]["path"], NEW)
        self.write(NEW, "Shape", "Triangle.", valid_from="2020-03-02", supersedes=OLD)
        self.assertEqual(self.history()["problem"], "mismatch")
        self.assertIsNone(self.history()["choice"])


class DecisionSessionTests(TestCase):
    def setUp(self):
        self.viewer = browse.BrowseViewerTests()
        self.addCleanup(self.viewer.doCleanups)
        self.viewer.setUp()
        page = self.viewer.site.page
        original = page.read_text()
        self.successor = page.with_name("clips.md")
        self.successor.write_text(original.replace("Night trellis", "Clips & stakes")
                                  .replace("Identify by touch.", "Fasten clips. [[hidden|AliasCanary]]")
                                  .replace("type: decision", "type: decision\nstatus: active\n"
                                           "valid_from: 2020-02-01\nsupersedes: wiki/decisions/trellis.md"))
        page.write_text(original.replace("type: decision", "type: decision\nstatus: active\n"
                                         "valid_from: 2020-01-01"))
        self.viewer.start()
        self.listing, self.url = self.viewer.filtered()
        self.form = "view=" + self.url.split("=")[1] + "&as_of=2020-01-30"

    def test_post_only_accepts_an_opened_pin_in_this_session(self):
        request = self.viewer.exchange
        request(browse.SEARCH, body=self.form, status=400)
        page = request(self.url)
        self.assertIn("Superseded", page)
        self.assertIn("Clips &amp; stakes", page)
        self.assertNotIn("AliasCanary", page)
        self.assertNotIn("hidden.md", page)
        self.assertNotIn("<script>", page)
        for invalid in ("as_of=2020-01-30", self.form + "&as_of=", self.form + "&path=" + OLD,
                        self.form + "T00:00:00Z", self.form.replace("01-30", "02-30"),
                        "view=" + self.listing.split("=")[1] + "&as_of=2020-01-30"):
            request(browse.SEARCH, body=invalid, status=400)
        old = request(browse.SEARCH, body=self.form, status=303)
        self.assertNotIn("2020-01-30", old)
        self.assertIn("Decision on <time", request(old))
        self.viewer.cookie = self.viewer.site.login()
        request(browse.SEARCH, body=self.form, status=400)
        request(old, status=404)

    def test_changes_require_explicit_refresh_and_retractions_remove_all_metadata(self):
        request = self.viewer.exchange
        html = request(self.url)
        pin, = re.findall(r'href="([^"]+)#passage"', html)
        digest = sha256(self.successor.read_bytes()).hexdigest()
        self.assertIn(digest, html)
        self.assertIn(digest, request(pin))
        self.successor.write_text(self.successor.read_text() + "RevisedCanary")
        dated = request(browse.SEARCH, body=self.form, status=303)
        for url in (self.url, dated, pin):
            changed = request(url, status=409)
            self.assertNotIn("RevisedCanary", changed)
            self.assertNotIn(digest, changed)
            fresh, = re.findall(r'href="([^"]+)">Refresh citation', changed)
            restored = request(fresh)
            if url == dated:
                self.assertIn('value="2020-01-30"', restored)
                self.assertNotIn("RevisedCanary", restored)
            else:
                self.assertIn("RevisedCanary", restored)
        self.successor.write_text(self.successor.read_text().replace(
            "status: active", "status: active\nretracted_at: 2020-04-11"))
        request(pin, status=404)
        request(fresh, status=404)
        refresh, = re.findall(r'href="([^"]+)">Refresh citation', request(self.url, status=409))
        for result in (request(refresh), request(self.listing)):
            for needle in ("Clips", "clips.md", "RevisedCanary", digest, "2020-04-11", "2020-02-01"):
                self.assertNotIn(needle, result)
