from __future__ import annotations

import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

from llms_txt_kit.cli import main

from .fake_site import FakeSite

GOOD = "# Site\n\n> Summary.\n\n## Docs\n\n- [Intro](https://example.com/intro.md): Start here\n"
BAD = "## no title\n\n- not a link\n"
WARN = "# Site\n\n## Docs\n\n- [Intro](https://example.com/intro.md): Start here\n"  # no summary -> warning


def run(argv, stdin=None):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        if stdin is not None:
            with mock.patch.object(sys, "stdin", io.TextIOWrapper(io.BytesIO(stdin.encode()))):
                code = main(argv)
        else:
            code = main(argv)
    return code, out.getvalue(), err.getvalue()


class CliValidateTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def write(self, name, text):
        p = os.path.join(self.tmp.name, name)
        with open(p, "w", encoding="utf-8") as fh:
            fh.write(text)
        return p

    def test_exit_codes(self):
        self.assertEqual(run(["validate", self.write("a.txt", GOOD)])[0], 0)
        code, out, _ = run(["validate", self.write("b.txt", BAD)])
        self.assertEqual(code, 1)
        self.assertIn("Fix:", out)
        self.assertRegex(out, r"line \d+  E\d{3}  ")
        self.assertRegex(out, r"\d+ errors?, \d+ warnings?, \d+ notes?")
        code, _, err = run(["validate", os.path.join(self.tmp.name, "missing.txt")])
        self.assertEqual(code, 2)
        self.assertNotIn("Traceback", err)
        self.assertEqual(run([])[0], 2)
        self.assertEqual(run(["validate"])[0], 2)

    def test_strict(self):
        p = self.write("w.txt", WARN)
        self.assertEqual(run(["validate", p])[0], 0)
        self.assertEqual(run(["validate", "--strict", p])[0], 1)

    def test_json_and_stdin(self):
        code, out, _ = run(["validate", "--json", "-"], stdin=BAD)
        self.assertEqual(code, 1)
        d = json.loads(out)
        self.assertFalse(d["ok"])
        self.assertGreaterEqual(d["counts"]["errors"], 1)
        code, out, _ = run(["validate", "--json", self.write("a.txt", GOOD)])
        self.assertEqual((code, json.loads(out)["ok"]), (0, True))

    def test_url_input_and_check_links(self):
        with FakeSite() as site:
            body_url = site.base + "/doc.md"
            # the fake site serves markdown at /doc.md ("# doc"): valid file, no summary
            code, out, _ = run(["validate", "--allow-private", body_url])
            self.assertEqual(code, 0)
            code, _, err = run(["validate", "--allow-private", site.base + "/missing"])
            self.assertEqual(code, 2)
            self.assertIn("HTTP 404", err)
            code, _, err = run(["validate", "--allow-private", site.base + "/private/x"])
            self.assertEqual(code, 2)
            self.assertIn("robots.txt", err)
            p = self.write("l.txt", "# T\n\n> s\n\n## D\n\n- [a](%s/missing): x\n" % site.base)
            code, out, _ = run(["validate", "--check-links", "--allow-private", p])
            self.assertEqual(code, 1)
            self.assertIn("N201", out)
            self.assertIn("Checked 1 link (2 at a time).", out)
            code, out, err = run(["validate", "--check-links", "--json", "--allow-private", p])
            self.assertEqual(json.loads(out)["counts"]["errors"], 1)
            self.assertIn("Checked 1 link", err)

    def test_unreadable_robots_message_differs_from_disallow(self):
        with FakeSite(robots="500") as site:
            code, _, err = run(["validate", "--allow-private", site.base + "/doc.md"])
            self.assertEqual(code, 2)
            self.assertIn("could not be read", err)
            self.assertNotIn("disallows", err)

    def test_private_url_refused_by_default(self):
        code, _, err = run(["validate", "http://127.0.0.1:9/llms.txt"])
        self.assertEqual(code, 2)
        self.assertIn("non-public address", err)
        self.assertNotIn("Traceback", err)


class CliGenerateTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.site = FakeSite()
        cls.site.__enter__()

    @classmethod
    def tearDownClass(cls):
        cls.site.__exit__()

    def test_generate_stdout_and_file_with_overwrite_protection(self):
        sm = self.site.base + "/sitemap.xml"
        code, out, err = run(["generate", "--sitemap", sm, "--allow-private", "--delay", "0"])
        self.assertEqual(code, 0)
        self.assertTrue(out.startswith("# Fake Site"))
        self.assertIn("Review checklist", err)
        self.assertNotIn("Review checklist", out)
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "llms.txt")
            args = ["generate", "--sitemap", sm, "--allow-private", "--delay", "0", "-o", path]
            self.assertEqual(run(args)[0], 0)
            with open(path, encoding="utf-8") as fh:
                first = fh.read()
            self.assertEqual(first, out)
            code, _, err = run(args)
            self.assertEqual(code, 2)
            self.assertIn("--force", err)
            self.assertEqual(run(args + ["--force"])[0], 0)
            self.assertEqual(run(["validate", path])[0], 0)

    def test_generate_urls_file_and_errors(self):
        with tempfile.TemporaryDirectory() as d:
            lst = os.path.join(d, "urls.txt")
            with open(lst, "w") as fh:
                fh.write("# pages\n%s/about\n\n%s/blog/post-1\n" % (self.site.base, self.site.base))
            code, out, _ = run(["generate", "--urls", lst, "--allow-private", "--delay", "0", "--site-name", "X"])
            self.assertEqual(code, 0)
            self.assertIn("# X", out)
            self.assertEqual(run(["generate", "--urls", os.path.join(d, "none.txt")])[0], 2)
        code, _, err = run(["generate", "--sitemap", self.site.base + "/nope.xml", "--allow-private", "--delay", "0"])
        self.assertEqual(code, 2)
        self.assertNotIn("Traceback", err)
        code, _, err = run(["generate", "--sitemap", self.site.base + "/evil-doctype.xml", "--allow-private"])
        self.assertEqual(code, 2)
        self.assertEqual(run(["generate"])[0], 2)

    def test_no_robots_bypass_flag(self):
        code, _, _ = run(["generate", "--sitemap", "http://x/", "--no-robots"])
        self.assertEqual(code, 2)

    def test_generate_refuses_private_by_default(self):
        code, _, err = run(["generate", "--sitemap", self.site.base + "/sitemap.xml"])
        self.assertEqual(code, 2)
        self.assertIn("non-public address", err)


class SectionMapCliTests(unittest.TestCase):
    def test_repeatable_section_map(self):
        with FakeSite() as site:
            code, out, err = run(["generate", "--urls", "-", "--allow-private", "--delay", "0",
                                  "--site-name", "S", "--summary", "Sum",
                                  "--section-map", "blog=Articles", "--section-map", "services=What we do"],
                                 stdin=site.base + "/blog/post-1\n" + site.base + "/services/web-design\n")
        self.assertEqual(code, 0, err)
        self.assertIn("## Articles", out)
        self.assertIn("## What we do", out)

    def test_bad_section_map_is_usage_error(self):
        code, out, err = run(["generate", "--urls", "-", "--section-map", "oops"], stdin="http://x.example/\n")
        self.assertEqual(code, 2)
        self.assertIn("--section-map", err)


if __name__ == "__main__":
    unittest.main()
