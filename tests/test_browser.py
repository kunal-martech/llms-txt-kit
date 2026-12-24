"""Real-browser check of docs/index.html in headless Chromium (Playwright).

Skipped when Playwright or its Chromium build is not installed. The page is
served from docs/ over HTTP, like GitHub Pages would.
"""
import functools
import http.server
import threading
import time
import unittest
from pathlib import Path

DOCS = Path(__file__).resolve().parent.parent / "docs"
HEAD = "# T\n\n> s\n\n## D\n\n"

try:
    from playwright.sync_api import sync_playwright
except ImportError:  # pragma: no cover
    sync_playwright = None


class _Quiet(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *a):
        pass


@unittest.skipIf(sync_playwright is None, "playwright not installed")
class BrowserTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.httpd = http.server.ThreadingHTTPServer(
            ("127.0.0.1", 0), functools.partial(_Quiet, directory=str(DOCS)))
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()
        cls.url = "http://127.0.0.1:%d/index.html" % cls.httpd.server_address[1]
        cls.pw = sync_playwright().start()
        try:
            cls.browser = cls.pw.chromium.launch()
        except Exception as exc:  # browser binary missing
            cls.pw.stop()
            cls.httpd.shutdown()
            raise unittest.SkipTest("chromium not available: %s" % exc)

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.pw.stop()
        cls.httpd.shutdown()

    def setUp(self):
        self.page = self.browser.new_page()
        self.problems = []
        self.requests = []
        self.page.on("console", lambda m: self.problems.append(m.text) if m.type in ("error", "warning") else None)
        self.page.on("pageerror", lambda e: self.problems.append(str(e)))
        self.page.on("requestfailed", lambda r: self.problems.append("failed " + r.url))
        self.page.on("request", lambda r: self.requests.append(r.url))
        self.page.goto(self.url)

    def tearDown(self):
        self.page.close()

    def set_text(self, text):
        self.page.evaluate("t => { document.getElementById('input').value = t }", text)
        self.page.click("#validate")

    def test_sample_renders_findings_without_console_errors(self):
        self.page.click("#example")
        text = self.page.inner_text("#results")
        self.assertIn("No errors. 0 error(s), 0 warning(s), 1 note(s).", text)
        self.assertIn("W111", text)
        self.assertEqual(self.page.locator("#results li").count(), 1)
        self.assertEqual(self.problems, [])

    def test_no_requests_beyond_the_page_itself(self):
        self.page.click("#example")
        self.assertTrue(all(u.startswith(self.url.rsplit("/", 1)[0]) for u in self.requests), self.requests)

    def test_clear_and_revalidate(self):
        self.page.click("#example")
        self.page.click("#clear")
        self.assertEqual(self.page.input_value("#input"), "")
        self.assertIn("Paste a file", self.page.inner_text("#results"))
        self.set_text("")
        self.assertIn("E001", self.page.inner_text("#results"))
        self.assertEqual(self.problems, [])

    def test_markup_in_input_is_shown_as_text(self):
        self.set_text(HEAD + "- [a](javascript:alert(1)): <img src=x onerror=alert(1)>\n")
        self.assertIn("E008", self.page.inner_text("#results"))
        self.assertEqual(self.page.locator("#results img").count(), 0)
        self.assertEqual(self.problems, [])

    def test_very_long_lines_finish_quickly(self):
        for name, text in (("list item", HEAD + "- [a](https://e.com/a): " + "a" * 3_000_000 + "\n"),
                           ("paragraph", HEAD + "w" * 3_000_000 + "\n"),
                           ("heading", "# " + "T" * 3_000_000 + "\n\n> s\n"),
                           ("brackets", HEAD + "- " + "[a](b" * 200_000 + "\n")):
            with self.subTest(name):
                t0 = time.monotonic()
                self.set_text(text)
                self.assertIn("error(s)", self.page.inner_text("#results"))
                self.assertLess(time.monotonic() - t0, 10)
                self.assertFalse(self.page.evaluate("document.documentElement.scrollWidth > window.innerWidth"))
        self.assertEqual(self.problems, [])

    def test_huge_finding_count_is_capped_in_the_dom(self):
        t0 = time.monotonic()
        self.set_text(HEAD + "- bad\n" * 100_000)  # used to render 100,000 <li> and freeze the tab
        text = self.page.inner_text("#results")
        self.assertIn("100000 error(s)", text)  # counts stay exact
        self.assertIn("Showing the first 500 of 100000", text)
        self.assertLessEqual(self.page.locator("#results li").count(), 502)
        self.assertLess(time.monotonic() - t0, 10)


if __name__ == "__main__":
    unittest.main()
