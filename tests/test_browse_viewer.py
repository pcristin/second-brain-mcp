"""Exercise session-bound wiki navigation over a disposable Unix socket."""
from contextlib import redirect_stderr, redirect_stdout
import hashlib
from html import escape
from http.client import HTTPResponse
from io import StringIO
import re
import socket
import time
import unittest
from unittest.mock import patch
from urllib.parse import urlencode

from second_brain_mcp.viewer_index import PAGE_SIZE, ViewerIndex
from second_brain_mcp.wiki_viewer import HostedViewerServer
from tests import test_hosted_viewer as hosted


ROOT = "/viewer/"
SEARCH = ROOT + "search"
FORM = urlencode({"query": "Identify", "scope": "garden", "kind": "decision"})
VIEW = r"/viewer/\?v=[0-9a-f]{32}"


class BrowseViewerTests(unittest.TestCase):
    def setUp(self):
        self.site = hosted.HostedViewerTests()
        self.addCleanup(self.site.doCleanups)
        self.site.setUp()
        note = self.site.page.read_text()
        for name, title, before, after in (
            ("bench", "Bench design", "garden", "global"),
            ("seeds", "Seed library", "decision", "idea"),
            ("stand", "Plant stand", "Identify", "Distinguish"),
            ("hidden", "HiddenCanary", "personal", "sensitive"),
            ("outside", "OutsideCanary", "garden", "another"),
        ):
            self.site.page.with_name(name + ".md").write_text(
                note.replace("Night trellis", title).replace(before, after))

    def server_for_browsing(self):
        index = ViewerIndex(self.site.reader.root, ("global", "garden"))
        return HostedViewerServer(index, None, None, origin=hosted.ORIGIN,
                                  socket_path=self.site.socket, key_file=self.site.key)

    def start(self):
        self.site.server = self.server_for_browsing
        self.enterContext(self.site.running())
        self.site.request()
        self.cookie = self.site.login()

    def exchange(self, path=ROOT, *, body=None, status=200):
        method = "GET" if body is None else "POST"
        lines = [f"{method} {path} HTTP/1.1", f"Host: {hosted.HOST}", "X-Forwarded-Proto: https",
                 f"Cookie: {self.cookie}"]
        if body is not None:
            lines.extend([f"Origin: {hosted.ORIGIN}", f"Content-Length: {len(body)}",
                          "Content-Type: application/x-www-form-urlencoded"])
        with socket.socket(socket.AF_UNIX) as conn:
            conn.settimeout(3)
            conn.connect(str(self.site.socket))
            conn.sendall("\r\n".join([*lines, "", body or ""]).encode())
            with HTTPResponse(conn) as response:
                response.begin()
                html = response.read().decode()
        self.assertEqual(response.status, status)
        self.assertIn("no-store", response.getheader("Cache-Control", ""))
        self.assertIsNone(response.getheader("Set-Cookie"))
        for marker in ("HiddenCanary", "OutsideCanary", str(self.site.reader.root),
                       self.site.code, self.cookie.split("=", 1)[1]):
            self.assertFalse(marker in html or marker in str(response.headers))
        if status != 200:
            for marker in ("Night trellis", "Identify by touch", hosted.PATH, self.site.digest):
                self.assertNotIn(marker, html)
        if status == 303:
            location = response.getheader("Location")
            self.assert_view(location)
            return location
        return html

    def assert_view(self, url):
        self.assertRegex(url, "^" + VIEW + "$")
        for term in ("identify", "trellis", "garden", "decision", self.site.digest):
            self.assertNotIn(term, url.lower())

    def note(self, path, title, *, created="2026-04-12", scope="garden", kind="decision", privacy="personal"):
        page = self.site.reader.root / "wiki" / path
        page.parent.mkdir(parents=True, exist_ok=True)
        page.write_text(f"---\ntitle: {title}\ntype: {kind}\nprivacy: {privacy}\n"
                        f"scope: {scope}\ncreated: {created}\n---\nIdentify by touch.\n")
        return page

    def branch(self, html, label, count):
        branches = re.findall(r'<a class="branch" href="([^"]+)"[^>]*>(.*?)</a>', html, re.S)
        # Two years can have an April, or two folders a child with the same name.
        matches = [url for url, body in branches
                   if f"<bdi>{escape(label)}</bdi>" in body and f"<span>{count}</span>" in body]
        self.assertEqual(len(matches), 1, (label, count))
        self.assert_view(matches[0])
        return matches[0]

    def single_result(self, html):
        links = re.findall(r'<h2 dir="auto"><a href="([^"]+)"', html)
        self.assertEqual(len(links), 1)
        self.assert_view(links[0])
        return links[0]

    def filtered(self):
        results = self.exchange(SEARCH, body=FORM, status=303)
        html = self.exchange(results)
        self.assertIn("Night trellis", html)
        for excluded in ("Bench design", "Seed library", "Plant stand"):
            self.assertNotIn(excluded, html)
        link = self.single_result(html)
        self.assertNotEqual(link, results)
        return results, link

    def test_nested_folders_count_only_visible_descendants_and_preserve_search_on_back(self):
        self.note("projects/beds/Herbs & tea/sage.md", "Blue sage")
        self.note("projects/beds/mint.md", "Wild mint", kind="idea")
        self.note("projects/beds/fennel.md", "Bronze fennel", scope="global")
        self.note("projects/beds/HiddenCanary/lily.md", "Water lily", privacy="sensitive")
        self.note("projects/beds/OutsideCanary/fern.md", "Fern", scope="another")
        self.note("projects/beds-old/rose.md", "Old rose")
        self.note("archive/beds/moss.md", "Moss")
        self.start()
        home = self.exchange()
        self.branch(home, "decisions", 4)
        projects = self.exchange(self.branch(home, "projects", 4))
        self.branch(projects, "beds-old", 1)
        beds = self.branch(projects, "beds", 3)
        html = self.exchange(beds)
        for title in ("Blue sage", "Wild mint", "Bronze fennel"):
            self.assertIn(title, html)
        for title in ("Old rose", "Moss", "Night trellis", "Water lily", "Fern"):
            self.assertNotIn(title, html)
        herbs = self.exchange(self.branch(html, "Herbs & tea", 1))
        self.assertIn("Blue sage", self.exchange(self.single_result(herbs)))

        key = beds.removeprefix(ROOT + "?v=")
        self.assertIn(f'name="view" value="{key}"', html)
        results = self.exchange(SEARCH, body=FORM + "&view=" + key, status=303)
        self.assertNotEqual(results, beds)
        filtered = self.exchange(results)
        article = self.exchange(self.single_result(filtered))
        self.assertIn("wiki/projects/beds/Herbs &amp; tea/sage.md", article)
        back, = re.findall(r'class="back" href="([^"]+)"', article)
        self.assertIn(" autofocus>Blue sage</a>", self.exchange(back))
        # Browser history can revisit the original GETs independently of the explicit back link.
        self.single_result(self.exchange(results))
        self.assertIn("Wild mint", self.exchange(beds))

    def test_wide_tree_reaches_last_range_and_deep_children_without_losing_history(self):
        for i in range(94):
            self.note(f"trials/lot-{i:02}/crop.md", f"Crop {i:02}")
        self.note("trials/lot-94/south/beds/carrot/map.md", "Last planting map")
        self.start()
        trials = self.branch(self.exchange(), "trials", 95)
        first = self.exchange(trials)
        self.branch(first, "lot-00", 1)
        self.assertLess(first.count('class="branch"'), 95)
        last, = re.findall(r'<a href="([^"]+)"><bdi>lot-\d+</bdi> – <bdi>lot-94</bdi>', first)
        self.assert_view(last)
        html = self.exchange(last)
        for component in ("lot-94", "south", "beds", "carrot"):
            html = self.exchange(self.branch(html, component, 1))
        self.assertIn("Last planting map", self.exchange(self.single_result(html)))
        self.branch(self.exchange(last), "lot-94", 1)
        self.branch(self.exchange(trials), "lot-00", 1)

    def test_year_and_month_count_visible_pages_and_scope_search_to_the_period(self):
        self.note("notes/sage.md", "Blue sage")
        self.note("notes/mint.md", "Wild mint", scope="global")
        self.note("notes/rose.md", "Rose", created="2026-05-01")
        self.note("notes/fern.md", "Fern", created="2025-04-12")
        self.note("notes/lily.md", "Lily", created="2099-11-01", privacy="sensitive")
        self.note("notes/moss.md", "Moss", created="2026-04-15", scope="another")
        self.note("archive/thyme.md", "Thyme")
        self.start()
        home = self.exchange()
        self.assertNotIn("<bdi>2099</bdi>", home)
        undated = self.exchange(self.branch(home, "Undated", 4))
        self.assertIn("Night trellis", undated)
        self.assertNotIn("Blue sage", undated)
        self.assertIn("Remove Undated filter", undated)
        self.branch(home, "2025", 1)
        year = self.exchange(self.branch(home, "2026", 4))
        self.branch(year, "May", 1)
        april = self.branch(year, "April", 3)
        html = self.exchange(april)
        for title in ("Blue sage", "Wild mint", "Thyme"):
            self.assertIn(title, html)
        for title in ("Rose", "Fern", "Moss", "Night trellis"):
            self.assertNotIn(title, html)
        notes = self.branch(html, "notes", 2)
        selected = self.exchange(notes)
        self.assertNotIn("Thyme", selected)
        self.assertNotIn("Rose", selected)
        self.assertIn("Wild mint", selected)
        form = FORM + "&view=" + notes.removeprefix(ROOT + "?v=")
        results = self.exchange(SEARCH, body=form, status=303)
        article = self.single_result(self.exchange(results))
        self.assertIn("Blue sage", self.exchange(article))

        empty = self.exchange(SEARCH, body=form.replace("Identify", "Missing"), status=303)
        html = self.exchange(empty)
        self.assertIn("No pages found", html)
        self.branch(html, "2026", 0)
        self.branch(html, "April", 0)
        self.branch(html, "notes", 0)
        clear, = re.findall(r'<a href="([^"]+)">Clear filters</a>', html)
        self.assert_view(clear)
        reset = self.exchange(clear)
        self.assertIn("Rose", reset)
        self.assertNotIn("Thyme", reset)

    def test_revoked_folder_and_period_recover_without_stale_metadata(self):
        page = self.note("Orchard/apple.md", "Winter apple", created="2022-11-11")
        self.start()
        home = self.exchange()
        folder = self.branch(home, "Orchard", 1)
        year = self.branch(home, "2022", 1)
        month = self.branch(self.exchange(year), "November", 1)
        article = self.single_result(self.exchange(folder))
        digest = hashlib.sha256(page.read_bytes()).hexdigest()
        page.write_text(page.read_text().replace("personal", "sensitive"))
        for url in (ROOT, folder, year, month, article):
            html = self.exchange(url, status=200 if url == ROOT else 404)
            for marker in ("Orchard", "apple.md", "Winter apple", "<bdi>2022</bdi>", "November", digest):
                self.assertNotIn(marker, html)

    def test_jump_to_distant_page_keeps_folder_and_filters_and_clamps_at_end(self):
        total = 7 * PAGE_SIZE + 1
        for i in range(total):
            self.note(f"trials/plot-{i:03}.md", f"Plot {i:03}")
        self.note("trials/extra.md", "Other plot", scope="global")
        self.start()
        folder = self.branch(self.exchange(), "trials", total + 1)
        form = FORM + "&view=" + folder.removeprefix(ROOT + "?v=")
        first = self.exchange(SEARCH, body=form, status=303)
        html = self.exchange(first)
        key = first.removeprefix(ROOT + "?v=")
        self.assertIn('name="page"', html)
        self.assertIn(f'name="view" value="{key}"', html)
        self.assertIn("Plot 000", html)
        for number in (8, 999_999_999):
            last = self.exchange(SEARCH, body=f"view={key}&page={number}", status=303)
            end = self.exchange(last)
            self.assertNotIn('rel="next"', end)
            article = self.exchange(self.single_result(end))
            self.assertIn(f"Plot {total - 1:03}", article)
            self.assertIn("Plot 000", self.exchange(first))
        # No view token is needed to jump from the unfiltered wiki root.
        second = self.exchange(SEARCH, body="view=&page=2", status=303)
        self.assertIn(f'start="{PAGE_SIZE + 1}"', self.exchange(second))
        # A different tab refreshing the same list must not silently rebase a jump.
        jump, = re.findall(r'class="jump">\s*<input type="hidden" name="view" value="([^"]+)"', html)
        self.note("trials/early.md", "New first plot")
        self.assertIn("New first plot", self.exchange(first))
        stale = self.exchange(SEARCH, body=f"view={jump}&page=2", status=303)
        self.assertIn("Results changed", self.exchange(stale, status=409))

    def test_jump_and_filtered_search_reject_unknown_expired_or_non_list_views(self):
        self.start()
        folder = self.branch(self.exchange(), "decisions", 4)
        key = folder.removeprefix(ROOT + "?v=")
        _, article = self.filtered()
        for malformed in ("", "0", "-1", "1.5", "%2B2", "%202", "%D9%A2", "1000000000", "2&page=3"):
            with self.subTest(page=malformed):
                self.exchange(SEARCH, body=f"view={key}&page={malformed}", status=400)
        for body in ("page=1", "view=" + key, f"view={key}&page=1&view=", FORM + "&page=1",
                     FORM + f"&view={key}&view=", FORM + "&folder=decisions", f"view={key}&page=1&query="):
            with self.subTest(body=body):
                self.exchange(SEARCH, body=body, status=400)
        self.assertIn("Night trellis", self.exchange(article))
        for bad in ("decisions", "a" * 32, article.removeprefix(ROOT + "?v=")):
            for prefix in (FORM, "page=1"):
                self.exchange(SEARCH, body=prefix + "&view=" + bad, status=400)
        self.cookie = self.site.login()
        self.exchange(folder, status=404)
        for prefix in (FORM, "page=1"):
            self.exchange(SEARCH, body=prefix + "&view=" + key, status=400)

    def test_index_filter_open_and_restore_without_logging_or_leaking_query_in_urls(self):
        logs = StringIO()
        with redirect_stdout(logs), redirect_stderr(logs):
            self.start()
            for path in (ROOT, self.exchange(SEARCH, body="query=&scope=&kind=", status=303)):
                html = self.exchange(path)
                self.assertIn(SEARCH, html)
                for title in ("Night trellis", "Bench design", "Seed library", "Plant stand"):
                    self.assertIn(title, html)
            results, link = self.filtered()
            page = self.exchange(link)
            for marker in ("Identify by touch", hosted.PATH, self.site.digest, "Back to results"):
                self.assertIn(marker, page)
            self.assertIn("Night trellis", self.exchange(results))
        self.assertFalse(logs.getvalue())

    def test_verified_links_backlinks_and_only_visible_choices_open_their_own_citations(self):
        source = self.site.page
        note = source.read_text()
        source.write_text(note + "See [[lantern|AliasCanary]], [[Map]] and [[hidden]].")
        for name, title, body in (
            ("lantern", "Lantern", "Turn the handle."),
            ("trail", "Trail", "Walk to [[trellis]]."),
            ("north", "Map", "North entrance."),
            ("south", "Map", "South entrance."),
            ("private", "Map", "HiddenCanary"),
        ):
            text = note.replace("Night trellis", title).replace("Identify by touch.", body)
            if name == "private":
                text = text.replace("personal", "sensitive")
            source.with_name(name + ".md").write_text(text)
        self.start()
        _, link = self.filtered()
        html = self.exchange(link)
        self.assertNotIn("AliasCanary", html)
        self.assertNotIn("private.md", html)
        self.assertIn("Unavailable link", html)
        self.assertIn('<a href="#choices-0">Map (2 matches)</a>', html)
        self.assertIn('id="choices-0"', html)
        groups = dict(re.findall(r'<section class="related (\w+)"[^>]*>(.*?)</section>', html, re.S))
        for group, names in (("links", ["lantern"]), ("backlinks", ["trail"]), ("choices", ["north", "south"])):
            urls = re.findall(r'<a href="([^"]+)"', groups[group])
            self.assertEqual(len(urls), len(names))
            for name, url in zip(names, urls):
                self.assert_view(url)
                target = source.with_name(name + ".md")
                opened = self.exchange(url)
                self.assertIn(f"<code>wiki/decisions/{name}.md</code>", opened)
                self.assertIn(hashlib.sha256(target.read_bytes()).hexdigest(), opened)
                if name == "lantern":
                    self.assertIn(f'<a href="{url}">Lantern</a>', html)

    def test_explicit_back_links_remember_each_tabs_selection(self):
        self.start()
        html = self.exchange()
        entries = re.findall(r'<h2 dir="auto"><a href="([^"]+)"[^>]*>([^<]+)</a>', html)
        self.assertGreaterEqual(len(entries), 2)
        tabs = [self.exchange(url) for url, _ in entries[:2]]
        for tab, (_, title) in zip(tabs, entries):
            back, = re.findall(r'class="back" href="([^"]+)"', tab)
            self.assertIn(f' autofocus>{title}</a>', self.exchange(back))

    def test_large_backlink_list_keeps_its_first_and_last_destinations(self):
        self.start()
        _, url = self.filtered()
        index = ViewerIndex(self.site.reader.root, ("global", "garden"))
        page = index.open_page(hosted.PATH, expected_content_sha256=self.site.digest)
        links = index.search()["items"]
        # Model a single very large response without creating thousands of files.
        page["backlinks"] = [links[0], *(
            dict(links[0], path=f"wiki/notes/{i}.md") for i in range(4096)
        ), links[-1]]
        with patch.object(ViewerIndex, "open_page", return_value=page):
            html = self.exchange(url)
        targets = re.findall(r'<li><a href="([^"]+)"><bdi>', html)
        self.assertEqual(len(targets), 4098)
        for i in (0, -1):
            self.assertIn(links[i]["content_sha256"], self.exchange(targets[i]))
        # Following a link to a smaller article must not evict its parent.
        with patch.object(ViewerIndex, "open_page", return_value={**page, "backlinks": links[:2]}):
            self.exchange(targets[-1])
        self.assertIn(self.site.digest, self.exchange(url))

    def test_highlight_uses_the_same_unicode_and_whitespace_rules_as_search(self):
        page = self.site.page
        page.write_text(page.read_text().replace("Night trellis", "Straße am See"))
        self.start()
        form = urlencode(dict(query="STRASSE  AM\u00a0SEE", scope="", kind=""))
        location = self.exchange(SEARCH, body=form, status=303)
        self.assertIn("<mark>Straße am See</mark>", self.exchange(location))

    def test_pasted_unicode_and_search_after_session_expiry(self):
        self.start()
        form = urlencode(dict(query="Identify\u00a0by touch", scope="", kind=""))
        location = self.exchange(SEARCH, body=form, status=303)
        self.assertIn("Night trellis", self.exchange(location))
        with patch("time.monotonic", return_value=time.monotonic() + 601):
            gate = self.exchange(SEARCH, body=form, status=403)
        self.assertIn("Viewer key", gate)

    def test_idle_session_discards_navigation_without_a_request(self):
        with self.server_for_browsing() as server:
            token = server.sign_in(self.site.code)
            self.assertTrue(server.check_session(token))
            with patch("time.monotonic", return_value=time.monotonic() + 601):
                server.service_actions()
            self.assertFalse(server.check_session(token))
            self.assertIsNone(server._navigation)

    def test_old_links_cannot_replay_search_or_page_across_sessions(self):
        self.start()
        links = self.filtered()
        with patch.object(ViewerIndex, "search") as search, patch.object(ViewerIndex, "open_page") as read:
            for path in links:
                self.site.request(path)
                with patch("time.monotonic", return_value=time.monotonic() + 601):
                    self.site.request(path, cookie=self.cookie)
            previous = self.cookie
            self.cookie = self.site.login()
            for path in links:
                self.site.request(path, cookie=previous)
                self.exchange(path, status=404)
            search.assert_not_called()
            read.assert_not_called()

    def test_reordered_search_requires_return_to_first_page(self):
        page = self.site.page
        for number in range(PAGE_SIZE):
            page.with_name(f"post-{number}.md").write_text(
                page.read_text().replace("Night trellis", f"Raised bed {number}"))
        self.start()
        first = self.exchange(SEARCH, body=FORM, status=303)
        second, = re.findall(r'rel="next" href="([^"]+)"', self.exchange(first))
        self.assert_view(second)
        self.assertIn("Night trellis", self.exchange(second))
        # Promote a body match to the title tier without changing the total.
        page.write_text(page.read_text().replace("Night trellis", "Identify the vine trellis"))
        changed = self.exchange(second, status=409)
        self.assertNotIn("vine trellis", changed)
        restart, = re.findall(r'href="(/viewer/\?v=[^"]+)"', changed)
        fresh = self.exchange(restart)
        self.assertIn("Raised bed 0", fresh)
        self.assertNotIn("Bench design", fresh)

    def test_session_expiring_during_a_read_hides_the_completed_page(self):
        self.start()
        _, link = self.filtered()
        open_page = ViewerIndex.open_page

        def expire_after_read(*args, **kwargs):
            page = open_page(*args, **kwargs)
            clock.return_value += 601
            return page

        with patch("time.monotonic", return_value=time.monotonic()) as clock:
            with patch.object(ViewerIndex, "open_page", autospec=True, side_effect=expire_after_read) as read:
                self.site.request(link, cookie=self.cookie)
                read.assert_called_once()

    def test_changed_hidden_or_removed_page_never_serves_stale_content(self):
        self.start()
        results, link = self.filtered()
        page = self.site.page
        original = page.read_text()
        page.write_text(original + "RevisedCanary")
        changed = self.exchange(link, status=409)
        self.assertNotIn("RevisedCanary", changed)
        self.assertIn("Back to results", changed)
        back, = re.findall(r'href="(/viewer/\?v=[^"]+)">Back to results', changed)
        refresh, = re.findall(r'href="(/viewer/\?v=[^"]+)">Refresh citation', changed)
        self.assertIn("RevisedCanary", self.exchange(refresh))
        self.exchange(link, status=409)
        self.assertIn("Night trellis", self.exchange(back))
        page.write_text(original.replace("personal", "sensitive"))
        self.exchange(link, status=404)
        self.exchange(refresh, status=404)
        self.assertNotIn("Night trellis", self.exchange(results))
        page.unlink()
        self.exchange(link, status=404)

    def test_search_requires_same_origin_session_and_exact_form(self):
        self.start()
        post = self.site.request
        post(SEARCH, body=FORM, statuses=hosted.DENIED)
        for headers in ({"Origin": None}, {"Origin": "https://other.invalid"},
                        {"Sec-Fetch-Site": "cross-site"}, {"Content-Type": "text/plain"}):
            post(SEARCH, body=FORM, cookie=self.cookie, headers=headers, statuses=hosted.DENIED)
        for body in (FORM.replace("garden", "another"), FORM.replace("decision", "unknown"),
                     FORM + "&query=", FORM + "&scope=global", FORM + "&kind=idea",
                     FORM.replace("Identify", "%ff"), FORM.replace("kind=", "scope="),
                     FORM + "&path=" + hosted.PATH):
            with self.subTest(body=body):
                post(SEARCH, body=body, cookie=self.cookie, statuses=hosted.DENIED)
        post(ROOT + "open", body="code=" + self.site.code + "&query=hello", statuses=hosted.DENIED)
        for path in (SEARCH, ROOT + "?v=", ROOT + "?v=bad!", ROOT + "?query=Identify",
                     ROOT + "?v=one&v=two", ROOT + "?path=" + hosted.PATH):
            self.exchange(path, status=404)

    def test_pinned_viewer_has_no_search_or_browse_routes(self):
        with self.site.running():
            cookie = self.site.login()
            self.site.request(SEARCH, cookie=cookie, body=FORM, statuses=(404,))
            self.site.request(ROOT + "?v=" + "a" * 32, cookie=cookie, statuses=(404,))
            self.site.request(cookie=cookie, citation=True)
