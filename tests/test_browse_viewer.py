"""Exercise session-bound wiki navigation over a disposable Unix socket."""
from contextlib import redirect_stderr, redirect_stdout
import hashlib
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
VIEW = r"/viewer/\?v=[A-Za-z0-9_-]+"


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

    def filtered(self):
        results = self.exchange(SEARCH, body=FORM, status=303)
        html = self.exchange(results)
        self.assertIn("Night trellis", html)
        for excluded in ("Bench design", "Seed library", "Plant stand"):
            self.assertNotIn(excluded, html)
        links = re.findall(r"""href=["'](/viewer/\?v=[^"']+)["']""", html)
        self.assertEqual(len(set(links)), 1)
        self.assert_view(links[0])
        self.assertNotEqual(links[0], results)
        return results, links[0]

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
        entries = re.findall(r'<h2 dir="auto"><a href="([^"]+)">([^<]+)</a>', html)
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
        back, = re.findall(r'href="(/viewer/\?v=[^"]+)"', changed)
        self.assertIn("Night trellis", self.exchange(back))
        page.write_text(original.replace("personal", "sensitive"))
        self.exchange(link, status=404)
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
