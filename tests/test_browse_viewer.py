"""Exercise session-bound wiki navigation over a disposable Unix socket."""
from contextlib import redirect_stderr, redirect_stdout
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

    def test_explicit_back_links_remember_each_tabs_selection(self):
        self.start()
        html = self.exchange()
        entries = re.findall(r'<h2 dir="auto"><a href="([^"]+)">([^<]+)</a>', html)
        self.assertGreaterEqual(len(entries), 2)
        tabs = [self.exchange(url) for url, _ in entries[:2]]
        for tab, (_, title) in zip(tabs, entries):
            back, = re.findall(r'class="back" href="([^"]+)"', tab)
            self.assertIn(f' autofocus>{title}</a>', self.exchange(back))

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
            with patch.object(ViewerIndex, "open_page", expire_after_read):
                self.site.request(link, cookie=self.cookie)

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
